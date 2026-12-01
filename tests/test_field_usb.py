"""A second USB radio is identified and configured only after a yes."""

import time
from unittest.mock import patch

from gateway.field_usb import (
    FIRMWARE_REVERTED_INTERVALS,
    FieldUsbService,
    _usb_from_sysfs,
    describe,
    field_profile_gaps,
    is_bootloader,
    looks_like_radio,
    model_has_gnss,
)
from gateway.mesh_channel import FieldChannelError

READY = {
    "node_id": "!6226a0c9",
    "long_name": "ango",
    "hw_model": "T_ECHO",
    "role": "CLIENT",
    "region": "ANZ",
    "broadcast_secs": 60,
    "smart": True,
    "smart_interval": 15,
    "smart_distance": 100,
    "gps_update": 120,
    "field_channel_present": True,
    "field_channel_psk_ok": True,
    "field_channel_precision": 32,
    "primary_position_precision": 0,
}


class _Session:
    def __init__(self, info=None, fail=None, hang=0, after=None, apply_error=None):
        self.info = dict(READY if info is None else info)
        self.fail = fail
        self.hang = hang
        self.after = after
        self.apply_error = apply_error
        self.applied = False
        self.closed = False
        self.reads = 0

    def read(self):
        self.reads += 1
        if self.hang:
            time.sleep(self.hang)
        if self.fail:
            raise self.fail
        return dict(self.info)

    def apply_field_profile(self):
        self.applied = True
        if self.apply_error:
            raise self.apply_error
        if self.after is not None:
            return dict(self.after)
        confirmed = dict(self.info)
        confirmed["broadcast_secs"] = 60
        confirmed["smart_interval"] = 15
        return confirmed

    def close(self):
        self.closed = True


def _service(sessions, ports, usb_for):
    return FieldUsbService(
        serial_port="/dev/ttyUSB0",
        list_ports=lambda: list(ports),
        read_usb=usb_for,
        open_radio=lambda port: sessions[port],
    )


def test_gnss_markers_and_unknown_models():
    assert model_has_gnss("T_ECHO") is True
    assert model_has_gnss("TTGO_eink") is True
    assert model_has_gnss("HELTEC_V3") is False
    assert model_has_gnss("RAK4631") is None
    assert model_has_gnss("") is None


def test_radio_filter_skips_a_keyboard_and_catches_a_bootloader():
    assert looks_like_radio({"vendor": "239a", "product": "TTGO_eink"}) is True
    assert looks_like_radio({"vendor": "17ef", "product": "Keyboard"}) is False
    assert is_bootloader({"product_id": "0029", "product": "T-Echo v1"}) is True
    assert is_bootloader({"product_id": "4405", "product": "TTGO_eink"}) is False


def test_gaps_name_only_what_is_wrong():
    assert field_profile_gaps(READY) == []
    stale = dict(READY, broadcast_secs=300, role="CLIENT_MUTE")
    assert field_profile_gaps(stale) == ["role", "broadcast"]


def test_gaps_for_the_secondary_channel_and_precisions():
    missing = dict(
        READY,
        field_channel_present=False,
        field_channel_psk_ok=False,
        field_channel_precision=None,
    )
    assert field_profile_gaps(missing) == ["channel"]

    wrong_psk = dict(READY, field_channel_psk_ok=False)
    assert field_profile_gaps(wrong_psk) == ["channel"]

    coarse = dict(READY, field_channel_precision=16)
    assert field_profile_gaps(coarse) == ["channel_position"]

    inverted = dict(READY, field_channel_precision=0, primary_position_precision=32)
    assert field_profile_gaps(inverted) == ["channel_position", "primary_position"]


def test_question_names_the_secondary_channel_and_leaves_the_node_name():
    text = describe(
        {
            "port": "/dev/ttyACM0",
            "status": "needs_config",
            "model": "T_ECHO",
            "long_name": "ango",
            "node_id": "!6226a0c9",
            "usb": {},
        }
    )
    assert "ango (!6226a0c9)" in text
    assert "CLIENT" in text
    assert "60" in text
    assert "osmnotes" in text
    assert "nombre del nodo" in text


def test_gateway_port_is_ignored_and_a_ready_techo_is_not_asked(tmp_path):
    del tmp_path
    session = _Session()
    seen = []

    def usb_for(port):
        seen.append(port)
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": session}, ["/dev/ttyUSB0", "/dev/ttyACM0"], usb_for)
    service.poll_once()
    view = service.snapshot()
    assert [item["port"] for item in view] == ["/dev/ttyACM0"]
    assert view[0]["status"] == "ready"
    assert view[0]["can_apply"] is False
    assert session.closed is True
    assert seen == ["/dev/ttyACM0"]


def test_heltec_is_not_a_reporter_and_an_unknown_model_is_not_guessed():
    heltec = _Session({"hw_model": "HELTEC_V3", "node_id": "!9e787fd8", "long_name": "puesto"})
    unknown = _Session({"hw_model": "RAK4631", "node_id": "!aabbccdd", "long_name": "rak"})

    def usb_for(port):
        return {"vendor": "10c4", "product_id": "ea60", "product": port, "manufacturer": ""}

    service = _service(
        {"/dev/ttyACM0": heltec, "/dev/ttyACM1": unknown},
        ["/dev/ttyACM0", "/dev/ttyACM1"],
        usb_for,
    )
    service.poll_once()
    by_port = {item["port"]: item for item in service.snapshot()}
    assert by_port["/dev/ttyACM0"]["status"] == "no_gnss"
    assert by_port["/dev/ttyACM0"]["can_apply"] is False
    assert "no trae GPS" in by_port["/dev/ttyACM0"]["message"]
    assert by_port["/dev/ttyACM1"]["status"] == "unknown_gnss"
    assert by_port["/dev/ttyACM1"]["can_apply"] is False


