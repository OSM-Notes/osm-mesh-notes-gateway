"""Tests for command processing."""

import sqlite3
import time
from datetime import datetime

import pytest
import pytz

from gateway.commands import CommandProcessor
from gateway.database import Database
from gateway.position_cache import PositionCache


@pytest.fixture
def db(tmp_path):
    """Create temporary database."""
    db_path = tmp_path / "test.db"
    return Database(db_path=db_path)


@pytest.fixture
def position_cache(db):
    """Create position cache with database."""
    return PositionCache(db=db)


@pytest.fixture
def processor(db, position_cache):
    """Create command processor."""
    return CommandProcessor(db, position_cache)


def test_normalize_text(processor):
    """Test text normalization."""
    assert processor.normalize_text("  hello   world  ") == "hello world"
    assert processor.normalize_text("hello\n\nworld") == "hello world"
    assert processor.normalize_text("  test  ") == "test"


def test_extract_osmnote(processor):
    """Test osmnote extraction."""
    assert processor.extract_osmnote("#osmnote hello") == "hello"
    assert processor.extract_osmnote("#osm-note test") == "test"
    assert processor.extract_osmnote("#osm_note message") == "message"
    assert processor.extract_osmnote("#osmnote") == ""
    assert processor.extract_osmnote("no hashtag") is None


def test_extract_osmnote_word_boundary_bug(processor):
    """Test that #osmnotetest (without space) does NOT match #osmnote."""
    # This tests the bug fix: substring check vs regex word boundaries mismatch
    # Before fix: would return "#osmnotetest" (incorrect)
    # After fix: returns None (correct - not a valid #osmnote command)
    result = processor.extract_osmnote("#osmnotetest")
    assert result is None, "Should not match #osmnote when followed by text without space"

    # But with space it should work
    result2 = processor.extract_osmnote("#osmnote test")
    assert result2 == "test"

    # Edge case: at end of string should work
    result3 = processor.extract_osmnote("#osmnote")
    assert result3 == ""


def test_osmnote_empty_text(processor, db, position_cache):
    """Test osmnote with empty text."""
    node_id = "test_node"
    position_cache.update(node_id, 1.0, 2.0)

    cmd_type, response = processor.process_message(node_id, "#osmnote")
    assert cmd_type == "osmnote_reject"
    assert "Falta el texto" in response


def test_osmnote_no_gps(processor, db):
    """Test osmnote without GPS."""
    node_id = "test_node"

    cmd_type, response = processor.process_message(node_id, "#osmnote test message")
    assert cmd_type == "osmnote_reject"
    assert "no hay GPS" in response


def test_osmnote_stale_gps(processor, db, position_cache):
    """Test osmnote with stale GPS."""
    from gateway.config import POS_MAX

    node_id = "test_node"
    position_cache.update(node_id, 1.0, 2.0)
    # Simulate old position (older than POS_MAX)
    position_cache.positions[node_id].received_at = time.time() - (POS_MAX + 10)

    cmd_type, response = processor.process_message(node_id, "#osmnote test")
    assert cmd_type == "osmnote_reject"
    assert isinstance(response, tuple)
    reject, where = response
    assert "muy vieja" in reject
    age_bit = where.split("hace ", 1)[1].split("\n", 1)[0]
    assert age_bit.startswith("2 min 1") and age_bit.endswith("s")
    assert "1.00000, 2.00000" in where
    assert (
        "https://www.openstreetmap.org/?mlat=1.00000&mlon=2.00000#map=18/1.00000/2.00000" in where
    )


