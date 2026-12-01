#!/usr/bin/env python3
"""Regenerate the static synthetic fixtures in this folder.

Every alert here is SYNTHETIC: sender synthetic-fixture@example.invalid,
identifiers start with SYNTHETIC-, and text says it is not a real alert.
The document structure (ns1:alerts wrapper, CAP 1.2 alert, SAME/UGC geocodes,
CMAMtext parameter) follows responses observed from the live IPAWS public feed
on 2026-12-01; no live alert content is reproduced.

    python3 tests/fixtures/make_fixtures.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from conftest import cap_alert, feed  # noqa: E402


def write(name, data):
    with open(os.path.join(HERE, name), "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def main():
    write("feed_mixed.xml", feed(
        cap_alert("SYNTHETIC-TOR-1", "TOR", same=("012086",), ugc=("FLC086",), area_desc="Miami-Dade, FL",
                  cmam="SYNTHETIC: Tornado Warning in this area. Take shelter now."),
        cap_alert("SYNTHETIC-SVR-1", "SVR", same=("048201",), area_desc="Harris, TX", severity="Severe"),
        cap_alert("SYNTHETIC-FFW-1", "FFW", same=("006037",), area_desc="Los Angeles, CA", severity="Severe"),
        cap_alert("SYNTHETIC-SPW-1", "SPW", same=("012000",), area_desc="Florida", category="Safety"),
        cap_alert("SYNTHETIC-EVI-1", "EVI", same=("112086",), area_desc="Miami-Dade (part), FL", category="Safety"),
        cap_alert("SYNTHETIC-BLU-1", "BLU", same=("048000",), area_desc="Texas", category="Security", severity="Severe"),
        cap_alert("SYNTHETIC-CEM-1", "CEM", same=("027003",), area_desc="Anoka, MN", category="Safety"),
        cap_alert("SYNTHETIC-RWT-1", "RWT", same=("012086",), area_desc="Miami-Dade, FL", severity="Minor"),
        cap_alert("SYNTHETIC-DMO-1", "DMO", same=("012086",), status="Exercise", area_desc="Miami-Dade, FL"),
        cap_alert("SYNTHETIC-TEST-1", "TOR", same=("012086",), status="Test", area_desc="Miami-Dade, FL"),
        cap_alert("SYNTHETIC-SYS-1", "ADR", same=("012086",), status="System"),
        cap_alert("SYNTHETIC-RESTRICTED-1", "CEM", same=("012086",), scope="Restricted"),
        cap_alert("SYNTHETIC-BAD-1", "TOR", omit=("identifier",)),
        cap_alert("SYNTHETIC-BAD-2", "TOR", status="Real"),
    ))
    write("feed_amber.xml", feed(cap_alert(
        "SYNTHETIC-CAE-1", "CAE", event="Child Abduction Emergency", same=("012011",), category="Rescue",
        severity="Severe", area_desc="Broward, FL",
        cmam="SYNTHETIC AMBER Alert: test fixture only, no child is missing.")))
    write("feed_npt.xml", feed(cap_alert(
        "SYNTHETIC-NPT-1", "NPT", same=("000000",), category="Safety", severity="Minor", urgency="Future",
        area_desc="United States", headline="SYNTHETIC Nationwide Test")))
    first, info = cap_alert("SYNTHETIC-LANG-1", "TOR", area_desc="Miami-Dade, FL")
    write("feed_multilang.xml", feed(cap_alert(
        "SYNTHETIC-LANG-1", "TOR", area_desc="Miami-Dade, FL",
        infos=[info(lang="es-US", ev="Aviso de Tornado", hl="SINTÉTICO Aviso de Tornado"),
               info(lang="en-US", ev="Tornado Warning", hl="SYNTHETIC Tornado Warning")])))
    write("feed_cap_category_only.xml", feed(cap_alert(
        "SYNTHETIC-AQA-1", "AQA", event="Air Quality Alert", category="Env", severity="Moderate",
        urgency="Expected", same=("012086",), ugc=("FLZ173",), no_event_code=True, area_desc="Miami-Dade, FL")))
    write("feed_empty.xml", feed())
    write("hostile_billion_laughs.xml",
          '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
          '<ns1:alerts xmlns:ns1="http://gov.fema.ipaws.services/feed">&lol2;</ns1:alerts>')
    write("hostile_external_entity.xml",
          '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
          '<ns1:alerts xmlns:ns1="http://gov.fema.ipaws.services/feed"><x>&xxe;</x></ns1:alerts>')
    write("malformed.xml", '<ns1:alerts xmlns:ns1="http://gov.fema.ipaws.services/feed"><alert>')
    write("wrong_root.xml", '<html><body>Service unavailable</body></html>')
    print("fixtures written")


if __name__ == "__main__":
    main()
