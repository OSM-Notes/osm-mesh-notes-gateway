# OSM Mesh Notes Gateway

[![CI](https://github.com/OSM-Notes/osm-mesh-notes-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/OSM-Notes/osm-mesh-notes-gateway/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/OSM-Notes/osm-mesh-notes-gateway/branch/main/graph/badge.svg)](https://codecov.io/gh/OSM-Notes/osm-mesh-notes-gateway)
[![Version](https://img.shields.io/badge/version-1.0.0-blue.svg)](https://github.com/OSM-Notes/osm-mesh-notes-gateway/releases)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

**Offline field reports via LoRa mesh → OpenStreetMap Notes**

---

## ¿Qué es?

El **OSM Mesh Notes Gateway** es un sistema que permite a personas en terreno (sin conexión a Internet) enviar reportes de mapeo usando dispositivos LoRa mesh (Meshtastic) que se convierten automáticamente en notas de OpenStreetMap.

Cuando un usuario en campo envía un mensaje con el comando `#osmnote` desde su dispositivo Meshtastic (como un T-Echo), el gateway lo recibe por radio LoRa, valida su ubicación GPS, y lo convierte en una nota pública de OSM. Si no hay Internet disponible, el reporte se guarda en una cola local y se envía automáticamente cuando la conexión se restaura.

Este sistema está diseñado para funcionar de forma autónoma en una Raspberry Pi con un dispositivo Meshtastic conectado por USB, operando 24/7 sin intervención manual.

---

## ¿Por qué existe?

Este proyecto nace de la necesidad de permitir reportes de mapeo en situaciones donde:

- **No hay Internet disponible**: Zonas remotas, áreas afectadas por desastres naturales, o lugares donde la infraestructura de telecomunicaciones está caída o es inexistente.
- **Se requiere mapeo colaborativo**: Comunidades que necesitan documentar cambios en el territorio, daños por desastres, o mejoras necesarias en infraestructura.
- **Conectividad intermitente**: El gateway funciona como un "puente" entre la red LoRa mesh local (que no requiere Internet) y OpenStreetMap (que sí lo requiere), almacenando reportes localmente cuando no hay conexión.

El sistema prioriza **robustez** y **simplicidad de despliegue**, permitiendo que comunidades locales puedan desplegar su propio gateway con hardware accesible y software de código abierto.

---

## ¿Cómo funciona?

El flujo básico es el siguiente:

1. **Usuario en campo**: Envía un reporte desde su dispositivo Meshtastic (T-Echo) usando el comando `#osmnote <mensaje>`. El dispositivo debe tener GPS activo y estar al aire libre para obtener ubicación.

2. **Red LoRa mesh**: El mensaje viaja por radio LoRa hasta llegar al gateway, sin necesidad de Internet.

3. **Gateway**: 
   - Recibe el mensaje por USB desde el dispositivo Meshtastic conectado
   - Valida que haya GPS reciente (últimos **120 segundos**)
   - Verifica que no sea un duplicado
   - Guarda el reporte en una base de datos local (SQLite)

4. **Envío a OSM**:
   - Si hay Internet: Envía inmediatamente a la API de OSM Notes
   - Si no hay Internet: Guarda en cola y envía automáticamente cuando se restaura la conexión

5. **Confirmación**: El usuario recibe una confirmación por mensaje directo (DM) con el ID de la nota creada o el ID de cola si quedó pendiente.

```
┌─────────────┐      LoRa      ┌──────────┐      USB      ┌─────────────┐
│   T-Echo    │ ──────────────> │ Heltec   │ ────────────> │ Raspberry   │
│  (Campo)    │    (Radio)     │   V3     │   (Serial)    │     Pi      │
└─────────────┘                └──────────┘               └─────────────┘
                                                                   │
                                                                   │ Internet
                                                                   ▼
                                                            ┌─────────────┐
                                                            │ OSM Notes   │
                                                            │    API      │
                                                            └─────────────┘
```

---

## Quick Start

### Ejemplo Rápido

**Enviar un reporte desde tu dispositivo Meshtastic**:
```
#osmnote Bache grande en carretera principal. Necesita reparación urgente.
```

**Respuesta del gateway** (ejemplo si hay Internet):
```
✅ Reporte recibido y nota creada en OSM.
📝 Nota: #456789
https://www.openstreetmap.org/note/456789
📍 Ubicación: Barrio Centro, Bogotá, Colombia
⚠️ No envíes datos personales ni emergencias de cualquier tipo.
```

(Si no hay Internet, el ACK indica cola `Q-XXXX` en lugar del ID de nota OSM.)

**📖 Ver más ejemplos y casos de uso reales**: [docs/EXAMPLES.md](docs/EXAMPLES.md)

---

### Requisitos

- **Raspberry Pi 3** (o superior) con Raspberry Pi OS
- **Dispositivo Meshtastic** (Heltec V3) conectado por USB
- Conexión a Internet (para envío a OSM, puede ser intermitente)
- Python 3.8+

### Instalación rápida

```bash
# Clonar repositorio
git clone https://github.com/OSM-Notes/osm-mesh-notes-gateway.git
cd osm-mesh-notes-gateway

# Instalar (requiere sudo)
sudo bash scripts/install_pi.sh
```

El script de instalación configura todo automáticamente:
- Instala dependencias del sistema
- Crea entorno virtual Python
- Configura servicio systemd
- Agrega usuario al grupo `dialout` para acceso serial

### Configuración inicial

1. **Detectar puerto serial**:
```bash
# Usar el script de detección automática (recomendado)
bash scripts/detect_serial.sh

# O manualmente
ls -l /dev/ttyACM* /dev/ttyUSB*
```

2. **Editar configuración** (`/var/lib/lora-osmnotes/.env`):
```bash
SERIAL_PORT=/dev/ttyACM0  # Ajustar según tu dispositivo
DRY_RUN=false
TZ=America/Bogota
```

3. **Iniciar servicio**:
```bash
sudo systemctl start lora-osmnotes
sudo systemctl enable lora-osmnotes  # Iniciar al arrancar
```

4. **Verificar funcionamiento**:
```bash
sudo journalctl -u lora-osmnotes -f
```

### Uso básico

Desde la app Meshtastic en tu teléfono (conectado por Bluetooth al T-Echo):

**Crear una nota**:
```
#osmnote Árbol caído bloquea la calle
```
**Respuesta**:
```
✅ Reporte recibido y nota creada en OSM.
📝 Nota: #456789
https://www.openstreetmap.org/note/456789
```

**Otros comandos útiles**:
- `#osmhelp` - Muestra ayuda básica
- `#osmmorehelp` - Muestra ayuda adicional detallada
- `#osmstatus` - Verifica estado del gateway
- `#osmlist` - Lista tus notas recientes
- `#osmcount` - Cuenta tus notas (hoy y total)
- `#osmnodes` - Lista nodos conocidos en la red

**📖 Ver más ejemplos y casos de uso reales**: [docs/EXAMPLES.md](docs/EXAMPLES.md)

---

## Documentación

Para más información, consulta la documentación técnica:

- **[docs/README.md](docs/README.md)** - Índice de toda la documentación
- **[docs/ADOPTION.md](docs/ADOPTION.md)** - Adopción humanitaria (ética, operación, salud)
- **[docs/ROADMAP.md](docs/ROADMAP.md)** - Prioridades y checklist de release
- **[docs/FIELD_CARD.md](docs/FIELD_CARD.md)** - Tarjeta imprimible para reporteros
- **[docs/manuals/index.html](docs/manuals/index.html)** - Manuales de uso (admin de la Pi, usuario en terreno, guion de demo). HTML local, sin internet
- **[docs/spec.md](docs/spec.md)** - Especificación canónica (fuente de verdad de comportamiento)
- **[docs/FIELD_DEPLOYMENT_GUIDE.md](docs/FIELD_DEPLOYMENT_GUIDE.md)** - Guía de despliegue en terreno
- **[docs/architecture.md](docs/architecture.md)** - Arquitectura del sistema y diseño
- **[docs/message-format.md](docs/message-format.md)** - Formato de mensajes Meshtastic
- **[docs/API.md](docs/API.md)** - Referencia de API interna
- **[docs/SECURITY.md](docs/SECURITY.md)** - Guía de seguridad
- **[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)** - Solución de problemas
- **[docs/TIME_CONFIGURATION.md](docs/TIME_CONFIGURATION.md)** - Configuración de tiempo y sincronización
- **[docs/EXAMPLES.md](docs/EXAMPLES.md)** - Ejemplos de uso y casos de uso reales
- **[CONTRIBUTING.md](CONTRIBUTING.md)** - Guía para contribuidores

### Documentación Técnica Avanzada

- **[docs/DEDUP_API_EXTENSIONS.md](docs/DEDUP_API_EXTENSIONS.md)** - Propuesta de API de deduplicación global para múltiples gateways
- **[docs/OUT_OF_SCOPE_MOBILE_GATEWAY.md](docs/OUT_OF_SCOPE_MOBILE_GATEWAY.md)** - Mejoras futuras fuera del alcance actual (gateways móviles)

---

## Privacidad y Alcance

### ⚠️ **NO es un sistema de emergencias**

Este sistema **NO debe usarse** para:
- Emergencias médicas o situaciones que requieran atención inmediata
- Reportes que requieran respuesta de autoridades
- Comunicación crítica que dependa de disponibilidad garantizada

### 🔒 **Privacidad**

- **Canal público**: El canal principal sigue siendo público. Cualquier nodo en esa frecuencia puede leer un `#osmnote`. La posición de los reporteros sale por el canal secundario `osmnotes` (clave pública `AQ==`), para que el firmware no alargue el intervalo a una hora
- **Datos personales**: NO envíes información personal identificable (nombres, números de teléfono, direcciones específicas)
- **Notas públicas**: Las notas creadas en OSM son públicas y visibles para cualquiera
- **Advertencias automáticas**: los rechazos y la ayuda siempre incluyen el aviso de privacidad. En los ACK de éxito, cola y duplicado el aviso sale cada 5 notas del nodo, para ahorrar bytes en LoRa.

### 📍 **Alcance del sistema**

El gateway procesa **solo** mensajes que contengan comandos específicos (hashtags como `#osmnote`, `#osmhelp`, `#osmmorehelp`, etc.). Los mensajes de texto libre sin comandos son ignorados y no se responde a ellos.

---

## Comandos Disponibles

Los usuarios pueden enviar comandos desde la app Meshtastic:

| Comando | Descripción |
|---------|-------------|
| `#osmnote <mensaje>` | Crea una nota de OSM. Requiere GPS reciente (≤**120s**) |
| `#osmhelp` | Muestra instrucciones de uso básicas |
| `#osmmorehelp` | Muestra ayuda adicional detallada |
| `#osmstatus` | Estado del gateway (activo, Internet, colas, enviadas hoy, último envío) |
| `#osmcount` | Conteo de notas creadas (hoy + total) |
| `#osmlist [n]` | Lista últimas `n` notas (default: 5, max: 20) |
| `#osmqueue` | Tamaño de cola total y del nodo |
| `#osmnodes` | Lista nodos conocidos en la red mesh |
| `#osmlang [es\|en]` | Ver o cambiar idioma de los mensajes |
| `#osmuser [nombre]` | Alias corto opcional. Se añade a las notas OSM. `#osmuser -` lo borra |
| `#osmretry [Q-id]` | Reintenta notas tuyas en estado fallido |

Variantes aceptadas para `#osmnote`: `#osmnotes`, `#osm-note`, `#osm-notes`, `#osm_note`, `#osm_notes`

---

## Créditos

Este proyecto fue desarrollado como parte del esfuerzo de mapeo colaborativo para comunidades en zonas con conectividad limitada.

**Desarrollado por**: OSM-Notes Project Team

**Con el apoyo de**:
- **AC3** - Apoyo técnico y validación en campo
- **NASA Lifelines** - Financiamiento y contexto de aplicación en respuesta a desastres

**Autores**: Ver [AUTHORS](AUTHORS) para la lista completa de contribuidores.

### Publicaciones

- **[OSM Diary](https://www.openstreetmap.org/user/AngocA/diary/408194)** (inglés, alto nivel) - Overview del proyecto y casos de uso
- **[osm.lat Blog](https://www.osm.lat/reportes-en-terreno-sin-internet-lora-mesh-meshtastic-%e2%86%92-notas-osm-con-gateway-en-raspberry-pi/)** (español, técnico) - Detalles técnicos y guía de despliegue

---

## Licencia

Este proyecto está licenciado bajo **GPL-3.0**. Ver archivo [LICENSE](LICENSE).

Para información sobre cómo citar este software, ver [CITATION.cff](CITATION.cff).

---

## Contribuciones

Las contribuciones son bienvenidas. Por favor:

1. Fork el proyecto: https://github.com/OSM-Notes/osm-mesh-notes-gateway
2. Crea una rama para tu feature
3. Commit tus cambios
4. Push a la rama
5. Abre un Pull Request

Ver **[CONTRIBUTING.md](CONTRIBUTING.md)** para más detalles.

---

## Soporte

Para reportar problemas o solicitar features, abre un issue en GitHub:
https://github.com/OSM-Notes/osm-mesh-notes-gateway/issues

Para problemas comunes, consulta **[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)**.

---

## Troubleshooting Rápido

### El servicio no inicia o no se conecta al dispositivo

**1. Verificar logs del servicio:**
```bash
# Ver logs en tiempo real
sudo journalctl -u lora-osmnotes -f

# Ver últimos 50 líneas
sudo journalctl -u lora-osmnotes -n 50

# Ver logs desde hoy
sudo journalctl -u lora-osmnotes --since today
```

**2. Verificar permisos del puerto serial:**
```bash
# Detectar dispositivo automáticamente
bash scripts/detect_serial.sh

# Verificar permisos manualmente
ls -l /dev/ttyACM0  # o /dev/ttyUSB0 según tu dispositivo

# Si no tienes permisos, agregar usuario a grupo dialout
sudo usermod -a -G dialout $USER
# IMPORTANTE: Cerrar sesión y volver a iniciar para aplicar cambios
```

**3. Verificar que el dispositivo está conectado:**
```bash
# Ver dispositivos USB conectados
lsusb | grep -i meshtastic

# Ver dispositivos seriales disponibles
ls -l /dev/ttyACM* /dev/ttyUSB*

# Verificar que el puerto configurado existe
cat /var/lib/lora-osmnotes/.env | grep SERIAL_PORT
```

**4. Verificar estado del servicio:**
```bash
# Estado del servicio
sudo systemctl status lora-osmnotes

# Reiniciar servicio
sudo systemctl restart lora-osmnotes

# Ver si está habilitado para iniciar al arrancar
sudo systemctl is-enabled lora-osmnotes
```

### Error: "Permission denied" o "No such file or directory"

**Problema de permisos del puerto serial:**
```bash
# Verificar grupo del usuario actual
groups

# Si no está en dialout, agregarlo
sudo usermod -a -G dialout $USER

# CERRAR SESIÓN Y VOLVER A INICIAR (requerido)
# Luego verificar:
groups | grep dialout
```

**Problema de permisos del directorio de datos:**
```bash
# Verificar permisos
ls -l /var/lib/lora-osmnotes

# Corregir permisos (ajustar usuario según tu sistema)
sudo chown -R $USER:$USER /var/lib/lora-osmnotes
# O si es para el servicio:
sudo chown -R pi:pi /var/lib/lora-osmnotes  # Ajustar según tu usuario
```

### No se reciben mensajes desde Meshtastic

**Verificar conexión serial:**

El puerto habla protobuf de Meshtastic, no texto a 9600 baudios. No lo abras con `screen`: se lo quitas al servicio.

```bash
bash scripts/detect_serial.sh
cat /var/lib/lora-osmnotes/.env | grep SERIAL_PORT
sudo journalctl -u lora-osmnotes -f
```

**Verificar configuración:**
```bash
# Ver puerto configurado
cat /var/lib/lora-osmnotes/.env | grep SERIAL_PORT

# Ver logs para errores de conexión
sudo journalctl -u lora-osmnotes | grep -i "serial\|connection\|error"
```

### No se envían notas a OSM

**Verificar conexión a Internet:**
```bash
ping -c 3 api.openstreetmap.org
curl -I https://api.openstreetmap.org/api/0.6/notes.json
```

**Verificar logs:**
```bash
# Buscar errores relacionados con OSM
sudo journalctl -u lora-osmnotes | grep -i "osm\|error\|failed"

# Ver estado de notas en la base de datos
sudo sqlite3 /var/lib/lora-osmnotes/gateway.db "SELECT local_queue_id, status, last_error FROM notes WHERE status='pending' LIMIT 10;"
```

**Nota:** El sistema respeta un mínimo de 3 segundos entre envíos. Si hay muchas notas pendientes, puede tardar.

### Más ayuda

Para problemas más complejos o detallados, consulta la **[guía completa de troubleshooting](docs/TROUBLESHOOTING.md)**.

---

## Notas Técnicas

### Validación GPS

El sistema valida la posición GPS antes de crear notas:
- **Sin GPS**: Rechaza si no hay posición en cache (ni `node_info` usable)
- **GPS viejo (>120s)**: Rechaza con mensaje de error
- **GPS aproximado (15–120s)** o solo `node_info`: Acepta pero marca como "posición aproximada"
- **GPS reciente (≤15s)**: Acepta normalmente

La edad del GPS se mide desde el último paquete de **posición**, no se reinicia al recibir un texto.

El pin de la nota es ese GPS. Si lo que se ve está a unos 10 pasos, el texto basta. Si está más lejos, hay que acercarse o escribir la distancia y el lado (`a 40 pasos al N`, `a la derecha, viniendo hacia el N`). Cuando el rastro reciente es un tramo a pie claro, la nota pública añade `Llegó caminando hacia el N (últimos ~80 m).` Un tramo corto, un salto o un reinicio del puesto dejan esa línea fuera, y la nota se publica igual.

### Deduplicación

El sistema evita crear notas duplicadas si coinciden:
- Mismo `node_id` emisor
- Texto normalizado idéntico
- Ubicación muy cercana (redondeada a 4 decimales ≈ 11m)
- Mismo bucket temporal de 120 segundos

### Store-and-Forward

El sistema usa SQLite para almacenar reportes localmente cuando no hay Internet. Un corte de red, aunque dure horas o días, no agota los reintentos: la nota sigue `pending` y el worker la envía cuando el POST a OSM vuelve a funcionar. Solo un rechazo definitivo de la API (solicitud inválida) detiene esa nota tras 3 intentos.

---

## Estructura del Proyecto

```
.
├── src/gateway/          # Código fuente principal
├── tests/                # Tests con pytest
├── scripts/              # Scripts de instalación y utilidades
│   ├── install_pi.sh    # Instalación automática
│   └── detect_serial.sh # Detección de dispositivos seriales
├── systemd/              # Archivos systemd
├── docs/                 # Documentación técnica
├── README.md             # Este archivo
├── CONTRIBUTING.md       # Guía de contribución
├── CHANGELOG.md          # Historial de cambios
├── CITATION.cff          # Información de citación
└── AUTHORS               # Autores y contribuidores
```

---

## Testing

```bash
# Instalar dependencias de desarrollo
pip install -e ".[dev]"

# Ejecutar tests
pytest

# Con cobertura
pytest --cov=gateway --cov-report=html
```

## Pre-commit Hooks

El proyecto incluye hooks de pre-commit para asegurar calidad de código:

```bash
# Instalar pre-commit
pip install pre-commit

# Instalar los hooks
pre-commit install

# Ejecutar manualmente en todos los archivos
pre-commit run --all-files
```

Los hooks verifican automáticamente:
- Formato de código (Black, Ruff)
- Linting (Ruff)
- Seguridad (Bandit)
- Validación de archivos (YAML, JSON, TOML)
- Detección de conflictos de merge
