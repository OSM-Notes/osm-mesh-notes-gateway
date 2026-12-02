# Tarjeta de campo — OSM Mesh Notes

**Imprimir 1 página · plastificar si es posible · una por reportero**

---

## Español

### Crear un reporte

1. Enciende el T-Echo **al aire libre**. 30–60 segundos bastan para un primer fix; espera **1–2 minutos** si puedes, porque el primer punto suele ir desviado.
2. App Meshtastic: región LoRa = **ANZ** (Colombia). El canal principal sigue siendo el público (no lo renombres). Agrega el canal secundario **osmnotes**: Canales → agregar → nombre `osmnotes` → clave `AQ==` (sale como Default; es pública, no es secreta). Activa la posición en osmnotes con ubicación precisa y apágala en el canal principal. Si no, al reiniciar el radio la posición pasa a 1 hora y el puesto rechaza la nota.
3. Envía:

```
#osmnote <tu mensaje>
```

Ejemplo: `#osmnote Puente agrietado, solo peatones.`

El pin es donde estás parado.

- A unos **10 pasos**: describe y envía.
- Más lejos: acércate y envía desde allí.
- Si no puedes acercarte, escribe distancia y lado: `#osmnote A 40 pasos al N: derrumbe` o `#osmnote A la derecha, unos 30 pasos, viniendo hacia el N: poste caído`.

N, NE, E, SE, S, SO, O, NO. «Izquierda» y «derecha» solo junto con el sentido en que caminas. Si el puesto vio un tramo claro, la nota añade `Llegó caminando hacia el N (últimos ~80 m).` Si no, el reporte sale igual.

Atajos (el resto del mensaje se conserva): `derrumbe`, `via cerrada`, `puente danado`, `inundacion`, `escombros`, `punto de agua`.

Si una nota quedó fallida: `#osmretry` o `#osmretry Q-0001`.

**Consejo:** Quick Chat → agrega `#osmnote` → desactiva “Instantly send” (Append).

### Qué vas a recibir (mensaje directo)

Abre el chat directo del nodo del gateway. Ahí llega «Reporte recibido»: eso significa que el puesto oyó el comando. La app puede marcar tu mensaje con «reintento». Es la espera de un acuse del canal, y el canal no lo devuelve. Cancelarlo no borra el reporte.

| Situación | Idea del mensaje |
|-----------|------------------|
| Hay Internet | Nota creada en OSM + enlace |
| Sin Internet | Quedó en cola `Q-XXXX` (se envía después) |
| Sin GPS / GPS viejo (&gt;2 min) | Rechazo: espera y reenvía. Si la posición vieja llegó por el canal público, el mensaje dice que falta osmnotes. Un segundo mensaje trae hora, coordenadas y enlace OSM |
| Mismo texto reenviado al instante | “Ya estaba registrado” |

### Otros comandos

| Comando | Para qué |
|---------|----------|
| `#osmhelp` | Ayuda |
| `#osmstatus` | Estado del gateway (Internet, cola, enviadas hoy, último envío) |
| `#osmlist` | Tus últimas notas |
| `#osmlang es` / `#osmlang en` | Idioma |
| `#osmuser AngocA` | Alias corto en la nota (opcional). No es tu usuario de OSM. La respuesta avisa que la nota es pública. `#osmuser -` lo quita |

### No uses esto para

- Emergencias médicas o rescate
- Datos personales (nombre completo, teléfonos, direcciones de casa). Un alias de `#osmuser` es la excepción, y queda escrito en la nota |
- Información de menores o sobrevivientes identificables

Las notas en OpenStreetMap son **públicas**. El canal de radio puede ser escuchado por otros.

**Operador del gateway:** _________________ **Contacto:** _________________

---

## English

### Send a report

1. Power on the T-Echo **outdoors**. 30–60 seconds is enough for a first fix; wait **1–2 minutes** when you can, because the first point is often off.
2. Meshtastic app: LoRa region **ANZ** (Colombia default). Leave the primary channel public (do not rename it). Add the secondary channel **osmnotes**: Channels → add → name `osmnotes` → key `AQ==` (shown as Default; it is public, not a secret). Turn precise position on for osmnotes and turn position off on the primary channel. Otherwise a reboot raises position to once an hour and the gateway rejects the note.
3. Send:

```
#osmnote <your message>
```

**Tip:** Quick Chat → add `#osmnote` → turn off “Instantly send”.

The pin is where you are standing. Open the gateway node's direct chat. «Report received» means the gateway heard the command. The app may mark your own message «retry»: that is the app waiting for a channel receipt, and a channel send does not return one. Cancelling it leaves the report as it is.

- Within about **10 steps**: describe it and send.
- Farther: walk closer, then send.
- If you cannot get closer, write the distance and the side: `#osmnote 40 steps to the N: landslide` or `#osmnote On the right, about 30 steps, heading N: fallen pole`.

N, NE, E, SE, S, SW, W, NW. “Left” and “right” need the direction you were walking. When the gateway saw a clear stretch, the note adds `Arrived on foot toward N (last ~80 m).` Otherwise the report is published the same way.

Shortcuts: `landslide`, `road closed`, `damaged bridge`, `flood`, `debris`, `water point`. Failed note: `#osmretry`.

### Useful commands

`#osmhelp` · `#osmstatus` · `#osmlist` · `#osmlang en` · `#osmuser Name` (optional; it is published on the note)

### Do not use for

Medical emergencies · personal data · identifiable survivors. OSM notes are **public**.

**Gateway operator:** _________________ **Contact:** _________________
