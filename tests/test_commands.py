"""MeshMonitor commands, JSON output, message length and Timer Trigger behavior."""

import io
import json
import os
import subprocess
import sys
from datetime import timedelta

import pytest

from conftest import FIXTURE_NOW, ROOT, cap_alert, feed, fixture_bytes, ipaws

TOR = cap_alert("SYNTHETIC-TOR-1", "TOR", area_desc="Miami-Dade, FL", cmam="SYNTHETIC: take shelter now.")
CAE = cap_alert("SYNTHETIC-CAE-1", "CAE", category="Rescue", same=("012086",), area_desc="Miami-Dade, FL",
                cmam="SYNTHETIC AMBER Alert: fixture only.")
NPT = cap_alert("SYNTHETIC-NPT-1", "NPT", same=("000000",), category="Safety", severity="Minor", urgency="Future",
                area_desc="United States")


def run_cmd(eng, message):
    out = io.StringIO()
    ipaws.run_meshmonitor_command(message, engine=eng, stream=out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])["response"]


def run_timer(eng):
    out = io.StringIO()
    ipaws.run_timer(engine=eng, stream=out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


@pytest.mark.parametrize("message", ["!ipaws", "!ipaws status", "/ipaws", "!IPAWS STATUS"])
def test_status_command(make_engine, message):
    eng, _, _ = make_engine({"relay_enabled": False}, [feed(TOR, CAE)])
    r = run_cmd(eng, message)
    assert r.startswith("🚨 IPAWS 2 active | 🌪️ TOR Miami-Dade FL til 15:50 UTC")
    assert "relay off" in r


def test_status_no_alerts_and_no_areas(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False})
    assert run_cmd(eng, "!ipaws").startswith("🚨 IPAWS | ✅ no active alerts for your areas")
    eng2, _, _ = make_engine({"counties": [], "relay_enabled": False})
    assert "no areas selected" in run_cmd(eng2, "!ipaws")


def test_amber_command(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False}, [feed(TOR, CAE)])
    r = run_cmd(eng, "!ipaws amber")
    assert r.startswith("🧒 CHILD ABDUCTION EMERGENCY") and "SYNTHETIC AMBER Alert" in r and "via IPAWS" in r
    eng2, _, _ = make_engine({"relay_enabled": False}, [feed(TOR)], data_dir=eng.s.data_dir + "2")
    assert run_cmd(eng2, "!ipaws amber").startswith("🧒 No active AMBER")


def test_weather_command(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False}, [feed(TOR, CAE)])
    assert run_cmd(eng, "!ipaws weather").startswith("🌪️ TORNADO WARNING")


def test_tests_command_lists_tests_even_when_relay_of_tests_off(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False}, [feed(NPT)])
    r = run_cmd(eng, "!ipaws tests")
    assert r.startswith("🧪 Tests 7d: 1 | NPT United States") and "NPT off" in r


def test_areas_command(make_engine):
    eng, _, _ = make_engine({"states": ["TX"], "counties": ["12086", "27003"]})
    assert run_cmd(eng, "!ipaws areas") == "📍 TX, Miami-Dade FL, Anoka MN | nationwide alerts included"
    eng2, _, _ = make_engine({"nationwide": True, "counties": []})
    assert run_cmd(eng2, "!ipaws areas").startswith("📍 Areas: entire United States")


def test_latest_command_marks_inactive(make_engine):
    eng, _, clock = make_engine({"relay_enabled": False}, [feed(TOR)])
    assert run_cmd(eng, "!ipaws latest").startswith("🌪️ TORNADO WARNING")
    clock.advance(hours=2)
    assert run_cmd(eng, "!ipaws latest").startswith("📭 (expired) 🌪️")


def test_latest_empty(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False})
    assert run_cmd(eng, "!ipaws latest").startswith("📭 No IPAWS alerts recorded")


def test_sources_command(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False}, [feed(TOR)])
    run_cmd(eng, "!ipaws")
    r = run_cmd(eng, "!ipaws sources")
    assert r.startswith("🚨 IPAWS v1.0.0 | live | feed public@apps.fema.gov | ok 0M | relay off")
    assert "not FEMA-affiliated" in r


