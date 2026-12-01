"""Event-type and geographic filtering (official geocodes only)."""

import pytest

from conftest import FIXTURE_NOW, fixture_bytes, ipaws


def V(**kw):
    vals, errs = ipaws.validate_settings(kw)
    assert not errs, errs
    return vals


def match(same=(), ugc=(), code="TOR", **settings):
    return ipaws.area_match(list(same), list(ugc), code, V(**settings))


# -- geography ---------------------------------------------------------------

def test_county_match_exact_and_subdivision():
    assert match(["012086"], counties="12086") == (True, ["12086"])
    assert match(["112086"], counties="12086")[0]          # P=1: part of the county
    assert not match(["012011"], counties="12086")[0]


def test_statewide_alert_matches_selected_county_in_that_state():
    assert match(["012000"], counties="12086") == (True, ["12"])
    assert not match(["048000"], counties="12086")[0]


def test_state_selection_matches_any_county_in_state():
    assert match(["012011"], states="FL") == (True, ["12011"])
    assert match(["012000"], states="12")[0]
    assert not match(["013121"], states="FL")[0]


def test_multiple_states_and_counties_simultaneously():
    s = dict(states="TX,CA", counties="12086,27003")
    assert match(["048201"], **s)[0] and match(["006037"], **s)[0] and match(["027003"], **s)[0]
    assert match(["012086"], **s)[0] and not match(["012011"], **s)[0]


def test_nationwide_override_preserved_with_county_selection():
    assert match(["000000"], code="EAN", counties="12086")[0]
    assert match(["000000"], code="NPT", counties="12086")[0]
    assert match([], code="EAN", counties="12086")[0]          # EAN is national by definition
    assert not match(["000000"], code="EAN", counties="12086", nationwide_override=False)[0]


def test_nationwide_receives_everything():
    assert match(["053033"], nationwide=True)[0]


def test_no_selection_matches_nothing_except_nationwide():
    assert not match(["012086"])[0]
    assert match(["000000"], code="EAN")[0]


def test_ugc_county_and_zone_codes():
    assert match(ugc=["FLC086"], counties="12086") == (True, ["12086"])
    assert match(ugc=["FLZ173"], states="FL") == (True, ["12"])
    assert not match(ugc=["FLZ173"], counties="12086")[0]       # zones are never guessed down to counties
    assert not match(ugc=["GAC121"], counties="12086")[0]


def test_area_description_text_is_never_used():
    rec = {"same": [], "ugc": [], "code": "TOR", "areas": [{"desc": "Miami-Dade, FL"}], "scope": "Public",
           "cls": "actual", "language_ok": True}
    assert not ipaws.rec_matches(rec, V(counties="12086"))[0]


# -- event types -------------------------------------------------------------

def test_event_and_class_must_both_be_enabled():
    v = V(event_codes="TOR,NPT")
    assert ipaws.event_allowed("TOR", "actual", v)[0]
    assert not ipaws.event_allowed("SVR", "actual", v)[0]
    assert not ipaws.event_allowed("NPT", "national_test", v)[0]          # class off by default
    v2 = V(event_codes="TOR,NPT", receive_national_tests=True)
    assert ipaws.event_allowed("NPT", "national_test", v2)[0]
    assert not ipaws.event_allowed("TOR", "actual", V(event_codes="TOR", receive_actual=False))[0]


def test_tests_and_exercises_independently_configurable():
    v = V(receive_routine_tests=True)
    assert ipaws.event_allowed("RWT", "routine_test", v)[0]
    assert not ipaws.event_allowed("DMO", "exercise", v)[0]
    assert not ipaws.event_allowed("NPT", "national_test", v)[0]
    assert ipaws.event_allowed("DMO", "exercise", V(receive_exercises=True))[0]


def test_unregistered_and_ignored():
    assert not ipaws.event_allowed("ZZZ", "actual", V())[0]
    assert ipaws.event_allowed("ZZZ", "actual", V(include_unregistered=True))[0]
    assert not ipaws.event_allowed("ADR", "ignored", V(event_codes="all"))[0]


