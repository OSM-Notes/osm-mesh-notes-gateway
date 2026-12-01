"""Identify a Meshtastic radio plugged in beside the gateway radio.

The gateway port (``SERIAL_PORT``) stays on ``CLIENT_MUTE`` and is never offered
this profile. A second USB serial port is read once. The dashboard asks before
anything is written.

The profile writes the secondary ``osmnotes`` channel (public PSK, position
precision 32) and sets the primary channel's position precision to 0. It does
not change the node name, private keys, or any other channel. The primary
channel keeps its name so the frequency slot stays on the public preset.
"""

import glob
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .config import (
    FIELD_CHANNEL_NAME,
    FIELD_CHANNEL_POSITION_PRECISION,
    FIELD_GPS_UPDATE_SECS,
    FIELD_POSITION_BROADCAST_SECS,
    FIELD_PROBE_TIMEOUT,
    FIELD_SMART_MIN_DISTANCE_M,
    FIELD_SMART_MIN_INTERVAL_SECS,
    FIELD_USB_SCAN_SECONDS,
    LORA_REGION,
    SERIAL_PORT,
)
from .mesh_channel import apply_field_profile_to_node, channel_status

# Shown when a reboot readback is not the 60 s / 15 s profile. The firmware
# puts those floors back when position still leaves on a default channel.
FIRMWARE_REVERTED_INTERVALS = "el firmware revirtió los intervalos: revisa el canal"
# Firmware 2.7 reboots 7 s after the settings commit (DEFAULT_REBOOT_SECONDS)
# and applies the 3600 s / 300 s floors only in the NodeDB constructor. A read
# inside that window still shows the 60 s / 15 s just written.
REBOOT_WAIT_SECONDS = 10

logger = logging.getLogger(__name__)

# USB vendors used by Meshtastic nRF, CP210x, CH340, and Espressif native USB.
_RADIO_VENDORS = {"239a", "10c4", "1a86", "303a"}
_BOOTLOADER_PRODUCT_IDS = {"0029"}

# Substrings of HardwareModel names and USB product strings. Order is not
# significant; the first part that matches a marker decides.
_GNSS_MARKERS = (
    "T_ECHO",
    "TECHO",
    "TTGO_EINK",
    "TBEAM",
    "T_BEAM",
    "WIRELESS_TRACKER",
    "T1000_E",
    "T1000E",
)
_NO_GNSS_MARKERS = (
    "HELTEC_V3",
    "HELTEC_V2",
    "HELTEC_V1",
    "TLORA",
    "T_DECK",
    "STATION_G2",
    "WIRELESS_PAPER",
    "RAK11200",
)


def _fold(value: str) -> str:
    return value.upper().replace("-", "_").replace(" ", "_")


def model_has_gnss(*parts: str) -> Optional[bool]:
    """Whether this hardware ships with GNSS.

    ``True`` or ``False`` when a known marker matches. ``None`` when the
    model string is empty or not one this gateway recognizes.
    """
    for part in parts:
        folded = _fold(part or "")
        if not folded:
            continue
        for marker in _GNSS_MARKERS:
            if marker in folded:
                return True
        for marker in _NO_GNSS_MARKERS:
            if marker in folded:
                return False
    return None


def looks_like_radio(usb: Dict[str, str]) -> bool:
    """True for Meshtastic USB serial chips, not for keyboards and hubs."""
    vendor = (usb.get("vendor") or "").lower()
    if vendor in _RADIO_VENDORS:
        return True
    blob = _fold(f"{usb.get('product') or ''} {usb.get('manufacturer') or ''}")
    return any(marker in blob for marker in ("MESHTASTIC", "LILYGO", "T_ECHO", "HELTEC", "TTGO"))


