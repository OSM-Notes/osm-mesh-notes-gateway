"""GPS position cache with persistence.

The latest fix per node is stored in SQLite. The recent track used by the
dashboard stays in memory and is dropped when the process stops.
"""

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, List, Optional

from .config import (
    DB_PATH,
    POSITION_JUMP_MAX_SECONDS,
    POSITION_JUMP_MIN_METERS,
    POSITION_TRAIL_SECONDS,
    TRAVEL_CLUSTER_METERS,
    TRAVEL_MAX_METERS,
    TRAVEL_MAX_SPEED_MPS,
    TRAVEL_MIN_METERS,
    TRAVEL_MIN_SPEED_MPS,
)
from .database import Database

logger = logging.getLogger(__name__)


# One unit of Meshtastic latitude_i / longitude_i is 1e-7 degrees.
_METERS_PER_LAT_UNIT = 111_320 / 1e7


def _optional_int(data: Dict, *keys: str) -> Optional[int]:
    """First present integer field, or None when every key is missing."""
    for key in keys:
        if key not in data or data[key] is None:
            continue
        try:
            return int(data[key])
        except (TypeError, ValueError):
            continue
    return None


def precision_meters_from_packet(position_data: Optional[Dict]) -> Optional[float]:
    """Meters of horizontal uncertainty reported by a Meshtastic position, if any.

    ``precision_bits`` 0 and 32 mean full precision (the integer coordinate is
    not truncated). Other values keep the top bits of ``latitude_i`` and zero
    the rest, so the step is ``2**(32-bits)`` units.

    ``HDOP`` and ``PDOP`` are in 1/100. ``gps_accuracy`` is millimeters and is
    multiplied by DOP. When DOP is present and ``gps_accuracy`` is not, the
    protobuf default of about 3 m (3000 mm) is used. A packet with neither DOP
    nor a truncated ``precision_bits`` returns None, and the gateway keeps the
    previous accept/reject rules.
    """
    if not position_data:
        return None

    estimates = []
    bits = _optional_int(position_data, "precisionBits", "precision_bits")
    if bits is not None and bits not in (0, 32) and 1 <= bits <= 31:
        estimates.append((2 ** (32 - bits)) * _METERS_PER_LAT_UNIT)

    dop_hundredths = _optional_int(position_data, "HDOP", "hdop")
    if dop_hundredths is None or dop_hundredths <= 0:
        dop_hundredths = _optional_int(position_data, "PDOP", "pdop")
    if dop_hundredths is not None and dop_hundredths > 0:
        gps_mm = _optional_int(position_data, "gpsAccuracy", "gps_accuracy")
        if gps_mm is None or gps_mm <= 0:
            gps_mm = 3000
        estimates.append((gps_mm / 1000.0) * (dop_hundredths / 100.0))

    if not estimates:
        return None
    return max(estimates)


def precision_bits_from_packet(position_data: Optional[Dict]) -> Optional[int]:
    """Declared ``precision_bits``, or None when the packet does not say."""
    bits = _optional_int(position_data, "precisionBits", "precision_bits")
    if bits is None or bits < 0 or bits > 32:
        return None
    return bits


@dataclass
class Position:
    """GPS position with metadata."""

    lat: float
    lon: float
    received_at: float
    seen_count: int = 1
    precision_m: Optional[float] = None
    precision_bits: Optional[int] = None
    # Channel index of the packet that carried this fix. Not stored in SQLite:
    # after a restart it stays unknown until the next live POSITION_APP.
    # 0 is the primary channel, which the reference deployment leaves as the
    # public default. ``position_interval`` is the gap since the previous fix.
    channel: Optional[int] = None
    position_interval: Optional[float] = None


@dataclass
class TrailPoint:
    """One heard fix. ``jump`` means it landed too far, too soon."""

    lat: float
    lon: float
    received_at: float
    precision_m: Optional[float]
    jump: bool


@dataclass(frozen=True)
class TravelApproach:
    """How the reporter arrived at the note pin.

    ``cardinal`` is one of N, NE, E, SE, S, SW, W, NW. ``distance_m`` is the
    net chord rounded to 10 m, halves away from zero.
    """

    cardinal: str
    distance_m: int


_CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing in degrees, 0 = north, clockwise."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    return math.degrees(math.atan2(y, x)) % 360.0


