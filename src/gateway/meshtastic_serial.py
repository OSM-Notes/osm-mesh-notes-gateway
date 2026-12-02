"""Meshtastic serial communication using meshtastic-python library."""

import logging
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, Optional

try:
    import meshtastic.serial_interface
    from pubsub import pub

    MESHTASTIC_AVAILABLE = True
except ImportError:
    MESHTASTIC_AVAILABLE = False
    pub = None

from .commands import MSG_POSITION_16BIT, MSG_SLOW_DEFAULT_CHANNEL
from .config import (
    DRY_RUN,
    FIELD_CHANNEL_NAME,
    LORA_REGION,
    POS_MAX,
    POSITION_BITS_ALERT,
    SERIAL_PORT,
    SERIAL_PROBE_INTERVAL,
    SERIAL_PROBE_TIMEOUT,
)
from .mesh_channel import (
    field_channel_index,
    gateway_channel_warning,
    primary_is_default_channel,
)

logger = logging.getLogger(__name__)


def _normalize_node_id(from_node: Any) -> Optional[str]:
    """Normalize packet 'from' (int or string) to canonical node_id: ! + 8 lowercase hex chars.

    Meshtastic node numbers are 32-bit; some code paths or the library may provide
    them as int, or as string (e.g. fromId). Using a single canonical form avoids
    the same device appearing as two nodes (e.g. !xxxxa9a0 vs !xxxxa0a9) due to
    byte order or string format differences.
    """
    if from_node is None:
        return None
    if isinstance(from_node, int):
        return f"!{from_node & 0xFFFFFFFF:08x}"
    s = str(from_node).strip().lower().lstrip("!")
    # Keep only hex chars
    s = "".join(c for c in s if c in "0123456789abcdef")
    if not s:
        return None
    # Canonical: exactly 8 hex chars (node number is 32-bit)
    if len(s) > 8:
        s = s[-8:]
    elif len(s) < 8:
        s = s.zfill(8)
    return f"!{s}"


