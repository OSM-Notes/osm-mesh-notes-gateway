"""Read-only HTML dashboard served by the gateway on the local network.

The page lists notes that arrived, notes still queued, notes published to OSM,
and whether OpenStreetMap is reachable. It does not create, delete, or retry
notes. Those actions stay on the mesh.
"""

import html
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

import requests

from .config import DASHBOARD_ENABLED, DASHBOARD_HOST, DASHBOARD_PORT
from .database import Database

logger = logging.getLogger(__name__)

_STATUS_LABELS = {
    "pending": "En cola",
    "sending": "Enviando",
    "sent": "Publicada",
    "failed": "Fallida",
}


def osm_reachable(timeout: float = 3) -> bool:
    """Same connectivity check as #osmstatus: GET the OSM website."""
    try:
        response = requests.get("https://www.openstreetmap.org", timeout=timeout)
        return response.status_code == 200
    except requests.RequestException:
        return False


def render_dashboard(db: Database, internet_ok: bool) -> str:
    """HTML snapshot of the local queue. Every dynamic value is escaped."""
    stats = db.get_gateway_status_stats()
    notes = db.get_recent_notes(limit=50)
    internet = (
        '<p class="ok">Internet: conectado a OpenStreetMap</p>'
        if internet_ok
        else '<p class="bad">Internet: sin conexión. Las notas nuevas se encolan.</p>'
    )
    rows = []
    for note in notes:
        status = note.get("status") or ""
        label = _STATUS_LABELS.get(status, status)
        url = note.get("osm_note_url") or ""
        if url:
            link = f'<a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>'
        else:
            link = "—"
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(note.get('local_queue_id') or ''))}</td>"
            f"<td>{html.escape(str(note.get('created_at') or ''))}</td>"
            f"<td>{html.escape(label)}</td>"
            f"<td>{html.escape(str(note.get('node_id') or ''))}</td>"
            f"<td>{html.escape(str(note.get('text_original') or ''))}</td>"
            f"<td>{link}</td>"
            "</tr>"
        )
    body_rows = "\n".join(rows) if rows else "<tr><td colspan='6'>No hay notas.</td></tr>"
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OSM Mesh Notes</title>
<style>
body {{ font-family: sans-serif; margin: 1.5rem; color: #1a1a1a; }}
.ok {{ color: #146c36; font-weight: 600; }}
.bad {{ color: #8a1f1f; font-weight: 600; }}
table {{ border-collapse: collapse; width: 100%; }}
td, th {{ border-bottom: 1px solid #ccc; text-align: left; padding: 0.35rem; vertical-align: top; }}
</style>
</head>
<body>
<h1>Puesto — notas de la malla</h1>
{internet}
<p>En cola: {int(stats["pending"])}
· Publicadas: {int(stats["sent"])}
· Fallidas: {int(stats.get("failed", 0))}
· Hoy: {int(stats["created_today"])} creadas / {int(stats["sent_today"])} enviadas</p>
<table>
<thead>
<tr><th>Cola</th><th>Creada (UTC)</th><th>Estado</th><th>Nodo</th><th>Texto</th><th>OSM</th></tr>
</thead>
<tbody>
{body_rows}
</tbody>
</table>
<p>Solo lectura. Este tablero no publica ni reintenta notas. Para reintentar una fallida, desde el radio: #osmretry.</p>
</body>
</html>
"""


def _make_handler(db: Database):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path not in ("/", "/index.html"):
                self.send_error(404)
                return
            page = render_dashboard(db, osm_reachable()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):  # noqa: N802
            self.send_error(405)

        def log_message(self, fmt: str, *args):
            logger.info("dashboard " + fmt, *args)

    return Handler


class DashboardServer:
    """Daemon HTTP server. A port conflict is logged and does not stop the gateway."""

    def __init__(self, db: Database):
        self.db = db
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    def start(self):
        if not DASHBOARD_ENABLED:
            logger.info("Dashboard disabled (DASHBOARD_ENABLED=false)")
            return
        try:
            handler = _make_handler(self.db)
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

    def stop(self):
        if self.httpd is None:
            return
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.thread = None
