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


def _fail_response():
    response = Mock()
    response.status_code = 500
    response.text = "Internal Server Error"
    return response


def _ok_response(note_id):
    response = Mock()
    response.status_code = 200
    response.json.return_value = {"properties": {"id": note_id}}
    return response


@patch("gateway.osm_worker.requests.post")
def test_process_pending_retries_on_failure(mock_post, worker, db, monkeypatch):
    """One pass retries a failed note, then marks it sent and clears the counter."""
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
    mock_post.side_effect = [_fail_response(), _ok_response(12345)]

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
    """Three failures in one pass persist (intento 3/3); a new process does not retry."""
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
    mock_post.return_value = _fail_response()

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
    mock_post.side_effect = [_fail_response(), _ok_response(111), _ok_response(222)]

    sent_count = worker.process_pending(limit=10)

    assert sent_count == 2
    assert sleep_calls.count(OSM_RETRY_DELAY_SECONDS) == 1
    assert db.get_note_by_queue_id(first)["status"] == "sent"
    assert db.get_note_by_queue_id(second)["status"] == "sent"
    assert first not in worker.retry_counts
    assert second not in worker.retry_counts
