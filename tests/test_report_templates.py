"""Field-report shortcuts expand to a canonical sentence and keep extra words."""

import pytest

from gateway.commands import CommandProcessor, expand_report_template
from gateway.database import Database
from gateway.position_cache import PositionCache


@pytest.fixture
def processor(tmp_path):
    db = Database(db_path=tmp_path / "test.db")
    cache = PositionCache(db=db)
    return CommandProcessor(db, cache), db, cache


def test_unknown_text_is_unchanged():
    raw = "Puente agrietado, solo peatones."
    assert expand_report_template(raw, locale="es") == raw


def test_shortcut_keeps_the_rest():
    expanded = expand_report_template("derrumbe calle 10", locale="es")
    assert expanded == "Derrumbe. Paso bloqueado o estructura caída. calle 10"


def test_accent_and_english_keyword():
    assert expand_report_template("inundación norte", locale="es").startswith("Inundación.")
    assert expand_report_template("landslide", locale="en").startswith("Landslide.")


def test_shortcut_is_stored_and_free_text_is_not(processor):
    proc, db, cache = processor
    node = "node-1"
    cache.update(node, 4.6, -74.08)

    kind, _response = proc.process_message(node, "#osmnote Puente agrietado, solo peatones.")
    assert kind == "osmnote_queued"
    stored = db.get_recent_notes(limit=1)[0]
    assert stored["text_normalized"] == "Puente agrietado, solo peatones."

    kind, _response = proc.process_message(node, "#osmnote derrumbe calle 10")
    assert kind == "osmnote_queued"
    notes = db.get_recent_notes(limit=1)
    assert notes[0]["text_original"].startswith("Derrumbe. Paso bloqueado")
    assert notes[0]["text_original"].endswith("calle 10")


def test_expanded_text_over_limit_is_rejected(processor):
    proc, _db, cache = processor
    node = "node-1"
    cache.update(node, 4.6, -74.08)
    kind, response = proc.process_message(node, "#osmnote derrumbe " + ("x" * 180))
    assert kind == "osmnote_reject"
    assert "demasiado largo" in response