def test_help_and_unknown(make_engine):
    eng, _, _ = make_engine()
    h = run_cmd(eng, "!ipaws help")
    for c in ("status", "amber", "weather", "tests", "areas", "latest", "sources", "help"):
        assert c in h
    assert not h.startswith(("!", "/"))
    assert run_cmd(eng, "!ipaws frobnicate").startswith("❓ Unknown 'frobnicate'")


def test_non_ipaws_message_gets_empty_response(make_engine):
    eng, http, _ = make_engine()
    assert run_cmd(eng, "!nas status") == ""
    assert run_cmd(eng, "hello") == ""
    assert http.calls == []


def test_config_error_reported_without_crash(tmp_path):
    out = io.StringIO()
    ipaws.run_meshmonitor_command("!ipaws", env={"IPAWS_DATA_DIR": str(tmp_path), "IPAWS_COUNTIES": "99999"},
                                  stream=out)
    assert json.loads(out.getvalue())["response"].startswith("⚠️ Config: IPAWS_COUNTIES")


def test_command_exception_never_leaks_traceback(make_engine, capsys):
    eng, _, _ = make_engine()
    eng.cmd_status = lambda: 1 / 0
    r = run_cmd(eng, "!ipaws")
    assert r == "⚠️ IPAWS error (see MeshMonitor logs)"
    assert "ZeroDivisionError" in capsys.readouterr().err


def test_every_command_fits_and_never_starts_with_prefix(make_engine):
    many = [cap_alert(f"SYNTHETIC-M{i}", "TOR", area_desc="A very long synthetic area description " * 3)
            for i in range(12)]
    eng, _, _ = make_engine({"relay_enabled": False, "states": ["FL", "TX", "CA", "NY"]}, [feed(*many, CAE, NPT)])
    for c in ipaws.COMMAND_ALIASES:
        r = run_cmd(eng, f"!ipaws {c}")
        assert 0 < len(r) <= 200, (c, r)
        assert not r.startswith(("!", "/")), c


@pytest.mark.parametrize("max_len", [80, 140, 200])
def test_alert_messages_respect_max_len(make_engine, max_len):
    long = cap_alert("SYNTHETIC-LONGTXT", "CEM", category="Safety", cmam="X" * 90, headline="Y" * 300,
                     area_desc="Z" * 120)
    eng, _, _ = make_engine({"max_len": max_len, "parts_per_alert": 1}, [feed(long, TOR)])
    for o in eng.cycle():
        for m in o.messages:
            assert len(m) <= max_len
            assert "via IPAWS" in m         # attribution is never cut


def test_timer_json_outputs(make_engine):
    eng, _, clock = make_engine(responses=[feed(TOR, CAE)])
    out = run_timer(eng)
    assert set(out) == {"responses"} and len(out["responses"]) == 2
    clock.advance(minutes=3)
    assert run_timer(eng) == {"response": ""}


def test_timer_single_response(make_engine):
    eng, _, _ = make_engine(responses=[feed(TOR)])
    out = run_timer(eng)
    assert set(out) == {"response"} and out["response"].startswith("🌪️")


def test_timer_relay_off_sends_nothing(make_engine):
    eng, _, _ = make_engine({"relay_enabled": False}, [feed(TOR)])
    assert run_timer(eng) == {"response": ""}


def test_timer_never_exceeds_hard_cap():
    lines = [f"🌪️ line {i}" for i in range(12)]
    out = io.StringIO()
    ipaws.mm_out_many(lines, stream=out)
    assert len(json.loads(out.getvalue())["responses"]) == ipaws.MAX_TIMER_MESSAGES


def test_timer_demo_mode_never_transmits(tmp_path):
    out = io.StringIO()
    ipaws.run_timer(env={"IPAWS_DATA_DIR": str(tmp_path), "IPAWS_RELAY_ENABLED": "true"}, stream=out)
    assert json.loads(out.getvalue()) == {"response": ""}