def test_osmnote_stale_gps_on_the_default_channel_names_osmnotes(processor, position_cache):
    """A stale fix heard on channel 0 is the firmware interval floor, not just old GPS.

    The wording is used only when the gateway radio's own channel 0 is a
    default channel. A private primary stays on the generic stale-GPS text.
    """
    from gateway.config import POS_MAX

    processor.primary_channel_is_default = True
    node_id = "test_node"
    position_cache.update(node_id, 1.0, 2.0, channel=0)
    position_cache.positions[node_id].received_at = time.time() - (POS_MAX + 10)

    cmd_type, response = processor.process_message(node_id, "#osmnote test")
    assert cmd_type == "osmnote_reject"
    assert isinstance(response, tuple)
    assert "osmnotes" in response[0]
    assert "AQ==" in response[0]
    assert "muy vieja" in response[0]

    other = "other_node"
    position_cache.update(other, 1.0, 2.0, channel=1)
    position_cache.positions[other].received_at = time.time() - (POS_MAX + 10)
    _cmd, other_response = processor.process_message(other, "#osmnote test")
    assert "osmnotes" not in other_response[0]
    assert "muy vieja" in other_response[0]

    processor.primary_channel_is_default = False
    private = "private_primary"
    position_cache.update(private, 1.0, 2.0, channel=0)
    position_cache.positions[private].received_at = time.time() - (POS_MAX + 10)
    _cmd, private_response = processor.process_message(private, "#osmnote test")
    assert "osmnotes" not in private_response[0]
    assert "muy vieja" in private_response[0]


def test_osmnote_stale_gps_english(processor, position_cache):
    """The follow-up DM uses the node's language."""
    from gateway.config import POS_MAX

    node_id = "test_node"
    processor.process_message(node_id, "#osmlang en")
    position_cache.update(node_id, 4.6, -74.08)
    position_cache.positions[node_id].received_at = time.time() - (POS_MAX + 10)

    cmd_type, response = processor.process_message(node_id, "#osmnote test")
    assert cmd_type == "osmnote_reject"
    assert isinstance(response, tuple)
    _reject, where = response
    assert where.startswith("Last position:")
    assert "ago" in where
    assert "4.60000, -74.08000" in where


def test_osmnote_does_not_refresh_position_age_on_text(processor, db, position_cache):
    """Text messages must not reset GPS age (would bypass POS_MAX)."""
    from gateway.config import POS_MAX

    node_id = "test_node"
    position_cache.update(node_id, 1.0, 2.0)
    stale_at = time.time() - (POS_MAX + 10)
    position_cache.positions[node_id].received_at = stale_at

    # Passing lat/lon with position_source=cache must still reject as stale
    cmd_type, response = processor.process_message(
        node_id,
        "#osmnote stale should reject",
        lat=1.0,
        lon=2.0,
        position_source="cache",
    )
    assert cmd_type == "osmnote_reject"
    assert isinstance(response, tuple)
    assert "muy vieja" in response[0]
    assert "1.00000, 2.00000" in response[1]
    # Age timestamp must be unchanged
    assert position_cache.positions[node_id].received_at == stale_at


def test_osmnote_success(processor, db, position_cache):
    """Test successful osmnote."""
    node_id = "test_node"
    position_cache.update(node_id, 1.0, 2.0)

    cmd_type, response = processor.process_message(node_id, "#osmnote test message")
    assert cmd_type == "osmnote_queued"
    assert response.startswith("Q-")


def test_osmnote_duplicate(processor, db, position_cache):
    """Test duplicate detection."""
    node_id = "test_node"
    position_cache.update(node_id, 1.0, 2.0)

    # First note
    cmd_type1, response1 = processor.process_message(node_id, "#osmnote test")
    assert cmd_type1 == "osmnote_queued"

    # Duplicate (same text, same location, same time bucket)
    cmd_type2, response2 = processor.process_message(node_id, "#osmnote test")
    assert cmd_type2 == "osmnote_duplicate"


def test_osmhelp(processor):
    """Test #osmhelp command."""
    cmd_type, response = processor.process_message("test_node", "#osmhelp")
    assert cmd_type == "osmhelp"
    assert response is not None
    assert "#osmnote" in response


def test_osmmorehelp(processor):
    """Test #osmmorehelp command."""
    cmd_type, response = processor.process_message("test_node", "#osmmorehelp")
    assert cmd_type == "osmmorehelp"
    assert response is not None
    assert "Quick Chat" in response or "quick chat" in response.lower()
    assert "Para crear una nota" in response or "Crea una nota" in response


def test_osmforget_names_only_this_radio(processor):
    """#osmforget tells the sender to drop the gateway node too."""
    cmd_type, response = processor.process_message("!6226a0c9", "#osmforget")
    assert cmd_type == "osmforget"
    assert "Olvidé este radio" in response
    assert "#osmstatus" in response
    again, same = processor.process_message("!6226a0c9", "#OSMFORGET")
    assert again == "osmforget"
    assert same == response


