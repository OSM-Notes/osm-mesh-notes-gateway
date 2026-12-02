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


def test_probe_succeeds_when_the_radio_replies(monkeypatch):
    """A FromRadio reply after the local heartbeat means the USB link is alive."""
    serial = _serial()
    iface = Mock()
    original = Mock()

    def impl(message):
        assert message == b"hb"
        iface._handleFromRadio(message)

    iface._handleFromRadio = original
    iface._sendToRadioImpl = impl
    serial.interface = iface
    monkeypatch.setattr("gateway.meshtastic_serial._link_probe_message", lambda: b"hb")

    assert serial._probe_once() is True
    original.assert_called_once_with(b"hb")
    assert iface._handleFromRadio is original


def test_probe_fails_when_the_radio_stays_silent(monkeypatch):
    serial = _serial()
    iface = Mock()
    iface._handleFromRadio = Mock()
    iface._sendToRadioImpl = lambda message: None
    serial.interface = iface
    monkeypatch.setattr("gateway.meshtastic_serial.SERIAL_PROBE_TIMEOUT", 0)
    monkeypatch.setattr("gateway.meshtastic_serial._link_probe_message", lambda: b"hb")

    assert serial._probe_once() is False
    assert iface._handleFromRadio is not None


def test_probe_fails_when_the_write_raises(monkeypatch):
    serial = _serial()
    iface = Mock()
    original = Mock()
    iface._handleFromRadio = original

    def impl(message):
        raise OSError("EPIPE")

    iface._sendToRadioImpl = impl
    serial.interface = iface
    monkeypatch.setattr("gateway.meshtastic_serial._link_probe_message", lambda: b"hb")

    assert serial._probe_once() is False
    assert iface._handleFromRadio is original


def test_probe_loop_flags_a_stalled_link(monkeypatch):
    monkeypatch.setattr("gateway.meshtastic_serial.SERIAL_PROBE_INTERVAL", 0.01)
    serial = _serial()
    serial._probe_once = lambda: False

    serial._probe_loop()

    assert serial.link_failed.is_set()


def test_probe_loop_does_not_flag_shutdown(monkeypatch):
    monkeypatch.setattr("gateway.meshtastic_serial.SERIAL_PROBE_INTERVAL", 0.01)
    serial = _serial()

    def shutting_down():
        serial.running = False
        return False

    serial._probe_once = shutting_down
    serial._probe_loop()

    assert not serial.link_failed.is_set()


def test_sixteen_bit_position_alerts_once_and_rearms():
    serial = _serial()
    serial.send_dm = Mock(return_value=True)

    def packet(packet_id, bits):
        return {
            "id": packet_id,
            "from": 0xAABBCCDD,
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {
                    "latitudeI": 46923776,
                    "longitudeI": -740556800,
                    "precisionBits": bits,
                },
            },
        }

    serial._on_receive_position(packet(1, 16), None)
    serial._on_receive_position(packet(2, 16), None)
    assert serial.send_dm.call_count == 1
    assert "16 bits" in serial.send_dm.call_args[0][1]

    serial._on_receive_position(packet(3, 32), None)
    assert serial.send_dm.call_count == 1

    serial._on_receive_position(packet(4, 16), None)
    assert serial.send_dm.call_count == 2


