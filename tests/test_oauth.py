"""Optional OSM OAuth attributes a note. Anonymous POST stays the default."""

from unittest.mock import Mock, patch

from gateway.database import Database
from gateway.osm_worker import OSMWorker


@patch("gateway.osm_worker.requests.post")
def test_bearer_token_is_sent_and_not_logged(mock_post, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    monkeypatch.setattr("gateway.config.OSM_OAUTH_TOKEN", "secret-token-value")
    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 7}}
    mock_post.return_value = mock_response

    worker = OSMWorker(Database(db_path=tmp_path / "test.db"))
    with caplog.at_level("INFO"):
        result = worker.send_note(1.0, 2.0, "hola", locale="es")

    assert result["id"] == 7
    assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer secret-token-value"
    assert "secret-token-value" not in caplog.text


@patch("gateway.osm_worker.requests.post")
def test_anonymous_post_has_no_authorization_header(mock_post, tmp_path, monkeypatch):
    monkeypatch.setattr("gateway.config.DRY_RUN", False)
    monkeypatch.setattr("gateway.config.OSM_OAUTH_TOKEN", "")
    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"properties": {"id": 8}}
    mock_post.return_value = mock_response

    worker = OSMWorker(Database(db_path=tmp_path / "test.db"))
    worker.send_note(1.0, 2.0, "hola")
    assert "Authorization" not in mock_post.call_args.kwargs.get("headers", {})


def test_rejected_token_is_a_permanent_error(tmp_path):
    worker = OSMWorker(Database(db_path=tmp_path / "test.db"))
    assert worker._status_is_transient(401, "Unauthorized") is False
    assert worker._parse_osm_error(401, "") == "Token OSM rechazado"
