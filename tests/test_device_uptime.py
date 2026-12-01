"""Tests for device uptime detection and handling."""

import time

import pytest

from gateway.commands import CommandProcessor
from gateway.config import DEVICE_UPTIME_GPS_WAIT, DEVICE_UPTIME_RECENT, POS_MAX
from gateway.database import Database
from gateway.position_cache import PositionCache


@pytest.fixture
def db(tmp_path):
    """Create temporary database."""
    db_path = tmp_path / "test.db"
    return Database(db_path=db_path)


@pytest.fixture
def position_cache(db):
    """Create position cache."""
    return PositionCache(db=db)


@pytest.fixture
def processor(db, position_cache):
    """Create command processor."""
    return CommandProcessor(db, position_cache)


def test_recent_device_start_no_position(processor):
    """Test that recent device start without position gives helpful message."""
    node_id = "test_node"

    # Device started recently (less than DEVICE_UPTIME_RECENT seconds ago)
    device_uptime = DEVICE_UPTIME_RECENT - 10  # 10 seconds ago

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=device_uptime
    )

    assert cmd_type == "osmnote_reject"
    # 110 s is still a recent boot, past the numbered wait window.
    assert "se prendió hace poco" in response
    assert "un poco más" in response
    assert "0 segundos" not in response


def test_recent_device_start_with_stale_position(processor, position_cache):
    """Test that recent device start with stale position gives helpful message."""
    node_id = "test_node"
    position_cache.update(node_id, 4.6097, -74.0817)

    # Make position stale
    position_cache.positions[node_id].received_at = time.time() - 150

    # Device started recently
    device_uptime = DEVICE_UPTIME_RECENT - 10

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=device_uptime
    )

    assert cmd_type == "osmnote_reject"
    assert "se prendió hace poco" in response
    assert "un poco más" in response
    assert "muy vieja" not in response
    assert "openstreetmap.org" not in response


def test_old_device_start_works_normal(processor, position_cache):
    """Test that old device start works normally."""
    node_id = "test_node"
    position_cache.update(node_id, 4.6097, -74.0817)

    # Device started a while ago (more than DEVICE_UPTIME_RECENT seconds)
    device_uptime = DEVICE_UPTIME_RECENT + 100

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=device_uptime
    )

    # Should work normally (not reject due to uptime)
    assert cmd_type == "osmnote_queued"


def test_no_uptime_info_works_normal(processor, position_cache):
    """Test that missing uptime info works normally."""
    node_id = "test_node"
    position_cache.update(node_id, 4.6097, -74.0817)

    # No uptime info (None)
    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=None
    )

    # Should work normally
    assert cmd_type == "osmnote_queued"


def test_recent_device_with_fresh_position(processor, position_cache):
    """Test that recent device with fresh position works."""
    node_id = "test_node"
    position_cache.update(node_id, 4.6097, -74.0817)

    # Device started recently but position is fresh
    device_uptime = DEVICE_UPTIME_RECENT - 10

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=device_uptime
    )

    # Should work if position is fresh
    assert cmd_type == "osmnote_queued"


@pytest.mark.parametrize("gps", ["missing", "stale"])
def test_uptime_30_uses_numbered_recent_start(processor, position_cache, gps):
    """Under 60 s, recent-start rejection includes a positive wait."""
    node_id = "uptime-30"
    _prepare_unusable_gps(position_cache, node_id, gps)

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=30
    )

    wait_time = max(1, int(DEVICE_UPTIME_GPS_WAIT - 30))
    assert cmd_type == "osmnote_reject"
    assert "se prendió hace poco" in response
    assert f"Espera {wait_time} segundos más" in response
    assert "no hay GPS reciente" not in response
    assert "muy vieja" not in response


@pytest.mark.parametrize("gps", ["missing", "stale"])
def test_uptime_90_recent_start_without_count(processor, position_cache, gps):
    """Between 60 s and 120 s, ask to wait without a zero or negative count."""
    node_id = "uptime-90"
    _prepare_unusable_gps(position_cache, node_id, gps)

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=90
    )

    assert cmd_type == "osmnote_reject"
    assert "se prendió hace poco" in response
    assert "un poco más a que el GPS se estabilice" in response
    assert "segundos más" not in response
    assert "0 segundos" not in response
    assert "-30" not in response
    assert "no hay GPS reciente" not in response
    assert "muy vieja" not in response


@pytest.mark.parametrize("gps", ["missing", "stale"])
def test_uptime_150_uses_generic_gps_reject(processor, position_cache, gps):
    """At or past 120 s, a recent boot is no longer the reason for rejection."""
    node_id = "uptime-150"
    _prepare_unusable_gps(position_cache, node_id, gps)

    cmd_type, response = processor.process_message(
        node_id, "#osmnote test message", device_uptime=150
    )

    text = "\n".join(response) if isinstance(response, tuple) else response
    assert cmd_type == "osmnote_reject"
    assert "se prendió hace poco" not in text
    if gps == "missing":
        assert "no hay GPS reciente" in text
    else:
        assert isinstance(response, tuple)
        assert "muy vieja" in text
        assert "openstreetmap.org" in text
        assert "4.60970, -74.08170" in text


def _prepare_unusable_gps(position_cache, node_id, gps):
    if gps == "stale":
        position_cache.update(node_id, 4.6097, -74.0817)
        position_cache.positions[node_id].received_at = time.time() - (POS_MAX + 30)
