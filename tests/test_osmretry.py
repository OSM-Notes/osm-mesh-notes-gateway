"""A node can requeue its own failed notes from the mesh."""

from gateway.commands import CommandProcessor
from gateway.config import OSM_MAX_RETRIES
from gateway.database import Database
from gateway.position_cache import PositionCache


def test_retry_own_failed_note_and_reject_someone_elses(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    processor = CommandProcessor(db, PositionCache(db=db))
    queue_id = db.create_note("node-1", 4.6, -74.0, "texto", "texto")
    db.update_note_error(queue_id, "Solicitud inválida", retry_count=OSM_MAX_RETRIES)
    assert db.get_note_by_queue_id(queue_id)["status"] == "failed"

    kind, message = processor.process_message("node-1", f"#osmretry {queue_id.lower()}")
    assert kind == "osmretry"
    assert queue_id in message
    note = db.get_note_by_queue_id(queue_id)
    assert note["status"] == "pending"
    assert note["last_error"] is None
    assert note["notified_failed"] == 0

    db.update_note_error(queue_id, "Solicitud inválida", retry_count=OSM_MAX_RETRIES)
    kind, message = processor.process_message("node-2", f"#osmretry {queue_id}")
    assert kind == "osmretry"
    assert "no es una nota tuya" in message
    assert db.get_note_by_queue_id(queue_id)["status"] == "failed"

    listed, listing = processor.process_message("node-1", "#osmlist")
    assert listed == "osmlist"
    assert "❌" in listing


def test_retry_without_id_requeues_only_this_node(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    processor = CommandProcessor(db, PositionCache(db=db))
    own = db.create_note("node-1", 4.6, -74.0, "mia", "mia")
    other = db.create_note("node-2", 4.7, -74.1, "ajena", "ajena")
    db.update_note_error(own, "Solicitud inválida", retry_count=OSM_MAX_RETRIES)
    db.update_note_error(other, "Solicitud inválida", retry_count=OSM_MAX_RETRIES)

    kind, message = processor.process_message("node-1", "#osmretry")
    assert kind == "osmretry"
    assert own in message
    assert other not in message
    assert db.get_note_by_queue_id(own)["status"] == "pending"
    assert db.get_note_by_queue_id(other)["status"] == "failed"
