"""Tests for notification system."""

import logging
import sqlite3
import sys
from unittest.mock import MagicMock, Mock

import pytest

# Mock serial module before importing
sys.modules["serial"] = MagicMock()

from gateway.config import OSM_MAX_RETRIES
from gateway.database import Database
from gateway.meshtastic_serial import MeshtasticSerial
from gateway.notifications import NotificationManager


@pytest.fixture
def db(tmp_path):
    """Create temporary database."""
    db_path = tmp_path / "test.db"
    return Database(db_path=db_path)


@pytest.fixture
def serial():
    """Create mock serial."""
    serial = Mock(spec=MeshtasticSerial)
    serial.send_dm = Mock(return_value=True)
    serial.send_broadcast = Mock(return_value=True)
    return serial


@pytest.fixture
def notifications(serial, db, monkeypatch):
    """Create notification manager. Replies send immediately unless a test says otherwise."""
    monkeypatch.setattr("gateway.notifications.REPLY_QUIET_SECONDS", 0)
    return NotificationManager(serial, db)


def test_send_ack_success(notifications, serial):
    """Test sending success ACK."""
    notifications.send_ack(
        "node1",
        "success",
        local_queue_id="Q-0001",
        osm_note_id=12345,
        osm_note_url="https://osm.org/note/12345",
    )

    serial.send_dm.assert_called_once()
    call_args = serial.send_dm.call_args[0]
    assert call_args[0] == "node1"
    assert "12345" in call_args[1]
    assert "https://osm.org/note/12345" in call_args[1]


def test_send_ack_queued(notifications, serial):
    """Test sending queued ACK."""
    notifications.send_ack("node1", "queued", local_queue_id="Q-0001")

    serial.send_dm.assert_called_once()
    call_args = serial.send_dm.call_args[0]
    assert call_args[0] == "node1"
    assert "Q-0001" in call_args[1]


def test_send_ack_duplicate(notifications, serial):
    """Test sending duplicate ACK."""
    notifications.send_ack("node1", "duplicate")

    serial.send_dm.assert_called_once()
    call_args = serial.send_dm.call_args[0]
    assert call_args[0] == "node1"
    assert "ya estaba registrado" in call_args[1]


def test_send_reject(notifications, serial):
    """Test sending rejection message."""
    notifications.send_reject("node1", "Test rejection message")

    serial.send_dm.assert_called_once()
    call_args = serial.send_dm.call_args[0]
    assert call_args[0] == "node1"
    assert "Test rejection message" in call_args[1]


def test_send_replies_are_separate_messages(notifications, serial, monkeypatch):
    """The second DM is scheduled, so the receive thread does not sleep."""
    slept = []
    started = []

    class Timer:
        def __init__(self, interval, function, args=None, kwargs=None):
            self.interval = interval
            self.function = function
            self.args = args or ()
            self.kwargs = kwargs or {}
            self.daemon = False

        def start(self):
            started.append(self)

    monkeypatch.setattr("gateway.notifications.time.sleep", lambda seconds: slept.append(seconds))
    monkeypatch.setattr("gateway.notifications.threading.Timer", Timer)
    notifications.send_replies("node1", ["primero", "segundo"])

    assert [call.args[1] for call in serial.send_dm.call_args_list] == ["primero"]
    assert slept == []
    assert len(started) == 1
    assert started[0].interval == 3.5
    started[0].function(*started[0].args)
    assert [call.args[1] for call in serial.send_dm.call_args_list] == ["primero", "segundo"]
    assert all(call.kwargs["want_ack"] is True for call in serial.send_dm.call_args_list)


def test_reply_waits_until_the_node_stops_retrying(notifications, serial, monkeypatch):
    """Identical copies restart the wait and become one DM after the quiet period."""
    monkeypatch.setattr("gateway.notifications.REPLY_QUIET_SECONDS", 30)
    notifications.send_command_response("node1", "mismo")
    notifications.send_command_response("node1", "mismo")
    notifications.send_command_response("node1", "otro")
    serial.send_dm.assert_not_called()
    notifications._flush_replies("node1")
    messages = [call.args[1] for call in serial.send_dm.call_args_list]
    assert messages == ["mismo", "otro"]
    assert all(call.kwargs["want_ack"] is True for call in serial.send_dm.call_args_list)


