"""Settings persistence, validation, environment locking and the protected settings server."""

import base64
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request

import pytest

from conftest import ROOT, ipaws


# -- persistence and validation ----------------------------------------------

def test_defaults_are_conservative(tmp_path):
    s = ipaws.load_settings({}, str(tmp_path))
    v = s.values
    assert not s.errors and s.revision == 0
    assert v["mode"] == "demo" and v["relay_enabled"] is False
    assert v["receive_actual"] and not v["receive_national_tests"] and not v["receive_routine_tests"]
    assert not v["receive_exercises"] and not v["nationwide"] and v["nationwide_override"]
    assert v["states"] == [] and v["counties"] == [] and v["languages"] == ["en-US"]
    assert v["max_len"] == 200 and v["poll_seconds"] == 120 and v["max_messages_per_run"] == 3


def test_save_and_reload_survives_restart(tmp_path):
    s = ipaws.load_settings({}, str(tmp_path))
    ok, errs, rev = ipaws.save_settings(s, {"relay_enabled": True, "states": "FL,tx", "counties": ["27003"],
                                            "event_codes": "default,+SVA", "languages": "es-US,en-US"})
    assert ok and not errs and rev == 1
    s2 = ipaws.load_settings({}, str(tmp_path))
    assert s2.revision == 1 and s2.values["relay_enabled"] is True
    assert s2.values["states"] == ["12", "48"] and s2.values["counties"] == ["27003"]
    assert "SVA" in s2.values["event_codes"] and s2.values["languages"] == ["es-US", "en-US"]
    stored = json.load(open(os.path.join(str(tmp_path), "settings.json")))
    assert stored["version"] == "v1.0.0" and stored["settings"]["relay_enabled"] is True


def test_invalid_values_rejected_and_nothing_written(tmp_path):
    s = ipaws.load_settings({}, str(tmp_path))
    ok, errs, _ = ipaws.save_settings(s, {"poll_seconds": 5, "counties": "99999", "mode": "loud",
                                          "bogus": 1, "relay_enabled": "maybe", "timezone": "Mars/Base"})
    assert not ok
    joined = " ".join(errs)
    for key in ("poll_seconds", "counties", "mode", "bogus", "relay_enabled", "timezone"):
        assert key in joined
    assert not os.path.exists(os.path.join(str(tmp_path), "settings.json"))


def test_revision_conflict(tmp_path):
    s = ipaws.load_settings({}, str(tmp_path))
    assert ipaws.save_settings(s, {"relay_enabled": True}, expected_revision=0)[0]
    ok, errs, rev = ipaws.save_settings(s, {"relay_enabled": False}, expected_revision=0)
    assert not ok and "changed elsewhere" in errs[0] and rev == 1


def test_environment_overrides_and_locks(tmp_path):
    s = ipaws.load_settings({}, str(tmp_path))
    ipaws.save_settings(s, {"states": "FL"})
    s2 = ipaws.load_settings({"IPAWS_STATES": "TX", "IPAWS_RELAY_ENABLED": "on"}, str(tmp_path))
    assert s2.values["states"] == ["48"] and s2.values["relay_enabled"] is True
    assert set(s2.locked) == {"states", "relay_enabled"}
    ok, errs, _ = ipaws.save_settings(s2, {"states": "CA"})
    assert not ok and "IPAWS_STATES" in errs[0]


def test_env_errors_reported_not_silently_replaced(tmp_path):
    s = ipaws.load_settings({"IPAWS_MAX_LEN": "500", "IPAWS_EVENT_CODES": "TOR,NOPE"}, str(tmp_path))
    assert any("IPAWS_MAX_LEN" in e for e in s.errors) and any("IPAWS_EVENT_CODES" in e for e in s.errors)
    assert s.values["max_len"] == 200


def test_corrupt_settings_file_reported(tmp_path):
    with open(os.path.join(str(tmp_path), "settings.json"), "w") as f:
        f.write("[1, 2")
    s = ipaws.load_settings({}, str(tmp_path))
    assert s.values == ipaws.default_settings()
    with open(os.path.join(str(tmp_path), "settings.json"), "w") as f:
        json.dump([1, 2], f)
    assert any("not a JSON object" in e for e in ipaws.load_settings({}, str(tmp_path)).errors)


