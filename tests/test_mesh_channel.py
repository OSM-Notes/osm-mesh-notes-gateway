"""Secondary osmnotes channel: gaps, a fake node, and a name that must not boot."""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.config import _MODEM_PRESET_NAMES, reject_default_field_channel_name
from gateway.mesh_channel import (
    CHANNELS_FULL,
    FieldChannelError,
    apply_field_profile_to_node,
    channel_status,
    field_channel_index,
    primary_is_default_channel,
    remove_field_channel,
    set_field_channel_precision,
    snapshot_channels,
)


def _channel(index, role, name="", psk=b"\x01", precision=0):
    return SimpleNamespace(
        index=index,
        role=role,
        settings=SimpleNamespace(
            name=name,
            psk=psk,
            module_settings=SimpleNamespace(position_precision=precision),
        ),
    )


def _node(channels):
    node = SimpleNamespace(
        channels=channels,
        localConfig=SimpleNamespace(
            lora=SimpleNamespace(region=0),
            device=SimpleNamespace(role=0),
            position=SimpleNamespace(
                position_broadcast_secs=0,
                position_broadcast_smart_enabled=False,
                broadcast_smart_minimum_interval_secs=0,
                broadcast_smart_minimum_distance=0,
                gps_update_interval=0,
            ),
        ),
        writes=[],
        long_name="keep-me",
    )

    def begin():
        node.writes.append("begin")

    def commit():
        node.writes.append("commit")

    def write_channel(index):
        node.writes.append(("channel", index))

    def write_config(name):
        node.writes.append(("config", name))

    node.beginSettingsTransaction = begin
    node.commitSettingsTransaction = commit
    node.writeChannel = write_channel
    node.writeConfig = write_config
    return node


def test_channel_status_sees_osmnotes_psk_and_both_precisions():
    channels = [
        _channel(0, 1, name="LongFast", precision=0),
        _channel(1, 2, name="osmnotes", psk=b"\x01", precision=32),
        _channel(2, 0),
    ]
    status = channel_status(channels)
    assert status["field_channel_present"] is True
    assert status["field_channel_psk_ok"] is True
    assert status["field_channel_precision"] == 32
    assert status["primary_position_precision"] == 0

    missing = [_channel(0, 1, name="", precision=32)]
    assert channel_status(missing)["field_channel_present"] is False

    wrong = [
        _channel(0, 1, precision=0),
        _channel(1, 2, name="osmnotes", psk=b"\x22", precision=32),
    ]
    assert channel_status(wrong)["field_channel_psk_ok"] is False


def test_apply_creates_osmnotes_on_the_first_free_index_and_zeros_primary():
    channels = [
        _channel(0, 1, name="LongFast", precision=32),
        _channel(1, 2, name="other", psk=b"\x22", precision=10),
        _channel(2, 0, name="old", psk=b"\x33", precision=8),
    ]
    for index in range(3, 8):
        channels.append(_channel(index, 2, name=f"busy{index}", psk=b"\x44", precision=4))
    # Index 2 is the first free secondary. The rest are taken.
    channels[2].role = 0
    before = snapshot_channels(channels)
    node = _node(channels)

    apply_field_profile_to_node(node)

    assert channels[2].settings.name == "osmnotes"
    assert channels[2].settings.psk == b"\x01"
    assert channels[2].settings.module_settings.position_precision == 32
    assert int(channels[2].role) == 2
    assert channels[0].settings.name == "LongFast"
    assert channels[0].settings.module_settings.position_precision == 0
    assert channels[1].settings.name == "other"
    assert channels[1].settings.psk == b"\x22"
    after = snapshot_channels(channels)
    assert after[1] == before[1]
    for row in after[3:]:
        assert row == before[row["index"]]
    assert node.long_name == "keep-me"
    assert node.localConfig.position.position_broadcast_secs == 60
    assert node.localConfig.position.broadcast_smart_minimum_interval_secs == 15
    assert node.writes == [
        "begin",
        ("channel", 2),
        ("channel", 0),
        ("config", "lora"),
        ("config", "device"),
        ("config", "position"),
        "commit",
    ]


def test_apply_fixes_an_existing_osmnotes_and_does_not_open_another_slot():
    channels = [
        _channel(0, 1, name="", precision=32),
        _channel(1, 2, name="osmnotes", psk=b"\x09", precision=0),
        _channel(2, 0),
    ]
    node = _node(channels)
    apply_field_profile_to_node(node)
    assert channels[1].settings.psk == b"\x01"
    assert channels[1].settings.module_settings.position_precision == 32
    assert channels[2].role == 0
    assert ("channel", 1) in node.writes
    assert ("channel", 2) not in node.writes
    assert channels[0].settings.name == ""
    assert channels[0].settings.module_settings.position_precision == 0


