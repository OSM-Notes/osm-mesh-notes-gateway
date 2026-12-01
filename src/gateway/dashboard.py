"""HTML dashboard served by the gateway on the local network.

The page lists notes and draws them on a map, together with the in-memory
position track. It does not create, delete, or retry notes. The one write it
accepts is confirming the field profile for a second USB radio. A missing
osmnotes channel on the gateway radio is shown and is added with
scripts/configurar_canal_gateway.sh, not from this page.
"""

import html
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

import requests

from .config import DASHBOARD_ENABLED, DASHBOARD_HOST, DASHBOARD_PORT, MAP_PMTILES_PATH
from .database import Database
from .field_usb import FieldUsbService

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "dashboard_static"
_PMTILES_URL = "/maps/area.pmtiles"

_STATIC_TYPES = {
    "maplibre-gl.js": "text/javascript; charset=utf-8",
    "maplibre-gl.css": "text/css; charset=utf-8",
    "pmtiles.js": "text/javascript; charset=utf-8",
    "dashboard.js": "text/javascript; charset=utf-8",
    "dashboard.css": "text/css; charset=utf-8",
}

_STATUS_LABELS = {
    "pending": "En cola",
    "sending": "Enviando",
    "sent": "Publicada",
    "failed": "Fallida",
}

_internet_lock = threading.Lock()
_internet_cache = {"at": 0.0, "ok": False}


def osm_reachable(timeout: float = 3) -> bool:
    """Same connectivity check as #osmstatus: GET the OSM website."""
    try:
        response = requests.get("https://www.openstreetmap.org", timeout=timeout)
        return response.status_code == 200
    except requests.RequestException:
        return False


def cached_osm_reachable(max_age: float = 30.0) -> bool:
    """Avoid hitting OpenStreetMap on every dashboard refresh."""
    now = time.time()
    with _internet_lock:
        if now - _internet_cache["at"] < max_age:
            return bool(_internet_cache["ok"])
    ok = osm_reachable()
    with _internet_lock:
        _internet_cache["at"] = time.time()
        _internet_cache["ok"] = ok
    return ok


def basemap_kind(pmtiles_path: Optional[Path] = None) -> str:
    """``pmtiles`` when a local archive is on disk, otherwise the public fallback."""
    path = Path(pmtiles_path) if pmtiles_path is not None else MAP_PMTILES_PATH
    try:
        if path.is_file() and path.stat().st_size > 0:
            return "pmtiles"
    except OSError:
        return "openfreemap"
    return "openfreemap"


def _note_text(note: dict) -> str:
    """Reporter text plus the arrival line, when the trail produced one."""
    text = note.get("text_original") or ""
    approach = (note.get("approach_text") or "").strip()
    if approach:
        return f"{text}\n\n{approach}"
    return text


def live_state(
    db: Database,
    position_cache,
    internet_ok: bool,
    basemap: str,
    field_devices=None,
    gateway_channel: str = "",
) -> dict:
    """JSON body for the map and the table. Values are plain data, not HTML."""
    stats = db.get_gateway_status_stats()
    aliases = db.get_reporter_aliases()
    notes = []
    for note in db.get_recent_notes(limit=100):
        notes.append(
            {
                "queue_id": note.get("local_queue_id") or "",
                "created_at": str(note.get("created_at") or ""),
                "status": note.get("status") or "",
                "node_id": note.get("node_id") or "",
                "alias": note.get("reporter_alias") or "",
                "text": _note_text(note),
                "lat": note.get("lat"),
                "lon": note.get("lon"),
                "url": note.get("osm_note_url") or "",
                "error": note.get("last_error") or "",
            }
        )
    trails = []
    if position_cache is not None:
        for trail in position_cache.trail_snapshot():
            node_id = trail["node_id"]
            trails.append(
                {
                    "node_id": node_id,
                    "alias": aliases.get(node_id, ""),
                    "points": trail["points"],
                }
            )
    return {
        "internet_ok": internet_ok,
        "basemap": basemap,
        "stats": {
            "pending": int(stats["pending"]),
            "sent": int(stats["sent"]),
            "failed": int(stats.get("failed") or 0),
            "created_today": int(stats["created_today"]),
            "sent_today": int(stats["sent_today"]),
        },
        "notes": notes,
        "trails": trails,
        "field_usb": list(field_devices or []),
        "gateway_channel": gateway_channel or "",
    }