def test_osmstatus(processor):
    """Test #osmstatus command."""
    cmd_type, response = processor.process_message("test_node", "#osmstatus")
    assert cmd_type == "osmstatus"
    assert "Gateway activo" in response
    assert "Internet:" in response
    assert "Cola:" in response
    assert "Hoy:" in response
    assert "Último envío:" in response
    assert "Errores en cola:" in response


def test_osmstatus_with_sent_note(processor, db):
    """Rich status includes last send info after a note is marked sent."""

    node_id = "test_node"
    qid = db.create_note(node_id, 1.0, 2.0, "hello", "hello")
    db.update_note_sent(qid, 4242, "https://www.openstreetmap.org/note/4242")

    cmd_type, response = processor.process_message(node_id, "#osmstatus")
    assert cmd_type == "osmstatus"
    assert "Hoy:" in response
    assert "#4242" in response or "enviadas" in response


def test_osmcount(processor, db):
    """Test #osmcount command."""
    node_id = "test_node"

    # Create some notes
    db.create_note(node_id, 1.0, 2.0, "test1", "test1")
    db.create_note(node_id, 1.0, 2.0, "test2", "test2")

    cmd_type, response = processor.process_message(node_id, "#osmcount")
    assert cmd_type == "osmcount"
    assert response is not None
    assert "Total: 2" in response


def test_today_counts_bogota_2330_not_next_utc_day(processor, db, monkeypatch):
    """23:30 America/Bogota is today for #osmstatus and #osmcount, not the next UTC day."""
    monkeypatch.setattr("gateway.config.TZ", "America/Bogota")

    class _Response:
        status_code = 200

    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _Response())

    bogota = pytz.timezone("America/Bogota")
    created_local = bogota.localize(datetime(2026, 1, 15, 23, 30, 0))
    utc_stamp = created_local.astimezone(pytz.UTC).strftime("%Y-%m-%d %H:%M:%S")
    assert utc_stamp == "2026-01-16 04:30:00"

    node_id = "test_node"
    queue_id = db.create_note(node_id, 4.6, -74.08, "noche", "noche")
    conn = sqlite3.connect(db.db_path)
    try:
        conn.execute(
            """
            UPDATE notes
            SET created_at = ?, sent_at = ?, status = 'sent',
                osm_note_id = ?, osm_note_url = ?
            WHERE local_queue_id = ?
            """,
            (utc_stamp, utc_stamp, 77, "https://osm.org/note/77", queue_id),
        )
        conn.commit()
    finally:
        conn.close()

    def freeze(moment):
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return moment.replace(tzinfo=None)
                return moment.astimezone(tz)

        monkeypatch.setattr("gateway.database.datetime", FrozenDatetime)

    freeze(created_local)
    count_type, count_msg = processor.process_message(node_id, "#osmcount")
    status_type, status_msg = processor.process_message(node_id, "#osmstatus")
    assert count_type == "osmcount"
    assert status_type == "osmstatus"
    assert "Hoy: 1\n" in count_msg
    assert "Hoy: 1 enviadas / 1 nuevas" in status_msg
    assert db.get_node_stats(node_id, timezone="America/Bogota")["today"] == 1
    gateway = db.get_gateway_status_stats(timezone="America/Bogota")
    assert gateway["created_today"] == 1
    assert gateway["sent_today"] == 1

    # 00:30 the next Bogota day is still 16 Jan UTC, the stamp's UTC date.
    next_day = bogota.localize(datetime(2026, 1, 16, 0, 30, 0))
    freeze(next_day)
    _, count_later = processor.process_message(node_id, "#osmcount")
    _, status_later = processor.process_message(node_id, "#osmstatus")
    assert "Hoy: 0\n" in count_later
    assert "Hoy: 0 enviadas / 0 nuevas" in status_later
    assert db.get_node_stats(node_id, timezone="America/Bogota")["today"] == 0
    gateway_later = db.get_gateway_status_stats(timezone="America/Bogota")
    assert gateway_later["created_today"] == 0
    assert gateway_later["sent_today"] == 0


def test_osmlist(processor, db):
    """Test #osmlist command."""
    node_id = "test_node"

    # Create some notes
    db.create_note(node_id, 1.0, 2.0, "test1", "test1")
    db.create_note(node_id, 1.0, 2.0, "test2", "test2")

    cmd_type, response = processor.process_message(node_id, "#osmlist")
    assert cmd_type == "osmlist"
    assert "notas:" in response


