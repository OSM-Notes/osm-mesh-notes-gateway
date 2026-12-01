# Arquitectura del Sistema

Documento alineado con el código en `src/gateway/` y con [`spec.md`](spec.md).

## Visión General

El gateway convierte reportes Meshtastic (`#osmnote`) en notas de OpenStreetMap. Corre en una Raspberry Pi con un dispositivo Meshtastic por USB, cola SQLite store-and-forward y worker periódico.

```
Meshtastic USB ──► MeshtasticSerial ──► Gateway ──► CommandProcessor
                         │                  │              │
                    POSITION_APP       NotificationMgr   Database
                         │                  ▲              │
                   PositionCache            │         OSMWorker ──► OSM Notes API
                                            │              │
                                       (DM ACK/Q→Note)  Geocoding (Nominatim)
```

## Componentes

### 1. MeshtasticSerial (`meshtastic_serial.py`)

Comunicación real vía `meshtastic.serial_interface` + pubsub:

- Temas: `meshtastic.receive.text`, `.position`, `.receive` (fallback)
- Normaliza `node_id` a forma canónica `!` + 8 hex
- Actualiza `PositionCache` **solo** en paquetes de posición
- En mensajes de texto adjunta lat/lon desde cache o, si no hay, desde `node_info` (marcando `position_source`)
- Configura rol del gateway a `CLIENT_MUTE`
- Aplica `LORA_REGION` (default `ANZ`) al radio USB
- Si el USB parece un T-Echo (no el Heltec típico del gateway), fija `position_broadcast_secs=60` en ese radio; con Heltec no hace nada
- `send_dm` / `send_broadcast`
- Cada 60 s escribe un heartbeat local (nonce 0) y espera respuesta del propio radio. Si no contesta, el proceso termina. systemd resetea ese USB y lo arranca de nuevo. El silencio de la malla no dispara esto.

### 1b. FieldUsb (`field_usb.py`)

Vigila un segundo puerto USB. No abre `SERIAL_PORT`. Si el aparato trae GNSS y el operador confirma en el tablero, escribe el perfil de campo (`CLIENT`, región, posición cada 60 s, canal secundario `osmnotes`). Si la lectura se queda colgada, la abandona y sigue escaneando. El radio del puesto solo se revisa: si falta `osmnotes`, el tablero avisa y el canal se agrega con `scripts/configurar_canal_gateway.sh`. El detalle está en spec §5.2.

### 2. PositionCache (`position_cache.py`)

Cache en memoria + tabla `position_cache` (última posición por nodo). La edad (`get_age`) usa `received_at` del último POSITION. No debe refrescarse al reutilizar coordenadas en un texto. El rastro de 6 h para el mapa es otra lista, solo en memoria: no se escribe en SQLite y desaparece al reiniciar. De ese rastro sale, cuando el tramo es un acercamiento a pie claro, la frase de llegada que se guarda en `notes.approach_text`. El pin de la nota no se desplaza.

### 3. CommandProcessor (`commands.py`)

Hashtags, GPS, dedupe, rate limit, i18n. Ver lista completa en `spec.md` §9.

### 4. Database (`database.py`)

SQLite con WAL + `synchronous=FULL`. Tablas: `notes` (con `reporter_alias` y `approach_text` copiados al crear), `position_cache`, `user_preferences` (idioma y alias), `system_state`. El tablero HTTP lee esas tablas y el rastro en memoria, y muestra la frase de llegada junto al texto. Si hay un archivo PMTiles de OpenMapTiles, lo sirve en `/maps/area.pmtiles`.

### 5. OSMWorker (`osm_worker.py`)

POST a OSM Notes, rate limit 3 s. Un fallo de red deja la nota `pending` y se reintenta en el ciclo siguiente. Un rechazo definitivo de la API marca `last_error` con `intento n/N` y, en el intento final, sale de la pasada.

### 6. NotificationManager (`notifications.py`)

ACKs, anti-spam, split de mensajes largos, Q→Note, notificaciones de fallo.

### 7. Gateway (`main.py`)

Orquesta serial + worker 30 s + corrección NTP + broadcast diario opcional.

**Envío inmediato**: reclama la fila (`pending` → `sending`) y hace un solo POST. El worker usa el mismo reclamo, así que los dos hilos no crean dos notas. Si OK, ACK success y `notified_sent=1` (evita doble Q→Note). Si el proceso muere a mitad del POST, al arrancar esa fila vuelve a `pending`.

## Flujo `#osmnote`

```
POSITION_APP → PositionCache.update(received_at=now)
     …
TEXT #osmnote → CommandProcessor
  → validar GPS por edad del cache (sin refrescar received_at)
  → dedupe → create_note(pending)
  → intentar OSM inmediato
      OK  → sent + ACK success + notified_sent=1
      FAIL → pending + ACK queued
Worker 30s → process_pending → Q→Note si notified_sent=0
```

## Validación GPS

- `POS_GOOD = 15s`, `POS_MAX = 120s`
- Sin GPS / >120s → rechazo
- 15–120s → `[posición aproximada]`
- Solo `node_info` → aproximada, sin escribir cache

## Deduplicación

Mismo `node_id` + texto normalizado + coords ~4 decimales + bucket 120 s.

## Threading

1. Main (señales + loop)
2. Callbacks Meshtastic (pubsub)
3. Worker daemon (cola / notificaciones / NTP / broadcast)

SQLite con timeout; PositionCache compartido (escrituras de posición solo desde handler de POSITION).

## Configuración

`.env` en `/var/lib/lora-osmnotes/.env` o raíz del proyecto. Constantes en `config.py`. Ver `spec.md` §18 y `.env.example`.
