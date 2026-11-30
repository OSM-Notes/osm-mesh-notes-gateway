# Troubleshooting Guide

## Problemas Comunes y Soluciones

### Error: "Failed to determine user credentials: No such process"

**Síntoma:**
```
lora-osmnotes.service: Failed to determine user credentials: No such process
lora-osmnotes.service: Failed at step USER spawning /opt/lora-osmnotes/bin/python: No such process
```

**Causa:** El servicio systemd está configurado para ejecutarse como usuario `pi`, pero ese usuario no existe en el sistema.

**Solución:**

1. **Verificar qué usuario existe:**
```bash
id pi
id ubuntu
whoami
```

2. **Editar el servicio systemd:**
```bash
sudo systemctl edit --full lora-osmnotes.service
```

3. **Cambiar la línea `User=pi` por el usuario correcto:**
```ini
[Service]
User=tu_usuario  # Reemplazar con el usuario que existe
Group=dialout
```

4. **Recargar y reiniciar:**
```bash
sudo systemctl daemon-reload
sudo systemctl restart lora-osmnotes
```

**Alternativa:** Reinstalar usando el script que detecta automáticamente el usuario:
```bash
sudo bash scripts/install_pi.sh
```

### El servicio no inicia

**Verificar logs:**
```bash
sudo journalctl -u lora-osmnotes -n 50 --no-pager
```

**Verificar permisos del puerto serial:**
```bash
ls -l /dev/ttyACM0
# Si no tiene permisos:
sudo chmod 666 /dev/ttyACM0  # Temporal para pruebas
```

**Verificar que el usuario esté en grupo dialout:**
```bash
groups
# Si no está en dialout:
sudo usermod -a -G dialout $USER
# Cerrar sesión y volver a iniciar
```

### La posición GPS es muy mala (nota aparece a ~2 km o más)

**Síntoma:** La nota se crea en OSM pero el pin está muy lejos del lugar real (p. ej. 1–2 km).

**Causa:** El T-Echo (u otro dispositivo con GPS) puede enviar una posición de baja calidad: primera fijación (“cold start”), cielo obstruido, interior o multipath. Si el paquete trae `precision_bits`, HDOP o PDOP y la incertidumbre supera `GPS_PRECISION_MAX_METERS` (100 m por defecto), el gateway rechaza el `#osmnote`. Si el firmware no manda precisión, acepta la coordenada cuando no es (0, 0) y la edad cabe en 120 s. Con `precision_bits` 16 la celda es de unos 730 m: el gateway lo escribe en el log y manda un DM una vez, y el rechazo del `#osmnote` pide poner la precisión en 32 bits en la app. Esperar al aire libre no cambia ese ajuste.

**Qué hacer (en el dispositivo / uso):**

1. **Esperar una buena fijación antes de enviar**
   - 30–60 segundos al aire libre alcanzan para un primer fix.
   - Para confiar en el pin, deja el T-Echo **al aire libre, con cielo despejado**, 1–2 minutos antes de enviar `#osmnote`. La primera fijación suele estar a cientos de metros.
   - Si el rechazo dice que la precisión es mala, espera al aire libre y reenvía. `GPS_PRECISION_CHECK=false` desactiva ese filtro.

2. **Comprobar en la app Meshtastic**
   - Conecta el teléfono al T-Echo por Bluetooth y abre la app Meshtastic.
   - Revisa en el mapa que tu posición se vea correcta antes de enviar el reporte.

3. **Evitar interior y obstáculos**
   - En interior o con edificios/árboles que tapan el cielo, el GPS puede dar errores de cientos de metros o más.
   - Si es posible, sal unos segundos a un lugar con mejor vista al cielo, espera a que actualice la posición y luego envía.

4. **Antena GPS externa (si el dispositivo lo permite)**
   - Algunos dispositivos permiten antena GPS externa; en zonas con mala recepción puede mejorar bastante la precisión.

**¿Se está usando una posición vieja?** El gateway usa la **última posición recibida en un paquete de posición por radio** (POSITION_APP), no una coordenada “dentro” del mensaje. Si el T-Echo no envía posición a menudo, o los paquetes no llegan al gateway, puede usarse una posición antigua. En el código reciente: si solo hay posición en la base de datos del mesh (node_info), se usa pero se marca como *[posición aproximada]*. Para que la posición sea fiable, el T-Echo debe **emitir posición por radio con frecuencia** (p. ej. intervalo de emisión 60 s) y estar al alcance del gateway. En los logs verás `position_source=cache` (posición recibida por radio) o `position_source=node_info` (posición posiblemente vieja). Revisa también `pos_age_sec` al crear la nota.

