"""Bench decisions that do not need a radio or a Pi."""

from datetime import datetime, timezone

import pytest

from gateway.config import TRAVEL_MIN_METERS
from gateway.mesh_bench import (
    DEV_NOTES_API,
    IPTABLES_CHAIN,
    commands_in_plan,
    created_note_problems,
    dry_run_problem,
    env_with_assignment,
    environment_problems,
    failed_note_problems,
    floor_problems,
    iptables_clear_steps,
    iptables_cut_steps,
    join_dms,
    malla_online_plan,
    new_run_id,
    nft_cut_script,
    note_command,
    parse_env_file,
    parse_getent_ahosts,
    practice_api_problem,
    preflight_problems,
    public_channel_text,
    queued_note_problems,
    released_note_problems,
    remote_shell,
    reply_is_complete,
    select_gateway,
    sixteen_bit_profile_problems,
    step_problems,
    trail_chord_m,
    window_trail_problem,
)

RUN = "b1201223301ab12"
NODE = "!aabbccdd"


def _ready(**overrides):
    observed = {
        "api_url": DEV_NOTES_API,
        "dry_run": False,
        "region": "ANZ",
        "role": "CLIENT",
        "broadcast_secs": 60,
        "smart_interval": 15,
        "smart": True,
        "field_channel_present": True,
        "field_channel_psk_ok": True,
        "field_channel_precision": 32,
        "primary_position_precision": 0,
        "gateway_seen": True,
        "gateway_channel": "",
        "internet_ok": True,
        "gps_age_s": 10,
        "precision_bits": 32,
    }
    observed.update(overrides)
    return observed


def test_note_command_skips_the_word_boundary_probe():
    assert note_command("#osmnote")
    assert note_command("#osmnote banco")
    assert note_command("#osm-note banco x")
    assert not note_command("#osmnotetest")
    assert not note_command("#osmhelp")


def test_public_channel_text_reads_a_default_key_dm():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    from gateway.mesh_channel import PUBLIC_PSK_LONG

    text = "ℹ️ Gateway activo"
    payload = text.encode("utf-8")
    body = b"\x08\x01\x12" + bytes([len(payload)]) + payload
    nonce = (7).to_bytes(8, "little") + (99).to_bytes(4, "little") + b"\x00\x00\x00\x00"
    encryptor = Cipher(algorithms.AES(PUBLIC_PSK_LONG), modes.CTR(nonce)).encryptor()
    encrypted = encryptor.update(body) + encryptor.finalize()
    assert public_channel_text(7, 99, encrypted) == text
    assert public_channel_text(7, 99, b"\x00" * 16) is None


def test_nft_cut_script_rejects_those_addresses():
    script = nft_cut_script(["1.2.3.4"], ["2001:db8::1"])
    assert "table ip osm_bench" in script
    assert "ip daddr 1.2.3.4 reject" in script
    assert "table ip6 osm_bench" in script
    assert "ip6 daddr 2001:db8::1 reject" in script
    with pytest.raises(ValueError):
        nft_cut_script(["www.openstreetmap.org"])


def test_remote_shell_keeps_sql_as_one_argument():
    sql = "SELECT 1 FROM notes LIMIT 1"
    command = remote_shell(["sqlite3", "-cmd", ".timeout 3000", "/var/lib/db", sql])
    assert "'SELECT 1 FROM notes LIMIT 1'" in command
    assert "'.timeout 3000'" in command


def test_practice_api_rejects_the_live_server():
    assert practice_api_problem(DEV_NOTES_API) is None
    problem = practice_api_problem("https://api.openstreetmap.org/api/0.6/notes.json")
    assert "desarrollo" in problem
    assert dry_run_problem(False) is None
    assert dry_run_problem(True)


def test_run_id_is_safe_to_embed_and_unique_per_token():
    moment = datetime(2026, 12, 1, 22, 33, 1, tzinfo=timezone.utc)
    assert new_run_id(moment, "ab12") == RUN
    with pytest.raises(ValueError):
        new_run_id(moment, "nope")


def test_env_rewrite_replaces_only_the_named_key():
    text = "DRY_RUN=false\nOSM_API_URL=https://api.openstreetmap.org/api/0.6/notes.json\n"
    rewritten = env_with_assignment(text, "OSM_API_URL", "http://127.0.0.1:8765/api/0.6/notes.json")
    parsed = parse_env_file(rewritten)
    assert parsed["DRY_RUN"] == "false"
    assert parsed["OSM_API_URL"] == "http://127.0.0.1:8765/api/0.6/notes.json"
    assert parse_env_file('OSM_OAUTH_TOKEN="secret"\n')["OSM_OAUTH_TOKEN"] == "secret"


