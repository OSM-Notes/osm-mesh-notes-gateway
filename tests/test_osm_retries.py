"""Tests for OSM API retry logic."""

import importlib.util
import sys
import time
from unittest.mock import MagicMock, Mock, patch

import pytest

if importlib.util.find_spec("requests") is None:
    sys.modules["requests"] = MagicMock()

from gateway.config import OSM_MAX_RETRIES, OSM_RETRY_DELAY_SECONDS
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


def test_parse_osm_error_400(worker):
    """Test parsing of 400 error."""
    error_msg = worker._parse_osm_error(400, "Bad Request")
    assert "inválida" in error_msg or "incorrectos" in error_msg


def test_parse_osm_error_403(worker):
    """Test parsing of 403 error."""
    error_msg = worker._parse_osm_error(403, "Forbidden")
    assert "denegado" in error_msg or "rate limiting" in error_msg


def test_parse_osm_error_429(worker):
    """Test parsing of 429 error."""
    error_msg = worker._parse_osm_error(429, "Too Many Requests")
    assert "Demasiadas solicitudes" in error_msg or "rate limiting" in error_msg


def test_parse_osm_error_500(worker):
    """Test parsing of 500 error."""
    error_msg = worker._parse_osm_error(500, "Internal Server Error")
    assert "servidor" in error_msg or "Error del servidor" in error_msg


def test_parse_osm_error_503(worker):
    """Test parsing of 503 error."""
    error_msg = worker._parse_osm_error(503, "Service Unavailable")
    assert "no disponible" in error_msg or "temporalmente" in error_msg


def test_parse_osm_error_unknown(worker):
    """Test parsing of unknown error."""
    error_msg = worker._parse_osm_error(999, "Unknown Error")
    assert "Unknown Error" in error_msg or "Error desconocido" in error_msg


def _mock_sleep(monkeypatch):
    sleep_calls = []

    def mock_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(time, "sleep", mock_sleep)
    return sleep_calls


def _fail_response(status_code=500, text="Internal Server Error"):
    response = Mock()
    response.status_code = status_code
    response.text = text
    return response


def _permanent_failure():
    return _fail_response(400, "Bad Request")


def _ok_response(note_id):
    response = Mock()
    response.status_code = 200
    response.json.return_value = {"properties": {"id": note_id}}
    return response