def test_feed_base_must_be_https(tmp_path):
    s = ipaws.load_settings({"IPAWS_FEED_BASE": "http://evil.example/rest"}, str(tmp_path))
    assert any("IPAWS_FEED_BASE" in e for e in s.errors) and s.feed_base == ipaws.DEFAULT_FEED_BASE
    s = ipaws.load_settings({"IPAWS_FEED_BASE": "https://tdl.apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest"}, str(tmp_path))
    assert not s.errors and s.feed_base.startswith("https://tdl.apps.fema.gov")


def test_atomic_write_leaves_no_temp_files(tmp_path):
    s = ipaws.load_settings({}, str(tmp_path))
    for i in range(5):
        ipaws.save_settings(s, {"poll_seconds": 60 + i})
    assert sorted(os.listdir(str(tmp_path))) == ["settings.json"]


def test_cli_set_and_show(tmp_path):
    script = os.path.join(ROOT, "ipaws_emergency_alerts.py")
    env = {k: v for k, v in os.environ.items() if not k.startswith("IPAWS_") and k not in ("MESSAGE", "TIMER_NAME")}
    env["IPAWS_DATA_DIR"] = str(tmp_path)
    p = subprocess.run([sys.executable, script, "--set", "counties=12086", "--set", "event_codes=cat:missing",
                        "--show-settings"], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    shown = json.loads(p.stdout[p.stdout.index("{"):])
    assert shown["settings"]["counties"] == ["12086"] and shown["settings"]["event_codes"] == ["CAE", "MEP", "BLU"]
    p = subprocess.run([sys.executable, script, "--set", "poll_seconds=1"], env=env, capture_output=True,
                       text=True, timeout=30)
    assert p.returncode == 2 and "poll_seconds" in p.stderr


# -- settings server ---------------------------------------------------------

@pytest.fixture
def server(tmp_path):
    started = []

    def _start(env_extra=None, host="127.0.0.1"):
        env = {"IPAWS_DATA_DIR": str(tmp_path), "TZ": "UTC"}
        env.update(env_extra or {})
        httpd = ipaws.build_server(env, host, 0)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        started.append(httpd)
        return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"

    yield _start
    for h in started:
        h.shutdown()
        h.server_close()


def req(url, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def csrf_of(base, headers=None):
    _, page, _ = req(base + "/", headers=headers)
    page = page.decode()
    i = page.index('name="csrf-token" content="') + len('name="csrf-token" content="')
    return page[i:page.index('"', i)]


def test_page_and_static_assets(server):
    _, base = server()
    code, page, h = req(base + "/")
    assert code == 200 and b"IPAWS Emergency Alerts" in page and b"not affiliated" in page
    assert "script-src 'self'" in h["Content-Security-Policy"] and h["X-Frame-Options"] == "DENY"
    assert b"<script>" not in page            # no inline script; strict CSP
    for path in ("/app.js", "/app.css", "/assets/logo.svg", "/favicon.ico", "/manifest.webmanifest"):
        assert req(base + path)[0] == 200, path
    assert req(base + "/../../etc/passwd")[0] == 404


def test_settings_api_roundtrip(server):
    _, base = server()
    code, body, _ = req(base + "/api/settings")
    d = json.loads(body)
    assert code == 200 and d["revision"] == 0 and d["values"]["relay_enabled"] is False
    assert any(c["code"] == "CAE" for c in d["registry"]["codes"])
    token = csrf_of(base)
    hdr = {"Content-Type": "application/json", "X-CSRF-Token": token}
    code, body, _ = req(base + "/api/settings", "POST",
                        {"revision": 0, "changes": {"counties": ["12086"], "event_codes": ["TOR", "CAE"]}}, hdr)
    assert code == 200 and json.loads(body)["revision"] == 1
    d = json.loads(req(base + "/api/settings")[1])
    assert d["values"]["counties"] == ["12086"] and d["county_labels"]["12086"] == "Miami-Dade County, FL"
    code, body, _ = req(base + "/api/settings", "POST", {"revision": 0, "changes": {"relay_enabled": True}}, hdr)
    assert code == 409
    code, body, _ = req(base + "/api/settings", "POST", {"revision": 1, "changes": {"poll_seconds": 1}}, hdr)
    assert code == 422 and "poll_seconds" in json.loads(body)["errors"][0]


def test_geo_search_and_status(server):
    _, base = server()
    res = json.loads(req(base + "/api/geo/search?q=anoka")[1])["results"]
    assert {"type": "county", "code": "27003", "label": "Anoka County, MN"} in res
    st = json.loads(req(base + "/api/status")[1])
    assert st["relay"] is False and st["history"] == [] and st["version"] == "v1.0.0"


def test_post_requires_csrf_json_and_same_origin(server):
    _, base = server()
    token = csrf_of(base)
    body = {"revision": 0, "changes": {"relay_enabled": True}}
    assert req(base + "/api/settings", "POST", body, {"Content-Type": "application/json"})[0] == 403
    assert req(base + "/api/settings", "POST", body, {"Content-Type": "text/plain", "X-CSRF-Token": token})[0] == 415
    hdr = {"Content-Type": "application/json", "X-CSRF-Token": token, "Origin": "http://evil.example"}
    assert req(base + "/api/settings", "POST", body, hdr)[0] == 403


def test_dns_rebinding_host_header_refused(server):
    _, base = server()
    assert req(base + "/api/settings", headers={"Host": "evil.example:80"})[0] == 421


def test_password_protection(server):
    _, base = server({"IPAWS_SETTINGS_PASSWORD": "correct horse battery"})
    assert req(base + "/api/settings")[0] == 401
    bad = {"Authorization": "Basic " + base64.b64encode(b"admin:wrong").decode()}
    assert req(base + "/api/settings", headers=bad)[0] == 401
    good = {"Authorization": "Basic " + base64.b64encode(b"admin:correct horse battery").decode()}
    assert req(base + "/api/settings", headers=good)[0] == 200


def test_login_attempts_throttled(server):
    _, base = server({"IPAWS_SETTINGS_PASSWORD": "correct horse battery"})
    bad = {"Authorization": "Basic " + base64.b64encode(b"x:nope").decode()}
    for _ in range(10):
        req(base + "/", headers=bad)
    assert req(base + "/", headers=bad)[0] == 429


def test_remote_bind_requires_password(tmp_path):
    with pytest.raises(ipaws.ConfigError, match="IPAWS_SETTINGS_PASSWORD"):
        ipaws.build_server({"IPAWS_DATA_DIR": str(tmp_path)}, "0.0.0.0", 0)
    with pytest.raises(ipaws.ConfigError, match="12 characters"):
        ipaws.build_server({"IPAWS_DATA_DIR": str(tmp_path), "IPAWS_SETTINGS_PASSWORD": "short"}, "127.0.0.1", 0)


def test_password_file(tmp_path):
    pw = tmp_path / "pw.txt"
    pw.write_text("from-a-file-secret\n")
    assert ipaws.settings_password({"IPAWS_SETTINGS_PASSWORD_FILE": str(pw)}) == "from-a-file-secret"


def test_locked_keys_shown_and_refused(server):
    _, base = server({"IPAWS_RELAY_ENABLED": "false"})
    d = json.loads(req(base + "/api/settings")[1])
    assert "relay_enabled" in d["locked"]
    hdr = {"Content-Type": "application/json", "X-CSRF-Token": csrf_of(base)}
    code, body, _ = req(base + "/api/settings", "POST", {"revision": 0, "changes": {"relay_enabled": True}}, hdr)
    assert code == 422 and "IPAWS_RELAY_ENABLED" in json.loads(body)["errors"][0]


def test_queue_test_message_endpoint(server, tmp_path):
    _, base = server()
    hdr = {"Content-Type": "application/json", "X-CSRF-Token": csrf_of(base)}
    code, body, _ = req(base + "/api/test-message", "POST", {}, hdr)
    assert code == 200 and "mode is demo" in json.loads(body)["message"]
    # Always queued in the live data folder: Timer Triggers only transmit in live mode.
    assert os.path.exists(os.path.join(str(tmp_path), "test_request.json"))


def test_oversized_post_refused(server):
    _, base = server()
    hdr = {"Content-Type": "application/json", "X-CSRF-Token": csrf_of(base)}
    big = {"changes": {"x": "y" * 70000}}
    assert req(base + "/api/settings", "POST", big, hdr)[0] == 413