def test_apply_writes_nothing_when_every_slot_is_taken():
    channels = [_channel(0, 1, name="LongFast", precision=16)]
    for index in range(1, 8):
        channels.append(_channel(index, 2, name=f"ch{index}", psk=b"\x05", precision=4))
    before = snapshot_channels(channels)
    node = _node(channels)

    with pytest.raises(Exception, match="No se escribió nada") as caught:
        apply_field_profile_to_node(node)

    assert CHANNELS_FULL in str(caught.value)
    assert node.writes == []
    assert snapshot_channels(channels) == before
    assert node.localConfig.position.position_broadcast_secs == 0


def test_startup_rejects_an_empty_or_preset_channel_name():
    with pytest.raises(SystemExit, match="FIELD_CHANNEL_NAME"):
        reject_default_field_channel_name("")
    with pytest.raises(SystemExit, match="LongFast"):
        reject_default_field_channel_name("LongFast")
    with pytest.raises(SystemExit, match="FIELD_CHANNEL_NAME"):
        reject_default_field_channel_name("  longfast  ")
    assert reject_default_field_channel_name("osmnotes") == "osmnotes"
    with pytest.raises(SystemExit, match="FIELD_CHANNEL_NAME"):
        reject_default_field_channel_name("LongTurbo")
    with pytest.raises(SystemExit, match="FIELD_CHANNEL_NAME"):
        reject_default_field_channel_name("longmod")
    assert "verylongslow" not in _MODEM_PRESET_NAMES
    assert "longmoderate" not in _MODEM_PRESET_NAMES
    assert reject_default_field_channel_name("custom") == "custom"

    script = (
        Path(__file__).resolve().parents[1] / "scripts" / "configurar_canal_gateway.sh"
    ).read_text(encoding="utf-8")
    for name in _MODEM_PRESET_NAMES:
        assert name in script
    assert "verylongslow" not in script
    assert "longmoderate" not in script


def test_field_channel_index_is_the_enabled_osmnotes_slot():
    channels = [
        _channel(0, 1, name="LongFast"),
        _channel(1, 2, name="osmnotes", psk=b"\x01"),
    ]
    assert field_channel_index(channels) == 1
    channels[1].settings.psk = b"\x09"
    assert field_channel_index(channels) is None


def test_primary_is_default_only_for_the_public_preset():
    assert primary_is_default_channel([_channel(0, 1, name="LongFast", psk=b"\x01")]) is True
    assert primary_is_default_channel([_channel(0, 1, name="", psk=b"\x01")]) is True
    assert primary_is_default_channel([_channel(0, 1, name="LongTurbo", psk=b"\x01")]) is True
    assert primary_is_default_channel([_channel(0, 1, name="ops", psk=b"\x01")]) is False
    assert primary_is_default_channel([_channel(0, 1, name="LongFast", psk=b"\x09")]) is False
    assert primary_is_default_channel([]) is False

    env = os.environ.copy()
    env["FIELD_CHANNEL_NAME"] = "LongFast"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-c", "import gateway.config"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "FIELD_CHANNEL_NAME" in result.stderr

    env["FIELD_CHANNEL_NAME"] = ""
    result = subprocess.run(
        [sys.executable, "-c", "import gateway.config"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "FIELD_CHANNEL_NAME" in result.stderr


def test_remove_field_channel_parks_position_on_the_primary():
    """A disabled slot with precision left at 32 can still be the position channel."""
    other = _channel(2, 2, name="ops", psk=b"\x09", precision=0)
    node = _node(
        [
            _channel(0, 1, name="LongFast", precision=0),
            _channel(1, 2, name="osmnotes", precision=32),
            other,
        ]
    )
    before = snapshot_channels(node.channels)
    remove_field_channel(node)
    assert node.channels[1].role == 0
    assert node.channels[1].settings.module_settings.position_precision == 0
    assert node.channels[0].settings.name == "LongFast"
    assert node.channels[0].settings.module_settings.position_precision == 32
    assert ("config", "lora") not in node.writes
    assert node.writes[0] == "begin"
    assert ("channel", 1) in node.writes
    assert ("channel", 0) in node.writes
    assert node.writes[-1] == "commit"
    after = snapshot_channels(node.channels)
    assert after[2] == before[2]


def test_set_field_channel_precision_writes_only_that_slot():
    node = _node(
        [
            _channel(0, 1, name="LongFast", precision=0),
            _channel(1, 2, name="osmnotes", precision=32),
        ]
    )
    set_field_channel_precision(node, 16)
    assert node.channels[1].settings.module_settings.position_precision == 16
    assert node.channels[1].role == 2
    assert node.channels[0].settings.module_settings.position_precision == 0
    assert node.writes == ["begin", ("channel", 1), "commit"]


def test_channel_mutations_refuse_a_missing_field_slot():
    node = _node([_channel(0, 1, name="LongFast", precision=0)])
    with pytest.raises(FieldChannelError):
        remove_field_channel(node)
    with pytest.raises(FieldChannelError):
        set_field_channel_precision(node, 16)
    assert node.writes == []


def test_set_field_channel_precision_rejects_a_bad_value():
    node = _node(
        [
            _channel(0, 1, name="LongFast"),
            _channel(1, 2, name="osmnotes", precision=32),
        ]
    )
    with pytest.raises(FieldChannelError):
        set_field_channel_precision(node, True)
    assert node.writes == []