def is_bootloader(usb: Dict[str, str]) -> bool:
    """nRF UF2 bootloader. The application is not running, so there is nothing to configure."""
    product_id = (usb.get("product_id") or "").lower()
    if product_id in _BOOTLOADER_PRODUCT_IDS:
        return True
    return "UF2" in _fold(usb.get("product") or "")


def _uptime_restarted(before, after) -> bool:
    """True when uptimeSeconds is lower than it was before the write."""
    if isinstance(before, bool) or isinstance(after, bool):
        return False
    if not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
        return False
    return after < before


def _read_is_after_reboot(elapsed: float, uptime_before, facts: Dict[str, object]) -> bool:
    """Reject a read that still belongs to the process that was just configured."""
    uptime = facts.get("uptime_seconds") if isinstance(facts, dict) else None
    if _uptime_restarted(uptime_before, uptime):
        return True
    return elapsed >= REBOOT_WAIT_SECONDS


def field_profile_gaps(info: Dict[str, object]) -> List[str]:
    """Names of field-profile fields that are not already at the required value."""
    gaps = []
    if info.get("region") != LORA_REGION:
        gaps.append("region")
    if info.get("role") != "CLIENT":
        gaps.append("role")
    if info.get("broadcast_secs") != FIELD_POSITION_BROADCAST_SECS:
        gaps.append("broadcast")
    if info.get("smart") is not True:
        gaps.append("smart")
    if info.get("smart_interval") != FIELD_SMART_MIN_INTERVAL_SECS:
        gaps.append("smart_interval")
    if info.get("smart_distance") != FIELD_SMART_MIN_DISTANCE_M:
        gaps.append("smart_distance")
    if info.get("gps_update") != FIELD_GPS_UPDATE_SECS:
        gaps.append("gps_update")
    if not info.get("field_channel_present") or not info.get("field_channel_psk_ok"):
        gaps.append("channel")
    if (
        info.get("field_channel_present")
        and info.get("field_channel_precision") != FIELD_CHANNEL_POSITION_PRECISION
    ):
        gaps.append("channel_position")
    if info.get("primary_position_precision") != 0:
        gaps.append("primary_position")
    return gaps


def _label(model: str, long_name: str, usb: Dict[str, str]) -> str:
    if long_name:
        return long_name
    if model:
        return model
    return usb.get("product") or usb.get("manufacturer") or "Radio"


def describe(device: Dict[str, object]) -> str:
    """Spanish sentence for the dashboard card."""
    port = device.get("port") or ""
    status = device.get("status") or ""
    model = str(device.get("model") or "")
    node_id = str(device.get("node_id") or "")
    label = _label(model, str(device.get("long_name") or ""), device.get("usb") or {})
    who = f"{label} ({node_id})" if node_id else label
    if status == "identifying":
        return f"Radio en {port} ({label}). Identificando…"
    if status == "bootloader":
        return f"{label} en {port} está en modo de flasheo y no está en marcha."
    if status == "silent":
        return f"{label} en {port} no responde. No se puede configurar desde aquí."
    if status == "no_gnss":
        return f"{who} en {port} no trae GPS. No sirve como reportero."
    if status == "unknown_gnss":
        return f"{who} en {port}. No reconozco si este modelo trae GPS, así que no lo configuro."
    if status == "needs_config":
        return (
            f"{who} en {port} tiene GPS. "
            f"¿Configurarlo para reportar? Región {LORA_REGION}, rol CLIENT, "
            f"posición cada {FIELD_POSITION_BROADCAST_SECS} s, "
            f"difusión inteligente {FIELD_SMART_MIN_INTERVAL_SECS} s"
            f"/{FIELD_SMART_MIN_DISTANCE_M} m, GPS cada {FIELD_GPS_UPDATE_SECS} s. "
            f"Canal secundario {FIELD_CHANNEL_NAME} (clave pública) con la posición precisa; "
            "el canal principal deja de enviar posición. "
            "No cambia el nombre del nodo ni los demás canales."
        )
    if status == "reverted":
        return FIRMWARE_REVERTED_INTERVALS
    if status == "applying":
        return f"Configurando {who}…"
    if status == "ready":
        return f"{who} en {port} ya está listo para reportar."
    if status == "error":
        detail = device.get("error") or "falló la escritura"
        return f"No se pudo configurar {who} en {port}: {detail}"
    return f"Radio en {port}."