def _channel_index(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _packet_channel(packet: Dict[str, Any]) -> int:
    """Channel index.

    ``MessageToDict`` omits protobuf fields whose value is 0, so a packet on
    channel 0 arrives without the ``channel`` key. ``packet["raw"]`` is the
    protobuf and still has the field. When neither is present, the index is 0.
    """
    if "channel" in packet:
        parsed = _channel_index(packet.get("channel"))
        if parsed is not None:
            return parsed
    raw_packet = packet.get("raw")
    if raw_packet is not None and hasattr(raw_packet, "channel"):
        parsed = _channel_index(getattr(raw_packet, "channel", None))
        if parsed is not None:
            return parsed
    return 0


def _link_probe_message():
    """Nonce-0 heartbeat. The local radio replies with queue status and does not transmit."""
    try:
        from meshtastic.protobuf import mesh_pb2
    except ImportError:
        try:
            from meshtastic import mesh_pb2
        except ImportError:
            return None
    message = mesh_pb2.ToRadio()
    message.heartbeat.CopyFrom(mesh_pb2.Heartbeat())
    return message


class MeshtasticSerial:
    """
    Meshtastic serial connection using meshtastic-python library.

    Manages USB serial communication with Meshtastic devices using the
    official meshtastic-python library. Handles connection, message parsing
    (protobuf), and sending DMs/broadcasts. A failed USB probe exits the
    process so systemd can reset the device and start it again.

    Attributes:
        port: Serial port path (e.g., "/dev/ttyUSB0")
        interface: meshtastic SerialInterface object
        running: Flag indicating if reader thread is running
        message_callback: Callback function for incoming messages
        position_cache: Cache for node positions (node_id -> (lat, lon, timestamp))

    Note:
        Uses meshtastic-python library to parse protobuf packets and handle
        real Meshtastic protocol communication.
    """

    def __init__(
        self,
        port: str = SERIAL_PORT,
        position_cache=None,  # Optional PositionCache to use instead of internal dict
    ):
        """Create a serial gateway link.

        The link is protobuf via ``meshtastic-python``; there is no text console
        baudrate. ``port`` is the USB device path (e.g. ``/dev/ttyACM0``).
        """
        if not MESHTASTIC_AVAILABLE:
            raise ImportError(
                "meshtastic library not available. Install with: pip install meshtastic"
            )

        self.port = port
        self.interface: Optional[meshtastic.serial_interface.SerialInterface] = None
        self.running = False
        self.reconnect_delay = 5.0
        self.message_callback: Optional[Callable[[Dict[str, Any]], None]] = None
        # Set when the local radio stops answering. The main loop exits so
        # systemd can reset the USB device. Mesh silence does not set this.
        self.link_failed = threading.Event()
        self._probe_stop = threading.Event()
        self._probe_thread: Optional[threading.Thread] = None
        # Nodes already told that their position broadcast is 16 bits.
        self._bits_alerted: set = set()
        # Nodes already told that positions on the public channel are too slow.
        self._channel_alerted: set = set()
        # Spanish sentence for the LAN dashboard when osmnotes is missing. Empty when ok.
        self.gateway_channel_warning = ""
        # True when this radio's channel 0 is a default channel (public key and
        # an empty or preset name). Unknown until connect, and false for a
        # private primary, so those nodes are not told they are on the public channel.
        self.primary_channel_is_default = False
        # Slot where this radio keeps osmnotes. The map only draws fixes heard
        # on that slot. None until connect, or when the channel is missing.
        self.osmnotes_channel_index: Optional[int] = None
        # Use provided PositionCache if available, otherwise use simple dict for backward compatibility
        self.position_cache = position_cache
        self._use_position_cache = position_cache is not None
        if not self._use_position_cache:
            self.position_cache: Dict[str, Dict[str, Any]] = {}  # node_id -> {lat, lon, timestamp}
        self._lock = threading.Lock()
        # Same MeshPacket can arrive on meshtastic.receive and a specific topic.
        self._seen_packet_ids: set = set()
        self._seen_packet_order: deque = deque()

    def set_message_callback(self, callback: Callable[[Dict[str, Any]], None]):
        """Set callback for incoming messages."""
        self.message_callback = callback

    def connect(self) -> bool:
        """Connect to Meshtastic device."""
        try:
            if self.interface:
                # Check if still connected
                try:
                    # Try to get node info to verify connection
                    _ = self.interface.getMyNodeInfo()
                    return True
                except Exception:
                    # Connection lost, need to reconnect
                    self.interface = None

            logger.info(f"Connecting to Meshtastic device at {self.port}...")
            self.interface = meshtastic.serial_interface.SerialInterface(
                devPath=self.port,
                noProto=False,
                connectNow=True,
            )
            logger.info(f"Connected to Meshtastic device at {self.port}")

            # Configure gateway device role to CLIENT_MUTE
            self._configure_gateway_role()

            # Default LoRa region (ANZ for Colombia / several LATAM deployments)
            self._configure_lora_region()

            # Check if device is T-Echo and configure GPS broadcast if needed
            self._configure_techo_gps()

            # Do not write the secondary channel here. The operator runs
            # scripts/configurar_canal_gateway.sh after the dashboard warning.
            self._check_gateway_channel()

            return True
        except Exception as e:
            logger.error(f"Failed to connect to {self.port}: {e}")
            self.interface = None
            return False

    def _configure_gateway_role(self):
        """Configure gateway device role to CLIENT_MUTE.

        CLIENT_MUTE is appropriate for gateway devices because:
        - They can send and receive messages (needed for gateway functionality)
        - They don't forward/repeat messages from other nodes (reduces network traffic)
        - They're not infrastructure nodes, just access points
        """
        try:
            # Get local node configuration
            local_node = self.interface.getNode("^local")

            if not hasattr(local_node, "localConfig") or not hasattr(
                local_node.localConfig, "device"
            ):
                logger.warning("Could not access device config, skipping role configuration")
                return

            # Check current role
            current_role = local_node.localConfig.device.role

            # CLIENT_MUTE = 1 (from meshtastic portnums.py)
            # We need to import or use the constant value
            try:
                # Try to import the constant from meshtastic
                import meshtastic.portnums_pb2 as portnums

                CLIENT_MUTE = portnums.Role.CLIENT_MUTE
            except (ImportError, AttributeError):
                # Fallback: use numeric value (CLIENT_MUTE = 1)
                CLIENT_MUTE = 1

            # Only configure if not already set to CLIENT_MUTE
            if current_role != CLIENT_MUTE:
                logger.info(
                    f"Configuring gateway device role to CLIENT_MUTE (current: {current_role})"
                )
                local_node.localConfig.device.role = CLIENT_MUTE
                local_node.writeConfig("device")
                logger.info("Configured gateway device role to CLIENT_MUTE")
            else:
                logger.debug(f"Gateway device role already set to CLIENT_MUTE ({current_role})")
        except Exception as e:
            logger.warning(f"Failed to configure gateway device role: {e}")

    def _configure_lora_region(self):
        """Set LoRa region on the gateway radio from LORA_REGION (default ANZ).

        Colombia and several LATAM countries use the ANZ preset per Meshtastic
        official region-by-country table. Field nodes (T-Echo) must use the same
        region or they will not hear the gateway.
        """
        try:
            local_node = self.interface.getNode("^local")
            if not hasattr(local_node, "localConfig") or not hasattr(
                local_node.localConfig, "lora"
            ):
                logger.warning("Could not access LoRa config, skipping region configuration")
                return

            region_name = LORA_REGION or "ANZ"
            target = None

            # Resolve enum from meshtastic protobufs
            try:
                from meshtastic.protobuf import config_pb2

                RegionCode = config_pb2.Config.LoRaConfig.RegionCode
                target = getattr(RegionCode, region_name, None)
            except (ImportError, AttributeError):
                try:
                    import meshtastic.config_pb2 as config_pb2

                    RegionCode = config_pb2.Config.LoRaConfig.RegionCode
                    target = getattr(RegionCode, region_name, None)
                except (ImportError, AttributeError):
                    target = None

            if target is None:
                # Common numeric fallbacks (Meshtastic RegionCode)
                fallback = {"US": 1, "EU_868": 3, "ANZ": 5, "BR_902": 22}
                target = fallback.get(region_name)
                if target is None:
                    logger.warning(
                        f"Unknown LORA_REGION={region_name!r}; leave device region unchanged"
                    )
                    return

            current = local_node.localConfig.lora.region
            if current == target:
                logger.debug(f"Gateway LoRa region already {region_name} ({current})")
                return

            logger.info(f"Configuring gateway LoRa region to {region_name} (was {current})")
            local_node.localConfig.lora.region = target
            local_node.writeConfig("lora")
            logger.info(f"Configured gateway LoRa region to {region_name}")
        except Exception as e:
            logger.warning(f"Failed to configure gateway LoRa region: {e}")

    def _configure_techo_gps(self):
        """Configure GPS broadcast interval for T-Echo devices."""
        try:
            # Get device info to detect T-Echo
            node_info = self.interface.getMyNodeInfo()
            hardware = node_info.get("hardware", "")

            # Check if it's a T-Echo (Lilygo T-Echo)
            # T-Echo devices typically have "TECHO" or "t-echo" in hardware/model
            is_techo = (
                "techo" in str(hardware).lower()
                or "t-echo" in str(hardware).lower()
                or "lilygo" in str(hardware).lower()
            )

            if not is_techo:
                # Also check pio_env which might contain device info
                pio_env = node_info.get("pio_env", "")
                is_techo = "techo" in str(pio_env).lower() or "t-echo" in str(pio_env).lower()

            if is_techo:
                logger.info(
                    "T-Echo device detected, configuring GPS broadcast interval to 60 seconds"
                )
                try:
                    # Get local node configuration
                    local_node = self.interface.getNode("^local")

                    # Configure position broadcast interval to 60 seconds (minimum)
                    # This is the interval at which position updates are broadcast
                    if hasattr(local_node, "localConfig") and hasattr(
                        local_node.localConfig, "position"
                    ):
                        # Set position broadcast interval to 60 seconds
                        local_node.localConfig.position.position_broadcast_secs = 60
                        local_node.writeConfig("position")
                        logger.info("Configured T-Echo GPS broadcast interval to 60 seconds")
                    else:
                        logger.warning(
                            "Could not access position config, skipping GPS configuration"
                        )
                except Exception as e:
                    logger.warning(f"Failed to configure T-Echo GPS settings: {e}")
            else:
                logger.debug(
                    f"Device is not T-Echo (hardware: {hardware}), skipping GPS configuration"
                )
        except Exception as e:
            logger.debug(f"Could not detect device type or configure GPS: {e}")

    def _check_gateway_channel(self) -> None:
        """Warn when the gateway radio cannot decrypt the osmnotes channel.

        Reception of POSITION_APP already accepts any channel the radio could
        decrypt. This does not add the channel. The operator confirms that
        with scripts/configurar_canal_gateway.sh.
        """
        try:
            node = self.interface.getNode("^local")
            if hasattr(node, "waitForConfig"):
                node.waitForConfig("channels")
            channels = getattr(node, "channels", None)
            if not channels:
                logger.warning(
                    "Gateway channel list was empty; could not confirm %s",
                    FIELD_CHANNEL_NAME,
                )
                return
            warning = gateway_channel_warning(channels)
            self.gateway_channel_warning = warning
            self.primary_channel_is_default = primary_is_default_channel(channels)
            self.osmnotes_channel_index = field_channel_index(channels)
            if warning:
                logger.warning(
                    "Gateway radio has no secondary channel %s with the public PSK. "
                    "Position packets on that channel will not decrypt. "
                    "The gateway does not write the channel by itself. "
                    "Run scripts/configurar_canal_gateway.sh",
                    FIELD_CHANNEL_NAME,
                )
        except Exception:
            logger.warning(
                "Could not check the gateway %s channel", FIELD_CHANNEL_NAME, exc_info=True
            )

    def is_connected(self) -> bool:
        """Check if interface is connected and working."""
        if not self.interface:
            return False
        try:
            # Try to get node info to verify connection is still alive
            _ = self.interface.getMyNodeInfo()
            return True
        except Exception:
            # Connection lost
            self.interface = None
            return False

    def disconnect(self):
        """Disconnect from Meshtastic device."""
        self.running = False
        if self.interface:
            try:
                self.interface.close()
                logger.info("Disconnected from Meshtastic device")
            except Exception as e:
                logger.debug(f"Error closing interface: {e}")
            finally:
                self.interface = None

    def start(self):
        """Start message listener."""
        if self.running:
            return

        # Subscribe to receive messages using pubsub BEFORE connecting
        # meshtastic-python publishes decoded text messages to meshtastic.receive.text
        # and position messages to meshtastic.receive.position
        # IMPORTANT: Subscribe BEFORE creating interface so we catch all messages
        # Also subscribe to meshtastic.receive to catch all packets and filter manually
        logger.info(
            "Subscribing to meshtastic.receive.text, meshtastic.receive.position, and meshtastic.receive"
        )
        logger.info(f"Callback function: {self.message_callback}")
        try:
            pub.subscribe(self._on_receive_text, "meshtastic.receive.text")
            pub.subscribe(self._on_receive_position, "meshtastic.receive.position")
            # Also subscribe to general receive topic as fallback
            pub.subscribe(self._on_receive_all, "meshtastic.receive")
            logger.info("Successfully subscribed to pubsub topics")
        except Exception as e:
            logger.error(f"Failed to subscribe to pubsub topics: {e}")
            return

        # Set running=True BEFORE connect() to ensure we process messages received
        # during or immediately after connection establishment. If connect() fails,
        # we'll revert this flag.
        self.running = True

        if not self.connect():
            logger.error("Failed to connect, cannot start")
            self.running = False
            return

        logger.info("Meshtastic serial reader started")
        self._start_link_probe()

    def _start_link_probe(self):
        """Start the USB probe thread. Interval 0 leaves the link unchecked."""
        if SERIAL_PROBE_INTERVAL <= 0:
            logger.info("USB link probe disabled")
            return
        self._probe_stop.clear()
        self.link_failed.clear()
        self._probe_thread = threading.Thread(
            target=self._probe_loop, name="usb-link-probe", daemon=True
        )
        self._probe_thread.start()
        logger.info(
            "USB link probe every %.0fs (timeout %.0fs)",
            SERIAL_PROBE_INTERVAL,
            SERIAL_PROBE_TIMEOUT,
        )

    def _probe_loop(self):
        """Ask the local radio to answer. Exit the loop and flag the link when it does not."""
        while not self._probe_stop.wait(SERIAL_PROBE_INTERVAL):
            if not self.running:
                return
            if self._probe_once():
                logger.debug("USB radio answered link probe")
                continue
            if not self.running or self._probe_stop.is_set():
                return
            logger.error(
                "USB radio did not answer the link probe. "
                "Exiting so systemd can reset the USB device and restart."
            )
            self.link_failed.set()
            return

    def _probe_once(self) -> bool:
        """Write one local heartbeat and wait for any FromRadio reply.

        Nonce stays 0: the firmware answers with queue status on the USB link.
        Nonce 1 would broadcast a nodeinfo on the mesh. A reply that is already
        in flight also counts: it proves the read path is alive.
        """
        iface = self.interface
        if iface is None:
            return False
        seen = threading.Event()
        original = getattr(iface, "_handleFromRadio", None)
        if original is None:
            return False

        def wrapped(from_radio_bytes):
            seen.set()
            return original(from_radio_bytes)

        iface._handleFromRadio = wrapped
        try:
            self._write_probe(iface)
            deadline = time.monotonic() + SERIAL_PROBE_TIMEOUT
            while time.monotonic() < deadline:
                if not self.running or self._probe_stop.is_set():
                    return True
                if seen.wait(0.2):
                    return True
            return False
        except Exception as exc:
            logger.warning("USB radio probe failed: %s", exc)
            return False
        finally:
            if getattr(iface, "_handleFromRadio", None) is wrapped:
                iface._handleFromRadio = original

    def _write_probe(self, iface) -> None:
        """Send the heartbeat straight to the port, without draining the mesh TX queue."""
        message = _link_probe_message()
        impl = getattr(iface, "_sendToRadioImpl", None)
        if message is not None and callable(impl):
            impl(message)
            return
        iface.sendHeartbeat()

    def stop(self):
        """Stop message listener."""
        self.running = False
        self._probe_stop.set()
        probe = self._probe_thread
        if probe is not None and probe is not threading.current_thread():
            probe.join(timeout=SERIAL_PROBE_TIMEOUT + 1)
            self._probe_thread = None
        # Unsubscribe from messages
        if pub:
            try:
                pub.unsubscribe(self._on_receive_text, "meshtastic.receive.text")
            except Exception as e:
                # Topic may not exist if subscription never succeeded
                logger.debug(f"Could not unsubscribe from text topic: {e}")
            try:
                pub.unsubscribe(self._on_receive_position, "meshtastic.receive.position")
            except Exception as e:
                # Topic may not exist if subscription never succeeded
                logger.debug(f"Could not unsubscribe from position topic: {e}")
            try:
                pub.unsubscribe(self._on_receive_all, "meshtastic.receive")
            except Exception as e:
                # Topic may not exist if subscription never succeeded
                logger.debug(f"Could not unsubscribe from general receive topic: {e}")
        self.disconnect()

    def _packet_id(self, packet) -> Optional[Any]:
        """Return the MeshPacket id, or None when the library did not provide one."""
        if not isinstance(packet, dict) or "id" not in packet or packet.get("id") is None:
            return None
        return packet.get("id")

    def _claim_packet(self, packet) -> bool:
        """True the first time this packet id is seen. Packets without an id are not tracked."""
        packet_id = self._packet_id(packet)
        if packet_id is None:
            return True
        key = (packet.get("from"), packet_id)
        with self._lock:
            if key in self._seen_packet_ids:
                return False
            self._seen_packet_ids.add(key)
            self._seen_packet_order.append(key)
            if len(self._seen_packet_order) > 512:
                oldest = self._seen_packet_order.popleft()
                self._seen_packet_ids.discard(oldest)
            return True

    def _on_receive_text(self, packet, interface):
        """Handle received text message from Meshtastic."""
        logger.info(f"Received text packet from Meshtastic: {packet}")

        if not self.running:
            logger.warning("Received message but gateway is not running")
            return

        if not self.message_callback:
            logger.warning("Received message but no callback is set")
            return

        try:
            # meshtastic.receive.text provides decoded text messages
            decoded = packet.get("decoded", {})
            text = decoded.get("text", "")
            from_node = packet.get("from")

            logger.info(
                f"Parsed message - from_node: {from_node}, text: {text[:50] if text else 'None'}"
            )

            if not from_node or not text:
                logger.info(
                    f"Skipping message - missing from_node or text (from_node={from_node}, text={bool(text)})"
                )
                return

            node_id = _normalize_node_id(from_node)
            if not node_id:
                logger.warning(f"Could not normalize node_id from from_node={from_node!r}")
                return

            # Initialize position variables using a list to avoid Python scope issues
            # Python treats variables assigned in nested try blocks as local, causing UnboundLocalError
            position_data = [None, None]  # [lat, lon]

            # Get position from cache if available
            position_source = "none"  # "cache" | "node_info" | "none"
            if self._use_position_cache:
                # Use PositionCache API
                pos = self.position_cache.get(node_id)
                if pos:
                    position_data[0] = pos.lat
                    position_data[1] = pos.lon
                    position_source = "cache"
            else:
                # Use simple dict cache (backward compatibility)
                position = self.position_cache.get(node_id, {})
                position_data[0] = position.get("lat")
                position_data[1] = position.get("lon")
                if position_data[0] is not None and position_data[1] is not None:
                    position_source = "cache"

            # Try to get device uptime and position from node info
            device_uptime = None
            try:
                if self.interface:
                    # Try to get node info by node number (convert from node_id)
                    node_num = None
                    if node_id.startswith("!"):
                        try:
                            node_num = int(node_id[1:], 16)
                        except ValueError:
                            logger.debug(f"Could not parse node_id {node_id} to node number")

                    if node_num is not None or node_id:
                        logger.debug(f"Looking up node info for {node_id} (node_num={node_num})")
                        try:
                            # nodes is keyed by the !hex id. nodesByNum is keyed by the integer.
                            node_info = None
                            nodes_by_num = getattr(self.interface, "nodesByNum", None)
                            if isinstance(nodes_by_num, dict) and node_num is not None:
                                node_info = nodes_by_num.get(node_num)
                            if not node_info:
                                nodes = getattr(self.interface, "nodes", None)
                                if isinstance(nodes, dict):
                                    node_info = nodes.get(node_id)
                        except Exception as e:
                            logger.warning(f"Error getting node info for {node_id}: {e}")
                            node_info = None
                        if node_info:
                            logger.debug(f"Node info for {node_id}: {list(node_info.keys())}")

                            # Check for device metrics with uptime
                            device_metrics = node_info.get("deviceMetrics")
                            if device_metrics:
                                device_uptime = device_metrics.get("uptimeSeconds")
                                logger.debug(
                                    f"Device uptime for {node_id}: {device_uptime} seconds"
                                )
                            else:
                                logger.debug(f"No deviceMetrics found for {node_id}")

                            # Try to get position from nodeinfo if not in cache
                            if position_data[0] is None or position_data[1] is None:
                                position_info = node_info.get("position")
                                logger.debug(f"Position info for {node_id}: {position_info}")

                                if position_info:
                                    # Position can be in different formats
                                    if (
                                        "latitudeI" in position_info
                                        and "longitudeI" in position_info
                                    ):
                                        lat_i = position_info.get("latitudeI")
                                        lon_i = position_info.get("longitudeI")
                                        logger.debug(
                                            f"Position integers for {node_id}: lat_i={lat_i}, lon_i={lon_i}"
                                        )

                                        if lat_i is not None and lon_i is not None:
                                            # Calculate position from nodeinfo
                                            node_lat = lat_i / 1e7
                                            node_lon = lon_i / 1e7
                                            logger.info(
                                                f"Got position from nodeinfo for {node_id}: ({node_lat}, {node_lon}) "
                                                "(may be old - not updating cache)"
                                            )
                                            # Do NOT update cache: node_info can be stale (last time mesh saw this node).
                                            # Using it would mark position as 'just received' and hide the real age.
                                            position_data[0] = node_lat
                                            position_data[1] = node_lon
                                            position_source = "node_info"
                                        else:
                                            logger.debug(
                                                f"Position integers are None for {node_id}"
                                            )
                                    else:
                                        logger.debug(
                                            f"Position info for {node_id} doesn't have latitudeI/longitudeI: {list(position_info.keys())}"
                                        )
                                else:
                                    logger.warning(f"No position info in nodeinfo for {node_id}")
                        else:
                            logger.debug(f"No node info found for {node_id} (node_num={node_num})")
            except Exception as e:
                logger.warning(f"Could not get device info for {node_id}: {e}", exc_info=True)

            logger.info(f"Received message from {node_id}: {text[:50]}...")
            # Use position_data directly to avoid Python scope issues
            pos_lat = position_data[0]
            pos_lon = position_data[1]
            # Avoid using 'lat' or 'lon' in f-string to prevent Python scope detection
            logger.debug(
                f"Position for {node_id} when processing message: latitude={pos_lat}, longitude={pos_lon}"
            )

            if not self._claim_packet(packet):
                logger.info(
                    f"Ignoring duplicate text packet id={self._packet_id(packet)} from {node_id}"
                )
                return

            self._alert_slow_default_channel(node_id, text)

            # Call callback with message data
            self.message_callback(
                {
                    "node_id": node_id,
                    "lat": pos_lat,
                    "lon": pos_lon,
                    "text": text,
                    "timestamp": time.time(),
                    "device_uptime": device_uptime,  # Seconds since device boot
                    "position_source": position_source,  # "cache" | "node_info" | "none"
                }
            )

        except Exception as e:
            import traceback

            logger.error(f"Error processing text message: {e}")
            logger.error(f"Traceback: {traceback.format_exc()}")

    def _on_receive_all(self, packet, interface):
        """Handle all received packets - fallback to catch messages that don't go to specific topics."""
        from_node = packet.get("from")
        from_id = packet.get("fromId")
        channel = packet.get("channel")

        # Check if packet has decoded data
        decoded = packet.get("decoded")
        if decoded:
            portnum = decoded.get("portnum")
            logger.info(
                f"Received decoded packet: from={from_id or from_node}, portnum={portnum}, channel={channel}"
            )

            # TEXT_MESSAGE_APP portnum is typically 'TEXT_MESSAGE_APP' or 1.
            # The text topic already delivers these. Forward only when a packet id
            # lets the handler ignore the second copy. Without an id, forwarding
            # would create the note and then answer "duplicate".
            if portnum == "TEXT_MESSAGE_APP" or portnum == 1:
                if self._packet_id(packet) is None:
                    logger.debug(
                        "Text packet without id on meshtastic.receive; "
                        "leaving it to meshtastic.receive.text"
                    )
                    return
                logger.info(
                    f"✅ Detected text message from {from_id or from_node} in general receive topic, forwarding to text handler"
                )
                self._on_receive_text(packet, interface)
            elif portnum == "POSITION_APP" or portnum == 3:
                if self._packet_id(packet) is None:
                    logger.debug(
                        "Position packet without id on meshtastic.receive; "
                        "leaving it to meshtastic.receive.position"
                    )
                    return
                logger.debug(
                    f"Detected position message from {from_id or from_node}, forwarding to position handler"
                )
                self._on_receive_position(packet, interface)
            else:
                logger.debug(f"Other packet type from {from_id or from_node}: portnum={portnum}")
        else:
            # Check if it's encrypted - meshtastic-python should decrypt it automatically
            # but if it's not decrypted, we can't process it
            encrypted = packet.get("encrypted")
            if encrypted:
                logger.info(
                    f"⚠️ Encrypted packet from {from_id or from_node} (channel={channel}) - NOT DECODED. This may be a text message we can't read!"
                )
                logger.info(
                    "   Possible causes: wrong channel, encryption key mismatch, or unknown node"
                )
            else:
                logger.debug(
                    f"Packet from {from_id or from_node} has no decoded data: {list(packet.keys())}"
                )

    def _on_receive_position(self, packet, interface):
        """Handle received position update from Meshtastic."""
        if not self.running:
            return

        try:
            # meshtastic.receive.position provides decoded position messages
            decoded = packet.get("decoded", {})
            position_data = decoded.get("position", {})
            from_node = packet.get("from")

            if not from_node or not position_data:
                return

            node_id = _normalize_node_id(from_node)
            if not node_id:
                logger.debug(
                    f"Could not normalize node_id from from_node={from_node!r}, skipping position"
                )
                return

            # Extract position (Meshtastic uses integer coordinates)
            lat_i = position_data.get("latitudeI")
            lon_i = position_data.get("longitudeI")

            if lat_i is not None and lon_i is not None:
                if not self._claim_packet(packet):
                    logger.debug(
                        f"Ignoring duplicate position packet id={self._packet_id(packet)} from {node_id}"
                    )
                    return

                # Convert from integer (1e-7 degrees) to float
                lat = lat_i / 1e7
                lon = lon_i / 1e7

                from .position_cache import (
                    precision_bits_from_packet,
                    precision_meters_from_packet,
                )

                precision_m = precision_meters_from_packet(position_data)
                precision_bits = precision_bits_from_packet(position_data)

                # Update position cache
                with self._lock:
                    if self._use_position_cache:
                        # Use PositionCache API
                        channel = _packet_channel(packet)
                        self.position_cache.update(
                            node_id,
                            lat,
                            lon,
                            precision_m=precision_m,
                            precision_bits=precision_bits,
                            channel=channel,
                            record_trail=(
                                self.osmnotes_channel_index is not None
                                and channel == self.osmnotes_channel_index
                            ),
                        )
                    else:
                        # Use simple dict cache (backward compatibility)
                        self.position_cache[node_id] = {
                            "lat": lat,
                            "lon": lon,
                            "timestamp": time.time(),
                        }

                logger.debug(f"Updated position for {node_id}: {lat}, {lon}")
                self._alert_16bit_position(node_id, precision_bits)

        except Exception as e:
            logger.error(f"Error processing position message: {e}")

    def _locale_for(self, node_id: str) -> str:
        locale = "es"
        db = getattr(self.position_cache, "db", None)
        getter = getattr(db, "get_user_language", None)
        if not callable(getter):
            return locale
        try:
            language = getter(node_id)
        except Exception:
            return locale
        if isinstance(language, str) and language:
            return language
        return locale

    def _alert_slow_default_channel(self, node_id: str, text: str) -> None:
        """DM once when this node's positions on channel 0 are slower than POS_MAX.

        A ``#osmnote`` is not given this extra DM: the stale rejection already
        explains the missing osmnotes channel. A later position on another
        channel clears the latch.
        """
        if not self._use_position_cache:
            return
        folded = (text or "").lower()
        if any(token in folded for token in ("#osmnote", "#osm-note", "#osm_note")):
            return
        position = self.position_cache.get(node_id)
        if position is None:
            return
        channel = getattr(position, "channel", None)
        interval = getattr(position, "position_interval", None)
        if not isinstance(channel, int):
            return
        if channel != 0:
            self._channel_alerted.discard(node_id)
            return
        if not self.primary_channel_is_default:
            return
        if isinstance(interval, bool) or not isinstance(interval, (int, float)):
            return
        if interval <= POS_MAX:
            return
        if node_id in self._channel_alerted:
            return
        self._channel_alerted.add(node_id)
        logger.warning(
            "Node %s is sending positions on the default channel slower than %ss",
            node_id,
            POS_MAX,
        )
        message = MSG_SLOW_DEFAULT_CHANNEL(locale=self._locale_for(node_id))
        if DRY_RUN:
            logger.info(
                "[DRY_RUN] Would alert %s about the default-channel position interval", node_id
            )
            return
        self.send_dm(node_id, message)

    def _alert_16bit_position(self, node_id: str, precision_bits: Optional[int]) -> None:
        """Warn once when a radio broadcasts 16-bit positions.

        Another value clears the latch, so a radio that is fixed and later
        returns to 16 bits is warned again. Missing bits leave the latch as it is.
        """
        if precision_bits is None:
            return
        if precision_bits != POSITION_BITS_ALERT:
            self._bits_alerted.discard(node_id)
            return
        if node_id in self._bits_alerted:
            return
        self._bits_alerted.add(node_id)
        logger.warning(
            "Node %s is broadcasting position at 16 bits (~730 m cells)",
            node_id,
        )
        message = MSG_POSITION_16BIT(locale=self._locale_for(node_id))
        if DRY_RUN:
            logger.info("[DRY_RUN] Would alert %s about 16-bit position", node_id)
            return
        self.send_dm(node_id, message)

    def send_dm(self, node_id: str, message: str, want_ack: bool = False) -> bool:
        """Send direct message to a node.

        ``want_ack`` asks the gateway radio to repeat this DM until the other
        radio confirms it. Replies to a command the user just sent use it.
        """
        if not self.interface:
            logger.warning("Interface not connected, cannot send DM")
            return False

        try:
            # Convert node_id format if needed
            # Meshtastic expects node number (int) or node ID string (like "!12345678")
            node_num = None

            if node_id.startswith("!"):
                # Extract node number from ID format "!12345678" or "!9e7878a4"
                try:
                    # Try parsing as hex (8 chars) or full hex (16 chars)
                    hex_part = node_id[1:]
                    if len(hex_part) == 8:
                        # Short format: convert to int
                        node_num = int(hex_part, 16)
                    elif len(hex_part) == 16:
                        # Long format: use the last 8 chars or convert full
                        node_num = (
                            int(hex_part[-8:], 16) if len(hex_part) >= 8 else int(hex_part, 16)
                        )
                    else:
                        node_num = int(hex_part, 16)
                except ValueError:
                    # Try to find node in nodes dict by ID string
                    nodes = self.interface.nodes
                    if node_id in nodes:
                        node_num = nodes[node_id].get("num")
                    else:
                        logger.error(f"Invalid node_id format: {node_id}")
                        return False
            else:
                # Try as integer directly
                try:
                    node_num = int(node_id)
                except ValueError:
                    # Try to find in nodes dict
                    nodes = self.interface.nodes
                    for nid, node_info in nodes.items():
                        if nid == node_id or str(node_info.get("num")) == node_id:
                            node_num = node_info.get("num")
                            break
                    if node_num is None:
                        logger.error(f"Invalid node_id format: {node_id}")
                        return False

            if node_num is None:
                logger.error(f"Could not determine node number for {node_id}")
                return False

            # Send message
            self.interface.sendText(message, destinationId=node_num, wantAck=want_ack)
            logger.info(f"Sent DM to {node_id} (node_num={node_num}): {message[:50]}...")
            return True
        except Exception as e:
            logger.error(f"Failed to send DM to {node_id}: {e}")
            return False

    def forget_node(self, node_id: str) -> bool:
        """Drop this node from the gateway radio, including its stored public key.

        Only the sender of ``#osmforget`` is passed here. The channel and the
        other nodes stay.
        """
        if DRY_RUN:
            logger.info("[DRY_RUN] Would forget node %s", node_id)
            return True
        if not self.interface:
            logger.warning("Interface not connected, cannot forget %s", node_id)
            return False
        try:
            self.interface.localNode.removeNode(node_id)
            logger.info("Forgot node %s on the gateway radio", node_id)
            return True
        except Exception as e:
            logger.error("Failed to forget node %s: %s", node_id, e)
            return False

    def send_broadcast(self, message: str) -> bool:
        """Send broadcast message."""
        if not self.interface:
            logger.warning("Interface not connected, cannot send broadcast")
            return False

        try:
            # Send broadcast (no destination = broadcast)
            self.interface.sendText(message, wantAck=False)
            logger.info(f"Sent broadcast: {message[:50]}...")
            return True
        except Exception as e:
            logger.error(f"Failed to send broadcast: {e}")
            return False
