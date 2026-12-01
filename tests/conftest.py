import importlib.util
import os
import sys
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
sys.path.insert(0, os.path.join(ROOT, "tests"))

_spec = importlib.util.spec_from_file_location("ipaws", os.path.join(ROOT, "ipaws_emergency_alerts.py"))
ipaws = importlib.util.module_from_spec(_spec)
sys.modules["ipaws"] = ipaws
_spec.loader.exec_module(ipaws)

# Fixed time all synthetic fixtures are built around.
FIXTURE_NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
SENDER = "synthetic-fixture@example.invalid"


def fixture_bytes(name):
    with open(os.path.join(FIX, name), "rb") as f:
        return f.read()


def cap_time(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S-00:00")


def cap_alert(ident, code="TOR", event=None, same=("012086",), ugc=(), status="Actual", msg_type="Alert",
              scope="Public", category="Met", severity="Extreme", urgency="Immediate", sent=None,
              expires_in=timedelta(hours=1), area_desc=None, cmam=None, headline=None, references=(),
              infos=None, sender=SENDER, instruction="", no_event_code=False, omit=()):
    """Build one synthetic CAP 1.2 <alert> (string). Clearly synthetic: sender is example.invalid."""
    sent = sent or (FIXTURE_NOW - timedelta(minutes=10))
    name = event or ipaws.EVENT_REGISTRY.get(code, (code,))[0]

    def info(lang="en-US", ev=name, hl=headline, cm=cmam):
        geos = "".join(f"<geocode><valueName>SAME</valueName><value>{s}</value></geocode>" for s in same)
        geos += "".join(f"<geocode><valueName>UGC</valueName><value>{u}</value></geocode>" for u in ugc)
        ec = "" if no_event_code else f"<eventCode><valueName>SAME</valueName><value>{code}</value></eventCode>"
        exp = f"<expires>{cap_time(sent + expires_in)}</expires>" if expires_in is not None else ""
        params = f"<parameter><valueName>CMAMtext</valueName><value>{escape(cm)}</value></parameter>" if cm else ""
        return (f"<info><language>{lang}</language><category>{category}</category><event>{escape(ev)}</event>"
                f"<urgency>{urgency}</urgency><severity>{severity}</severity><certainty>Observed</certainty>{ec}"
                f"{exp}<senderName>SYNTHETIC Test Office</senderName>"
                f"<headline>{escape(hl or ('SYNTHETIC ' + ev))}</headline>"
                f"<description>Synthetic fixture for automated tests. Not a real alert.</description>"
                f"<instruction>{escape(instruction)}</instruction>{params}"
                f"<area><areaDesc>{escape(area_desc or 'Synthetic Area')}</areaDesc>{geos}</area></info>")

    body = "".join(infos) if infos is not None else info()
    fields = {
        "identifier": f"<identifier>{ident}</identifier>",
        "sender": f"<sender>{sender}</sender>",
        "sent": f"<sent>{cap_time(sent)}</sent>",
        "status": f"<status>{status}</status>",
        "msgType": f"<msgType>{msg_type}</msgType>",
        "scope": f"<scope>{scope}</scope>",
    }
    head = "".join(v for k, v in fields.items() if k not in omit)
    refs = f"<references>{' '.join(references)}</references>" if references else ""
    return f'<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">{head}{refs}{body}</alert>', info


def ref_of(ident, sent=None, sender=SENDER):
    sent = sent or (FIXTURE_NOW - timedelta(minutes=10))
    return f"{sender},{ident},{cap_time(sent)}"


def feed(*alerts):
    inner = "".join(a[0] if isinstance(a, tuple) else a for a in alerts)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<ns1:alerts xmlns:ns1="http://gov.fema.ipaws.services/feed">{inner}</ns1:alerts>').encode("utf-8")


EMPTY_FEED = feed()


class FakeHttp:
    """Serves a queue of responses (or exceptions); repeats the last one. Records URLs."""

    def __init__(self, *responses):
        self.responses = list(responses) or [(200, EMPTY_FEED)]
        self.calls = []

    def __call__(self, url, timeout, accept="application/xml"):
        self.calls.append(url)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        if isinstance(r, bytes):
            return 200, r
        return r


class Clock:
    def __init__(self, now=FIXTURE_NOW):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now = self.now + timedelta(**kw)


LIVE_ENV = {"IPAWS_MODE": "live", "TZ": "UTC"}


@pytest.fixture
def make_engine(tmp_path):
    """make_engine(settings=None, responses=(...), now=None, env=None) -> (engine, http, clock)."""

    def _make(settings=None, responses=(), now=None, env=None, data_dir=None):
        ddir = str(data_dir or tmp_path / "data")
        e = dict(LIVE_ENV)
        e.update(env or {})
        s = ipaws.load_settings(e, ddir)
        assert not s.errors, s.errors
        base = {"counties": ["12086"], "relay_enabled": True}
        base.update(settings or {})
        vals, errs = ipaws.validate_settings(base, s.values)
        assert not errs, errs
        s.values = vals
        http = FakeHttp(*responses)
        clock = Clock(now or FIXTURE_NOW)
        return ipaws.Engine(s, now_fn=clock, http=http), http, clock

    return _make


def messages(outgoing):
    return [m for o in outgoing for m in o.messages]
