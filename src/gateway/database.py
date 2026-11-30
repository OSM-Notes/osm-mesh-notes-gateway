"""SQLite database management."""

import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytz

from .config import (
    DB_PATH,
    DEDUP_LOCATION_PRECISION,
    DEDUP_TIME_BUCKET_SECONDS,
    OSM_MAX_RETRIES,
    TZ,
)

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    """Timezone-aware UTC now (replaces deprecated datetime.utcnow)."""
    return datetime.now(timezone.utc)


def _adapt_datetime_iso(value: datetime) -> str:
    """Store datetimes as UTC ISO strings (Python 3.12+ sqlite3 adapter)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


sqlite3.register_adapter(datetime, _adapt_datetime_iso)


class Database:
    """Database manager for notes storage."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        """Initialize database schema."""
        with self._get_connection() as conn:
            # Configure SQLite for power loss tolerance
            # WAL mode provides better concurrency and crash recovery
            conn.execute("PRAGMA journal_mode=WAL")
            # Full sync for data integrity (slower but safer for power loss)
            conn.execute("PRAGMA synchronous=FULL")
            # Checkpoint WAL periodically to prevent it from growing too large
            conn.execute("PRAGMA wal_autocheckpoint=1000")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS notes (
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
                    notified_sent INTEGER DEFAULT 0,
                    notified_failed INTEGER DEFAULT 0,
                    reporter_alias TEXT,
                    approach_text TEXT
                )
            """)
            note_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(notes)").fetchall()
            }
            if "notified_failed" not in note_columns:
                conn.execute("ALTER TABLE notes ADD COLUMN notified_failed INTEGER DEFAULT 0")
            if "reporter_alias" not in note_columns:
                conn.execute("ALTER TABLE notes ADD COLUMN reporter_alias TEXT")
            if "approach_text" not in note_columns:
                conn.execute("ALTER TABLE notes ADD COLUMN approach_text TEXT")
            # Rows that already burned the permanent retry budget were left pending.
            exhausted = f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})"
            conn.execute(
                """
                UPDATE notes
                SET status = 'failed'
                WHERE status = 'pending'
                  AND last_error IS NOT NULL
                  AND instr(last_error, ?) > 0
                """,
                (exhausted,),
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS position_cache (
                    node_id TEXT PRIMARY KEY,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    received_at REAL NOT NULL,
                    seen_count INTEGER DEFAULT 1,
                    precision_m REAL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            position_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(position_cache)").fetchall()
            }
            if "precision_m" not in position_columns:
                conn.execute("ALTER TABLE position_cache ADD COLUMN precision_m REAL")
            if "precision_bits" not in position_columns:
                conn.execute("ALTER TABLE position_cache ADD COLUMN precision_bits INTEGER")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_preferences (
                    node_id TEXT PRIMARY KEY,
                    language TEXT DEFAULT 'es',
                    reporter_alias TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            preference_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(user_preferences)").fetchall()
            }
            if "reporter_alias" not in preference_columns:
                conn.execute("ALTER TABLE user_preferences ADD COLUMN reporter_alias TEXT")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS system_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_notes_node_id ON notes(node_id)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_notes_status ON notes(status)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_notes_created_at ON notes(created_at)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_notes_node_created ON notes(node_id, created_at)
            """)
            conn.commit()
            logger.info(f"Database initialized at {self.db_path}")

    @contextmanager
    def _get_connection(self):
        """
        Get database connection with proper error handling and power loss tolerance.

        Configures SQLite with:
        - WAL mode for better concurrency and crash recovery
        - FULL synchronous mode for data integrity during power loss
        - Proper timeout for busy database handling
        """
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row

        # Configure for power loss tolerance (if not already set)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
        except sqlite3.Error:
            pass  # May fail if database is locked, that's OK

        try:
            yield conn
        except sqlite3.Error as e:
            logger.error(f"Database error: {e}")
            conn.rollback()
            raise
        finally:
            conn.close()

    def create_note(
        self,
        node_id: str,
        lat: float,
        lon: float,
        text_original: str,
        text_normalized: str,
        reporter_alias: Optional[str] = None,
        approach_text: Optional[str] = None,
    ) -> Optional[str]:
        """
        Create a new note in the database.

        Args:
            node_id: Meshtastic node ID that created the note
            lat: Latitude coordinate
            lon: Longitude coordinate
            text_original: Original message text
            text_normalized: Normalized text for deduplication
            reporter_alias: Team label copied onto this note, if the node set one
            approach_text: Arrival sentence snapshotted in the node's language, if the trail was a clear walk

        Returns:
            local_queue_id (e.g., "Q-0001") if successful, None on error

        Note:
            Automatically generates sequential queue IDs. If collision occurs,
            retries with higher number.
        """
        # Generate local_queue_id
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT COUNT(*) as count FROM notes")
            count = cursor.fetchone()["count"]
            local_queue_id = f"Q-{count + 1:04d}"

            try:
                conn.execute(
                    """
                    INSERT INTO notes (
                        local_queue_id, node_id, created_at, lat, lon,
                        text_original, text_normalized, status, reporter_alias,
                        approach_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                    (
                        local_queue_id,
                        node_id,
                        _utc_now(),
                        lat,
                        lon,
                        text_original,
                        text_normalized,
                        reporter_alias,
                        approach_text,
                    ),
                )
                conn.commit()
                logger.info(f"Created note {local_queue_id} for node {node_id}")
                return local_queue_id
            except sqlite3.IntegrityError:
                logger.warning(f"Duplicate local_queue_id {local_queue_id}, retrying...")
                # Retry with higher number
                cursor = conn.execute("SELECT COUNT(*) as count FROM notes")
                count = cursor.fetchone()["count"]
                local_queue_id = f"Q-{count + 100:04d}"
                conn.execute(
                    """
                    INSERT INTO notes (
                        local_queue_id, node_id, created_at, lat, lon,
                        text_original, text_normalized, status, reporter_alias,
                        approach_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                    (
                        local_queue_id,
                        node_id,
                        _utc_now(),
                        lat,
                        lon,
                        text_original,
                        text_normalized,
                        reporter_alias,
                        approach_text,
                    ),
                )
                conn.commit()
                return local_queue_id

    def get_pending_notes(
        self, limit: int = 100, exclude_exhausted: bool = False
    ) -> List[Dict[str, Any]]:
        """Get pending notes ordered by created_at.

        When exclude_exhausted is true, notes whose last_error records the final
        permanent attempt are omitted so they cannot fill the worker limit.
        """
        exhausted = f"(intento {OSM_MAX_RETRIES}/{OSM_MAX_RETRIES})"
        with self._get_connection() as conn:
            if exclude_exhausted:
                cursor = conn.execute(
                    """
                    SELECT * FROM notes
                    WHERE status = 'pending'
                      AND (last_error IS NULL OR instr(last_error, ?) = 0)
                    ORDER BY created_at ASC
                    LIMIT ?
                """,
                    (exhausted, limit),
                )
            else:
                cursor = conn.execute(
                    """
                    SELECT * FROM notes
                    WHERE status = 'pending'
                    ORDER BY created_at ASC
                    LIMIT ?
                """,
                    (limit,),
                )
            return [dict(row) for row in cursor.fetchall()]

    def get_note_by_queue_id(self, local_queue_id: str) -> Optional[Dict[str, Any]]:
        """Get a note by its local_queue_id."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM notes
                WHERE local_queue_id = ?
            """,
                (local_queue_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def claim_note(self, local_queue_id: str) -> bool:
        """Atomically move a pending note to 'sending'. True only for the winner."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE notes
                SET status = 'sending'
                WHERE local_queue_id = ? AND status = 'pending'
            """,
                (local_queue_id,),
            )
            conn.commit()
            return cursor.rowcount == 1

    def release_note(self, local_queue_id: str):
        """Return a claimed note to the queue. A row already marked sent is left alone."""
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET status = 'pending'
                WHERE local_queue_id = ? AND status = 'sending'
            """,
                (local_queue_id,),
            )
            conn.commit()

    def release_stuck_sends(self) -> int:
        """Requeue notes left in 'sending' by a process that stopped mid-POST."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                UPDATE notes
                SET status = 'pending'
                WHERE status = 'sending'
            """)
            conn.commit()
            return cursor.rowcount

    def update_note_sent(
        self,
        local_queue_id: str,
        osm_note_id: int,
        osm_note_url: str,
    ):
        """Mark note as sent with OSM details."""
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET status = 'sent',
                    osm_note_id = ?,
                    osm_note_url = ?,
                    sent_at = ?
                WHERE local_queue_id = ?
            """,
                (osm_note_id, osm_note_url, _utc_now(), local_queue_id),
            )
            conn.commit()
            logger.info(f"Marked note {local_queue_id} as sent (OSM #{osm_note_id})")

    def update_note_error(self, local_queue_id: str, error: str, retry_count: Optional[int] = None):
        """Update note with error message and optionally retry count."""
        with self._get_connection() as conn:
            if retry_count is not None:
                # Store retry count in error message for now (could add retry_count column later)
                error_with_retry = f"{error} (intento {retry_count}/{OSM_MAX_RETRIES})"
            else:
                error_with_retry = error
            if retry_count is not None and retry_count >= OSM_MAX_RETRIES:
                conn.execute(
                    """
                    UPDATE notes
                    SET last_error = ?,
                        status = 'failed'
                    WHERE local_queue_id = ?
                      AND status IN ('pending', 'sending')
                """,
                    (error_with_retry, local_queue_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE notes
                    SET last_error = ?
                    WHERE local_queue_id = ?
                """,
                    (error_with_retry, local_queue_id),
                )
            conn.commit()

    def mark_notified_sent(self, local_queue_id: str):
        """Mark note as notified (sent notification sent)."""
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET notified_sent = 1
                WHERE local_queue_id = ?
            """,
                (local_queue_id,),
            )
            conn.commit()

    def mark_notified_failed(self, local_queue_id: str):
        """Mark that the exhausted-retry failure DM was sent.

        Distinct from notified_sent, which is reserved for the Q→Note DM.
        """
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET notified_failed = 1
                WHERE local_queue_id = ?
            """,
                (local_queue_id,),
            )
            conn.commit()

    def _local_calendar_day(self, timezone: Optional[str] = None):
        """Return the timezone and its current calendar day (YYYY-MM-DD)."""
        if timezone is None:
            timezone = TZ
        tz = pytz.timezone(timezone)
        today_local = datetime.now(tz).strftime("%Y-%m-%d")
        return tz, today_local

    def _is_on_local_day(self, value: Optional[str], tz, today_local: str) -> bool:
        """True when a stored UTC timestamp falls on today_local in tz."""
        if value is None or value == "":
            return False
        stamp = str(value)
        try:
            if "Z" in stamp or "+" in stamp or stamp.endswith("UTC"):
                moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            else:
                moment = datetime.fromisoformat(stamp)
                if moment.tzinfo is None:
                    moment = pytz.UTC.localize(moment)
            return moment.astimezone(tz).strftime("%Y-%m-%d") == today_local
        except (ValueError, AttributeError) as e:
            logger.warning(f"Error parsing date {stamp}: {e}")
            return False

    def get_node_stats(self, node_id: str, timezone: Optional[str] = None) -> Dict[str, Any]:
        """Get statistics for a node.

        Args:
            node_id: Node identifier
            timezone: Timezone name (e.g., 'America/Bogota'). If None, uses TZ from config.

        Returns:
            Dictionary with 'total', 'today', 'queue', and 'timezone' keys.
            ``today`` is the calendar day in that timezone.
        """
        if timezone is None:
            timezone = TZ
        tz, today_local = self._local_calendar_day(timezone)

        with self._get_connection() as conn:
            # Total count
            cursor = conn.execute(
                """
                SELECT COUNT(*) as total FROM notes WHERE node_id = ?
            """,
                (node_id,),
            )
            total = cursor.fetchone()["total"]

            # Today count: notes are stored in UTC; the day is the TZ calendar day.
            cursor = conn.execute(
                """
                SELECT created_at FROM notes WHERE node_id = ?
            """,
                (node_id,),
            )
            notes = cursor.fetchall()

            today_count = 0
            for note_row in notes:
                if self._is_on_local_day(note_row["created_at"], tz, today_local):
                    today_count += 1

            # Queue size
            cursor = conn.execute(
                """
                SELECT COUNT(*) as queue FROM notes
                WHERE node_id = ? AND status IN ('pending', 'sending')
            """,
                (node_id,),
            )
            queue = cursor.fetchone()["queue"]

            return {
                "total": total,
                "today": today_count,
                "queue": queue,
                "timezone": timezone,
            }

    def get_node_notes(
        self,
        node_id: str,
        limit: int = 5,
        include_pending: bool = True,
    ) -> List[Dict[str, Any]]:
        """Get recent notes for a node."""
        with self._get_connection() as conn:
            if include_pending:
                cursor = conn.execute(
                    """
                    SELECT * FROM notes
                    WHERE node_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                """,
                    (node_id, limit),
                )
            else:
                cursor = conn.execute(
                    """
                    SELECT * FROM notes
                    WHERE node_id = ? AND status = 'sent'
                    ORDER BY created_at DESC
                    LIMIT ?
                """,
                    (node_id, limit),
                )
            return [dict(row) for row in cursor.fetchall()]

    def get_total_queue_size(self) -> int:
        """Get total pending queue size."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT COUNT(*) as count FROM notes WHERE status IN ('pending', 'sending')"
            )
            return cursor.fetchone()["count"]

    def get_gateway_status_stats(self, timezone: Optional[str] = None) -> Dict[str, Any]:
        """
        Aggregate stats for a rich #osmstatus reply.

        created_today and sent_today use the calendar day of ``timezone``
        (config TZ by default), the same day as get_node_stats.

        Returns:
            pending, sent, created_today, sent_today, pending_errors, failed,
            last_sent_at (str|None), last_osm_note_id (int|None)
        """
        tz, today_local = self._local_calendar_day(timezone)
        with self._get_connection() as conn:
            pending = conn.execute(
                "SELECT COUNT(*) AS c FROM notes WHERE status IN ('pending', 'sending')"
            ).fetchone()["c"]
            sent = conn.execute("SELECT COUNT(*) AS c FROM notes WHERE status = 'sent'").fetchone()[
                "c"
            ]
            rows = conn.execute("SELECT status, created_at, sent_at FROM notes").fetchall()
            created_today = 0
            sent_today = 0
            for row in rows:
                if self._is_on_local_day(row["created_at"], tz, today_local):
                    created_today += 1
                if row["status"] == "sent" and self._is_on_local_day(
                    row["sent_at"], tz, today_local
                ):
                    sent_today += 1
            pending_errors = conn.execute("""
                SELECT COUNT(*) AS c FROM notes
                WHERE status IN ('pending', 'sending')
                  AND last_error IS NOT NULL
                  AND last_error != ''
                """).fetchone()["c"]
            failed = conn.execute(
                "SELECT COUNT(*) AS c FROM notes WHERE status = 'failed'"
            ).fetchone()["c"]
            last = conn.execute("""
                SELECT sent_at, osm_note_id FROM notes
                WHERE status = 'sent' AND sent_at IS NOT NULL
                ORDER BY sent_at DESC LIMIT 1
                """).fetchone()
            return {
                "pending": pending,
                "sent": sent,
                "created_today": created_today,
                "sent_today": sent_today,
                "pending_errors": pending_errors,
                "failed": failed,
                "last_sent_at": last["sent_at"] if last else None,
                "last_osm_note_id": last["osm_note_id"] if last else None,
            }

    def check_duplicate(
        self,
        node_id: str,
        text_normalized: str,
        lat: float,
        lon: float,
        time_bucket: int,
    ) -> bool:
        """Check if a note is a duplicate based on deduplication rules.

        Location match uses SQLite ROUND on both the stored coordinate and the
        new one, so the cell is the same 4-decimal grid (half away from zero).
        Python's round() is not used: it rounds halves to even.
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT COUNT(*) as count FROM notes
                WHERE node_id = ?
                  AND text_normalized = ?
                  AND ROUND(lat, ?) = ROUND(?, ?)
                  AND ROUND(lon, ?) = ROUND(?, ?)
                  AND CAST(strftime('%s', created_at) / ? AS INTEGER) = ?
            """,
                (
                    node_id,
                    text_normalized,
                    DEDUP_LOCATION_PRECISION,
                    lat,
                    DEDUP_LOCATION_PRECISION,
                    DEDUP_LOCATION_PRECISION,
                    lon,
                    DEDUP_LOCATION_PRECISION,
                    DEDUP_TIME_BUCKET_SECONDS,
                    time_bucket,
                ),
            )
            count = cursor.fetchone()["count"]
            return count > 0

    def get_pending_for_notification(self) -> List[Dict[str, Any]]:
        """Get pending notes that need sent notification."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT * FROM notes
                WHERE status = 'sent' AND notified_sent = 0
                ORDER BY sent_at ASC
            """)
            return [dict(row) for row in cursor.fetchall()]

    def get_failed_notes_for_notification(self) -> List[Dict[str, Any]]:
        """Get notes that exhausted OSM retries and still need a failure DM.

        Status ``failed`` is set when the permanent attempt counter reaches
        ``OSM_MAX_RETRIES``. A transient error stays ``pending`` and is not listed.
        """
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT * FROM notes
                WHERE status = 'failed'
                  AND notified_failed = 0
                ORDER BY created_at ASC
            """)
            return [dict(row) for row in cursor.fetchall()]

    def requeue_failed_note(self, local_queue_id: str, node_id: str) -> str:
        """Move one failed note back to pending. Only the creating node may do it.

        Returns ``ok``, ``missing``, ``not_owner``, or ``not_failed``.
        """
        note = self.get_note_by_queue_id(local_queue_id)
        if not note:
            return "missing"
        if note["node_id"] != node_id:
            return "not_owner"
        if note["status"] != "failed":
            return "not_failed"
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE notes
                SET status = 'pending',
                    last_error = NULL,
                    notified_failed = 0
                WHERE local_queue_id = ?
                  AND node_id = ?
                  AND status = 'failed'
            """,
                (local_queue_id, node_id),
            )
            conn.commit()
        return "ok"

    def requeue_failed_notes_for_node(self, node_id: str) -> List[str]:
        """Requeue every failed note created by this node. Returns the queue ids."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT local_queue_id FROM notes
                WHERE node_id = ? AND status = 'failed'
                ORDER BY created_at ASC
            """,
                (node_id,),
            ).fetchall()
        requeued = []
        for row in rows:
            queue_id = row["local_queue_id"]
            if self.requeue_failed_note(queue_id, node_id) == "ok":
                requeued.append(queue_id)
        return requeued

    def get_recent_notes(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Newest notes across every node, for the read-only dashboard."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM notes
                ORDER BY created_at DESC
                LIMIT ?
            """,
                (limit,),
            )
            return [dict(row) for row in cursor.fetchall()]

    def save_position(
        self,
        node_id: str,
        lat: float,
        lon: float,
        received_at: float,
        seen_count: int = 1,
        precision_m: Optional[float] = None,
        precision_bits: Optional[int] = None,
    ):
        """Save or update position in persistent cache."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO position_cache (
                    node_id, lat, lon, received_at, seen_count, precision_m,
                    precision_bits, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(node_id) DO UPDATE SET
                    lat = excluded.lat,
                    lon = excluded.lon,
                    received_at = excluded.received_at,
                    seen_count = seen_count + 1,
                    precision_m = excluded.precision_m,
                    precision_bits = excluded.precision_bits,
                    updated_at = CURRENT_TIMESTAMP
            """,
                (node_id, lat, lon, received_at, seen_count, precision_m, precision_bits),
            )
            conn.commit()

    def get_position(self, node_id: str) -> Optional[Dict[str, Any]]:
        """Get position from persistent cache."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT node_id, lat, lon, received_at, seen_count, precision_m, precision_bits
                FROM position_cache
                WHERE node_id = ?
            """,
                (node_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def load_all_positions(self) -> Dict[str, Dict[str, Any]]:
        """Load all positions from persistent cache."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT node_id, lat, lon, received_at, seen_count, precision_m, precision_bits
                FROM position_cache
            """)
            return {row["node_id"]: dict(row) for row in cursor.fetchall()}

    def cleanup_old_positions(self, max_age_seconds: float = 86400):
        """Remove positions older than max_age_seconds (default: 24 hours)."""
        import time

        cutoff_time = time.time() - max_age_seconds
        with self._get_connection() as conn:
            conn.execute(
                """
                DELETE FROM position_cache
                WHERE received_at < ?
            """,
                (cutoff_time,),
            )
            conn.commit()
            deleted = conn.total_changes
            if deleted > 0:
                logger.debug(f"Cleaned up {deleted} old positions from cache")

    def get_user_language(self, node_id: str) -> str:
        """Get user's preferred language (default: 'es')."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT language FROM user_preferences
                WHERE node_id = ?
            """,
                (node_id,),
            )
            row = cursor.fetchone()
            return row["language"] if row else "es"

    def set_user_language(self, node_id: str, language: str) -> bool:
        """Set user's preferred language. Returns True if successful."""
        from .i18n import available_languages

        if language not in available_languages():
            return False
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO user_preferences (node_id, language, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(node_id) DO UPDATE SET
                    language = excluded.language,
                    updated_at = CURRENT_TIMESTAMP
            """,
                (node_id, language),
            )
            conn.commit()
            return True

    def get_reporter_alias(self, node_id: str) -> Optional[str]:
        """Team label for this node, or None when unset."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT reporter_alias FROM user_preferences
                WHERE node_id = ?
            """,
                (node_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            alias = row["reporter_alias"]
            return alias or None

    def set_reporter_alias(self, node_id: str, alias: Optional[str]) -> None:
        """Store or clear the team label. Does not change the node's language."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO user_preferences (node_id, language, reporter_alias, updated_at)
                VALUES (?, 'es', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(node_id) DO UPDATE SET
                    reporter_alias = excluded.reporter_alias,
                    updated_at = CURRENT_TIMESTAMP
            """,
                (node_id, alias),
            )
            conn.commit()

    def get_reporter_aliases(self) -> Dict[str, str]:
        """node_id → team label for every node that set one."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT node_id, reporter_alias FROM user_preferences
                WHERE reporter_alias IS NOT NULL AND reporter_alias != ''
            """)
            return {row["node_id"]: row["reporter_alias"] for row in cursor.fetchall()}

    def get_last_broadcast_date(self) -> Optional[str]:
        """Get the date of the last broadcast (YYYY-MM-DD format)."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT value FROM system_state
                WHERE key = 'last_broadcast_date'
            """)
            row = cursor.fetchone()
            return row["value"] if row else None

    def set_last_broadcast_date(self, date: str):
        """Set the date of the last broadcast (YYYY-MM-DD format)."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO system_state (key, value, updated_at)
                VALUES ('last_broadcast_date', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
            """,
                (date,),
            )
            conn.commit()

    def get_startup_timestamp(self) -> Optional[float]:
        """Get the startup timestamp (Unix timestamp) when the service started."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT value FROM system_state
                WHERE key = 'startup_timestamp'
            """)
            row = cursor.fetchone()
            return float(row["value"]) if row else None

    def set_startup_timestamp(self, timestamp: float):
        """Set the startup timestamp (Unix timestamp)."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO system_state (key, value, updated_at)
                VALUES ('startup_timestamp', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
            """,
                (str(timestamp),),
            )
            conn.commit()

    def get_time_correction_applied(self) -> bool:
        """Check if time correction has already been applied."""
        with self._get_connection() as conn:
            cursor = conn.execute("""
                SELECT value FROM system_state
                WHERE key = 'time_correction_applied'
            """)
            row = cursor.fetchone()
            return bool(row and row["value"] == "true")

    def set_time_correction_applied(self, applied: bool = True):
        """Mark that time correction has been applied."""
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO system_state (key, value, updated_at)
                VALUES ('time_correction_applied', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
            """,
                ("true" if applied else "false",),
            )
            conn.commit()

    def adjust_pending_notes_timestamps(self, time_offset_seconds: float) -> int:
        """
        Adjust timestamps of pending notes by adding time_offset_seconds.

        Only adjusts notes with status='pending' that were created before the correction.
        Does not modify notes with status='sent' (already sent to OSM).

        Args:
            time_offset_seconds: Number of seconds to add to timestamps (can be negative)

        Returns:
            Number of notes adjusted
        """
        if abs(time_offset_seconds) < 1.0:
            # Ignore very small offsets (< 1 second)
            return 0

        with self._get_connection() as conn:
            # Update created_at for pending notes
            # SQLite datetime arithmetic: add seconds using datetime(created_at, '+X seconds')
            cursor = conn.execute(
                """
                UPDATE notes
                SET created_at = datetime(created_at, ? || ' seconds')
                WHERE status = 'pending'
            """,
                (time_offset_seconds,),
            )
            conn.commit()
            adjusted_count = cursor.rowcount

            if adjusted_count > 0:
                logger.info(
                    f"Adjusted timestamps of {adjusted_count} pending notes by {time_offset_seconds:.1f} seconds"
                )

            return adjusted_count

    def adjust_position_timestamps(self, time_offset_seconds: float) -> int:
        """Shift cached GPS received_at by the same NTP jump as pending notes.

        received_at is a Unix timestamp. A wall-clock step makes every cached
        fix look ancient until the next POSITION packet unless this moves too.
        """
        if abs(time_offset_seconds) < 1.0:
            return 0

        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE position_cache
                SET received_at = received_at + ?
            """,
                (time_offset_seconds,),
            )
            conn.commit()
            return cursor.rowcount
