"""Checks and plans for the hardware bench in ``scripts/prueba_integracion.py``.

The running gateway does not import this module. Pytest covers the decisions
that do not need a radio: the development API guard, the command plan, the
packet-filter and iptables steps, and the profile mutations' expected
read-back. The script on the laptop performs the USB and SSH steps.
"""

import re
import secrets
import shlex
import struct
from datetime import datetime, timezone
from ipaddress import ip_address
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .config import (
    FIELD_CHANNEL_POSITION_PRECISION,
    FIELD_POSITION_BROADCAST_SECS,
    FIELD_SMART_MIN_INTERVAL_SECS,
    POS_MAX,
    TRAVEL_MIN_METERS,
)
from .mesh_channel import PUBLIC_PSK_LONG
from .position_cache import haversine_m

# Practice notes only. A live token does not work on this host.
DEV_NOTES_API = "https://master.apis.dev.openstreetmap.org/api/0.6/notes.json"
DEV_NOTE_HOST = "master.apis.dev.openstreetmap.org"

# Firmware 2.7 floor when position leaves on a default channel. Spec §7.1.
FIRMWARE_BROADCAST_FLOOR = 3600
FIRMWARE_SMART_FLOOR = 300

# Dedicated chain so the bench can always remove its own rules.
IPTABLES_CHAIN = "OSM_BENCH_CUT"
# Raspberry Pi OS often has nftables and no iptables binary. Same cut, other tool.
NFT_TABLE = "osm_bench"
# #osmstatus probes the site. The worker posts to the development API.
CUT_HOSTS = (
    "www.openstreetmap.org",
    DEV_NOTE_HOST,
)

GATEWAY_LONG_NAME = "osm-notes-bot"
STUB_PORT = 8765
STUB_NOTES_URL = f"http://127.0.0.1:{STUB_PORT}/api/0.6/notes.json"

# Quiet longer than the 3.5 s gap between parts of one reply.
REPLY_QUIET_SECONDS = 6.0
SILENCE_SECONDS = 20.0

_RUN_ID_RE = re.compile(r"^b[0-9]{10}[a-f0-9]{4}$")
_PART_RE = re.compile(r"^\[(\d+)/(\d+)\]\s*")
_NOTE_URL_RE = re.compile(r"https://master\.apis\.dev\.openstreetmap\.org/note/(\d+)")
_QUEUE_RE = re.compile(r"\b(Q-\d+)\b")
_ARRIVAL_MARKS = ("Llegó caminando", "Arrived on foot")

# One attempt is the immediate send, which does not record a permanent try.
# The worker then spends two 60 s gaps inside the same pass.
PERMANENT_FAILURE_TIMEOUT = 210
WORKER_DRAIN_TIMEOUT = 90


def remote_shell(argv: Sequence[str]) -> str:
    """One shell command for SSH. Each argument stays one word on the Pi.

    OpenSSH joins the remote command and the login shell splits it again.
    A SQL statement or a ``python -c`` program has spaces, so it has to be quoted.
    """
    return " ".join(shlex.quote(str(part)) for part in argv)


def practice_api_problem(url: str) -> Optional[str]:
    """Spanish sentence when ``url`` is not the development Notes API."""
    cleaned = (url or "").strip()
    if cleaned == DEV_NOTES_API:
        return None
    return (
        "OSM_API_URL tiene que ser el API de desarrollo "
        f"({DEV_NOTES_API}). Ahora es {cleaned or '(vacío)'}."
    )


def dry_run_problem(enabled: bool) -> Optional[str]:
    """Spanish sentence when the gateway would not send."""
    if enabled:
        return "DRY_RUN está activo. Esta corrida necesita DRY_RUN=false."
    return None


