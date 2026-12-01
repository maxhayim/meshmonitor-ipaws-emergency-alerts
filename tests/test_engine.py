"""Polling, persistent deduplication, updates, cancellations, expiry, airtime budget,
API failures, stale data and rate limits."""

from datetime import timedelta
from urllib.parse import unquote

from conftest import FIXTURE_NOW, cap_alert, feed, fixture_bytes, ipaws, messages, ref_of

TOR = cap_alert("SYNTHETIC-TOR-1", "TOR", area_desc="Miami-Dade, FL", cmam="SYNTHETIC: take shelter now.")


def test_relay_disabled_by_default(tmp_path):
    s = ipaws.load_settings({"IPAWS_MODE": "live"}, str(tmp_path))
    assert s.values["relay_enabled"] is False and s.values["mode"] == "live"
    assert ipaws.load_settings({}, str(tmp_path / "x")).values["mode"] == "demo"


def test_relay_off_records_but_sends_nothing(make_engine):
    eng, http, _ = make_engine({"relay_enabled": False}, [feed(TOR)])
    assert eng.cycle() == []
    rec = next(iter(eng.store.history.values()))
    assert rec["relay"] == "relay_off"
    assert len(http.calls) == 1


def test_new_alert_relayed_once(make_engine):
    eng, _, clock = make_engine(responses=[feed(TOR)])
    msgs = messages(eng.cycle())
    assert len(msgs) == 1 and msgs[0].startswith("🌪️ TORNADO WARNING | Miami-Dade FL")
    assert "SYNTHETIC Test Office via IPAWS" in msgs[0] and "until 15:50 UTC" in msgs[0]
    clock.advance(minutes=3)
    assert eng.cycle() == []      # same alert in the overlapping window: deduplicated


def test_persistent_dedupe_across_restarts(make_engine, tmp_path):
    eng, _, _ = make_engine(responses=[feed(TOR)])
    assert len(messages(eng.cycle())) == 1
    eng.store.flush(FIXTURE_NOW.timestamp())
    eng2, _, _ = make_engine(responses=[feed(TOR)], now=FIXTURE_NOW + timedelta(minutes=3))
    assert eng2.cycle() == []


def test_poll_interval_respected(make_engine):
    eng, http, clock = make_engine(responses=[feed(TOR)])
    eng.cycle()
    clock.advance(seconds=30)
    eng.cycle()
    assert len(http.calls) == 1
    clock.advance(seconds=100)
    eng.cycle()
    assert len(http.calls) == 2


def test_request_window_and_url(make_engine):
    eng, http, clock = make_engine()
    eng.cycle()
    first = unquote(http.calls[0])
    assert first.startswith("https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest/public/recent/")
    assert first.endswith("2026-12-01T14:31:00Z")         # 29 minutes back on the first run
    clock.advance(minutes=2)
    eng.cycle()
    assert unquote(http.calls[1]).endswith("2026-12-01T14:58:00Z")  # last success minus 2 min overlap


def test_gap_recorded_after_long_outage(make_engine):
    eng, http, clock = make_engine()
    eng.cycle()
    clock.advance(hours=2)
    eng.cycle()
    assert eng.store.state["last_gap"]["seconds"] > 3600
    assert unquote(http.calls[-1]).endswith("2026-12-01T16:31:00Z")


def test_expired_alert_not_relayed(make_engine):
    old = cap_alert("SYNTHETIC-OLD", sent=FIXTURE_NOW - timedelta(hours=2), expires_in=timedelta(hours=1))
    eng, _, _ = make_engine(responses=[feed(old)])
    assert eng.cycle() == []
    assert next(iter(eng.store.history.values()))["relay"] == "expired"


def test_alert_without_expires_gets_default_lifetime(make_engine):
    a = cap_alert("SYNTHETIC-NOEXP", expires_in=None)
    eng, _, clock = make_engine(responses=[feed(a)])
    assert len(messages(eng.cycle())) == 1
    rec = next(iter(eng.store.history.values()))
    assert rec["expires_ts"] - rec["sent_ts"] == ipaws.DEFAULT_EXPIRY_S


def test_too_old_alert_not_relayed(make_engine):
    a = cap_alert("SYNTHETIC-AGED", sent=FIXTURE_NOW - timedelta(minutes=90), expires_in=timedelta(hours=6))
    eng, _, _ = make_engine({"max_alert_age_minutes": 60}, [feed(a)])
    assert eng.cycle() == []
    assert next(iter(eng.store.history.values()))["relay"] == "too_old"


def test_active_alert_expires_from_status(make_engine):
    eng, _, clock = make_engine({"relay_enabled": False}, [feed(TOR)])
    eng.poll(force=True)
    assert len(eng.matching()) == 1
    clock.advance(hours=1)
    assert eng.matching() == []


