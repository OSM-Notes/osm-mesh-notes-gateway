"""Secondary channel that carries field positions.

Firmware 2.7.26 (commit 54e0d8d) raises ``position_broadcast_secs`` to at least
3600 s, and the smart-broadcast minimum to 300 s, when the first channel with
a non-zero ``position_precision`` is a default channel. ``Channels::isDefaultChannel``
is true only when the PSK is the public key (``AQ==``, one byte ``0x01``) and
the name equals the modem preset (empty, or ``LongFast`` on the reference
preset). A named secondary channel with that same public key is not a default
channel, so the 60 s / 15 s profile survives a reboot.

The primary channel is left named as the public preset. Renaming it would
change the frequency slot and drop the public repeaters. ``#osmnote`` can
still arrive on that public channel.
"""

import base64
import logging
from typing import Dict, List, Optional, Sequence, Tuple

from .config import (
    _MODEM_PRESET_NAMES,
    FIELD_CHANNEL_NAME,
    FIELD_CHANNEL_POSITION_PRECISION,
    FIELD_CHANNEL_PSK,
    FIELD_GPS_UPDATE_SECS,
    FIELD_POSITION_BROADCAST_SECS,
    FIELD_SMART_MIN_DISTANCE_M,
    FIELD_SMART_MIN_INTERVAL_SECS,
    LORA_REGION,
)

logger = logging.getLogger(__name__)

ROLE_DISABLED = 0
ROLE_SECONDARY = 2

# One-byte shorthand the CLI writes for ``--ch-set psk default``, and the
# 16-byte key the firmware expands it to. Both are the public "Default" key.
# Neither is a secret.
PUBLIC_PSK_SHORT = b"\x01"
PUBLIC_PSK_LONG = base64.b64decode("1PG7OiApB1nwvP+rz05pAQ==")

CHANNELS_FULL = "No hay un índice de canal libre (los 8 están ocupados). No se escribió nada."
PRIMARY_NAMED = (
    "El canal principal se llama {name}. No lo renombro: cambiaría la frecuencia. "
    "No se escribió nada."
)


class FieldChannelError(Exception):
    """The field profile was not written."""


def configured_psk() -> bytes:
    """Bytes to store for ``FIELD_CHANNEL_PSK``.

    ``default`` and ``AQ==`` are the public key. Any other value is base64.
    """
    raw = (FIELD_CHANNEL_PSK or "").strip()
    if raw.casefold() == "default":
        return PUBLIC_PSK_SHORT
    try:
        return base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise SystemExit(
            f"FIELD_CHANNEL_PSK {raw!r} is not 'default' or base64. "
            "The reference deployment uses the public key: FIELD_CHANNEL_PSK=default."
        ) from exc


def _as_bytes(value) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.casefold() == "default":
            return PUBLIC_PSK_SHORT
        try:
            return base64.b64decode(text, validate=True)
        except Exception:
            return text.encode("utf-8")
    if value is None:
        return b""
    try:
        return bytes(value)
    except TypeError:
        return b""


def psk_matches_configured(value) -> bool:
    """True when ``value`` is the configured key.

    The public shorthand and the expanded 16-byte key count as the same key,
    so a radio that expands ``AQ==`` on readback is not reported as wrong.
    """
    actual = _as_bytes(value)
    expected = configured_psk()
    if actual == expected:
        return True
    public = {PUBLIC_PSK_SHORT, PUBLIC_PSK_LONG}
    return expected in public and actual in public


def psk_label(value) -> str:
    """Short label for logs and diagnostics. A private key is not printed."""
    if psk_matches_configured(value) and configured_psk() in (PUBLIC_PSK_SHORT, PUBLIC_PSK_LONG):
        return "default (AQ==, public)"
    if psk_matches_configured(value):
        return "configured"
    raw = _as_bytes(value)
    if raw in (b"", b"\x00"):
        return "none"
    return "other"


def _role(channel) -> int:
    role = getattr(channel, "role", ROLE_DISABLED)
    if isinstance(role, str):
        return {"DISABLED": 0, "PRIMARY": 1, "SECONDARY": 2}.get(role, ROLE_DISABLED)
    try:
        return int(role)
    except (TypeError, ValueError):
        return ROLE_DISABLED


def _name(channel) -> str:
    settings = getattr(channel, "settings", None)
    if settings is None:
        return ""
    return str(getattr(settings, "name", "") or "")