def new_run_id(now: Optional[datetime] = None, token: str = "") -> str:
    """Short id embedded in every note of one run. Safe to interpolate in SQL."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    stamp = moment.strftime("%m%d%H%M%S")
    suffix = token or secrets.token_hex(2)
    run_id = f"b{stamp}{suffix}"
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"run id is not safe to embed: {run_id!r}")
    return run_id


def parse_env_file(text: str) -> Dict[str, str]:
    """KEY=VALUE lines. Quotes around the value are removed. Later lines win."""
    values: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def env_with_assignment(text: str, key: str, value: str) -> str:
    """Return ``text`` with ``key`` set to ``value``. Other lines stay put."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
        raise ValueError(f"refusing to rewrite env key {key!r}")
    if "\n" in value or "\r" in value:
        raise ValueError("env values stay on one line")
    prefix = key + "="
    found = False
    out: List[str] = []
    for line in text.splitlines():
        if line.startswith(prefix):
            out.append(prefix + value)
            found = True
        else:
            out.append(line)
    if not found:
        out.append(prefix + value)
    return "\n".join(out) + "\n"


def dev_note_id(text: str) -> Optional[int]:
    """Note id from a development-server URL, or None."""
    match = _NOTE_URL_RE.search(text or "")
    if not match:
        return None
    return int(match.group(1))


def queue_id(text: str) -> Optional[str]:
    """First ``Q-`` id in a direct message."""
    match = _QUEUE_RE.search(text or "")
    if not match:
        return None
    return match.group(1)


def has_arrival_line(text: str) -> bool:
    """True when the public note text carries the walking-arrival sentence."""
    blob = text or ""
    return any(mark in blob for mark in _ARRIVAL_MARKS)


def join_dms(messages: Sequence[str]) -> str:
    """One reply. Parts ``[n/N]`` are ordered. A single DM is unchanged."""
    numbered: List[Tuple[int, str]] = []
    plain: List[str] = []
    for message in messages:
        match = _PART_RE.match(message or "")
        body = _PART_RE.sub("", message or "", count=1)
        if match:
            numbered.append((int(match.group(1)), body))
        elif body:
            plain.append(body)
    numbered.sort(key=lambda item: item[0])
    chunks = [body for _index, body in numbered]
    chunks.extend(plain)
    return "\n".join(chunks)


def reply_is_complete(
    messages: Sequence[str], quiet_elapsed: float, quiet_needed: float = REPLY_QUIET_SECONDS
) -> bool:
    """True once every announced part has arrived and the radio has gone quiet.

    A reply without part markers is complete after the quiet gap. The gap is
    longer than the pause between parts, so a multipart reply is not cut early.
    """
    if not messages or quiet_elapsed < quiet_needed:
        return False
    totals = set()
    indexes = set()
    saw_marker = False
    for message in messages:
        match = _PART_RE.match(message or "")
        if not match:
            continue
        saw_marker = True
        indexes.add(int(match.group(1)))
        totals.add(int(match.group(2)))
    if not saw_marker:
        return True
    if len(totals) != 1:
        return False
    total = totals.pop()
    return total > 0 and indexes >= set(range(1, total + 1))


def public_channel_text(packet_id: int, sender: int, encrypted: bytes) -> Optional[str]:
    """Text from a DM the radio forwarded still encrypted with the public key.

    The Default key (``AQ==``) is not a secret. Some firmware builds hand the
    host the ciphertext of a direct message on that channel instead of the
    decoded text. A payload that is not that plaintext returns None.
    """
    if isinstance(packet_id, bool) or isinstance(sender, bool):
        return None
    if not isinstance(packet_id, int) or not isinstance(sender, int):
        return None
    if not isinstance(encrypted, (bytes, bytearray)) or not encrypted:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        return None
    nonce = struct.pack("<QI", packet_id & 0xFFFFFFFFFFFFFFFF, sender & 0xFFFFFFFF)
    nonce += b"\x00\x00\x00\x00"
    decryptor = Cipher(algorithms.AES(PUBLIC_PSK_LONG), modes.CTR(nonce)).decryptor()
    plain = decryptor.update(bytes(encrypted)) + decryptor.finalize()
    text = _channel_plaintext(plain)
    if text is None:
        return None
    readable = sum(1 for char in text if char.isprintable() or char == "\n")
    if not text or readable * 4 < len(text) * 3:
        return None
    return text