**Dos nodos parecidos (ej. …a9a0 y …a0a9), uno en tu posición y otro en la errónea:** Suele ser el **gateway** (Heltec, en casa) y el **T-Echo** (en campo). El que está en “tu” posición es el gateway; el que está a 2 km es el T-Echo con GPS malo o posición vieja. En la app Meshtastic puedes ver el node ID del T-Echo (Configuración / nodo) para confirmar cuál es cuál. El gateway normaliza los node_id a 8 hex en minúscula (`!xxxxxxxx`) para que el mismo dispositivo no aparezca dos veces por formato distinto; si aun así ves dos IDs que solo cambian en los últimos caracteres (a9a0 vs a0a9), son dos nodos distintos (gateway + T-Echo).

**Nota técnica:** `HDOP` y `PDOP` llegan en centésimas. `gps_accuracy` está en milímetros y se multiplica por el DOP; si falta, se usa el valor por defecto del protobuf (unos 3 m) solo cuando hay DOP. `precision_bits` 0 o 32 es precisión completa. Otro valor trunca `latitude_i`: el paso es `2**(32-bits)` unidades de 1e-7 grados. Si hay varias cifras, se usa la peor. Un paquete sin ninguna de esas claves no se rechaza por precisión.

### No se reciben mensajes

**Verificar conexión serial:**

El enlace USB es protobuf (`meshtastic-python`), no una consola a 9600 baudios. Abrir el puerto con `screen` deja al servicio sin el dispositivo.

```bash
lsusb | grep -i meshtastic
ls -l /dev/ttyACM* /dev/ttyUSB*
cat /var/lib/lora-osmnotes/.env | grep SERIAL_PORT
sudo journalctl -u lora-osmnotes -f
```

**Verificar configuración:**
```bash
cat /var/lib/lora-osmnotes/.env | grep SERIAL_PORT
```

**Verificar logs:**
```bash
sudo journalctl -u lora-osmnotes -f
```

### No se envían notas a OSM

**Verificar conexión a Internet:**
```bash
ping -c 3 api.openstreetmap.org
curl -I https://api.openstreetmap.org/api/0.6/notes.json
```

**Verificar rate limiting:**
El sistema respeta un mínimo de 3 segundos entre envíos. Si hay muchas notas pendientes, puede tardar.

**Verificar logs para errores:**
```bash
sudo journalctl -u lora-osmnotes | grep -i "osm\|error\|failed"
```

**Verificar estado de notas en DB:**
```bash
sudo sqlite3 /var/lib/lora-osmnotes/gateway.db "SELECT local_queue_id, status, last_error FROM notes WHERE status='pending' LIMIT 10;"
```

### Error de permisos en /var/lib/lora-osmnotes

**Síntoma:**
```
PermissionError: [Errno 13] Permission denied: '/var/lib/lora-osmnotes'
```

**Solución:**
```bash
sudo chown -R $USER:$USER /var/lib/lora-osmnotes
# O si es para el servicio:
sudo chown -R pi:pi /var/lib/lora-osmnotes  # Ajustar usuario según corresponda
```

### El servicio está activo pero no entra ningún paquete

El puerto puede existir y el proceso seguir vivo con el USB mudo (`EPIPE` en el CP2102). El gateway pregunta al propio radio cada 60 s. Si no hay respuesta, el proceso sale, systemd resetea ese USB y lo arranca de nuevo. En el journal debe aparecer `USB radio did not answer the link probe` y, en el siguiente arranque, `USB link probe every 60s`.

Si esa línea no aparece, la unidad no tiene el reset. En una instalación ya hecha:

```bash
sudo install -m 755 scripts/reset_gateway_usb.sh /usr/local/sbin/lora-osmnotes-reset-usb
```

La unidad necesita `ExecStopPost=+/usr/local/sbin/lora-osmnotes-reset-usb`. `scripts/install_pi.sh` la escribe en una instalación nueva. Después: `sudo systemctl daemon-reload` y `sudo systemctl restart lora-osmnotes`.

### El servicio se reinicia constantemente

