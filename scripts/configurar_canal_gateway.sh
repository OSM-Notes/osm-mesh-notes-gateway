#!/bin/bash
# Add the secondary osmnotes channel on the gateway radio (Heltec, SERIAL_PORT).
#
# The running service owns that port, so this script stops it, uses the
# Meshtastic CLI, and starts it again. It does not rename channel 0 or the
# node: channel 0 stays the public preset so the frequency slot does not
# change. The key is the public Default key (AQ==). It is not a secret.
#
# The gateway process only warns when the channel is missing. It does not
# write the channel by itself.
#
# Usage: sudo bash scripts/configurar_canal_gateway.sh

set -euo pipefail

PORT="${SERIAL_PORT:-/dev/ttyACM0}"
NAME="${FIELD_CHANNEL_NAME:-osmnotes}"

for env_file in /var/lib/lora-osmnotes/.env .env; do
  if [ -f "$env_file" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$env_file"
    set +a
    break
  fi
done

PORT="${SERIAL_PORT:-$PORT}"
NAME="${FIELD_CHANNEL_NAME:-$NAME}"

# Same names as gateway.config._MODEM_PRESET_NAMES (DisplayFormatters.cpp, firmware 2.7.26).
PRESET_NAMES="shortturbo shortslow shortfast mediumslow mediumfast longslow longfast longturbo longmod"
NAME_FOLDED=$(printf '%s' "$NAME" | tr '[:upper:]' '[:lower:]')
if [ -z "$NAME_FOLDED" ] || printf ' %s ' "$PRESET_NAMES" | grep -F -q " ${NAME_FOLDED} "; then
  echo "FIELD_CHANNEL_NAME must not be empty or a modem preset name (got: ${NAME:-empty})." >&2
  exit 1
fi

MESHTASTIC="${MESHTASTIC_BIN:-meshtastic}"
if [ -x /opt/lora-osmnotes/bin/meshtastic ]; then
  MESHTASTIC=/opt/lora-osmnotes/bin/meshtastic
fi

if ! command -v "$MESHTASTIC" >/dev/null 2>&1 && [ ! -x "$MESHTASTIC" ]; then
  echo "meshtastic CLI not found. Set MESHTASTIC_BIN or install the gateway venv." >&2
  exit 1
fi

restart_service() {
  if command -v systemctl >/dev/null 2>&1; then
    sudo systemctl start lora-osmnotes || true
  fi
}
trap restart_service EXIT

echo "Stopping lora-osmnotes so the CLI can use ${PORT}"
if command -v systemctl >/dev/null 2>&1; then
  sudo systemctl stop lora-osmnotes || true
  sleep 2
fi

info() {
  "$MESHTASTIC" --port "$PORT" --info
}

echo "Reading channels"
INFO="$(info || true)"

if printf '%s\n' "$INFO" | grep -F "\"name\": \"${NAME}\"" >/dev/null 2>&1 \
  || printf '%s\n' "$INFO" | grep -F "name: ${NAME}" >/dev/null 2>&1; then
  echo "Channel ${NAME} is already present"
else
  echo "Adding secondary channel ${NAME}"
  "$MESHTASTIC" --port "$PORT" --ch-add "$NAME"
  echo "Waiting for the radio to reboot"
  sleep 8
  INFO="$(info || true)"
fi

INDEX="$(printf '%s\n' "$INFO" | awk -v name="$NAME" '
  /Index[[:space:]]+[0-9]+/ {
    idx = $2
    gsub(":", "", idx)
  }
  index($0, "\"" name "\"") || $0 ~ ("name: " name "$") || $0 ~ ("name: " name "[^A-Za-z0-9]") {
    if (idx != "") {
      print idx
      exit
    }
  }
')"

if [ -z "${INDEX}" ] || [ "${INDEX}" = "0" ]; then
  echo "Could not find a secondary index for ${NAME}. Channel 0 was not changed." >&2
  exit 1
fi

echo "Setting the public PSK (default / AQ==) on channel ${INDEX}"
"$MESHTASTIC" --port "$PORT" --ch-index "$INDEX" --ch-set psk default

echo "Channel ${NAME} is on index ${INDEX} with the public key."
echo "Channel 0 and the node name were not changed."
echo "The gateway service will start again when this script exits."
