"""The USB reset helper must target the device behind SERIAL_PORT."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "reset_gateway_usb.sh"


def test_reset_script_resolves_parent_usb_device(tmp_path):
    sysfs = tmp_path / "sys"
    usb = sysfs / "devices" / "1-1.1.3"
    interface = usb / "1-1.1.3:1.0"
    tty = sysfs / "class" / "tty" / "ttyUSB0"
    interface.mkdir(parents=True)
    tty.mkdir(parents=True)
    (usb / "idVendor").write_text("10c4")
    (usb / "idProduct").write_text("ea60")
    (tty / "device").symlink_to(os.path.relpath(interface, tty))
    port = tmp_path / "ttyUSB0"
    port.write_text("")
    env_dir = tmp_path / "data"
    env_dir.mkdir()
    (env_dir / ".env").write_text(f"SERIAL_PORT={port}\n")

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "DATA_DIR": str(env_dir),
            "RESET_USB_SYSFS": str(sysfs),
            "RESET_USB_DRY_RUN": "1",
            "SERIAL_PORT": "",
        },
    )

    assert result.returncode == 0
    assert str(usb) in result.stdout
    assert "10c4:ea60" in result.stdout
    assert "dry run" in result.stdout


def test_reset_script_finds_port_when_path_is_only_the_venv(tmp_path):
    """ExecStopPost inherits PATH=/opt/lora-osmnotes/bin from the unit."""
    sysfs = tmp_path / "sys"
    usb = sysfs / "devices" / "1-1.1.3"
    interface = usb / "1-1.1.3:1.0"
    tty = sysfs / "class" / "tty" / "ttyUSB0"
    interface.mkdir(parents=True)
    tty.mkdir(parents=True)
    (usb / "idVendor").write_text("10c4")
    (usb / "idProduct").write_text("ea60")
    (tty / "device").symlink_to(os.path.relpath(interface, tty))
    port = tmp_path / "ttyUSB0"
    port.write_text("")
    env_dir = tmp_path / "data"
    env_dir.mkdir()
    (env_dir / ".env").write_text(f"SERIAL_PORT={port}\n")

    result = subprocess.run(
        ["/bin/bash", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": "/opt/lora-osmnotes/bin",
            "DATA_DIR": str(env_dir),
            "RESET_USB_SYSFS": str(sysfs),
            "RESET_USB_DRY_RUN": "1",
        },
    )

    assert result.returncode == 0
    assert str(usb) in result.stdout
    assert "10c4:ea60" in result.stdout


def test_reset_script_ignores_a_missing_port(tmp_path):
    env_dir = tmp_path / "data"
    env_dir.mkdir()
    (env_dir / ".env").write_text("SERIAL_PORT=/dev/does-not-exist-tty\n")

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "DATA_DIR": str(env_dir), "SERIAL_PORT": ""},
    )

    assert result.returncode == 0
    assert "absent" in result.stdout
