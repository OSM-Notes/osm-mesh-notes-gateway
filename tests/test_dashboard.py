"""The field dashboard is a read-only HTML snapshot of the local queue."""

import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from gateway.dashboard import _make_handler, render_dashboard
from gateway.database import Database


def test_render_lists_states_and_escapes_text(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    queued = db.create_note("node-1", 4.6, -74.0, "<script>alert(1)</script>", "texto")
    published = db.create_note("node-1", 4.61, -74.01, "publicada", "publicada")
    db.update_note_sent(published, 42, "https://www.openstreetmap.org/note/42")
    failed = db.create_note("node-2", 4.62, -74.02, "rota", "rota")
    db.update_note_error(failed, "Solicitud inválida", retry_count=3)

    page = render_dashboard(db, internet_ok=False)
    assert queued in page
    assert "sin conexión" in page
    assert "En cola" in page
    assert "Publicada" in page
    assert "Fallida" in page
    assert "https://www.openstreetmap.org/note/42" in page
    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page
    assert 'id="map"' in page
    assert "<form" not in page.lower()


def test_http_get_is_ok_and_post_is_rejected(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    db.create_note("node-1", 4.6, -74.0, "hola", "hola")
    from gateway import dashboard as dashboard_mod

    dashboard_mod._internet_cache["at"] = 0.0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(db))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    patcher = patch("gateway.dashboard.osm_reachable", return_value=False)
    patcher.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as response:
            body = response.read().decode("utf-8")
            assert response.status == 200
            assert "hola" in body
        request = urllib.request.Request(f"http://127.0.0.1:{port}/", data=b"x", method="POST")
        with pytest_raises_http():
            urllib.request.urlopen(request)
    finally:
        patcher.stop()
        server.shutdown()
        server.server_close()


def test_live_json_and_pmtiles_range(tmp_path):
    import json

    from gateway.position_cache import PositionCache

    db = Database(db_path=tmp_path / "test.db")
    db.set_reporter_alias("node-1", "AngocA")
    queue_id = db.create_note("node-1", 4.6, -74.0, "hueco", "hueco", reporter_alias="AngocA")
    cache = PositionCache(db=db)
    cache.update("node-1", 4.61, -74.01, precision_m=20)
    archive = tmp_path / "area.pmtiles"
    archive.write_bytes(b"abcdefghij" * 10)

    from gateway import dashboard as dashboard_mod

    dashboard_mod._internet_cache["at"] = 0.0
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        _make_handler(db, cache, pmtiles_path=archive),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    patcher = patch("gateway.dashboard.osm_reachable", return_value=False)
    patcher.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/maps/area.pmtiles",
            headers={"Range": "bytes=0-3"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 206
            assert response.read() == b"abcd"
            assert response.headers["Content-Range"] == "bytes 0-3/100"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/live") as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["basemap"] == "pmtiles"
        assert payload["notes"][0]["queue_id"] == queue_id
        assert payload["notes"][0]["alias"] == "AngocA"
        assert payload["trails"][0]["alias"] == "AngocA"
        assert payload["trails"][0]["points"][0]["precision_m"] == 20
    finally:
        patcher.stop()
        server.shutdown()
        server.server_close()


def pytest_raises_http():
    return _HttpRaises()


class _HttpRaises:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            raise AssertionError("POST was accepted")
        assert exc_type is urllib.error.HTTPError
        assert exc.code == 405
        return True
