"""Configuration management."""

import logging
import os
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Load environment variables
# Try to load from standard locations
env_paths = [
    Path("/var/lib/lora-osmnotes/.env"),  # Production location
    Path(".env"),  # Current directory
    Path(__file__).parent.parent.parent / ".env",  # Project root
]
for env_path in env_paths:
    if env_path.exists():
        load_dotenv(env_path)
        break
else:
    # Fallback: try default load_dotenv() behavior
    load_dotenv()

# Base directory for data
DATA_DIR = Path(os.getenv("DATA_DIR", "/var/lib/lora-osmnotes"))
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except (PermissionError, OSError) as e:
    # Tests may lack write access to /var/lib; never silently relocate in production.
    under_pytest = "pytest" in sys.modules or os.getenv("PYTEST_CURRENT_TEST")
    if under_pytest:
        DATA_DIR = Path(tempfile.gettempdir()) / "lora-osmnotes-test"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    else:
        logger.error(
            "Cannot create DATA_DIR=%s (%s). Set DATA_DIR to a writable path.",
            DATA_DIR,
            e,
        )
        raise

# Database path
DB_PATH = DATA_DIR / "gateway.db"

# Serial port
SERIAL_PORT = os.getenv("SERIAL_PORT", "/dev/ttyACM0")

# Live check of the USB link to the gateway radio. Mesh silence is not a failure:
# the probe writes a nonce-0 heartbeat and waits for the radio's queue-status reply.
# A stalled CP2102 keeps the process and the tty node alive, so systemd would not
# restart it. On failure the process exits; ExecStopPost resets that USB device.
# Set SERIAL_PROBE_INTERVAL=0 to disable the probe.
SERIAL_PROBE_INTERVAL = float(os.getenv("SERIAL_PROBE_INTERVAL", "60"))
SERIAL_PROBE_TIMEOUT = float(os.getenv("SERIAL_PROBE_TIMEOUT", "10"))

# Dry run mode
DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"

# GPS validation bypass (for debugging - set to true to disable GPS freshness checks)
# Default: false (GPS validation enabled)
GPS_VALIDATION_DISABLED = os.getenv("GPS_VALIDATION_DISABLED", "false").lower() == "true"

# Reject a fresh-looking fix when the radio reports accuracy worse than this.
# Missing precision is not a rejection: older firmware omits HDOP and precision_bits.
GPS_PRECISION_CHECK = os.getenv("GPS_PRECISION_CHECK", "true").lower() == "true"
GPS_PRECISION_MAX_METERS = float(os.getenv("GPS_PRECISION_MAX_METERS", "100"))
# Meshtastic position_precision that snaps a fix to a ~730 m cell.
# The gateway logs it, DMs the node once, and names it if they send #osmnote.
POSITION_BITS_ALERT = 16

# Optional OSM OAuth2 bearer. Empty keeps the anonymous Notes API POST.
OSM_OAUTH_TOKEN = os.getenv("OSM_OAUTH_TOKEN", "").strip()

# Read-only LAN dashboard. Bind stays off the public Internet by operator choice.
DASHBOARD_ENABLED = os.getenv("DASHBOARD_ENABLED", "true").lower() == "true"
DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))

# Local vector tiles for the dashboard. Missing file: the browser may use OpenFreeMap.
MAP_PMTILES_PATH = Path(os.getenv("MAP_PMTILES_PATH", str(DATA_DIR / "maps" / "area.pmtiles")))

# In-memory track for the dashboard. Not written to SQLite. Lost on process restart.
POSITION_TRAIL_SECONDS = 6 * 60 * 60
# A fix this far, this soon, is drawn as a jump. It does not reject the note.
POSITION_JUMP_MIN_METERS = 500.0
POSITION_JUMP_MAX_SECONDS = 120.0

