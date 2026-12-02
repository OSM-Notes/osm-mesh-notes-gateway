#!/usr/bin/env python3
"""Bench: a T-Echo on USB against the gateway Pi and the OSM development server.

The laptop owns the T-Echo serial port. The Pi keeps the Heltec and the
gateway service. This is not part of CI. The procedure is spec section 16.

The app must not be connected to the T-Echo at the same time: Bluetooth and
this serial session cannot share the radio. The Pi user needs passwordless
sudo for iptables, ip6tables, sqlite3, tee, and systemctl.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from ipaddress import ip_address
from pathlib import Path

# Importing the gateway creates DATA_DIR. On a laptop that path is not the Pi's
# database, and it may not be writable. Point it at a throwaway directory first.
_data = Path(os.environ.get("DATA_DIR", "/var/lib/lora-osmnotes"))
if not _data.exists() or not os.access(str(_data), os.W_OK):
    os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="lora-osmnotes-bench-")

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import requests  # noqa: E402
from pubsub import pub  # noqa: E402

from gateway.config import LORA_REGION, POS_MAX  # noqa: E402
from gateway.field_usb import _MeshtasticSession, region_name, role_name  # noqa: E402
from gateway.mesh_bench import (  # noqa: E402
    CUT_HOSTS,
    DEV_NOTE_HOST,
    DEV_NOTES_API,
    PERMANENT_FAILURE_TIMEOUT,
    REPLY_QUIET_SECONDS,
    SILENCE_SECONDS,
    STUB_NOTES_URL,
    STUB_PORT,
    WORKER_DRAIN_TIMEOUT,
    created_note_problems,
    dev_note_id,
    env_with_assignment,
    environment_problems,
    failed_note_problems,
    flatten_text,
    floor_problems,
    iptables_clear_steps,
    iptables_cut_steps,
    join_dms,
    malla_online_plan,
    new_run_id,
    offline_note_text,
    parse_env_file,
    parse_getent_ahosts,
    preflight_problems,
    queued_note_problems,
    released_note_problems,
    remote_shell,
    reply_is_complete,
    retry_note_text,
    select_gateway,
    sixteen_bit_profile_problems,
    step_problems,
    trail_chord_m,
    window_trail_problem,
)
from gateway.mesh_channel import (  # noqa: E402
    FieldChannelError,
    channel_status,
    remove_field_channel,
    set_field_channel_precision,
)

BROADCAST_TO = 4294967295
STALE_MARGIN_SECONDS = 10


class Report:
    """Pass/fail lines for the operator. The process exits 1 when any fail."""

    def __init__(self):
        self.failures = []

    def ok(self, name):
        print(f"ok   {name}")

    def fail(self, name, detail):
        print(f"FAIL {name}: {detail}")
        self.failures.append(name)

    @property
    def good(self):
        return not self.failures


class Pi:
    """SSH to the gateway host. Commands are argv, not a shell string."""

    def __init__(self, target, db_path, env_path, service):
        self.target = target
        self.db_path = db_path
        self.env_path = env_path
        self.service = service

    def run(self, argv, input_bytes=None, timeout=60):
        command = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            self.target,
            remote_shell(argv),
        ]
        return subprocess.run(
            command,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
        )

    def sudo(self, argv, allow=(0,), timeout=60):
        result = self.run(["sudo", "-n", *argv], timeout=timeout)
        if result.returncode not in allow:
            detail = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
            raise RuntimeError(detail or f"sudo {' '.join(argv)} salió {result.returncode}")
        return result

    def read_env(self):
        result = self.sudo(["cat", self.env_path])
        return result.stdout.decode("utf-8", "replace")

    def write_env_text(self, text):
        """Replace the env file. The body is the only stdin, so tee cannot truncate it first."""
        result = self.run(["sudo", "-n", "tee", self.env_path], input_bytes=text.encode("utf-8"))
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError(detail or "no se pudo escribir el .env")

    def clock(self):
        result = self.run(["date", "+%s"])
        if result.returncode != 0:
            raise RuntimeError("no se pudo leer el reloj de la Pi")
        return float(result.stdout.decode().strip())

    def query(self, sql):
        result = self.sudo(
            ["sqlite3", "-cmd", ".timeout 3000", self.db_path, sql],
            timeout=30,
        )
        return result.stdout.decode("utf-8", "replace").strip()

    def note_row(self, run_id):
        _require_run_id(run_id)
        raw = self.query(
            "SELECT json_object("
            "'status', status, "
            "'queue_id', local_queue_id, "
            "'osm_note_url', ifnull(osm_note_url, ''), "
            "'approach_text', ifnull(approach_text, ''), "
            "'last_error', ifnull(last_error, ''), "
            "'text', text_normalized"
            f") FROM notes WHERE instr(text_normalized, '{run_id}') > 0 "
            "ORDER BY id DESC LIMIT 1"
        )
        if not raw:
            return {}
        return json.loads(raw)

    def position_row(self, node_id):
        _require_node_id(node_id)
        raw = self.query(
            "SELECT json_object("
            "'bits', precision_bits, "
            "'at', received_at"
            f") FROM position_cache WHERE node_id = '{node_id}'"
        )
        if not raw:
            return {}
        return json.loads(raw)

    def resolve_cut(self):
        ipv4 = []
        ipv6 = []
        for host in CUT_HOSTS:
            result = self.run(["getent", "ahosts", host])
            if result.returncode != 0:
                raise RuntimeError(f"la Pi no resolvió {host}")
            for address in parse_getent_ahosts(result.stdout.decode("utf-8", "replace")):
                bucket = ipv4 if ip_address(address).version == 4 else ipv6
                if address not in bucket:
                    bucket.append(address)
        return ipv4, ipv6

    def apply_steps(self, steps):
        for step in steps:
            self.sudo(step.argv, allow=step.allow)

    def cut(self):
        ipv4, ipv6 = self.resolve_cut()
        self.apply_steps(iptables_clear_steps())
        self.apply_steps(iptables_cut_steps(ipv4, ipv6))

    def clear_cut(self):
        for step in iptables_clear_steps():
            # 127: ip6tables is not installed. A missing chain is already allowed.
            self.sudo(step.argv, allow=step.allow + (127,))

    def restart(self, dashboard):
        self.sudo(["systemctl", "restart", self.service], timeout=40)
        deadline = time.monotonic() + 90
        last = "el tablero no volvió"
        while time.monotonic() < deadline:
            try:
                live(dashboard)
                return
            except Exception as exc:
                last = str(exc)
                time.sleep(2)
        raise RuntimeError(last)

    def start_stub(self):
        body = (
            "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
            "class Handler(BaseHTTPRequestHandler):\n"
            "    def do_POST(self):\n"
            '        body = b\'{"error":"bench permanent failure"}\'\n'
            "        self.send_response(400)\n"
            "        self.send_header('Content-Type', 'application/json')\n"
            "        self.send_header('Content-Length', str(len(body)))\n"
            "        self.end_headers()\n"
            "        self.wfile.write(body)\n"
            "    def log_message(self, fmt, *args):\n"
            "        return\n"
            f"HTTPServer(('127.0.0.1', {STUB_PORT}), Handler).serve_forever()\n"
        )
        result = self.run(["tee", "/tmp/osm_bench_stub.py"], input_bytes=body.encode("utf-8"))
        if result.returncode != 0:
            raise RuntimeError("no se pudo escribir el stub HTTP")
        launch = "nohup python3 /tmp/osm_bench_stub.py >/tmp/osm-bench-stub.log 2>&1 & sleep 0.5"
        result = self.run(["bash", "-lc", launch], timeout=20)
        if result.returncode != 0:
            raise RuntimeError("el stub HTTP no arrancó en la Pi")

    def stub_status(self):
        result = self.run(
            [
                "curl",
                "-s",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                "-X",
                "POST",
                STUB_NOTES_URL,
            ]
        )
        return result.stdout.decode().strip()

    def stop_stub(self):
        self.run(["pkill", "-f", "/tmp/osm_bench_stub.py"])


class BenchRadio:
    """T-Echo serial session. Direct messages from the gateway are collected."""

    def __init__(self, port, gateway_name):
        import meshtastic.serial_interface

        self.port = port
        self.gateway_name = gateway_name
        self._lock = threading.Lock()
        self._inbox = []
        self.iface = meshtastic.serial_interface.SerialInterface(devPath=port)
        try:
            info = self.iface.getMyNodeInfo() or {}
            user = info.get("user") or {}
            self.node_id = user.get("id") or ""
            self.my_num = self.iface.myInfo.my_node_num
            pub.subscribe(self._on_text, "meshtastic.receive.text")
            self.gateway = self._wait_gateway()
            number = self.gateway.get("num")
            if isinstance(number, bool) or not isinstance(number, int):
                raise RuntimeError("el puesto no tiene número de nodo")
            self.gateway_num = number
        except Exception:
            self.close()
            raise

    def close(self):
        try:
            pub.unsubscribe(self._on_text, "meshtastic.receive.text")
        except Exception:
            pass
        iface = getattr(self, "iface", None)
        if iface is not None:
            try:
                iface.close()
            except Exception:
                pass
            self.iface = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def facts(self):
        node = self.iface.getNode("^local")
        position = node.localConfig.position
        data = {
            "node_id": self.node_id,
            "role": role_name(node.localConfig.device.role),
            "region": region_name(node.localConfig.lora.region),
            "broadcast_secs": int(position.position_broadcast_secs),
            "smart": bool(position.position_broadcast_smart_enabled),
            "smart_interval": int(position.broadcast_smart_minimum_interval_secs),
        }
        data.update(channel_status(getattr(node, "channels", None)))
        return data

    def fix(self):
        """Current GNSS fix, or None when the radio has nothing usable."""
        info = self.iface.getMyNodeInfo() or {}
        position = info.get("position") or {}
        lat = position.get("latitude")
        lon = position.get("longitude")
        if lat is None and position.get("latitudeI") is not None:
            lat = position.get("latitudeI") / 1e7
            lon = position.get("longitudeI") / 1e7
        if isinstance(lat, bool) or isinstance(lon, bool):
            return None
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            return None
        if lat == 0 and lon == 0:
            return None
        return float(lat), float(lon)

    def send(self, text):
        self.iface.sendText(
            text,
            destinationId=self.gateway_num,
            wantAck=True,
            channelIndex=0,
        )

    def send_fix(self, lat, lon):
        """Broadcast the current fix on channel 0 so the gateway hears that slot."""
        self.iface.sendPosition(latitude=lat, longitude=lon, channelIndex=0)

    def wait_reply(self, timeout):
        cursor = len(self._inbox)
        started = time.monotonic()
        while time.monotonic() - started < timeout:
            messages = self._since(cursor)
            if messages:
                quiet = time.monotonic() - messages[-1][0]
                texts = [text for _when, text in messages]
                if reply_is_complete(texts, quiet, REPLY_QUIET_SECONDS):
                    return texts
            time.sleep(0.2)
        return [text for _when, text in self._since(cursor)]

    def wait_silence(self, timeout=SILENCE_SECONDS):
        cursor = len(self._inbox)
        time.sleep(timeout)
        return [text for _when, text in self._since(cursor)]

    def _wait_gateway(self):
        deadline = time.monotonic() + 20
        last = "el T-Echo no entregó la lista de nodos"
        while time.monotonic() < deadline:
            try:
                return select_gateway(self._node_rows(), self.gateway_name)
            except LookupError as exc:
                last = str(exc)
                time.sleep(1)
        raise RuntimeError(last)

    def _node_rows(self):
        rows = []
        for node in (self.iface.nodes or {}).values():
            user = node.get("user") or {}
            rows.append(
                {
                    "id": user.get("id") or "",
                    "long_name": user.get("longName") or "",
                    "num": node.get("num"),
                }
            )
        return rows

    def _on_text(self, packet, interface=None):
        if interface is not None and interface is not self.iface:
            return
        if packet.get("from") != getattr(self, "gateway_num", None):
            return
        if packet.get("to") in (BROADCAST_TO, 0):
            return
        text = (packet.get("decoded") or {}).get("text")
        if not isinstance(text, str) or "Puesto de notas OSM activo" in text:
            return
        with self._lock:
            self._inbox.append((time.monotonic(), text))

    def _since(self, cursor):
        with self._lock:
            return list(self._inbox[cursor:])


def live(dashboard):
    response = requests.get(dashboard.rstrip("/") + "/api/live", timeout=5)
    response.raise_for_status()
    return response.json()


def dev_note_text(note_id):
    response = requests.get(
        f"https://{DEV_NOTE_HOST}/api/0.6/notes/{note_id}.json",
        timeout=20,
    )
    response.raise_for_status()
    return flatten_text(response.json())


def trail_for(payload, node_id):
    for trail in payload.get("trails") or []:
        if str(trail.get("node_id") or "").casefold() == node_id.casefold():
            return list(trail.get("points") or [])
    return []


def trail_age(points, now):
    times = []
    for point in points:
        heard = point.get("received_at")
        if isinstance(heard, (int, float)) and not isinstance(heard, bool):
            times.append(float(heard))
    if not times:
        return None
    return max(0.0, now - max(times))


def _require_run_id(run_id):
    if not __import__("re").fullmatch(r"b[0-9]{10}[a-f0-9]{4}", run_id or ""):
        raise ValueError(run_id)


def _require_node_id(node_id):
    if not __import__("re").fullmatch(r"![0-9a-fA-F]{8}", node_id or ""):
        raise ValueError(node_id)


def _dashboard(args):
    if args.dashboard:
        return args.dashboard.rstrip("/")
    host = args.pi.rsplit("@", 1)[-1]
    return f"http://{host}:8080"


def _pi(args):
    return Pi(args.pi, args.db, args.env_file, args.service)


def _need_link(args):
    if not args.port or not args.pi:
        raise SystemExit(
            "Hace falta --port (T-Echo USB) y --pi (usuario@raspberry). "
            "También valen MESH_BENCH_PORT y MESH_BENCH_PI."
        )


def _gateway_env(pi):
    values = parse_env_file(pi.read_env())
    region = (values.get("LORA_REGION") or LORA_REGION).strip()
    dry = (values.get("DRY_RUN") or "false").strip().lower() == "true"
    return values, region, dry


def commit_and_reread(port, mutate):
    """Write a channel change, wait for the firmware reboot, and read it back."""
    session = _MeshtasticSession(port)
    try:
        session.read()
        mutate(session.node)
        uptime = session._last_uptime
    except Exception:
        session.close()
        raise
    session.close()
    try:
        return session._read_after_reboot(uptime)
    finally:
        session.close()


def restore_profile(port, report):
    print("Restaurando el perfil de campo del T-Echo…")
    session = _MeshtasticSession(port)
    try:
        session.read()
        facts = session.apply_field_profile()
    except Exception as exc:
        report.fail("restaurar perfil", str(exc))
        return None
    finally:
        session.close()
    if facts.get("broadcast_secs") != 60 or facts.get("smart_interval") != 15:
        report.fail(
            "restaurar perfil",
            f"quedó en {facts.get('broadcast_secs')} s / {facts.get('smart_interval')} s",
        )
        return None
    if not facts.get("field_channel_present") or facts.get("field_channel_precision") != 32:
        report.fail("restaurar perfil", "osmnotes no quedó con precisión 32")
        return None
    report.ok("perfil de campo restaurado")
    return facts


def wait_position(pi, node_id, previous_at, timeout, label):
    """Block until SQLite shows a newer fix for this node."""
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = pi.position_row(node_id)
        heard = last.get("at")
        if isinstance(heard, (int, float)) and (previous_at is None or heard > previous_at + 0.5):
            return last
        time.sleep(2)
    raise RuntimeError(
        f"{label}: el puesto no registró una posición nueva "
        f"(último received_at={last.get('at')})"
    )


def _blank_environment(*, gnss, iptables, stub):
    return {
        "ssh": False,
        "sudo": False,
        "service_active": False,
        "dashboard": False,
        "sqlite": False,
        "dev_api": False,
        "internet_ok": False,
        "gateway_channel": "",
        "gateway_seen": False,
        "gnss": False,
        "radio_error": "",
        "api_url": "",
        "dry_run": True,
        "iptables": False,
        "cut_dns": False,
        "python3": False,
        "curl": False,
        "stub_port_free": False,
        "needs_gnss": gnss,
        "needs_iptables": iptables,
        "needs_stub": stub,
    }


def _dev_api_reachable():
    try:
        response = requests.get(DEV_NOTES_API, timeout=8)
    except requests.RequestException:
        return False
    return response.status_code < 500


def survey(args, *, gnss=False, iptables=False, stub=False, profile=False):
    """Read the bench hosts. ``profile`` also returns the radio facts for preflight.

    The second item is None when ``profile`` is false, or when the T-Echo did
    not stay open long enough to read its configuration.
    """
    _need_link(args)
    pi = _pi(args)
    dashboard = _dashboard(args)
    observed = _blank_environment(gnss=gnss, iptables=iptables, stub=stub)
    profile_observed = None
    region = LORA_REGION
    ssh = pi.run(["true"], timeout=15)
    observed["ssh"] = ssh.returncode == 0
    if observed["ssh"]:
        sudo = pi.run(["sudo", "-n", "true"], timeout=20)
        observed["sudo"] = sudo.returncode == 0
    if observed["sudo"]:
        try:
            values, region, dry = _gateway_env(pi)
            observed["api_url"] = values.get("OSM_API_URL") or ""
            observed["dry_run"] = dry
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            observed["api_url"] = ""
        service = pi.run(["sudo", "-n", "systemctl", "is-active", args.service], timeout=20)
        observed["service_active"] = service.returncode == 0 and service.stdout.strip() == b"active"
        try:
            pi.query("SELECT 1 FROM notes LIMIT 1")
            observed["sqlite"] = True
        except (RuntimeError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            observed["sqlite"] = False
        if iptables:
            listed = pi.run(["sudo", "-n", "iptables", "-L", "OUTPUT", "-n"], timeout=20)
            observed["iptables"] = listed.returncode == 0
            try:
                ipv4, ipv6 = pi.resolve_cut()
                observed["cut_dns"] = bool(ipv4 or ipv6)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                observed["cut_dns"] = False
        if stub:
            observed["python3"] = (
                pi.run(["python3", "-c", "import http.server"], timeout=20).returncode == 0
            )
            observed["curl"] = pi.run(["curl", "--version"], timeout=20).returncode == 0
            if observed["python3"]:
                probe = (
                    "import socket;"
                    "s=socket.socket();"
                    "s.settimeout(0.3);"
                    f"r=s.connect_ex(('127.0.0.1',{STUB_PORT}));"
                    "raise SystemExit(0 if r else 1)"
                )
                observed["stub_port_free"] = (
                    pi.run(["python3", "-c", probe], timeout=20).returncode == 0
                )
    try:
        payload = live(dashboard)
    except (requests.RequestException, OSError, ValueError):
        payload = None
    if isinstance(payload, dict):
        observed["dashboard"] = True
        observed["internet_ok"] = bool(payload.get("internet_ok"))
        observed["gateway_channel"] = payload.get("gateway_channel") or ""
    observed["dev_api"] = _dev_api_reachable()
    try:
        with BenchRadio(args.port, args.gateway) as radio:
            _require_node_id(radio.node_id)
            observed["gateway_seen"] = True
            observed["gnss"] = radio.fix() is not None
            if profile and payload is not None and observed["sudo"]:
                now = pi.clock()
                position = pi.position_row(radio.node_id)
                profile_observed = dict(radio.facts())
                profile_observed.update(
                    {
                        "api_url": observed["api_url"],
                        "dry_run": observed["dry_run"],
                        "gateway_seen": True,
                        "gateway_channel": observed["gateway_channel"],
                        "internet_ok": observed["internet_ok"],
                        "gps_age_s": trail_age(trail_for(payload, radio.node_id), now),
                        "precision_bits": position.get("bits"),
                    }
                )
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        observed["radio_error"] = str(exc)
        observed["gateway_seen"] = False
    return observed, profile_observed, region


def _report_lines(report, label, problems):
    if problems:
        for problem in problems:
            report.fail(label, problem)
        return False
    report.ok(label)
    return True


def ensure_environment(args, report, *, gnss=False, iptables=False, stub=False):
    """Stop before any write when the hosts are not ready for this command."""
    print("Revisando el entorno…")
    observed, _profile, _region = survey(
        args, gnss=gnss, iptables=iptables, stub=stub, profile=False
    )
    return _report_lines(report, "entorno", environment_problems(observed))


def cmd_preflight(args, report=None, *, iptables=False, stub=False):
    _need_link(args)
    report = report or Report()
    print("Revisando el entorno…")
    observed, profile, region = survey(args, iptables=iptables, stub=stub, profile=True)
    if not _report_lines(report, "entorno", environment_problems(observed)):
        return report
    if profile is None:
        report.fail("preflight", "no se pudo leer el perfil del T-Echo")
        return report
    _report_lines(report, "preflight", preflight_problems(profile, region))
    return report


def _check_created(step, heard, pi, run_id):
    problems = []
    note_id = dev_note_id(heard)
    if note_id is None:
        problems.append("el DM no trae la URL del servidor de desarrollo")
        return problems
    api_text = dev_note_text(note_id)
    row = pi.note_row(run_id)
    if str(note_id) not in str(row.get("osm_note_url") or ""):
        problems.append("la fila de SQLite no es la nota del DM")
    problems.extend(
        created_note_problems(
            api_text,
            row,
            run_id,
            alias=step.get("alias") or "",
            expanded=step.get("expanded") or "",
        )
    )
    return problems


def cmd_malla(args):
    _need_link(args)
    report = cmd_preflight(args, iptables=True)
    if not report.good:
        return report
    pi = _pi(args)
    dashboard = _dashboard(args)
    run_id = new_run_id()
    print(f"Corrida {run_id}. Las notas van al servidor de desarrollo.")
    cut = False
    with BenchRadio(args.port, args.gateway) as radio:
        plan = malla_online_plan(run_id, radio.node_id)
        for step in plan:
            print(f"… {step['name']}")
            radio.send(step["send"])
            if step.get("expect") == "silence":
                heard = radio.wait_silence()
                if heard:
                    report.fail(step["name"], "llegó un DM: " + join_dms(heard)[:180])
                else:
                    report.ok(step["name"])
                continue
            texts = radio.wait_reply(step.get("timeout") or 40)
            heard = join_dms(texts)
            problems = step_problems(step, heard)
            if step.get("check") == "created" and not problems:
                problems.extend(_check_created(step, heard, pi, run_id))
            if problems:
                report.fail(step["name"], "; ".join(problems))
                print(heard[:500])
            else:
                report.ok(step["name"])
        payload = live(dashboard)
        trail_problem = window_trail_problem(trail_for(payload, radio.node_id))
        if trail_problem:
            report.fail("trazo en la ventana", trail_problem)
        else:
            chord_points = trail_for(payload, radio.node_id)
            report.ok(f"trazo en la ventana (cuerda {trail_chord_m(chord_points):.0f} m)")
        try:
            print("… cortando la salida de la Pi hacia OSM")
            cut = True
            pi.cut()
            radio.send("#osmstatus")
            heard = join_dms(radio.wait_reply(40))
            if "Internet: ❌ NO" in heard:
                report.ok("estado sin internet")
            else:
                report.fail("estado sin internet", heard[:300] or "no llegó el DM")
            print("… nota con la red cortada")
            radio.send(offline_note_text(run_id))
            heard = join_dms(radio.wait_reply(40))
            row = pi.note_row(run_id)
            problems = queued_note_problems(heard, row, run_id)
            if problems:
                report.fail("nota en cola", "; ".join(problems))
            else:
                report.ok(f"nota en cola {row.get('queue_id')}")
            print("… restaurando la salida")
            pi.clear_cut()
            cut = False
            print(f"… esperando el worker (hasta {WORKER_DRAIN_TIMEOUT} s)")
            deadline = time.monotonic() + WORKER_DRAIN_TIMEOUT
            row = {}
            while time.monotonic() < deadline:
                row = pi.note_row(run_id)
                if row.get("status") == "sent":
                    break
                time.sleep(3)
            release = join_dms(radio.wait_reply(40))
            api_text = ""
            note_id = dev_note_id(release) or dev_note_id(str(row.get("osm_note_url") or ""))
            if note_id is not None:
                api_text = dev_note_text(note_id)
            problems = released_note_problems(release, row, api_text, run_id)
            if problems:
                report.fail("salida de la cola", "; ".join(problems))
            else:
                report.ok("salida de la cola")
        finally:
            if cut:
                print("Quitando el corte de red…")
                try:
                    pi.clear_cut()
                except Exception as exc:
                    report.fail("quitar corte", str(exc))
    return report


def _expect(report, radio, name, send, needles, timeout=50):
    print(f"… {name}")
    radio.send(send)
    heard = join_dms(radio.wait_reply(timeout))
    missing = [needle for needle in needles if needle not in heard]
    if missing:
        report.fail(name, f"falta {missing!r}. Llegó: {heard[:300]}")
    else:
        report.ok(name)
    return heard


def cmd_perfil(args):
    _need_link(args)
    report = Report()
    if not ensure_environment(args, report, gnss=True):
        return report
    pi = _pi(args)
    run_id = new_run_id()
    print(
        f"Perfil mal configurado, corrida {run_id}. "
        "Reinicia el T-Echo varias veces y espera más de 2 min en el caso sin canal."
    )
    mutated = False
    try:
        print("… dejando el perfil de campo antes de romperlo")
        restored = restore_profile(args.port, report)
        if restored is None:
            return report
        checked = cmd_preflight(args, report)
        if not checked.good:
            return report
        mutated = True
        print("… quitando osmnotes para que la posición salga por el canal principal")
        facts = commit_and_reread(args.port, remove_field_channel)
        gaps = floor_problems(facts.get("broadcast_secs"), facts.get("smart_interval"))
        if gaps:
            for gap in gaps:
                report.fail("intervalos sin canal", gap)
        else:
            report.ok("intervalos 3600 s / 300 s")
        with BenchRadio(args.port, args.gateway) as radio:
            fix = radio.fix()
            if fix is None:
                report.fail("posición en canal 0", "el T-Echo no tiene un fix GNSS")
            else:
                previous = pi.position_row(radio.node_id).get("at")
                radio.send_fix(*fix)
                try:
                    heard_row = wait_position(
                        pi, radio.node_id, previous, 40, "posición en canal 0"
                    )
                except RuntimeError as exc:
                    report.fail("posición en canal 0", str(exc))
                else:
                    report.ok("el puesto oyó la posición inyectada")
                    print("… esperando a que esa posición pase de 2 min")
                    deadline = time.monotonic() + POS_MAX + 40
                    stale = False
                    fresh_again = False
                    while time.monotonic() < deadline:
                        current = pi.position_row(radio.node_id)
                        heard_at = current.get("at")
                        if isinstance(heard_at, (int, float)) and heard_at > heard_row["at"] + 0.5:
                            report.fail(
                                "gps viejo",
                                "llegó otra posición; el intervalo no se quedó en el piso",
                            )
                            fresh_again = True
                            break
                        if pi.clock() - heard_row["at"] >= POS_MAX + STALE_MARGIN_SECONDS:
                            stale = True
                            break
                        time.sleep(5)
                    if fresh_again:
                        pass
                    elif not stale:
                        report.fail("gps viejo", "la posición no llegó a superar los 2 min")
                    else:
                        _expect(
                            report,
                            radio,
                            "rechazo sin canal",
                            f"#osmnote banco {run_id} sin canal",
                            ["osmnotes", "muy vieja"],
                            timeout=50,
                        )
                        previous = pi.position_row(radio.node_id).get("at")
                        radio.send_fix(*fix)
                        try:
                            wait_position(pi, radio.node_id, previous, 40, "segunda posición")
                        except RuntimeError as exc:
                            report.fail("aviso de intervalo", str(exc))
                        else:
                            _expect(
                                report,
                                radio,
                                "aviso de intervalo",
                                "#osmcount",
                                ["canal público"],
                                timeout=40,
                            )
        print("… volviendo a osmnotes para el caso de 16 bits")
        if restore_profile(args.port, report) is None:
            return report
        print("… precisión 16 en osmnotes")
        facts = commit_and_reread(args.port, lambda node: set_field_channel_precision(node, 16))
        gaps = sixteen_bit_profile_problems(facts)
        if gaps:
            for gap in gaps:
                report.fail("precisión 16", gap)
            return report
        report.ok("precisión 16 y los intervalos siguen en 60 s / 15 s")
        with BenchRadio(args.port, args.gateway) as radio:
            previous = pi.position_row(radio.node_id).get("at")
            print("… esperando un fix a 16 bits (hasta 90 s)")
            try:
                row = wait_position(pi, radio.node_id, previous, 90, "fix de 16 bits")
            except RuntimeError as exc:
                report.fail("fix de 16 bits", str(exc))
            else:
                if row.get("bits") != 16:
                    report.fail("fix de 16 bits", f"precision_bits quedó en {row.get('bits')}")
                else:
                    report.ok("el puesto oyó precision_bits 16")
                    _expect(
                        report,
                        radio,
                        "rechazo 16 bits",
                        f"#osmnote banco {run_id} bits",
                        ["16 bits"],
                        timeout=50,
                    )
    finally:
        if mutated:
            restore_profile(args.port, report)
    return report


def cmd_reintento(args):
    _need_link(args)
    report = cmd_preflight(args, stub=True)
    if not report.good:
        return report
    pi = _pi(args)
    dashboard = _dashboard(args)
    values, _region, _dry = _gateway_env(pi)
    original = values.get("OSM_API_URL") or ""
    run_id = new_run_id()
    print(f"Reintento, corrida {run_id}. El puesto apuntará un rato a un HTTP 400 local.")
    changed = False
    stub = False
    try:
        pi.start_stub()
        stub = True
        if pi.stub_status() != "400":
            report.fail("stub", f"el POST local no devolvió 400 ({pi.stub_status()})")
            return report
        report.ok("stub HTTP 400")
        pi.write_env_text(env_with_assignment(pi.read_env(), "OSM_API_URL", STUB_NOTES_URL))
        changed = True
        pi.restart(dashboard)
        with BenchRadio(args.port, args.gateway) as radio:
            radio.send(retry_note_text(run_id))
            join_dms(radio.wait_reply(40))
            print(f"… esperando el fallo definitivo (hasta {PERMANENT_FAILURE_TIMEOUT} s)")
            deadline = time.monotonic() + PERMANENT_FAILURE_TIMEOUT
            row = {}
            while time.monotonic() < deadline:
                row = pi.note_row(run_id)
                if row.get("status") == "failed":
                    break
                time.sleep(5)
            problems = failed_note_problems(row)
            if problems:
                report.fail("nota fallida", "; ".join(problems))
            else:
                report.ok("nota fallida (intento 3/3)")
            heard = join_dms(radio.wait_reply(45))
            if "múltiples intentos" in heard:
                report.ok("DM de reintentos agotados")
            else:
                report.fail("DM de reintentos agotados", heard[:300] or "no llegó el DM")
            _expect(report, radio, "osmretry", "#osmretry", ["Reintento pedido"])
        pi.write_env_text(env_with_assignment(pi.read_env(), "OSM_API_URL", original))
        changed = False
        pi.restart(dashboard)
        print(f"… esperando el envío al servidor de desarrollo (hasta {WORKER_DRAIN_TIMEOUT} s)")
        deadline = time.monotonic() + WORKER_DRAIN_TIMEOUT
        row = {}
        while time.monotonic() < deadline:
            row = pi.note_row(run_id)
            if row.get("status") == "sent" and DEV_NOTE_HOST in str(row.get("osm_note_url") or ""):
                break
            time.sleep(3)
        api_text = ""
        note_id = dev_note_id(str(row.get("osm_note_url") or ""))
        if note_id is not None:
            api_text = dev_note_text(note_id)
        problems = created_note_problems(api_text, row, run_id)
        if problems:
            report.fail("nota tras reintento", "; ".join(problems))
        else:
            report.ok("nota tras reintento")
    finally:
        if changed:
            print("Devolviendo OSM_API_URL…")
            try:
                pi.write_env_text(env_with_assignment(pi.read_env(), "OSM_API_URL", original))
                pi.restart(dashboard)
            except Exception as exc:
                report.fail("restaurar API", str(exc))
        if stub:
            pi.stop_stub()
    return report


def _parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", default=os.environ.get("MESH_BENCH_PORT", ""))
    common.add_argument("--pi", default=os.environ.get("MESH_BENCH_PI", ""))
    common.add_argument("--dashboard", default=os.environ.get("MESH_BENCH_DASHBOARD", ""))
    common.add_argument("--gateway", default=os.environ.get("MESH_BENCH_GATEWAY", ""))
    common.add_argument(
        "--db",
        default=os.environ.get("MESH_BENCH_DB", "/var/lib/lora-osmnotes/gateway.db"),
    )
    common.add_argument(
        "--env-file",
        default=os.environ.get("MESH_BENCH_ENV", "/var/lib/lora-osmnotes/.env"),
    )
    common.add_argument(
        "--service",
        default=os.environ.get("MESH_BENCH_SERVICE", "lora-osmnotes"),
    )
    parser = argparse.ArgumentParser(
        description=(
            "Banco de integración: T-Echo por USB, Raspberry Pi con Heltec, "
            "notas en el servidor de desarrollo de OSM."
        )
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "preflight", parents=[common], help="Revisa canal, intervalos, API y rastro"
    )
    commands.add_parser(
        "malla",
        parents=[common],
        help="Comandos #osm, notas de desarrollo, corte de red y salida de la cola",
    )
    commands.add_parser(
        "perfil",
        parents=[common],
        help="Sin canal osmnotes, intervalos del firmware y precisión de 16 bits",
    )
    commands.add_parser(
        "reintento",
        parents=[common],
        help="Fallo HTTP 400, nota failed, #osmretry y envío al servidor de desarrollo",
    )
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    commands = {
        "preflight": cmd_preflight,
        "malla": cmd_malla,
        "perfil": cmd_perfil,
        "reintento": cmd_reintento,
    }
    try:
        report = commands[args.command](args)
    except (
        RuntimeError,
        requests.RequestException,
        OSError,
        ValueError,
        subprocess.TimeoutExpired,
        FieldChannelError,
    ) as exc:
        print(f"FAIL {args.command}: {exc}")
        return 1
    if isinstance(report, Report) and not report.good:
        print(f"{len(report.failures)} fallo(s)")
        return 1
    print("Listo.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
