"""Position packets can reject a cold-start fix when accuracy is known."""

import pytest

from gateway.commands import CommandProcessor
from gateway.database import Database
from gateway.position_cache import PositionCache, precision_meters_from_packet


def test_missing_precision_is_unknown():
    assert precision_meters_from_packet({}) is None
    assert precision_meters_from_packet({"precisionBits": 0}) is None
    assert precision_meters_from_packet({"precisionBits": 32}) is None


def test_precision_bits_and_hdop_become_meters():
    coarse = precision_meters_from_packet({"precisionBits": 18})
    assert coarse == pytest.approx((2 ** (32 - 18)) * (111_320 / 1e7))
    assert coarse > 100
    assert precision_meters_from_packet({"HDOP": 100}) == pytest.approx(3.0)
    assert precision_meters_from_packet({"HDOP": 5000}) == pytest.approx(150.0)
    assert precision_meters_from_packet({"PDOP": 200, "gpsAccuracy": 5000}) == pytest.approx(10.0)


def test_sixteen_bit_fix_names_the_setting_and_is_not_queued(tmp_path):
    from gateway.commands import MSG_POSITION_16BIT

    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    processor = CommandProcessor(db, cache)
    node = "node-1"

    cache.update(node, 4.6923776, -74.05568, precision_m=730, precision_bits=16)
    kind, response = processor.process_message(node, "#osmnote hola")
    assert kind == "osmnote_reject"
    assert "16 bits" in response
    assert "32 bits" in response
    assert response == MSG_POSITION_16BIT()
    assert len(response) <= 200
    assert db.get_recent_notes() == []

    reloaded = PositionCache(db=db)
    assert reloaded.get(node).precision_bits == 16


def test_other_coarse_bits_keep_the_outdoor_message(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    processor = CommandProcessor(db, cache)

    cache.update("node-1", 4.6, -74.08, precision_m=182, precision_bits=18)
    kind, response = processor.process_message("node-1", "#osmnote hola")
    assert kind == "osmnote_reject"
    assert "16 bits" not in response
    assert "182" in response


def test_poor_fix_is_rejected_and_missing_precision_is_not(tmp_path, monkeypatch):
    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    processor = CommandProcessor(db, cache)
    node = "node-1"

    cache.update(node, 4.6, -74.08, precision_m=250)
    kind, response = processor.process_message(node, "#osmnote hola")
    assert kind == "osmnote_reject"
    assert "precisión" in response
    assert db.get_recent_notes() == []

    cache.update(node, 4.6, -74.08, precision_m=None)
    kind, _response = processor.process_message(node, "#osmnote hola")
    assert kind == "osmnote_queued"

    monkeypatch.setattr("gateway.config.GPS_PRECISION_CHECK", False)
    cache.update(node, 4.6, -74.08, precision_m=400)
    kind, _response = processor.process_message(node, "#osmnote otra")
    assert kind == "osmnote_queued"