def render_dashboard(db: Database, internet_ok: bool) -> str:
    """HTML snapshot of the local queue. Every dynamic value is escaped."""
    state = live_state(db, None, internet_ok, "openfreemap")
    stats = state["stats"]
    internet = (
        '<p id="net" class="ok">Internet: conectado a OpenStreetMap</p>'
        if internet_ok
        else '<p id="net" class="bad">Internet: sin conexión. Las notas nuevas se encolan.</p>'
    )
    rows = []
    for note in state["notes"][:50]:
        label = _STATUS_LABELS.get(note["status"], note["status"])
        url = note["url"]
        if url:
            link = f'<a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>'
        else:
            link = "—"
        alias = note["alias"] or "—"
        rows.append(
            "<tr>"
            f"<td>{html.escape(note['queue_id'])}</td>"
            f"<td>{html.escape(note['created_at'])}</td>"
            f"<td>{html.escape(label)}</td>"
            f"<td>{html.escape(alias)}</td>"
            f"<td>{html.escape(note['node_id'])}</td>"
            f"<td>{html.escape(note['text'])}</td>"
            f"<td>{link}</td>"
            "</tr>"
        )
    body_rows = "\n".join(rows) if rows else "<tr><td colspan='7'>No hay notas.</td></tr>"
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OSM Mesh Notes</title>
<link rel="stylesheet" href="/static/maplibre-gl.css">
<link rel="stylesheet" href="/static/dashboard.css">
</head>
<body>
<h1>Puesto — notas y posiciones</h1>
{internet}
<p id="stats">En cola: {int(stats["pending"])}
· Publicadas: {int(stats["sent"])}
· Fallidas: {int(stats["failed"])}
· Hoy: {int(stats["created_today"])} creadas / {int(stats["sent_today"])} enviadas</p>
<p id="gateway-channel" class="bad" hidden></p>
<div id="field-usb" hidden></div>
<div class="toolbar">
  <button type="button" id="win-1h" class="on">Rastro: 1 h</button>
  <button type="button" id="win-6h">Rastro: 6 h</button>
  <span class="hint">El rastro se pierde si se reinicia el gateway. La última posición de cada radio no.</span>