def test_cap_pseudo_codes_selectable():
    assert ipaws.event_allowed("CAP-ENV", "actual", V(event_codes="CAP-ENV"))[0]
    assert not ipaws.event_allowed("CAP-ENV", "actual", V())[0]


@pytest.mark.parametrize("tokens,expect_in,expect_out", [
    ("all", ["TOR", "CAP-MET"], []),
    ("none", [], ["TOR"]),
    ("default,-SVR", ["TOR"], ["SVR"]),
    ("cat:missing", ["CAE", "BLU", "MEP"], ["TOR"]),
    ("all,-cat:cap", ["TOR"], ["CAP-MET"]),
    ("tor, svr", ["TOR", "SVR"], ["FFW"]),
])
def test_event_code_tokens(tokens, expect_in, expect_out):
    codes = ipaws.resolve_event_codes(tokens)
    assert all(c in codes for c in expect_in) and not any(c in codes for c in expect_out)


def test_unknown_codes_and_categories_reported():
    with pytest.raises(ipaws.ConfigError):
        ipaws.resolve_event_codes("TOR,XYZ")
    with pytest.raises(ipaws.ConfigError):
        ipaws.resolve_event_codes("cat:nope")


def test_registry_shape():
    cats = set(ipaws.CATEGORY_KEYS)
    for code, (name, cat, emoji, default) in ipaws.EVENT_REGISTRY.items():
        assert cat in cats and name and emoji and isinstance(default, bool), code
    for code in ("NPT", "CAE", "BLU", "CEM", "EVI", "TOR", "SVR", "FFW", "SPW", "EAN"):
        assert code in ipaws.EVENT_REGISTRY
    for code in ("NPT", "RMT", "RWT", "DMO"):
        assert ipaws.EVENT_REGISTRY[code][1] == "tests"


def test_mixed_fixture_end_to_end_matching():
    alerts, _ = ipaws.parse_feed(fixture_bytes("feed_mixed.xml"))
    v = V(counties="12086")
    got = {a.identifier: ipaws.rec_matches(ipaws.make_record(a, v, FIXTURE_NOW), v)[0] for a in alerts}
    assert got["SYNTHETIC-TOR-1"] and got["SYNTHETIC-SPW-1"] and got["SYNTHETIC-EVI-1"]
    for ident in ("SYNTHETIC-SVR-1", "SYNTHETIC-FFW-1", "SYNTHETIC-BLU-1", "SYNTHETIC-CEM-1",
                  "SYNTHETIC-RWT-1", "SYNTHETIC-DMO-1", "SYNTHETIC-TEST-1", "SYNTHETIC-SYS-1",
                  "SYNTHETIC-RESTRICTED-1"):
        assert not got[ident], ident


def test_geography_tables():
    assert ipaws.parse_state("fl") == "12" and ipaws.parse_state("Florida") == "12" and ipaws.parse_state("6") == "06"
    assert ipaws.parse_state("PR") == "72" and ipaws.parse_state("GU") == "66"
    assert ipaws.parse_county("012086") == "12086"
    assert ipaws.county_label("12086", short=True) == "Miami-Dade FL"
    assert "09110" in ipaws.geo_counties() and "09001" in ipaws.geo_counties()   # CT regions + legacy
    assert len(ipaws.geo_counties()) > 3200 and len(ipaws.geo_states()) >= 56
    with pytest.raises(ipaws.ConfigError):
        ipaws.parse_county("99999")
    with pytest.raises(ipaws.ConfigError):
        ipaws.parse_state("ZZ")


def test_find_areas():
    res = ipaws.find_areas("miami-dade, fl")
    assert res and res[0] == {"type": "county", "code": "12086", "label": "Miami-Dade County, FL"}
    assert ipaws.find_areas("texas")[0]["code"] == "48"
    assert any(r["code"] == "12086" for r in ipaws.find_areas("12086"))
    assert ipaws.find_areas("") == []
