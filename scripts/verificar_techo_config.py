#!/usr/bin/env python3
"""Script to check T-Echo configuration and position status."""

import sys
import os
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

try:
    import meshtastic.serial_interface
    from pubsub import pub
except ImportError:
    print("ERROR: meshtastic library not available. Install with: pip install meshtastic")
    sys.exit(1)

import logging

# Configure logging
logging.basicConfig(level=logging.DEBUG, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def find_techo_nodes(interface):
    """Find all T-Echo nodes in the mesh."""
    techo_nodes = []

    print("\n=== Searching for T-Echo devices ===")
    nodes = interface.nodes
    print(f"Total nodes in mesh: {len(nodes)}")

    for node_num, node_info in nodes.items():
        user_info = node_info.get("user", {})
        hw_model = user_info.get("hwModel", "")
        node_id = user_info.get("id", "")
        long_name = user_info.get("longName", "")

        is_techo = (
            "T_ECHO" in str(hw_model)
            or "techo" in str(hw_model).lower()
            or "t-echo" in str(hw_model).lower()
            or "lilygo" in str(hw_model).lower()
        )

        if is_techo:
            print(f"\n✓ Found T-Echo: {node_id} ({long_name})")
            techo_nodes.append((node_num, node_id, node_info))
        else:
            print(f"  Node {node_id}: {hw_model}")

    return techo_nodes


def check_node_position(node_num, node_id, node_info):
    """Check position information for a node."""
    print(f"\n=== Position check for {node_id} ===")

    # Check position in nodeinfo
    position_info = node_info.get("position")
    if position_info:
        print(f"✓ Position found in nodeinfo:")
        print(f"  Keys: {list(position_info.keys())}")

        if "latitudeI" in position_info and "longitudeI" in position_info:
            lat_i = position_info.get("latitudeI")
            lon_i = position_info.get("longitudeI")
            if lat_i is not None and lon_i is not None:
                lat = lat_i / 1e7
                lon = lon_i / 1e7
                print(f"  Coordinates: ({lat}, {lon})")

                # Check if position is valid (not 0,0)
                if lat == 0.0 and lon == 0.0:
                    print(f"  ⚠️  WARNING: Position is (0,0) - invalid!")
                else:
                    print(f"  ✓ Position appears valid")
            else:
                print(f"  ⚠️  Position integers are None")
        else:
            print(f"  ⚠️  Position doesn't have latitudeI/longitudeI")

        # Check position time
        pos_time = position_info.get("time")
        if pos_time:
            import time

            age = time.time() - pos_time
            print(f"  Position age: {age:.0f} seconds ({age/60:.1f} minutes)")

        # Check location source
        location_source = position_info.get("locationSource", "")
        print(f"  Location source: {location_source}")
    else:
        print(f"✗ NO position in nodeinfo")

    # Check device metrics
    device_metrics = node_info.get("deviceMetrics")
    if device_metrics:
        uptime = device_metrics.get("uptimeSeconds")
        battery = device_metrics.get("batteryLevel")
        print(f"\nDevice metrics:")
        print(f"  Uptime: {uptime} seconds ({uptime/60:.1f} minutes)")
        print(f"  Battery: {battery}%")
    else:
        print(f"\n⚠️  No device metrics available")


def check_local_config(interface):
    """Check position intervals and the secondary osmnotes channel.

    Firmware 2.7 puts position_broadcast_secs back to 3600 and the smart
    minimum back to 300 when position still leaves on the default channel.
    After a reboot the effective values have to stay at 60 and 15.
    """
    print("\n=== Local node configuration ===")
    try:
        local_node = interface.getNode("^local")
        if hasattr(local_node, "localConfig") and hasattr(local_node.localConfig, "position"):
            pos_config = local_node.localConfig.position
            broadcast = getattr(pos_config, "position_broadcast_secs", None)
            smart = getattr(pos_config, "broadcast_smart_minimum_interval_secs", None)
            distance = getattr(pos_config, "broadcast_smart_minimum_distance", None)
            gps_update = getattr(pos_config, "gps_update_interval", None)
            print(f"Position broadcast interval: {broadcast} seconds")
            print(f"Smart broadcast minimum: {smart} seconds / {distance} m")
            print(f"GPS update interval: {gps_update} seconds")
            if broadcast == 3600 or smart == 300:
                print(
                    "  ⚠️  Intervals look like the firmware floor (3600 s / 300 s). "
                    "Position is still leaving on the default channel. "
                    "Use secondary channel osmnotes, precision 32, and precision 0 on channel 0."
                )
            elif broadcast == 60 and smart == 15:
                print("  ✓ Intervals are the field profile (60 s / 15 s)")
        else:
            print("⚠️  Could not access position config")
        check_local_channels(local_node)
    except Exception as e:
        print(f"⚠️  Error checking local config: {e}")


def check_local_channels(local_node):
    """Report osmnotes, its PSK label, and both position precisions."""
    print("\n=== Channels ===")
    channels = getattr(local_node, "channels", None) or []
    try:
        from gateway.mesh_channel import channel_status, psk_label
    except Exception as exc:
        print(f"⚠️  Could not import channel checks ({exc}). Printing raw names.")
        psk_label = None
        channel_status = None

    found = False
    for index, channel in enumerate(channels):
        settings = getattr(channel, "settings", None)
        name = getattr(settings, "name", "") if settings is not None else ""
        role = getattr(channel, "role", "")
        precision = 0
        module = getattr(settings, "module_settings", None) if settings is not None else None
        if module is not None:
            precision = getattr(module, "position_precision", 0)
        label = psk_label(getattr(settings, "psk", b"")) if psk_label else "n/a"
        slot = getattr(channel, "index", index)
        print(
            f"  Index {slot}: role={role} name={name!r} psk={label} position_precision={precision}"
        )
        if name == "osmnotes":
            found = True
    if channel_status is not None:
        status = channel_status(channels)
        if status["field_channel_present"] and status["field_channel_psk_ok"]:
            precision = status["field_channel_precision"]
            primary = status["primary_position_precision"]
            if precision == 32 and primary == 0:
                print(
                    "  ✓ osmnotes is present with the public key, precision 32; channel 0 precision is 0"
                )
            else:
                print(
                    f"  ⚠️  osmnotes precision={precision} (want 32), "
                    f"channel 0 precision={primary} (want 0)"
                )
        else:
            print("  ⚠️  Secondary channel osmnotes with the public key (AQ==) is missing")
    elif not found:
        print("  ⚠️  No channel named osmnotes")


def main():
    """Main function."""
    serial_port = os.getenv("SERIAL_PORT", "/dev/ttyACM0")

    print(f"Connecting to Meshtastic device at {serial_port}...")
    try:
        interface = meshtastic.serial_interface.SerialInterface(
            devPath=serial_port,
            noProto=False,
            connectNow=True,
        )
        print("✓ Connected")
    except Exception as e:
        print(f"✗ Failed to connect: {e}")
        return 1

    try:
        # Wait a bit for node info to populate
        import time

        print("\nWaiting 3 seconds for node info to populate...")
        time.sleep(3)

        # Check local config
        check_local_config(interface)

        # Find T-Echo nodes
        techo_nodes = find_techo_nodes(interface)

        if not techo_nodes:
            print("\n⚠️  No T-Echo devices found in mesh")
            print("\nAll nodes:")
            for node_num, node_info in interface.nodes.items():
                user_info = node_info.get("user", {})
                print(
                    f"  - {user_info.get('id', 'unknown')}: {user_info.get('hwModel', 'unknown')}"
                )
        else:
            # Check each T-Echo
            for node_num, node_id, node_info in techo_nodes:
                check_node_position(node_num, node_id, node_info)

        print("\n=== Summary ===")
        print(
            "Field position goes out on secondary channel osmnotes (public key AQ==, precision 32)."
        )
        print("Channel 0 stays the public preset and its position precision is 0.")
        print("After a reboot, broadcast must still be 60 s and the smart minimum 15 s.")
        print(
            "3600 s and 300 s mean the firmware reverted the intervals: the position channel is still default."
        )
        print("See scripts/como_verificar_canal_t-echo.md")

    finally:
        interface.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