def test_slow_default_channel_alerts_once_and_skips_osmnote():
    from types import SimpleNamespace

    serial = _serial()
    serial.primary_channel_is_default = True
    serial._use_position_cache = True
    serial.send_dm = Mock(return_value=True)
    serial.set_message_callback(Mock())
    position = SimpleNamespace(lat=1.0, lon=2.0, channel=0, position_interval=3600)
    serial.position_cache.get.return_value = position

    def text_packet(packet_id, text):
        return {
            "id": packet_id,
            "from": 0xAABBCCDD,
            "decoded": {"text": text},
        }

    serial._on_receive_text(text_packet(9, "#osmstatus"), None)
    serial._on_receive_text(text_packet(10, "#osmstatus"), None)
    assert serial.send_dm.call_count == 1
    assert "osmnotes" in serial.send_dm.call_args[0][1]

    serial._on_receive_text(text_packet(11, "#osmnote puente"), None)
    assert serial.send_dm.call_count == 1

    position.channel = 1
    serial._on_receive_text(text_packet(12, "hola"), None)
    assert serial.send_dm.call_count == 1

    position.channel = 0
    position.position_interval = 4000
    serial._on_receive_text(text_packet(13, "hola otra vez"), None)
    assert serial.send_dm.call_count == 2

    serial.primary_channel_is_default = False
    serial._channel_alerted.clear()
    serial._on_receive_text(text_packet(14, "otro texto"), None)
    assert serial.send_dm.call_count == 2


def test_missing_channel_key_is_channel_zero_and_names_osmnotes(tmp_path):
    """MessageToDict drops channel=0. The real receive path must still store 0."""
    import time
    from types import SimpleNamespace

    from gateway.commands import MSG_REJECT_STALE_GPS_DEFAULT_CHANNEL, CommandProcessor
    from gateway.config import POS_MAX
    from gateway.database import Database
    from gateway.meshtastic_serial import _packet_channel
    from gateway.position_cache import PositionCache

    db = Database(db_path=tmp_path / "channel.db")
    cache = PositionCache(db=db)
    serial = MeshtasticSerial(position_cache=cache)
    serial.running = True
    serial.primary_channel_is_default = True
    packet = {
        "id": 11,
        "from": 0xAABBCCDD,
        "decoded": {
            "portnum": "POSITION_APP",
            "position": {"latitudeI": 460970000, "longitudeI": -740817000},
        },
    }
    assert "channel" not in packet

    serial._on_receive_all(packet, None)

    stored = cache.get("!aabbccdd")
    assert stored is not None
    assert stored.channel == 0

    stored.received_at = time.time() - (POS_MAX + 30)
    processor = CommandProcessor(db, cache)
    processor.primary_channel_is_default = True
    command, response = processor.process_message("!aabbccdd", "#osmnote puente cerrado")
    assert command == "osmnote_reject"
    assert response[0] == MSG_REJECT_STALE_GPS_DEFAULT_CHANNEL(locale="es")

    assert _packet_channel({"raw": SimpleNamespace(channel=2)}) == 2
    assert _packet_channel({"channel": 1, "raw": SimpleNamespace(channel=2)}) == 1


def test_only_the_osmnotes_slot_is_drawn_on_the_map(tmp_path):
    """A LongFast fix is cached. The trail, which the map draws, skips it."""
    from gateway.database import Database
    from gateway.position_cache import PositionCache

    cache = PositionCache(db=Database(db_path=tmp_path / "map.db"))
    serial = MeshtasticSerial(position_cache=cache)
    serial.running = True
    serial.osmnotes_channel_index = 1

    def packet(packet_id, channel=None):
        body = {
            "id": packet_id,
            "from": 0xAABBCCDD,
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {"latitudeI": 460970000, "longitudeI": -740817000},
            },
        }
        if channel is not None:
            body["channel"] = channel
        return body

    serial._on_receive_position(packet(1), None)
    assert cache.get("!aabbccdd").channel == 0
    assert cache.trail_snapshot() == []

    serial._on_receive_position(packet(2, channel=1), None)
    trail = cache.trail_snapshot()
    assert len(trail) == 1
    assert trail[0]["node_id"] == "!aabbccdd"
    assert len(trail[0]["points"]) == 1


def test_probe_thread_stays_off_when_interval_is_zero(monkeypatch):
    monkeypatch.setattr("gateway.meshtastic_serial.SERIAL_PROBE_INTERVAL", 0)
    serial = _serial()

    serial._start_link_probe()

    assert serial._probe_thread is None
