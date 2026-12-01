#!/bin/bash
# Check the gateway radio's public primary channel and the secondary osmnotes channel.
# Usage: sudo ./verificar_canal.sh
#
# Channel 0 stays the public preset (empty name or LongFast, key AQ==) so the
# frequency slot does not change. Positions go out on secondary osmnotes
# (public key AQ==, position precision 32). Channel 0 position precision is 0.
# After a reboot, position_broadcast_secs stays 60 and the smart minimum stays 15.
# 3600 and 300 mean the firmware still treats the position channel as default.

set -euo pipefail

PORT="${SERIAL_PORT:-/dev/ttyACM0}"
if [ -f /var/lib/lora-osmnotes/.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /var/lib/lora-osmnotes/.env
  set +a
  PORT="${SERIAL_PORT:-$PORT}"
fi

MESHTASTIC="${MESHTASTIC_BIN:-meshtastic}"
if [ -x /opt/lora-osmnotes/bin/meshtastic ]; then
  MESHTASTIC=/opt/lora-osmnotes/bin/meshtastic
fi

echo "=== Verificación de canal Meshtastic ==="
echo "Puerto: ${PORT}"
echo ""
echo "Deteniendo servicio gateway temporalmente..."
sudo systemctl stop lora-osmnotes || true
sleep 2

echo ""
echo "Canales e intervalos del radio en ${PORT}:"
echo "=========================================="
sudo "$MESHTASTIC" --port "$PORT" --info 2>&1 | grep -A 80 -E "Channels:|Position:" | head -120

echo ""
echo "Reiniciando servicio gateway..."
sudo systemctl start lora-osmnotes || true
sleep 2

echo ""
echo "=== Qué tiene que coincidir ==="
echo "- Canal 0: público (nombre vacío o LongFast), clave AQ==. No lo renombres."
echo "- Canal secundario osmnotes, clave AQ== (pública, no es secreta)."
echo "- position_precision de osmnotes = 32."
echo "- position_precision del canal 0 = 0."
echo "- Tras reiniciar: position_broadcast_secs = 60 y mínimo inteligente = 15."
echo "- Si al reiniciar quedan 3600 y 300, la posición sigue saliendo por el canal por defecto."
echo ""
echo "En el puesto, si falta osmnotes: sudo bash scripts/configurar_canal_gateway.sh"
echo "En un T-Echo, la ficha del tablero o la app (Canales → agregar → osmnotes → AQ==)."