def _channel_plaintext(plain: bytes) -> Optional[str]:
    """The text field of a Meshtastic Data payload, if one is there."""
    for chunk in _length_delimited(plain):
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if text and any(char.isalpha() for char in text):
            return text
    return None


def _length_delimited(blob: bytes) -> List[bytes]:
    """Length-delimited protobuf fields. Stops at the first field it cannot walk."""
    found: List[bytes] = []
    index = 0
    size = len(blob)
    while index < size:
        tag = blob[index]
        index += 1
        wire = tag & 7
        if wire == 0:
            while index < size and blob[index] & 0x80:
                index += 1
            index += 1
        elif wire == 2:
            length = 0
            shift = 0
            while index < size:
                byte = blob[index]
                index += 1
                length |= (byte & 0x7F) << shift
                if not byte & 0x80:
                    break
                shift += 7
            if length < 0 or index + length > size:
                break
            found.append(blob[index : index + length])
            index += length
        else:
            break
    return found


def trail_chord_m(points: Sequence[Mapping]) -> float:
    """Longest distance between fixes. One fix, or none, is 0 m."""
    coords: List[Tuple[float, float]] = []
    for point in points:
        lat = point.get("lat")
        lon = point.get("lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            if isinstance(lat, bool) or isinstance(lon, bool):
                continue
            coords.append((float(lat), float(lon)))
    if len(coords) < 2:
        return 0.0
    longest = 0.0
    for left in range(len(coords)):
        for right in range(left + 1, len(coords)):
            longest = max(longest, haversine_m(*coords[left], *coords[right]))
    return longest


def window_trail_problem(points: Sequence[Mapping], since: Optional[float] = None) -> Optional[str]:
    """Spanish sentence when the track is long enough to be a walk.

    A T-Echo left at a window may still draw a short segment from GNSS noise.
    The arrival sentence stays off below ``TRAVEL_MIN_METERS``. ``since`` is the
    Pi clock at the start of the run: the map keeps six hours, and only the
    fixes from this run belong to the window.
    """
    chosen = points
    if since is not None:
        chosen = []
        for point in points:
            heard = point.get("received_at")
            if isinstance(heard, bool) or not isinstance(heard, (int, float)):
                continue
            if heard >= since:
                chosen.append(point)
    chord = trail_chord_m(chosen)
    if chord >= TRAVEL_MIN_METERS:
        return (
            f"La cuerda del rastro mide {chord:.0f} m. "
            f"En la ventana tiene que quedar por debajo de {TRAVEL_MIN_METERS:.0f} m."
        )
    return None


def flatten_text(value) -> str:
    """Every string in a JSON value, for the development note body."""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return "\n".join(flatten_text(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return "\n".join(flatten_text(item) for item in value)
    return ""


def usable_address(text: str) -> bool:
    """True for an IP the cut may install. Hostnames are resolved first."""
    try:
        ip_address((text or "").strip())
    except ValueError:
        return False
    return True


def parse_getent_ahosts(text: str) -> List[str]:
    """Unique IP addresses from ``getent ahosts`` output, in order."""
    found: List[str] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or not usable_address(parts[0]):
            continue
        if parts[0] not in found:
            found.append(parts[0])
    return found


class IptablesStep:
    """One privileged argv, and the exit codes that still count as success."""

    def __init__(self, argv: Sequence[str], allow: Sequence[int] = (0,)):
        self.argv = list(argv)
        self.allow = tuple(allow)

    def __eq__(self, other) -> bool:
        return (
            isinstance(other, IptablesStep)
            and self.argv == other.argv
            and self.allow == other.allow
        )

    def __repr__(self) -> str:
        return f"IptablesStep({self.argv!r}, allow={self.allow!r})"


def iptables_cut_steps(
    ipv4: Sequence[str],
    ipv6: Sequence[str] = (),
    chain: str = IPTABLES_CHAIN,
) -> List[IptablesStep]:
    """Rules that reject outbound traffic to the resolved OSM addresses.

    The chain is created, emptied, and inserted once at the top of OUTPUT.
    An empty address family is skipped. Passing a hostname is refused: the
    laptop resolves on the Pi and hands numeric addresses here.
    """
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,28}", chain):
        raise ValueError(f"refusing iptables chain {chain!r}")
    families = (("iptables", list(ipv4)), ("ip6tables", list(ipv6)))
    steps: List[IptablesStep] = []
    for tool, addresses in families:
        if not addresses:
            continue
        for address in addresses:
            if not usable_address(address):
                raise ValueError(f"refusing non-address {address!r}")
        steps.append(IptablesStep([tool, "-N", chain], allow=(0, 1)))
        steps.append(IptablesStep([tool, "-F", chain]))
        steps.append(IptablesStep([tool, "-D", "OUTPUT", "-j", chain], allow=(0, 1)))
        for address in addresses:
            steps.append(IptablesStep([tool, "-A", chain, "-d", address, "-j", "REJECT"]))
        steps.append(IptablesStep([tool, "-I", "OUTPUT", "1", "-j", chain]))
    if not steps:
        raise ValueError("the cut needs at least one address")
    return steps


def nft_cut_script(ipv4: Sequence[str], ipv6: Sequence[str] = ()) -> str:
    """nftables ruleset that rejects outbound traffic to those addresses.

    Loaded with ``nft -f -`` after the previous ``osm_bench`` tables are deleted.
    """
    families = (("ip", "ip daddr", list(ipv4)), ("ip6", "ip6 daddr", list(ipv6)))
    chunks: List[str] = []
    for family, match, addresses in families:
        if not addresses:
            continue
        for address in addresses:
            if not usable_address(address):
                raise ValueError(f"refusing non-address {address!r}")
        rules = "\n".join(f"        {match} {address} reject" for address in addresses)
        chunks.append(
            f"table {family} {NFT_TABLE} {{\n"
            "    chain cut {\n"
            "        type filter hook output priority 0; policy accept;\n"
            f"{rules}\n"
            "    }\n"
            "}\n"
        )
    if not chunks:
        raise ValueError("the cut needs at least one address")
    return "".join(chunks)


def nft_clear_steps(table: str = NFT_TABLE) -> List[IptablesStep]:
    """Drop the bench tables. A missing table is not a failure."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,28}", table):
        raise ValueError(f"refusing nft table {table!r}")
    return [
        IptablesStep(["nft", "delete", "table", "ip", table], allow=(0, 1)),
        IptablesStep(["nft", "delete", "table", "ip6", table], allow=(0, 1)),
    ]


def iptables_clear_steps(chain: str = IPTABLES_CHAIN) -> List[IptablesStep]:
    """Remove the bench chain. Missing rules are not a failure."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,28}", chain):
        raise ValueError(f"refusing iptables chain {chain!r}")
    steps: List[IptablesStep] = []
    for tool in ("iptables", "ip6tables"):
        steps.append(IptablesStep([tool, "-D", "OUTPUT", "-j", chain], allow=(0, 1)))
        steps.append(IptablesStep([tool, "-F", chain], allow=(0, 1)))
        steps.append(IptablesStep([tool, "-X", chain], allow=(0, 1)))
    return steps


def select_gateway(nodes: Sequence[Mapping], wanted: str = "") -> Mapping:
    """The gateway node, by id or long name.

    An empty ``wanted`` matches ``osm-notes-bot``. Several matches are an
    error so the bench does not message an arbitrary radio.
    """
    needle = (wanted or GATEWAY_LONG_NAME).strip()
    needle_folded = needle.casefold()
    matches = []
    for node in nodes:
        node_id = str(node.get("id") or "")
        long_name = str(node.get("long_name") or "")
        if node_id.casefold() == needle_folded or long_name.casefold() == needle_folded:
            matches.append(node)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise LookupError(f"No aparece el puesto {needle!r} en el T-Echo.")
    raise LookupError(f"Hay más de un nodo llamado {needle!r}. Pasa --gateway con el id.")


def preflight_problems(observed: Mapping, expected_region: str) -> List[str]:
    """Spanish failures for a read-only check. Empty means the bench may continue."""
    problems: List[str] = []
    api_problem = practice_api_problem(str(observed.get("api_url") or ""))
    if api_problem:
        problems.append(api_problem)
    dry = dry_run_problem(bool(observed.get("dry_run")))
    if dry:
        problems.append(dry)
    region = str(observed.get("region") or "")
    if region != expected_region:
        problems.append(
            f"Región del T-Echo: {region or '(vacía)'}. El puesto usa {expected_region}."
        )
    if str(observed.get("role") or "") != "CLIENT":
        problems.append(
            f"Rol del T-Echo: {observed.get('role') or '(vacío)'}. Tiene que ser CLIENT."
        )
    if int(observed.get("broadcast_secs") or 0) != FIELD_POSITION_BROADCAST_SECS:
        problems.append(
            "position_broadcast_secs es "
            f"{observed.get('broadcast_secs')}. El perfil de campo es {FIELD_POSITION_BROADCAST_SECS}."
        )
    if int(observed.get("smart_interval") or 0) != FIELD_SMART_MIN_INTERVAL_SECS:
        problems.append(
            "El mínimo inteligente es "
            f"{observed.get('smart_interval')} s. El perfil de campo es "
            f"{FIELD_SMART_MIN_INTERVAL_SECS} s."
        )
    if not observed.get("smart"):
        problems.append("La difusión inteligente está apagada.")
    if not observed.get("field_channel_present") or not observed.get("field_channel_psk_ok"):
        problems.append("Falta osmnotes con la clave pública AQ== en el T-Echo.")
    precision = observed.get("field_channel_precision")
    if precision != FIELD_CHANNEL_POSITION_PRECISION:
        problems.append(
            f"La precisión de osmnotes es {precision}. "
            f"Tiene que ser {FIELD_CHANNEL_POSITION_PRECISION}."
        )
    if observed.get("primary_position_precision") != 0:
        problems.append(
            "El canal principal tiene precisión "
            f"{observed.get('primary_position_precision')}. Tiene que ser 0."
        )
    if not observed.get("gateway_seen"):
        problems.append("El T-Echo no lista el puesto.")
    if observed.get("gateway_channel"):
        problems.append(
            "El tablero dice que el puesto no descifra osmnotes: "
            f"{observed.get('gateway_channel')}"
        )
    if not observed.get("internet_ok"):
        problems.append("El tablero no ve Internet.")
    age = observed.get("gps_age_s")
    if not isinstance(age, (int, float)) or isinstance(age, bool):
        problems.append("El puesto no muestra un rastro reciente de este T-Echo en osmnotes.")
    elif age > POS_MAX:
        problems.append(f"La última posición en osmnotes tiene {age:.0f} s (máximo {POS_MAX}).")
    bits = observed.get("precision_bits")
    if bits == 16:
        problems.append("La última posición está a 16 bits.")
    return problems


def environment_problems(observed: Mapping) -> List[str]:
    """Spanish failures for the bench hosts, before any radio write or mesh command.

    An SSH failure stops the other Pi checks: they cannot be told apart from a
    missing connection. Channel, intervals, and the position trail stay in
    ``preflight_problems``. ``needs_gnss``, ``needs_iptables``, and ``needs_stub``
    turn on the extra lines for ``perfil``, ``malla``, and ``reintento``.
    """
    if not observed.get("ssh"):
        problems = ["No hay SSH a la Pi (BatchMode, sin pedir contraseña)."]
        if observed.get("radio_error"):
            problems.append(f"T-Echo: {observed['radio_error']}")
        return problems
    problems = []
    api_problem = practice_api_problem(str(observed.get("api_url") or ""))
    if api_problem:
        problems.append(api_problem)
    dry = dry_run_problem(bool(observed.get("dry_run")))
    if dry:
        problems.append(dry)
    if not observed.get("sudo"):
        problems.append("sudo -n no funciona en la Pi.")
    if not observed.get("service_active"):
        problems.append("El servicio del puesto no está activo.")
    if not observed.get("dashboard"):
        problems.append("El tablero no responde.")
    if not observed.get("sqlite"):
        problems.append("No se pudo leer la base del puesto.")
    if not observed.get("dev_api"):
        problems.append("Este portátil no llega al API de desarrollo.")
    if not observed.get("internet_ok"):
        problems.append("La Pi no ve Internet.")
    if observed.get("gateway_channel"):
        problems.append(
            "El tablero dice que el puesto no descifra osmnotes: "
            f"{observed.get('gateway_channel')}"
        )
    if observed.get("radio_error"):
        problems.append(f"T-Echo: {observed['radio_error']}")
    elif not observed.get("gateway_seen"):
        problems.append("El T-Echo no lista el puesto.")
    if observed.get("needs_gnss") and not observed.get("gnss") and not observed.get("radio_error"):
        problems.append("El T-Echo no tiene un fix GNSS.")
    if observed.get("needs_iptables") and not (observed.get("iptables") or observed.get("nft")):
        problems.append("Ni iptables ni nft responden con sudo en la Pi.")
    if observed.get("needs_iptables") and not observed.get("cut_dns"):
        problems.append("La Pi no resolvió los hosts del corte de red.")
    if observed.get("needs_stub"):
        if not observed.get("python3"):
            problems.append("La Pi no tiene python3.")
        elif not observed.get("stub_port_free"):
            problems.append(f"El puerto {STUB_PORT} ya está ocupado en la Pi.")
        if not observed.get("curl"):
            problems.append("La Pi no tiene curl.")
    return problems


def floor_problems(broadcast_secs, smart_interval) -> List[str]:
    """Spanish failures when the firmware did not apply the default-channel floor."""
    problems = []
    if broadcast_secs != FIRMWARE_BROADCAST_FLOOR:
        problems.append(
            f"position_broadcast_secs quedó en {broadcast_secs}. "
            f"Con la posición en el canal por defecto tiene que quedar en {FIRMWARE_BROADCAST_FLOOR}."
        )
    if smart_interval != FIRMWARE_SMART_FLOOR:
        problems.append(
            f"El mínimo inteligente quedó en {smart_interval} s. "
            f"Con la posición en el canal por defecto tiene que quedar en {FIRMWARE_SMART_FLOOR}."
        )
    return problems


def sixteen_bit_profile_problems(observed: Mapping) -> List[str]:
    """Spanish failures after setting osmnotes precision to 16.

    The channel is still not a default channel, so 60 s and 15 s have to survive
    the reboot. That is the difference from the missing-channel case.
    """
    problems = []
    if not observed.get("field_channel_present"):
        problems.append("osmnotes desapareció al poner la precisión en 16.")
    if observed.get("field_channel_precision") != 16:
        problems.append(
            f"La precisión de osmnotes quedó en {observed.get('field_channel_precision')}."
        )
    if observed.get("broadcast_secs") != FIELD_POSITION_BROADCAST_SECS:
        problems.append(
            "El intervalo cambió a "
            f"{observed.get('broadcast_secs')} s. Con osmnotes activo tiene que seguir en "
            f"{FIELD_POSITION_BROADCAST_SECS}."
        )
    if observed.get("smart_interval") != FIELD_SMART_MIN_INTERVAL_SECS:
        problems.append(
            "El mínimo inteligente cambió a "
            f"{observed.get('smart_interval')} s. Con osmnotes activo tiene que seguir en "
            f"{FIELD_SMART_MIN_INTERVAL_SECS}."
        )
    return problems


def malla_online_plan(run_id: str, node_id: str, alias: str = "Banco") -> List[dict]:
    """Direct messages for the connected half of the mesh run.

    Note bodies carry ``run_id`` so a repeat within two minutes is not deduped
    against an older bench, and so the row can be found in SQLite. ``#osmforget``
    is absent: it drops the node key on the gateway radio.
    """
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"run id is not safe to embed: {run_id!r}")
    if not re.fullmatch(r"![0-9a-fA-F]{8}", node_id or ""):
        raise ValueError(f"node id is not a Meshtastic id: {node_id!r}")
    first = f"#osmnote banco {run_id} nota"
    return [
        {"name": "silencio texto libre", "send": f"hola {run_id}", "expect": "silence"},
        {"name": "silencio límite de palabra", "send": "#osmnotetest", "expect": "silence"},
        {
            "name": "ayuda",
            "send": "#osmhelp",
            "needles": ["#osmnote", "osmnotes", "CLIENT"],
            "timeout": 120,
        },
        {
            "name": "ayuda extendida",
            "send": "#osmmorehelp",
            "needles": ["Quick Chat", "32 bits"],
            "timeout": 180,
        },
        {
            "name": "estado con internet",
            "send": "#osmstatus",
            "needles": ["Gateway activo", "Internet: ✅ OK"],
            "absent": ["DRY_RUN"],
            "timeout": 40,
        },
        {
            "name": "nodos",
            "send": "#osmnodes",
            "needles": ["Nodos en la red", node_id],
            "timeout": 40,
        },
        {
            "name": "idioma actual",
            "send": "#osmlang",
            "any_needles": ["Idioma actual", "Current language"],
            "timeout": 40,
        },
        {
            "name": "idioma en",
            "send": "#osmlang en",
            "needles": ["Language changed to English"],
            "timeout": 40,
        },
        {
            "name": "idioma es",
            "send": "#osmlang es",
            "needles": ["Idioma cambiado a Español"],
            "timeout": 40,
        },
        {
            "name": "equipo vacío o actual",
            "send": "#osmuser",
            "any_needles": ["Equipo actual", "Sin equipo"],
            "timeout": 40,
        },
        {
            "name": "fijar equipo",
            "send": f"#osmuser {alias}",
            "needles": [alias, "públicas"],
            "timeout": 40,
        },
        {
            "name": "nota con equipo",
            "send": first,
            "needles": [DEV_NOTE_HOST + "/note/"],
            "check": "created",
            "alias": alias,
            "timeout": 70,
        },
        {
            # Same coordinates again so the fix is younger than POS_GOOD.
            # Older than that, the text gains the approximate prefix and dedup misses.
            "name": "duplicado",
            "send": first,
            "needles": ["ya estaba registrado"],
            "timeout": 40,
        },
        {
            "name": "borrar equipo",
            "send": "#osmuser -",
            "needles": ["Equipo borrado"],
            "timeout": 40,
        },
        {
            "name": "atajo derrumbe",
            "send": f"#osmnote derrumbe banco {run_id}",
            "needles": [DEV_NOTE_HOST + "/note/"],
            "check": "created",
            "expanded": "Derrumbe. Paso bloqueado o estructura caída.",
            "timeout": 70,
        },
        {
            "name": "conteo",
            "send": "#osmcount",
            "needles": ["Notas creadas", "Hoy:"],
            "timeout": 40,
        },
        {
            "name": "cola",
            "send": "#osmqueue",
            "needles": ["Cola:", "Tu cola:"],
            "timeout": 40,
        },
        {
            "name": "listado",
            "send": "#osmlist",
            "needles": [run_id],
            "timeout": 50,
        },
        {
            "name": "variante con guion",
            "send": f"#osm-note banco {run_id} variante",
            "needles": [DEV_NOTE_HOST + "/note/"],
            "check": "created",
            "timeout": 70,
        },
        {
            "name": "nota vacía",
            "send": "#osmnote",
            "needles": ["Falta el texto"],
            "timeout": 40,
        },
    ]