def _public_view(device: Dict[str, object]) -> Dict[str, object]:
    return {
        "port": device.get("port") or "",
        "status": device.get("status") or "",
        "message": describe(device),
        "model": device.get("model") or "",
        "node_id": device.get("node_id") or "",
        "has_gnss": device.get("has_gnss"),
        "can_apply": device.get("status") in ("needs_config", "error", "reverted"),
    }


def default_list_ports() -> List[str]:
    found = []
    for pattern in ("/dev/ttyACM*", "/dev/ttyUSB*"):
        found.extend(sorted(glob.glob(pattern)))
    return found


def _usb_from_sysfs(start: Path) -> Dict[str, str]:
    """Read idVendor from a tty device symlink.

    ``/sys/class/tty/<port>/device`` points at the USB interface. The vendor
    files live on the parent USB device, and ``Path.parent`` does not follow
    that symlink, so resolve it before walking up.
    """
    info = {"vendor": "", "product_id": "", "product": "", "manufacturer": ""}
    try:
        current = start.resolve()
    except OSError:
        return info
    for _ in range(8):
        vendor = current / "idVendor"
        if vendor.is_file():
            info["vendor"] = vendor.read_text(encoding="utf-8", errors="replace").strip().lower()
            for key, filename in (
                ("product_id", "idProduct"),
                ("product", "product"),
                ("manufacturer", "manufacturer"),
            ):
                path = current / filename
                if path.is_file():
                    info[key] = path.read_text(encoding="utf-8", errors="replace").strip()
            if info["product_id"]:
                info["product_id"] = info["product_id"].lower()
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return info


def default_read_usb(port: str) -> Dict[str, str]:
    """Vendor and product strings from sysfs. Empty when the port has none."""
    info = _usb_from_sysfs(Path("/sys/class/tty") / os.path.basename(port) / "device")
    info["port"] = port
    return info