def test_update_supersedes_and_is_announced(make_engine):
    upd = cap_alert("SYNTHETIC-TOR-2", "TOR", msg_type="Update", references=[ref_of("SYNTHETIC-TOR-1")],
                    sent=FIXTURE_NOW - timedelta(minutes=2), area_desc="Miami-Dade, FL",
                    cmam="SYNTHETIC: warning extended.")
    eng, _, clock = make_engine(responses=[feed(TOR), feed(upd)])
    eng.cycle()
    clock.advance(minutes=2)
    msgs = messages(eng.cycle())
    assert len(msgs) == 1 and msgs[0].startswith("🔄 UPDATE 🌪️ TORNADO WARNING")
    orig = eng.store.history[ref_of("SYNTHETIC-TOR-1")]
    assert orig["superseded"] and len(eng.matching()) == 1


def test_update_suppressed_when_disabled(make_engine):
    upd = cap_alert("SYNTHETIC-TOR-2", msg_type="Update", references=[ref_of("SYNTHETIC-TOR-1")],
                    sent=FIXTURE_NOW - timedelta(minutes=2))
    eng, _, clock = make_engine({"announce_updates": False}, [feed(TOR), feed(upd)])
    eng.cycle()
    clock.advance(minutes=2)
    assert eng.cycle() == []


def test_update_for_unseen_alert_is_relayed_as_update(make_engine):
    upd = cap_alert("SYNTHETIC-TOR-2", msg_type="Update", references=[ref_of("SYNTHETIC-NEVER-SEEN")])
    eng, _, _ = make_engine(responses=[feed(upd)])
    assert messages(eng.cycle())[0].startswith("🔄 UPDATE")


def test_cancel_announced_only_for_relayed_alerts(make_engine):
    cancel = cap_alert("SYNTHETIC-TOR-C", msg_type="Cancel", references=[ref_of("SYNTHETIC-TOR-1")],
                       sent=FIXTURE_NOW - timedelta(minutes=1))
    eng, _, clock = make_engine(responses=[feed(TOR), feed(cancel)])
    eng.cycle()
    clock.advance(minutes=2)
    msgs = messages(eng.cycle())
    assert msgs == ["✅ CANCELLED | 🌪️ TORNADO WARNING | Miami-Dade FL | SYNTHETIC Test Office via IPAWS"]
    assert eng.matching() == []


def test_cancel_for_unrelayed_alert_is_silent(make_engine):
    cancel = cap_alert("SYNTHETIC-TOR-C", msg_type="Cancel", references=[ref_of("SYNTHETIC-TOR-1")],
                       sent=FIXTURE_NOW - timedelta(minutes=1))
    eng, _, clock = make_engine({"relay_enabled": False}, [feed(TOR), feed(cancel)])
    eng.cycle()
    clock.advance(minutes=2)
    eng.values["relay_enabled"] = True
    assert eng.cycle() == []
    assert eng.store.history[ref_of("SYNTHETIC-TOR-1")]["cancelled"]


def test_cancel_suppressed_when_disabled(make_engine):
    cancel = cap_alert("SYNTHETIC-TOR-C", msg_type="Cancel", references=[ref_of("SYNTHETIC-TOR-1")])
    eng, _, clock = make_engine({"announce_cancels": False}, [feed(TOR), feed(cancel)])
    eng.cycle()
    clock.advance(minutes=2)
    assert eng.cycle() == []


def test_per_run_budget_and_priority(make_engine):
    alerts = [cap_alert(f"SYNTHETIC-W{i}", "FFW", severity="Moderate", urgency="Expected") for i in range(4)]
    alerts.append(cap_alert("SYNTHETIC-TORX", "TOR", severity="Extreme", urgency="Immediate"))
    eng, _, clock = make_engine({"max_messages_per_run": 2}, [feed(*alerts)])
    first = messages(eng.cycle())
    assert len(first) == 2 and first[0].startswith("🌪️")      # most severe first
    clock.advance(minutes=2)
    assert len(messages(eng.cycle())) == 2                     # deferred alerts follow next run
    clock.advance(minutes=2)
    assert len(messages(eng.cycle())) == 1


def test_hourly_budget(make_engine):
    alerts = [cap_alert(f"SYNTHETIC-H{i}", "TOR", expires_in=timedelta(hours=3)) for i in range(6)]
    eng, _, clock = make_engine({"max_messages_per_hour": 4, "max_messages_per_run": 5,
                                 "max_alert_age_minutes": 120}, [feed(*alerts)])
    assert len(messages(eng.cycle())) == 4
    clock.advance(minutes=5)
    assert eng.cycle() == []                   # hourly cap reached; 2 stay pending
    assert sum(r["relay"] == "pending" for r in eng.store.history.values()) == 2
    clock.advance(minutes=56)                  # first sends are now more than an hour old
    assert len(messages(eng.cycle())) == 2


def test_settings_change_refilters_pending(make_engine):
    alerts = [cap_alert(f"SYNTHETIC-P{i}", "TOR") for i in range(3)]
    eng, _, clock = make_engine({"max_messages_per_run": 1}, [feed(*alerts)])
    assert len(messages(eng.cycle())) == 1
    eng.values["event_codes"] = ["SVR"]
    clock.advance(minutes=2)
    assert eng.cycle() == []
    assert sum(r["relay"] == "filtered" for r in eng.store.history.values()) == 2


