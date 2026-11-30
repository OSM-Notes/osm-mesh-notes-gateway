#!/bin/bash
# Reset the USB device behind the gateway serial port.
# systemd runs this as root from ExecStopPost (+ prefix). Reopening the tty
# is not enough after a CP2102 EPIPE: the device itself has to be reset.
# A missing radio is normal. Always exit 0 so the service can start again.

set -u

# The service unit sets PATH to the venv only. ExecStopPost inherits that,
# so grep, cut and the rest are missing unless this script restores them.
export PATH="/usr/sbin:/usr/bin:/sbin:/bin"

DATA_DIR="${DATA_DIR:-/var/lib/lora-osmnotes}"
ENV_FILE="${DATA_DIR}/.env"
SYSFS="${RESET_USB_SYSFS:-/sys}"
PORT="${SERIAL_PORT:-}"

if [ -z "$PORT" ] && [ -f "$ENV_FILE" ]; then
  PORT=$(grep -E '^[[:space:]]*SERIAL_PORT=' "$ENV_FILE" | tail -1 | cut -d= -f2- | tr -d '"' | tr -d "'")
fi
PORT="${PORT:-/dev/ttyACM0}"

if [ ! -e "$PORT" ]; then
  echo "lora-osmnotes-reset-usb: $PORT is absent"
  exit 0
fi

port_name=$(basename "$PORT")
tty_link="${SYSFS}/class/tty/${port_name}/device"
if [ ! -e "$tty_link" ]; then
  echo "lora-osmnotes-reset-usb: no sysfs device for $PORT"
  exit 0
fi

node=$(readlink -f "$tty_link")
usb_device=""
for _ in 1 2 3 4 5 6; do
  if [ -f "${node}/idVendor" ]; then
    usb_device=$node
    break
  fi
  parent=$(dirname "$node")
  if [ "$parent" = "$node" ]; then
    break
  fi
  node=$parent
done

if [ -z "$usb_device" ]; then
  echo "lora-osmnotes-reset-usb: $PORT is not a USB device"
  exit 0
fi

vendor=$(cat "${usb_device}/idVendor")
product=$(cat "${usb_device}/idProduct")
echo "lora-osmnotes-reset-usb: resetting ${usb_device} (${vendor}:${product}) for ${PORT}"

if [ "${RESET_USB_DRY_RUN:-}" = "1" ]; then
  echo "lora-osmnotes-reset-usb: dry run, not writing sysfs"
  exit 0
fi

# USBDEVFS_RESET is what brings a wedged CP2102 back. Toggling authorized
# re-enumerates the tty but the radio can still ignore the Meshtastic handshake.
if command -v usbreset >/dev/null 2>&1 && [ -f "${usb_device}/busnum" ]; then
  bus=$(cat "${usb_device}/busnum")
  dev=$(cat "${usb_device}/devnum")
  usb_node=$(printf "/dev/bus/usb/%03d/%03d" "$bus" "$dev")
  if usbreset "$usb_node"; then
    exit 0
  fi
fi

if [ -f "${usb_device}/authorized" ]; then
  echo 0 > "${usb_device}/authorized" || true
  sleep 1
  echo 1 > "${usb_device}/authorized" || true
  exit 0
fi

name=$(basename "$usb_device")
driver="${SYSFS}/bus/usb/drivers/usb"
if [ -e "${driver}/unbind" ]; then
  echo "$name" > "${driver}/unbind" || true
  sleep 1
  echo "$name" > "${driver}/bind" || true
fi
exit 0
