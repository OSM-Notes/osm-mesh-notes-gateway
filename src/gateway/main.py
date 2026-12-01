"""Main gateway application."""

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import Optional

from .commands import MSG_DAILY_BROADCAST, CommandProcessor
from .config import (
    DAILY_BROADCAST_ENABLED,
    LOG_LEVEL,
    TZ,
    WORKER_INTERVAL,
)
from .dashboard import DashboardServer
from .database import Database
from .meshtastic_serial import MeshtasticSerial
from .notifications import NotificationManager
from .osm_worker import OSMWorker
from .position_cache import PositionCache

# Set timezone
os.environ["TZ"] = TZ
time.tzset()

# Configure logging
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# Configure meshtastic library logging level
# Set meshtastic loggers to WARNING to reduce noise (they use DEBUG by default)
meshtastic_log_level = getattr(logging, LOG_LEVEL.upper(), logging.INFO)
# If LOG_LEVEL is INFO or higher, set meshtastic to WARNING to reduce verbose output
if meshtastic_log_level <= logging.INFO:
    meshtastic_log_level = logging.WARNING
logging.getLogger("meshtastic").setLevel(meshtastic_log_level)

logger = logging.getLogger(__name__)


class Gateway:
    """
    Main gateway application orchestrating all components.

    Coordinates Meshtastic serial communication, command processing,
    OSM API integration, and notifications. Runs background workers
    for queue processing and handles graceful shutdown.

    Components:
        - Database: SQLite persistence
        - PositionCache: GPS position cache
        - MeshtasticSerial: Serial communication
        - CommandProcessor: Command/message processing
        - OSMWorker: OSM API integration
        - NotificationManager: DM notifications

    Threads:
        - Main thread: Signal handling and main loop
        - Serial read thread: Continuous message reading (daemon)
        - Worker thread: Periodic queue processing (daemon)
    """

    def __init__(self):
        self.running = False
        self.db = Database()
        # PositionCache now uses the same database for persistence
        self.position_cache = PositionCache(db=self.db)
        # Pass PositionCache to MeshtasticSerial so both use the same cache
        self.serial = MeshtasticSerial(position_cache=self.position_cache)
        self.command_processor = CommandProcessor(self.db, self.position_cache)
        self.osm_worker = OSMWorker(self.db)
        self.notifications = NotificationManager(self.serial, self.db)
        self.dashboard = DashboardServer(
            self.db,
            self.position_cache,
            channel_status=lambda: self.serial.gateway_channel_warning,
        )

        # Set up message callback
        self.serial.set_message_callback(self._handle_message)

        # Worker thread
        self.worker_thread: Optional[threading.Thread] = None

        # Track if this is the first worker cycle (to skip broadcast on startup)
        self._first_worker_cycle = True

        # Wall clock and monotonic clock from this process start. The NTP jump is
        # their difference, so uptime is not treated as a clock step.
        self._startup_wall = time.time()
        self._startup_monotonic = time.monotonic()
        self.db.set_startup_timestamp(self._startup_wall)
        # Once per process. A restart starts over; do not persist this in SQLite.
        self._time_correction_applied = False

        # Signal handlers
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

    def _signal_handler(self, signum, frame):
        """Handle shutdown signals."""
        logger.info(f"Received signal {signum}, shutting down...")
        self.stop()

    def _handle_message(self, msg: dict):
        """Handle incoming message from Meshtastic."""
        node_id = msg.get("node_id")
        text = msg.get("text", "")
        lat = msg.get("lat")
        lon = msg.get("lon")
        timestamp = msg.get("timestamp")
        device_uptime = msg.get("device_uptime")  # Seconds since device boot
        position_source = msg.get("position_source", "none")  # "cache" | "node_info" | "none"

        if not node_id:
            logger.warning("Received message without node_id")
            return

        logger.info(f"Received message from {node_id}: {text[:50]}...")

        # Do NOT refresh position cache here. Position age must reflect when the
        # POSITION packet was received (_on_receive_position), not when a text
        # message reuses the cached coordinates. Refreshing on text would reset
        # age to 0 and bypass POS_MAX / POS_GOOD validation.

        # Process message. Channel 0 is "the public channel" only when this
        # radio's own primary channel is a default channel.
        self.command_processor.primary_channel_is_default = bool(
            getattr(self.serial, "primary_channel_is_default", False)
        )
        command_type, response = self.command_processor.process_message(
            node_id=node_id,
            text=text,
            lat=lat,
            lon=lon,
            timestamp=timestamp,
            device_uptime=device_uptime,
            position_source=position_source,
        )

        # Handle response
        if command_type == "ignore":
            return

        if command_type == "osmforget":
            if response:
                self.notifications.send_command_response(
                    node_id,
                    response,
                    on_sent=lambda: self.serial.forget_node(node_id),
                )

        elif command_type in [
            "osmhelp",
            "osmmorehelp",
            "osmstatus",
            "osmcount",
            "osmlist",
            "osmqueue",
            "osmlang",
            "osmuser",
            "osmnodes",
            "osmretry",
        ]:
            if response:
                self.notifications.send_command_response(node_id, response)

        elif command_type == "osmnote_queued":
            if response:
                local_queue_id = response  # response is the queue_id
                # Try immediate send
                sent_note = self._try_immediate_send(local_queue_id)
                # Send appropriate ACK
                if sent_note:
                    self.notifications.send_ack(
                        node_id,
                        "success",
                        local_queue_id=local_queue_id,
                        osm_note_id=sent_note.get("id"),
                        osm_note_url=sent_note.get("url"),
                    )
                else:
                    self.notifications.send_ack(node_id, "queued", local_queue_id=local_queue_id)

        elif command_type == "osmnote_reject":
            if response:
                messages = response if isinstance(response, tuple) else (response,)
                self.notifications.send_replies(node_id, list(messages))

        elif command_type == "osmnote_duplicate":
            if response:
                self.notifications.send_ack(node_id, "duplicate")

        elif command_type == "osmnote_error":
            if response:
                self.notifications.send_reject(node_id, response)

    def _try_immediate_send(self, local_queue_id: str):
        """Try to send a specific note immediately if internet is available.
        Returns: dict with note info if sent, None otherwise.
        """
        try:
            from . import config as app_config

            if app_config.DRY_RUN:
                logger.info(f"[DRY_RUN] Would send note {local_queue_id} immediately")
                return None

            # Get the specific note
            note = self.db.get_note_by_queue_id(local_queue_id)
            if not note or note["status"] != "pending":
                if note and note["status"] == "sent" and note.get("osm_note_id"):
                    return {"id": note["osm_note_id"], "url": note["osm_note_url"]}
                return None

            if not self.db.claim_note(local_queue_id):
                note = self.db.get_note_by_queue_id(local_queue_id)
                if note and note["status"] == "sent" and note.get("osm_note_id"):
                    return {"id": note["osm_note_id"], "url": note["osm_note_url"]}
                return None

            try:
                # Get user's preferred language for attribution
                user_locale = self.db.get_user_language(note["node_id"])

                result, _error, _transient = self.osm_worker.post_outcome(
                    lat=note["lat"],
                    lon=note["lon"],
                    text=note["text_normalized"],
                    locale=user_locale,
                    reporter_alias=note.get("reporter_alias"),
                    approach_text=note.get("approach_text"),
                )

                if result:
                    # Update note as sent
                    self.db.update_note_sent(
                        local_queue_id=note["local_queue_id"],
                        osm_note_id=result["id"],
                        osm_note_url=result["url"],
                    )
                    # Immediate success ACK is sent by the caller; mark notified so
                    # the worker does not also send a Q→Note DM for the same note.
                    self.db.mark_notified_sent(note["local_queue_id"])
                    return result

                # A network failure leaves the row pending with no permanent attempt
                # counter. The worker retries it when connectivity returns.
                return None
            finally:
                self.db.release_note(local_queue_id)
        except Exception as e:
            logger.error(f"Error in immediate send: {e}")
            return None

    def _worker_loop(self):
        """Background worker loop."""
        logger.info("Worker thread started")
        while self.running:
            try:
                # Process pending notes
                sent_count = self.osm_worker.process_pending(limit=10)
                if sent_count > 0:
                    logger.info(f"Sent {sent_count} notes to OSM")

                # Process sent notifications
                self.notifications.process_sent_notifications()

                # Process failed notifications
                self.notifications.process_failed_notifications()

                # Check and apply time correction once per process (in memory).
                if not self._time_correction_applied:
                    self._check_and_apply_time_correction()

                # Daily broadcast (optional) - skip on first cycle to avoid spam on restart
                if DAILY_BROADCAST_ENABLED and not self._first_worker_cycle:
                    self._check_daily_broadcast()

                # Mark that we've completed the first cycle
                self._first_worker_cycle = False

            except Exception as e:
                logger.error(f"Error in worker loop: {e}")

            # Sleep
            time.sleep(WORKER_INTERVAL)

        logger.info("Worker thread stopped")

    def _is_ntp_synchronized(self) -> bool:
        """
        Check if system time is synchronized with NTP.

        Returns:
            True if NTP is synchronized, False otherwise
        """
        try:
            # Use timedatectl to check NTP synchronization status
            result = subprocess.run(
                ["timedatectl", "status"], capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0:
                # Check for "System clock synchronized: yes" in output
                return "System clock synchronized: yes" in result.stdout
            return False
        except (subprocess.TimeoutExpired, FileNotFoundError, subprocess.SubprocessError) as e:
            logger.debug(f"Could not check NTP status: {e}")
            return False

    def _ntp_jump_seconds(self) -> float:
        """Seconds the wall clock stepped, excluding time this process has been up.

        ``(time.time() - startup_wall) - (monotonic_now - monotonic_start)``.
        """
        wall_elapsed = time.time() - self._startup_wall
        mono_elapsed = time.monotonic() - self._startup_monotonic
        return wall_elapsed - mono_elapsed

    def _check_and_apply_time_correction(self):
        """
        If NTP has synchronized, shift pending notes by the clock jump only.

        The decision is remembered on this process. A new process may correct again.
        """
        if self._time_correction_applied:
            return

        if not self._is_ntp_synchronized():
            logger.debug("NTP not synchronized yet, skipping time correction")
            return

        time_offset = self._ntp_jump_seconds()

        # Only a jump larger than 60s is applied. Uptime alone must not count.
        if abs(time_offset) <= 60:
            logger.debug(f"NTP jump is small ({time_offset:.1f}s), no correction needed")
            self._time_correction_applied = True
            return

        logger.info(
            f"Detected NTP jump: {time_offset:.1f} seconds. "
            "Applying correction to pending notes and cached GPS ages..."
        )

        adjusted_count = self.db.adjust_pending_notes_timestamps(time_offset)
        adjusted_positions = self.db.adjust_position_timestamps(time_offset)

        if adjusted_count > 0 or adjusted_positions > 0:
            logger.info(
                f"Time correction applied: {adjusted_count} pending notes and "
                f"{adjusted_positions} cached positions by {time_offset:.1f} seconds"
            )
        else:
            logger.debug("No pending notes or cached positions to adjust")

        self._time_correction_applied = True

    def _check_daily_broadcast(self):
        """Check if daily broadcast should be sent (once per calendar day, persisted across restarts)."""
        # Check if interface is connected before attempting broadcast
        if not self.serial.is_connected():
            logger.debug("Meshtastic interface not connected, skipping daily broadcast")
            return

        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")

        # Check if we already sent a broadcast today
        last_broadcast_date = self.db.get_last_broadcast_date()
        if last_broadcast_date == today_str:
            logger.debug(f"Daily broadcast already sent today ({today_str}), skipping")
            return

        # Send broadcast
        from .i18n import get_current_locale

        broadcast_msg = MSG_DAILY_BROADCAST(get_current_locale())
        if self.serial.send_broadcast(broadcast_msg):
            # Save today's date to database
            self.db.set_last_broadcast_date(today_str)
            logger.info(f"Sent daily broadcast for {today_str}")
        else:
            logger.warning("Failed to send daily broadcast (send_broadcast returned False)")

    def start(self):
        """Start the gateway."""
        logger.info("Starting Meshtastic → OSM Notes Gateway")
        logger.info(f"Timezone: {TZ}")
        logger.info(f"Database: {self.db.db_path}")

        self.running = True

        released = self.db.release_stuck_sends()
        if released:
            logger.info(f"Requeued {released} notes left in sending by a previous process")

        # Start serial connection. A missing or dead radio must exit: systemd
        # resets the USB device and starts this process again.
        self.serial.start()
        if not self.serial.running:
            logger.error("Meshtastic radio is not connected. Exiting so systemd can retry.")
            self.stop()
            sys.exit(1)

        # Start worker thread
        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker_thread.start()
        self.dashboard.start()

        logger.info("Gateway started")

        # Main loop
        try:
            while self.running:
                if self.serial.link_failed.is_set():
                    logger.error(
                        "USB radio link stalled. Exiting so systemd can reset "
                        "the device and restart."
                    )
                    sys.exit(1)
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received")
        finally:
            self.stop()

    def stop(self):
        """Stop the gateway."""
        if not self.running:
            return

        logger.info("Stopping gateway...")
        self.running = False

        # Stop serial and the read-only dashboard
        if getattr(self, "dashboard", None) is not None:
            self.dashboard.stop()
        self.serial.stop()

        # Wait for worker thread
        if self.worker_thread:
            self.worker_thread.join(timeout=5.0)

        logger.info("Gateway stopped")


def main():
    """Main entry point."""
    gateway = Gateway()
    gateway.start()


if __name__ == "__main__":
    main()