**Verificar logs completos:**
```bash
sudo journalctl -u lora-osmnotes --since "10 minutes ago" --no-pager
```

**Verificar si es problema de usuario (ver error anterior)**

**Verificar si el puerto serial existe:**
```bash
ls -l /dev/ttyACM0
# Si no existe, verificar dispositivo USB
lsusb
```

### Modo Dry-Run

Para probar sin enviar DMs ni crear notas en OSM:

```bash
# Editar .env
sudo nano /var/lib/lora-osmnotes/.env
# Cambiar: DRY_RUN=true

# Reiniciar servicio
sudo systemctl restart lora-osmnotes

# Verificar logs
sudo journalctl -u lora-osmnotes -f
# Deberías ver [DRY_RUN] en los logs
```

### Verificar estado del servicio

```bash
# Estado del servicio
sudo systemctl status lora-osmnotes

# Ver si está activo y corriendo
sudo systemctl is-active lora-osmnotes
sudo systemctl is-enabled lora-osmnotes

# Ver procesos relacionados
ps aux | grep gateway
```

### Problemas con el entorno virtual

**Si el entorno virtual no se encuentra:**
```bash
# Verificar que existe
ls -l /opt/lora-osmnotes/bin/python

# Si no existe, reinstalar
sudo bash scripts/install_pi.sh
```

**Si hay problemas con dependencias:**
```bash
# Activar entorno virtual manualmente
source /opt/lora-osmnotes/bin/activate

# Reinstalar dependencias
pip install -r /ruta/al/proyecto/requirements.txt
```

### Verificar configuración

**Ver todas las variables de entorno:**
```bash
sudo systemctl show lora-osmnotes.service | grep Environment
```

**Ver archivo .env:**
```bash
sudo cat /var/lib/lora-osmnotes/.env
```

### Resetear base de datos

**⚠️ ADVERTENCIA: Esto eliminará todos los datos**

```bash
# Detener servicio
sudo systemctl stop lora-osmnotes

# Hacer backup (opcional)
sudo cp /var/lib/lora-osmnotes/gateway.db /var/lib/lora-osmnotes/gateway.db.backup

# Eliminar base de datos
sudo rm /var/lib/lora-osmnotes/gateway.db

# Reiniciar servicio (creará nueva DB)
sudo systemctl start lora-osmnotes
```

### Verificar mensajes en la base de datos

```bash
# Instalar sqlite3 si no está instalado
sudo apt-get install sqlite3

# Ver todas las notas
sudo sqlite3 /var/lib/lora-osmnotes/gateway.db "SELECT * FROM notes ORDER BY created_at DESC LIMIT 10;"

# Ver notas pendientes
sudo sqlite3 /var/lib/lora-osmnotes/gateway.db "SELECT local_queue_id, node_id, text_original, status, last_error FROM notes WHERE status='pending';"

# Ver estadísticas
sudo sqlite3 /var/lib/lora-osmnotes/gateway.db "SELECT node_id, COUNT(*) as total, SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) as pending FROM notes GROUP BY node_id;"
```

### Problemas de red

**Verificar conectividad:**
```bash
# Ping a OSM API
ping -c 3 api.openstreetmap.org

# Test HTTP
curl -v https://api.openstreetmap.org/api/0.6/notes.json

# Verificar DNS
nslookup api.openstreetmap.org
```

**Si hay proxy o firewall:**
- Verificar configuración de proxy en sistema
- Verificar reglas de firewall
- El servicio necesita acceso saliente HTTPS (puerto 443)

### Logs detallados

**Activar modo DEBUG:**
```bash
# Editar .env
sudo nano /var/lib/lora-osmnotes/.env
# Cambiar: LOG_LEVEL=DEBUG

# Reiniciar
sudo systemctl restart lora-osmnotes

# Ver logs detallados
sudo journalctl -u lora-osmnotes -f
```

### Contacto y Soporte

Si el problema persiste:
1. Revisar logs completos: `sudo journalctl -u lora-osmnotes --since "1 hour ago" > logs.txt`
2. Verificar configuración: `sudo cat /var/lib/lora-osmnotes/.env`
3. Verificar estado del sistema: `sudo systemctl status lora-osmnotes`
4. Abrir issue en [GitHub](https://github.com/OSM-Notes/osm-mesh-notes-gateway/issues) con los logs y configuración (sin datos sensibles)
