"""CAP XML parsing, validation and hostile input."""

from datetime import timedelta

import pytest

from conftest import FIXTURE_NOW, cap_alert, feed, fixture_bytes, ipaws


def parsed(name):
    return ipaws.parse_feed(fixture_bytes(name))


def test_mixed_feed_parses_valid_and_reports_invalid():
    alerts, rejected = parsed("feed_mixed.xml")
    ids = [a.identifier for a in alerts]
    assert len(alerts) == 12
    assert "SYNTHETIC-TOR-1" in ids and "SYNTHETIC-BAD-2" not in ids
    assert rejected == ["invalid or missing identifier", "SYNTHETIC-BAD-2: invalid status"]


def test_alert_fields():
    alerts, _ = parsed("feed_mixed.xml")
    tor = alerts[0]
    assert tor.sender == "synthetic-fixture@example.invalid"
    assert tor.status == "Actual" and tor.msg_type == "Alert" and tor.scope == "Public"
    assert tor.sent == FIXTURE_NOW - timedelta(minutes=10)
    assert tor.key == "synthetic-fixture@example.invalid,SYNTHETIC-TOR-1,2026-12-01T14:50:00-00:00"
    info = tor.infos[0]
    assert info.language == "en-US"
    assert info.event == "Tornado Warning"
    assert info.event_codes["SAME"] == ["TOR"]
    assert info.expires == FIXTURE_NOW + timedelta(minutes=50)
    assert info.parameters["CMAMtext"][0].startswith("SYNTHETIC: Tornado")
    assert info.areas[0].same == ["012086"] and info.areas[0].ugc == ["FLC086"]
    assert info.areas[0].desc == "Miami-Dade, FL"


def test_empty_feed_is_valid_and_empty():
    assert ipaws.parse_feed(fixture_bytes("feed_empty.xml")) == ([], [])


def test_single_cap_alert_document_accepted():
    xml, _ = cap_alert("SYNTHETIC-ONE")
    alerts, rejected = ipaws.parse_feed(xml.encode())
    assert [a.identifier for a in alerts] == ["SYNTHETIC-ONE"] and not rejected


def test_amber_alert_parsed():
    (a,), _ = parsed("feed_amber.xml")
    assert ipaws.event_code_of(a.infos[0]) == "CAE"
    assert a.infos[0].categories == ["Rescue"]


def test_nationwide_test_parsed():
    (a,), _ = parsed("feed_npt.xml")
    code = ipaws.event_code_of(a.infos[0])
    assert code == "NPT"
    assert ipaws.classify(a.status, code) == ipaws.CLS_NATIONAL_TEST
    assert ipaws.is_nationwide(a.infos[0].areas[0].same, code)


def test_multiple_language_blocks_pick_preferred():
    (a,), _ = parsed("feed_multilang.xml")
    assert [i.language for i in a.infos] == ["es-US", "en-US"]
    assert ipaws.pick_info(a, ["en-US"]).event == "Tornado Warning"
    assert ipaws.pick_info(a, ["es-US", "en-US"]).event == "Aviso de Tornado"
    assert ipaws.pick_info(a, ["es"]).language == "es-US"           # primary-subtag match
    assert ipaws.pick_info(a, ["fr-CA"]).language == "es-US"        # fallback: first block
    assert ipaws.pick_info(a, ["fr-CA"], fallback=False) is None


def test_cap_category_only_alert_gets_pseudo_code():
    (a,), _ = parsed("feed_cap_category_only.xml")
    assert ipaws.event_code_of(a.infos[0]) == "CAP-ENV"


def test_unregistered_same_code_kept_as_is():
    xml, _ = cap_alert("SYNTHETIC-X", code="ZZZ")
    (a,), _ = ipaws.parse_feed(xml.encode())
    assert ipaws.event_code_of(a.infos[0]) == "ZZZ"
    assert ipaws.registry_entry("ZZZ")[1] == "unregistered"