def note_command(text: str) -> bool:
    """True when this send is a note. ``#osmnotetest`` only checks the word boundary."""
    lowered = text.strip().lower()
    if lowered == "#osmnote":
        return True
    return lowered.startswith(("#osmnote ", "#osm-note", "#osm_note"))


def offline_note_text(run_id: str) -> str:
    """Body of the note sent while the Pi cannot reach OSM."""
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"run id is not safe to embed: {run_id!r}")
    return f"#osmnote banco {run_id} sin red"


def retry_note_text(run_id: str) -> str:
    """Body of the note aimed at the local HTTP 400 stub."""
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"run id is not safe to embed: {run_id!r}")
    return f"#osmnote banco {run_id} reintento"


def step_problems(step: Mapping, heard: str) -> List[str]:
    """Missing or forbidden fragments in one direct-message reply."""
    problems = []
    if not (heard or "").strip():
        problems.append("no llegó ningún DM")
        return problems
    for needle in step.get("needles") or []:
        if needle not in heard:
            problems.append(f"falta {needle!r}")
    any_needles = list(step.get("any_needles") or [])
    if any_needles and not any(needle in heard for needle in any_needles):
        problems.append(f"falta alguno de {any_needles!r}")
    for needle in step.get("absent") or []:
        if needle in heard:
            problems.append(f"no tenía que aparecer {needle!r}")
    return problems