def _same_port(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return os.path.realpath(left) == os.path.realpath(right)


def _enum_name(value, loaders) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    number = int(value)
    for loader in loaders:
        try:
            enum = loader()
            return enum.Name(number)
        except Exception:
            continue
    return str(number)


def _region_enum():
    try:
        from meshtastic.protobuf import config_pb2
    except ImportError:
        from meshtastic import config_pb2
    return config_pb2.Config.LoRaConfig.RegionCode


def _role_enum():
    try:
        from meshtastic.protobuf import config_pb2
    except ImportError:
        from meshtastic import config_pb2
    return config_pb2.Config.DeviceConfig.Role


def _hardware_enum():
    try:
        from meshtastic.protobuf import mesh_pb2
    except ImportError:
        from meshtastic import mesh_pb2
    return mesh_pb2.HardwareModel


def region_name(value) -> str:
    return _enum_name(value, (_region_enum,))


def role_name(value) -> str:
    return _enum_name(value, (_role_enum,))


def hardware_name(value) -> str:
    return _enum_name(value, (_hardware_enum,))


class RadioSession:
    """What a probed radio must provide. Tests supply their own."""

    def read(self) -> Dict[str, object]:
        raise NotImplementedError

    def apply_field_profile(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        return None


_wait_patch_lock = threading.Lock()
_wait_patch_depth = 0
_wait_patch_original = None


def _install_short_wait() -> None:
    """Cap the library's hardcoded connect wait while a field probe is open."""
    global _wait_patch_depth, _wait_patch_original
    from meshtastic.mesh_interface import MeshInterface

    def limited(radio, timeout=30.0):
        return _wait_patch_original(radio, FIELD_PROBE_TIMEOUT)

    with _wait_patch_lock:
        if _wait_patch_depth == 0:
            _wait_patch_original = MeshInterface._waitConnected
            MeshInterface._waitConnected = limited
        _wait_patch_depth += 1


def _remove_short_wait() -> None:
    global _wait_patch_depth
    from meshtastic.mesh_interface import MeshInterface

    with _wait_patch_lock:
        _wait_patch_depth -= 1
        if _wait_patch_depth <= 0:
            _wait_patch_depth = 0
            if _wait_patch_original is not None:
                MeshInterface._waitConnected = _wait_patch_original


class _MeshtasticSession(RadioSession):
    """Short-lived serial session. The wait for a silent port is capped."""

    def __init__(self, port: str):
        self.port = port
        self.iface = None
        self.node = None

    def read(self) -> Dict[str, object]:
        import meshtastic.serial_interface

        _install_short_wait()
        try:
            self.iface = meshtastic.serial_interface.SerialInterface(devPath=self.port)
        finally:
            _remove_short_wait()
        info = self.iface.getMyNodeInfo() or {}
        user = info.get("user") or {}
        self.node = self.iface.getNode("^local")
        position = self.node.localConfig.position
        metrics = info.get("deviceMetrics") or {}
        uptime = metrics.get("uptimeSeconds") if isinstance(metrics, dict) else None
        if isinstance(uptime, bool) or not isinstance(uptime, (int, float)):
            uptime = None
        self._last_uptime = uptime
        facts = {
            "node_id": user.get("id") or "",
            "long_name": user.get("longName") or "",
            "hw_model": hardware_name(user.get("hwModel")),
            "role": role_name(self.node.localConfig.device.role),
            "region": region_name(self.node.localConfig.lora.region),
            "broadcast_secs": int(position.position_broadcast_secs),
            "smart": bool(position.position_broadcast_smart_enabled),
            "smart_interval": int(position.broadcast_smart_minimum_interval_secs),
            "smart_distance": int(position.broadcast_smart_minimum_distance),
            "gps_update": int(position.gps_update_interval),
            "uptime_seconds": uptime,
        }
        facts.update(channel_status(getattr(self.node, "channels", None)))
        return facts

    def apply_field_profile(self) -> Dict[str, object]:
        """Write the profile, then read it back after the firmware reboot.

        The returned dict is the post-reboot read. Callers compare
        ``broadcast_secs`` and ``smart_interval`` with the 60 s / 15 s profile.
        """
        if self.node is None:
            raise RuntimeError("radio config was not read")
        uptime_before = getattr(self, "_last_uptime", None)
        apply_field_profile_to_node(self.node)
        self.close()
        return self._read_after_reboot(uptime_before)

    def _read_after_reboot(self, uptime_before) -> Dict[str, object]:
        """Read again only after the firmware has rebooted.

        The 3600 s / 300 s floors are applied when NodeDB starts, 7 s after
        the commit. A read before that still reports the 60 s / 15 s just
        written. Accept the sample once uptimeSeconds has started over, or
        once 10 s have passed.
        """
        started = time.monotonic()
        deadline = started + 40
        last_error: Optional[BaseException] = None
        while time.monotonic() < deadline:
            try:
                facts = self.read()
            except Exception as exc:
                last_error = exc
                self.close()
                time.sleep(2)
                continue
            if _read_is_after_reboot(time.monotonic() - started, uptime_before, facts):
                return facts
            self.close()
            time.sleep(2)
        detail = last_error if last_error is not None else "reboot was not observed"
        raise RuntimeError(f"radio did not answer after reboot: {detail}")

    def close(self) -> None:
        if self.iface is not None:
            try:
                self.iface.close()
            except Exception:
                logger.debug("closing field radio %s failed", self.port, exc_info=True)
            self.iface = None


def _status_after_read(usb: Dict[str, str], info: Dict[str, object]) -> str:
    has_gnss = model_has_gnss(str(info.get("hw_model") or ""), usb.get("product") or "")
    if has_gnss is False:
        return "no_gnss"
    if has_gnss is None:
        return "unknown_gnss"
    if field_profile_gaps(info):
        return "needs_config"
    return "ready"


class FieldUsbService:
    """Watch USB serial ports other than the gateway radio."""

    def __init__(
        self,
        serial_port: str = SERIAL_PORT,
        list_ports: Optional[Callable[[], List[str]]] = None,
        read_usb: Optional[Callable[[str], Dict[str, str]]] = None,
        open_radio: Optional[Callable[[str], RadioSession]] = None,
    ):
        self.serial_port = serial_port
        self._list_ports = list_ports or default_list_ports
        self._read_usb = read_usb or default_read_usb
        self._open_radio = open_radio or _MeshtasticSession
        self._lock = threading.Lock()
        self._states: Dict[str, Dict[str, object]] = {}
        self._gens: Dict[str, int] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="field-usb", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def snapshot(self) -> List[Dict[str, object]]:
        with self._lock:
            return [_public_view(item) for item in self._states.values()]

    def poll_once(self) -> None:
        live = []
        for port in self._list_ports():
            if _same_port(port, self.serial_port):
                continue
            usb = self._read_usb(port)
            if not looks_like_radio(usb):
                continue
            live.append(port)
            signature = (usb.get("vendor"), usb.get("product_id"), usb.get("product"))
            with self._lock:
                current = self._states.get(port)
            if current and current.get("usb_signature") == signature and current.get("probed"):
                continue
            if is_bootloader(usb):
                self._store(self._shell(port, usb, signature, "bootloader", probed=True))
                continue
            self._store(self._shell(port, usb, signature, "identifying", probed=False))
            self._probe(port, usb, signature)
        with self._lock:
            for port in list(self._states):
                if port not in live:
                    self._gens[port] = self._gens.get(port, 0) + 1
                    del self._states[port]

    def configure(self, port: str) -> Dict[str, object]:
        """Write the field profile. Refuses the gateway port and a radio that is not waiting."""
        if not port or _same_port(port, self.serial_port) or not port.startswith("/dev/tty"):
            return {"ok": False, "error": "puerto no permitido", "device": None}
        with self._lock:
            current = self._states.get(port)
            if current is None or current.get("status") not in (
                "needs_config",
                "error",
                "reverted",
            ):
                return {"ok": False, "error": "no hay nada que configurar", "device": None}
            current = dict(current)
            current["status"] = "applying"
            self._states[port] = current
        confirmed: Dict[str, object] = {}
        try:
            session = self._open_radio(port)
            try:
                session.read()
                confirmed = session.apply_field_profile()
            finally:
                session.close()
        except Exception as exc:
            logger.warning("field profile write failed on %s: %s", port, exc)
            failed = dict(current)
            failed["status"] = "error"
            failed["error"] = str(exc)
            failed["probed"] = True
            self._store(failed)
            return {"ok": False, "error": str(exc), "device": _public_view(failed)}
        if not isinstance(confirmed, dict):
            confirmed = {}
        broadcast = confirmed.get("broadcast_secs")
        smart_interval = confirmed.get("smart_interval")
        if (
            broadcast != FIELD_POSITION_BROADCAST_SECS
            or smart_interval != FIELD_SMART_MIN_INTERVAL_SECS
        ):
            reverted = dict(current)
            reverted.update(confirmed)
            reverted["status"] = "reverted"
            reverted["error"] = FIRMWARE_REVERTED_INTERVALS
            reverted["probed"] = True
            self._store(reverted)
            logger.warning(
                "Field radio %s on %s kept broadcast %s s and smart minimum %s s",
                reverted.get("node_id"),
                port,
                broadcast,
                smart_interval,
            )
            return {
                "ok": False,
                "error": FIRMWARE_REVERTED_INTERVALS,
                "device": _public_view(reverted),
            }
        ready = dict(current)
        ready.update(
            {
                "status": "ready",
                "probed": True,
                "error": "",
                "role": "CLIENT",
                "region": LORA_REGION,
                "broadcast_secs": FIELD_POSITION_BROADCAST_SECS,
                "smart": True,
                "smart_interval": FIELD_SMART_MIN_INTERVAL_SECS,
                "smart_distance": FIELD_SMART_MIN_DISTANCE_M,
                "gps_update": FIELD_GPS_UPDATE_SECS,
            }
        )
        self._store(ready)
        logger.info("Configured field radio %s on %s", ready.get("node_id"), port)
        return {"ok": True, "error": "", "device": _public_view(ready)}

    def _bump(self, port: str) -> int:
        with self._lock:
            gen = self._gens.get(port, 0) + 1
            self._gens[port] = gen
            return gen

    def _store_current(self, port: str, gen: int, state: Dict[str, object]) -> None:
        """Drop a result from a probe that was abandoned or whose radio unplugged."""
        with self._lock:
            if self._gens.get(port) != gen:
                return
            self._states[port] = state

    def _probe(self, port: str, usb: Dict[str, str], signature) -> None:
        gen = self._bump(port)
        outcome: Dict[str, object] = {}

        def work() -> None:
            try:
                session = self._open_radio(port)
                try:
                    outcome["info"] = session.read()
                finally:
                    session.close()
            except Exception as exc:
                outcome["error"] = exc

        worker = threading.Thread(target=work, name="field-usb-probe", daemon=True)
        worker.start()
        worker.join(FIELD_PROBE_TIMEOUT + 2)
        if worker.is_alive():
            # The serial library can sit past its own timeout. Drop this
            # attempt so the scan keeps moving. A late result is ignored.
            abandoned = self._bump(port)
            logger.info("Field radio %s probe stuck; leaving it unanswered", port)
            silent = self._shell(port, usb, signature, "silent", probed=True)
            silent["error"] = "sin respuesta"
            self._store_current(port, abandoned, silent)
            return
        if "error" in outcome:
            logger.info("Field radio %s did not answer: %s", port, outcome["error"])
            silent = self._shell(port, usb, signature, "silent", probed=True)
            silent["error"] = str(outcome["error"])
            self._store_current(port, gen, silent)
            return
        info = outcome.get("info")
        if not isinstance(info, dict):
            silent = self._shell(port, usb, signature, "silent", probed=True)
            silent["error"] = "sin datos"
            self._store_current(port, gen, silent)
            return
        has_gnss = model_has_gnss(str(info.get("hw_model") or ""), usb.get("product") or "")
        state = self._shell(port, usb, signature, _status_after_read(usb, info), probed=True)
        state.update(info)
        state["has_gnss"] = has_gnss
        state["model"] = info.get("hw_model") or state["model"]
        self._store_current(port, gen, state)
        logger.info(
            "Field radio %s on %s status %s gnss %s",
            state.get("node_id"),
            port,
            state["status"],
            has_gnss,
        )

    def _shell(self, port, usb, signature, status, probed: bool) -> Dict[str, object]:
        has_gnss = model_has_gnss(usb.get("product") or "", usb.get("manufacturer") or "")
        return {
            "port": port,
            "usb": usb,
            "usb_signature": signature,
            "status": status,
            "probed": probed,
            "model": usb.get("product") or "",
            "long_name": "",
            "node_id": "",
            "has_gnss": has_gnss if status != "identifying" else None,
            "error": "",
        }

    def _store(self, state: Dict[str, object]) -> None:
        with self._lock:
            self._states[str(state["port"])] = state

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                logger.exception("field usb scan failed")
            self._stop.wait(FIELD_USB_SCAN_SECONDS)
