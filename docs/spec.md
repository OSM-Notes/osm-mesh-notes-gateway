# Especificación del OSM Mesh Notes Gateway

**Estado**: Canónica (refleja el comportamiento implementado en el código).  
**Versión del software**: 1.0.0  
**Fuente de verdad**: este documento + `src/gateway/config.py` para constantes numéricas.

Si la documentación y el código divergen, **actualizar este documento y el código juntos**. La sección 17 resume el MVP histórico (ya no normativo); no incluye el prompt completo de bootstrap.

---

## 1. Propósito

Permitir que personas en terreno (sin Internet) envíen reportes de texto desde una red LoRa mesh (Meshtastic) y que un **gateway en Raspberry Pi** (con Internet intermitente) los convierta en **OSM Notes**.

Prioridades:
- Simplicidad de despliegue
- Robustez store-and-forward
- Privacidad (no es canal de emergencias)

---

## 2. Hardware objetivo

| Rol | Hardware | Notas |
|-----|----------|--------|
| Reporter (campo) | T-Echo (u otro nodo Meshtastic con GNSS) | GPS habilitado; app Meshtastic por BLE |
| Gateway radio | Heltec V3 (u otro Meshtastic USB) | Sin GPS requerido; conectado por USB a la Pi |
| Compute | Raspberry Pi 3+ | Raspberry Pi OS u otro Linux |

**Conexiones**
- Campo: teléfono ↔ BLE ↔ T-Echo ↔ LoRa mesh
- Gateway: Heltec V3 ↔ USB serial ↔ Raspberry Pi ↔ Internet (intermitente) ↔ OSM Notes API

**Rol Meshtastic del gateway**: `CLIENT_MUTE` (envía/recibe, no reenvía tráfico de la mesh).  
**Rol recomendado en nodos móviles**: `CLIENT` (pueden reenviar `#osmXXX` hacia el gateway).

---

## 3. Stack

- Meshtastic sobre LoRa (sin MQTT)
- Python 3.8+ con `meshtastic` (protobuf real, no parser de texto ad-hoc)
- SQLite (cola offline + auditoría + cache GPS + preferencias)
- systemd 24/7
- i18n gettext (`es` por defecto, `en` opcional por nodo)

---

## 4. Alcance

### 4.1 Qué hace
- Recibe paquetes Meshtastic (texto + posición) por USB
- Si el radio USB deja de contestar, el proceso termina para que systemd resetee ese dispositivo y lo arranque de nuevo
- Procesa **solo** comandos/hashtags definidos
- Para `#osmnote`, asocia GPS del emisor y crea/encola una OSM Note
- Store-and-forward si no hay Internet
- Responde por **DM** (ACK, rechazo, comandos informativos)
- Reverse geocoding opcional (Nominatim) en ACKs de éxito
- Atribución del proyecto en el texto de la nota OSM
- Si el rastro reciente es un tramo a pie claro, añade a la nota hacia dónde llegó quien reporta. El pin sigue siendo el GPS de esa persona

### 4.2 Qué no hace
- No es sistema de emergencias
- No procesa texto libre sin hashtag
- No exige etiquetas OSM al usuario
- No integra Ushahidi/uMap
- No usa brújula/orientación del celular

---

## 5. Radio / canal (despliegue de referencia)