def test_forget_runs_after_the_reply_is_sent(notifications, serial):
    order = []
    serial.send_dm.side_effect = lambda *args, **kwargs: order.append("send") or True
    notifications.send_command_response(
        "node1",
        "adiós",
        on_sent=lambda: order.append("forget"),
    )
    assert order == ["send", "forget"]


def test_five_osmstatus_always_send(notifications, db, serial, monkeypatch):
    """Command replies are not throttled: five #osmstatus produce five DMs."""
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: Mock(status_code=200))
    from gateway.commands import CommandProcessor
    from gateway.position_cache import PositionCache

    processor = CommandProcessor(db, PositionCache(db=db))
    for _ in range(5):
        cmd_type, response = processor.process_message("node1", "#osmstatus")
        assert cmd_type == "osmstatus"
        assert response
        notifications.send_command_response("node1", response)

    assert serial.send_dm.call_count == 5


def test_process_sent_notifications(notifications, db, serial):
    """Test processing sent notifications."""
    # Create sent note
    queue_id = db.create_note("node1", 1.0, 2.0, "test", "test")
    db.update_note_sent(queue_id, 12345, "https://osm.org/note/12345")

    notifications.process_sent_notifications()

    # Should send notification
    serial.send_dm.assert_called()
    # Should mark as notified
    note = db.get_note_by_queue_id(queue_id)
    assert note["notified_sent"] == 1


def test_process_sent_notifications_antispam(notifications, db, serial):
    """Five Q→Note in one minute: at most 3 individual DMs, then the summary."""
    notifications.geocoding.reverse_geocode = Mock(return_value=None)
    for i in range(5):
        queue_id = db.create_note("node1", 1.0, 2.0, f"test{i}", f"test{i}")
        db.update_note_sent(queue_id, 10000 + i, f"https://osm.org/note/{10000 + i}")

    notifications.process_sent_notifications()

    messages = [call.args[1] for call in serial.send_dm.call_args_list]
    individual = [message for message in messages if "Enviado desde cola" in message]
    summaries = [message for message in messages if "#osmlist" in message]
    assert len(individual) == 3
    assert len(summaries) == 1
    assert "Se enviaron" in summaries[0]
    assert all(db.get_note_by_queue_id(f"Q-{i:04d}")["notified_sent"] == 1 for i in range(1, 6))


def test_dry_run_mode(notifications, serial, monkeypatch):
    """Test dry run mode."""
    monkeypatch.setattr("gateway.config.DRY_RUN", True)

    notifications.send_ack("node1", "success", local_queue_id="Q-0001")

    # In dry run, should not actually send
    serial.send_dm.assert_not_called()


def test_process_failed_notifications_only_after_max_retries(notifications, db, serial):
    """Failure DM fires only for (intento N/N) and does not set notified_sent."""
    partial = db.create_note("node1", 1.0, 2.0, "partial", "partial")
    db.update_note_error(partial, "Error de conexión", retry_count=1)

    legacy = db.create_note("node1", 1.0, 2.0, "legacy", "legacy")
    db.update_note_error(legacy, "fallo intento/1 sin agotar")

    exhausted = db.create_note("node1", 1.0, 2.0, "exhausted", "exhausted")
    db.update_note_error(exhausted, "Error de conexión", retry_count=OSM_MAX_RETRIES)

    notifications.process_failed_notifications()

    serial.send_dm.assert_called_once()
    node_id, message = serial.send_dm.call_args[0]
    assert node_id == "node1"
    assert f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})" in message

    partial_note = db.get_note_by_queue_id(partial)
    legacy_note = db.get_note_by_queue_id(legacy)
    exhausted_note = db.get_note_by_queue_id(exhausted)
    assert partial_note["notified_failed"] == 0
    assert partial_note["notified_sent"] == 0
    assert legacy_note["notified_failed"] == 0
    assert legacy_note["notified_sent"] == 0
    assert exhausted_note["notified_failed"] == 1
    assert exhausted_note["notified_sent"] == 0

    serial.send_dm.reset_mock()
    notifications.process_failed_notifications()
    serial.send_dm.assert_not_called()


