"""Tests for OSM worker."""

import importlib.util
import sys
import time
from unittest.mock import MagicMock, Mock, patch

import pytest

if importlib.util.find_spec("requests") is None:
    sys.modules["requests"] = MagicMock()

from gateway.config import OSM_MAX_RETRIES, note_page_url
from gateway.database import Database
from gateway.osm_worker import OSMWorker


@pytest.fixture
def db(tmp_path):
    """Create temporary database."""
    db_path = tmp_path / "test.db"
    return Database(db_path=db_path)


@pytest.fixture
def worker(db):
    """Create OSM worker."""
    return OSMWorker(db)


@patch("gateway.osm_worker.requests.post")
def test_send_note_dry_run(mock_post, worker, monkeypatch):
    """DRY_RUN returns the mock id and does not call the network."""
    monkeypatch.setattr("gateway.config.DRY_RUN", True)
    monkeypatch.setattr(
        "gateway.config.OSM_API_URL",
        "https://api.openstreetmap.org/api/0.6/notes.json",
    )

    result = worker.send_note(lat=1.0, lon=2.0, text="Test note")
    assert result["id"] == 999999
    assert result["url"] == "https://www.openstreetmap.org/note/999999"
    mock_post.assert_not_called()


@patch("gateway.osm_worker.requests.post")
def test_send_note_success(mock_post, worker, monkeypatch):
    """Test successful note sending."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    monkeypatch.setattr(
        "gateway.config.OSM_API_URL",
        "https://api.openstreetmap.org/api/0.6/notes.json",
    )

    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 12345}}
    mock_post.return_value = mock_response

    result = worker.send_note(lat=1.0, lon=2.0, text="Test note", locale="en")

    assert result is not None
    assert result["id"] == 12345
    assert result["url"] == "https://www.openstreetmap.org/note/12345"
    mock_post.assert_called_once()
    assert "json" not in mock_post.call_args.kwargs
    body = mock_post.call_args.kwargs["data"]
    assert body["lat"] == 1.0
    assert body["lon"] == 2.0
    assert body["text"].startswith("Test note")
    assert body["text"].endswith(
        "\n\n---\nCreated via OSM Mesh Notes Gateway (LoRa mesh → OSM Notes)"
    )
    assert mock_post.call_args.args[0] == "https://api.openstreetmap.org/api/0.6/notes.json"


@patch("gateway.osm_worker.requests.post")
def test_send_note_uses_the_development_api(mock_post, worker, monkeypatch):
    """A configured development API receives the POST and the note link."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    dev_api = "https://master.apis.dev.openstreetmap.org/api/0.6/notes.json"
    monkeypatch.setattr("gateway.config.OSM_API_URL", dev_api)

    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 77}}
    mock_post.return_value = mock_response

    result = worker.send_note(lat=1.0, lon=2.0, text="Practice", locale="en")

    assert mock_post.call_args.args[0] == dev_api
    assert result["url"] == "https://master.apis.dev.openstreetmap.org/note/77"

    monkeypatch.setattr(
        "gateway.config.OSM_API_URL",
        "https://api.openstreetmap.org/api/0.6/notes.json",
    )
    assert note_page_url(7) == "https://www.openstreetmap.org/note/7"


@patch("gateway.osm_worker.requests.post")
def test_send_note_api_error(mock_post, worker, monkeypatch):
    """Test API error handling."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)

    mock_response = Mock()
    mock_response.status_code = 400
    mock_response.text = "Bad Request"
    mock_post.return_value = mock_response

    result = worker.send_note(lat=1.0, lon=2.0, text="Test note")

    assert result is None


@patch("gateway.osm_worker.requests.post")
def test_send_note_timeout(mock_post, worker, monkeypatch):
    """Test timeout handling."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)

    import requests

    mock_post.side_effect = requests.exceptions.Timeout()

    result = worker.send_note(lat=1.0, lon=2.0, text="Test note")

    assert result is None


@patch("gateway.osm_worker.requests.post")
def test_send_note_connection_error(mock_post, worker, monkeypatch):
    """Test connection error handling."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)

    import requests

    mock_post.side_effect = requests.exceptions.ConnectionError()

    result = worker.send_note(lat=1.0, lon=2.0, text="Test note")

    assert result is None


def test_process_pending_dry_run_leaves_note_pending(worker, db, monkeypatch):
    """Practice mode must not close the row with the mock OSM id."""
    monkeypatch.setattr("gateway.config.DRY_RUN", True)
    queue_id = db.create_note("node1", 1.0, 2.0, "taller", "taller")

    assert worker.process_pending(limit=10) == 0

    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert note["osm_note_id"] is None


@patch("gateway.osm_worker.OSMWorker.post_outcome")
def test_process_pending_success(mock_send, worker, db):
    """Test processing pending notes successfully."""
    queue_id = db.create_note("node1", 1.0, 2.0, "test", "test")

    mock_send.return_value = ({"id": 12345, "url": "https://osm.org/note/12345"}, None, False)

    sent_count = worker.process_pending(limit=10)

    assert sent_count == 1
    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "sent"
    assert note["osm_note_id"] == 12345


@patch("gateway.osm_worker.requests.post")
def test_process_pending_failure(mock_post, worker, db, monkeypatch):
    """Test processing pending notes with failure."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    monkeypatch.setattr("gateway.osm_worker.time.sleep", lambda seconds: None)

    queue_id = db.create_note("node1", 1.0, 2.0, "test", "test")

    mock_response = Mock()
    mock_response.status_code = 500
    mock_response.text = "Internal Server Error"
    mock_post.return_value = mock_response

    sent_count = worker.process_pending(limit=10)

    assert sent_count == 0
    assert mock_post.call_count == 1
    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert note["last_error"] is not None
    assert f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})" not in note["last_error"]
    assert queue_id not in worker.retry_counts


@patch("gateway.osm_worker.requests.post")
def test_rate_limiting(mock_post, worker, monkeypatch):
    """Test rate limiting."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)

    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 1}}
    mock_post.return_value = mock_response

    start_time = time.time()
    result1 = worker.send_note(1.0, 2.0, "test1")
    result2 = worker.send_note(1.0, 2.0, "test2")
    elapsed = time.time() - start_time

    assert elapsed >= 2.5, f"Rate limiting not working: elapsed={elapsed}"
    assert result1 is not None
    assert result2 is not None
