"""OSM Notes API worker."""

import logging
import re
import threading
import time
from typing import Any, Dict, Optional, Tuple

import requests

from . import config
from .config import (
    OSM_MAX_RETRIES,
    OSM_RATE_LIMIT_SECONDS,
    OSM_RETRY_DELAY_SECONDS,
    REPORTER_ALIAS_MAX_LEN,
    note_page_url,
)
from .database import Database
from .i18n import _

logger = logging.getLogger(__name__)


class OSMWorker:
    """Worker for sending notes to OSM API."""

    def __init__(self, db: Database):
        self.db = db
        self.last_send_time = 0.0
        logger.info("OSM notes API: %s", config.OSM_API_URL)
        self.retry_counts: Dict[str, int] = {}  # Permanent failures only, per queue_id
        self._last_error_detail: Optional[str] = None  # Store last error detail for process_pending
        self._last_error_transient: bool = False
        self._send_lock = threading.Lock()

    def send_note(
        self,
        lat: float,
        lon: float,
        text: str,
        locale: Optional[str] = None,
        reporter_alias: Optional[str] = None,
        approach_text: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Send note to OSM Notes API with rate limiting.

        Implements rate limiting (minimum 3 seconds between sends) and
        handles various error conditions gracefully.

        Args:
            lat: Latitude coordinate
            lon: Longitude coordinate
            text: Note text content (should be normalized)

        Returns:
            Dictionary with 'id' and 'url' keys on success, None on failure.
            In DRY_RUN mode, returns mock data.

        Raises:
            No exceptions raised - all errors are logged and None is returned.

        Examples:
            >>> result = worker.send_note(4.6097, -74.0817, "Test note")
            >>> result
            {'id': 12345, 'url': 'https://www.openstreetmap.org/note/12345'}
        """
        note, _error, _transient = self.post_outcome(
            lat, lon, text, locale, reporter_alias=reporter_alias, approach_text=approach_text
        )
        return note

    def post_outcome(
        self,
        lat: float,
        lon: float,
        text: str,
        locale: Optional[str] = None,
        reporter_alias: Optional[str] = None,
        approach_text: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], bool]:
        """POST one note. The rate limit and error fields stay consistent across threads.

        Returns ``(note, error_detail, transient)``. ``note`` is set only on success.
        """
        with self._send_lock:
            return self._post_note(
                lat,
                lon,
                text,
                locale,
                reporter_alias=reporter_alias,
                approach_text=approach_text,
            )

    def _public_text(
        self,
        text: str,
        locale: Optional[str],
        reporter_alias: Optional[str],
        approach_text: Optional[str],
    ) -> str:
        """User text, then the arrival line, then attribution and the team label."""
        if locale is None:
            locale = "es"
        note_text = text
        line = (approach_text or "").strip()
        if line:
            note_text = f"{note_text}\n\n{line}"
        note_text += _(
            "\n\n---\nCreado mediante OSM Mesh Notes Gateway (LoRa mesh → OSM Notes)", locale
        )
        alias = (reporter_alias or "").strip()
        if re.fullmatch(rf"(?=.*[A-Za-z0-9])[A-Za-z0-9_-]{{1,{REPORTER_ALIAS_MAX_LEN}}}", alias):
            note_text += _("\nEquipo: {alias}", locale).format(alias=alias)
        return note_text

    def _post_note(
        self,
        lat: float,
        lon: float,
        text: str,
        locale: Optional[str] = None,
        reporter_alias: Optional[str] = None,
        approach_text: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], bool]:
        note_text = self._public_text(text, locale, reporter_alias, approach_text)
        if config.DRY_RUN:
            logger.info(f"[DRY_RUN] Would send note: ({lat}, {lon}) - {note_text[:50]}...")
            # Return mock data for testing
            return (
                {
                    "id": 999999,
                    "url": note_page_url(999999),
                },
                None,
                False,
            )

        # Rate limiting
        now = time.time()
        time_since_last = now - self.last_send_time
        if time_since_last < OSM_RATE_LIMIT_SECONDS:
            sleep_time = OSM_RATE_LIMIT_SECONDS - time_since_last
            logger.debug(f"Rate limiting: sleeping {sleep_time:.1f}s")
            time.sleep(sleep_time)

        try:
            # Prepare request
            payload = {
                "lat": lat,
                "lon": lon,
                "text": note_text,
            }

            logger.info(f"Sending note to OSM: ({lat}, {lon}) - {text[:50]}...")

            # The .json suffix asks for a JSON response. The body is form fields.
            # A bearer token attributes the note to that OSM user. The token is
            # never written to the log.
            request_kwargs: Dict[str, Any] = {"data": payload, "timeout": 10}
            if config.OSM_OAUTH_TOKEN:
                request_kwargs["headers"] = {"Authorization": f"Bearer {config.OSM_OAUTH_TOKEN}"}
            response = requests.post(config.OSM_API_URL, **request_kwargs)

            self.last_send_time = time.time()

            if response.status_code == 200:
                data = response.json()
                note_id = data.get("properties", {}).get("id")
                note_url = note_page_url(note_id)

                logger.info(f"Note created successfully: #{note_id} - {note_url}")
                self._last_error_detail = None
                self._last_error_transient = False
                return {"id": note_id, "url": note_url}, None, False
            else:
                # Parse error response
                error_detail = self._parse_osm_error(response.status_code, response.text)
                error_msg = f"OSM API error {response.status_code}: {error_detail}"
                logger.error(error_msg)
                transient = self._status_is_transient(response.status_code, response.text)
                self._last_error_detail = error_detail
                self._last_error_transient = transient
                return None, error_detail, transient

        except requests.exceptions.Timeout:
            error_msg = "OSM API timeout"
            logger.error(error_msg)
            detail = "Timeout al conectar con OSM API"
            self._last_error_detail = detail
            self._last_error_transient = True
            return None, detail, True
        except requests.exceptions.ConnectionError:
            error_msg = "OSM API connection error (no internet?)"
            logger.error(error_msg)
            detail = "Error de conexión (sin Internet?)"
            self._last_error_detail = detail
            self._last_error_transient = True
            return None, detail, True
        except Exception as e:
            error_msg = f"Unexpected error sending to OSM: {e}"
            logger.error(error_msg)
            detail = f"Error inesperado: {str(e)[:50]}"
            # Keep the note retryable. A transient outage must not exhaust the queue.
            self._last_error_detail = detail
            self._last_error_transient = True
            return None, detail, True

    def _parse_osm_error(self, status_code: int, response_text: str) -> str:
        """
        Parse OSM API error response and return user-friendly message.

        Returns:
            Human-readable error message
        """
        # Common OSM API errors
        if status_code == 400:
            return "Solicitud inválida (coordenadas o texto incorrectos)"
        elif status_code == 401:
            return "Token OSM rechazado"
        elif status_code == 403:
            return "Acceso denegado (posible rate limiting)"
        elif status_code == 429:
            return "Demasiadas solicitudes (rate limiting)"
        elif status_code == 500:
            return "Error del servidor OSM"
        elif status_code == 503:
            return "Servicio OSM temporalmente no disponible"
        else:
            # Try to extract error message from response
            try:
                import json

                data = json.loads(response_text)
                error_msg = data.get("error", {}).get("message") or data.get("message", "")
                if error_msg:
                    return error_msg[:100]
            except Exception:
                pass
            return response_text[:100] if response_text else "Error desconocido"

    @staticmethod
    def _status_is_transient(status_code: int, response_text: str) -> bool:
        """Network and server failures stay in the queue. A bad payload does not."""
        if status_code == 429 or status_code >= 500:
            return True
        if status_code == 403 and response_text:
            if re.search(r"rate.?limit|too many", response_text, re.IGNORECASE):
                return True
        return False

    @staticmethod
    def _stored_permanent_attempt(last_error: str) -> int:
        """Permanent attempt already recorded in last_error, or 0."""
        match = re.search(r"\(intento (\d+)/(\d+)\)", last_error or "")
        if not match:
            return 0
        return int(match.group(1))

    def process_pending(self, limit: int = 10) -> int:
        """
        Process pending notes that are still eligible to send.

        Connectivity failures (timeout, connection error, HTTP 429, 5xx) are
        tried once per pass and do not advance the permanent counter. The note
        stays pending for a later cycle.

        Definitive client errors (HTTP 400, and 403 that is not rate limiting)
        count toward OSM_MAX_RETRIES in this pass. The 60s delay is only between
        those failures of the same note. ``(intento N/N)`` stops further attempts
        until someone intervenes. Exhausted rows are not part of this query, so
        they cannot fill the limit and hide a newer note.

        Returns: number of notes successfully sent.
        """
        if config.DRY_RUN:
            pending = self.db.get_pending_notes(limit=limit, exclude_exhausted=True)
            for note in pending:
                logger.info(
                    f"[DRY_RUN] Would send note {note['local_queue_id']}: "
                    f"({note['lat']}, {note['lon']}) - {str(note['text_normalized'])[:50]}"
                )
            return 0

        pending = self.db.get_pending_notes(limit=limit, exclude_exhausted=True)
        if not pending:
            return 0

        sent_count = 0
        for note in pending:
            queue_id = note["local_queue_id"]
            attempt = self._stored_permanent_attempt(note.get("last_error") or "")
            if attempt >= OSM_MAX_RETRIES:
                continue

            if not self.db.claim_note(queue_id):
                continue

            user_locale = self.db.get_user_language(note["node_id"])
            try:
                while attempt < OSM_MAX_RETRIES:
                    result, detail, transient = self.post_outcome(
                        lat=note["lat"],
                        lon=note["lon"],
                        text=note["text_normalized"],
                        locale=user_locale,
                        reporter_alias=note.get("reporter_alias"),
                        approach_text=note.get("approach_text"),
                    )
                    if result:
                        self.db.update_note_sent(
                            local_queue_id=queue_id,
                            osm_note_id=result["id"],
                            osm_note_url=result["url"],
                        )
                        self.retry_counts.pop(queue_id, None)
                        sent_count += 1
                        break

                    detail = detail or "Error al enviar a OSM API"
                    if transient:
                        # Do not attach (intento n/N). A later pass must still try.
                        self.db.update_note_error(queue_id, detail)
                        self.retry_counts.pop(queue_id, None)
                        logger.info(f"Transient failure for {queue_id}; will retry on a later pass")
                        break

                    attempt += 1
                    self.retry_counts[queue_id] = attempt
                    self.db.update_note_error(queue_id, detail, retry_count=attempt)
                    if attempt < OSM_MAX_RETRIES:
                        logger.info(
                            f"Will retry {queue_id} in this pass "
                            f"(attempt {attempt}/{OSM_MAX_RETRIES})"
                        )
                        time.sleep(OSM_RETRY_DELAY_SECONDS)
                    else:
                        logger.warning(f"Max retries exceeded for {queue_id}")
            finally:
                # No-op once the row is 'sent'. Otherwise the claim returns to the queue.
                self.db.release_note(queue_id)

        return sent_count