def test_osmqueue(processor, db):
    """Test #osmqueue command."""
    node_id = "test_node"

    # Create pending note
    db.create_note(node_id, 1.0, 2.0, "test", "test")

    cmd_type, response = processor.process_message(node_id, "#osmqueue")
    assert cmd_type == "osmqueue"
    assert response is not None
    assert "Cola:" in response


def test_osmnote_rate_limiting(processor, position_cache):
    """Test that rate limiting is applied to osmnote commands."""
    node_id = "test_node"
    position_cache.update(node_id, 4.6097, -74.0817)

    from gateway.config import USER_RATE_LIMIT_MAX_MESSAGES

    # Send messages up to limit
    for i in range(USER_RATE_LIMIT_MAX_MESSAGES):
        cmd_type, response = processor.process_message(node_id, f"#osmnote test {i}")
        assert cmd_type == "osmnote_queued"

    # Next message should be rate limited
    cmd_type, response = processor.process_message(node_id, "#osmnote test final")
    assert cmd_type == "osmnote_reject"
    assert "Límite de mensajes" in response


def test_osmnote_no_rate_limit_on_help(processor):
    """Test that help commands are not rate limited."""
    node_id = "test_node"

    # Send many help commands - should all work
    for _i in range(10):
        cmd_type, response = processor.process_message(node_id, "#osmhelp")
        assert cmd_type == "osmhelp"
        assert response is not None


def test_osmnodes_empty(processor):
    """Test #osmnodes command with no known nodes."""
    cmd_type, response = processor.process_message("test_node", "#osmnodes")
    assert cmd_type == "osmnodes"
    assert "No hay nodos conocidos" in response or "No known nodes" in response


def test_osmnodes_with_positions(processor, db, position_cache):
    """Test #osmnodes command with known nodes."""
    import time

    # Add some positions to the cache
    node1 = "node1"
    node2 = "node2"
    node3 = "node3"

    position_cache.update(node1, 4.6097, -74.0817)
    time.sleep(0.1)  # Small delay to ensure different timestamps
    position_cache.update(node2, 4.6100, -74.0820)
    time.sleep(0.1)
    position_cache.update(node3, 4.6105, -74.0825)

    cmd_type, response = processor.process_message("test_node", "#osmnodes")
    assert cmd_type == "osmnodes"
    assert "Nodos en la red" in response or "nodes in the mesh" in response.lower()
    assert node1 in response
    assert node2 in response
    assert node3 in response
    assert "4.6097" in response or "4.609" in response  # Check coordinates are shown
    assert "-74.0817" in response or "-74.081" in response


def test_osmnodes_limits_to_20(processor, db, position_cache):
    """Test that #osmnodes limits output to 20 nodes."""
    import time

    # Add more than 20 nodes
    for i in range(25):
        node_id = f"node{i}"
        position_cache.update(node_id, 4.6097 + i * 0.0001, -74.0817 + i * 0.0001)
        time.sleep(0.01)  # Small delay

    cmd_type, response = processor.process_message("test_node", "#osmnodes")
    assert cmd_type == "osmnodes"
    assert "... y" in response or "... and" in response.lower()
    assert "5 más" in response or "5 more" in response.lower()  # Should show 25 - 20 = 5 more


def test_gps_rejects_do_not_consume_rate_limit(processor):
    """Waiting for a fix can be retried without hitting the 5-message cap."""
    for _ in range(8):
        cmd_type, response = processor.process_message("node-gps", "#osmnote sin fix")
        assert cmd_type == "osmnote_reject"
        assert "Límite" not in response


def test_created_notes_consume_rate_limit(processor, position_cache):
    """Only notes that are actually queued count toward the limit."""
    from gateway.config import USER_RATE_LIMIT_MAX_MESSAGES

    node_id = "!abc12345"
    position_cache.update(node_id, 4.6097, -74.0817)
    for index in range(USER_RATE_LIMIT_MAX_MESSAGES):
        cmd_type, _response = processor.process_message(node_id, f"#osmnote reporte {index}")
        assert cmd_type == "osmnote_queued"

    cmd_type, response = processor.process_message(node_id, "#osmnote reporte extra")
    assert cmd_type == "osmnote_reject"
    assert "Límite" in response