def test_multi_part_messages(make_engine):
    long = cap_alert("SYNTHETIC-LONG", "CEM", category="Safety", cmam="", headline="SYNTHETIC " + "word " * 80)
    eng, _, _ = make_engine({"parts_per_alert": 3}, [feed(long)])
    msgs = messages(eng.cycle())
    assert 2 <= len(msgs) <= 3
    assert msgs[0].endswith(f"(1/{len(msgs)})") and msgs[-1].endswith(f"({len(msgs)}/{len(msgs)})")
    assert "via IPAWS" in msgs[-1] and all(len(m) <= 200 for m in msgs)


def test_api_failure_backoff_and_recovery(make_engine):
    eng, http, clock = make_engine(responses=[ipaws.ProviderError("HTTP 503", 503), feed(TOR)])
    assert eng.cycle() == []
    assert eng.store.state["backoff"]["failures"] == 1
    assert eng.feed_health()[0] == "no data yet" or eng.feed_health()[0] == "error"
    clock.advance(seconds=10)
    eng.poll(force=True)                      # still backing off: no request
    assert len(http.calls) == 1
    clock.advance(seconds=120)
    assert len(messages(eng.cycle())) == 1
    assert "backoff" not in eng.store.state and eng.feed_health()[0] == "ok"


def test_rate_limit_honours_retry_after(make_engine):
    eng, http, clock = make_engine(responses=[ipaws.RateLimited("HTTP 429", 900), feed(TOR)])
    eng.cycle()
    clock.advance(seconds=600)
    eng.cycle()
    assert len(http.calls) == 1
    clock.advance(seconds=301)
    eng.cycle()
    assert len(http.calls) == 2


def test_backoff_grows_exponentially(make_engine):
    eng, _, clock = make_engine(responses=[ipaws.ProviderError("network error: down")])
    delays = []
    for _ in range(4):
        eng.poll(force=True)
        b = eng.store.state["backoff"]
        delays.append(b["until"] - clock.now.timestamp())
        clock.advance(seconds=int(delays[-1]) + 1)
    assert delays == [30, 60, 120, 240]


def test_bad_document_is_a_failure_not_a_crash(make_engine):
    eng, _, _ = make_engine(responses=[fixture_bytes("hostile_billion_laughs.xml")])
    assert eng.cycle() == []
    assert "DTD" in eng.store.state["last_error"]


def test_non_200_status(make_engine):
    eng, _, _ = make_engine(responses=[(204, b"")])
    eng.cycle()
    assert eng.store.state["last_error"] == "HTTP 204"


def test_stale_feed_reported(make_engine):
    eng, _, clock = make_engine({"relay_enabled": False}, [feed(TOR), ipaws.ProviderError("down")])
    eng.poll(force=True)
    clock.advance(minutes=20)
    eng.poll(force=True)
    assert eng.feed_health()[0] == "error"
    assert "⚠️ feed error 20M" in eng.cmd_status()


def test_stale_without_errors(make_engine):
    eng, _, clock = make_engine({"relay_enabled": False}, [feed(TOR)])
    eng.poll(force=True)
    clock.advance(minutes=15)
    assert eng.feed_health() == ("stale", "15M")


def test_relay_test_message_queue(make_engine):
    eng, _, _ = make_engine()
    eng.store.queue_test_message(FIXTURE_NOW.timestamp())
    msgs = messages(eng.cycle())
    assert msgs and msgs[0].startswith("🧪 RELAY TEST") and "Not an emergency alert" in msgs[0]
    assert eng.cycle() == []                 # one-shot


def test_history_pruned(make_engine):
    eng, _, clock = make_engine({"relay_enabled": False}, [feed(TOR)])
    eng.poll(force=True)
    eng.store.flush(clock.now.timestamp(), history_days=1)
    assert len(eng.store.history) == 1
    eng.store.flush((clock.now + timedelta(days=2)).timestamp(), history_days=1)
    assert eng.store.history == {}


def test_lock_prevents_concurrent_runs(tmp_path):
    path = str(tmp_path / ".lock")
    with ipaws.FileLock(path):
        try:
            with ipaws.FileLock(path, timeout=0.2):
                raise AssertionError("second lock acquired")
        except ipaws.ProviderError:
            pass


def test_demo_mode_uses_simulated_feed_and_separate_history(tmp_path):
    s = ipaws.demo_settings(ipaws.load_settings({"TZ": "UTC"}, str(tmp_path)))
    eng = ipaws.Engine(s, now_fn=lambda: FIXTURE_NOW)
    eng.poll(force=True)
    assert eng.store.dir.endswith("demo")
    recs = list(eng.store.history.values())
    assert recs and all(r["demo"] and r["identifier"].startswith("DEMO-") for r in recs)
    assert eng.cmd_status().startswith("🧪 DEMO")
