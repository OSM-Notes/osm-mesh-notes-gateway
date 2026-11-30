"""#osmuser stores a short public label and copies it onto each new note."""

from unittest.mock import Mock, patch

from gateway.commands import CommandProcessor
from gateway.database import Database
from gateway.osm_worker import OSMWorker
from gateway.position_cache import PositionCache


def test_osmuser_set_show_and_clear(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    processor = CommandProcessor(db, PositionCache(db=db))

    kind, message = processor.process_message("node-1", "#osmuser AngocA")
    assert kind == "osmuser"
    assert "AngocA" in message
    assert "públicas" in message
    assert db.get_reporter_alias("node-1") == "AngocA"

    kind, message = processor.process_message("node-1", "#osmuser")
    assert "AngocA" in message

    kind, message = processor.process_message("node-1", "#osmuser nombre largo")
    assert message.startswith("❌")
    assert db.get_reporter_alias("node-1") == "AngocA"

    kind, message = processor.process_message("node-1", "#osmuser -")
    assert "borrado" in message
    assert db.get_reporter_alias("node-1") is None

    kind, message = processor.process_message("node-1", "#osmuser")
    assert "Sin equipo" in message


def test_alias_survives_a_language_change_and_is_snapshotted(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    processor = CommandProcessor(db, cache)
    cache.update("node-1", 4.6, -74.08)

    processor.process_message("node-1", "#osmlang en")
    processor.process_message("node-1", "#osmuser Equipo_1")
    assert db.get_user_language("node-1") == "en"
    assert db.get_reporter_alias("node-1") == "Equipo_1"

    kind, queue_id = processor.process_message("node-1", "#osmnote hueco en la via")
    assert kind == "osmnote_queued"
    note = db.get_note_by_queue_id(queue_id)
    assert note["reporter_alias"] == "Equipo_1"

    processor.process_message("node-1", "#osmuser Otro")
    assert db.get_note_by_queue_id(queue_id)["reporter_alias"] == "Equipo_1"


@patch("gateway.osm_worker.requests.post")
def test_posted_note_includes_the_snapshotted_alias(mock_post, tmp_path, monkeypatch):
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 7}}
    mock_post.return_value = mock_response

    worker = OSMWorker(Database(db_path=tmp_path / "test.db"))
    worker.send_note(4.6, -74.0, "hueco", locale="es", reporter_alias="AngocA")
    text = mock_post.call_args.kwargs["data"]["text"]
    assert "Creado mediante OSM Mesh Notes Gateway" in text
    assert text.endswith("\nEquipo: AngocA")

    worker.send_note(4.6, -74.0, "hueco", locale="es", reporter_alias="nombre malo")
    text = mock_post.call_args.kwargs["data"]["text"]
    assert "Equipo:" not in text