# Arrival bearing from the in-memory trail. The note pin stays on the reporter.
# A shorter chord is GPS noise. A longer one is the whole hike, not the arrival.
TRAVEL_MIN_METERS = 30.0
TRAVEL_MAX_METERS = 200.0
# Fixes inside this radius of the pin are standing still and do not set a heading.
TRAVEL_CLUSTER_METERS = 15.0
# Net speed of that chord. Slower is drift. Faster is not a walk up to the pin.
TRAVEL_MIN_SPEED_MPS = 0.4
TRAVEL_MAX_SPEED_MPS = 3.0

# Optional public label copied onto the OSM note. Not an OSM account name.
REPORTER_ALIAS_MAX_LEN = 16

# Logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Timezone
TZ = os.getenv("TZ", "America/Bogota")

# Meshtastic LoRa region for the USB gateway radio.
# Official Meshtastic mapping: Colombia → ANZ (same preset as Australia/NZ).
# Also used by several LATAM countries (e.g. Argentina, Chile); Brazil uses BR_902.
# See https://meshtastic.org/docs/configuration/region-by-country/
LORA_REGION = os.getenv("LORA_REGION", "ANZ").strip().upper()

# GPS validation thresholds (seconds)
# POS_GOOD: Position is considered "good" if less than this age
# POS_MAX: Maximum acceptable position age (reject if older)
# Note: With minimum broadcast interval of 60s, we allow up to 120s to account
# for mesh network latency and timing variations
POS_GOOD = 15
POS_MAX = 120  # Increased from 60 to 120 seconds to accommodate 60s broadcast minimum

# Deduplication settings
DEDUP_TIME_BUCKET_SECONDS = 120
DEDUP_LOCATION_PRECISION = 4  # decimal places for lat/lon

# OSM API
OSM_API_URL = "https://api.openstreetmap.org/api/0.6/notes.json"
OSM_RATE_LIMIT_SECONDS = 3
OSM_MAX_RETRIES = 3  # Maximum retry attempts for failed OSM API calls
OSM_RETRY_DELAY_SECONDS = 60  # Delay between retries

# Nominatim reverse geocoding API
NOMINATIM_API_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_RATE_LIMIT_SECONDS = 1  # Nominatim requires max 1 request per second
NOMINATIM_TIMEOUT = 5  # seconds

# Meshtastic message limits
MESHTASTIC_MAX_MESSAGE_LENGTH = 200  # Safe limit (theoretical max is ~237 bytes)

# Rate limiting per user
USER_RATE_LIMIT_WINDOW = 60  # seconds
USER_RATE_LIMIT_MAX_MESSAGES = 5  # max messages per window per user

# Device uptime thresholds (seconds)
DEVICE_UPTIME_RECENT = 120  # Device is "recently started" if uptime < this
DEVICE_UPTIME_GPS_WAIT = 60  # Wait time for GPS fix after device start

# Field reporter plugged into a second USB port (not SERIAL_PORT).
# Broadcast stays under POS_MAX (120 s) with one missed packet of margin.
FIELD_USB_SCAN_SECONDS = 3
FIELD_PROBE_TIMEOUT = 8
FIELD_POSITION_BROADCAST_SECS = 60
FIELD_GPS_UPDATE_SECS = 120
FIELD_SMART_MIN_INTERVAL_SECS = 15
FIELD_SMART_MIN_DISTANCE_M = 100

# Worker intervals (seconds)
WORKER_INTERVAL = 30
NOTIFICATION_ANTI_SPAM_WINDOW = 60  # seconds
NOTIFICATION_ANTI_SPAM_MAX = 3  # max notifications per window

# Daily broadcast (optional)
DAILY_BROADCAST_ENABLED = os.getenv("DAILY_BROADCAST_ENABLED", "false").lower() == "true"

# A node that hears no rebroadcast retries its own command for about 20 s and
# cannot receive while it transmits. The reply waits until that node has been
# quiet this long. Another copy restarts the wait. One second is still inside it.
REPLY_QUIET_SECONDS = 30

# Internationalization (i18n)
LANGUAGE = os.getenv("LANGUAGE", "es")  # Default: Spanish

# Project information
PROJECT_NAME = "OSM Mesh Notes Gateway"