def test_multipart_reply_waits_until_every_part_is_quiet():
    parts = ["[2/2]\nfinal", "[1/2]\ninicio"]
    assert "inicio" in join_dms(parts)
    assert join_dms(parts).index("inicio") < join_dms(parts).index("final")
    assert reply_is_complete(parts[:1], quiet_elapsed=6) is False
    assert reply_is_complete(parts, quiet_elapsed=6) is True
    assert reply_is_complete(["un solo DM"], quiet_elapsed=6) is True
    assert reply_is_complete(["un solo DM"], quiet_elapsed=1) is False


def test_window_trail_allows_gnss_noise_and_rejects_a_walk():
    still = [{"lat": 4.6, "lon": -74.1}, {"lat": 4.60001, "lon": -74.10001}]
    assert trail_chord_m(still) < TRAVEL_MIN_METERS
    assert window_trail_problem(still) is None
    assert (
        window_trail_problem(
            [
                {"lat": 4.6, "lon": -74.1, "received_at": 10},
                {"lat": 4.7, "lon": -74.2, "received_at": 20},
            ],
            since=100,
        )
        is None
    )
    assert window_trail_problem([{"lat": 4.6, "lon": -74.1}]) is None
    walked = [{"lat": 4.6, "lon": -74.1}, {"lat": 4.601, "lon": -74.1}]
    assert window_trail_problem(walked)


def test_preflight_passes_a_ready_bench_and_names_each_gap():
    assert preflight_problems(_ready(), "ANZ") == []
    problems = preflight_problems(
        _ready(
            api_url="https://api.openstreetmap.org/api/0.6/notes.json",
            dry_run=True,
            broadcast_secs=3600,
            smart_interval=300,
            field_channel_present=False,
            gps_age_s=None,
            precision_bits=16,
            gateway_channel="Falta el canal",
            internet_ok=False,
        ),
        "ANZ",
    )
    joined = "\n".join(problems)
    assert "desarrollo" in joined
    assert "DRY_RUN" in joined
    assert "3600" in joined
    assert "osmnotes" in joined
    assert "16 bits" in joined
    assert "Internet" in joined


def _hosts(**overrides):
    observed = {
        "ssh": True,
        "sudo": True,
        "service_active": True,
        "dashboard": True,
        "sqlite": True,
        "dev_api": True,
        "internet_ok": True,
        "gateway_channel": "",
        "gateway_seen": True,
        "gnss": True,
        "radio_error": "",
        "api_url": DEV_NOTES_API,
        "dry_run": False,
        "iptables": True,
        "cut_dns": True,
        "python3": True,
        "curl": True,
        "stub_port_free": True,
        "needs_gnss": False,
        "needs_iptables": False,
        "needs_stub": False,
    }
    observed.update(overrides)
    return observed


def test_environment_stops_on_ssh_and_names_the_tool_each_command_needs():
    assert environment_problems(_hosts()) == []
    ssh = environment_problems(_hosts(ssh=False, sudo=False, radio_error="puerto ocupado"))
    assert len(ssh) == 2
    assert "SSH" in ssh[0]
    assert "puerto ocupado" in ssh[1]
    malla = "\n".join(
        environment_problems(_hosts(needs_iptables=True, iptables=False, nft=False, cut_dns=False))
    )
    assert "iptables" in malla
    assert "nft" in malla
    assert "resolvió" in malla
    assert environment_problems(_hosts(needs_iptables=True, iptables=False, nft=True)) == []
    perfil = environment_problems(_hosts(needs_gnss=True, gnss=False))
    assert any("fix GNSS" in line for line in perfil)
    assert environment_problems(_hosts(needs_gnss=True, gnss=False, radio_error="no abre")) == [
        "T-Echo: no abre"
    ]
    retry = "\n".join(
        environment_problems(
            _hosts(needs_stub=True, python3=False, curl=False, stub_port_free=False)
        )
    )
    assert "python3" in retry
    assert "curl" in retry
    assert "8765" not in retry


def test_profile_readbacks():
    assert floor_problems(3600, 300) == []
    assert floor_problems(60, 15)
    assert (
        sixteen_bit_profile_problems(
            {
                "field_channel_present": True,
                "field_channel_precision": 16,
                "broadcast_secs": 60,
                "smart_interval": 15,
            }
        )
        == []
    )
    assert sixteen_bit_profile_problems(
        {
            "field_channel_present": True,
            "field_channel_precision": 16,
            "broadcast_secs": 3600,
            "smart_interval": 300,
        }
    )