def created_note_problems(
    api_text: str,
    row: Mapping,
    run_id: str,
    alias: str = "",
    expanded: str = "",
) -> List[str]:
    """The development note, the SQLite row, and the absence of an arrival line."""
    problems = []
    blob = api_text or ""
    if run_id not in blob:
        problems.append("el GET de la nota de desarrollo no contiene el id de la corrida")
    if has_arrival_line(blob):
        problems.append("la nota trae rumbo de llegada; en la ventana no tiene que salir")
    if expanded and expanded not in blob:
        problems.append(f"la nota no trae la frase del atajo {expanded!r}")
    if alias:
        if f"Equipo: {alias}" not in blob:
            problems.append(f"la nota no trae Equipo: {alias}")
    elif "Equipo:" in blob:
        problems.append("la nota trae Equipo: y esta corrida ya lo había borrado")
    status = str(row.get("status") or "")
    if status != "sent":
        problems.append(f"la fila está en {status or '(vacío)'}, no en sent")
    approach = str(row.get("approach_text") or "").strip()
    if approach:
        problems.append(f"approach_text no está vacío: {approach!r}")
    url = str(row.get("osm_note_url") or "")
    if DEV_NOTE_HOST not in url:
        problems.append(f"la fila no apunta al servidor de desarrollo: {url or '(vacío)'}")
    return problems