@pytest.mark.parametrize("status,code,cls", [
    ("Actual", "TOR", "actual"), ("Actual", "NPT", "national_test"), ("Test", "NPT", "national_test"),
    ("Actual", "RMT", "routine_test"), ("Actual", "RWT", "routine_test"), ("Test", "TOR", "routine_test"),
    ("Exercise", "TOR", "exercise"), ("Actual", "DMO", "exercise"), ("System", "ADR", "ignored"),
    ("Draft", "TOR", "ignored"),
])
def test_classification(status, code, cls):
    assert ipaws.classify(status, code) == cls


def test_invalid_geocodes_dropped():
    xml, _ = cap_alert("SYNTHETIC-G", same=("12086", "0120861", "012086"), ugc=("FLX086", "flc086"))
    (a,), _ = ipaws.parse_feed(xml.encode())
    assert a.infos[0].areas[0].same == ["012086"]
    assert a.infos[0].areas[0].ugc == ["FLC086"]


@pytest.mark.parametrize("omit", ["identifier", "sender", "sent", "status", "msgType", "scope"])
def test_required_fields(omit):
    xml, _ = cap_alert("SYNTHETIC-R", omit=(omit,))
    alerts, rejected = ipaws.parse_feed(feed(xml))
    assert alerts == [] and len(rejected) == 1


def test_identifier_with_forbidden_characters_rejected():
    xml, _ = cap_alert("BAD,ID")
    assert ipaws.parse_feed(feed(xml))[0] == []


def test_update_and_cancel_need_references():
    for mt in ("Update", "Cancel"):
        xml, _ = cap_alert("SYNTHETIC-U", msg_type=mt)
        alerts, rejected = ipaws.parse_feed(feed(xml))
        assert not alerts and "without references" in rejected[0]


def test_wrong_namespace_rejected():
    xml, _ = cap_alert("SYNTHETIC-NS")
    xml = xml.replace("cap:1.2", "cap:1.1")
    alerts, rejected = ipaws.parse_feed(feed(xml))
    assert not alerts and "not a CAP 1.2 alert" in rejected[0]


@pytest.mark.parametrize("name", ["hostile_billion_laughs.xml", "hostile_external_entity.xml"])
def test_dtd_and_entities_refused(name):
    with pytest.raises(ipaws.ProviderError, match="DTD"):
        ipaws.parse_feed(fixture_bytes(name))


def test_doctype_refused_even_lowercase():
    with pytest.raises(ipaws.ProviderError):
        ipaws.parse_feed(b'<?xml version="1.0"?><!doctype x><x/>')


@pytest.mark.parametrize("name,msg", [("malformed.xml", "XML error"), ("wrong_root.xml", "unexpected document root")])
def test_malformed_documents(name, msg):
    with pytest.raises(ipaws.ProviderError, match=msg):
        ipaws.parse_feed(fixture_bytes(name))


def test_empty_and_oversized_responses():
    with pytest.raises(ipaws.ProviderError, match="empty"):
        ipaws.parse_feed(b"  ")
    with pytest.raises(ipaws.ProviderError, match="too large"):
        ipaws.parse_feed(b"<a>" + b"x" * (ipaws.MAX_RESPONSE_BYTES + 1) + b"</a>")


def test_long_text_fields_bounded():
    xml, _ = cap_alert("SYNTHETIC-L", headline="H" * 5000, instruction="I" * 5000)
    (a,), _ = ipaws.parse_feed(feed(xml))
    assert len(a.infos[0].headline) == 300 and len(a.infos[0].instruction) == 1000


def test_parse_time_variants():
    assert ipaws.parse_time("2026-11-30T21:25:05-06:00").isoformat() == "2026-12-01T03:25:05+00:00"
    assert ipaws.parse_time("2026-12-01T03:25:05Z").isoformat() == "2026-12-01T03:25:05+00:00"
    assert ipaws.parse_time("2026-12-01T03:25:05.123-00:00").isoformat() == "2026-12-01T03:25:05+00:00"
    assert ipaws.parse_time("yesterday") is None and ipaws.parse_time(None) is None


def test_mesh_text_removes_same_headers_and_control_chars():
    s = ipaws.mesh_text("ZCZC-CIV-CEM-012086+0100-3351200-TEST/LAB- hello\x07‮world NNNN\nnext")
    assert "ZCZC" not in s and "NNNN" not in s and "\x07" not in s and "‮" not in s
    assert s == "hello world next"
