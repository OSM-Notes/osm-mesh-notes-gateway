"""Tests for automatic time correction functionality."""

import time
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

from gateway.database import Database
from gateway.main import Gateway


def _created_at(db, queue_id):
    with db._get_connection() as conn:
        row = conn.execute(
            "SELECT created_at FROM notes WHERE local_queue_id = ?", (queue_id,)
        ).fetchone()
    return row["created_at"]


def _shift_seconds(before, after):
    return (datetime.fromisoformat(after) - datetime.fromisoformat(before)).total_seconds()


@pytest.fixture
def db(tmp_path):
    """Create temporary database."""
    db_path = tmp_path / "test.db"
    return Database(db_path=db_path)


def test_startup_timestamp_storage(db):
    """Test storing and retrieving startup timestamp."""
    timestamp = time.time()

    # Initially should be None
    assert db.get_startup_timestamp() is None

    # Set timestamp
    db.set_startup_timestamp(timestamp)

    # Should retrieve the same timestamp
    retrieved = db.get_startup_timestamp()
    assert retrieved is not None
    assert abs(retrieved - timestamp) < 1.0  # Allow small floating point differences


def test_time_correction_applied_flag(db):
    """Test time correction applied flag."""
    # Initially should be False
    assert db.get_time_correction_applied() is False

    # Set to True
    db.set_time_correction_applied(True)
    assert db.get_time_correction_applied() is True

    # Set to False
    db.set_time_correction_applied(False)
    assert db.get_time_correction_applied() is False


def test_adjust_pending_notes_timestamps_no_pending(db):
    """Test adjusting timestamps when there are no pending notes."""
    # Create a sent note (should not be adjusted)
    db.create_note("node1", 1.0, 2.0, "test", "test")
    # Mark as sent
    with db._get_connection() as conn:
        conn.execute("UPDATE notes SET status = 'sent' WHERE node_id = 'node1'")
        conn.commit()

    # Try to adjust (should adjust 0 notes)
    adjusted = db.adjust_pending_notes_timestamps(3600.0)
    assert adjusted == 0


def test_adjust_pending_notes_timestamps_with_pending(db):
    """Test adjusting timestamps of pending notes."""
    # Create pending notes
    note1_id = db.create_note("node1", 1.0, 2.0, "test1", "test1")
    note2_id = db.create_note("node2", 3.0, 4.0, "test2", "test2")

    # Get original timestamps
    with db._get_connection() as conn:
        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (note1_id,))
        original_time1 = cursor.fetchone()["created_at"]

        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (note2_id,))
        original_time2 = cursor.fetchone()["created_at"]

    # Adjust by 2 hours (7200 seconds)
    offset = 7200.0
    adjusted = db.adjust_pending_notes_timestamps(offset)
    assert adjusted == 2

    # Verify timestamps were adjusted
    with db._get_connection() as conn:
        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (note1_id,))
        new_time1 = cursor.fetchone()["created_at"]

        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (note2_id,))
        new_time2 = cursor.fetchone()["created_at"]

    # Parse timestamps and verify difference
    orig_dt1 = datetime.fromisoformat(original_time1)
    new_dt1 = datetime.fromisoformat(new_time1)
    diff1 = (new_dt1 - orig_dt1).total_seconds()
    assert abs(diff1 - offset) < 1.0  # Allow small floating point differences

    orig_dt2 = datetime.fromisoformat(original_time2)
    new_dt2 = datetime.fromisoformat(new_time2)
    diff2 = (new_dt2 - orig_dt2).total_seconds()
    assert abs(diff2 - offset) < 1.0


def test_adjust_pending_notes_timestamps_ignores_sent(db):
    """Test that sent notes are not adjusted."""
    # Create notes
    db.create_note("node1", 1.0, 2.0, "pending", "pending")
    sent_id = db.create_note("node2", 3.0, 4.0, "sent", "sent")

    # Mark one as sent
    with db._get_connection() as conn:
        conn.execute("UPDATE notes SET status = 'sent' WHERE local_queue_id = ?", (sent_id,))
        conn.commit()

    # Get original timestamp of sent note
    with db._get_connection() as conn:
        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (sent_id,))
        original_sent_time = cursor.fetchone()["created_at"]

    # Adjust timestamps
    offset = 3600.0
    adjusted = db.adjust_pending_notes_timestamps(offset)
    assert adjusted == 1  # Only pending note adjusted

    # Verify sent note timestamp was NOT changed
    with db._get_connection() as conn:
        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (sent_id,))
        new_sent_time = cursor.fetchone()["created_at"]

    assert original_sent_time == new_sent_time


def test_adjust_pending_notes_timestamps_small_offset(db):
    """Test that small offsets (< 1 second) are ignored."""
    # Create pending note
    db.create_note("node1", 1.0, 2.0, "test", "test")

    # Try to adjust with small offset (0.5 seconds)
    adjusted = db.adjust_pending_notes_timestamps(0.5)
    assert adjusted == 0

    # Try with negative small offset
    adjusted = db.adjust_pending_notes_timestamps(-0.3)
    assert adjusted == 0