- **Región LoRa (Meshtastic)**: **`ANZ`** por defecto.
  - Fuente: [Meshtastic — LoRa Region by Country](https://meshtastic.org/docs/configuration/region-by-country/) → **Colombia = ANZ** (preset Australia & New Zealand, ~915–928 MHz).
  - También listados con ANZ en esa tabla: p. ej. Argentina, Chile, Australia, Nueva Zelanda. **No todo LATAM**: Brasil usa `BR_902`; México y otros pueden diferir — consultar la tabla oficial.
  - Constante / env: `LORA_REGION=ANZ` en `config.py` / `.env`. El gateway intenta aplicar esta región al radio USB al conectar. Los **T-Echo** deben configurarse igual en la app (`LoRa → Region → ANZ`).
  - Otras partes del mundo: cambiar `LORA_REGION` y la app de cada nodo (p. ej. `US`, `EU_868`).
- **Canal 0**: **público** (nombre vacío o `LongFast`, clave `AQ==`) en el despliegue de referencia. No se renombra: el slot de frecuencia sale del nombre del canal principal. Con otro nombre se pierde el alcance de los repetidores públicos. Un `#osmnote` puede seguir llegando por ese canal.
- **Canal secundario `osmnotes`**: clave pública `AQ==` (`FIELD_CHANNEL_PSK=default`; no es secreta) y `position_precision` 32 (`FIELD_CHANNEL_POSITION_PRECISION`). La posición de los nodos de campo sale por aquí. El canal 0 queda con precisión 0, así el firmware no lo toma como canal de posición.
- **Nombre**: `FIELD_CHANNEL_NAME` (por defecto `osmnotes`). Vacío o igual a un preset de módem del firmware 2.7.26 (`ShortTurbo`, `ShortSlow`, `ShortFast`, `MediumSlow`, `MediumFast`, `LongSlow`, `LongFast`, `LongTurbo`, `LongMod`; sin distinguir mayúsculas) aborta el arranque: con la clave pública eso vuelve a ser canal por defecto.

Cualquier nodo en la misma región y en esos canales puede leer y escribir. El gateway solo actúa ante comandos. El nombre del nodo del puesto (`osm-notes-bot`, §15) aparece en la lista de nodos de quien esté en la misma región y frecuencia: es la otra forma de descubrir el gateway, además del anuncio diario (§14).

La ayuda por DM explica los pasos en la app (Canales → agregar → `osmnotes` → clave `AQ==` → posición precisa en ese canal y apagada en el principal). No incluye un enlace `?add=true`. Ese modo existe en las apps recientes, pero en Android 2.7.12 (febrero 2026, [Meshtastic-Android #4606](https://github.com/meshtastic/Meshtastic-Android/issues/4606)) un QR de agregar reemplazaba el canal 0. Sin una prueba nueva en las tiendas de Android e iOS, el enlace no se manda.

### 5.1 Enlace USB con el radio del puesto

El proceso pide respuesta al radio local cada `SERIAL_PROBE_INTERVAL` (60 s), con tope `SERIAL_PROBE_TIMEOUT` (10 s). La sonda es un heartbeat con nonce 0: el firmware contesta con el estado de la cola por el mismo USB y no transmite en la malla. Un nonce 1 sí emitiría un nodeinfo; no se usa. Si ya venía un paquete por el puerto, también cuenta como respuesta.

Que la malla esté en silencio no es un fallo. `getMyNodeInfo()` tampoco sirve: devuelve lo guardado al conectar.

Si la sonda no contesta, o el puerto devuelve error, el proceso sale. `Restart=always` lo vuelve a arrancar. Antes, `ExecStopPost` (como root) resetea el dispositivo USB que está detrás de `SERIAL_PORT`. Reabrir solo el archivo del puerto no recupera un CP2102 cuyo URB de lectura murió con `EPIPE`. Si el puerto no existe al arrancar, el proceso también sale y systemd reintenta.

`SERIAL_PROBE_INTERVAL=0` apaga la sonda. El watchdog de hardware de la Pi es otra cosa: reinicia la placa si se cuelga el sistema, y no detecta este corte.

### 5.2 Segundo USB: radio de campo

Un puerto serie distinto de `SERIAL_PORT` no es el gateway. El servicio lo vigila cada `FIELD_USB_SCAN_SECONDS` (3 s). El radio de `SERIAL_PORT` no se ofrece aquí y sigue en `CLIENT_MUTE`.

Al aparecer un USB de radio, el tablero dice qué es y si sirve como reportero:

| Situación | Qué se muestra |
|-----------|----------------|
| Disco UF2 (`idProduct` `0029` o producto con `UF2`) | En modo de flasheo. No se configura |
| El protocolo no contesta en `FIELD_PROBE_TIMEOUT` (8 s), o la lectura sigue colgada 2 s más | Conectado, no responde. Esa lectura se abandona y el escaneo sigue. No se reintenta hasta desenchufar |
| Modelo conocido sin GNSS (Heltec, T-Deck, Station, Wireless Paper) | No sirve como reportero. Sin botón |
| Modelo desconocido | No se adivina el GPS. Sin botón |
| GNSS (T-Echo, T-Beam, Wireless Tracker, T1000-E) y el perfil ya coincide | Listo. Sin botón |
| GNSS y falta algún valor del perfil | Pregunta. El botón escribe solo si se confirma |

Perfil de campo. No cambia el nombre del nodo, las claves privadas ni los demás canales. El canal 0 conserva su nombre:

| Campo | Valor |
|-------|--------|
| Región | `LORA_REGION` (ANZ por defecto) |
| Rol | `CLIENT` |
| `position_broadcast_secs` | `FIELD_POSITION_BROADCAST_SECS` (60) |
| Difusión inteligente | activa, `FIELD_SMART_MIN_INTERVAL_SECS` (15) / `FIELD_SMART_MIN_DISTANCE_M` (100) |
| `gps_update_interval` | `FIELD_GPS_UPDATE_SECS` (120) |
| Canal secundario | `FIELD_CHANNEL_NAME` (`osmnotes`), clave pública `AQ==`, en el primer índice libre que no sea el 0 |
| `position_precision` de ese canal | `FIELD_CHANNEL_POSITION_PRECISION` (32) |
| `position_precision` del canal 0 | 0 |

Huecos que vuelven a mostrar el botón: `channel` (no está `osmnotes` o la clave no es la pública), `channel_position` (está, pero la precisión no es 32), `primary_position` (el canal 0 no tiene precisión 0).

Si los 8 índices están ocupados, no se escribe nada y la ficha lo dice. La escritura del canal y la de región, rol y posición van en la misma transacción de ajustes cuando el radio la ofrece. Al terminar, el firmware reinicia 7 s después (`DEFAULT_REBOOT_SECONDS`) y solo al arrancar aplica los mínimos de 3600 s y 300 s. La ficha no acepta una lectura de esa ventana: espera a que `uptimeSeconds` vuelva a empezar, o al menos 10 s. Si entonces `position_broadcast_secs` no sigue en 60 o el mínimo inteligente no sigue en 15, muestra «el firmware revirtió los intervalos: revisa el canal».

«Tiene GPS» es el modelo, no un fix. Un error de escritura se puede reintentar desde la misma ficha. Un nodo que solo se oye por la malla no se configura.

El radio del puesto (Heltec, `CLIENT_MUTE`, `SERIAL_PORT`) necesita el mismo `osmnotes` para descifrar las posiciones. Al conectar, si falta, hay un WARNING en el log y un aviso en el tablero. El proceso no lo escribe. El operador corre `scripts/configurar_canal_gateway.sh` (para el servicio, usa la CLI, no renombra el canal 0 ni el nodo).

---

## 6. Experiencia de usuario

1. Encender T-Echo al aire libre 30–60 s (primer fix GNSS)
2. Conectar app Meshtastic por Bluetooth
3. Enviar:

```
#osmnote <mensaje>
```

4. Recibir DM de confirmación / rechazo / cola

Consejo operativo: configurar `#osmnote` en Quick Chat (Append to message).

---

## 7. Validación de ubicación

El GPS y el texto no viajan necesariamente juntos. El gateway mantiene `last_position[node_id]` con el momento de recepción del **paquete POSITION** en el gateway.

### 7.1 Umbrales (`config.py`)

| Constante | Valor | Significado |
|-----------|-------|-------------|
| `POS_GOOD` | 15 s | Posición fresca |
| `POS_MAX` | 120 s | Máxima edad aceptable |

Decisión cerrada: `POS_MAX = 120` (no 60). Motivo: broadcast mínimo de posición Meshtastic ≈ 60 s + latencia mesh.

Ese mínimo de 60 s solo se conserva si la posición no sale por un canal por defecto. En el firmware 2.7.26 probado el 1-dic-2026 en un T-Echo (`2.7.26.54e0d8d`), al arrancar `NodeDB` sube los intervalos cuando el primer canal con `position_precision` distinto de 0 es un canal por defecto (`positionUsesDefaultChannel`):

- `position_broadcast_secs` pasa a un mínimo de 3600 s (12 h si el rol es ROUTER);
- `broadcast_smart_minimum_interval_secs` pasa a un mínimo de 300 s.

`Channels::isDefaultChannel` solo es verdadero si la clave es la pública `AQ==` y el nombre es el del preset (vacío o uno de `ShortTurbo`, `ShortSlow`, `ShortFast`, `MediumSlow`, `MediumFast`, `LongSlow`, `LongFast`, `LongTurbo`, `LongMod`). Un canal llamado `osmnotes` con esa misma clave pública no es canal por defecto, y 60 s y 15 s sobreviven al reinicio. El canal 0 se deja como el preset para no mover el slot de frecuencia.

Esos mínimos se aplican al construir `NodeDB`, no al guardar. El reinicio ocurre 7 s después del commit. Una lectura anterior todavía muestra 60 s y 15 s.

El texto de «canal público» (el rechazo de GPS viejo y el DM de intervalos más lentos que `POS_MAX`) solo se envía si el canal 0 del radio del puesto también es un canal por defecto. Un canal principal con clave propia no lo recibe. `MessageToDict` omite `channel` cuando vale 0; si el paquete no trae la llave, se usa `raw.channel` y, si tampoco está, el índice 0.

Código de esa versión: [`NodeDB.cpp`](https://github.com/meshtastic/firmware/blob/54e0d8d/src/mesh/NodeDB.cpp) (`positionUsesDefaultChannel`) y [`Channels.cpp`](https://github.com/meshtastic/firmware/blob/54e0d8d/src/mesh/Channels.cpp) (`isDefaultChannel`).

### 7.2 Reglas

| Condición | Resultado |
|-----------|-----------|
| Sin posición en cache ni `node_info` usable | Rechazar (sin GPS) |
| Edad > `POS_MAX` | Rechazar (GPS viejo). Primer DM: >2 min. Si esa posición llegó por el índice 0 y el canal 0 del puesto es un canal por defecto, el mismo DM dice que falta `osmnotes`, no solo que el GPS está viejo. Segundo DM, programado y no en el hilo de recepción: hora local de esa posición, edad, coordenadas y enlace OSM |
| `POS_GOOD` < edad ≤ `POS_MAX` | Aceptar + prefijo `[posición aproximada]` |
| edad ≤ `POS_GOOD` | Aceptar normal |
| Precisión conocida peor que `GPS_PRECISION_MAX_METERS` (100 m) | Rechazar. Si el paquete no trae `precision_bits` ni HDOP/PDOP, se acepta igual que antes |
| `precision_bits` = `POSITION_BITS_ALERT` (16) | Rechazar el `#osmnote` con el aviso de 16 bits (celda de ~730 m; en la app, precisión 32). Al oír el primer paquete de ese nodo, una línea en el log y un solo DM. Otro valor de bits desarma el aviso. Sin bits, el aviso no se repite ni se borra |
| Posición solo desde `node_info` (sin POSITION reciente) | Aceptar como aproximada; **no** actualizar cache |

### 7.3 Regla crítica de implementación

**Prohibido** refrescar `received_at` del cache al procesar un mensaje de texto que reutiliza lat/lon cacheados. Eso pondría edad = 0 y anularía `POS_MAX`/`POS_GOOD`.  
La edad solo avanza desde paquetes `POSITION_APP` (o equivalente).

### 7.4 Coordenadas inválidas

Rechazar `(0,0)`, lat fuera de [-90,90], lon fuera de [-180,180].

### 7.5 Arranque reciente del dispositivo

Si `device_uptime` < `DEVICE_UPTIME_RECENT` (120 s) y no hay GPS usable (no hay posición, o la del cache supera `POS_MAX`), el rechazo es `MSG_REJECT_NO_GPS_RECENT_START`, no el genérico de sin GPS o GPS viejo.

- Con `device_uptime` < `DEVICE_UPTIME_GPS_WAIT` (60 s), el texto incluye `wait_time = max(1, DEVICE_UPTIME_GPS_WAIT - uptime)` segundos.
- Entre 60 s y 120 s, el texto pide esperar un poco más a que el GPS se estabilice, sin un número de segundos (ni cero ni negativo).

### 7.6 Bypass de depuración

`GPS_VALIDATION_DISABLED=true` desactiva checks (solo depuración; puede usar posición por defecto de Bogotá). No usar en producción.

### 7.7 Rumbo de llegada

El pin no se mueve. No se usa la brújula del teléfono ni el `ground_track` del GPS. La distancia a ojo no se exige: si falta, la nota se publica igual.

El rastro solo guarda posiciones oídas en el canal `osmnotes` del radio del puesto (el índice que ese radio le dio, no el del T-Echo). Una posición de LongFast sigue en la caché para aceptar o rechazar la nota, y no entra al rastro.

Al crear la nota se mira el rastro en memoria de ese nodo. Hay rumbo solo si el último punto cae a menos de `TRAVEL_CLUSTER_METERS` (15 m) del pin y el tramo hasta el punto anterior que ya está a `TRAVEL_MIN_METERS` (30 m) cumple todo esto:

- La cuerda no pasa de `TRAVEL_MAX_METERS` (200 m). Más lejos es el paseo entero, no la llegada.
- La velocidad de esa cuerda está entre `TRAVEL_MIN_SPEED_MPS` (0,4 m/s) y `TRAVEL_MAX_SPEED_MPS` (3 m/s). Por debajo es deriva del GPS. Por encima no es un acercamiento a pie.
- El tiempo se cuenta hasta entrar en el grupo de puntos quietos (radio 15 m). Quedarse parado a escribir no alarga el tramo ni lo anula.
- Ningún punto del tramo está marcado como salto (`POSITION_JUMP_MIN_METERS` / `POSITION_JUMP_MAX_SECONDS`).

Ocho rumbos, centros cada 45°: N, NE, E, SE, S, SO, O, NO. En inglés: SW, W, NW. La distancia se redondea a 10 m, con las mitades alejándose de cero. La frase queda en `approach_text`, en el idioma del nodo en ese momento, y el POST la inserta antes de la atribución. Un cambio de idioma posterior no la reescribe.

Si el tramo no cumple, `approach_text` queda vacío. No hay rechazo.

La frase no entra en la deduplicación. Dos envíos del mismo texto, en el mismo sitio y en la misma ventana de 120 s, siguen siendo un duplicado aunque el rumbo hubiera cambiado.

En campo, unos 10 pasos (unos 8 m) bastan para que el pin cubra lo que se ve. Más lejos, quien reporta se acerca o escribe en el texto la distancia y el lado. «Izquierda» y «derecha» solo se entienden junto con el sentido de la marcha. Esa costumbre está en `docs/FIELD_CARD.md`, `docs/manuals/terreno.html` y `#osmhelp`. El gateway publica la nota igual.

---

## 8. Deduplicación

Objetivo: evitar reintentos accidentales, **no** colapsar eventos reales distintos.

Duplicado **solo si** coinciden todas:
1. Mismo `node_id`
2. Texto normalizado idéntico (trim + colapsar espacios; incluye prefijo de aproximación si aplica)
3. Ubicación cercana: `ROUND(lat, 4)` y `ROUND(lon, 4)` de SQLite, en la coordenada guardada y en la nueva (`DEDUP_LOCATION_PRECISION` = 4, ~11 m). El redondeo de mitades es alejándose de cero, no el de Python.
4. Mismo bucket temporal: `floor(recv_time / DEDUP_TIME_BUCKET_SECONDS)` con bucket = 120 s

Explícito:
- No deduplicar entre nodos distintos
- No deduplicar si cambia la ubicación (aunque el texto sea igual)

Si es duplicado: no crear nota; sí enviar ACK de duplicado.

---

## 9. Comandos

Todas las respuestas de comandos van por **DM**. En la app, el mensaje enviado al canal puede quedar en «reintento»: un envío a todos no trae acuse de entrega. Cancelarlo no retira la nota. Quien está en terreno sabe que el puesto lo oyó cuando llega el DM («Reporte recibido»).

| Comando | Comportamiento |
|---------|----------------|
| `#osmnote <texto>` | Crear/encolar nota (variantes y atajos abajo) |
| `#osmretry [Q-id]` | Reencolar notas `failed` del mismo nodo |
| `#osmhelp` | Ayuda + tips de configuración |
| `#osmmorehelp` | Ayuda extendida |
| `#osmstatus` | Gateway activo, Internet, cola total/tuyas, enviadas y creadas hoy, último envío, errores en cola |
| `#osmcount` | Notas del nodo: hoy + total |
| `#osmlist [n]` | Últimas n notas pending+sent (default 5, max 20) |
| `#osmqueue` | Cola total y del nodo |
| `#osmnodes` | Nodos conocidos en cache GPS (máx. 20 listados) |
| `#osmlang [es\|en]` | Ver/cambiar idioma del nodo |
| `#osmuser [nombre]` | Ver, fijar o borrar un alias corto. Opcional. No es una cuenta de OSM |

Variantes de nota: `#osmnote`, `#osmnotes`, `#osm-note`, `#osm-notes`, `#osm_note`, `#osm_notes` (word boundary; `#osmnotetest` no cuenta).

Atajos de texto, solo si la primera palabra (o las primeras) coincide: `derrumbe`, `via cerrada`, `puente danado`, `inundacion`, `escombros`, `punto de agua` (y el equivalente en inglés: `landslide`, `road closed`, `damaged bridge`, `flood`, `debris`, `water point`). `Puente agrietado` no es atajo: no empieza por `puente danado`. Se sustituyen por una frase fija en el idioma del nodo y se conserva el resto. Un texto que no empieza por un atajo no cambia. La frase más el detalle no puede pasar de 200 caracteres.

`#osmretry` sin id reencola todas las `failed` de ese nodo. Con id, solo esa. Otro nodo recibe rechazo. La fila vuelve a `pending`, se borra `last_error` y `notified_failed` queda en 0.

`#osmuser` sin argumento muestra el alias. `#osmuser -` lo borra. `#osmuser AngocA` lo fija: 1–16 caracteres, al menos uno alfanumérico, solo letras, números, `_` y `-`. La respuesta dice que ese texto se añadirá a las notas OSM, que son públicas. El valor queda en `user_preferences` y se copia a `notes.reporter_alias` al crear cada nota. Cambiarlo después no reescribe notas ya creadas. Sin alias, el texto de la nota no lleva nombre.

Reglas:
- Solo hashtag sin texto → rechazo “falta texto”
- Texto > `MESHTASTIC_MAX_MESSAGE_LENGTH` (200) → rechazo
- Rate limit por nodo: `USER_RATE_LIMIT_MAX_MESSAGES` = 5 notas creadas en ventana de 60 s. Un rechazo (GPS, texto, coordenadas) o un duplicado no consume cupo
- Texto libre sin comando → **ignore** (sin respuesta)

Chequeo de Internet en `#osmstatus`: HTTP a `https://www.openstreetmap.org` (misma dependencia operativa que el upload).  
Respuesta enriquecida (mesh, sin SSH): cola global y del nodo, notas creadas/enviadas hoy, edad del último envío exitoso, conteo de pendientes con `last_error`, y aviso si `DRY_RUN=true`.  
En `#osmstatus` y en `#osmcount`, «hoy» es el día calendario de `TZ`.

`#osmforget` borra del radio del puesto solo la entrada de quien lo envía, incluida su clave pública. No toca el canal, el nombre del puesto ni los demás nodos. La respuesta sale antes de borrar, para que todavía use la clave que había. Sirve cuando un radio se flasheó y el mensaje directo deja de abrirse. En el T-Echo también hay que borrar el nodo del puesto; si no, conserva la clave vieja. No es un mantenimiento periódico.

---

## 10. Plantillas de mensajes (comportamiento)

Los textos exactos viven en `commands.py` + gettext (`locale/`). Decisiones de producto:

- Aviso de privacidad: *«No envíes datos personales ni emergencias de cualquier tipo.»*
- En ACKs de éxito/cola/duplicado, el aviso se muestra cada 5 notas del nodo (`total % 5 == 0`), no en todos los mensajes, para ahorrar bytes LoRa.
- GPS viejo: el primer DM indica **>2 min** (alineado con `POS_MAX=120`). El segundo DM dice cuándo se oyó esa posición (reloj de `TZ`, igual que `#osmlist`), hace cuánto (con los segundos sobrantes si no llega a una hora), las coordenadas a 5 decimales y un enlace `https://www.openstreetmap.org/?mlat=…&mlon=…#map=18/…` que abre el punto. No hay geocodificación: el rechazo sale sin red. Entre los dos DM hay 3,5 s, la misma pausa que entre partes de un mensaje largo. El rechazo de arranque reciente no lleva este segundo DM.
- ACK de éxito puede incluir línea `📍 Ubicación: …` vía Nominatim si hay red.
- Notas OSM incluyen atribución del proyecto al final del texto. Si hay `approach_text`, el POST lo inserta antes de esa atribución. Si la nota tiene `reporter_alias`, el POST añade una línea `Equipo: …` después. El alias se valida otra vez al enviar; un valor que no cumple el formato no se escribe.
- Mensajes largos se parten en varias DMs (`notifications.split_long_message`). Las partes salen de una en una, con 3,5 s entre ellas, y cada una lleva `[n/N]`.
- La respuesta sale al recibir el comando. `REPLY_QUIET_SECONDS` está en 0. El DM pide acuse para que el radio del puesto repita esa respuesta si el otro no la confirma. Q→Note no forma parte de esa ráfaga.

### 10.1 Flujos `#osmnote`

| Resultado | Tipo interno | ACK |
|-----------|--------------|-----|
| Envío inmediato OK | `osmnote_queued` → success | Nota creada + URL (+ ubicación opcional) |
| Sin Internet / fallo API | `osmnote_queued` → queued | `Q-XXXX` en cola |
| Rechazo | `osmnote_reject` | Motivo (GPS, texto, rate limit, etc.) |
| Duplicado | `osmnote_duplicate` | Ya registrado |
| Error interno al persistir | `osmnote_error` | Error al crear nota |

### 10.2 Notificación Q→Note

Solo cuando una nota estaba `pending`, pasó a `sent`, y `notified_sent == 0`.

Si el envío **inmediato** ya envió ACK de éxito, se marca `notified_sent = 1` para **no** duplicar con Q→Note.

Anti-spam (máx. 3 / minuto / nodo; si se pasa, un resumen que pide `#osmlist`) solo en estas notificaciones Q→Note y en el aviso de reintentos agotados.

Las respuestas de `#osmhelp`, `#osmstatus`, `#osmcount`, `#osmlist`, `#osmqueue`, `#osmnodes`, `#osmlang`, `#osmuser` y los ACK o rechazos del `#osmnote` que el usuario acaba de enviar salen siempre.

---

## 11. Persistencia SQLite

Ruta por defecto: `/var/lib/lora-osmnotes/gateway.db` (`DATA_DIR`).

### 11.1 Tabla `notes`

Campos: `id`, `local_queue_id` (`Q-0001`), `node_id`, `created_at` (UTC), `lat`, `lon`, `text_original`, `text_normalized`, `status` (`pending`|`sending`|`sent`|`failed`), `osm_note_id`, `osm_note_url`, `sent_at`, `last_error`, `notified_sent`, `notified_failed`, `reporter_alias` (copia del alias al crear la nota; vacío si no había), `approach_text` (frase de llegada, vacía si el tramo no era claro; no entra en la deduplicación).

`sending` es el reclamo atómico de un POST en curso. El envío inmediato y el worker solo envían si ese UPDATE cambia una fila. Al arrancar el proceso, las filas que quedaron en `sending` vuelven a `pending`.

`notified_sent` marca el DM de cola a nota. `notified_failed` marca el DM de reintentos agotados. Son independientes.

PRAGMAs: `WAL`, `synchronous=FULL`.

### 11.2 Otras tablas

- `position_cache`: última posición GPS por nodo, de cualquier canal que el puesto haya descifrado. El rastro de las últimas `POSITION_TRAIL_SECONDS` (6 h) vive solo en memoria del proceso, para el mapa y para el rumbo de llegada (§7.7), y solo con posiciones del canal `osmnotes`. No se escribe en la SD y se pierde al reiniciar. Un desplazamiento de al menos `POSITION_JUMP_MIN_METERS` (500 m) en como máximo `POSITION_JUMP_MAX_SECONDS` (120 s) se marca como salto en ese rastro. No rechaza la nota. Un reinicio borra el rastro: las notas nuevas no llevan rumbo hasta que vuelvan a llegar posiciones.
- `user_preferences`: idioma y alias opcional por `node_id`
- `system_state`: broadcast diario, reloj de pared de arranque (`startup_timestamp`)

---

## 12. Worker OSM

- Intervalo: `WORKER_INTERVAL` = 30 s
- Rate limit global: ≥ `OSM_RATE_LIMIT_SECONDS` = 3 s entre POSTs
- Endpoint: `POST` a `OSM_API_URL`. Por defecto `https://api.openstreetmap.org/api/0.6/notes.json`. Para notas de práctica, `https://master.apis.dev.openstreetmap.org/api/0.6/notes.json` (el mismo sitio que `https://api06.dev.openstreetmap.org`). El enlace que vuelve en el DM usa ese servidor: en el API real es `https://www.openstreetmap.org/note/{id}`; en el de pruebas, `https://master.apis.dev.openstreetmap.org/note/{id}`. Una cuenta o un `OSM_OAUTH_TOKEN` del sitio real no sirve en el de pruebas: ahí el token queda vacío (POST anónimo) o es uno creado en ese sitio. El mapa de una coordenada sigue abriendo `www.openstreetmap.org`
- Fallo transitorio (sin conexión, timeout, HTTP 429, HTTP 5xx): un intento por nota en esa pasada. No avanza el contador permanente, no duerme 60 s y la nota sigue `pending`. El siguiente ciclo del worker vuelve a intentar. Un corte de horas o días no agota la cola.
- Fallo definitivo (HTTP 400, y HTTP 403 que no sea rate limit): hasta `OSM_MAX_RETRIES` = 3 en la misma pasada; `OSM_RETRY_DELAY_SECONDS` = 60 s solo entre esos fallos de esa nota. No hay esa pausa entre notas que tuvieron éxito
- En un fallo definitivo, `last_error` persiste `… (intento n/N)`. Al llegar a `(intento 3/3)` el estado pasa a `failed`. Esas filas no entran en el `LIMIT` de la pasada. `#osmretry` las devuelve a `pending`
- `OSM_OAUTH_TOKEN` vacío: POST anónimo. Con token, cabecera `Authorization: Bearer`. HTTP 401 es fallo definitivo (no se reintenta en bucle). El token no se escribe en el log
- El envío inmediato que falla por red no escribe el contador permanente
- El DM de fallo por reintentos agotados se recuerda con `notified_failed` y no reutiliza `notified_sent`. Un fallo transitorio no dispara ese DM. Con el texto del error el aviso pasa el límite de un paquete (233 bytes) y se parte, igual que las respuestas largas

`DRY_RUN=true`: no envía DMs reales ni llama a OSM. La nota queda `pending`; no se marca `sent` con un id falso. Al poner `DRY_RUN=false`, esas filas se vuelven enviables: hay que revisar o borrar la cola de práctica antes de operar. El T-Echo no muestra los textos de la tarjeta de campo; el operador los ve en el log. `send_note` puede devolver un id mock solo para quien lo llama directo; el worker no lo persiste.

---

## 13. Tiempo / NTP

En despliegues sin reloj estable, al arrancar el proceso guarda el reloj de pared y un reloj monotónico. Cuando `timedatectl` indica reloj sincronizado, el desfase es `(time.time() - reloj_pared_arranque) - (monotonic_ahora - monotonic_arranque)`: solo el salto NTP, sin el uptime. Un reloj atrasado pero estable no cambia la edad del GPS, porque esa edad es una resta de dos lecturas del mismo reloj. Si el valor absoluto del salto es mayor de 60 s, se suma ese desfase a `created_at` de notas `pending` y a `position_cache.received_at`. La decisión vive en memoria del proceso; un reinicio puede corregir otra vez. Ver `docs/TIME_CONFIGURATION.md`.

Timezone por defecto: `America/Bogota` (`TZ`).

---

## 14. Broadcast diario

`DAILY_BROADCAST_ENABLED` sale encendido en el despliegue de referencia (`true` si la variable no está). Como máximo un broadcast por día calendario (persistido), no en el primer ciclo del worker tras reinicio. El texto, por el canal público, es corto: «Puesto de notas OSM activo: escribe #osmhelp». Así un nodo cercano se entera de que el puesto existe. `false` lo apaga.

---

## 15. Privacidad y seguridad operativa

- Canal público: no hay confidencialidad
- Automatismos solo con hashtags
- Comandos informativos y ACKs solo por DM
- Nombre de nodo gateway recomendado: `osm-notes-bot`. Quien esté en la misma región y en la misma frecuencia lo ve en la lista de nodos de la app, aunque todavía no tenga el canal `osmnotes`. Es la otra forma de descubrir el puesto, junto con el anuncio diario (§14)
- No almacenar PII deliberadamente; las notas OSM son públicas. El alias de `#osmuser` es la excepción voluntaria: quien lo fija recibe un aviso de que saldrá en la nota. No es el usuario de la cuenta OAuth.
- El tablero HTML (`DASHBOARD_ENABLED`, puerto `DASHBOARD_PORT` 8080) es solo lectura en la LAN. No crea ni reintenta notas. No exponer ese puerto a Internet. Muestra la lista, las notas en el mapa y el rastro en memoria de quienes transmiten la posición por `osmnotes`. Un nodo que solo se oye por LongFast no aparece en el mapa. Si existe el archivo `MAP_PMTILES_PATH` (por defecto `DATA_DIR/maps/area.pmtiles`, esquema OpenMapTiles), lo sirve con rangos HTTP. Si no existe, el navegador puede usar OpenFreeMap cuando tiene red. El procedimiento para generar ese archivo está en `docs/manuals/admin.html`.

---

## 16. Prueba de aceptación

### 16.1 Lista corta en campo

1. T-Echo al aire libre 30–60 s
2. `#osmstatus` → DM con Internet OK/NO
3. `#osmnote Prueba en campo` → DM con nota o `Q-XXXX`
4. Cortar Internet → `#osmnote …` → cola
5. Restaurar Internet → DM `Q-XXXX → Nota #YYYY` (si no hubo ACK inmediato previo)
6. `#osmlist` → pending y sent
7. Reenviar el mismo texto inmediatamente → ACK duplicado
8. Esperar >2 min sin POSITION y enviar nota → rechazo GPS viejo y un segundo DM con hora, coordenadas y enlace OSM

### 16.2 Banco con radios reales

`scripts/prueba_integracion.py` corre en el portátil, con el T-Echo por USB. La Raspberry Pi sigue con el servicio y el Heltec en `SERIAL_PORT`. El T-Echo no se enchufa al segundo USB de la Pi: ese puerto lo vigila el servicio. La app Meshtastic no puede estar conectada al T-Echo a la vez (Bluetooth y este puerto se pisan). No entra en la CI.

La Pi tiene que tener `OSM_API_URL` en `https://master.apis.dev.openstreetmap.org/api/0.6/notes.json`, `DRY_RUN=false`, y sudo sin contraseña para iptables o nft, sqlite3, tee y systemctl. Cada nota lleva un id de corrida. El script se niega a crear notas si el API es el de producción. Los comandos salen al canal 0, a todos, igual que una nota escrita en el radio. Un mensaje directo al puesto va cifrado con su clave pública y el Heltec no lo abre. Las respuestas se siguen esperando por DM. Si el T-Echo entrega ese DM todavía cifrado con la clave pública Default (`AQ==`, no es secreta), el banco lo abre. Con el puerto serie abierto el T-Echo puede dejar de emitir la posición; antes de cada nota el banco inyecta el fix actual por `osmnotes`.

```bash
python3 scripts/prueba_integracion.py preflight --port /dev/ttyACM0 --pi pi@192.168.1.20
python3 scripts/prueba_integracion.py malla --port /dev/ttyACM0 --pi pi@192.168.1.20
python3 scripts/prueba_integracion.py perfil --port /dev/ttyACM0 --pi pi@192.168.1.20
python3 scripts/prueba_integracion.py reintento --port /dev/ttyACM0 --pi pi@192.168.1.20
```

También valen `MESH_BENCH_PORT`, `MESH_BENCH_PI`, `MESH_BENCH_DASHBOARD` y `MESH_BENCH_GATEWAY` (id `!aabbccdd` o el nombre largo; si no se pasa, busca `osm-notes-bot`).

Cada comando revisa el entorno antes de escribir en un radio o de mandar un `#osm`. Si SSH, sudo, el API de desarrollo, el tablero, la base o el T-Echo fallan, se detiene ahí. `malla` también comprueba iptables y que la Pi resuelva los hosts del corte. `reintento` comprueba python3, curl y que el puerto 8765 esté libre. `perfil` exige un fix GNSS, deja el perfil de campo y vuelve a pasar el preflight del radio antes de quitar `osmnotes`. Antes de quitarlo manda un `#osmstatus`, con la última posición todavía en `osmnotes`, para soltar el aviso de intervalo si el puesto ya se lo había dado a ese nodo. Ese aviso mira el hueco entre las dos últimas posiciones, no la edad del fix. Con el puerto abierto el T-Echo manda otra posición a los pocos segundos y ese hueco vuelve a ser corto, así que `perfil` lo espera con el puerto cerrado y manda `#osmcount` en cuanto el puesto registra la posición que lo abrió. El fix de 16 bits también se espera con el puerto cerrado: con el USB abierto este T-Echo deja de emitir la posición, y un `sendPosition` inyectado no trae los bits de precisión. Tras el reinicio de ese ajuste el banco espera el anuncio del propio radio, incluido el minuto en que el firmware sigue callado después de soltar el USB. Al restaurar el perfil inyecta un fix por `osmnotes`, así el puesto no se queda con la marca de 16 bits.

| Comando | Qué hace |
|---------|----------|
| `preflight` | Región, `CLIENT`, `osmnotes` con `AQ==` y precisión 32, canal 0 en 0, intervalos 60 s / 15 s, rastro reciente en el tablero, Internet, API de desarrollo |
| `malla` | Comandos `#osm…` (sin `#osmforget`), notas en el servidor de desarrollo, atajo `derrumbe`, duplicado, cuerda del rastro bajo 30 m, corte de salida y vuelta de la cola |
| `perfil` | Quita `osmnotes` (la posición pasa al canal principal), comprueba 3600 s / 300 s, el rechazo por GPS viejo y el DM de intervalo; luego precisión 16 con los 60 s / 15 s intactos y el rechazo de `#osmnote`. Al final restaura el perfil de campo |
| `reintento` | Un HTTP local que responde 400, la fila `failed` con `(intento 3/3)`, `#osmretry`, y el envío ya de vuelta en el servidor de desarrollo |

Una pasada limpia, con el T-Echo ya fijado y el puesto en el API de desarrollo, tarda unos 25 minutos: `preflight` unos 10 s, `malla` unos 10 min, `perfil` unos 10 min y `reintento` unos 5 min. `malla` y `reintento` repiten el preflight, así que lanzarlo aparte no alarga el total. El orden que deja el T-Echo en el perfil de campo es `malla`, luego `perfil`, luego `reintento`. Esas esperas son el procedimiento: `perfil` reinicia el radio, deja pasar más de 2 min para el GPS viejo y para el hueco del aviso, y espera el anuncio a 16 bits con el puerto cerrado; `reintento` hace tres intentos separados por 60 s. El T-Echo necesita cielo. En una ventana tapada hay hora de GPS y ninguna coordenada, y `perfil` se detiene ahí.

El corte de `malla` rechaza la salida hacia `www.openstreetmap.org` y el API de desarrollo. Si la Pi tiene iptables, la cadena es `OSM_BENCH_CUT`. Si no, usa nftables (tabla `osm_bench`). Se quita al terminar, también si el script se interrumpe. Un corte de red deja la nota en `pending`: no agota los tres intentos. Por eso `reintento` usa el HTTP 400, no el corte.

En la ventana el rumbo de llegada no sale. El mapa puede pintar un segmento corto por el ruido del GNSS; la corrida exige que la cuerda de los fixes oídos desde que empezó quede por debajo de `TRAVEL_MIN_METERS` (30 m). El rastro del tablero guarda seis horas, así que un punto anterior no cuenta. Un recorrido a pie, con la frase de llegada, es aparte.

`#osmforget` no entra: borra la clave del nodo en el radio del puesto.

---

## 17. Historial: prompt MVP original (obsoleto como especificación)

El prompt largo usado para bootstrap del MVP pedía `POS_MAX=60s` y un subconjunto de comandos. **Esa sección ya no es normativa.** Valores vigentes: secciones 1–16 y `config.py`.

Cambios relevantes respecto al MVP inicial:
- `POS_MAX` 60 → 120
- Comandos añadidos: `#osmmorehelp`, `#osmlang`, `#osmnodes`
- Integración real `meshtastic-python` (no protocolo texto pipe/JSON)
- Geocoding Nominatim, rate limit por usuario, i18n, corrección NTP, cache GPS persistente
- Variantes plurales de `#osmnote`
- Aviso de privacidad “emergencias de cualquier tipo”
- ACK de éxito puede incluir ubicación textual

---

## 18. Constantes de referencia rápida

| Constante | Valor |
|-----------|-------|
| `POS_GOOD` | 15 |
| `POS_MAX` | 120 |
| `POSITION_BITS_ALERT` | 16 |
| `DEDUP_TIME_BUCKET_SECONDS` | 120 |
| `DEDUP_LOCATION_PRECISION` | 4 |
| `OSM_API_URL` | `https://api.openstreetmap.org/api/0.6/notes.json` |
| `OSM_RATE_LIMIT_SECONDS` | 3 |
| `OSM_MAX_RETRIES` | 3 |
| `WORKER_INTERVAL` | 30 |
| `MESHTASTIC_MAX_MESSAGE_LENGTH` | 200 |
| `USER_RATE_LIMIT_MAX_MESSAGES` | 5 / 60 s |
| `NOTIFICATION_ANTI_SPAM_MAX` | 3 / 60 s |
| `LANGUAGE` default | `es` |
| `POSITION_TRAIL_SECONDS` | 21600 (6 h, solo memoria) |
| `POSITION_JUMP_MIN_METERS` | 500 |
| `POSITION_JUMP_MAX_SECONDS` | 120 |
| `TRAVEL_MIN_METERS` | 30 |
| `TRAVEL_MAX_METERS` | 200 |
| `TRAVEL_CLUSTER_METERS` | 15 |
| `TRAVEL_MIN_SPEED_MPS` | 0.4 |
| `TRAVEL_MAX_SPEED_MPS` | 3 |
| `REPORTER_ALIAS_MAX_LEN` | 16 |
| `SERIAL_PROBE_INTERVAL` | 60 (0 la apaga) |
| `SERIAL_PROBE_TIMEOUT` | 10 |
| `FIELD_CHANNEL_NAME` | `osmnotes` |
| `FIELD_CHANNEL_PSK` | `default` (`AQ==`, pública) |
| `FIELD_CHANNEL_POSITION_PRECISION` | 32 |
| `DAILY_BROADCAST_ENABLED` | `true` en el despliegue de referencia |