def test_cut_uses_addresses_and_clear_tolerates_a_missing_chain():
    steps = iptables_cut_steps(["1.2.3.4"], ["2001:db8::1"])
    assert steps[0].argv == ["iptables", "-N", IPTABLES_CHAIN]
    assert ["iptables", "-A", IPTABLES_CHAIN, "-d", "1.2.3.4", "-j", "REJECT"] in [
        step.argv for step in steps
    ]
    assert ["ip6tables", "-I", "OUTPUT", "1", "-j", IPTABLES_CHAIN] in [step.argv for step in steps]
    with pytest.raises(ValueError):
        iptables_cut_steps(["www.openstreetmap.org"])
    clearing = iptables_clear_steps()
    assert all(0 in step.allow and 1 in step.allow for step in clearing)
    assert parse_getent_ahosts("1.2.3.4 STREAM example\n1.2.3.4 DGRAM\n2001:db8::1 STREAM\n") == [
        "1.2.3.4",
        "2001:db8::1",
    ]


def test_gateway_selection_is_exact():
    nodes = [
        {"id": "!aabbccdd", "long_name": "osm-notes-bot", "num": 1},
        {"id": "!00112233", "long_name": "otro", "num": 2},
    ]
    assert select_gateway(nodes)["num"] == 1
    assert select_gateway(nodes, "!00112233")["long_name"] == "otro"
    with pytest.raises(LookupError):
        select_gateway(nodes, "nadie")
    with pytest.raises(LookupError):
        select_gateway(
            [
                {"id": "!1", "long_name": "osm-notes-bot", "num": 1},
                {"id": "!2", "long_name": "osm-notes-bot", "num": 2},
            ]
        )


def test_online_plan_covers_the_commands_and_skips_forget():
    plan = malla_online_plan(RUN, NODE)
    sent = commands_in_plan(plan)
    for command in (
        "#osmhelp",
        "#osmmorehelp",
        "#osmstatus",
        "#osmnodes",
        "#osmlang",
        "#osmuser",
        "#osmnote",
        "#osmcount",
        "#osmqueue",
        "#osmlist",
        "#osm-note",
    ):
        assert command in sent
    assert "#osmforget" not in sent
    assert "#osmretry" not in sent
    note = next(step for step in plan if step["name"] == "nota con equipo")
    duplicate = next(step for step in plan if step["name"] == "duplicado")
    assert note["send"] == duplicate["send"]
    assert plan[plan.index(note) + 1] is duplicate
    shortcut = next(step for step in plan if step["name"] == "atajo derrumbe")
    assert shortcut["send"].split()[1] == "derrumbe"
    assert all(RUN in step["send"] for step in plan if step.get("check") == "created")
    silence = [step for step in plan if step.get("expect") == "silence"]
    assert [step["send"] for step in silence] == [f"hola {RUN}", "#osmnotetest"]


def test_created_queued_and_failed_notes():
    row = {
        "status": "sent",
        "osm_note_url": "https://master.apis.dev.openstreetmap.org/note/77",
        "approach_text": "",
        "text": f"banco {RUN} nota",
        "queue_id": "Q-0007",
    }
    api = f"banco {RUN} nota\n\n---\nCreado mediante OSM Mesh Notes Gateway\nEquipo: Banco"
    assert created_note_problems(api, row, RUN, alias="Banco") == []
    assert created_note_problems(api + "\nLlegó caminando hacia el N", row, RUN, alias="Banco")
    assert (
        step_problems(
            {"needles": ["master.apis.dev.openstreetmap.org/note/"], "absent": ["DRY_RUN"]},
            "https://master.apis.dev.openstreetmap.org/note/77",
        )
        == []
    )

    pending = dict(row, status="pending", osm_note_url="")
    heard = "Quedó en cola para enviar cuando haya Internet.\nEn cola: Q-0007"
    assert queued_note_problems(heard, pending, RUN) == []

    released = "Enviado desde cola: Q-0007 → Nota OSM #77\n" + row["osm_note_url"]
    plain = f"banco {RUN} sin red"
    assert released_note_problems(released, row, plain, RUN) == []

    failed = {"status": "failed", "last_error": "Solicitud inválida (intento 3/3)"}
    assert failed_note_problems(failed) == []
    assert failed_note_problems({"status": "pending", "last_error": "sin Internet"})