</div>
<div id="map"></div>
<p class="legend">Círculo tenue: última posición oída. Halo: precisión que reportó el radio.
Línea: camino en memoria. Tramo rojo: salto de 500 m o más en menos de 2 min.
Punto sólido: nota. <a href="https://openmaptiles.org/">© OpenMapTiles</a>
<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap</a></p>
<table>
<thead>
<tr><th>Cola</th><th>Creada (UTC)</th><th>Estado</th><th>Equipo</th><th>Nodo</th><th>Texto</th><th>OSM</th></tr>
</thead>
<tbody id="notes">
{body_rows}
</tbody>
</table>
<p>La cola es solo lectura: este tablero no publica ni reintenta notas. Para reintentar una fallida, desde el radio: #osmretry. Un segundo radio USB sí se puede dejar listo para reportar desde la ficha de arriba.</p>
<script src="/static/maplibre-gl.js"></script>
<script src="/static/pmtiles.js"></script>
<script src="/static/dashboard.js"></script>
</body>
</html>
"""


def parse_byte_range(header: str, size: int) -> Optional[tuple]:
    """Single ``bytes=start-end`` range, or None when it cannot be served."""
    if size <= 0 or not header or not header.startswith("bytes="):
        return None
    spec = header[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            length = int(end_s)
            if length <= 0:
                return None
            start = max(0, size - length)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


def _make_handler(
    db: Database,
    position_cache=None,
    pmtiles_path: Optional[Path] = None,
    field_usb: Optional[FieldUsbService] = None,
    channel_status: Optional[Callable[[], str]] = None,
):
    tiles = Path(pmtiles_path) if pmtiles_path is not None else MAP_PMTILES_PATH

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                page = render_dashboard(db, cached_osm_reachable()).encode("utf-8")
                self._send_bytes(200, "text/html; charset=utf-8", page, cache="no-store")
                return
            if path == "/api/live":
                devices = field_usb.snapshot() if field_usb is not None else []
                warning = ""
                if channel_status is not None:
                    try:
                        warning = channel_status() or ""
                    except Exception:
                        logger.warning(
                            "dashboard could not read the gateway channel", exc_info=True
                        )
                        warning = ""
                body = json.dumps(
                    live_state(
                        db,
                        position_cache,
                        cached_osm_reachable(),
                        basemap_kind(tiles),
                        devices,
                        warning,
                    ),
                    ensure_ascii=False,
                ).encode("utf-8")
                self._send_bytes(200, "application/json; charset=utf-8", body, cache="no-store")
                return
            if path == _PMTILES_URL:
                self._send_pmtiles()
                return
            if path.startswith("/static/"):
                name = path[len("/static/") :]
                content_type = _STATIC_TYPES.get(name)
                file_path = STATIC_DIR / name if content_type else None
                if content_type and file_path is not None and file_path.is_file():
                    self._send_bytes(
                        200,
                        content_type,
                        file_path.read_bytes(),
                        cache="public, max-age=86400",
                    )
                    return
            self.send_error(404)

        def do_HEAD(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path != _PMTILES_URL or not tiles.is_file():
                self.send_error(404)
                return
            size = tiles.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.pmtiles")
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

        def do_POST(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path != "/api/field-node" or field_usb is None:
                self.send_error(405 if path != "/api/field-node" else 404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if length <= 0 or length > 4096:
                self.send_error(400)
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                port = body.get("port")
            except (UnicodeError, json.JSONDecodeError, AttributeError):
                self.send_error(400)
                return
            if not isinstance(port, str):
                self.send_error(400)
                return
            result = field_usb.configure(port)
            status = 200 if result.get("ok") else 409
            payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", payload, cache="no-store")

        def _send_pmtiles(self):
            if not tiles.is_file():
                self.send_error(404)
                return
            size = tiles.stat().st_size
            byte_range = parse_byte_range(self.headers.get("Range", ""), size)
            if self.headers.get("Range") and byte_range is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            if byte_range is None:
                start, end = 0, size - 1
                status = 200
            else:
                start, end = byte_range
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "application/vnd.pmtiles")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            with tiles.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(remaining, 64 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _send_bytes(self, status: int, content_type: str, payload: bytes, cache: str):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt: str, *args):
            message = fmt % args if args else fmt
            if "/maps/" in message or "/static/" in message or "/api/live" in message:
                return
            logger.info("dashboard %s", message)

    return Handler


class DashboardServer:
    """Daemon HTTP server. A port conflict is logged and does not stop the gateway."""

    def __init__(
        self,
        db: Database,
        position_cache=None,
        field_usb: Optional[FieldUsbService] = None,
        channel_status: Optional[Callable[[], str]] = None,
    ):
        self.db = db
        self.position_cache = position_cache
        self.field_usb = field_usb if field_usb is not None else FieldUsbService()
        self.channel_status = channel_status
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    def start(self):
        if not DASHBOARD_ENABLED:
            logger.info("Dashboard disabled (DASHBOARD_ENABLED=false)")
            return
        try:
            handler = _make_handler(
                self.db,
                self.position_cache,
                field_usb=self.field_usb,
                channel_status=self.channel_status,
            )
            self.field_usb.start()
            self.httpd = ThreadingHTTPServer((DASHBOARD_HOST, DASHBOARD_PORT), handler)
        except OSError as exc:
            logger.error(
                "Dashboard not started on %s:%s (%s). The mesh gateway continues.",
                DASHBOARD_HOST,
                DASHBOARD_PORT,
                exc,
            )
            self.httpd = None
            return
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, name="dashboard", daemon=True
        )
        self.thread.start()
        logger.info("Dashboard listening on http://%s:%s/", DASHBOARD_HOST, DASHBOARD_PORT)
        if MAP_PMTILES_PATH.is_file():
            logger.info("Dashboard basemap: %s", MAP_PMTILES_PATH)
        else:
            logger.info(
                "Dashboard basemap: no local PMTiles at %s "
                "(OpenFreeMap if the browser has internet)",
                MAP_PMTILES_PATH,
            )

    def stop(self):
        self.field_usb.stop()
        if self.httpd is None:
            return
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.thread = None