def test_failure_dm_is_split_before_it_exceeds_the_lora_payload(notifications, db, serial):
    """The notice with a 100-character error is 234 bytes. The radio stops at 233."""
    queue_id = db.create_note("node1", 1.0, 2.0, "long", "long")
    db.update_note_error(queue_id, "x" * 100, retry_count=OSM_MAX_RETRIES)

    notifications.process_failed_notifications()

    parts = [call.args[1] for call in serial.send_dm.call_args_list]
    assert len(parts) >= 2
    assert all(len(part.encode("utf-8")) <= 233 for part in parts)
    assert "múltiples intentos" in "".join(parts)
    assert db.get_note_by_queue_id(queue_id)["notified_failed"] == 1


def test_q_to_note_still_sent_after_failure_notification(notifications, db, serial):
    """A later send still emits Q→Note when notified_sent is 0."""
    notifications.geocoding.reverse_geocode = Mock(return_value=None)
    queue_id = db.create_note("node1", 1.0, 2.0, "later", "later")
    db.update_note_error(queue_id, "Error de conexión", retry_count=OSM_MAX_RETRIES)

    notifications.process_failed_notifications()
    assert db.get_note_by_queue_id(queue_id)["notified_sent"] == 0
    assert db.get_note_by_queue_id(queue_id)["notified_failed"] == 1

    serial.send_dm.reset_mock()
    db.update_note_sent(queue_id, 12345, "https://osm.org/note/12345")
    notifications.process_sent_notifications()

    serial.send_dm.assert_called_once()
    node_id, message = serial.send_dm.call_args[0]
    assert node_id == "node1"
    assert queue_id in message
    assert "12345" in message
    note = db.get_note_by_queue_id(queue_id)
    assert note["notified_sent"] == 1
    assert note["notified_failed"] == 1


def test_dry_run_process_notifications_log_only(notifications, db, serial, monkeypatch, caplog):
    """DRY_RUN logs Q→Note and failure DMs without calling send_dm."""
    monkeypatch.setattr("gateway.config.DRY_RUN", True)
    queue_sent = db.create_note("node1", 1.0, 2.0, "sent", "sent")
    db.update_note_sent(queue_sent, 12345, "https://osm.org/note/12345")
    queue_failed = db.create_note("node1", 1.0, 2.0, "fail", "fail")
    db.update_note_error(queue_failed, "Error de conexión", retry_count=OSM_MAX_RETRIES)

    with caplog.at_level(logging.INFO, logger="gateway.notifications"):
        notifications.process_sent_notifications()
        notifications.process_failed_notifications()

    serial.send_dm.assert_not_called()
    assert "[DRY_RUN] Would send Q→Note" in caplog.text
    assert queue_sent in caplog.text
    assert "[DRY_RUN] Would send failure notification" in caplog.text
    assert queue_failed in caplog.text
    assert db.get_note_by_queue_id(queue_sent)["notified_sent"] == 0
    failed = db.get_note_by_queue_id(queue_failed)
    assert failed["notified_sent"] == 0
    assert failed["notified_failed"] == 0


def test_notified_failed_column_migrated(tmp_path):
    """Existing databases gain notified_failed without touching notified_sent."""
    db_path = tmp_path / "legacy.db"
    marker = f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            local_queue_id TEXT UNIQUE NOT NULL,
            node_id TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            text_original TEXT NOT NULL,
            text_normalized TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            osm_note_id INTEGER,
            osm_note_url TEXT,
            sent_at TIMESTAMP,
            last_error TEXT,
            notified_sent INTEGER DEFAULT 0
        )
    """)
    conn.execute(
        """
        INSERT INTO notes (
            local_queue_id, node_id, created_at, lat, lon,
            text_original, text_normalized, status, last_error, notified_sent
        ) VALUES ('Q-0001', 'node1', '2026-01-01 00:00:00', 1.0, 2.0, 't', 't', 'pending', ?, 0)
        """,
        (f"Error de conexión {marker}",),
    )
    conn.commit()
    conn.close()

    db = Database(db_path=db_path)
    failed = db.get_failed_notes_for_notification()
    assert [note["local_queue_id"] for note in failed] == ["Q-0001"]
    assert failed[0]["notified_failed"] == 0
    assert failed[0]["notified_sent"] == 0

    db.mark_notified_failed("Q-0001")
    assert db.get_failed_notes_for_notification() == []
    note = db.get_note_by_queue_id("Q-0001")
    assert note["notified_sent"] == 0
    assert note["notified_failed"] == 1