def test_needs_config_writes_once_and_a_stranger_port_is_refused():
    stale = _Session(dict(READY, broadcast_secs=300, role="CLIENT_MUTE", smart=False))

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": stale}, ["/dev/ttyACM0"], usb_for)
    service.poll_once()
    assert service.snapshot()[0]["status"] == "needs_config"
    refused = service.configure("/dev/ttyUSB0")
    assert refused["ok"] is False
    assert stale.applied is False
    done = service.configure("/dev/ttyACM0")
    assert done["ok"] is True
    assert stale.applied is True
    assert service.snapshot()[0]["status"] == "ready"


def test_a_stuck_read_is_abandoned_and_not_retried():
    session = _Session(hang=30)

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": session}, ["/dev/ttyACM0"], usb_for)
    with patch("gateway.field_usb.FIELD_PROBE_TIMEOUT", 0.05):
        service.poll_once()
    view = service.snapshot()[0]
    assert view["status"] == "silent"
    assert "no responde" in view["message"]
    assert session.reads == 1
    service.poll_once()
    assert session.reads == 1


def test_bootloader_is_not_opened():
    opened = []

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "0029",
            "product": "T-Echo v1",
            "manufacturer": "LilyGo",
        }

    service = FieldUsbService(
        serial_port="/dev/ttyUSB0",
        list_ports=lambda: ["/dev/ttyACM0"],
        read_usb=usb_for,
        open_radio=lambda port: opened.append(port),
    )
    service.poll_once()
    assert opened == []
    assert service.snapshot()[0]["status"] == "bootloader"


def test_unplug_drops_the_card():
    session = _Session()
    ports = ["/dev/ttyACM0"]

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": session}, ports, usb_for)
    service.poll_once()
    assert service.snapshot()
    ports.clear()
    service.poll_once()
    assert service.snapshot() == []


def test_reboot_readback_of_3600_and_300_is_shown_on_the_card():
    session = _Session(
        dict(READY, broadcast_secs=3600, smart_interval=300),
        after=dict(READY, broadcast_secs=3600, smart_interval=300),
    )

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": session}, ["/dev/ttyACM0"], usb_for)
    service.poll_once()
    assert service.snapshot()[0]["status"] == "needs_config"
    done = service.configure("/dev/ttyACM0")
    assert session.applied is True
    assert done["ok"] is False
    assert done["device"]["status"] == "reverted"
    assert FIRMWARE_REVERTED_INTERVALS in done["device"]["message"]


def test_a_full_channel_table_is_reported_and_not_marked_ready():
    session = _Session(
        dict(READY, field_channel_present=False, field_channel_psk_ok=False),
        apply_error=FieldChannelError(
            "No hay un índice de canal libre (los 8 están ocupados). No se escribió nada."
        ),
    )

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": session}, ["/dev/ttyACM0"], usb_for)
    service.poll_once()
    done = service.configure("/dev/ttyACM0")
    assert done["ok"] is False
    assert "No se escribió nada" in done["device"]["message"]
    assert service.snapshot()[0]["status"] == "error"


def test_a_read_before_reboot_is_not_treated_as_ready(monkeypatch):
    """60/15 before the firmware restarts must not mark the card ready."""
    from gateway.field_usb import _MeshtasticSession

    radio = _MeshtasticSession("/dev/ttyACM9")
    radio.node = object()
    radio._last_uptime = 8000
    seen = {"n": 0}

    def read_after_write():
        seen["n"] += 1
        if seen["n"] == 1:
            return dict(READY, broadcast_secs=60, smart_interval=15, uptime_seconds=8005)
        return dict(READY, broadcast_secs=3600, smart_interval=300, uptime_seconds=4)

    radio.read = read_after_write
    monkeypatch.setattr("gateway.field_usb.apply_field_profile_to_node", lambda node: None)
    monkeypatch.setattr("gateway.field_usb.time.sleep", lambda _seconds: None)

    class Session:
        def read(self):
            return dict(READY, broadcast_secs=3600, smart_interval=300)

        def apply_field_profile(self):
            return radio.apply_field_profile()

        def close(self):
            pass

    def usb_for(port):
        return {
            "vendor": "239a",
            "product_id": "4405",
            "product": "TTGO_eink",
            "manufacturer": "LILYGO",
        }

    service = _service({"/dev/ttyACM0": Session()}, ["/dev/ttyACM0"], usb_for)
    service.poll_once()
    done = service.configure("/dev/ttyACM0")
    assert seen["n"] == 2
    assert done["ok"] is False
    assert done["device"]["status"] == "reverted"
    assert done["error"] == FIRMWARE_REVERTED_INTERVALS


def test_usb_identity_follows_the_tty_symlink(tmp_path):
    device = tmp_path / "1-1.1.2"
    interface = device / "1-1.1.2:1.0"
    interface.mkdir(parents=True)
    (device / "idVendor").write_text("239a\n")
    (device / "idProduct").write_text("4405\n")
    (device / "product").write_text("TTGO_eink\n")
    (device / "manufacturer").write_text("LILYGO\n")
    link = tmp_path / "class" / "ttyACM0" / "device"
    link.parent.mkdir(parents=True)
    link.symlink_to(interface)
    info = _usb_from_sysfs(link)
    assert info["vendor"] == "239a"
    assert info["product_id"] == "4405"
    assert info["product"] == "TTGO_eink"
    assert looks_like_radio(info) is True