def cardinal_from_bearing(degrees: float) -> str:
    """Eight bins of 45°, centered on the cardinals."""
    index = int(math.floor((degrees % 360.0) / 45.0 + 0.5)) % 8
    return _CARDINALS[index]


def _round_tens(meters: float) -> int:
    """Nearest 10 m. Halves move away from zero."""
    return int(math.floor(meters / 10.0 + 0.5)) * 10


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance in meters between two WGS84 points."""
    radius = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


class PositionCache:
    """
    GPS position cache with SQLite persistence.

    Stores the latest known position for each Meshtastic node, with both
    in-memory cache for fast access and SQLite persistence for survival
    across restarts and power loss.

    Attributes:
        positions: Dictionary mapping node_id to Position objects (in-memory cache)
        db: Database instance for persistence

    Note:
        Positions are automatically persisted to SQLite on update.
        Cache is loaded from database on initialization.
        Positions older than 24 hours are automatically cleaned up.
    """

    def __init__(self, db: Optional[Database] = None):
        self.positions: Dict[str, Position] = {}
        self._trail: Dict[str, Deque[TrailPoint]] = {}
        self._trail_lock = threading.Lock()
        self.db = db or Database(db_path=DB_PATH)

        # Load positions from database on startup
        self._load_from_db()

        # Cleanup old positions (older than 24 hours)
        self.db.cleanup_old_positions(max_age_seconds=86400)

    def _load_from_db(self):
        """Load positions from database into memory cache."""
        try:
            db_positions = self.db.load_all_positions()
            for node_id, pos_data in db_positions.items():
                self.positions[node_id] = Position(
                    lat=pos_data["lat"],
                    lon=pos_data["lon"],
                    received_at=pos_data["received_at"],
                    seen_count=pos_data.get("seen_count", 1),
                    precision_m=pos_data.get("precision_m"),
                    precision_bits=pos_data.get("precision_bits"),
                )
            if db_positions:
                logger.info(f"Loaded {len(db_positions)} positions from database")
        except Exception as e:
            logger.warning(f"Failed to load positions from database: {e}")

    def update(
        self,
        node_id: str,
        lat: float,
        lon: float,
        precision_m: Optional[float] = None,
        precision_bits: Optional[int] = None,
        channel: Optional[int] = None,
        record_trail: bool = True,
    ):
        """Update position for a node (both memory and database).

        ``precision_m`` None clears any previous figure. A packet that omits
        accuracy must not inherit the last fix's uncertainty. ``precision_bits``
        follows the same rule. ``channel`` and the gap since the previous fix
        stay in memory only. They are not written to SQLite, and a text message
        must not call this method.

        ``record_trail`` is false for a fix that did not arrive on the
        gateway's osmnotes channel. The cache still keeps it, so a note can
        be rejected as stale. The map and the arrival line do not draw it.
        """
        now = time.time()
        previous = self.positions.get(node_id)
        interval = None
        if previous is not None:
            interval = now - previous.received_at

        # Update in-memory cache
        if previous is not None:
            previous.lat = lat
            previous.lon = lon
            previous.received_at = now
            previous.precision_m = precision_m
            previous.precision_bits = precision_bits
            previous.channel = channel
            previous.position_interval = interval
            previous.seen_count += 1
            seen_count = previous.seen_count
        else:
            self.positions[node_id] = Position(
                lat=lat,
                lon=lon,
                received_at=now,
                seen_count=1,
                precision_m=precision_m,
                precision_bits=precision_bits,
                channel=channel,
                position_interval=interval,
            )
            seen_count = 1

        if record_trail:
            self._append_trail(node_id, lat, lon, now, precision_m)

        # Persist to database
        try:
            self.db.save_position(
                node_id,
                lat,
                lon,
                now,
                seen_count,
                precision_m=precision_m,
                precision_bits=precision_bits,
            )
        except Exception as e:
            logger.warning(f"Failed to persist position for {node_id}: {e}")

        logger.debug(f"Updated position for {node_id}: ({lat}, {lon}) precision_m={precision_m}")

    def get(self, node_id: str) -> Optional[Position]:
        """Get latest position for a node."""
        # First check in-memory cache
        if node_id in self.positions:
            return self.positions[node_id]

        # Fallback to database if not in memory
        try:
            db_pos = self.db.get_position(node_id)
            if db_pos:
                pos = Position(
                    lat=db_pos["lat"],
                    lon=db_pos["lon"],
                    received_at=db_pos["received_at"],
                    seen_count=db_pos.get("seen_count", 1),
                    precision_m=db_pos.get("precision_m"),
                    precision_bits=db_pos.get("precision_bits"),
                )
                # Add to memory cache for future access
                self.positions[node_id] = pos
                return pos
        except Exception as e:
            logger.debug(f"Failed to get position from database for {node_id}: {e}")

        return None

    def get_age(self, node_id: str) -> Optional[float]:
        """Get age of latest position in seconds."""
        pos = self.get(node_id)
        if pos:
            return time.time() - pos.received_at
        return None

    def clear(self):
        """Clear all positions (both memory and database)."""
        self.positions.clear()
        with self._trail_lock:
            self._trail.clear()
        # Note: We don't clear database positions as they may be useful after restart

    def _append_trail(
        self,
        node_id: str,
        lat: float,
        lon: float,
        now: float,
        precision_m: Optional[float],
    ):
        """Remember this fix for the map. Nothing here is written to SQLite."""
        cutoff = now - POSITION_TRAIL_SECONDS
        with self._trail_lock:
            points = self._trail.setdefault(node_id, deque())
            while points and points[0].received_at < cutoff:
                points.popleft()
            jump = False
            if points:
                previous = points[-1]
                elapsed = now - previous.received_at
                if 0 <= elapsed <= POSITION_JUMP_MAX_SECONDS:
                    distance = haversine_m(previous.lat, previous.lon, lat, lon)
                    jump = distance >= POSITION_JUMP_MIN_METERS
            points.append(
                TrailPoint(
                    lat=lat,
                    lon=lon,
                    received_at=now,
                    precision_m=precision_m,
                    jump=jump,
                )
            )

    def trail_snapshot(self) -> List[Dict]:
        """Copy of the in-memory tracks, without points older than the window."""
        cutoff = time.time() - POSITION_TRAIL_SECONDS
        snapshot: List[Dict] = []
        with self._trail_lock:
            stale = []
            for node_id, points in self._trail.items():
                while points and points[0].received_at < cutoff:
                    points.popleft()
                if not points:
                    stale.append(node_id)
                    continue
                snapshot.append(
                    {
                        "node_id": node_id,
                        "points": [
                            {
                                "lat": point.lat,
                                "lon": point.lon,
                                "received_at": point.received_at,
                                "precision_m": point.precision_m,
                                "jump": point.jump,
                            }
                            for point in points
                        ],
                    }
                )
            for node_id in stale:
                del self._trail[node_id]
        return snapshot

    def travel_approach(self, node_id: str, lat: float, lon: float) -> Optional[TravelApproach]:
        """Arrival direction when the recent trail is a walk up to this pin.

        The chord runs from the nearest earlier fix that is at least
        ``TRAVEL_MIN_METERS`` away to ``(lat, lon)``. Standing still at the pin
        is ignored: time stops when the track enters ``TRAVEL_CLUSTER_METERS``.
        A jump, a gap longer than ``TRAVEL_MAX_METERS``, or a speed outside
        the walk range yields ``None``. The caller still publishes the note.
        """
        with self._trail_lock:
            raw = self._trail.get(node_id)
            if not raw or len(raw) < 2:
                return None
            points = list(raw)

        current = points[-1]
        if current.jump:
            return None
        if haversine_m(current.lat, current.lon, lat, lon) > TRAVEL_CLUSTER_METERS:
            return None

        for index in range(len(points) - 2, -1, -1):
            point = points[index]
            if point.jump or any(later.jump for later in points[index + 1 :]):
                break
            distance = haversine_m(point.lat, point.lon, lat, lon)
            if distance < TRAVEL_MIN_METERS:
                continue
            if distance > TRAVEL_MAX_METERS:
                return None
            entered = points[-1]
            for later in points[index + 1 :]:
                if haversine_m(later.lat, later.lon, lat, lon) <= TRAVEL_CLUSTER_METERS:
                    entered = later
                    break
            elapsed = entered.received_at - point.received_at
            if elapsed <= 0:
                return None
            speed = distance / elapsed
            if speed < TRAVEL_MIN_SPEED_MPS or speed > TRAVEL_MAX_SPEED_MPS:
                return None
            return TravelApproach(
                cardinal=cardinal_from_bearing(bearing_deg(point.lat, point.lon, lat, lon)),
                distance_m=_round_tens(distance),
            )
        return None