def test_adjust_pending_notes_timestamps_negative_offset(db):
    """Test adjusting timestamps with negative offset."""
    # Create pending note
    note_id = db.create_note("node1", 1.0, 2.0, "test", "test")

    # Get original timestamp
    with db._get_connection() as conn:
        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (note_id,))
        original_time = cursor.fetchone()["created_at"]

    # Adjust by -1 hour (negative offset)
    offset = -3600.0
    adjusted = db.adjust_pending_notes_timestamps(offset)
    assert adjusted == 1

    # Verify timestamp was adjusted backwards
    with db._get_connection() as conn:
        cursor = conn.execute("SELECT created_at FROM notes WHERE local_queue_id = ?", (note_id,))
        new_time = cursor.fetchone()["created_at"]

    orig_dt = datetime.fromisoformat(original_time)
    new_dt = datetime.fromisoformat(new_time)
    diff = (new_dt - orig_dt).total_seconds()
    assert abs(diff - offset) < 1.0


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.subprocess.run")
def test_is_ntp_synchronized_true(mock_subprocess, mock_meshtastic_serial):
    """Test NTP synchronization check when synchronized."""
    # Mock MeshtasticSerial to avoid import errors
    mock_meshtastic_serial.return_value = Mock()
    # Mock timedatectl output indicating synchronization
    mock_subprocess.return_value = Mock(
        returncode=0, stdout="System clock synchronized: yes\nNTP service: active"
    )

    gateway = Gateway()
    assert gateway._is_ntp_synchronized() is True
    mock_subprocess.assert_called_once()


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.subprocess.run")
def test_is_ntp_synchronized_false(mock_subprocess, mock_meshtastic_serial):
    """Test NTP synchronization check when not synchronized."""
    # Mock MeshtasticSerial to avoid import errors
    mock_meshtastic_serial.return_value = Mock()
    # Mock timedatectl output indicating no synchronization
    mock_subprocess.return_value = Mock(
        returncode=0, stdout="System clock synchronized: no\nNTP service: inactive"
    )

    gateway = Gateway()
    assert gateway._is_ntp_synchronized() is False


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.subprocess.run")
def test_is_ntp_synchronized_error(mock_subprocess, mock_meshtastic_serial):
    """Test NTP synchronization check when command fails."""
    # Mock MeshtasticSerial to avoid import errors
    mock_meshtastic_serial.return_value = Mock()
    # Mock subprocess error
    mock_subprocess.side_effect = FileNotFoundError("timedatectl not found")

    gateway = Gateway()
    assert gateway._is_ntp_synchronized() is False


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_check_and_apply_time_correction_not_synchronized(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """Test that correction is not applied when NTP is not synchronized."""
    # Mock MeshtasticSerial and PositionCache to avoid import errors and initialization issues
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = False

    gateway = Gateway()
    gateway._check_and_apply_time_correction()

    # Still waiting for NTP; this process may try again.
    assert gateway._time_correction_applied is False


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_check_and_apply_time_correction_small_offset(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """Test that correction is not applied for small offsets (< 60s)."""
    # Mock MeshtasticSerial and PositionCache to avoid import errors and initialization issues
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    gateway = Gateway()
    note_id = gateway.db.create_note("node1", 1.0, 2.0, "test", "test")
    original_time = _created_at(gateway.db, note_id)

    # 30s wall step and no monotonic advance: a real jump, still under 60s.
    gateway._startup_wall = 1_000_000.0
    gateway._startup_monotonic = 0.0
    with patch("gateway.main.time.time", return_value=1_000_030.0), patch(
        "gateway.main.time.monotonic", return_value=0.0
    ):
        gateway._check_and_apply_time_correction()

    assert gateway._time_correction_applied is True
    assert _created_at(gateway.db, note_id) == original_time


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_check_and_apply_time_correction_large_offset(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """Test that correction is applied for large offsets (> 60s)."""
    # Mock MeshtasticSerial and PositionCache to avoid import errors and initialization issues
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    gateway = Gateway()
    note_id = gateway.db.create_note("node1", 1.0, 2.0, "test", "test")
    original_time = _created_at(gateway.db, note_id)
    received_at = 1_000_000.0
    gateway.db.save_position("node1", 4.6, -74.0, received_at, 1)

    # Two-hour wall step with the monotonic clock held still: the jump is 7200s.
    gateway._startup_wall = 1_000_000.0
    gateway._startup_monotonic = 0.0
    with patch("gateway.main.time.time", return_value=1_007_200.0), patch(
        "gateway.main.time.monotonic", return_value=0.0
    ):
        gateway._check_and_apply_time_correction()

    assert gateway._time_correction_applied is True
    diff = _shift_seconds(original_time, _created_at(gateway.db, note_id))
    assert abs(diff - 7200.0) < 1.0
    cached = gateway.db.get_position("node1")
    assert abs(cached["received_at"] - (received_at + 7200.0)) < 1.0


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_check_and_apply_time_correction_already_applied(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """Test that correction is not applied twice."""
    # Mock MeshtasticSerial and PositionCache to avoid import errors and initialization issues
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    gateway = Gateway()
    gateway._time_correction_applied = True
    gateway._startup_wall = 1_000_000.0
    gateway._startup_monotonic = 0.0

    note_id = gateway.db.create_note("node1", 1.0, 2.0, "test", "test")
    original_time = _created_at(gateway.db, note_id)

    # A later jump in the same process must not be applied again.
    with patch("gateway.main.time.time", return_value=1_003_900.0), patch(
        "gateway.main.time.monotonic", return_value=300.0
    ):
        gateway._check_and_apply_time_correction()

    assert _created_at(gateway.db, note_id) == original_time


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_check_and_apply_time_correction_only_pending(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """Test that only pending notes are adjusted, not sent notes."""
    # Mock MeshtasticSerial and PositionCache to avoid import errors and initialization issues
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    gateway = Gateway()
    gateway._startup_wall = 1_000_000.0
    gateway._startup_monotonic = 0.0

    pending_id = gateway.db.create_note("node1", 1.0, 2.0, "pending", "pending")
    sent_id = gateway.db.create_note("node2", 3.0, 4.0, "sent", "sent")

    with gateway.db._get_connection() as conn:
        conn.execute("UPDATE notes SET status = 'sent' WHERE local_queue_id = ?", (sent_id,))
        conn.commit()

    original_pending_time = _created_at(gateway.db, pending_id)
    original_sent_time = _created_at(gateway.db, sent_id)

    with patch("gateway.main.time.time", return_value=1_007_200.0), patch(
        "gateway.main.time.monotonic", return_value=0.0
    ):
        gateway._check_and_apply_time_correction()

    assert (
        abs(_shift_seconds(original_pending_time, _created_at(gateway.db, pending_id)) - 7200.0)
        < 1.0
    )
    assert _created_at(gateway.db, sent_id) == original_sent_time


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_one_hour_jump_after_five_minutes_excludes_uptime(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """A 1h NTP step after 5 min uptime shifts notes by ~3600s, not ~3900s."""
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    gateway = Gateway()
    note_id = gateway.db.create_note("node1", 1.0, 2.0, "jump", "jump")
    original_time = _created_at(gateway.db, note_id)

    gateway._startup_wall = 1_000_000.0
    gateway._startup_monotonic = 1_000.0
    with patch("gateway.main.time.time", return_value=1_000_000.0 + 300.0 + 3600.0), patch(
        "gateway.main.time.monotonic", return_value=1_000.0 + 300.0
    ):
        gateway._check_and_apply_time_correction()

    diff = _shift_seconds(original_time, _created_at(gateway.db, note_id))
    assert abs(diff - 3600.0) < 1.0
    assert abs(diff - 3900.0) > 60.0


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_two_minutes_uptime_without_jump_does_not_adjust(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """Two minutes of uptime with no clock step leaves pending notes unchanged."""
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    gateway = Gateway()
    note_id = gateway.db.create_note("node1", 1.0, 2.0, "steady", "steady")
    original_time = _created_at(gateway.db, note_id)

    gateway._startup_wall = 2_000_000.0
    gateway._startup_monotonic = 10.0
    with patch("gateway.main.time.time", return_value=2_000_000.0 + 120.0), patch(
        "gateway.main.time.monotonic", return_value=10.0 + 120.0
    ):
        gateway._check_and_apply_time_correction()

    assert _created_at(gateway.db, note_id) == original_time
    assert gateway._time_correction_applied is True


@patch("gateway.main.MeshtasticSerial")
@patch("gateway.main.PositionCache")
@patch("gateway.main.Gateway._is_ntp_synchronized")
def test_second_startup_large_jump_still_adjusts(
    mock_ntp_check, mock_position_cache, mock_meshtastic_serial
):
    """A new process corrects a large jump even if SQLite already says applied."""
    mock_meshtastic_serial.return_value = Mock()
    mock_position_cache.return_value = Mock()
    mock_ntp_check.return_value = True

    first = Gateway()
    first.db.set_time_correction_applied(True)
    first._time_correction_applied = True

    second = Gateway()
    assert second.db.get_time_correction_applied() is True
    assert second._time_correction_applied is False

    note_id = second.db.create_note("node1", 1.0, 2.0, "restart", "restart")
    original_time = _created_at(second.db, note_id)
    second._startup_wall = 5_000_000.0
    second._startup_monotonic = 50.0
    with patch("gateway.main.time.time", return_value=5_000_000.0 + 3600.0 + 180.0), patch(
        "gateway.main.time.monotonic", return_value=50.0 + 180.0
    ):
        second._check_and_apply_time_correction()

    diff = _shift_seconds(original_time, _created_at(second.db, note_id))
    assert abs(diff - 3600.0) < 1.0
    assert second._time_correction_applied is True