@patch("gateway.osm_worker.requests.post")
def test_process_pending_retries_on_failure(mock_post, worker, db, monkeypatch):
    """A definitive 400 is retried in the same pass, then the note is sent."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    sleep_calls = _mock_sleep(monkeypatch)
    persisted_attempts = []
    original_update = db.update_note_error

    def record_error(local_queue_id, error, retry_count=None):
        persisted_attempts.append(retry_count)
        return original_update(local_queue_id, error, retry_count=retry_count)

    monkeypatch.setattr(db, "update_note_error", record_error)

    queue_id = db.create_note(
        node_id="test_node", lat=4.6097, lon=-74.0817, text_original="test", text_normalized="test"
    )
    mock_post.side_effect = [_permanent_failure(), _ok_response(12345)]

    sent_count = worker.process_pending(limit=10)

    assert sent_count == 1
    assert mock_post.call_count == 2
    assert persisted_attempts == [1]
    assert sleep_calls.count(OSM_RETRY_DELAY_SECONDS) == 1
    assert queue_id not in worker.retry_counts

    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "sent"
    assert f"(intento 1/{OSM_MAX_RETRIES})" in note["last_error"]
    assert f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})" not in note["last_error"]
    assert note["notified_sent"] == 0
    assert db.get_failed_notes_for_notification() == []
    pending = db.get_pending_for_notification()
    assert [row["local_queue_id"] for row in pending] == [queue_id]


@patch("gateway.osm_worker.requests.post")
def test_process_pending_max_retries_exceeded(mock_post, worker, db, monkeypatch):
    """Three definitive 400s persist (intento 3/3); a new process does not retry."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    sleep_calls = _mock_sleep(monkeypatch)
    persisted_attempts = []
    original_update = db.update_note_error

    def record_error(local_queue_id, error, retry_count=None):
        persisted_attempts.append(retry_count)
        return original_update(local_queue_id, error, retry_count=retry_count)

    monkeypatch.setattr(db, "update_note_error", record_error)

    queue_id = db.create_note(
        node_id="test_node", lat=4.6097, lon=-74.0817, text_original="test", text_normalized="test"
    )
    mock_post.return_value = _permanent_failure()

    sent_count = worker.process_pending(limit=10)
    assert sent_count == 0
    assert mock_post.call_count == OSM_MAX_RETRIES
    assert persisted_attempts == [1, 2, 3]
    assert sleep_calls.count(OSM_RETRY_DELAY_SECONDS) == OSM_MAX_RETRIES - 1
    assert worker.retry_counts[queue_id] == OSM_MAX_RETRIES

    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})" in note["last_error"]
    assert note["notified_sent"] == 0
    assert note["notified_failed"] == 0
    failed = db.get_failed_notes_for_notification()
    assert [row["local_queue_id"] for row in failed] == [queue_id]

    sent_count = worker.process_pending(limit=10)
    assert sent_count == 0
    assert mock_post.call_count == OSM_MAX_RETRIES

    fresh = OSMWorker(db)
    assert fresh.process_pending(limit=10) == 0
    assert mock_post.call_count == OSM_MAX_RETRIES

    db.update_note_sent(queue_id, 999, "https://osm.org/note/999")
    assert db.get_failed_notes_for_notification() == []
    pending = db.get_pending_for_notification()
    assert [row["local_queue_id"] for row in pending] == [queue_id]
    assert db.get_note_by_queue_id(queue_id)["notified_sent"] == 0


