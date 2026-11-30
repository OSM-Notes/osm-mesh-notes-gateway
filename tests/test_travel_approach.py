"""Arrival bearing from the in-memory trail. The note pin stays put."""

import math
import time
from unittest.mock import Mock, patch

from gateway.commands import CommandProcessor, format_travel_approach
from gateway.dashboard import live_state
from gateway.database import Database
from gateway.osm_worker import OSMWorker
from gateway.position_cache import (
    PositionCache,
    TravelApproach,
    cardinal_from_bearing,
)


def _north(lat: float, meters: float) -> float:
    return lat + meters / 111_320.0


def _east(lat: float, lon: float, meters: float) -> float:
    return lon + meters / (111_320.0 * math.cos(math.radians(lat)))


def _fix(cache: PositionCache, node_id: str, lat: float, lon: float, received_at: float):
    cache.update(node_id, lat, lon)
    cache._trail[node_id][-1].received_at = received_at


def test_cardinal_bins_are_centered_on_the_eight_headings():
    assert cardinal_from_bearing(0) == "N"
    assert cardinal_from_bearing(22.4) == "N"
    assert cardinal_from_bearing(22.5) == "NE"
    assert cardinal_from_bearing(180) == "S"
    assert cardinal_from_bearing(270) == "W"
    assert cardinal_from_bearing(337.5) == "N"


def test_a_northbound_walk_sets_the_arrival_line(tmp_path):
    cache = PositionCache(db=Database(db_path=tmp_path / "test.db"))
    now = time.time()
    lat, lon = 4.6, -74.08
    _fix(cache, "node-1", lat, lon, now - 60)
    arrived = _north(lat, 80)
    _fix(cache, "node-1", arrived, lon, now)

    approach = cache.travel_approach("node-1", arrived, lon)
    assert approach == TravelApproach("N", 80)
    assert format_travel_approach(approach, "es") == ("Llegó caminando hacia el N (últimos ~80 m).")
    assert "toward W" in format_travel_approach(TravelApproach("W", 40), "en")
    assert "hacia el O" in format_travel_approach(TravelApproach("W", 40), "es")


def test_standing_at_the_pin_keeps_the_walk_that_got_there(tmp_path):
    cache = PositionCache(db=Database(db_path=tmp_path / "test.db"))
    now = time.time()
    lat, lon = 4.6, -74.08
    _fix(cache, "node-1", lat, lon, now - 180)
    arrived = _north(lat, 80)
    _fix(cache, "node-1", _north(lat, 76), lon, now - 120)
    _fix(cache, "node-1", arrived, lon, now)

    assert cache.travel_approach("node-1", arrived, lon) == TravelApproach("N", 80)


def test_eastbound_walk_uses_o_in_spanish_and_w_is_not_this_heading(tmp_path):
    cache = PositionCache(db=Database(db_path=tmp_path / "test.db"))
    now = time.time()
    lat, lon = 4.6, -74.08
    _fix(cache, "node-1", lat, lon, now - 60)
    arrived_lon = _east(lat, lon, 80)
    _fix(cache, "node-1", lat, arrived_lon, now)

    assert cache.travel_approach("node-1", lat, arrived_lon).cardinal == "E"


def test_short_slow_fast_and_long_segments_add_no_line(tmp_path):
    lat, lon = 4.6, -74.08
    cases = [
        (20, 30),
        (40, 600),
        (40, 5),
        (250, 120),
    ]
    for meters, elapsed in cases:
        cache = PositionCache(db=Database(db_path=tmp_path / f"{meters}-{elapsed}.db"))
        now = time.time()
        _fix(cache, "node-1", lat, lon, now - elapsed)
        arrived = _north(lat, meters)
        _fix(cache, "node-1", arrived, lon, now)
        assert cache.travel_approach("node-1", arrived, lon) is None


def test_a_jump_or_a_pin_away_from_the_trail_adds_no_line(tmp_path):
    cache = PositionCache(db=Database(db_path=tmp_path / "test.db"))
    cache.update("node-1", 4.6, -74.08)
    cache.update("node-1", 4.65, -74.08)
    assert cache._trail["node-1"][-1].jump is True
    assert cache.travel_approach("node-1", 4.65, -74.08) is None

    now = time.time()
    other = PositionCache(db=Database(db_path=tmp_path / "other.db"))
    _fix(other, "node-1", 4.6, -74.08, now - 60)
    arrived = _north(4.6, 80)
    _fix(other, "node-1", arrived, -74.08, now)
    assert other.travel_approach("node-1", _north(4.6, 200), -74.08) is None


def test_note_stores_the_line_outside_dedup_and_posts_it_before_attribution(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    processor = CommandProcessor(db, cache)
    now = time.time()
    lat, lon = 4.6, -74.08
    _fix(cache, "node-1", lat, lon, now - 60)
    arrived = _north(lat, 80)
    _fix(cache, "node-1", arrived, lon, now)

    kind, queue_id = processor.process_message("node-1", "#osmnote hueco en la via")
    assert kind == "osmnote_queued"
    note = db.get_note_by_queue_id(queue_id)
    assert note["approach_text"] == "Llegó caminando hacia el N (últimos ~80 m)."
    assert "Llegó" not in note["text_normalized"]
    assert note["text_normalized"] == "hueco en la via"

    again, _message = processor.process_message("node-1", "#osmnote hueco en la via")
    assert again == "osmnote_duplicate"

    state = live_state(db, cache, False, "openfreemap")
    assert "últimos ~80 m" in state["notes"][0]["text"]
    assert state["notes"][0]["text"].startswith("hueco en la via")


@patch("gateway.osm_worker.requests.post")
def test_english_note_and_posted_body(mock_post, tmp_path, monkeypatch):
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 9}}
    mock_post.return_value = mock_response

    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    processor = CommandProcessor(db, cache)
    processor.process_message("node-1", "#osmlang en")
    now = time.time()
    lat, lon = 4.6, -74.08
    _fix(cache, "node-1", lat, lon, now - 60)
    arrived_lon = _east(lat, lon, 80)
    _fix(cache, "node-1", lat, arrived_lon, now)

    kind, queue_id = processor.process_message("node-1", "#osmnote pothole")
    assert kind == "osmnote_queued"
    note = db.get_note_by_queue_id(queue_id)
    assert note["approach_text"] == "Arrived on foot toward E (last ~80 m)."

    worker = OSMWorker(db)
    worker.send_note(
        note["lat"],
        note["lon"],
        note["text_normalized"],
        locale="en",
        approach_text=note["approach_text"],
        reporter_alias="AngocA",
    )
    text = mock_post.call_args.kwargs["data"]["text"]
    assert text.index("toward E") < text.index("---")
    assert text.endswith("\nTeam: AngocA")


def test_help_mentions_the_ten_step_habit(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    processor = CommandProcessor(db, PositionCache(db=db))
    _kind, message = processor.process_message("node-1", "#osmhelp")
    assert "10 pasos" in message
    _kind, more = processor.process_message("node-1", "#osmmorehelp")
    assert "viniendo hacia el N" in more
