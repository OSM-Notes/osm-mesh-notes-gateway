"""The dashboard track stays in memory and is not a second SQLite table."""

import time

from gateway.config import POSITION_TRAIL_SECONDS
from gateway.database import Database
from gateway.position_cache import PositionCache


def test_trail_marks_a_jump_and_does_not_add_rows(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)

    cache.update("node-1", 4.6, -74.0, precision_m=12)
    cache.update("node-1", 4.6001, -74.0)
    cache.update("node-1", 4.65, -74.0)

    trail = cache.trail_snapshot()
    assert len(trail) == 1
    points = trail[0]["points"]
    assert [point["jump"] for point in points] == [False, False, True]
    assert points[0]["precision_m"] == 12
    assert points[1]["precision_m"] is None

    with db._get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM position_cache").fetchone()["c"]
    assert count == 1
    assert cache.get("node-1").lat == 4.65


def test_a_fix_kept_off_the_trail_still_updates_the_cache(tmp_path):
    """LongFast stays in the cache for a stale-GPS rejection and off the map."""
    cache = PositionCache(db=Database(db_path=tmp_path / "test.db"))
    cache.update("node-1", 4.6, -74.0, channel=0, record_trail=False)
    cache.update("node-1", 4.61, -74.01, channel=1, record_trail=True)

    assert cache.get("node-1").channel == 1
    trail = cache.trail_snapshot()
    assert len(trail) == 1
    assert trail[0]["node_id"] == "node-1"
    assert len(trail[0]["points"]) == 1
    assert trail[0]["points"][0]["lat"] == 4.61


def test_trail_is_dropped_on_a_new_process(tmp_path):
    db_path = tmp_path / "test.db"
    first = PositionCache(db=Database(db_path=db_path))
    first.update("node-1", 4.6, -74.0)
    assert first.trail_snapshot()

    restarted = PositionCache(db=Database(db_path=db_path))
    assert restarted.trail_snapshot() == []
    assert restarted.get("node-1").lat == 4.6


def test_trail_drops_points_older_than_the_window(tmp_path):
    cache = PositionCache(db=Database(db_path=tmp_path / "test.db"))
    cache.update("node-1", 4.6, -74.0)
    cache._trail["node-1"][0].received_at = time.time() - POSITION_TRAIL_SECONDS - 5
    cache.update("node-1", 4.601, -74.0)

    points = cache.trail_snapshot()[0]["points"]
    assert len(points) == 1
    assert points[0]["lat"] == 4.601