def _precision(channel) -> int:
    settings = getattr(channel, "settings", None)
    module = getattr(settings, "module_settings", None) if settings is not None else None
    if module is None:
        return 0
    try:
        return int(getattr(module, "position_precision", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _index(channel, position: int) -> int:
    if hasattr(channel, "index"):
        try:
            return int(channel.index)
        except (TypeError, ValueError):
            return position
    return position


def _pairs(channels) -> List[Tuple[int, object]]:
    found = []
    for position, channel in enumerate(channels or []):
        found.append((_index(channel, position), channel))
    return found


def channel_status(channels) -> Dict[str, object]:
    """Facts ``field_profile_gaps`` and the gateway warning need.

    ``field_channel_present`` is an enabled secondary slot with the configured
    name. A disabled slot that still carries the name is not present: the
    profile has to enable it. ``field_channel_precision`` is None until then.
    """
    present = False
    psk_ok = False
    precision: Optional[int] = None
    primary_precision: Optional[int] = None
    for index, channel in _pairs(channels):
        if index == 0:
            primary_precision = _precision(channel)
            continue
        if _name(channel) != FIELD_CHANNEL_NAME or _role(channel) == ROLE_DISABLED:
            continue
        present = True
        psk_ok = psk_matches_configured(getattr(getattr(channel, "settings", None), "psk", b""))
        precision = _precision(channel)
        break
    return {
        "field_channel_present": present,
        "field_channel_psk_ok": psk_ok,
        "field_channel_precision": precision,
        "primary_position_precision": primary_precision,
    }


def field_channel_index(channels) -> Optional[int]:
    """Index of the enabled osmnotes slot with the configured key, or None.

    The packet's channel index is the slot on this radio. A field node may
    keep osmnotes on a different index; the gateway still hears it on its own.
    """
    for index, channel in _pairs(channels):
        if index == 0:
            continue
        if _name(channel) != FIELD_CHANNEL_NAME or _role(channel) == ROLE_DISABLED:
            continue
        settings = getattr(channel, "settings", None)
        if not psk_matches_configured(getattr(settings, "psk", b"")):
            return None
        return index
    return None


def psk_is_public(value) -> bool:
    """True for the well-known public key (``AQ==`` / one byte ``0x01``)."""
    return _as_bytes(value) in (PUBLIC_PSK_SHORT, PUBLIC_PSK_LONG)


def primary_is_default_channel(channels) -> bool:
    """True when channel 0 is a firmware default channel.

    That is the public key plus an empty name or a modem-preset name.
    A private primary (a sensitive operation) is not a default channel, so a
    fix heard on index 0 must not be described as the public channel.
    """
    for index, channel in _pairs(channels):
        if index != 0:
            continue
        name = _name(channel).strip()
        if name and name.casefold() not in _MODEM_PRESET_NAMES:
            return False
        settings = getattr(channel, "settings", None)
        return psk_is_public(getattr(settings, "psk", b""))
    return False


def gateway_channel_warning(channels) -> str:
    """Spanish dashboard sentence, or '' when the secondary channel can decrypt."""
    status = channel_status(channels)
    if status["field_channel_present"] and status["field_channel_psk_ok"]:
        return ""
    return (
        f"Falta el canal secundario {FIELD_CHANNEL_NAME} con la clave pública "
        "AQ== (no es secreta). El puesto no descifra las posiciones de los "
        "reporteros. No se escribe solo: sudo bash scripts/configurar_canal_gateway.sh"
    )


def _select_slot(channels) -> Tuple[int, object, bool]:
    """Return ``(index, channel, created)``.

    Raises ``FieldChannelError`` before any channel is modified.
    """
    pairs = _pairs(channels)
    named = [
        (index, channel)
        for index, channel in pairs
        if index != 0 and _name(channel) == FIELD_CHANNEL_NAME
    ]
    enabled = [(index, channel) for index, channel in named if _role(channel) != ROLE_DISABLED]
    if enabled:
        return enabled[0][0], enabled[0][1], False
    if named:
        return named[0][0], named[0][1], False
    primary_named = any(
        index == 0 and _name(channel) == FIELD_CHANNEL_NAME for index, channel in pairs
    )
    if primary_named:
        raise FieldChannelError(PRIMARY_NAMED.format(name=FIELD_CHANNEL_NAME))
    free = sorted(
        (
            (index, channel)
            for index, channel in pairs
            if index != 0 and _role(channel) == ROLE_DISABLED
        ),
        key=lambda item: item[0],
    )
    if not free:
        # Do not invent an index the radio did not report. Eight occupied
        # slots, or a shorter table with no disabled secondary, both stop here.
        raise FieldChannelError(CHANNELS_FULL)
    return free[0][0], free[0][1], True


def _module(channel):
    settings = channel.settings
    module = getattr(settings, "module_settings", None)
    if module is None:
        raise FieldChannelError("el canal no trae module_settings")
    return module


def _region_enum():
    try:
        from meshtastic.protobuf import config_pb2
    except ImportError:
        from meshtastic import config_pb2
    return config_pb2.Config.LoRaConfig.RegionCode


def _role_enum():
    try:
        from meshtastic.protobuf import config_pb2
    except ImportError:
        from meshtastic import config_pb2
    return config_pb2.Config.DeviceConfig.Role


def _set_radio_profile(node) -> None:
    """Region, CLIENT, and the position intervals. Does not touch the node name."""
    region = _region_enum()
    role = _role_enum()
    target = getattr(region, LORA_REGION)
    node.localConfig.lora.region = target
    node.localConfig.device.role = role.CLIENT
    position = node.localConfig.position
    position.position_broadcast_secs = FIELD_POSITION_BROADCAST_SECS
    position.position_broadcast_smart_enabled = True
    position.broadcast_smart_minimum_interval_secs = FIELD_SMART_MIN_INTERVAL_SECS
    position.broadcast_smart_minimum_distance = FIELD_SMART_MIN_DISTANCE_M
    position.gps_update_interval = FIELD_GPS_UPDATE_SECS


def apply_field_profile_to_node(node) -> None:
    """Place ``osmnotes`` on a secondary slot, then write region, role, and position.

    Channel 0 keeps its name and PSK. Only its position precision is set to 0,
    so the firmware does not treat the public channel as the position channel.
    Other channels are not written. When no secondary slot is free, nothing is
    written and ``FieldChannelError`` is raised.

    Channel writes and the three config writes share one settings transaction
    when the node offers ``beginSettingsTransaction``.
    """
    channels = list(node.channels or [])
    index, channel, _created = _select_slot(channels)
    primary = None
    for slot, candidate in _pairs(channels):
        if slot == 0:
            primary = candidate
            break
    if primary is None:
        raise FieldChannelError("no hay canal principal. No se escribió nada.")

    settings = channel.settings
    settings.name = FIELD_CHANNEL_NAME
    settings.psk = configured_psk()
    _module(channel).position_precision = FIELD_CHANNEL_POSITION_PRECISION
    channel.role = ROLE_SECONDARY

    primary_changed = False
    if _precision(primary) != 0:
        _module(primary).position_precision = 0
        primary_changed = True

    _set_radio_profile(node)

    write_indexes: List[int] = [index]
    if primary_changed and index != 0:
        write_indexes.append(0)

    transactional = callable(getattr(node, "beginSettingsTransaction", None)) and callable(
        getattr(node, "commitSettingsTransaction", None)
    )
    if transactional:
        node.beginSettingsTransaction()
    try:
        for slot in write_indexes:
            node.writeChannel(slot)
        node.writeConfig("lora")
        node.writeConfig("device")
        node.writeConfig("position")
    except Exception:
        logger.warning("field profile write failed before commit", exc_info=True)
        raise
    else:
        if transactional:
            node.commitSettingsTransaction()


def _enabled_field_slot(node) -> Tuple[int, object]:
    """Enabled ``osmnotes`` slot, or an error before anything is written."""
    for index, channel in _pairs(list(getattr(node, "channels", None) or [])):
        if index == 0:
            continue
        if _name(channel) != FIELD_CHANNEL_NAME or _role(channel) == ROLE_DISABLED:
            continue
        return index, channel
    raise FieldChannelError(f"No hay un canal {FIELD_CHANNEL_NAME} activo que se pueda cambiar.")


def _primary_channel(node) -> object:
    for _index, channel in _pairs(list(getattr(node, "channels", None) or [])):
        if _index == 0:
            return channel
    raise FieldChannelError("no hay canal principal. No se escribió nada.")


def _commit_channels(node, indexes: Sequence[int]) -> None:
    """Write those slots inside one settings transaction when the radio offers it."""
    transactional = callable(getattr(node, "beginSettingsTransaction", None)) and callable(
        getattr(node, "commitSettingsTransaction", None)
    )
    if transactional:
        node.beginSettingsTransaction()
    try:
        for slot in indexes:
            node.writeChannel(slot)
    except Exception:
        logger.warning("channel write failed before commit", exc_info=True)
        raise
    else:
        if transactional:
            node.commitSettingsTransaction()


def remove_field_channel(node) -> None:
    """Disable ``osmnotes`` and leave position on the primary channel.

    A disabled slot that still has a non-zero precision can remain the
    firmware's position channel. This sets that slot's precision to 0 and the
    primary precision to 32 (full precision, so this is not also the 16-bit
    case). Channel 0 keeps its name and PSK. Intervals are not written: after
    the reboot the firmware applies the 3600 s / 300 s floor itself, because
    the position channel is then a default channel.

    The bench calls this. The running gateway does not.
    """
    index, channel = _enabled_field_slot(node)
    primary = _primary_channel(node)
    channel.role = ROLE_DISABLED
    _module(channel).position_precision = 0
    _module(primary).position_precision = 32
    _commit_channels(node, [index, 0])


def set_field_channel_precision(node, bits: int) -> None:
    """Set ``osmnotes`` position precision and commit that slot only.

    Region, role, intervals, and the other channels stay as they are. The
    bench uses 16 to reproduce the coarse-cell rejection. The running
    gateway does not call this.
    """
    if isinstance(bits, bool) or not isinstance(bits, int) or not 0 <= bits <= 32:
        raise FieldChannelError(f"precisión de canal inválida: {bits!r}")
    index, channel = _enabled_field_slot(node)
    _module(channel).position_precision = bits
    _commit_channels(node, [index])


def snapshot_channels(channels: Sequence) -> List[Dict[str, object]]:
    """Name, role, psk, and precision for tests that assert other slots stay put."""
    rows = []
    for index, channel in _pairs(channels):
        settings = getattr(channel, "settings", None)
        rows.append(
            {
                "index": index,
                "role": _role(channel),
                "name": _name(channel),
                "psk": _as_bytes(getattr(settings, "psk", b"") if settings is not None else b""),
                "precision": _precision(channel),
            }
        )
    return rows