@patch("gateway.osm_worker.requests.post")
def test_process_pending_retry_delay(mock_post, worker, db, monkeypatch):
    """The 60s pause is between failures of one note, not between successful notes."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    sleep_calls = _mock_sleep(monkeypatch)

    first = db.create_note(
        node_id="test_node", lat=4.6097, lon=-74.0817, text_original="a", text_normalized="a"
    )
    second = db.create_note(
        node_id="test_node", lat=4.61, lon=-74.08, text_original="b", text_normalized="b"
    )
    mock_post.side_effect = [_permanent_failure(), _ok_response(111), _ok_response(222)]

    sent_count = worker.process_pending(limit=10)

    assert sent_count == 2
    assert sleep_calls.count(OSM_RETRY_DELAY_SECONDS) == 1
    assert db.get_note_by_queue_id(first)["status"] == "sent"
    assert db.get_note_by_queue_id(second)["status"] == "sent"
    assert first not in worker.retry_counts
    assert second not in worker.retry_counts


def test_status_is_transient(worker):
    """Rate limits and server errors stay queued. A bad request does not."""
    assert worker._status_is_transient(500, "Internal Server Error")
    assert worker._status_is_transient(503, "unavailable")
    assert worker._status_is_transient(429, "Too Many Requests")
    assert worker._status_is_transient(403, "You are being rate limited")
    assert worker._status_is_transient(403, "Too many requests") is True
    assert worker._status_is_transient(403, "Forbidden") is False
    assert worker._status_is_transient(400, "Bad Request") is False


@patch("gateway.osm_worker.requests.post")
def test_connection_error_three_cycles_stays_eligible(mock_post, worker, db, monkeypatch):
    """Offline cycles do not burn the permanent retry budget."""
    import requests

    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    sleep_calls = _mock_sleep(monkeypatch)
    queue_id = db.create_note(
        node_id="test_node", lat=4.6097, lon=-74.0817, text_original="test", text_normalized="test"
    )
    mock_post.side_effect = requests.exceptions.ConnectionError("offline")

    for _ in range(3):
        assert worker.process_pending(limit=10) == 0

    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert "(intento" not in (note["last_error"] or "")
    assert queue_id not in worker.retry_counts
    assert mock_post.call_count == 3
    assert sleep_calls.count(OSM_RETRY_DELAY_SECONDS) == 0
    assert db.get_failed_notes_for_notification() == []

    mock_post.side_effect = None
    mock_post.return_value = _ok_response(4242)
    assert worker.process_pending(limit=10) == 1
    assert db.get_note_by_queue_id(queue_id)["osm_note_id"] == 4242


@patch("gateway.osm_worker.requests.post")
def test_exhausted_notes_do_not_block_newer_pending(mock_post, worker, db, monkeypatch):
    """Ten permanently failed rows must not occupy the worker limit."""
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    _mock_sleep(monkeypatch)

    exhausted_ids = []
    for index in range(10):
        queue_id = db.create_note(
            node_id="test_node",
            lat=4.6 + index * 0.01,
            lon=-74.0,
            text_original=f"old {index}",
            text_normalized=f"old {index}",
        )
        db.update_note_error(queue_id, "Solicitud inválida", retry_count=OSM_MAX_RETRIES)
        exhausted_ids.append(queue_id)

    fresh_id = db.create_note(
        node_id="test_node",
        lat=4.7,
        lon=-74.1,
        text_original="fresh",
        text_normalized="fresh",
    )
    mock_post.return_value = _ok_response(77)

    assert worker.process_pending(limit=10) == 1
    assert mock_post.call_count == 1
    assert db.get_note_by_queue_id(fresh_id)["status"] == "sent"
    for queue_id in exhausted_ids:
        assert db.get_note_by_queue_id(queue_id)["status"] == "pending"


@patch("gateway.osm_worker.requests.post")
def test_immediate_send_connection_error_stays_retriable(mock_post, worker, db, monkeypatch):
    """The inline send does not write a permanent attempt when the network is down."""
    import requests

    from gateway.main import Gateway

    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    queue_id = db.create_note(
        node_id="test_node", lat=4.6097, lon=-74.0817, text_original="test", text_normalized="test"
    )
    gateway = Gateway.__new__(Gateway)
    gateway.db = db
    gateway.osm_worker = worker
    mock_post.side_effect = requests.exceptions.ConnectionError("offline")

    assert gateway._try_immediate_send(queue_id) is None

    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert note["last_error"] is None
    assert note["notified_sent"] == 0

    assert worker.process_pending(limit=10) == 0
    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert "(intento" not in (note["last_error"] or "")


@patch("gateway.osm_worker.requests.post")
def test_immediate_and_worker_post_once(mock_post, worker, db, monkeypatch):
    """Overlapping immediate send and the worker create a single OSM note."""
    import threading

    from gateway.main import Gateway

    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    queue_id = db.create_note(
        node_id="test_node", lat=4.6097, lon=-74.0817, text_original="test", text_normalized="test"
    )
    gateway = Gateway.__new__(Gateway)
    gateway.db = db
    gateway.osm_worker = worker

    def slow_post(*_args, **_kwargs):
        time.sleep(0.2)
        return _ok_response(55)

    mock_post.side_effect = slow_post
    start = threading.Barrier(2)
    errors = []

    def run_immediate():
        try:
            start.wait(timeout=2)
            gateway._try_immediate_send(queue_id)
        except Exception as exc:  # pragma: no cover - surfaces thread failures
            errors.append(exc)

    def run_worker():
        try:
            start.wait(timeout=2)
            worker.process_pending(limit=10)
        except Exception as exc:  # pragma: no cover - surfaces thread failures
            errors.append(exc)

    threads = [
        threading.Thread(target=run_immediate),
        threading.Thread(target=run_worker),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert errors == []
    assert mock_post.call_count == 1
    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "sent"
    assert note["osm_note_id"] == 55