def queued_note_problems(heard: str, row: Mapping, run_id: str) -> List[str]:
    """A note accepted into the queue while OSM cannot be reached."""
    problems = []
    if "cola" not in (heard or "").lower() and "En cola" not in (heard or ""):
        problems.append("el DM no dice que quedó en cola")
    qid = queue_id(heard)
    if not qid:
        problems.append("el DM no trae un id Q-")
    elif row.get("queue_id") and row.get("queue_id") != qid:
        problems.append(f"la fila es {row.get('queue_id')} y el DM dice {qid}")
    if str(row.get("status") or "") != "pending":
        problems.append(f"la fila está en {row.get('status') or '(vacío)'}, no en pending")
    if run_id not in str(row.get("text") or ""):
        problems.append("la fila no es la nota de esta corrida")
    return problems


def released_note_problems(heard: str, row: Mapping, api_text: str, run_id: str) -> List[str]:
    """The queued note left for the development server after the cut was removed."""
    problems = created_note_problems(api_text, row, run_id)
    qid = str(row.get("queue_id") or "")
    if qid and qid not in (heard or ""):
        problems.append(f"el DM de cola a nota no menciona {qid}")
    if "Nota" not in (heard or ""):
        problems.append("el DM no anuncia la nota creada desde la cola")
    return problems


def failed_note_problems(row: Mapping) -> List[str]:
    """Permanent OSM rejection recorded as ``failed`` with the third attempt."""
    problems = []
    if str(row.get("status") or "") != "failed":
        problems.append(f"la fila está en {row.get('status') or '(vacío)'}, no en failed")
    error = str(row.get("last_error") or "")
    if "(intento 3/3)" not in error:
        problems.append(f"last_error no tiene (intento 3/3): {error or '(vacío)'}")
    return problems


def commands_in_plan(plan: Iterable[Mapping]) -> List[str]:
    """Hashtags the plan sends, for the test that the sweep stays complete."""
    sent = []
    for step in plan:
        text = str(step.get("send") or "")
        if text.startswith("#"):
            sent.append(text.split()[0].lower())
    return sent