def test_timer_config_error_sends_nothing(tmp_path, capsys):
    out = io.StringIO()
    ipaws.run_timer(env={"IPAWS_DATA_DIR": str(tmp_path), "IPAWS_MODE": "live", "IPAWS_POLL_SECONDS": "5"},
                    stream=out)
    assert json.loads(out.getvalue()) == {"response": ""}
    assert "IPAWS_POLL_SECONDS" in capsys.readouterr().err


def test_mm_out_guards_command_prefix():
    out = io.StringIO()
    ipaws.mm_out("!ipaws loop?", stream=out)
    assert json.loads(out.getvalue())["response"] == "› !ipaws loop?"


def test_test_and_exercise_labels(make_engine):
    rwt = cap_alert("SYNTHETIC-RWT", "RWT", severity="Minor")
    dmo = cap_alert("SYNTHETIC-DMO", "TOR", status="Exercise")
    eng, _, _ = make_engine({"receive_routine_tests": True, "receive_exercises": True}, [feed(rwt, dmo)])
    msgs = sorted(m for o in eng.cycle() for m in o.messages)
    assert msgs[0].startswith("🎯 EXERCISE 🌪️ TORNADO WARNING")
    assert msgs[1].startswith("🧪 TEST 🧪 REQUIRED WEEKLY TEST")


def test_nationwide_test_relayed_with_county_selection(make_engine):
    eng, _, _ = make_engine({"receive_national_tests": True}, [fixture_bytes("feed_npt.xml")])
    (m,) = [m for o in eng.cycle() for m in o.messages]
    assert m.startswith("🧪 NATIONAL TEST 🧪 NATIONWIDE TEST OF THE EMERGENCY ALERT SYSTEM | United States")


def test_alert_times_in_operator_timezone(make_engine):
    eng, _, _ = make_engine({"timezone": "America/New_York", "relay_enabled": False}, [feed(TOR)])
    eng.s.tz = ipaws.resolve_timezone("America/New_York")
    assert "til 10:50 EST" in run_cmd(eng, "!ipaws")


def subprocess_env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("IPAWS_") and k not in ("MESSAGE", "TIMER_NAME")}
    env.update({"IPAWS_DATA_DIR": str(tmp_path), "TZ": "UTC"})
    env.update(extra)
    return env


def test_script_stdout_is_exactly_one_json_object(tmp_path):
    script = os.path.join(ROOT, "ipaws_emergency_alerts.py")
    for message in ("!ipaws", "!ipaws help", "!ipaws areas", "not for us"):
        p = subprocess.run([sys.executable, script], env=subprocess_env(tmp_path, MESSAGE=message),
                           capture_output=True, text=True, timeout=30)
        assert p.returncode == 0
        assert len(p.stdout.splitlines()) == 1
        json.loads(p.stdout)
    p = subprocess.run([sys.executable, script], env=subprocess_env(tmp_path, TIMER_NAME="IPAWS"),
                       capture_output=True, text=True, timeout=30)
    assert json.loads(p.stdout) == {"response": ""}


def test_standalone_demo_prints_labeled_simulated_alerts(tmp_path):
    script = os.path.join(ROOT, "ipaws_emergency_alerts.py")
    p = subprocess.run([sys.executable, script], env=subprocess_env(tmp_path), capture_output=True, text=True,
                       timeout=30)
    assert p.returncode == 0
    alerts = [l for l in p.stdout.splitlines() if "via IPAWS" in l]
    assert len(alerts) >= 3 and all(l.startswith("🧪 DEMO") and "SIMULATED" in l for l in alerts)


def test_version_and_help_flags():
    script = os.path.join(ROOT, "ipaws_emergency_alerts.py")
    p = subprocess.run([sys.executable, script, "--version"], capture_output=True, text=True, timeout=30)
    assert p.stdout.strip() == "IPAWS Emergency Alerts v1.0.0"
    p = subprocess.run([sys.executable, script, "--help"], capture_output=True, text=True, timeout=30)
    assert "Not affiliated with FEMA or DHS" in p.stdout and "--serve" in p.stdout
