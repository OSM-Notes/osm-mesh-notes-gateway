"""Tests for a single handling of packets published on two Meshtastic topics."""

from unittest.mock import Mock

from gateway.meshtastic_serial import MeshtasticSerial


def _serial():
    serial = MeshtasticSerial(position_cache=Mock())
    serial.running = True
    serial.interface = None
    return serial


def test_same_text_packet_both_paths_one_callback():
    """Text topic and meshtastic.receive must process one packet once."""
    serial = _serial()
    callback = Mock()
    serial.set_message_callback(callback)
    packet = {
        "id": 42,
        "from": 0xAABBCCDD,
        "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "#osmnote hola"},
    }

    serial._on_receive_text(packet, None)
    serial._on_receive_all(packet, None)

    callback.assert_called_once()
    assert callback.call_args[0][0]["text"] == "#osmnote hola"

    # General topic first, then the text topic: still one callback.
    other = dict(packet)
    other["id"] = 43
    other["decoded"] = {"portnum": 1, "text": "#osmnote otra"}
    serial._on_receive_all(other, None)
    serial._on_receive_text(other, None)
    assert callback.call_count == 2

    # No packet id: the general topic must not forward what the text topic delivers.
    untracked = {
        "from": 0xAABBCCDD,
        "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "#osmstatus"},
    }
    serial._on_receive_text(untracked, None)
    serial._on_receive_all(untracked, None)
    assert callback.call_count == 3


def test_same_position_packet_both_paths_updates_cache_once():
    """POSITION_APP from both topics updates the cache a single time."""
    serial = _serial()
    packet = {
        "id": 7,
        "from": 0xAABBCCDD,
        "decoded": {
            "portnum": "POSITION_APP",
            "position": {"latitudeI": 460970000, "longitudeI": -740817000},
        },
    }

    serial._on_receive_position(packet, None)
    serial._on_receive_all(packet, None)

    serial.position_cache.update.assert_called_once()


def test_text_reads_uptime_and_position_from_nodes_by_num():
    """Node DB is keyed by id string and by number, never by a bare int on nodes."""
    serial = _serial()
    serial.position_cache.get.return_value = None
    callback = Mock()
    serial.set_message_callback(callback)

    node_num = 0xAABBCCDD
    node_id = "!aabbccdd"
    node = {
        "num": node_num,
        "deviceMetrics": {"uptimeSeconds": 42},
        "position": {"latitudeI": 460970000, "longitudeI": -740817000},
    }

    class Interface:
        nodes = {node_id: node}
        nodesByNum = {node_num: node}

    serial.interface = Interface()
    packet = {
        "id": 9,
        "from": node_num,
        "decoded": {"text": "#osmnote hola"},
    }
    serial._on_receive_text(packet, None)

    payload = callback.call_args[0][0]
    assert payload["node_id"] == node_id
    assert payload["device_uptime"] == 42
    assert payload["position_source"] == "node_info"
    assert payload["lat"] == 460970000 / 1e7
    assert payload["lon"] == -740817000 / 1e7
    serial.position_cache.update.assert_not_called()
