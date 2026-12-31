#!/usr/bin/env python3
# mm_meta:
#   name: IPAWS Emergency Alerts
#   emoji: 🚨
#   language: Python
#   version: 1.1.0
#   author: maxhayim
#   source: maxhayim/meshmonitor-ipaws-emergency-alerts/ipaws_emergency_alerts.py
"""
IPAWS Emergency Alerts — v1.1.0

A lightweight MeshMonitor script that relays public FEMA IPAWS Common Alerting
Protocol (CAP) alerts as short, emoji-led messages over Meshtastic, MeshCore,
and any other mesh network MeshMonitor supports.

Independent companion to National Airspace System Status
(maxhayim/meshmonitor-nationalairspacesystem-status).

Independent project. Not affiliated with, endorsed by, or an official product
of FEMA, DHS, or the FCC. It is NOT a replacement for official emergency
alerting systems (Wireless Emergency Alerts, EAS, NOAA Weather Radio).

Data provider (public, no PIN, no API key):
- FEMA IPAWS-OPEN public CAP feed ("IPAWS All Hazards Information Feed"):
  https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest/public/recent/<UTC time>

Run modes:
- MeshMonitor Auto Responder: MESSAGE set -> one `!ipaws` command, exactly one
  JSON object {"response": "..."} on stdout.
- MeshMonitor Timer Trigger: TIMER_NAME set -> one poll + relay cycle,
  {"response": ""} (nothing to send) or {"response": "..."} / {"responses": [...]}.
  Relaying is OFF until the operator enables it (relay_enabled).
- Standalone: polls on an interval and prints alerts to stdout. `--once` runs one cycle.
- Settings and status page: `--serve` starts an optional local web interface
  (127.0.0.1 by default; a password is required for any other address).

No scraping. No API keys. No direct radio transmission. Never originates alerts,
never reproduces EAS attention tones or SAME headers.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

try:
    from zoneinfo import ZoneInfo  # type: ignore  # Python 3.9+
except Exception:  # pragma: no cover - Python 3.8
    try:
        from backports.zoneinfo import ZoneInfo  # type: ignore
    except Exception:
        ZoneInfo = None  # type: ignore

try:
    import fcntl  # POSIX advisory locks (MeshMonitor runs on Linux)
except Exception:  # pragma: no cover - Windows
    fcntl = None  # type: ignore

IPAWS_VERSION = "v1.1.0"
IPAWS_NAME = "IPAWS Emergency Alerts"
IPAWS_SOURCE = "ipaws-emergency-alerts"
IPAWS_REPO_URL = "https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts"
USER_AGENT = f"meshmonitor-{IPAWS_SOURCE}/{IPAWS_VERSION} (+{IPAWS_REPO_URL})"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ASSET_DIR = os.path.join(SCRIPT_DIR, "docs", "assets")

DISCLAIMER = ("Independent project. Not affiliated with FEMA or DHS. "
              "Not a replacement for official emergency alerts.")


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CAP_NS = "urn:oasis:names:tc:emergency:cap:1.2"
FEED_NS = "http://gov.fema.ipaws.services/feed"
_C = "{" + CAP_NS + "}"

DEFAULT_FEED_BASE = "https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest"
# IPAWS-OPEN IDG v4.02 section 9: feed path names.
FEEDS = ("public", "public_non_eas", "eas", "PublicWEA", "nwem")
# The feed returns at most 30 minutes of alerts per request (IDG 9.6).
FEED_MAX_WINDOW_S = 30 * 60
WINDOW_SAFETY_S = 60            # request at most 29 minutes back
WINDOW_OVERLAP_S = 120          # re-request the last 2 minutes (dedupe absorbs repeats)

MODES = ("demo", "live")

# MeshMonitor's documented script response limit.
MESHMONITOR_MAX_LEN = 200
MIN_MAX_LEN = 80
# Timer Trigger: hard ceiling on messages per run (operator setting is lower or equal).
MAX_TIMER_MESSAGES = 5
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MIN_POLL_S = 60
MAX_POLL_S = FEED_MAX_WINDOW_S - WINDOW_SAFETY_S - WINDOW_OVERLAP_S   # 1620 s (27 min)
DEFAULT_EXPIRY_S = 3600          # CAP alerts without <expires> are treated as active for 1 hour
HISTORY_MAX = 5000
LOCK_TIMEOUT_S = 8.0

STATUSES = ("Actual", "Exercise", "System", "Test", "Draft")
MSG_TYPES = ("Alert", "Update", "Cancel", "Ack", "Error")
SCOPES = ("Public", "Restricted", "Private")
SEVERITY_RANK = {"Extreme": 4, "Severe": 3, "Moderate": 2, "Minor": 1}
URGENCY_RANK = {"Immediate": 3, "Expected": 2, "Future": 1, "Past": 0}

# Message classes, each independently enabled by the operator.
CLS_ACTUAL = "actual"
CLS_NATIONAL_TEST = "national_test"
CLS_ROUTINE_TEST = "routine_test"
CLS_EXERCISE = "exercise"
CLS_IGNORED = "ignored"
CLASS_LABELS = {
    CLS_ACTUAL: "Actual emergencies",
    CLS_NATIONAL_TEST: "Nationwide EAS tests (NPT)",
    CLS_ROUTINE_TEST: "Routine tests (RMT, RWT, status Test)",
    CLS_EXERCISE: "Exercises and demonstrations (status Exercise, DMO)",
}
CLASS_SETTING = {
    CLS_ACTUAL: "receive_actual",
    CLS_NATIONAL_TEST: "receive_national_tests",
    CLS_ROUTINE_TEST: "receive_routine_tests",
    CLS_EXERCISE: "receive_exercises",
}
CLASS_PREFIX = {
    CLS_NATIONAL_TEST: "🧪 NATIONAL TEST ",
    CLS_ROUTINE_TEST: "🧪 TEST ",
    CLS_EXERCISE: "🎯 EXERCISE ",
}


# ---------------------------------------------------------------------------
# Event-code registry (extensible)
# ---------------------------------------------------------------------------
# Codes are the SAME/EAS event codes carried in CAP <eventCode valueName="SAME">.
# FCC Part 11 codes (47 CFR 11.31) plus additional codes accepted by IPAWS.
# Alerts without a registered SAME code are classified by their CAP <category>
# into a "CAP-..." pseudo-code so they can still be selected individually.
# To add a code: append one line here. (code: (name, category, emoji, default_on))

CATEGORIES: List[Tuple[str, str, str]] = [
    ("national", "National emergencies", "🇺🇸"),
    ("tests", "Tests and exercises", "🧪"),
    ("missing", "AMBER, missing persons and Blue Alerts", "🧒"),
    ("civil", "Civil emergencies, evacuation and shelter", "🚨"),
    ("hazmat", "Hazardous materials, fire and nuclear", "☣️"),
    ("health", "Water, food and public health", "🚰"),
    ("severe", "Tornado, severe storms and wind", "🌪️"),
    ("flood", "Floods and dams", "🌊"),
    ("tropical", "Hurricanes, tropical storms and storm surge", "🌀"),
    ("winter", "Winter storms and avalanches", "❄️"),
    ("geo", "Earthquakes, tsunamis, volcanoes and landslides", "🌋"),
    ("weather", "Other weather and marine", "🌦️"),
    ("cap", "CAP categories without a registered event code", "📣"),
]
CATEGORY_KEYS = tuple(c[0] for c in CATEGORIES)
WEATHER_CATEGORIES = ("severe", "flood", "tropical", "winter", "geo", "weather")

EVENT_REGISTRY: Dict[str, Tuple[str, str, str, bool]] = {
    # National
    "EAN": ("Emergency Action Notification", "national", "🚨", True),
    # Tests and exercises (governed by the class toggles as well)
    "NPT": ("Nationwide Test of the Emergency Alert System", "tests", "🧪", True),
    "RMT": ("Required Monthly Test", "tests", "🧪", True),
    "RWT": ("Required Weekly Test", "tests", "🧪", True),
    "DMO": ("Practice/Demo Warning", "tests", "🎯", True),
    # Missing persons
    "CAE": ("Child Abduction Emergency (AMBER Alert)", "missing", "🧒", True),
    "MEP": ("Missing and Endangered Persons", "missing", "🔎", True),
    "BLU": ("Blue Alert", "missing", "🔵", True),
    # Civil
    "CEM": ("Civil Emergency Message", "civil", "🚨", True),
    "CDW": ("Civil Danger Warning", "civil", "⚠️", True),
    "LAE": ("Local Area Emergency", "civil", "📢", True),
    "LEW": ("Law Enforcement Warning", "civil", "🚓", True),
    "EVI": ("Evacuation Immediate", "civil", "🏃", True),
    "EVA": ("Evacuation Watch", "civil", "🏃", False),
    "SPW": ("Shelter in Place Warning", "civil", "🏠", True),
    "TOE": ("911 Telephone Outage Emergency", "civil", "☎️", True),
    "ADR": ("Administrative Message", "civil", "📄", False),
    "NMN": ("Network Message Notification", "civil", "📡", False),
    "POS": ("Power Outage Advisory", "civil", "🔌", False),
    # Hazmat / fire / nuclear
    "HMW": ("Hazardous Materials Warning", "hazmat", "☣️", True),
    "RHW": ("Radiological Hazard Warning", "hazmat", "☢️", True),
    "NUW": ("Nuclear Power Plant Warning", "hazmat", "☢️", True),
    "BHW": ("Biological Hazard Warning", "hazmat", "☣️", True),
    "CHW": ("Chemical Hazard Warning", "hazmat", "☣️", True),
    "FRW": ("Fire Warning", "hazmat", "🔥", True),
    "IFW": ("Industrial Fire Warning", "hazmat", "🔥", True),
    # Health / water / food
    "BWW": ("Boil Water Warning", "health", "🚰", True),
    "CWW": ("Contaminated Water Warning", "health", "🚰", True),
    "DEW": ("Contagious Disease Warning", "health", "🦠", False),
    "FCW": ("Food Contamination Warning", "health", "🍽️", False),
    # Severe weather
    "TOR": ("Tornado Warning", "severe", "🌪️", True),
    "TOA": ("Tornado Watch", "severe", "🌪️", False),
    "SVR": ("Severe Thunderstorm Warning", "severe", "⛈️", True),
    "SVA": ("Severe Thunderstorm Watch", "severe", "⛈️", False),
    "SVS": ("Severe Weather Statement", "severe", "⛈️", False),
    "EWW": ("Extreme Wind Warning", "severe", "💨", True),
    # Floods
    "FFW": ("Flash Flood Warning", "flood", "🌊", True),
    "FFA": ("Flash Flood Watch", "flood", "🌊", False),
    "FFS": ("Flash Flood Statement", "flood", "🌊", False),
    "FLW": ("Flood Warning", "flood", "🌊", False),
    "FLA": ("Flood Watch", "flood", "🌊", False),
    "FLS": ("Flood Statement", "flood", "🌊", False),
    "CFW": ("Coastal Flood Warning", "flood", "🌊", False),
    "CFA": ("Coastal Flood Watch", "flood", "🌊", False),
    "DBW": ("Dam Break Warning", "flood", "🌊", True),
    "DBA": ("Dam Watch", "flood", "🌊", False),
    # Tropical
    "HUW": ("Hurricane Warning", "tropical", "🌀", True),
    "HUA": ("Hurricane Watch", "tropical", "🌀", False),
    "HLS": ("Hurricane Statement", "tropical", "🌀", False),
    "TRW": ("Tropical Storm Warning", "tropical", "🌀", True),
    "TRA": ("Tropical Storm Watch", "tropical", "🌀", False),
    "SSW": ("Storm Surge Warning", "tropical", "🌊", True),
    "SSA": ("Storm Surge Watch", "tropical", "🌊", False),
    # Winter
    "BZW": ("Blizzard Warning", "winter", "❄️", True),
    "WSW": ("Winter Storm Warning", "winter", "❄️", False),
    "WSA": ("Winter Storm Watch", "winter", "❄️", False),
    "AVW": ("Avalanche Warning", "winter", "🏔️", True),
    "AVA": ("Avalanche Watch", "winter", "🏔️", False),
    # Geophysical
    "EQW": ("Earthquake Warning", "geo", "🌎", True),
    "TSW": ("Tsunami Warning", "geo", "🌊", True),
    "TSA": ("Tsunami Watch", "geo", "🌊", False),
    "VOW": ("Volcano Warning", "geo", "🌋", True),
    "LSW": ("Land Slide Warning", "geo", "⛰️", True),
    # Other weather / marine
    "HWW": ("High Wind Warning", "weather", "💨", False),
    "HWA": ("High Wind Watch", "weather", "💨", False),
    "DSW": ("Dust Storm Warning", "weather", "🌫️", True),
    "SPS": ("Special Weather Statement", "weather", "🌦️", False),
    "SMW": ("Special Marine Warning", "weather", "⚓", False),
    "WFW": ("Wild Fire Warning", "weather", "🔥", True),
    "WFA": ("Wild Fire Watch", "weather", "🔥", False),
    "IBW": ("Iceberg Warning", "weather", "🧊", False),
    # CAP categories (CAP 1.2 <category> values) for alerts without a registered SAME code
    "CAP-GEO": ("CAP category: Geophysical", "cap", "🌎", False),
    "CAP-MET": ("CAP category: Meteorological", "cap", "🌦️", False),
    "CAP-SAFETY": ("CAP category: Public safety", "cap", "🚨", False),
    "CAP-SECURITY": ("CAP category: Security", "cap", "🛡️", False),
    "CAP-RESCUE": ("CAP category: Rescue and recovery", "cap", "🛟", False),
    "CAP-FIRE": ("CAP category: Fire", "cap", "🔥", False),
    "CAP-HEALTH": ("CAP category: Health", "cap", "🩺", False),
    "CAP-ENV": ("CAP category: Environmental", "cap", "🌿", False),
    "CAP-TRANSPORT": ("CAP category: Transportation", "cap", "🚧", False),
    "CAP-INFRA": ("CAP category: Infrastructure", "cap", "🏗️", False),
    "CAP-CBRNE": ("CAP category: CBRNE", "cap", "☣️", False),
    "CAP-OTHER": ("CAP category: Other", "cap", "📣", False),
}
CAP_CATEGORY_CODES = {
    "Geo": "CAP-GEO", "Met": "CAP-MET", "Safety": "CAP-SAFETY", "Security": "CAP-SECURITY",
    "Rescue": "CAP-RESCUE", "Fire": "CAP-FIRE", "Health": "CAP-HEALTH", "Env": "CAP-ENV",
    "Transport": "CAP-TRANSPORT", "Infra": "CAP-INFRA", "CBRNE": "CAP-CBRNE", "Other": "CAP-OTHER",
}
NATIONAL_CODES = ("EAN", "NPT")
MISSING_CODES = tuple(c for c, v in EVENT_REGISTRY.items() if v[1] == "missing")
DEFAULT_EVENT_CODES = tuple(c for c, v in EVENT_REGISTRY.items() if v[3])


def registry_entry(code: str) -> Tuple[str, str, str, bool]:
    return EVENT_REGISTRY.get(code) or (code, "unregistered", "📣", False)


# ---------------------------------------------------------------------------
# Geography (official Census FIPS codes; SAME = P + state FIPS + county FIPS)
# ---------------------------------------------------------------------------
# --- BEGIN GENERATED GEOGRAPHY (tools/build_geography.py) ---
GEO_SOURCE = "U.S. Census Bureau FIPS codes (2020 state/county files; 2024 gazetteer for CT planning regions)"
GEO_STATES: List[Tuple[str, str, str]] = [
    ("01", "AL", "Alabama"),
    ("02", "AK", "Alaska"),
    ("04", "AZ", "Arizona"),
    ("05", "AR", "Arkansas"),
    ("06", "CA", "California"),
    ("08", "CO", "Colorado"),
    ("09", "CT", "Connecticut"),
    ("10", "DE", "Delaware"),
    ("11", "DC", "District of Columbia"),
    ("12", "FL", "Florida"),
    ("13", "GA", "Georgia"),
    ("15", "HI", "Hawaii"),
    ("16", "ID", "Idaho"),
    ("17", "IL", "Illinois"),
    ("18", "IN", "Indiana"),
    ("19", "IA", "Iowa"),
    ("20", "KS", "Kansas"),
    ("21", "KY", "Kentucky"),
    ("22", "LA", "Louisiana"),
    ("23", "ME", "Maine"),
    ("24", "MD", "Maryland"),
    ("25", "MA", "Massachusetts"),
    ("26", "MI", "Michigan"),
    ("27", "MN", "Minnesota"),
    ("28", "MS", "Mississippi"),
    ("29", "MO", "Missouri"),
    ("30", "MT", "Montana"),
    ("31", "NE", "Nebraska"),
    ("32", "NV", "Nevada"),
    ("33", "NH", "New Hampshire"),
    ("34", "NJ", "New Jersey"),
    ("35", "NM", "New Mexico"),
    ("36", "NY", "New York"),
    ("37", "NC", "North Carolina"),
    ("38", "ND", "North Dakota"),
    ("39", "OH", "Ohio"),
    ("40", "OK", "Oklahoma"),
    ("41", "OR", "Oregon"),
    ("42", "PA", "Pennsylvania"),
    ("44", "RI", "Rhode Island"),
    ("45", "SC", "South Carolina"),
    ("46", "SD", "South Dakota"),
    ("47", "TN", "Tennessee"),
    ("48", "TX", "Texas"),
    ("49", "UT", "Utah"),
    ("50", "VT", "Vermont"),
    ("51", "VA", "Virginia"),
    ("53", "WA", "Washington"),
    ("54", "WV", "West Virginia"),
    ("55", "WI", "Wisconsin"),
    ("56", "WY", "Wyoming"),
    ("60", "AS", "American Samoa"),
    ("66", "GU", "Guam"),
    ("69", "MP", "Commonwealth of the Northern Mariana Islands"),
    ("72", "PR", "Puerto Rico"),
    ("74", "UM", "U.S. Minor Outlying Islands"),
    ("78", "VI", "United States Virgin Islands"),
]
GEO_COUNTIES_PACKED = """
01|001Autauga County;003Baldwin County;005Barbour County;007Bibb County;009Blount County;011Bullock County;013Butler County;015Calhoun County;017Chambers County;019Cherokee County;021Chilton County;023Choctaw County;025Clarke County;027Clay County;029Cleburne County;031Coffee County;033Colbert County;035Conecuh County;037Coosa County;039Covington County;041Crenshaw County;043Cullman County;045Dale County;047Dallas County;049DeKalb County;051Elmore County;053Escambia County;055Etowah County;057Fayette County;059Franklin County;061Geneva County;063Greene County;065Hale County;067Henry County;069Houston County;071Jackson County;073Jefferson County;075Lamar County;077Lauderdale County;079Lawrence County;081Lee County;083Limestone County;085Lowndes County;087Macon County;089Madison County;091Marengo County;093Marion County;095Marshall County;097Mobile County;099Monroe County;101Montgomery County;103Morgan County;105Perry County;107Pickens County;109Pike County;111Randolph County;113Russell County;115St. Clair County;117Shelby County;119Sumter County;121Talladega County;123Tallapoosa County;125Tuscaloosa County;127Walker County;129Washington County;131Wilcox County;133Winston County
02|013Aleutians East Borough;016Aleutians West Census Area;020Anchorage Municipality;050Bethel Census Area;060Bristol Bay Borough;063Chugach Census Area;066Copper River Census Area;068Denali Borough;070Dillingham Census Area;090Fairbanks North Star Borough;100Haines Borough;105Hoonah-Angoon Census Area;110Juneau City and Borough;122Kenai Peninsula Borough;130Ketchikan Gateway Borough;150Kodiak Island Borough;158Kusilvak Census Area;164Lake and Peninsula Borough;170Matanuska-Susitna Borough;180Nome Census Area;185North Slope Borough;188Northwest Arctic Borough;195Petersburg Borough;198Prince of Wales-Hyder Census Area;220Sitka City and Borough;230Skagway Municipality;240Southeast Fairbanks Census Area;275Wrangell City and Borough;282Yakutat City and Borough;290Yukon-Koyukuk Census Area
04|001Apache County;003Cochise County;005Coconino County;007Gila County;009Graham County;011Greenlee County;012La Paz County;013Maricopa County;015Mohave County;017Navajo County;019Pima County;021Pinal County;023Santa Cruz County;025Yavapai County;027Yuma County
05|001Arkansas County;003Ashley County;005Baxter County;007Benton County;009Boone County;011Bradley County;013Calhoun County;015Carroll County;017Chicot County;019Clark County;021Clay County;023Cleburne County;025Cleveland County;027Columbia County;029Conway County;031Craighead County;033Crawford County;035Crittenden County;037Cross County;039Dallas County;041Desha County;043Drew County;045Faulkner County;047Franklin County;049Fulton County;051Garland County;053Grant County;055Greene County;057Hempstead County;059Hot Spring County;061Howard County;063Independence County;065Izard County;067Jackson County;069Jefferson County;071Johnson County;073Lafayette County;075Lawrence County;077Lee County;079Lincoln County;081Little River County;083Logan County;085Lonoke County;087Madison County;089Marion County;091Miller County;093Mississippi County;095Monroe County;097Montgomery County;099Nevada County;101Newton County;103Ouachita County;105Perry County;107Phillips County;109Pike County;111Poinsett County;113Polk County;115Pope County;117Prairie County;119Pulaski County;121Randolph County;123St. Francis County;125Saline County;127Scott County;129Searcy County;131Sebastian County;133Sevier County;135Sharp County;137Stone County;139Union County;141Van Buren County;143Washington County;145White County;147Woodruff County;149Yell County
06|001Alameda County;003Alpine County;005Amador County;007Butte County;009Calaveras County;011Colusa County;013Contra Costa County;015Del Norte County;017El Dorado County;019Fresno County;021Glenn County;023Humboldt County;025Imperial County;027Inyo County;029Kern County;031Kings County;033Lake County;035Lassen County;037Los Angeles County;039Madera County;041Marin County;043Mariposa County;045Mendocino County;047Merced County;049Modoc County;051Mono County;053Monterey County;055Napa County;057Nevada County;059Orange County;061Placer County;063Plumas County;065Riverside County;067Sacramento County;069San Benito County;071San Bernardino County;073San Diego County;075San Francisco County;077San Joaquin County;079San Luis Obispo County;081San Mateo County;083Santa Barbara County;085Santa Clara County;087Santa Cruz County;089Shasta County;091Sierra County;093Siskiyou County;095Solano County;097Sonoma County;099Stanislaus County;101Sutter County;103Tehama County;105Trinity County;107Tulare County;109Tuolumne County;111Ventura County;113Yolo County;115Yuba County
08|001Adams County;003Alamosa County;005Arapahoe County;007Archuleta County;009Baca County;011Bent County;013Boulder County;014Broomfield County;015Chaffee County;017Cheyenne County;019Clear Creek County;021Conejos County;023Costilla County;025Crowley County;027Custer County;029Delta County;031Denver County;033Dolores County;035Douglas County;037Eagle County;039Elbert County;041El Paso County;043Fremont County;045Garfield County;047Gilpin County;049Grand County;051Gunnison County;053Hinsdale County;055Huerfano County;057Jackson County;059Jefferson County;061Kiowa County;063Kit Carson County;065Lake County;067La Plata County;069Larimer County;071Las Animas County;073Lincoln County;075Logan County;077Mesa County;079Mineral County;081Moffat County;083Montezuma County;085Montrose County;087Morgan County;089Otero County;091Ouray County;093Park County;095Phillips County;097Pitkin County;099Prowers County;101Pueblo County;103Rio Blanco County;105Rio Grande County;107Routt County;109Saguache County;111San Juan County;113San Miguel County;115Sedgwick County;117Summit County;119Teller County;121Washington County;123Weld County;125Yuma County
09|001Fairfield County (legacy);003Hartford County (legacy);005Litchfield County (legacy);007Middlesex County (legacy);009New Haven County (legacy);011New London County (legacy);013Tolland County (legacy);015Windham County (legacy);110Capitol Planning Region;120Greater Bridgeport Planning Region;130Lower Connecticut River Valley Planning Region;140Naugatuck Valley Planning Region;150Northeastern Connecticut Planning Region;160Northwest Hills Planning Region;170South Central Connecticut Planning Region;180Southeastern Connecticut Planning Region;190Western Connecticut Planning Region
10|001Kent County;003New Castle County;005Sussex County
11|001District of Columbia
12|001Alachua County;003Baker County;005Bay County;007Bradford County;009Brevard County;011Broward County;013Calhoun County;015Charlotte County;017Citrus County;019Clay County;021Collier County;023Columbia County;027DeSoto County;029Dixie County;031Duval County;033Escambia County;035Flagler County;037Franklin County;039Gadsden County;041Gilchrist County;043Glades County;045Gulf County;047Hamilton County;049Hardee County;051Hendry County;053Hernando County;055Highlands County;057Hillsborough County;059Holmes County;061Indian River County;063Jackson County;065Jefferson County;067Lafayette County;069Lake County;071Lee County;073Leon County;075Levy County;077Liberty County;079Madison County;081Manatee County;083Marion County;085Martin County;086Miami-Dade County;087Monroe County;089Nassau County;091Okaloosa County;093Okeechobee County;095Orange County;097Osceola County;099Palm Beach County;101Pasco County;103Pinellas County;105Polk County;107Putnam County;109St. Johns County;111St. Lucie County;113Santa Rosa County;115Sarasota County;117Seminole County;119Sumter County;121Suwannee County;123Taylor County;125Union County;127Volusia County;129Wakulla County;131Walton County;133Washington County
13|001Appling County;003Atkinson County;005Bacon County;007Baker County;009Baldwin County;011Banks County;013Barrow County;015Bartow County;017Ben Hill County;019Berrien County;021Bibb County;023Bleckley County;025Brantley County;027Brooks County;029Bryan County;031Bulloch County;033Burke County;035Butts County;037Calhoun County;039Camden County;043Candler County;045Carroll County;047Catoosa County;049Charlton County;051Chatham County;053Chattahoochee County;055Chattooga County;057Cherokee County;059Clarke County;061Clay County;063Clayton County;065Clinch County;067Cobb County;069Coffee County;071Colquitt County;073Columbia County;075Cook County;077Coweta County;079Crawford County;081Crisp County;083Dade County;085Dawson County;087Decatur County;089DeKalb County;091Dodge County;093Dooly County;095Dougherty County;097Douglas County;099Early County;101Echols County;103Effingham County;105Elbert County;107Emanuel County;109Evans County;111Fannin County;113Fayette County;115Floyd County;117Forsyth County;119Franklin County;121Fulton County;123Gilmer County;125Glascock County;127Glynn County;129Gordon County;131Grady County;133Greene County;135Gwinnett County;137Habersham County;139Hall County;141Hancock County;143Haralson County;145Harris County;147Hart County;149Heard County;151Henry County;153Houston County;155Irwin County;157Jackson County;159Jasper County;161Jeff Davis County;163Jefferson County;165Jenkins County;167Johnson County;169Jones County;171Lamar County;173Lanier County;175Laurens County;177Lee County;179Liberty County;181Lincoln County;183Long County;185Lowndes County;187Lumpkin County;189McDuffie County;191McIntosh County;193Macon County;195Madison County;197Marion County;199Meriwether County;201Miller County;205Mitchell County;207Monroe County;209Montgomery County;211Morgan County;213Murray County;215Muscogee County;217Newton County;219Oconee County;221Oglethorpe County;223Paulding County;225Peach County;227Pickens County;229Pierce County;231Pike County;233Polk County;235Pulaski County;237Putnam County;239Quitman County;241Rabun County;243Randolph County;245Richmond County;247Rockdale County;249Schley County;251Screven County;253Seminole County;255Spalding County;257Stephens County;259Stewart County;261Sumter County;263Talbot County;265Taliaferro County;267Tattnall County;269Taylor County;271Telfair County;273Terrell County;275Thomas County;277Tift County;279Toombs County;281Towns County;283Treutlen County;285Troup County;287Turner County;289Twiggs County;291Union County;293Upson County;295Walker County;297Walton County;299Ware County;301Warren County;303Washington County;305Wayne County;307Webster County;309Wheeler County;311White County;313Whitfield County;315Wilcox County;317Wilkes County;319Wilkinson County;321Worth County
15|001Hawaii County;003Honolulu County;005Kalawao County;007Kauai County;009Maui County
16|001Ada County;003Adams County;005Bannock County;007Bear Lake County;009Benewah County;011Bingham County;013Blaine County;015Boise County;017Bonner County;019Bonneville County;021Boundary County;023Butte County;025Camas County;027Canyon County;029Caribou County;031Cassia County;033Clark County;035Clearwater County;037Custer County;039Elmore County;041Franklin County;043Fremont County;045Gem County;047Gooding County;049Idaho County;051Jefferson County;053Jerome County;055Kootenai County;057Latah County;059Lemhi County;061Lewis County;063Lincoln County;065Madison County;067Minidoka County;069Nez Perce County;071Oneida County;073Owyhee County;075Payette County;077Power County;079Shoshone County;081Teton County;083Twin Falls County;085Valley County;087Washington County
17|001Adams County;003Alexander County;005Bond County;007Boone County;009Brown County;011Bureau County;013Calhoun County;015Carroll County;017Cass County;019Champaign County;021Christian County;023Clark County;025Clay County;027Clinton County;029Coles County;031Cook County;033Crawford County;035Cumberland County;037DeKalb County;039De Witt County;041Douglas County;043DuPage County;045Edgar County;047Edwards County;049Effingham County;051Fayette County;053Ford County;055Franklin County;057Fulton County;059Gallatin County;061Greene County;063Grundy County;065Hamilton County;067Hancock County;069Hardin County;071Henderson County;073Henry County;075Iroquois County;077Jackson County;079Jasper County;081Jefferson County;083Jersey County;085Jo Daviess County;087Johnson County;089Kane County;091Kankakee County;093Kendall County;095Knox County;097Lake County;099LaSalle County;101Lawrence County;103Lee County;105Livingston County;107Logan County;109McDonough County;111McHenry County;113McLean County;115Macon County;117Macoupin County;119Madison County;121Marion County;123Marshall County;125Mason County;127Massac County;129Menard County;131Mercer County;133Monroe County;135Montgomery County;137Morgan County;139Moultrie County;141Ogle County;143Peoria County;145Perry County;147Piatt County;149Pike County;151Pope County;153Pulaski County;155Putnam County;157Randolph County;159Richland County;161Rock Island County;163St. Clair County;165Saline County;167Sangamon County;169Schuyler County;171Scott County;173Shelby County;175Stark County;177Stephenson County;179Tazewell County;181Union County;183Vermilion County;185Wabash County;187Warren County;189Washington County;191Wayne County;193White County;195Whiteside County;197Will County;199Williamson County;201Winnebago County;203Woodford County
18|001Adams County;003Allen County;005Bartholomew County;007Benton County;009Blackford County;011Boone County;013Brown County;015Carroll County;017Cass County;019Clark County;021Clay County;023Clinton County;025Crawford County;027Daviess County;029Dearborn County;031Decatur County;033DeKalb County;035Delaware County;037Dubois County;039Elkhart County;041Fayette County;043Floyd County;045Fountain County;047Franklin County;049Fulton County;051Gibson County;053Grant County;055Greene County;057Hamilton County;059Hancock County;061Harrison County;063Hendricks County;065Henry County;067Howard County;069Huntington County;071Jackson County;073Jasper County;075Jay County;077Jefferson County;079Jennings County;081Johnson County;083Knox County;085Kosciusko County;087LaGrange County;089Lake County;091LaPorte County;093Lawrence County;095Madison County;097Marion County;099Marshall County;101Martin County;103Miami County;105Monroe County;107Montgomery County;109Morgan County;111Newton County;113Noble County;115Ohio County;117Orange County;119Owen County;121Parke County;123Perry County;125Pike County;127Porter County;129Posey County;131Pulaski County;133Putnam County;135Randolph County;137Ripley County;139Rush County;141St. Joseph County;143Scott County;145Shelby County;147Spencer County;149Starke County;151Steuben County;153Sullivan County;155Switzerland County;157Tippecanoe County;159Tipton County;161Union County;163Vanderburgh County;165Vermillion County;167Vigo County;169Wabash County;171Warren County;173Warrick County;175Washington County;177Wayne County;179Wells County;181White County;183Whitley County
19|001Adair County;003Adams County;005Allamakee County;007Appanoose County;009Audubon County;011Benton County;013Black Hawk County;015Boone County;017Bremer County;019Buchanan County;021Buena Vista County;023Butler County;025Calhoun County;027Carroll County;029Cass County;031Cedar County;033Cerro Gordo County;035Cherokee County;037Chickasaw County;039Clarke County;041Clay County;043Clayton County;045Clinton County;047Crawford County;049Dallas County;051Davis County;053Decatur County;055Delaware County;057Des Moines County;059Dickinson County;061Dubuque County;063Emmet County;065Fayette County;067Floyd County;069Franklin County;071Fremont County;073Greene County;075Grundy County;077Guthrie County;079Hamilton County;081Hancock County;083Hardin County;085Harrison County;087Henry County;089Howard County;091Humboldt County;093Ida County;095Iowa County;097Jackson County;099Jasper County;101Jefferson County;103Johnson County;105Jones County;107Keokuk County;109Kossuth County;111Lee County;113Linn County;115Louisa County;117Lucas County;119Lyon County;121Madison County;123Mahaska County;125Marion County;127Marshall County;129Mills County;131Mitchell County;133Monona County;135Monroe County;137Montgomery County;139Muscatine County;141O'Brien County;143Osceola County;145Page County;147Palo Alto County;149Plymouth County;151Pocahontas County;153Polk County;155Pottawattamie County;157Poweshiek County;159Ringgold County;161Sac County;163Scott County;165Shelby County;167Sioux County;169Story County;171Tama County;173Taylor County;175Union County;177Van Buren County;179Wapello County;181Warren County;183Washington County;185Wayne County;187Webster County;189Winnebago County;191Winneshiek County;193Woodbury County;195Worth County;197Wright County
20|001Allen County;003Anderson County;005Atchison County;007Barber County;009Barton County;011Bourbon County;013Brown County;015Butler County;017Chase County;019Chautauqua County;021Cherokee County;023Cheyenne County;025Clark County;027Clay County;029Cloud County;031Coffey County;033Comanche County;035Cowley County;037Crawford County;039Decatur County;041Dickinson County;043Doniphan County;045Douglas County;047Edwards County;049Elk County;051Ellis County;053Ellsworth County;055Finney County;057Ford County;059Franklin County;061Geary County;063Gove County;065Graham County;067Grant County;069Gray County;071Greeley County;073Greenwood County;075Hamilton County;077Harper County;079Harvey County;081Haskell County;083Hodgeman County;085Jackson County;087Jefferson County;089Jewell County;091Johnson County;093Kearny County;095Kingman County;097Kiowa County;099Labette County;101Lane County;103Leavenworth County;105Lincoln County;107Linn County;109Logan County;111Lyon County;113McPherson County;115Marion County;117Marshall County;119Meade County;121Miami County;123Mitchell County;125Montgomery County;127Morris County;129Morton County;131Nemaha County;133Neosho County;135Ness County;137Norton County;139Osage County;141Osborne County;143Ottawa County;145Pawnee County;147Phillips County;149Pottawatomie County;151Pratt County;153Rawlins County;155Reno County;157Republic County;159Rice County;161Riley County;163Rooks County;165Rush County;167Russell County;169Saline County;171Scott County;173Sedgwick County;175Seward County;177Shawnee County;179Sheridan County;181Sherman County;183Smith County;185Stafford County;187Stanton County;189Stevens County;191Sumner County;193Thomas County;195Trego County;197Wabaunsee County;199Wallace County;201Washington County;203Wichita County;205Wilson County;207Woodson County;209Wyandotte County
21|001Adair County;003Allen County;005Anderson County;007Ballard County;009Barren County;011Bath County;013Bell County;015Boone County;017Bourbon County;019Boyd County;021Boyle County;023Bracken County;025Breathitt County;027Breckinridge County;029Bullitt County;031Butler County;033Caldwell County;035Calloway County;037Campbell County;039Carlisle County;041Carroll County;043Carter County;045Casey County;047Christian County;049Clark County;051Clay County;053Clinton County;055Crittenden County;057Cumberland County;059Daviess County;061Edmonson County;063Elliott County;065Estill County;067Fayette County;069Fleming County;071Floyd County;073Franklin County;075Fulton County;077Gallatin County;079Garrard County;081Grant County;083Graves County;085Grayson County;087Green County;089Greenup County;091Hancock County;093Hardin County;095Harlan County;097Harrison County;099Hart County;101Henderson County;103Henry County;105Hickman County;107Hopkins County;109Jackson County;111Jefferson County;113Jessamine County;115Johnson County;117Kenton County;119Knott County;121Knox County;123Larue County;125Laurel County;127Lawrence County;129Lee County;131Leslie County;133Letcher County;135Lewis County;137Lincoln County;139Livingston County;141Logan County;143Lyon County;145McCracken County;147McCreary County;149McLean County;151Madison County;153Magoffin County;155Marion County;157Marshall County;159Martin County;161Mason County;163Meade County;165Menifee County;167Mercer County;169Metcalfe County;171Monroe County;173Montgomery County;175Morgan County;177Muhlenberg County;179Nelson County;181Nicholas County;183Ohio County;185Oldham County;187Owen County;189Owsley County;191Pendleton County;193Perry County;195Pike County;197Powell County;199Pulaski County;201Robertson County;203Rockcastle County;205Rowan County;207Russell County;209Scott County;211Shelby County;213Simpson County;215Spencer County;217Taylor County;219Todd County;221Trigg County;223Trimble County;225Union County;227Warren County;229Washington County;231Wayne County;233Webster County;235Whitley County;237Wolfe County;239Woodford County
22|001Acadia Parish;003Allen Parish;005Ascension Parish;007Assumption Parish;009Avoyelles Parish;011Beauregard Parish;013Bienville Parish;015Bossier Parish;017Caddo Parish;019Calcasieu Parish;021Caldwell Parish;023Cameron Parish;025Catahoula Parish;027Claiborne Parish;029Concordia Parish;031De Soto Parish;033East Baton Rouge Parish;035East Carroll Parish;037East Feliciana Parish;039Evangeline Parish;041Franklin Parish;043Grant Parish;045Iberia Parish;047Iberville Parish;049Jackson Parish;051Jefferson Parish;053Jefferson Davis Parish;055Lafayette Parish;057Lafourche Parish;059LaSalle Parish;061Lincoln Parish;063Livingston Parish;065Madison Parish;067Morehouse Parish;069Natchitoches Parish;071Orleans Parish;073Ouachita Parish;075Plaquemines Parish;077Pointe Coupee Parish;079Rapides Parish;081Red River Parish;083Richland Parish;085Sabine Parish;087St. Bernard Parish;089St. Charles Parish;091St. Helena Parish;093St. James Parish;095St. John the Baptist Parish;097St. Landry Parish;099St. Martin Parish;101St. Mary Parish;103St. Tammany Parish;105Tangipahoa Parish;107Tensas Parish;109Terrebonne Parish;111Union Parish;113Vermilion Parish;115Vernon Parish;117Washington Parish;119Webster Parish;121West Baton Rouge Parish;123West Carroll Parish;125West Feliciana Parish;127Winn Parish
23|001Androscoggin County;003Aroostook County;005Cumberland County;007Franklin County;009Hancock County;011Kennebec County;013Knox County;015Lincoln County;017Oxford County;019Penobscot County;021Piscataquis County;023Sagadahoc County;025Somerset County;027Waldo County;029Washington County;031York County
24|001Allegany County;003Anne Arundel County;005Baltimore County;009Calvert County;011Caroline County;013Carroll County;015Cecil County;017Charles County;019Dorchester County;021Frederick County;023Garrett County;025Harford County;027Howard County;029Kent County;031Montgomery County;033Prince George's County;035Queen Anne's County;037St. Mary's County;039Somerset County;041Talbot County;043Washington County;045Wicomico County;047Worcester County;510Baltimore city
25|001Barnstable County;003Berkshire County;005Bristol County;007Dukes County;009Essex County;011Franklin County;013Hampden County;015Hampshire County;017Middlesex County;019Nantucket County;021Norfolk County;023Plymouth County;025Suffolk County;027Worcester County
26|001Alcona County;003Alger County;005Allegan County;007Alpena County;009Antrim County;011Arenac County;013Baraga County;015Barry County;017Bay County;019Benzie County;021Berrien County;023Branch County;025Calhoun County;027Cass County;029Charlevoix County;031Cheboygan County;033Chippewa County;035Clare County;037Clinton County;039Crawford County;041Delta County;043Dickinson County;045Eaton County;047Emmet County;049Genesee County;051Gladwin County;053Gogebic County;055Grand Traverse County;057Gratiot County;059Hillsdale County;061Houghton County;063Huron County;065Ingham County;067Ionia County;069Iosco County;071Iron County;073Isabella County;075Jackson County;077Kalamazoo County;079Kalkaska County;081Kent County;083Keweenaw County;085Lake County;087Lapeer County;089Leelanau County;091Lenawee County;093Livingston County;095Luce County;097Mackinac County;099Macomb County;101Manistee County;103Marquette County;105Mason County;107Mecosta County;109Menominee County;111Midland County;113Missaukee County;115Monroe County;117Montcalm County;119Montmorency County;121Muskegon County;123Newaygo County;125Oakland County;127Oceana County;129Ogemaw County;131Ontonagon County;133Osceola County;135Oscoda County;137Otsego County;139Ottawa County;141Presque Isle County;143Roscommon County;145Saginaw County;147St. Clair County;149St. Joseph County;151Sanilac County;153Schoolcraft County;155Shiawassee County;157Tuscola County;159Van Buren County;161Washtenaw County;163Wayne County;165Wexford County
27|001Aitkin County;003Anoka County;005Becker County;007Beltrami County;009Benton County;011Big Stone County;013Blue Earth County;015Brown County;017Carlton County;019Carver County;021Cass County;023Chippewa County;025Chisago County;027Clay County;029Clearwater County;031Cook County;033Cottonwood County;035Crow Wing County;037Dakota County;039Dodge County;041Douglas County;043Faribault County;045Fillmore County;047Freeborn County;049Goodhue County;051Grant County;053Hennepin County;055Houston County;057Hubbard County;059Isanti County;061Itasca County;063Jackson County;065Kanabec County;067Kandiyohi County;069Kittson County;071Koochiching County;073Lac qui Parle County;075Lake County;077Lake of the Woods County;079Le Sueur County;081Lincoln County;083Lyon County;085McLeod County;087Mahnomen County;089Marshall County;091Martin County;093Meeker County;095Mille Lacs County;097Morrison County;099Mower County;101Murray County;103Nicollet County;105Nobles County;107Norman County;109Olmsted County;111Otter Tail County;113Pennington County;115Pine County;117Pipestone County;119Polk County;121Pope County;123Ramsey County;125Red Lake County;127Redwood County;129Renville County;131Rice County;133Rock County;135Roseau County;137St. Louis County;139Scott County;141Sherburne County;143Sibley County;145Stearns County;147Steele County;149Stevens County;151Swift County;153Todd County;155Traverse County;157Wabasha County;159Wadena County;161Waseca County;163Washington County;165Watonwan County;167Wilkin County;169Winona County;171Wright County;173Yellow Medicine County
28|001Adams County;003Alcorn County;005Amite County;007Attala County;009Benton County;011Bolivar County;013Calhoun County;015Carroll County;017Chickasaw County;019Choctaw County;021Claiborne County;023Clarke County;025Clay County;027Coahoma County;029Copiah County;031Covington County;033DeSoto County;035Forrest County;037Franklin County;039George County;041Greene County;043Grenada County;045Hancock County;047Harrison County;049Hinds County;051Holmes County;053Humphreys County;055Issaquena County;057Itawamba County;059Jackson County;061Jasper County;063Jefferson County;065Jefferson Davis County;067Jones County;069Kemper County;071Lafayette County;073Lamar County;075Lauderdale County;077Lawrence County;079Leake County;081Lee County;083Leflore County;085Lincoln County;087Lowndes County;089Madison County;091Marion County;093Marshall County;095Monroe County;097Montgomery County;099Neshoba County;101Newton County;103Noxubee County;105Oktibbeha County;107Panola County;109Pearl River County;111Perry County;113Pike County;115Pontotoc County;117Prentiss County;119Quitman County;121Rankin County;123Scott County;125Sharkey County;127Simpson County;129Smith County;131Stone County;133Sunflower County;135Tallahatchie County;137Tate County;139Tippah County;141Tishomingo County;143Tunica County;145Union County;147Walthall County;149Warren County;151Washington County;153Wayne County;155Webster County;157Wilkinson County;159Winston County;161Yalobusha County;163Yazoo County
29|001Adair County;003Andrew County;005Atchison County;007Audrain County;009Barry County;011Barton County;013Bates County;015Benton County;017Bollinger County;019Boone County;021Buchanan County;023Butler County;025Caldwell County;027Callaway County;029Camden County;031Cape Girardeau County;033Carroll County;035Carter County;037Cass County;039Cedar County;041Chariton County;043Christian County;045Clark County;047Clay County;049Clinton County;051Cole County;053Cooper County;055Crawford County;057Dade County;059Dallas County;061Daviess County;063DeKalb County;065Dent County;067Douglas County;069Dunklin County;071Franklin County;073Gasconade County;075Gentry County;077Greene County;079Grundy County;081Harrison County;083Henry County;085Hickory County;087Holt County;089Howard County;091Howell County;093Iron County;095Jackson County;097Jasper County;099Jefferson County;101Johnson County;103Knox County;105Laclede County;107Lafayette County;109Lawrence County;111Lewis County;113Lincoln County;115Linn County;117Livingston County;119McDonald County;121Macon County;123Madison County;125Maries County;127Marion County;129Mercer County;131Miller County;133Mississippi County;135Moniteau County;137Monroe County;139Montgomery County;141Morgan County;143New Madrid County;145Newton County;147Nodaway County;149Oregon County;151Osage County;153Ozark County;155Pemiscot County;157Perry County;159Pettis County;161Phelps County;163Pike County;165Platte County;167Polk County;169Pulaski County;171Putnam County;173Ralls County;175Randolph County;177Ray County;179Reynolds County;181Ripley County;183St. Charles County;185St. Clair County;186Ste. Genevieve County;187St. Francois County;189St. Louis County;195Saline County;197Schuyler County;199Scotland County;201Scott County;203Shannon County;205Shelby County;207Stoddard County;209Stone County;211Sullivan County;213Taney County;215Texas County;217Vernon County;219Warren County;221Washington County;223Wayne County;225Webster County;227Worth County;229Wright County;510St. Louis city
30|001Beaverhead County;003Big Horn County;005Blaine County;007Broadwater County;009Carbon County;011Carter County;013Cascade County;015Chouteau County;017Custer County;019Daniels County;021Dawson County;023Deer Lodge County;025Fallon County;027Fergus County;029Flathead County;031Gallatin County;033Garfield County;035Glacier County;037Golden Valley County;039Granite County;041Hill County;043Jefferson County;045Judith Basin County;047Lake County;049Lewis and Clark County;051Liberty County;053Lincoln County;055McCone County;057Madison County;059Meagher County;061Mineral County;063Missoula County;065Musselshell County;067Park County;069Petroleum County;071Phillips County;073Pondera County;075Powder River County;077Powell County;079Prairie County;081Ravalli County;083Richland County;085Roosevelt County;087Rosebud County;089Sanders County;091Sheridan County;093Silver Bow County;095Stillwater County;097Sweet Grass County;099Teton County;101Toole County;103Treasure County;105Valley County;107Wheatland County;109Wibaux County;111Yellowstone County
31|001Adams County;003Antelope County;005Arthur County;007Banner County;009Blaine County;011Boone County;013Box Butte County;015Boyd County;017Brown County;019Buffalo County;021Burt County;023Butler County;025Cass County;027Cedar County;029Chase County;031Cherry County;033Cheyenne County;035Clay County;037Colfax County;039Cuming County;041Custer County;043Dakota County;045Dawes County;047Dawson County;049Deuel County;051Dixon County;053Dodge County;055Douglas County;057Dundy County;059Fillmore County;061Franklin County;063Frontier County;065Furnas County;067Gage County;069Garden County;071Garfield County;073Gosper County;075Grant County;077Greeley County;079Hall County;081Hamilton County;083Harlan County;085Hayes County;087Hitchcock County;089Holt County;091Hooker County;093Howard County;095Jefferson County;097Johnson County;099Kearney County;101Keith County;103Keya Paha County;105Kimball County;107Knox County;109Lancaster County;111Lincoln County;113Logan County;115Loup County;117McPherson County;119Madison County;121Merrick County;123Morrill County;125Nance County;127Nemaha County;129Nuckolls County;131Otoe County;133Pawnee County;135Perkins County;137Phelps County;139Pierce County;141Platte County;143Polk County;145Red Willow County;147Richardson County;149Rock County;151Saline County;153Sarpy County;155Saunders County;157Scotts Bluff County;159Seward County;161Sheridan County;163Sherman County;165Sioux County;167Stanton County;169Thayer County;171Thomas County;173Thurston County;175Valley County;177Washington County;179Wayne County;181Webster County;183Wheeler County;185York County
32|001Churchill County;003Clark County;005Douglas County;007Elko County;009Esmeralda County;011Eureka County;013Humboldt County;015Lander County;017Lincoln County;019Lyon County;021Mineral County;023Nye County;027Pershing County;029Storey County;031Washoe County;033White Pine County;510Carson City
33|001Belknap County;003Carroll County;005Cheshire County;007Coos County;009Grafton County;011Hillsborough County;013Merrimack County;015Rockingham County;017Strafford County;019Sullivan County
34|001Atlantic County;003Bergen County;005Burlington County;007Camden County;009Cape May County;011Cumberland County;013Essex County;015Gloucester County;017Hudson County;019Hunterdon County;021Mercer County;023Middlesex County;025Monmouth County;027Morris County;029Ocean County;031Passaic County;033Salem County;035Somerset County;037Sussex County;039Union County;041Warren County
35|001Bernalillo County;003Catron County;005Chaves County;006Cibola County;007Colfax County;009Curry County;011De Baca County;013Doña Ana County;015Eddy County;017Grant County;019Guadalupe County;021Harding County;023Hidalgo County;025Lea County;027Lincoln County;028Los Alamos County;029Luna County;031McKinley County;033Mora County;035Otero County;037Quay County;039Rio Arriba County;041Roosevelt County;043Sandoval County;045San Juan County;047San Miguel County;049Santa Fe County;051Sierra County;053Socorro County;055Taos County;057Torrance County;059Union County;061Valencia County
36|001Albany County;003Allegany County;005Bronx County;007Broome County;009Cattaraugus County;011Cayuga County;013Chautauqua County;015Chemung County;017Chenango County;019Clinton County;021Columbia County;023Cortland County;025Delaware County;027Dutchess County;029Erie County;031Essex County;033Franklin County;035Fulton County;037Genesee County;039Greene County;041Hamilton County;043Herkimer County;045Jefferson County;047Kings County;049Lewis County;051Livingston County;053Madison County;055Monroe County;057Montgomery County;059Nassau County;061New York County;063Niagara County;065Oneida County;067Onondaga County;069Ontario County;071Orange County;073Orleans County;075Oswego County;077Otsego County;079Putnam County;081Queens County;083Rensselaer County;085Richmond County;087Rockland County;089St. Lawrence County;091Saratoga County;093Schenectady County;095Schoharie County;097Schuyler County;099Seneca County;101Steuben County;103Suffolk County;105Sullivan County;107Tioga County;109Tompkins County;111Ulster County;113Warren County;115Washington County;117Wayne County;119Westchester County;121Wyoming County;123Yates County
37|001Alamance County;003Alexander County;005Alleghany County;007Anson County;009Ashe County;011Avery County;013Beaufort County;015Bertie County;017Bladen County;019Brunswick County;021Buncombe County;023Burke County;025Cabarrus County;027Caldwell County;029Camden County;031Carteret County;033Caswell County;035Catawba County;037Chatham County;039Cherokee County;041Chowan County;043Clay County;045Cleveland County;047Columbus County;049Craven County;051Cumberland County;053Currituck County;055Dare County;057Davidson County;059Davie County;061Duplin County;063Durham County;065Edgecombe County;067Forsyth County;069Franklin County;071Gaston County;073Gates County;075Graham County;077Granville County;079Greene County;081Guilford County;083Halifax County;085Harnett County;087Haywood County;089Henderson County;091Hertford County;093Hoke County;095Hyde County;097Iredell County;099Jackson County;101Johnston County;103Jones County;105Lee County;107Lenoir County;109Lincoln County;111McDowell County;113Macon County;115Madison County;117Martin County;119Mecklenburg County;121Mitchell County;123Montgomery County;125Moore County;127Nash County;129New Hanover County;131Northampton County;133Onslow County;135Orange County;137Pamlico County;139Pasquotank County;141Pender County;143Perquimans County;145Person County;147Pitt County;149Polk County;151Randolph County;153Richmond County;155Robeson County;157Rockingham County;159Rowan County;161Rutherford County;163Sampson County;165Scotland County;167Stanly County;169Stokes County;171Surry County;173Swain County;175Transylvania County;177Tyrrell County;179Union County;181Vance County;183Wake County;185Warren County;187Washington County;189Watauga County;191Wayne County;193Wilkes County;195Wilson County;197Yadkin County;199Yancey County
38|001Adams County;003Barnes County;005Benson County;007Billings County;009Bottineau County;011Bowman County;013Burke County;015Burleigh County;017Cass County;019Cavalier County;021Dickey County;023Divide County;025Dunn County;027Eddy County;029Emmons County;031Foster County;033Golden Valley County;035Grand Forks County;037Grant County;039Griggs County;041Hettinger County;043Kidder County;045LaMoure County;047Logan County;049McHenry County;051McIntosh County;053McKenzie County;055McLean County;057Mercer County;059Morton County;061Mountrail County;063Nelson County;065Oliver County;067Pembina County;069Pierce County;071Ramsey County;073Ransom County;075Renville County;077Richland County;079Rolette County;081Sargent County;083Sheridan County;085Sioux County;087Slope County;089Stark County;091Steele County;093Stutsman County;095Towner County;097Traill County;099Walsh County;101Ward County;103Wells County;105Williams County
39|001Adams County;003Allen County;005Ashland County;007Ashtabula County;009Athens County;011Auglaize County;013Belmont County;015Brown County;017Butler County;019Carroll County;021Champaign County;023Clark County;025Clermont County;027Clinton County;029Columbiana County;031Coshocton County;033Crawford County;035Cuyahoga County;037Darke County;039Defiance County;041Delaware County;043Erie County;045Fairfield County;047Fayette County;049Franklin County;051Fulton County;053Gallia County;055Geauga County;057Greene County;059Guernsey County;061Hamilton County;063Hancock County;065Hardin County;067Harrison County;069Henry County;071Highland County;073Hocking County;075Holmes County;077Huron County;079Jackson County;081Jefferson County;083Knox County;085Lake County;087Lawrence County;089Licking County;091Logan County;093Lorain County;095Lucas County;097Madison County;099Mahoning County;101Marion County;103Medina County;105Meigs County;107Mercer County;109Miami County;111Monroe County;113Montgomery County;115Morgan County;117Morrow County;119Muskingum County;121Noble County;123Ottawa County;125Paulding County;127Perry County;129Pickaway County;131Pike County;133Portage County;135Preble County;137Putnam County;139Richland County;141Ross County;143Sandusky County;145Scioto County;147Seneca County;149Shelby County;151Stark County;153Summit County;155Trumbull County;157Tuscarawas County;159Union County;161Van Wert County;163Vinton County;165Warren County;167Washington County;169Wayne County;171Williams County;173Wood County;175Wyandot County
40|001Adair County;003Alfalfa County;005Atoka County;007Beaver County;009Beckham County;011Blaine County;013Bryan County;015Caddo County;017Canadian County;019Carter County;021Cherokee County;023Choctaw County;025Cimarron County;027Cleveland County;029Coal County;031Comanche County;033Cotton County;035Craig County;037Creek County;039Custer County;041Delaware County;043Dewey County;045Ellis County;047Garfield County;049Garvin County;051Grady County;053Grant County;055Greer County;057Harmon County;059Harper County;061Haskell County;063Hughes County;065Jackson County;067Jefferson County;069Johnston County;071Kay County;073Kingfisher County;075Kiowa County;077Latimer County;079Le Flore County;081Lincoln County;083Logan County;085Love County;087McClain County;089McCurtain County;091McIntosh County;093Major County;095Marshall County;097Mayes County;099Murray County;101Muskogee County;103Noble County;105Nowata County;107Okfuskee County;109Oklahoma County;111Okmulgee County;113Osage County;115Ottawa County;117Pawnee County;119Payne County;121Pittsburg County;123Pontotoc County;125Pottawatomie County;127Pushmataha County;129Roger Mills County;131Rogers County;133Seminole County;135Sequoyah County;137Stephens County;139Texas County;141Tillman County;143Tulsa County;145Wagoner County;147Washington County;149Washita County;151Woods County;153Woodward County
41|001Baker County;003Benton County;005Clackamas County;007Clatsop County;009Columbia County;011Coos County;013Crook County;015Curry County;017Deschutes County;019Douglas County;021Gilliam County;023Grant County;025Harney County;027Hood River County;029Jackson County;031Jefferson County;033Josephine County;035Klamath County;037Lake County;039Lane County;041Lincoln County;043Linn County;045Malheur County;047Marion County;049Morrow County;051Multnomah County;053Polk County;055Sherman County;057Tillamook County;059Umatilla County;061Union County;063Wallowa County;065Wasco County;067Washington County;069Wheeler County;071Yamhill County
42|001Adams County;003Allegheny County;005Armstrong County;007Beaver County;009Bedford County;011Berks County;013Blair County;015Bradford County;017Bucks County;019Butler County;021Cambria County;023Cameron County;025Carbon County;027Centre County;029Chester County;031Clarion County;033Clearfield County;035Clinton County;037Columbia County;039Crawford County;041Cumberland County;043Dauphin County;045Delaware County;047Elk County;049Erie County;051Fayette County;053Forest County;055Franklin County;057Fulton County;059Greene County;061Huntingdon County;063Indiana County;065Jefferson County;067Juniata County;069Lackawanna County;071Lancaster County;073Lawrence County;075Lebanon County;077Lehigh County;079Luzerne County;081Lycoming County;083McKean County;085Mercer County;087Mifflin County;089Monroe County;091Montgomery County;093Montour County;095Northampton County;097Northumberland County;099Perry County;101Philadelphia County;103Pike County;105Potter County;107Schuylkill County;109Snyder County;111Somerset County;113Sullivan County;115Susquehanna County;117Tioga County;119Union County;121Venango County;123Warren County;125Washington County;127Wayne County;129Westmoreland County;131Wyoming County;133York County
44|001Bristol County;003Kent County;005Newport County;007Providence County;009Washington County
45|001Abbeville County;003Aiken County;005Allendale County;007Anderson County;009Bamberg County;011Barnwell County;013Beaufort County;015Berkeley County;017Calhoun County;019Charleston County;021Cherokee County;023Chester County;025Chesterfield County;027Clarendon County;029Colleton County;031Darlington County;033Dillon County;035Dorchester County;037Edgefield County;039Fairfield County;041Florence County;043Georgetown County;045Greenville County;047Greenwood County;049Hampton County;051Horry County;053Jasper County;055Kershaw County;057Lancaster County;059Laurens County;061Lee County;063Lexington County;065McCormick County;067Marion County;069Marlboro County;071Newberry County;073Oconee County;075Orangeburg County;077Pickens County;079Richland County;081Saluda County;083Spartanburg County;085Sumter County;087Union County;089Williamsburg County;091York County
46|003Aurora County;005Beadle County;007Bennett County;009Bon Homme County;011Brookings County;013Brown County;015Brule County;017Buffalo County;019Butte County;021Campbell County;023Charles Mix County;025Clark County;027Clay County;029Codington County;031Corson County;033Custer County;035Davison County;037Day County;039Deuel County;041Dewey County;043Douglas County;045Edmunds County;047Fall River County;049Faulk County;051Grant County;053Gregory County;055Haakon County;057Hamlin County;059Hand County;061Hanson County;063Harding County;065Hughes County;067Hutchinson County;069Hyde County;071Jackson County;073Jerauld County;075Jones County;077Kingsbury County;079Lake County;081Lawrence County;083Lincoln County;085Lyman County;087McCook County;089McPherson County;091Marshall County;093Meade County;095Mellette County;097Miner County;099Minnehaha County;101Moody County;102Oglala Lakota County;103Pennington County;105Perkins County;107Potter County;109Roberts County;111Sanborn County;115Spink County;117Stanley County;119Sully County;121Todd County;123Tripp County;125Turner County;127Union County;129Walworth County;135Yankton County;137Ziebach County
47|001Anderson County;003Bedford County;005Benton County;007Bledsoe County;009Blount County;011Bradley County;013Campbell County;015Cannon County;017Carroll County;019Carter County;021Cheatham County;023Chester County;025Claiborne County;027Clay County;029Cocke County;031Coffee County;033Crockett County;035Cumberland County;037Davidson County;039Decatur County;041DeKalb County;043Dickson County;045Dyer County;047Fayette County;049Fentress County;051Franklin County;053Gibson County;055Giles County;057Grainger County;059Greene County;061Grundy County;063Hamblen County;065Hamilton County;067Hancock County;069Hardeman County;071Hardin County;073Hawkins County;075Haywood County;077Henderson County;079Henry County;081Hickman County;083Houston County;085Humphreys County;087Jackson County;089Jefferson County;091Johnson County;093Knox County;095Lake County;097Lauderdale County;099Lawrence County;101Lewis County;103Lincoln County;105Loudon County;107McMinn County;109McNairy County;111Macon County;113Madison County;115Marion County;117Marshall County;119Maury County;121Meigs County;123Monroe County;125Montgomery County;127Moore County;129Morgan County;131Obion County;133Overton County;135Perry County;137Pickett County;139Polk County;141Putnam County;143Rhea County;145Roane County;147Robertson County;149Rutherford County;151Scott County;153Sequatchie County;155Sevier County;157Shelby County;159Smith County;161Stewart County;163Sullivan County;165Sumner County;167Tipton County;169Trousdale County;171Unicoi County;173Union County;175Van Buren County;177Warren County;179Washington County;181Wayne County;183Weakley County;185White County;187Williamson County;189Wilson County
48|001Anderson County;003Andrews County;005Angelina County;007Aransas County;009Archer County;011Armstrong County;013Atascosa County;015Austin County;017Bailey County;019Bandera County;021Bastrop County;023Baylor County;025Bee County;027Bell County;029Bexar County;031Blanco County;033Borden County;035Bosque County;037Bowie County;039Brazoria County;041Brazos County;043Brewster County;045Briscoe County;047Brooks County;049Brown County;051Burleson County;053Burnet County;055Caldwell County;057Calhoun County;059Callahan County;061Cameron County;063Camp County;065Carson County;067Cass County;069Castro County;071Chambers County;073Cherokee County;075Childress County;077Clay County;079Cochran County;081Coke County;083Coleman County;085Collin County;087Collingsworth County;089Colorado County;091Comal County;093Comanche County;095Concho County;097Cooke County;099Coryell County;101Cottle County;103Crane County;105Crockett County;107Crosby County;109Culberson County;111Dallam County;113Dallas County;115Dawson County;117Deaf Smith County;119Delta County;121Denton County;123DeWitt County;125Dickens County;127Dimmit County;129Donley County;131Duval County;133Eastland County;135Ector County;137Edwards County;139Ellis County;141El Paso County;143Erath County;145Falls County;147Fannin County;149Fayette County;151Fisher County;153Floyd County;155Foard County;157Fort Bend County;159Franklin County;161Freestone County;163Frio County;165Gaines County;167Galveston County;169Garza County;171Gillespie County;173Glasscock County;175Goliad County;177Gonzales County;179Gray County;181Grayson County;183Gregg County;185Grimes County;187Guadalupe County;189Hale County;191Hall County;193Hamilton County;195Hansford County;197Hardeman County;199Hardin County;201Harris County;203Harrison County;205Hartley County;207Haskell County;209Hays County;211Hemphill County;213Henderson County;215Hidalgo County;217Hill County;219Hockley County;221Hood County;223Hopkins County;225Houston County;227Howard County;229Hudspeth County;231Hunt County;233Hutchinson County;235Irion County;237Jack County;239Jackson County;241Jasper County;243Jeff Davis County;245Jefferson County;247Jim Hogg County;249Jim Wells County;251Johnson County;253Jones County;255Karnes County;257Kaufman County;259Kendall County;261Kenedy County;263Kent County;265Kerr County;267Kimble County;269King County;271Kinney County;273Kleberg County;275Knox County;277Lamar County;279Lamb County;281Lampasas County;283La Salle County;285Lavaca County;287Lee County;289Leon County;291Liberty County;293Limestone County;295Lipscomb County;297Live Oak County;299Llano County;301Loving County;303Lubbock County;305Lynn County;307McCulloch County;309McLennan County;311McMullen County;313Madison County;315Marion County;317Martin County;319Mason County;321Matagorda County;323Maverick County;325Medina County;327Menard County;329Midland County;331Milam County;333Mills County;335Mitchell County;337Montague County;339Montgomery County;341Moore County;343Morris County;345Motley County;347Nacogdoches County;349Navarro County;351Newton County;353Nolan County;355Nueces County;357Ochiltree County;359Oldham County;361Orange County;363Palo Pinto County;365Panola County;367Parker County;369Parmer County;371Pecos County;373Polk County;375Potter County;377Presidio County;379Rains County;381Randall County;383Reagan County;385Real County;387Red River County;389Reeves County;391Refugio County;393Roberts County;395Robertson County;397Rockwall County;399Runnels County;401Rusk County;403Sabine County;405San Augustine County;407San Jacinto County;409San Patricio County;411San Saba County;413Schleicher County;415Scurry County;417Shackelford County;419Shelby County;421Sherman County;423Smith County;425Somervell County;427Starr County;429Stephens County;431Sterling County;433Stonewall County;435Sutton County;437Swisher County;439Tarrant County;441Taylor County;443Terrell County;445Terry County;447Throckmorton County;449Titus County;451Tom Green County;453Travis County;455Trinity County;457Tyler County;459Upshur County;461Upton County;463Uvalde County;465Val Verde County;467Van Zandt County;469Victoria County;471Walker County;473Waller County;475Ward County;477Washington County;479Webb County;481Wharton County;483Wheeler County;485Wichita County;487Wilbarger County;489Willacy County;491Williamson County;493Wilson County;495Winkler County;497Wise County;499Wood County;501Yoakum County;503Young County;505Zapata County;507Zavala County
49|001Beaver County;003Box Elder County;005Cache County;007Carbon County;009Daggett County;011Davis County;013Duchesne County;015Emery County;017Garfield County;019Grand County;021Iron County;023Juab County;025Kane County;027Millard County;029Morgan County;031Piute County;033Rich County;035Salt Lake County;037San Juan County;039Sanpete County;041Sevier County;043Summit County;045Tooele County;047Uintah County;049Utah County;051Wasatch County;053Washington County;055Wayne County;057Weber County
50|001Addison County;003Bennington County;005Caledonia County;007Chittenden County;009Essex County;011Franklin County;013Grand Isle County;015Lamoille County;017Orange County;019Orleans County;021Rutland County;023Washington County;025Windham County;027Windsor County
51|001Accomack County;003Albemarle County;005Alleghany County;007Amelia County;009Amherst County;011Appomattox County;013Arlington County;015Augusta County;017Bath County;019Bedford County;021Bland County;023Botetourt County;025Brunswick County;027Buchanan County;029Buckingham County;031Campbell County;033Caroline County;035Carroll County;036Charles City County;037Charlotte County;041Chesterfield County;043Clarke County;045Craig County;047Culpeper County;049Cumberland County;051Dickenson County;053Dinwiddie County;057Essex County;059Fairfax County;061Fauquier County;063Floyd County;065Fluvanna County;067Franklin County;069Frederick County;071Giles County;073Gloucester County;075Goochland County;077Grayson County;079Greene County;081Greensville County;083Halifax County;085Hanover County;087Henrico County;089Henry County;091Highland County;093Isle of Wight County;095James City County;097King and Queen County;099King George County;101King William County;103Lancaster County;105Lee County;107Loudoun County;109Louisa County;111Lunenburg County;113Madison County;115Mathews County;117Mecklenburg County;119Middlesex County;121Montgomery County;125Nelson County;127New Kent County;131Northampton County;133Northumberland County;135Nottoway County;137Orange County;139Page County;141Patrick County;143Pittsylvania County;145Powhatan County;147Prince Edward County;149Prince George County;153Prince William County;155Pulaski County;157Rappahannock County;159Richmond County;161Roanoke County;163Rockbridge County;165Rockingham County;167Russell County;169Scott County;171Shenandoah County;173Smyth County;175Southampton County;177Spotsylvania County;179Stafford County;181Surry County;183Sussex County;185Tazewell County;187Warren County;191Washington County;193Westmoreland County;195Wise County;197Wythe County;199York County;510Alexandria city;520Bristol city;530Buena Vista city;540Charlottesville city;550Chesapeake city;570Colonial Heights city;580Covington city;590Danville city;595Emporia city;600Fairfax city;610Falls Church city;620Franklin city;630Fredericksburg city;640Galax city;650Hampton city;660Harrisonburg city;670Hopewell city;678Lexington city;680Lynchburg city;683Manassas city;685Manassas Park city;690Martinsville city;700Newport News city;710Norfolk city;720Norton city;730Petersburg city;735Poquoson city;740Portsmouth city;750Radford city;760Richmond city;770Roanoke city;775Salem city;790Staunton city;800Suffolk city;810Virginia Beach city;820Waynesboro city;830Williamsburg city;840Winchester city
53|001Adams County;003Asotin County;005Benton County;007Chelan County;009Clallam County;011Clark County;013Columbia County;015Cowlitz County;017Douglas County;019Ferry County;021Franklin County;023Garfield County;025Grant County;027Grays Harbor County;029Island County;031Jefferson County;033King County;035Kitsap County;037Kittitas County;039Klickitat County;041Lewis County;043Lincoln County;045Mason County;047Okanogan County;049Pacific County;051Pend Oreille County;053Pierce County;055San Juan County;057Skagit County;059Skamania County;061Snohomish County;063Spokane County;065Stevens County;067Thurston County;069Wahkiakum County;071Walla Walla County;073Whatcom County;075Whitman County;077Yakima County
54|001Barbour County;003Berkeley County;005Boone County;007Braxton County;009Brooke County;011Cabell County;013Calhoun County;015Clay County;017Doddridge County;019Fayette County;021Gilmer County;023Grant County;025Greenbrier County;027Hampshire County;029Hancock County;031Hardy County;033Harrison County;035Jackson County;037Jefferson County;039Kanawha County;041Lewis County;043Lincoln County;045Logan County;047McDowell County;049Marion County;051Marshall County;053Mason County;055Mercer County;057Mineral County;059Mingo County;061Monongalia County;063Monroe County;065Morgan County;067Nicholas County;069Ohio County;071Pendleton County;073Pleasants County;075Pocahontas County;077Preston County;079Putnam County;081Raleigh County;083Randolph County;085Ritchie County;087Roane County;089Summers County;091Taylor County;093Tucker County;095Tyler County;097Upshur County;099Wayne County;101Webster County;103Wetzel County;105Wirt County;107Wood County;109Wyoming County
55|001Adams County;003Ashland County;005Barron County;007Bayfield County;009Brown County;011Buffalo County;013Burnett County;015Calumet County;017Chippewa County;019Clark County;021Columbia County;023Crawford County;025Dane County;027Dodge County;029Door County;031Douglas County;033Dunn County;035Eau Claire County;037Florence County;039Fond du Lac County;041Forest County;043Grant County;045Green County;047Green Lake County;049Iowa County;051Iron County;053Jackson County;055Jefferson County;057Juneau County;059Kenosha County;061Kewaunee County;063La Crosse County;065Lafayette County;067Langlade County;069Lincoln County;071Manitowoc County;073Marathon County;075Marinette County;077Marquette County;078Menominee County;079Milwaukee County;081Monroe County;083Oconto County;085Oneida County;087Outagamie County;089Ozaukee County;091Pepin County;093Pierce County;095Polk County;097Portage County;099Price County;101Racine County;103Richland County;105Rock County;107Rusk County;109St. Croix County;111Sauk County;113Sawyer County;115Shawano County;117Sheboygan County;119Taylor County;121Trempealeau County;123Vernon County;125Vilas County;127Walworth County;129Washburn County;131Washington County;133Waukesha County;135Waupaca County;137Waushara County;139Winnebago County;141Wood County
56|001Albany County;003Big Horn County;005Campbell County;007Carbon County;009Converse County;011Crook County;013Fremont County;015Goshen County;017Hot Springs County;019Johnson County;021Laramie County;023Lincoln County;025Natrona County;027Niobrara County;029Park County;031Platte County;033Sheridan County;035Sublette County;037Sweetwater County;039Teton County;041Uinta County;043Washakie County;045Weston County
60|010Eastern District;020Manu'a District;030Rose Island;040Swains Island;050Western District
66|010Guam
69|085Northern Islands Municipality;100Rota Municipality;110Saipan Municipality;120Tinian Municipality
72|001Adjuntas Municipio;003Aguada Municipio;005Aguadilla Municipio;007Aguas Buenas Municipio;009Aibonito Municipio;011Añasco Municipio;013Arecibo Municipio;015Arroyo Municipio;017Barceloneta Municipio;019Barranquitas Municipio;021Bayamón Municipio;023Cabo Rojo Municipio;025Caguas Municipio;027Camuy Municipio;029Canóvanas Municipio;031Carolina Municipio;033Cataño Municipio;035Cayey Municipio;037Ceiba Municipio;039Ciales Municipio;041Cidra Municipio;043Coamo Municipio;045Comerío Municipio;047Corozal Municipio;049Culebra Municipio;051Dorado Municipio;053Fajardo Municipio;054Florida Municipio;055Guánica Municipio;057Guayama Municipio;059Guayanilla Municipio;061Guaynabo Municipio;063Gurabo Municipio;065Hatillo Municipio;067Hormigueros Municipio;069Humacao Municipio;071Isabela Municipio;073Jayuya Municipio;075Juana Díaz Municipio;077Juncos Municipio;079Lajas Municipio;081Lares Municipio;083Las Marías Municipio;085Las Piedras Municipio;087Loíza Municipio;089Luquillo Municipio;091Manatí Municipio;093Maricao Municipio;095Maunabo Municipio;097Mayagüez Municipio;099Moca Municipio;101Morovis Municipio;103Naguabo Municipio;105Naranjito Municipio;107Orocovis Municipio;109Patillas Municipio;111Peñuelas Municipio;113Ponce Municipio;115Quebradillas Municipio;117Rincón Municipio;119Río Grande Municipio;121Sabana Grande Municipio;123Salinas Municipio;125San Germán Municipio;127San Juan Municipio;129San Lorenzo Municipio;131San Sebastián Municipio;133Santa Isabel Municipio;135Toa Alta Municipio;137Toa Baja Municipio;139Trujillo Alto Municipio;141Utuado Municipio;143Vega Alta Municipio;145Vega Baja Municipio;147Vieques Municipio;149Villalba Municipio;151Yabucoa Municipio;153Yauco Municipio
74|300Midway Islands
78|010St. Croix Island;020St. John Island;030St. Thomas Island
"""
# --- END GENERATED GEOGRAPHY ---

_GEO_CACHE: Dict[str, Any] = {}


def geo_states() -> Dict[str, Tuple[str, str]]:
    """FIPS state code -> (USPS abbreviation, name)."""
    if "states" not in _GEO_CACHE:
        _GEO_CACHE["states"] = {f: (a, n) for f, a, n in GEO_STATES}
        _GEO_CACHE["usps"] = {a: f for f, a, n in GEO_STATES}
    return _GEO_CACHE["states"]


def usps_to_fips(abbr: str) -> Optional[str]:
    geo_states()
    return _GEO_CACHE["usps"].get(abbr.upper())


def geo_counties() -> Dict[str, str]:
    """5-digit county FIPS -> county name."""
    if "counties" not in _GEO_CACHE:
        out: Dict[str, str] = {}
        for line in GEO_COUNTIES_PACKED.strip().splitlines():
            st, _, rest = line.partition("|")
            for item in rest.split(";"):
                if len(item) > 3:
                    out[st + item[:3]] = item[3:]
        _GEO_CACHE["counties"] = out
    return _GEO_CACHE["counties"]


def state_label(fips: str) -> str:
    s = geo_states().get(fips)
    return s[0] if s else fips


def county_label(fips5: str, short: bool = False) -> str:
    name = geo_counties().get(fips5)
    st = state_label(fips5[:2])
    if not name:
        return f"{fips5} {st}"
    if short:
        name = re.sub(r" (County|Parish|Borough|Census Area|Municipality|City and Borough|Municipio|District|Island|Planning Region)$", "", name)
    return f"{name} {st}"


def parse_state(value: str) -> str:
    """'FL', 'fl', '12', 'Florida' -> '12'."""
    v = (value or "").strip()
    if re.match(r"^\d{1,2}$", v):
        v = v.zfill(2)
        if v in geo_states():
            return v
    elif re.match(r"^[A-Za-z]{2}$", v):
        f = usps_to_fips(v)
        if f:
            return f
    else:
        for f, (a, n) in geo_states().items():
            if n.lower() == v.lower():
                return f
    raise ConfigError(f"unknown state or territory '{v[:24]}'")


def parse_county(value: str) -> str:
    """'12086' (FIPS) or '012086' (SAME) -> '12086'."""
    v = (value or "").strip()
    if re.match(r"^\d{6}$", v):
        v = v[1:]
    if re.match(r"^\d{5}$", v) and v in geo_counties():
        return v
    raise ConfigError(f"unknown county FIPS code '{v[:12]}' (use 5 digits, e.g. 12086; see --find-area)")


def find_areas(query: str, limit: int = 25) -> List[Dict[str, str]]:
    """Search states and counties by name, abbreviation or code."""
    q = (query or "").strip().lower()
    if not q:
        return []
    out: List[Dict[str, str]] = []
    for f, (a, n) in sorted(geo_states().items()):
        if q in (f, a.lower()) or q in n.lower():
            out.append({"type": "state", "code": f, "label": f"{n} ({a})"})
    m = re.match(r"^(.*?)[ ,]+([a-z]{2})$", q)
    name_q, st_q = (m.group(1), usps_to_fips(m.group(2))) if m and usps_to_fips(m.group(2)) else (q, None)
    for code, name in geo_counties().items():
        if st_q and code[:2] != st_q:
            continue
        if name_q in name.lower() or q == code or q == "0" + code:
            out.append({"type": "county", "code": code, "label": f"{name}, {state_label(code[:2])}"})
        if len(out) >= limit:
            break
    return out[:limit]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

class ConfigError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: Any) -> Optional[datetime]:
    """CAP dateTime ('2026-11-30T21:25:05-06:00') -> aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    s = re.sub(r"\.\d+(?=([+-]\d\d:\d\d)?$)", "", s)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_LOG_LEVEL = {"value": "info"}


def _log(msg: str, level: str = "debug") -> None:
    """Diagnostics go to stderr only (stdout must stay JSON in MeshMonitor)."""
    cur = "debug" if os.getenv("IPAWS_DEBUG", "").lower() in ("1", "true", "yes") else _LOG_LEVEL["value"]
    order = {"quiet": 0, "info": 1, "debug": 2}
    if order.get(level, 2) <= order.get(cur, 1) and cur != "quiet":
        print(f"[ipaws] {msg}", file=sys.stderr, flush=True)


def _status(msg: str) -> None:
    print(msg, file=sys.stderr if running_in_meshmonitor() else sys.stdout, flush=True)


_ZCZC_RE = re.compile(r"ZCZC-[A-Z0-9+\-/]*-?|\bNNNN\b")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def mesh_text(s: Any) -> str:
    """Single line, no control or bidi characters, no SAME header fragments."""
    s = _CTRL_RE.sub(" ", str(s or "").replace("\r", " ").replace("\n", " ").replace("\t", " "))
    s = _ZCZC_RE.sub("", s)
    return re.sub(r" {2,}", " ", s).strip()


def clamp_text(s: str, max_len: int = MESHMONITOR_MAX_LEN) -> str:
    s = mesh_text(s)
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip(" |,;:-") + "…"


def fit_parts(parts: List[str], max_len: int, sep: str = " | ",
              more: Optional[Callable[[int], str]] = None) -> str:
    """Join as many parts as fit within max_len, adding a '+N more' tail if given."""
    parts = [p for p in parts if p]
    out: List[str] = []
    for i, p in enumerate(parts):
        candidate = sep.join(out + [p])
        rest = len(parts) - i - 1
        tail = (sep + more(rest)) if (more and rest) else ""
        if len(candidate + tail) > max_len and out:
            remaining = len(parts) - i
            return clamp_text(sep.join(out) + ((sep + more(remaining)) if more else ""), max_len)
        out.append(p)
    return clamp_text(sep.join(out), max_len)


def _split_csv(value: Any) -> List[str]:
    if isinstance(value, (list, tuple)):
        items: List[str] = []
        for v in value:
            items.extend(_split_csv(v))
        return items
    return [p.strip() for p in str(value or "").replace(";", ",").split(",") if p.strip()]


def resolve_timezone(name: str) -> tzinfo:
    if not name or name.upper() in ("UTC", "Z", "GMT"):
        return timezone.utc
    if ZoneInfo is None:
        raise ConfigError(f"time zone '{name}' needs Python 3.9+ or backports.zoneinfo (or use UTC)")
    try:
        return ZoneInfo(name)
    except Exception:
        raise ConfigError(f"unknown time zone '{name[:40]}'")


def fmt_time(tz: tzinfo, dt: Optional[datetime], now: datetime) -> str:
    if not dt:
        return ""
    local = dt.astimezone(tz)
    label = local.tzname() or ""
    if local.date() == now.astimezone(tz).date():
        out = local.strftime("%H:%M")
    else:
        out = f"{local.strftime('%b')} {local.day} {local.strftime('%H:%M')}"
    return f"{out} {label}".strip()


def age_label(seconds: float) -> str:
    mins = max(0, int(seconds // 60))
    if mins < 60:
        return f"{mins}M"
    if mins < 2880:
        return f"{mins // 60}H"
    return f"{mins // 1440}D"


# ---------------------------------------------------------------------------
# Settings (persistent, validated, installation-wide)
# ---------------------------------------------------------------------------
# Precedence: built-in defaults < settings.json (written by --serve / --set) < IPAWS_* env.
# A key set in the environment is "locked": the settings page shows it read-only.

SETTINGS_FILE = "settings.json"

# key: (kind, default, extra) ; env name = "IPAWS_" + key.upper()
SETTINGS_SCHEMA: Dict[str, Tuple[str, Any, Any]] = {
    "mode": ("enum", "demo", MODES),
    "relay_enabled": ("bool", False, None),
    "receive_actual": ("bool", True, None),
    "receive_national_tests": ("bool", False, None),
    "receive_routine_tests": ("bool", False, None),
    "receive_exercises": ("bool", False, None),
    "event_codes": ("codes", list(DEFAULT_EVENT_CODES), None),
    "include_unregistered": ("bool", False, None),
    "nationwide": ("bool", False, None),
    "nationwide_override": ("bool", True, None),
    "states": ("states", [], None),
    "counties": ("counties", [], None),
    "languages": ("languages", ["en-US"], None),
    "language_fallback": ("bool", True, None),
    "poll_seconds": ("int", 120, (MIN_POLL_S, MAX_POLL_S)),
    "max_alert_age_minutes": ("int", 60, (5, 1440)),
    "max_messages_per_run": ("int", 3, (1, MAX_TIMER_MESSAGES)),
    "max_messages_per_hour": ("int", 12, (1, 120)),
    "parts_per_alert": ("int", 1, (1, 3)),
    "include_area": ("bool", True, None),
    "include_expires": ("bool", True, None),
    "include_sender": ("bool", True, None),
    "include_instruction": ("bool", False, None),
    "announce_updates": ("bool", True, None),
    "announce_cancels": ("bool", True, None),
    "timezone": ("tz", "", None),
    "max_len": ("int", MESHMONITOR_MAX_LEN, (MIN_MAX_LEN, MESHMONITOR_MAX_LEN)),
    "log_level": ("enum", "info", ("quiet", "info", "debug")),
    "history_days": ("int", 7, (1, 90)),
    "feed": ("enum", "public", FEEDS),
}
SETTINGS_LABELS = {
    "mode": "Mode (demo = simulated alerts only; live = FEMA IPAWS feed)",
    "relay_enabled": "Relay alerts to the mesh (Timer Trigger)",
    "include_unregistered": "Also relay event codes not in the registry",
    "nationwide": "Receive alerts for the whole country",
    "nationwide_override": "Always include alerts addressed to the entire United States",
}


def default_settings() -> Dict[str, Any]:
    return {k: (list(v[1]) if isinstance(v[1], list) else v[1]) for k, v in SETTINGS_SCHEMA.items()}


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"'{s[:12]}' is not true/false")


def resolve_event_codes(value: Any) -> List[str]:
    """Token list -> sorted code list.

    Tokens, applied in order: all, none, default, cat:<category>, <CODE>,
    -<CODE>, -cat:<category>. A plain list of codes is just a list of tokens.
    """
    chosen: List[str] = []
    for tok in _split_csv(value):
        neg = tok.startswith("-")
        t = tok[1:] if neg or tok.startswith("+") else tok
        tl = t.lower()
        if tl in ("all", "*"):
            codes = list(EVENT_REGISTRY)
        elif tl == "none":
            codes, neg = list(chosen), True
        elif tl == "default":
            codes = list(DEFAULT_EVENT_CODES)
        elif tl.startswith("cat:"):
            cat = tl[4:]
            if cat not in CATEGORY_KEYS:
                raise ConfigError(f"unknown category '{cat[:16]}' (use {','.join(CATEGORY_KEYS)})")
            codes = [c for c, v in EVENT_REGISTRY.items() if v[1] == cat]
        else:
            code = t.upper()
            if code not in EVENT_REGISTRY:
                raise ConfigError(f"unknown event code '{code[:16]}' (see --list-codes)")
            codes = [code]
        if neg:
            chosen = [c for c in chosen if c not in codes]
        else:
            chosen.extend(c for c in codes if c not in chosen)
    order = list(EVENT_REGISTRY)
    return sorted(set(chosen), key=order.index)


def _validate_value(key: str, raw: Any) -> Any:
    kind, _default, extra = SETTINGS_SCHEMA[key]
    if kind == "bool":
        return _parse_bool(raw)
    if kind == "int":
        try:
            v = int(str(raw).strip()) if not isinstance(raw, bool) else None
        except ValueError:
            v = None
        if v is None:
            raise ConfigError(f"'{str(raw)[:12]}' is not a whole number")
        lo, hi = extra
        if not lo <= v <= hi:
            raise ConfigError(f"{v} out of range {lo}..{hi}")
        return v
    if kind == "enum":
        s = str(raw).strip()
        for opt in extra:
            if s.lower() == opt.lower():
                return opt
        raise ConfigError(f"'{s[:20]}' (use {', '.join(extra)})")
    if kind == "codes":
        return resolve_event_codes(raw)
    if kind == "states":
        out = []
        for item in _split_csv(raw):
            f = parse_state(item)
            if f not in out:
                out.append(f)
        return sorted(out)
    if kind == "counties":
        out = []
        for item in _split_csv(raw):
            c = parse_county(item)
            if c not in out:
                out.append(c)
        return sorted(out)
    if kind == "languages":
        out = []
        for item in _split_csv(raw):
            if not re.match(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$", item):
                raise ConfigError(f"'{item[:16]}' is not a language tag (e.g. en-US, es-US)")
            if item not in out:
                out.append(item)
        if not out:
            raise ConfigError("at least one language is required")
        return out[:5]
    if kind == "tz":
        s = str(raw or "").strip()
        if s:
            resolve_timezone(s)
        return s
    raise ConfigError(f"unsupported setting kind {kind}")  # pragma: no cover


def validate_settings(raw: Dict[str, Any], base: Optional[Dict[str, Any]] = None
                      ) -> Tuple[Dict[str, Any], List[str]]:
    """Validate a (partial) settings dict on top of `base`. Invalid values are
    reported and the previous value is kept, never silently replaced."""
    values = dict(base or default_settings())
    errors: List[str] = []
    if not isinstance(raw, dict):
        return values, ["settings must be a JSON object"]
    for key, v in raw.items():
        if key not in SETTINGS_SCHEMA:
            if key not in ("revision", "version", "updated"):
                errors.append(f"{key}: unknown setting")
            continue
        try:
            values[key] = _validate_value(key, v)
        except ConfigError as e:
            errors.append(f"{key}: {e}")
    return values, errors


@dataclass
class Settings:
    values: Dict[str, Any]
    errors: List[str] = field(default_factory=list)
    locked: List[str] = field(default_factory=list)   # keys set via environment
    revision: int = 0
    path: str = ""
    data_dir: str = ""
    feed_base: str = DEFAULT_FEED_BASE
    http_timeout: int = 10
    web_host: str = "127.0.0.1"
    web_port: int = 8788
    tz: tzinfo = timezone.utc

    def __getitem__(self, key: str) -> Any:
        return self.values[key]

    @property
    def max_len(self) -> int:
        return int(self.values["max_len"])


# ---------------------------------------------------------------------------
# --instance: one data folder per timer
# ---------------------------------------------------------------------------

INSTANCE_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")


def instance_name(argv: Optional[List[str]] = None) -> str:
    """The NAME from `--instance=NAME` (or `--instance NAME`), or "".

    A MeshMonitor timer passes it in its Script arguments. Each instance keeps
    its own data folder, so two timers running this script (for example one on
    Meshtastic and one on MeshCore) never share a record of what was sent.
    Raises ValueError for a name that is not 1-32 letters, digits, - or _.
    """
    args = sys.argv[1:] if argv is None else argv
    for i, arg in enumerate(args):
        if arg.startswith("--instance="):
            name = arg.split("=", 1)[1].strip()
        elif arg == "--instance" and i + 1 < len(args):
            name = args[i + 1].strip()
        else:
            continue
        if not INSTANCE_RE.fullmatch(name):
            raise ValueError(f"--instance must be 1-32 letters, digits, - or _ (got {name!r})")
        return name
    return ""


def with_instance(path: str, argv: Optional[List[str]] = None) -> str:
    """`path` with `_NAME` appended when `--instance=NAME` was given."""
    name = instance_name(argv)
    return f"{path.rstrip(os.sep)}_{name}" if name else path


def data_dir_from_env(env: Dict[str, str]) -> str:
    base = (env.get("IPAWS_DATA_DIR") or "").strip() or os.path.join(SCRIPT_DIR, "ipaws_data")
    try:
        return with_instance(base)
    except ValueError as e:
        raise SystemExit(f"IPAWS: {e}")


def load_settings(env: Optional[Dict[str, str]] = None, data_dir: Optional[str] = None) -> Settings:
    env = dict(os.environ) if env is None else env
    ddir = data_dir or data_dir_from_env(env)
    path = os.path.join(ddir, SETTINGS_FILE)
    errors: List[str] = []
    values = default_settings()
    revision = 0
    stored = read_json(path)
    if stored is not None:
        if isinstance(stored, dict):
            revision = int(stored.get("revision", 0) or 0)
            values, errs = validate_settings(stored.get("settings", {}), values)
            errors += [f"{SETTINGS_FILE}: {e}" for e in errs]
        else:
            errors.append(f"{SETTINGS_FILE}: not a JSON object")
    locked: List[str] = []
    for key in SETTINGS_SCHEMA:
        name = "IPAWS_" + key.upper()
        raw = env.get(name)
        if raw is None or raw.strip() == "":
            continue
        try:
            values[key] = _validate_value(key, raw)
            locked.append(key)
        except ConfigError as e:
            errors.append(f"{name}: {e}")
    s = Settings(values=values, errors=errors, locked=locked, revision=revision, path=path, data_dir=ddir)
    base = (env.get("IPAWS_FEED_BASE") or DEFAULT_FEED_BASE).strip().rstrip("/")
    if not re.match(r"^https://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9._~/-]*)?$", base) and \
            not re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?(/[A-Za-z0-9._~/-]*)?$", base):
        errors.append("IPAWS_FEED_BASE: must be an https:// URL")
        base = DEFAULT_FEED_BASE
    s.feed_base = base
    try:
        s.http_timeout = max(1, min(25, int(env.get("IPAWS_HTTP_TIMEOUT", "10") or 10)))
    except ValueError:
        errors.append("IPAWS_HTTP_TIMEOUT: not a whole number")
    s.web_host = (env.get("IPAWS_WEB_HOST") or "127.0.0.1").strip()
    try:
        s.web_port = int(env.get("IPAWS_WEB_PORT", "8788") or 8788)
        if not 1 <= s.web_port <= 65535:
            raise ValueError
    except ValueError:
        errors.append("IPAWS_WEB_PORT: not a valid port")
        s.web_port = 8788
    tzname = values.get("timezone") or env.get("TZ") or "UTC"
    try:
        s.tz = resolve_timezone(tzname)
    except ConfigError as e:
        errors.append(f"timezone: {e}")
    _LOG_LEVEL["value"] = values["log_level"]
    return s


def save_settings(settings: Settings, changes: Dict[str, Any], expected_revision: Optional[int] = None
                  ) -> Tuple[bool, List[str], int]:
    """Validate `changes`, merge into the stored file and write atomically.

    Returns (saved, errors, new_revision). Nothing is written if any value is
    invalid, if a key is locked by the environment, or if the stored revision
    differs from `expected_revision` (another editor saved first).
    """
    stored = read_json(settings.path)
    stored = stored if isinstance(stored, dict) else {}
    cur_rev = int(stored.get("revision", 0) or 0)
    if expected_revision is not None and int(expected_revision) != cur_rev:
        return False, [f"settings changed elsewhere (revision {cur_rev}); reload and try again"], cur_rev
    errors = [f"{k}: set by environment variable IPAWS_{k.upper()}" for k in changes if k in settings.locked]
    file_values, file_errs = validate_settings(stored.get("settings", {}))
    merged, errs = validate_settings(changes, file_values)
    errors += errs
    if errors:
        return False, errors, cur_rev
    new_rev = cur_rev + 1
    atomic_write_json(settings.path, {"version": IPAWS_VERSION, "revision": new_rev, "updated": _iso(_utcnow()),
                                      "settings": merged})
    return True, [], new_rev


# ---------------------------------------------------------------------------
# HTTP, persistent state
# ---------------------------------------------------------------------------

class ProviderError(RuntimeError):
    def __init__(self, msg: str, code: Optional[int] = None):
        super().__init__(msg)
        self.code = code


class RateLimited(ProviderError):
    def __init__(self, msg: str, retry_after_s: Optional[int] = None):
        super().__init__(msg, 429)
        self.retry_after_s = retry_after_s


class CapError(ValueError):
    pass


def atomic_write_json(path: str, data: Any) -> None:
    """Write JSON atomically (temp file in the same directory + os.replace)."""
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: str) -> Optional[Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise ProviderError(f"redirect refused (HTTP {code})", code)


_OPENER = urllib.request.build_opener(_NoRedirect())


def http_get(url: str, timeout: int, accept: str = "application/xml") -> Tuple[int, bytes]:
    """GET a URL over verified HTTPS. Returns (status, body). Raises RateLimited / ProviderError."""
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", accept)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            body = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ProviderError("response too large")
            return resp.status, body
    except urllib.error.HTTPError as e:
        if e.code == 429:
            ra = e.headers.get("Retry-After") if e.headers else None
            secs = int(ra) if ra and ra.strip().isdigit() else None
            raise RateLimited("HTTP 429 rate limited", secs)
        raise ProviderError(f"HTTP {e.code}", e.code)
    except ProviderError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ProviderError(f"network error: {getattr(e, 'reason', e)}")


class FileLock:
    """Advisory lock so a Timer Trigger and an Auto Responder running at the
    same moment never both relay the same alert."""

    def __init__(self, path: str, timeout: float = LOCK_TIMEOUT_S):
        self.path = path
        self.timeout = timeout
        self.fh: Any = None

    def __enter__(self) -> "FileLock":
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.fh = open(self.path, "a+")
        if fcntl is None:  # pragma: no cover
            return self
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    self.fh.close()
                    raise ProviderError("another IPAWS run holds the lock")
                time.sleep(0.1)

    def __exit__(self, *exc: Any) -> None:
        if self.fh:
            if fcntl is not None:
                try:
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            self.fh.close()


class Store:
    """Persistent alert history (dedupe ledger) and feed state."""

    def __init__(self, data_dir: str):
        self.dir = data_dir
        self.state_path = os.path.join(data_dir, "state.json")
        self.history_path = os.path.join(data_dir, "history.json")
        self.test_request_path = os.path.join(data_dir, "test_request.json")
        self.lock_path = os.path.join(data_dir, ".lock")
        self.reload()

    def reload(self) -> None:
        st = read_json(self.state_path)
        self.state: Dict[str, Any] = st if isinstance(st, dict) else {}
        h = read_json(self.history_path)
        alerts = h.get("alerts") if isinstance(h, dict) else None
        self.history: Dict[str, Dict[str, Any]] = alerts if isinstance(alerts, dict) else {}

    # -- backoff --------------------------------------------------------------
    def in_backoff(self, now: float) -> bool:
        b = self.state.get("backoff") or {}
        return float(b.get("until", 0)) > now

    def record_failure(self, now: float, error: str, retry_after_s: Optional[int] = None) -> None:
        b = self.state.get("backoff") or {}
        n = int(b.get("failures", 0)) + 1
        delay = retry_after_s if retry_after_s else min(1800, 30 * (2 ** (n - 1)))
        self.state["backoff"] = {"failures": n, "until": now + delay}
        self.state["last_error"] = error[:160]
        self.state["last_error_at"] = now

    def record_success(self) -> None:
        self.state.pop("backoff", None)

    # -- airtime budget -------------------------------------------------------
    def sent_last_hour(self, now: float) -> int:
        log = [t for t in self.state.get("sent_log", []) if now - float(t) < 3600]
        self.state["sent_log"] = log
        return len(log)

    def record_sent(self, now: float, n: int = 1) -> None:
        self.state.setdefault("sent_log", []).extend([now] * n)

    # -- persistence ----------------------------------------------------------
    def prune(self, now: float, history_days: int) -> None:
        keep_s = history_days * 86400
        for k in [k for k, r in self.history.items()
                  if now - float(r.get("expires_ts") or r.get("first_seen") or 0) > keep_s]:
            del self.history[k]
        if len(self.history) > HISTORY_MAX:
            order = sorted(self.history, key=lambda k: float(self.history[k].get("first_seen", 0)))
            for k in order[: len(self.history) - HISTORY_MAX]:
                del self.history[k]

    def flush(self, now: float, history_days: int = 7) -> None:
        self.prune(now, history_days)
        self.state["version"] = IPAWS_VERSION
        atomic_write_json(self.state_path, self.state)
        atomic_write_json(self.history_path, {"version": IPAWS_VERSION, "alerts": self.history})

    # -- operator test message ------------------------------------------------
    def queue_test_message(self, now: float, by: str = "operator") -> None:
        atomic_write_json(self.test_request_path, {"requested": now, "by": by[:40]})

    def take_test_request(self) -> Optional[Dict[str, Any]]:
        req = read_json(self.test_request_path)
        if not isinstance(req, dict):
            return None
        try:
            os.unlink(self.test_request_path)
        except OSError:
            return None
        return req


# ---------------------------------------------------------------------------
# CAP parsing and validation
# ---------------------------------------------------------------------------

_IDENT_RE = re.compile(r"^[^\s,<&]{1,256}$")
_SAME_RE = re.compile(r"^\d{6}$")
_UGC_RE = re.compile(r"^[A-Z]{2}[CZ]\d{3}$")
_CODE_RE = re.compile(r"^[A-Z]{3}$")


@dataclass
class CapArea:
    desc: str
    same: List[str]
    ugc: List[str]
    has_polygon: bool = False


@dataclass
class CapInfo:
    language: str
    categories: List[str]
    event: str
    urgency: str
    severity: str
    certainty: str
    event_codes: Dict[str, List[str]]
    expires: Optional[datetime]
    effective: Optional[datetime]
    sender_name: str
    headline: str
    description: str
    instruction: str
    web: str
    parameters: Dict[str, List[str]]
    areas: List[CapArea]


@dataclass
class CapAlert:
    identifier: str
    sender: str
    sent_raw: str
    sent: datetime
    status: str
    msg_type: str
    scope: str
    references: List[str]
    infos: List[CapInfo]
    note: str = ""

    @property
    def key(self) -> str:
        """CAP 'references' form: sender,identifier,sent."""
        return f"{self.sender},{self.identifier},{self.sent_raw}"


def _text(el: Optional[ET.Element], name: str, n: int = 200) -> str:
    if el is None:
        return ""
    v = el.findtext(_C + name)
    return mesh_text(v)[:n] if v else ""


def _pairs(el: ET.Element, name: str) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for p in el.findall(_C + name):
        k = (p.findtext(_C + "valueName") or "").strip()[:40]
        v = (p.findtext(_C + "value") or "").strip()
        if k:
            out.setdefault(k, []).append(v[:500])
    return out


def refuse_dangerous_xml(body: bytes) -> None:
    """Refuse DTDs and entity declarations (billion laughs, external entities)."""
    head = body.upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head or b"<!ELEMENT" in head or b"<!ATTLIST" in head:
        raise ProviderError("XML with DTD or entity declarations refused")


def parse_alert(el: ET.Element) -> CapAlert:
    """Validate one CAP 1.2 <alert> element. Raises CapError."""
    identifier = (el.findtext(_C + "identifier") or "").strip()
    sender = (el.findtext(_C + "sender") or "").strip()
    sent_raw = (el.findtext(_C + "sent") or "").strip()
    if not _IDENT_RE.match(identifier):
        raise CapError("invalid or missing identifier")
    if not _IDENT_RE.match(sender):
        raise CapError(f"{identifier[:40]}: invalid or missing sender")
    sent = parse_time(sent_raw)
    if sent is None or not re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", sent_raw):
        raise CapError(f"{identifier[:40]}: invalid sent time")
    status = (el.findtext(_C + "status") or "").strip()
    msg_type = (el.findtext(_C + "msgType") or "").strip()
    scope = (el.findtext(_C + "scope") or "").strip()
    if status not in STATUSES:
        raise CapError(f"{identifier[:40]}: invalid status")
    if msg_type not in MSG_TYPES:
        raise CapError(f"{identifier[:40]}: invalid msgType")
    if scope not in SCOPES:
        raise CapError(f"{identifier[:40]}: invalid scope")
    refs = [r for r in (el.findtext(_C + "references") or "").split() if r.count(",") == 2][:50]
    infos: List[CapInfo] = []
    for inf in el.findall(_C + "info")[:10]:
        areas: List[CapArea] = []
        for a in inf.findall(_C + "area")[:200]:
            geo = _pairs(a, "geocode")
            same = [v for v in geo.get("SAME", []) if _SAME_RE.match(v)][:500]
            ugc = [v.upper() for v in geo.get("UGC", []) if _UGC_RE.match(v.upper())][:500]
            areas.append(CapArea(_text(a, "areaDesc", 400), same, ugc,
                                 a.find(_C + "polygon") is not None or a.find(_C + "circle") is not None))
        infos.append(CapInfo(
            language=_text(inf, "language", 16) or "en-US",
            categories=[mesh_text(c.text)[:12] for c in inf.findall(_C + "category") if c.text][:12],
            event=_text(inf, "event", 120),
            urgency=_text(inf, "urgency", 16),
            severity=_text(inf, "severity", 16),
            certainty=_text(inf, "certainty", 16),
            event_codes={k.upper(): [x.upper() for x in v] for k, v in _pairs(inf, "eventCode").items()},
            expires=parse_time(inf.findtext(_C + "expires")),
            effective=parse_time(inf.findtext(_C + "effective")),
            sender_name=_text(inf, "senderName", 200),
            headline=_text(inf, "headline", 300),
            description=_text(inf, "description", 2000),
            instruction=_text(inf, "instruction", 1000),
            web=_text(inf, "web", 300),
            parameters=_pairs(inf, "parameter"),
            areas=areas,
        ))
    if msg_type in ("Alert", "Update") and not infos:
        raise CapError(f"{identifier[:40]}: no <info> block")
    if msg_type in ("Update", "Cancel") and not refs:
        raise CapError(f"{identifier[:40]}: {msg_type} without references")
    return CapAlert(identifier, sender, sent_raw, sent, status, msg_type, scope, refs, infos,
                    _text(el, "note", 200))


def parse_feed(body: Any) -> Tuple[List[CapAlert], List[str]]:
    """Parse an IPAWS feed response (<ns1:alerts> wrapping CAP 1.2 <alert>s).

    Returns (valid alerts, rejection reasons). Raises ProviderError when the
    document as a whole is unusable.
    """
    if isinstance(body, str):
        body = body.encode("utf-8")
    if not isinstance(body, (bytes, bytearray)) or not body.strip():
        raise ProviderError("empty response")
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderError("response too large")
    refuse_dangerous_xml(bytes(body))
    try:
        root = ET.fromstring(bytes(body))
    except ET.ParseError as e:
        raise ProviderError(f"XML error: {str(e)[:60]}")
    if root.tag == _C + "alert":  # a single CAP alert (fixtures, single-alert retrieval)
        children = [root]
    elif root.tag == "{" + FEED_NS + "}alerts":
        children = list(root)
    else:
        raise ProviderError(f"unexpected document root {root.tag[:60]}")
    alerts: List[CapAlert] = []
    rejected: List[str] = []
    for child in children:
        if child.tag != _C + "alert":
            rejected.append(f"not a CAP 1.2 alert: {child.tag[:60]}")
            continue
        try:
            alerts.append(parse_alert(child))
        except CapError as e:
            rejected.append(str(e))
    return alerts, rejected


# ---------------------------------------------------------------------------
# Classification and filtering (official coverage only, never keyword guessing)
# ---------------------------------------------------------------------------

def pick_info(alert: CapAlert, languages: List[str], fallback: bool = True) -> Optional[CapInfo]:
    """First <info> in the most preferred language (exact tag, then primary subtag)."""
    if not alert.infos:
        return None
    for want in languages:
        for inf in alert.infos:
            if inf.language.lower() == want.lower():
                return inf
        for inf in alert.infos:
            if inf.language.split("-")[0].lower() == want.split("-")[0].lower():
                return inf
    return alert.infos[0] if fallback else None


def event_code_of(info: Optional[CapInfo]) -> str:
    """SAME event code, else the CAP-category pseudo-code."""
    if info is None:
        return "CAP-OTHER"
    for v in info.event_codes.get("SAME", []):
        if _CODE_RE.match(v):
            return v
    for cat in info.categories:
        if cat in CAP_CATEGORY_CODES:
            return CAP_CATEGORY_CODES[cat]
    return "CAP-OTHER"


def classify(status: str, code: str) -> str:
    if status in ("System", "Draft"):
        return CLS_IGNORED
    if code == "NPT":
        return CLS_NATIONAL_TEST
    if code in ("RMT", "RWT"):
        return CLS_ROUTINE_TEST
    if status == "Exercise" or code == "DMO":
        return CLS_EXERCISE
    if status == "Test":
        return CLS_ROUTINE_TEST
    return CLS_ACTUAL


def is_nationwide(same: Iterable[str], code: str) -> bool:
    """SAME 000000 is the whole United States; EAN and NPT are national by definition."""
    return "000000" in set(same) or code in NATIONAL_CODES


def area_match(same: List[str], ugc: List[str], code: str, values: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Match an alert's official geocodes against the operator's selection.

    SAME codes are PSSCCC: P = county subdivision (0 = entire county),
    SS = state FIPS, CCC = county FIPS (000 = entire state), 000000 = nationwide.
    UGC county codes (FLC086) map to state + county FIPS; UGC zone codes
    (FLZ063) are matched at state level only.

    Returns (matched, matched county/state codes for display).
    """
    if values.get("nationwide"):
        return True, []
    if values.get("nationwide_override", True) and is_nationwide(same, code):
        return True, []
    states: Set[str] = set(values.get("states") or [])
    counties: Set[str] = set(values.get("counties") or [])
    county_states = {c[:2] for c in counties}
    hits: List[str] = []
    for s in same:
        ss, ccc = s[1:3], s[3:6]
        if s == "000000":
            continue
        if ss in states:
            hits.append(ss + ccc if ccc != "000" else ss)
        elif ccc == "000" and ss in county_states:
            hits.append(ss)
        elif ss + ccc in counties:
            hits.append(ss + ccc)
    for u in ugc:
        ss = usps_to_fips(u[:2])
        if not ss:
            continue
        if ss in states:
            hits.append(ss + u[3:] if u[2] == "C" else ss)
        elif u[2] == "C" and ss + u[3:] in counties:
            hits.append(ss + u[3:])
    uniq: List[str] = []
    for h in hits:
        if h not in uniq:
            uniq.append(h)
    return bool(uniq), uniq


def has_area_selection(values: Dict[str, Any]) -> bool:
    return bool(values.get("nationwide") or values.get("states") or values.get("counties"))


def event_allowed(code: str, cls: str, values: Dict[str, Any]) -> Tuple[bool, str]:
    """Both the message class and the event code must be enabled."""
    if cls == CLS_IGNORED:
        return False, "system/draft message"
    if not values.get(CLASS_SETTING[cls], False):
        return False, f"{cls} disabled"
    if code in EVENT_REGISTRY:
        return (code in values.get("event_codes", []), f"event {code} disabled")
    return bool(values.get("include_unregistered")), f"unregistered event {code}"


# ---------------------------------------------------------------------------
# History records
# ---------------------------------------------------------------------------

def make_record(alert: CapAlert, values: Dict[str, Any], now: datetime, demo: bool = False) -> Dict[str, Any]:
    info = pick_info(alert, values["languages"], values["language_fallback"])
    code = event_code_of(info) if info else event_code_of(alert.infos[0] if alert.infos else None)
    same: List[str] = []
    ugc: List[str] = []
    descs: List[Tuple[str, List[str], List[str]]] = []
    for inf in alert.infos:
        for a in inf.areas:
            same.extend(x for x in a.same if x not in same)
            ugc.extend(x for x in a.ugc if x not in ugc)
            if inf is info:
                descs.append((a.desc, a.same, a.ugc))
    expires = None
    if info and info.expires:
        expires = info.expires
    elif alert.infos and any(i.expires for i in alert.infos):
        expires = max(i.expires for i in alert.infos if i.expires)
    if expires is None:
        expires = alert.sent + timedelta(seconds=DEFAULT_EXPIRY_S)
    cmam = ""
    if info:
        cmam = (info.parameters.get("CMAMtext") or [""])[0]
    rec = {
        "key": alert.key,
        "identifier": alert.identifier,
        "sender": alert.sender,
        "sent": _iso(alert.sent),
        "sent_ts": alert.sent.timestamp(),
        "status": alert.status,
        "msg_type": alert.msg_type,
        "scope": alert.scope,
        "references": alert.references,
        "code": code,
        "cls": classify(alert.status, code),
        "event": info.event if info else "",
        "language": info.language if info else "",
        "language_ok": info is not None,
        "category": registry_entry(code)[1],
        "severity": info.severity if info else "",
        "urgency": info.urgency if info else "",
        "certainty": info.certainty if info else "",
        "sender_name": info.sender_name if info else "",
        "headline": info.headline if info else "",
        "cmam": mesh_text(cmam)[:180],
        "instruction": (info.instruction if info else "")[:400],
        "areas": [{"desc": d[:120], "same": s[:60], "ugc": u[:60]} for d, s, u in descs][:40],
        "same": same[:500],
        "ugc": ugc[:500],
        "expires": _iso(expires),
        "expires_ts": expires.timestamp(),
        "first_seen": now.timestamp(),
        "relay": "new",
        "cancelled": False,
        "superseded": False,
        "demo": demo,
    }
    return rec


def rec_active(rec: Dict[str, Any], now: float) -> bool:
    return (float(rec.get("expires_ts", 0)) > now and not rec.get("cancelled") and not rec.get("superseded")
            and rec.get("msg_type") in ("Alert", "Update"))


def rec_matches(rec: Dict[str, Any], values: Dict[str, Any]) -> Tuple[bool, str, List[str]]:
    if rec.get("scope") != "Public":
        return False, "not public scope", []
    if not rec.get("language_ok", True):
        return False, "no preferred language", []
    ok, why = event_allowed(rec["code"], rec["cls"], values)
    if not ok:
        return False, why, []
    hit, hits = area_match(rec.get("same", []), rec.get("ugc", []), rec["code"], values)
    if not hit:
        return False, "outside selected areas", []
    return True, "", hits


def priority(rec: Dict[str, Any]) -> Tuple[int, int, int, float]:
    kind_rank = 3 if rec.get("_kind") == "cancel" else (2 if rec.get("cls") == CLS_ACTUAL else 1)
    return (-kind_rank, -SEVERITY_RANK.get(rec.get("severity", ""), 0),
            -URGENCY_RANK.get(rec.get("urgency", ""), 0), float(rec.get("sent_ts", 0)))


# ---------------------------------------------------------------------------
# Message formatting
# ---------------------------------------------------------------------------

def sender_short(rec: Dict[str, Any]) -> str:
    """IPAWS senderName is often 'COGID,Agency,Office' -> last part."""
    name = rec.get("sender_name") or ""
    parts = [p.strip() for p in name.split(",") if p.strip() and not p.strip().isdigit()]
    s = parts[-1] if parts else (rec.get("sender") or "")
    s = re.sub(r"\bEmergency Communications Center\b", "ECC", s)
    s = re.sub(r"\bEmergency Management\b", "EM", s)
    s = re.sub(r"\bOffice of\b", "", s).strip()
    return mesh_text(s)[:36]


def area_short(rec: Dict[str, Any], hits: Optional[List[str]] = None) -> str:
    """Prefer the operator's own matched counties, then the alert's areaDesc."""
    counties = [h for h in (hits or []) if len(h) == 5]
    if counties:
        names = [county_label(c, short=True) for c in counties]
        return names[0] + (f" +{len(names) - 1}" if len(names) > 1 else "")
    descs: List[str] = []
    for a in rec.get("areas", []):
        for d in re.split(r";\s*", a.get("desc", "")):
            if d and d not in descs:
                descs.append(d)
    if is_nationwide(rec.get("same", []), rec.get("code", "")) and not descs:
        return "United States"
    if not descs:
        st = [h for h in (hits or []) if len(h) == 2]
        return ", ".join(state_label(s) for s in st[:3]) or "area not specified"
    first = descs[0][:40]
    return first + (f" +{len(descs) - 1}" if len(descs) > 1 else "")


def _split_words(text: str, size: int) -> Tuple[str, str]:
    if len(text) <= size:
        return text, ""
    cut = text.rfind(" ", 0, size)
    cut = cut if cut > size // 2 else size
    return text[:cut].rstrip(), text[cut:].lstrip()


def compose(head: List[str], body: str, tail: List[str], max_len: int, max_parts: int = 1) -> List[str]:
    """Build 1..max_parts messages. `head` and `tail` (event, area, expiry,
    attribution) are never cut; only the body text is shortened."""
    sep = " | "
    head_s = mesh_text(sep.join(p for p in head if p))
    tail_s = mesh_text(sep.join(p for p in tail if p))
    body = mesh_text(body)
    # Very short limits: keep the attribution (last tail item, then plain "via IPAWS"),
    # and shorten the head instead.
    min_head = 24
    if len(head_s) + len(sep) + len(tail_s) > max_len and len(tail) > 1:
        tail_s = mesh_text(tail[-1])
    if len(head_s) + len(sep) + len(tail_s) > max_len and len(tail_s) > max_len - min_head - len(sep):
        tail_s = "via IPAWS"
    if tail_s and len(head_s) + len(sep) + len(tail_s) > max_len:
        head_s = clamp_text(head_s, max_len - len(sep) - len(tail_s))
    fixed = head_s + (sep + tail_s if tail_s else "")
    if not body:
        return [clamp_text(fixed, max_len)]
    single_room = max_len - len(fixed) - len(sep)
    if len(body) <= single_room or max_parts <= 1:
        if single_room < 12:
            return [clamp_text(fixed, max_len)]
        b = body if len(body) <= single_room else body[: single_room - 1].rstrip(" ,;:-") + "…"
        return [clamp_text(sep.join(p for p in (head_s, b, tail_s) if p), max_len)]
    # Multi-part: part 1 = head + body start; later parts continue the body; last ends with tail.
    parts: List[str] = []
    rest = body
    for i in range(max_parts):
        marker = f" ({i + 1}/{{n}})"
        prefix = head_s + sep if i == 0 else ""
        last = i == max_parts - 1
        suffix = sep + tail_s if tail_s else ""
        room = max_len - len(prefix) - len(marker) - 1
        if len(rest) + len(suffix) <= room or last:
            room_b = room - len(suffix)
            chunk = rest if len(rest) <= room_b else rest[: max(0, room_b - 1)].rstrip(" ,;:-") + "…"
            parts.append(prefix + chunk + suffix + marker)
            rest = ""
            break
        chunk, rest = _split_words(rest, room)
        parts.append(prefix + chunk + marker)
    n = len(parts)
    if n == 1:
        return [clamp_text(parts[0].replace(" (1/{n})", ""), max_len)]
    return [clamp_text(p.replace("{n}", str(n)), max_len) for p in parts]


def format_alert(rec: Dict[str, Any], values: Dict[str, Any], tz: tzinfo, now: datetime,
                 kind: str = "new", hits: Optional[List[str]] = None, max_len: int = MESHMONITOR_MAX_LEN,
                 max_parts: int = 1) -> List[str]:
    name, _cat, emoji, _ = registry_entry(rec.get("code", ""))
    event = (rec.get("event") or name).upper()[:60]
    prefix = "🧪 DEMO " if rec.get("demo") else ""
    prefix += CLASS_PREFIX.get(rec.get("cls", ""), "")
    if kind == "update" or (kind == "new" and rec.get("msg_type") == "Update"):
        prefix += "🔄 UPDATE "
    if kind == "cancel":
        head = [f"✅ {prefix}CANCELLED", f"{emoji} {event}"]
    else:
        # Test/exercise/demo markers lead, so they are the first thing a reader sees.
        head = [f"{prefix}{emoji} {event}"]
    if values.get("include_area", True):
        head.append(area_short(rec, hits))
    tail: List[str] = []
    if kind != "cancel" and values.get("include_expires", True):
        exp = datetime.fromtimestamp(float(rec.get("expires_ts", 0)), timezone.utc)
        tail.append("until " + fmt_time(tz, exp, now))
    tail.append(f"{sender_short(rec)} via IPAWS" if values.get("include_sender", True) else "via IPAWS")
    body = ""
    if kind != "cancel":
        body = rec.get("cmam") or rec.get("headline") or ""
        if values.get("include_instruction") and rec.get("instruction") and not rec.get("cmam"):
            body = (body + ". " if body else "") + rec["instruction"]
        if body and body.upper().startswith(event[:20]):
            body = body[len(event[:20]):].lstrip(" .:-")
    return compose(head, body, tail, max_len, max_parts)


def relay_test_message(tz: tzinfo, now: datetime, demo: bool = False) -> str:
    pre = "🧪 DEMO " if demo else ""
    return (f"{pre}🧪 RELAY TEST | MeshMonitor IPAWS Emergency Alerts relay check | "
            f"Not an emergency alert | {fmt_time(tz, now, now)}")


# ---------------------------------------------------------------------------
# Engine: poll, dedupe, relay decisions, commands
# ---------------------------------------------------------------------------

@dataclass
class Outgoing:
    key: str
    kind: str                # new / update / cancel / test
    messages: List[str]


class Engine:
    def __init__(self, settings: Settings, now_fn: Callable[[], datetime] = _utcnow,
                 http: Callable[..., Tuple[int, bytes]] = http_get, in_meshmonitor: bool = False):
        self.s = settings
        self.values = settings.values
        self.demo = self.values["mode"] == "demo"
        self.now_fn = now_fn
        self.http = demo_http(now_fn) if self.demo and http is http_get else http
        ddir = os.path.join(settings.data_dir, "demo") if self.demo else settings.data_dir
        self.store = Store(ddir)
        self.in_meshmonitor = in_meshmonitor
        self.last_poll: Dict[str, Any] = {}

    # -- feed -------------------------------------------------------------------
    def feed_url(self, since: datetime) -> str:
        return f"{self.s.feed_base}/{self.values['feed']}/recent/{_iso(since)}"

    def poll_due(self, now: float) -> bool:
        last = float(self.store.state.get("last_attempt", 0))
        return now - last >= self.values["poll_seconds"] - 15 or last > now

    def poll(self, force: bool = False) -> Dict[str, Any]:
        """Fetch new alerts if due. Never raises for provider problems."""
        now_dt = self.now_fn()
        now = now_dt.timestamp()
        st = self.store.state
        result: Dict[str, Any] = {"polled": False, "ok": None, "new": 0, "rejected": 0, "error": ""}
        if not force and not self.poll_due(now):
            return result
        if self.store.in_backoff(now):
            result["error"] = "backing off"
            return result
        last_ok_end = float(st.get("last_ok_window_end", 0))
        earliest = now - (FEED_MAX_WINDOW_S - WINDOW_SAFETY_S)
        since = max(earliest, last_ok_end - WINDOW_OVERLAP_S) if last_ok_end else earliest
        if last_ok_end and last_ok_end - WINDOW_OVERLAP_S < earliest:
            gap = int(earliest - (last_ok_end - WINDOW_OVERLAP_S))
            st["last_gap"] = {"at": now, "seconds": gap}
            _log(f"feed gap: {gap}s could not be covered (feed returns at most 30 minutes)", "info")
        since_dt = datetime.fromtimestamp(int(since), timezone.utc)
        st["last_attempt"] = now
        result["polled"] = True
        try:
            status, body = self.http(self.feed_url(since_dt), self.s.http_timeout)
            if status != 200:
                raise ProviderError(f"HTTP {status}", status)
            alerts, rejected = parse_feed(body)
        except RateLimited as e:
            self.store.record_failure(now, "rate limited", e.retry_after_s or 600)
            result.update(ok=False, error="rate limited")
            return result
        except ProviderError as e:
            self.store.record_failure(now, str(e))
            result.update(ok=False, error=str(e))
            _log(f"feed error: {e}", "info")
            return result
        self.store.record_success()
        st.update(last_ok=now, last_ok_window_end=now, last_count=len(alerts), last_rejected=len(rejected))
        for r in rejected[:5]:
            _log(f"rejected CAP alert: {r}", "info")
        result.update(ok=True, rejected=len(rejected))
        for a in alerts:
            if self.ingest(a, now_dt):
                result["new"] += 1
        self.last_poll = result
        return result

    def ingest(self, alert: CapAlert, now_dt: datetime) -> bool:
        """Record one alert in the persistent history. Returns False for duplicates."""
        h = self.store.history
        if alert.key in h:
            return False
        rec = make_record(alert, self.values, now_dt, demo=self.demo)
        now = now_dt.timestamp()
        if alert.msg_type in ("Ack", "Error") or rec["cls"] == CLS_IGNORED:
            rec["relay"] = "ignored"
        elif alert.msg_type == "Cancel":
            rec["relay"] = "ignored"
            for ref in alert.references:
                orig = h.get(ref)
                if orig is None:
                    continue
                orig["cancelled"] = True
                if orig.get("relay") == "sent":
                    rec["relay"] = "pending"
                    rec["_kind"] = "cancel"
                    rec["cancels"] = ref
        else:
            matched, why, hits = rec_matches(rec, self.values)
            if alert.msg_type == "Update":
                prev_sent = False
                for ref in alert.references:
                    orig = h.get(ref)
                    if orig is not None:
                        orig["superseded"] = True
                        prev_sent = prev_sent or orig.get("relay") == "sent"
                rec["_kind"] = "update"
                if prev_sent and not self.values.get("announce_updates", True):
                    matched, why = False, "updates not announced"
            if not matched:
                rec["relay"] = "filtered"
                rec["why"] = why
            else:
                rec["hits"] = hits
                rec["relay"] = "pending" if self.values["relay_enabled"] else "relay_off"
        if rec["relay"] == "pending" and rec.get("_kind") != "cancel" and not rec_active(rec, now):
            rec["relay"] = "expired"
        h[alert.key] = rec
        return True

    # -- Timer Trigger / poller ---------------------------------------------------
    def cycle(self) -> List[Outgoing]:
        """One poll + relay decision. Returns messages to send (already budgeted)."""
        now_dt = self.now_fn()
        self.poll()
        now = now_dt.timestamp()
        v = self.values
        out: List[Outgoing] = []
        if not v["relay_enabled"]:
            for rec in self.store.history.values():
                if rec.get("relay") == "pending":
                    rec["relay"] = "relay_off"
            return out
        budget = min(v["max_messages_per_run"], MAX_TIMER_MESSAGES,
                     max(0, v["max_messages_per_hour"] - self.store.sent_last_hour(now)))
        req = self.store.take_test_request()
        if req is not None and budget > 0:
            out.append(Outgoing("test", "test", [relay_test_message(self.s.tz, now_dt, self.demo)]))
            budget -= 1
        pending = [r for r in self.store.history.values() if r.get("relay") == "pending"]
        pending.sort(key=priority)
        max_age = v["max_alert_age_minutes"] * 60
        for rec in pending:
            kind = rec.get("_kind") or "new"
            if kind != "cancel":
                if not rec_active(rec, now):
                    rec["relay"] = "expired"
                    continue
                if now - float(rec.get("sent_ts", now)) > max_age:
                    rec["relay"] = "too_old"
                    continue
                # Settings may have changed since the alert was recorded.
                matched, why, hits = rec_matches(rec, v)
                if not matched:
                    rec["relay"], rec["why"] = "filtered", why
                    continue
                rec["hits"] = hits
            elif not v.get("announce_cancels", True):
                rec["relay"] = "filtered"
                continue
            if kind == "cancel":
                orig = self.store.history.get(rec.get("cancels", "")) or rec
                msgs = format_alert(orig, v, self.s.tz, now_dt, "cancel", orig.get("hits"), self.s.max_len, 1)
            else:
                msgs = format_alert(rec, v, self.s.tz, now_dt, kind, rec.get("hits"), self.s.max_len,
                                    v["parts_per_alert"])
            if len(msgs) > budget:
                if budget <= 0:
                    break  # stays pending for the next run, while still active and recent
                msgs = msgs[:1]
            out.append(Outgoing(rec["key"], kind, msgs))
            budget -= len(msgs)
            rec["relay"] = "sent"
            rec["sent_at"] = now
        sent_n = sum(len(o.messages) for o in out)
        if sent_n:
            self.store.record_sent(now, sent_n)
        return out

    # -- queries for commands -------------------------------------------------------
    def matching(self, active_only: bool = True, categories: Optional[Tuple[str, ...]] = None,
                 classes: Tuple[str, ...] = (CLS_ACTUAL,), ignore_class_toggle: bool = False
                 ) -> List[Tuple[Dict[str, Any], List[str]]]:
        now = self.now_fn().timestamp()
        v = dict(self.values)
        if ignore_class_toggle:
            for c in classes:
                v[CLASS_SETTING[c]] = True
            v["event_codes"] = list(EVENT_REGISTRY)
            v["include_unregistered"] = True
        out = []
        for rec in self.store.history.values():
            if rec.get("msg_type") not in ("Alert", "Update") or rec.get("cls") not in classes:
                continue
            if active_only and not rec_active(rec, now):
                continue
            if categories and rec.get("category") not in categories:
                continue
            ok, _why, hits = rec_matches(rec, v)
            if ok:
                out.append((rec, hits))
        out.sort(key=lambda x: (priority(x[0])[1:3], -float(x[0].get("sent_ts", 0))))
        return out

    def feed_health(self) -> Tuple[str, str]:
        """(short status, age label) for replies."""
        now = self.now_fn().timestamp()
        st = self.store.state
        last_ok = float(st.get("last_ok", 0))
        if not last_ok:
            return ("no data yet" if not st.get("last_error") else "error"), ""
        age = now - last_ok
        if self.store.in_backoff(now) or (st.get("last_error_at", 0) > last_ok):
            return "error", age_label(age)
        if age > max(3 * self.values["poll_seconds"], 600):
            return "stale", age_label(age)
        return "ok", age_label(age)

    def _stamp(self) -> str:
        status, age = self.feed_health()
        if status == "ok":
            return ""
        return f"⚠️ feed {status}{' ' + age if age else ''}"

    def _pre(self) -> str:
        return "🧪 DEMO " if self.demo else ""

    def cmd_status(self) -> str:
        v = self.values
        if not has_area_selection(v):
            return clamp_text(f"{self._pre()}🚨 IPAWS | no areas selected | set states/counties "
                              f"(see !ipaws areas)", self.s.max_len)
        items = self.matching()
        relay = "relay on" if v["relay_enabled"] else "relay off"
        tail = [self._stamp(), relay]
        if not items:
            return fit_parts([f"{self._pre()}🚨 IPAWS | ✅ no active alerts for your areas"] + tail, self.s.max_len)
        parts = [f"{self._pre()}🚨 IPAWS {len(items)} active"]
        now = self.now_fn()
        for rec, hits in items:
            emoji = registry_entry(rec["code"])[2]
            exp = datetime.fromtimestamp(float(rec["expires_ts"]), timezone.utc)
            parts.append(f"{emoji} {rec['code']} {area_short(rec, hits)} til {fmt_time(self.s.tz, exp, now)}")
        parts += [p for p in tail if p]
        return fit_parts(parts, self.s.max_len, more=lambda n: f"+{n} more")

    def _list(self, title: str, empty: str, categories: Optional[Tuple[str, ...]]) -> str:
        items = self.matching(categories=categories)
        stamp = self._stamp()
        if not items:
            return fit_parts([f"{self._pre()}{empty}", stamp], self.s.max_len)
        if len(items) == 1:
            rec, hits = items[0]
            return format_alert(rec, self.values, self.s.tz, self.now_fn(), "new", hits, self.s.max_len)[0]
        parts = [f"{self._pre()}{title} {len(items)}"]
        for rec, hits in items:
            emoji = registry_entry(rec["code"])[2]
            parts.append(f"{emoji} {rec['code']} {area_short(rec, hits)}")
        return fit_parts(parts + ([stamp] if stamp else []), self.s.max_len, more=lambda n: f"+{n} more")

    def cmd_amber(self) -> str:
        return self._list("🧒 AMBER/missing/Blue", "🧒 No active AMBER, missing-person or Blue Alerts for your areas",
                          ("missing",))

    def cmd_weather(self) -> str:
        return self._list("🌦️ Weather alerts", "🌦️ No active weather alerts for your areas",
                          WEATHER_CATEGORIES + ("cap",))

    def cmd_tests(self) -> str:
        v = self.values
        now = self.now_fn().timestamp()
        classes = (CLS_NATIONAL_TEST, CLS_ROUTINE_TEST, CLS_EXERCISE)
        recent = [(r, h) for r, h in self.matching(active_only=False, classes=classes, ignore_class_toggle=True)
                  if now - float(r.get("sent_ts", 0)) < 7 * 86400]
        flags = "relay: " + " ".join(f"{lab} {'on' if v[CLASS_SETTING[c]] else 'off'}" for c, lab in
                                     ((CLS_NATIONAL_TEST, "NPT"), (CLS_ROUTINE_TEST, "routine"),
                                      (CLS_EXERCISE, "exercise")))
        if not recent:
            return fit_parts([f"{self._pre()}🧪 No tests or exercises in 7 days for your areas", flags], self.s.max_len)
        recent.sort(key=lambda x: -float(x[0].get("sent_ts", 0)))
        now_dt = self.now_fn()
        parts = [f"{self._pre()}🧪 Tests 7d: {len(recent)}"]
        for rec, hits in recent:
            sent = datetime.fromtimestamp(float(rec["sent_ts"]), timezone.utc)
            parts.append(f"{rec['code']} {area_short(rec, hits)} {fmt_time(self.s.tz, sent, now_dt)}")
        return fit_parts(parts + [flags], self.s.max_len, more=lambda n: f"+{n} more")

    def cmd_areas(self) -> str:
        v = self.values
        if v["nationwide"]:
            where = "📍 Areas: entire United States"
        elif not has_area_selection(v):
            where = "📍 No areas selected"
        else:
            st = [state_label(s) for s in v["states"]]
            co = [county_label(c, short=True) for c in v["counties"]]
            where = "📍 " + ", ".join(st + co)
        nat = "nationwide alerts " + ("included" if v["nationwide_override"] or v["nationwide"] else "excluded")
        return fit_parts([where, nat], self.s.max_len)

    def cmd_latest(self) -> str:
        classes = tuple(c for c in (CLS_ACTUAL, CLS_NATIONAL_TEST, CLS_ROUTINE_TEST, CLS_EXERCISE)
                        if self.values[CLASS_SETTING[c]])
        items = self.matching(active_only=False, classes=classes or (CLS_ACTUAL,))
        if not items:
            return fit_parts([f"{self._pre()}📭 No IPAWS alerts recorded for your areas yet", self._stamp()],
                             self.s.max_len)
        rec, hits = max(items, key=lambda x: float(x[0].get("sent_ts", 0)))
        now = self.now_fn()
        msg = format_alert(rec, self.values, self.s.tz, now, "new", hits, self.s.max_len)[0]
        if not rec_active(rec, now.timestamp()):
            label = "cancelled" if rec.get("cancelled") else ("updated" if rec.get("superseded") else "expired")
            msg = clamp_text(f"📭 ({label}) " + msg, self.s.max_len)
        return msg

    def cmd_sources(self) -> str:
        status, age = self.feed_health()
        host = urllib.parse.urlparse(self.s.feed_base).hostname or "?"
        parts = [f"🚨 IPAWS {IPAWS_VERSION}", self.values["mode"],
                 f"feed {self.values['feed']}@{host}" if not self.demo else "feed simulated",
                 f"{status}{' ' + age if age else ''}",
                 "relay " + ("on" if self.values["relay_enabled"] else "off"),
                 f"{len(self.values['event_codes'])} codes", "not FEMA-affiliated"]
        return fit_parts(parts, self.s.max_len)


# ---------------------------------------------------------------------------
# Demo mode: simulated alerts, clearly labeled, never sent by Timer Triggers
# ---------------------------------------------------------------------------

DEMO_ALERTS = [
    # (identifier, code, event, category, severity, urgency, same, areaDesc, cmam, status)
    ("DEMO-0001", "TOR", "Tornado Warning", "Met", "Extreme", "Immediate", ["012086"], "Miami-Dade, FL",
     "SIMULATED: Tornado warning in this area. Take shelter now.", "Actual"),
    ("DEMO-0002", "CAE", "Child Abduction Emergency", "Rescue", "Severe", "Immediate", ["012011"], "Broward, FL",
     "SIMULATED AMBER Alert: example only, no child is missing.", "Actual"),
    ("DEMO-0003", "FFW", "Flash Flood Warning", "Met", "Severe", "Immediate", ["012099"], "Palm Beach, FL",
     "SIMULATED: Flash flooding. Avoid flooded roads.", "Actual"),
    ("DEMO-0004", "NPT", "Nationwide Test of the Emergency Alert System", "Safety", "Minor", "Future",
     ["000000"], "United States", "SIMULATED: This is only a test.", "Actual"),
]


def demo_feed_xml(now: datetime) -> bytes:
    """Build a simulated IPAWS feed document. Every alert says SIMULATED."""
    items = []
    for i, (ident, code, event, cat, sev, urg, same, desc, cmam, status) in enumerate(DEMO_ALERTS):
        sent = (now - timedelta(minutes=5 + i)).replace(microsecond=0)
        exp = sent + timedelta(hours=1)
        geos = "".join(f"<geocode><valueName>SAME</valueName><value>{s}</value></geocode>" for s in same)
        items.append(
            f'<alert xmlns="{CAP_NS}"><identifier>{ident}</identifier><sender>demo@ipaws-emergency-alerts.invalid</sender>'
            f"<sent>{sent.strftime('%Y-%m-%dT%H:%M:%S')}-00:00</sent><status>{status}</status><msgType>Alert</msgType>"
            f"<scope>Public</scope><note>SIMULATED DEMO ALERT, NOT REAL</note><info><language>en-US</language>"
            f"<category>{cat}</category><event>{event}</event><urgency>{urg}</urgency><severity>{sev}</severity>"
            f"<certainty>Observed</certainty><eventCode><valueName>SAME</valueName><value>{code}</value></eventCode>"
            f"<expires>{exp.strftime('%Y-%m-%dT%H:%M:%S')}-00:00</expires><senderName>Demo Mode (simulated)</senderName>"
            f"<headline>SIMULATED {event}</headline>"
            f"<parameter><valueName>CMAMtext</valueName><value>{html.escape(cmam)}</value></parameter>"
            f"<area><areaDesc>{desc}</areaDesc>{geos}</area></info></alert>")
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><ns1:alerts xmlns:ns1="{FEED_NS}">'
            + "".join(items) + "</ns1:alerts>").encode("utf-8")


def demo_http(now_fn: Callable[[], datetime]) -> Callable[..., Tuple[int, bytes]]:
    def _get(url: str, timeout: int, accept: str = "application/xml") -> Tuple[int, bytes]:
        return 200, demo_feed_xml(now_fn())
    return _get


DEMO_AREA_VALUES = {"states": [], "counties": ["12011", "12086", "12099"], "nationwide": False,
                    "receive_national_tests": True}


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

COMMAND_ALIASES = {
    "": "status", "status": "status", "active": "status", "summary": "status",
    "amber": "amber", "missing": "amber", "blue": "amber",
    "weather": "weather", "wx": "weather",
    "tests": "tests", "test": "tests", "npt": "tests",
    "areas": "areas", "area": "areas", "where": "areas",
    "latest": "latest", "last": "latest",
    "sources": "sources", "source": "sources", "version": "sources", "about": "sources",
    "help": "help", "h": "help", "?": "help",
}


def parse_command(message: str) -> Tuple[str, List[str]]:
    """Return ("ipaws", [args...]) for `!ipaws ...` / `/ipaws ...`, else ("", [])."""
    parts = (message or "").strip().split()
    if not parts or parts[0].lower() not in ("!ipaws", "/ipaws"):
        return ("", [])
    return ("ipaws", [p.lower() for p in parts[1:]])


def help_text(compact: bool = True) -> str:
    if compact:
        # Deliberately does not start with "!" so no responder can be triggered by it.
        return "🚨 IPAWS cmds: !ipaws [status|amber|weather|tests|areas|latest|sources|help] · not FEMA-affiliated"
    return (
        f"{IPAWS_NAME} {IPAWS_VERSION}\n"
        f"{DISCLAIMER}\n"
        "\n"
        "Provider: FEMA IPAWS-OPEN public CAP feed (apps.fema.gov)\n"
        "\n"
        "MeshMonitor commands:\n"
        "  !ipaws           active alerts for your areas (same as !ipaws status)\n"
        "  !ipaws amber     AMBER, missing-person and Blue Alerts\n"
        "  !ipaws weather   weather alerts\n"
        "  !ipaws tests     tests and exercises seen in the last 7 days\n"
        "  !ipaws areas     selected states, counties and nationwide handling\n"
        "  !ipaws latest    most recent matching alert\n"
        "  !ipaws sources   version, feed health, relay state\n"
        "  !ipaws help      this help\n"
        "\n"
        "Options:\n"
        "  --once                 one poll/relay cycle (standalone)\n"
        "  --serve                local settings and status page\n"
        "  --show-settings        print effective settings as JSON\n"
        "  --set KEY=VALUE        change a setting (repeatable), e.g. --set relay_enabled=true\n"
        "  --list-codes           event-code registry\n"
        "  --find-area TEXT       search states and counties (FIPS codes)\n"
        "  --queue-test-message   send one labeled relay test on the next Timer Trigger run\n"
        "  --version, --help\n"
    )


def handle_command(engine: Engine, args: List[str]) -> str:
    arg = args[0] if args else ""
    cmd = COMMAND_ALIASES.get(arg)
    if cmd is None:
        return clamp_text(f"❓ Unknown '{arg[:20]}' | try !ipaws help", engine.s.max_len)
    if cmd == "help":
        return help_text(True)
    if cmd in ("areas", "sources"):
        return engine.cmd_areas() if cmd == "areas" else engine.cmd_sources()
    engine.poll()
    return {"status": engine.cmd_status, "amber": engine.cmd_amber, "weather": engine.cmd_weather,
            "tests": engine.cmd_tests, "latest": engine.cmd_latest}[cmd]()


# ---------------------------------------------------------------------------
# Output (MeshMonitor JSON)
# ---------------------------------------------------------------------------

def _safe_line(text: str, max_len: int) -> str:
    """Clamp, and never start a line with a command prefix (no responder loops)."""
    t = clamp_text(text, max_len)
    if t.startswith(("!", "/")):
        t = clamp_text("› " + t, max_len)
    return t


def mm_out(response_text: str, max_len: int = MESHMONITOR_MAX_LEN, stream: Any = None) -> None:
    """Print exactly one MeshMonitor JSON object."""
    stream = stream or sys.stdout
    text = _safe_line(response_text, max_len) if response_text else ""
    stream.write(json.dumps({"response": text}, ensure_ascii=False) + "\n")
    stream.flush()


def mm_out_many(lines: List[str], max_len: int = MESHMONITOR_MAX_LEN, stream: Any = None) -> None:
    """Timer Trigger output: {"response": ""} when nothing is due, else
    {"response": "..."} or {"responses": [...]} (at most MAX_TIMER_MESSAGES)."""
    stream = stream or sys.stdout
    lines = [_safe_line(l, max_len) for l in lines if l and l.strip()][:MAX_TIMER_MESSAGES]
    if not lines:
        payload: Dict[str, Any] = {"response": ""}
    elif len(lines) == 1:
        payload = {"response": lines[0]}
    else:
        payload = {"responses": lines}
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def running_in_meshmonitor(env: Optional[Dict[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return env.get("MESSAGE") is not None or env.get("TIMER_NAME") is not None


# ---------------------------------------------------------------------------
# Optional local settings and status page (--serve)
# ---------------------------------------------------------------------------

DASHBOARD_ASSETS = {
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/assets/logo.svg": ("logo.svg", "image/svg+xml"),
    "/assets/icon-192.png": ("icon-192.png", "image/png"),
    "/assets/icon-512.png": ("icon-512.png", "image/png"),
}

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="csrf-token" content="__CSRF__">
<title>__TITLE__</title>
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="icon" href="/assets/logo.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/assets/icon-192.png">
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#0b1f3a">
<link rel="stylesheet" href="/app.css">
</head>
<body>
<header>
  <img src="/assets/logo.svg" alt="" width="48" height="48">
  <div><h1>__TITLE__</h1><p id="meta">Loading…</p></div>
  <nav><button type="button" data-tab="settings" class="tab on">Settings</button><button type="button" data-tab="status" class="tab">Status &amp; history</button></nav>
</header>
<p class="disclaimer">Independent project, not affiliated with or endorsed by FEMA or DHS. Not a replacement for official emergency alerts (Wireless Emergency Alerts, EAS, NOAA Weather Radio). Settings apply to this whole installation.</p>
<main>
<section id="tab-settings">
  <div id="errors" class="warn" hidden></div>
  <fieldset><legend>Operation</legend><div id="f-operation"></div></fieldset>
  <fieldset><legend>Message types</legend><div id="f-classes"></div></fieldset>
  <fieldset><legend>Alert categories and event codes</legend>
    <div class="row"><button type="button" id="codes-all">Select all</button><button type="button" id="codes-none">Select none</button><button type="button" id="codes-default">Defaults</button><input id="codes-filter" type="search" placeholder="Filter codes…" aria-label="Filter event codes"></div>
    <div id="f-codes"></div></fieldset>
  <fieldset><legend>Areas</legend><div id="f-geo-flags"></div>
    <div class="row"><input id="geo-search" type="search" placeholder="Search states and counties (e.g. Miami-Dade, FL or 12086)" aria-label="Search areas"></div>
    <ul id="geo-results" class="results"></ul>
    <h3>Selected</h3><div id="geo-chips" class="chips"></div></fieldset>
  <fieldset><legend>Delivery and language</legend><div id="f-delivery"></div></fieldset>
  <fieldset><legend>Polling and logging</legend><div id="f-polling"></div></fieldset>
  <div class="row sticky"><button type="button" id="save" class="primary">Save settings</button><button type="button" id="test-msg">Queue relay test message</button><span id="save-status"></span></div>
</section>
<section id="tab-status" hidden>
  <div class="tiles" id="tiles"></div>
  <h2>Recent alerts</h2>
  <table><thead><tr><th>Sent</th><th>Event</th><th>Area</th><th>Class</th><th>Relay</th></tr></thead><tbody id="history"></tbody></table>
</section>
</main>
<footer>Data: FEMA IPAWS-OPEN public CAP feed. Alerts are relayed as published; always follow official instructions.</footer>
<script src="/app.js"></script>
</body>
</html>
"""

APP_CSS = """:root{color-scheme:light dark;--bg:#f5f6f8;--fg:#0b1f3a;--muted:#5b6575;--card:#fff;--line:#d9dee6;--accent:#c8102e;--amber:#f2a900}
@media (prefers-color-scheme:dark){:root{--bg:#081322;--fg:#e8edf4;--muted:#97a3b4;--card:#0e1e33;--line:#1f3350;--accent:#ff4d5e}}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
header{display:flex;gap:14px;align-items:center;padding:16px 22px;border-bottom:1px solid var(--line);flex-wrap:wrap}
header img{width:48px;height:48px}h1{font-size:20px;margin:0}header p{margin:2px 0 0;color:var(--muted);font-size:13px}
nav{margin-left:auto;display:flex;gap:6px}.tab{border-radius:8px}.tab.on{background:var(--fg);color:var(--bg)}
.disclaimer{margin:0;padding:8px 22px;font-size:13px;background:rgba(242,169,0,.15);border-bottom:1px solid var(--line)}
main{max-width:1100px;margin:0 auto;padding:18px 22px 40px}
fieldset{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px;margin:0 0 16px}
legend{font-weight:700;padding:0 6px}h2,h3{font-size:15px;margin:12px 0 8px}
label.opt{display:flex;gap:8px;align-items:flex-start;padding:4px 0}label.opt small{color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:2px 16px}
.cat{border-top:1px solid var(--line);padding:8px 0}.cat h3{display:flex;gap:10px;align-items:center;margin:4px 0}
.cat h3 button{font-size:12px;padding:2px 8px}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:6px 0}
input[type=search],input[type=number],input[type=text],select{padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);min-width:220px}
input[type=number]{min-width:90px;width:110px}
button{padding:6px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
button:disabled,input:disabled,select:disabled{opacity:.55;cursor:not-allowed}
.results{list-style:none;margin:0;padding:0;max-height:220px;overflow:auto}.results li{padding:4px 0;border-bottom:1px solid var(--line)}
.chips{display:flex;flex-wrap:wrap;gap:6px}.chip{display:inline-flex;gap:6px;align-items:center;background:var(--bg);border:1px solid var(--line);border-radius:999px;padding:2px 4px 2px 10px}
.chip button{border:0;padding:0 6px;background:transparent}
.sticky{position:sticky;bottom:0;background:var(--bg);padding:10px 0;border-top:1px solid var(--line)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:18px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}.tile b{display:block;font-size:22px}.tile span{color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse;font-size:14px;background:var(--card)}th,td{text-align:left;padding:6px 8px;border-top:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;border-top:0}.warn{color:#b45309;font-weight:600}.lock{color:var(--muted);font-size:12px}
footer{color:var(--muted);font-size:12px;text-align:center;padding:10px}
"""

APP_JS = r""""use strict";
const CSRF=document.querySelector('meta[name="csrf-token"]').content;
let S=null, V=null, REG=null, GEO={states:{},counties:{}};
function el(tag,attrs,...kids){const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs||{})){if(k==="text")e.textContent=v;else if(k==="cls")e.className=v;else if(v===true)e.setAttribute(k,"");else if(v!==false&&v!=null)e.setAttribute(k,v);}for(const c of kids)if(c)e.append(c);return e;}
async function api(path,opts){const r=await fetch(path,Object.assign({cache:"no-store",credentials:"same-origin"},opts||{}));const d=await r.json().catch(()=>({}));if(!r.ok)throw Object.assign(new Error(d.error||("HTTP "+r.status)),{data:d});return d;}
function post(path,body){return api(path,{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":CSRF},body:JSON.stringify(body)});}
function locked(k){return S.locked.includes(k);}
function lockNote(k){return locked(k)?el("span",{cls:"lock",text:" (set by IPAWS_"+k.toUpperCase()+")"}):null;}
function check(k,label,hint){const i=el("input",{type:"checkbox",id:"s-"+k});i.checked=!!V[k];i.disabled=locked(k);i.addEventListener("change",()=>{V[k]=i.checked;});return el("label",{cls:"opt",for:"s-"+k},i,el("span",{},document.createTextNode(label),hint?el("br"):null,hint?el("small",{text:hint}):null,lockNote(k)));}
function num(k,label){const sc=S.schema[k];const i=el("input",{type:"number",id:"s-"+k,min:sc.min,max:sc.max,value:V[k]});i.disabled=locked(k);i.addEventListener("change",()=>{V[k]=parseInt(i.value,10);});return el("label",{cls:"opt",for:"s-"+k},el("span",{text:label+" ("+sc.min+"–"+sc.max+")"}),i,lockNote(k));}
function sel(k,label){const sc=S.schema[k];const s=el("select",{id:"s-"+k});for(const o of sc.options){const op=el("option",{value:o,text:o});if(o===V[k])op.selected=true;s.append(op);}s.disabled=locked(k);s.addEventListener("change",()=>{V[k]=s.value;});return el("label",{cls:"opt",for:"s-"+k},el("span",{text:label}),s,lockNote(k));}
function text(k,label,ph){const i=el("input",{type:"text",id:"s-"+k,value:Array.isArray(V[k])?V[k].join(", "):(V[k]||""),placeholder:ph||""});i.disabled=locked(k);i.addEventListener("change",()=>{V[k]=Array.isArray(V[k])?i.value.split(",").map(x=>x.trim()).filter(Boolean):i.value.trim();});return el("label",{cls:"opt",for:"s-"+k},el("span",{text:label}),i,lockNote(k));}
function renderOperation(){const f=document.getElementById("f-operation");f.replaceChildren(sel("mode","Mode (demo = simulated only, live = FEMA IPAWS)"),check("relay_enabled","Relay alerts to the mesh","Off by default. When off, Timer Triggers send nothing; commands still answer."));}
function renderClasses(){const f=document.getElementById("f-classes");f.replaceChildren(el("div",{cls:"grid"},...Object.entries(S.classes).map(([k,label])=>check(k,label))));}
function renderCodes(){const f=document.getElementById("f-codes");const q=document.getElementById("codes-filter").value.trim().toLowerCase();const lk=locked("event_codes");f.replaceChildren();
 for(const cat of REG.categories){const codes=REG.codes.filter(c=>c.category===cat.key&&(!q||(c.code+" "+c.name).toLowerCase().includes(q)));if(!codes.length)continue;
  const all=el("button",{type:"button",text:"all"});const none=el("button",{type:"button",text:"none"});all.disabled=none.disabled=lk;
  all.addEventListener("click",()=>{for(const c of codes)if(!V.event_codes.includes(c.code))V.event_codes.push(c.code);renderCodes();});
  none.addEventListener("click",()=>{V.event_codes=V.event_codes.filter(x=>!codes.some(c=>c.code===x));renderCodes();});
  const grid=el("div",{cls:"grid"});for(const c of codes){const i=el("input",{type:"checkbox",id:"c-"+c.code});i.checked=V.event_codes.includes(c.code);i.disabled=lk;
   i.addEventListener("change",()=>{V.event_codes=i.checked?[...new Set([...V.event_codes,c.code])]:V.event_codes.filter(x=>x!==c.code);});
   grid.append(el("label",{cls:"opt",for:"c-"+c.code},i,el("span",{text:c.emoji+" "+c.code+" — "+c.name})));}
  f.append(el("div",{cls:"cat"},el("h3",{},document.createTextNode(cat.emoji+" "+cat.label),all,none),grid));}
 f.append(check("include_unregistered","Also relay event codes that are not in the registry"));if(lk)f.prepend(lockNote("event_codes"));}
function renderGeoFlags(){document.getElementById("f-geo-flags").replaceChildren(check("nationwide","Receive alerts for the entire United States","Every alert in the feed, wherever it applies."),check("nationwide_override","Always include alerts addressed to the entire United States","Keeps national alerts (EAN, and NPT if tests are on) when only counties are selected."));}
function chips(){const c=document.getElementById("geo-chips");c.replaceChildren();
 const add=(label,k,code)=>{const b=el("button",{type:"button","aria-label":"Remove "+label,text:"×"});b.disabled=locked(k);b.addEventListener("click",()=>{V[k]=V[k].filter(x=>x!==code);chips();});c.append(el("span",{cls:"chip"},document.createTextNode(label),b));};
 for(const s of V.states)add((GEO.states[s]||s)+" (entire state)","states",s);for(const k of V.counties)add(GEO.counties[k]||k,"counties",k);
 if(!V.states.length&&!V.counties.length)c.append(el("span",{cls:"lock",text:V.nationwide?"Entire United States":"No areas selected: nothing will match until you add a state or county."}));}
let geoTimer=null;
function geoSearch(){clearTimeout(geoTimer);geoTimer=setTimeout(async()=>{const q=document.getElementById("geo-search").value.trim();const ul=document.getElementById("geo-results");ul.replaceChildren();if(q.length<2)return;
 const d=await api("/api/geo/search?q="+encodeURIComponent(q));for(const r of d.results){const k=r.type==="state"?"states":"counties";const b=el("button",{type:"button",text:"Add"});b.disabled=locked(k)||V[k].includes(r.code);
  b.addEventListener("click",()=>{if(!V[k].includes(r.code))V[k].push(r.code);(r.type==="state"?GEO.states:GEO.counties)[r.code]=r.label;b.disabled=true;chips();});
  ul.append(el("li",{},b,document.createTextNode(" "+(r.type==="state"?"State: ":"County: ")+r.label+" — "+r.code)));}},200);}
function renderDelivery(){document.getElementById("f-delivery").replaceChildren(el("div",{cls:"grid"},num("max_messages_per_run","Max messages per Timer run"),num("max_messages_per_hour","Max messages per hour"),num("parts_per_alert","Parts per alert"),num("max_len","Max characters per message"),check("include_area","Include area"),check("include_expires","Include expiry time"),check("include_sender","Include issuing authority"),check("include_instruction","Include instruction text (when no short WEA text)"),check("announce_updates","Announce updates"),check("announce_cancels","Announce cancellations"),text("languages","Preferred CAP languages","en-US, es-US"),check("language_fallback","Fall back to the first language block"),text("timezone","Time zone (blank = TZ)","America/New_York")));}
function renderPolling(){document.getElementById("f-polling").replaceChildren(el("div",{cls:"grid"},num("poll_seconds","Poll interval, seconds"),num("max_alert_age_minutes","Do not relay alerts older than (min)"),num("history_days","Keep history (days)"),sel("log_level","Logging"),sel("feed","IPAWS feed")));}
function renderAll(){renderOperation();renderClasses();renderCodes();renderGeoFlags();chips();renderDelivery();renderPolling();}
async function load(){S=await api("/api/settings");V=JSON.parse(JSON.stringify(S.values));REG=S.registry;GEO={states:S.state_labels,counties:S.county_labels};
 const errs=document.getElementById("errors");errs.hidden=!S.errors.length;errs.textContent=S.errors.join(" · ");
 document.getElementById("meta").textContent=S.version+" · settings file revision "+S.revision+" · "+S.path;renderAll();}
async function save(){const st=document.getElementById("save-status");st.textContent="Saving…";st.className="";
 const changes={};for(const k of Object.keys(V))if(!locked(k)&&JSON.stringify(V[k])!==JSON.stringify(S.values[k]))changes[k]=V[k];
 try{const d=await post("/api/settings",{revision:S.revision,changes});st.textContent="Saved (revision "+d.revision+")";await load();}
 catch(e){st.textContent="Not saved: "+((e.data&&e.data.errors)||[e.message]).join(" · ");st.className="warn";}}
async function testMsg(){const st=document.getElementById("save-status");try{const d=await post("/api/test-message",{});st.textContent=d.message;}catch(e){st.textContent="Failed: "+e.message;st.className="warn";}}
async function loadStatus(){const d=await api("/api/status");const t=document.getElementById("tiles");t.replaceChildren();
 for(const[label,val]of[["Feed",d.feed_status+(d.feed_age?" · "+d.feed_age:"")],["Relay",d.relay?"on":"off"],["Active for your areas",String(d.active)],["Sent last hour",String(d.sent_last_hour)],["Last error",d.last_error||"none"],["Mode",d.mode]])t.append(el("div",{cls:"tile"},el("b",{text:val}),el("span",{text:label})));
 const tb=document.getElementById("history");tb.replaceChildren();for(const h of d.history)tb.append(el("tr",{},el("td",{text:h.sent_local}),el("td",{text:h.emoji+" "+h.code+" "+h.event}),el("td",{text:h.area}),el("td",{text:h.cls}),el("td",{text:h.relay+(h.why?" ("+h.why+")":"")})));
 if(!d.history.length)tb.append(el("tr",{},el("td",{colspan:"5",text:"No alerts recorded yet."})));}
for(const b of document.querySelectorAll(".tab"))b.addEventListener("click",()=>{for(const x of document.querySelectorAll(".tab"))x.classList.toggle("on",x===b);const st=b.dataset.tab==="status";document.getElementById("tab-status").hidden=!st;document.getElementById("tab-settings").hidden=st;if(st)loadStatus();});
document.getElementById("codes-all").addEventListener("click",()=>{if(!locked("event_codes")){V.event_codes=REG.codes.map(c=>c.code);renderCodes();}});
document.getElementById("codes-none").addEventListener("click",()=>{if(!locked("event_codes")){V.event_codes=[];renderCodes();}});
document.getElementById("codes-default").addEventListener("click",()=>{if(!locked("event_codes")){V.event_codes=REG.defaults.slice();renderCodes();}});
document.getElementById("codes-filter").addEventListener("input",renderCodes);
document.getElementById("geo-search").addEventListener("input",geoSearch);
document.getElementById("save").addEventListener("click",save);
document.getElementById("test-msg").addEventListener("click",testMsg);
load().catch(e=>{document.getElementById("meta").textContent="⚠️ "+e.message;});
"""


def settings_payload(settings: Settings) -> Dict[str, Any]:
    schema = {}
    for k, (kind, default, extra) in SETTINGS_SCHEMA.items():
        d: Dict[str, Any] = {"kind": kind}
        if kind == "int":
            d["min"], d["max"] = extra
        if kind == "enum":
            d["options"] = list(extra)
        schema[k] = d
    v = settings.values
    return {
        "version": IPAWS_VERSION,
        "values": v,
        "locked": settings.locked,
        "errors": settings.errors,
        "revision": settings.revision,
        "path": settings.path,
        "schema": schema,
        "classes": {CLASS_SETTING[c]: lab for c, lab in CLASS_LABELS.items()},
        "registry": {
            "categories": [{"key": k, "label": lab, "emoji": e} for k, lab, e in CATEGORIES],
            "codes": [{"code": c, "name": n, "category": cat, "emoji": e, "default": d}
                      for c, (n, cat, e, d) in EVENT_REGISTRY.items()],
            "defaults": list(DEFAULT_EVENT_CODES),
        },
        "state_labels": {s: f"{geo_states()[s][1]} ({geo_states()[s][0]})" for s in v["states"] if s in geo_states()},
        "county_labels": {c: f"{geo_counties().get(c, c)}, {state_label(c[:2])}" for c in v["counties"]},
    }


def status_payload(settings: Settings) -> Dict[str, Any]:
    eng = Engine(settings)
    now = eng.now_fn()
    st, age = eng.feed_health()
    hist = sorted(eng.store.history.values(), key=lambda r: -float(r.get("sent_ts", 0)))[:100]
    rows = []
    for r in hist:
        sent = datetime.fromtimestamp(float(r.get("sent_ts", 0)), timezone.utc)
        rows.append({"sent_local": fmt_time(settings.tz, sent, now), "code": r.get("code", ""),
                     "emoji": registry_entry(r.get("code", ""))[2], "event": r.get("event", "") or r.get("msg_type", ""),
                     "area": area_short(r, r.get("hits")), "cls": r.get("cls", ""),
                     "relay": r.get("relay", ""), "why": r.get("why", "")})
    return {"version": IPAWS_VERSION, "mode": settings.values["mode"], "feed_status": st, "feed_age": age,
            "relay": settings.values["relay_enabled"], "active": len(eng.matching()),
            "sent_last_hour": eng.store.sent_last_hour(now.timestamp()),
            "last_error": str(eng.store.state.get("last_error", ""))[:120], "history": rows}


def check_auth(header: Optional[str], password: str) -> bool:
    """HTTP Basic: any user name, the configured password (constant-time compare)."""
    if not password:
        return True
    if not header or not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except Exception:
        return False
    _user, _, pw = decoded.partition(":")
    return hmac.compare_digest(hashlib.sha256(pw.encode()).digest(), hashlib.sha256(password.encode()).digest())


def settings_password(env: Dict[str, str]) -> str:
    pw = (env.get("IPAWS_SETTINGS_PASSWORD") or "").strip()
    pw_file = (env.get("IPAWS_SETTINGS_PASSWORD_FILE") or "").strip()
    if not pw and pw_file:
        try:
            with open(pw_file, "r", encoding="utf-8") as f:
                pw = f.read().strip()
        except OSError:
            pw = ""
    return pw


def test_message_note(settings: Settings) -> str:
    """Why a queued relay test would not be sent yet (empty if it will be)."""
    if settings.values["mode"] != "live":
        return " (mode is demo: Timer Triggers only transmit in live mode)"
    if not settings.values["relay_enabled"]:
        return " (relay is off: enable relay_enabled first)"
    return ""


def make_handler(env: Dict[str, str], password: str, allowed_hosts: Set[str], csrf: str):  # noqa: C901
    from http.server import BaseHTTPRequestHandler
    import threading

    lock = threading.Lock()
    failures: Dict[str, List[float]] = {}

    class Handler(BaseHTTPRequestHandler):
        server_version = f"{IPAWS_SOURCE}/{IPAWS_VERSION}"
        sys_version = ""

        def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store",
                  extra: Optional[Dict[str, str]] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self'; style-src 'self'; script-src 'self'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, data: Any) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _guard(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:  # DNS-rebinding protection
                self._send(421, b"misdirected request", "text/plain; charset=utf-8")
                return False
            ip = self.client_address[0]
            now = time.time()
            recent = [t for t in failures.get(ip, []) if now - t < 300]
            failures[ip] = recent
            if len(recent) >= 10:
                self._send(429, b"too many failed logins; wait 5 minutes", "text/plain; charset=utf-8")
                return False
            if not check_auth(self.headers.get("Authorization"), password):
                if password:
                    failures[ip].append(now)
                self._send(401, b"authentication required", "text/plain; charset=utf-8",
                           extra={"WWW-Authenticate": 'Basic realm="IPAWS Emergency Alerts settings", charset="UTF-8"'})
                return False
            return True

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            if not self._guard():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                page = PAGE_HTML.replace("__TITLE__", html.escape(IPAWS_NAME)).replace("__CSRF__", csrf)
                return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/app.js":
                return self._send(200, APP_JS.encode("utf-8"), "text/javascript; charset=utf-8")
            if path == "/app.css":
                return self._send(200, APP_CSS.encode("utf-8"), "text/css; charset=utf-8")
            if path == "/api/settings":
                return self._json(200, settings_payload(load_settings(env)))
            if path == "/api/status":
                with lock:
                    return self._json(200, status_payload(load_settings(env)))
            if path == "/api/geo/search":
                q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0][:60]
                return self._json(200, {"results": find_areas(q, 40)})
            if path == "/manifest.webmanifest":
                manifest = json.dumps({
                    "name": f"MeshMonitor {IPAWS_NAME}", "short_name": "IPAWS Alerts", "start_url": "/",
                    "display": "standalone", "background_color": "#0b1f3a", "theme_color": "#0b1f3a",
                    "icons": [{"src": "/assets/icon-192.png", "sizes": "192x192", "type": "image/png"},
                              {"src": "/assets/icon-512.png", "sizes": "512x512", "type": "image/png"}]})
                return self._send(200, manifest.encode("utf-8"), "application/manifest+json")
            if path in DASHBOARD_ASSETS:
                fname, ctype = DASHBOARD_ASSETS[path]
                try:
                    with open(os.path.join(ASSET_DIR, fname), "rb") as f:
                        return self._send(200, f.read(), ctype, "public, max-age=86400")
                except OSError:
                    if fname == "logo.svg":
                        return self._send(200, FALLBACK_LOGO_SVG.encode("utf-8"), ctype)
            return self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self) -> None:
            if not self._guard():
                return
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf):
                return self._json(403, {"error": "missing or invalid CSRF token"})
            origin = self.headers.get("Origin")
            if origin and (urllib.parse.urlparse(origin).netloc.lower() not in allowed_hosts):
                return self._json(403, {"error": "cross-origin request refused"})
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(415, {"error": "JSON required"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > 65536:
                return self._json(413, {"error": "request too large"})
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid JSON"})
            path = urllib.parse.urlparse(self.path).path
            with lock:
                settings = load_settings(env)
                if path == "/api/settings":
                    changes = body.get("changes") if isinstance(body, dict) else None
                    if not isinstance(changes, dict):
                        return self._json(400, {"error": "changes must be an object"})
                    ok, errors, rev = save_settings(settings, changes, body.get("revision"))
                    if not ok:
                        code = 409 if errors and "changed elsewhere" in errors[0] else 422
                        return self._json(code, {"error": "not saved", "errors": errors, "revision": rev})
                    _log(f"settings saved (revision {rev}): {', '.join(sorted(changes))}", "info")
                    return self._json(200, {"ok": True, "revision": rev})
                if path == "/api/test-message":
                    Store(settings.data_dir).queue_test_message(time.time(), "settings page")
                    note = test_message_note(settings)
                    return self._json(200, {"ok": True, "message": "Test message queued for the next Timer Trigger run" + note})
            return self._json(404, {"error": "not found"})

        def log_message(self, fmt: str, *args: Any) -> None:
            _log("http " + (fmt % args))

    return Handler


def build_server(env: Dict[str, str], host: str, port: int):
    """Create (but do not start) the settings server. Refuses unsafe setups."""
    from http.server import ThreadingHTTPServer

    password = settings_password(env)
    if host not in LOOPBACK_HOSTS and not password:
        raise ConfigError("IPAWS_WEB_HOST is not a loopback address: set IPAWS_SETTINGS_PASSWORD "
                          "(or IPAWS_SETTINGS_PASSWORD_FILE) to protect the settings page")
    if password and len(password) < 12:
        raise ConfigError("IPAWS_SETTINGS_PASSWORD must be at least 12 characters")
    csrf = secrets.token_urlsafe(32)
    httpd = ThreadingHTTPServer((host, port), None)  # type: ignore[arg-type]
    real_port = httpd.server_address[1]
    allowed = {f"{h}:{real_port}" for h in ("127.0.0.1", "localhost", "[::1]")}
    allowed.add(f"{host}:{real_port}".lower())
    for extra in _split_csv(env.get("IPAWS_WEB_ALLOWED_HOSTS", "")):
        allowed.add(extra.lower() if ":" in extra else f"{extra.lower()}:{real_port}")
    httpd.RequestHandlerClass = make_handler(env, password, allowed, csrf)  # type: ignore[assignment]
    return httpd


def run_server(env: Dict[str, str], settings: Settings) -> int:  # pragma: no cover - exercised manually
    try:
        httpd = build_server(env, settings.web_host, settings.web_port)
    except ConfigError as e:
        _status(f"⚠️ {e}")
        return 2
    _status(f"🌐 Settings page on http://{settings.web_host}:{httpd.server_address[1]}/ (Ctrl+C to stop)")
    if settings.web_host not in LOOPBACK_HOSTS:
        _status("⚠️ Reachable from other machines; password required. Prefer a VPN such as Tailscale, never the open internet.")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0


FALLBACK_LOGO_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect x="2" y="2" width="60" height="60" '
                     'rx="14" fill="#0b1f3a"/><path d="M32 10 50 17v14c0 11-8 19-18 23-10-4-18-12-18-23V17z" fill="#c8102e"/>'
                     '<rect x="29" y="20" width="6" height="16" rx="3" fill="#fff"/><circle cx="32" cy="42" r="3.5" fill="#fff"/></svg>')


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def demo_settings(settings: Settings) -> Settings:
    """Demo mode needs areas that match the simulated alerts if none are chosen."""
    if settings.values["mode"] == "demo" and not has_area_selection(settings.values):
        settings.values.update(DEMO_AREA_VALUES)
    return settings


def run_meshmonitor_command(message: str, env: Optional[Dict[str, str]] = None, engine: Optional[Engine] = None,
                            stream: Any = None) -> int:
    settings = engine.s if engine else demo_settings(load_settings(env))
    cmd, args = parse_command(message)
    if cmd != "ipaws":
        mm_out("", stream=stream)
        return 0
    if settings.errors and (not args or args[0] not in ("help", "sources")):
        mm_out(f"⚠️ Config: {settings.errors[0]}", settings.max_len, stream)
        return 0
    try:
        engine = engine or Engine(settings, in_meshmonitor=True)
        with FileLock(engine.store.lock_path):
            engine.store.reload()
            text = handle_command(engine, args)
            engine.store.flush(engine.now_fn().timestamp(), settings.values["history_days"])
    except ProviderError as e:
        text = f"⏳ IPAWS busy ({str(e)[:60]}), try again"
    except Exception as e:  # never leak a traceback onto stdout
        print(f"ipaws_emergency_alerts: {e!r}", file=sys.stderr)
        text = "⚠️ IPAWS error (see MeshMonitor logs)"
    mm_out(text or "⏸ No data", settings.max_len, stream)
    return 0


def run_timer(env: Optional[Dict[str, str]] = None, engine: Optional[Engine] = None, stream: Any = None) -> int:
    """MeshMonitor Timer Trigger: one poll + relay cycle, JSON out."""
    settings = engine.s if engine else load_settings(env)
    if settings.errors:
        print(f"ipaws_emergency_alerts config: {'; '.join(settings.errors)}", file=sys.stderr)
        mm_out_many([], stream=stream)
        return 0
    if settings.values["mode"] == "demo":
        # Simulated alerts are never transmitted over the radio.
        _log("demo mode: Timer Trigger sends nothing (set mode=live)", "info")
        mm_out_many([], stream=stream)
        return 0
    lines: List[str] = []
    try:
        engine = engine or Engine(settings, in_meshmonitor=True)
        with FileLock(engine.store.lock_path):
            engine.store.reload()
            for o in engine.cycle():
                lines.extend(o.messages)
            engine.store.flush(engine.now_fn().timestamp(), settings.values["history_days"])
    except Exception as e:
        print(f"ipaws_emergency_alerts: {e!r}", file=sys.stderr)
        lines = []
    mm_out_many(lines, settings.max_len, stream)
    return 0


def cli_settings(argv_ns: argparse.Namespace, env: Dict[str, str]) -> int:
    settings = load_settings(env)
    if argv_ns.set:
        changes: Dict[str, Any] = {}
        for item in argv_ns.set:
            k, sep, v = item.partition("=")
            if not sep:
                print(f"--set needs KEY=VALUE, got '{item[:40]}'", file=sys.stderr)
                return 2
            changes[k.strip()] = v.strip()
        ok, errors, rev = save_settings(settings, changes)
        if not ok:
            for e in errors:
                print(f"⚠️ {e}", file=sys.stderr)
            return 2
        print(f"✅ Saved {', '.join(sorted(changes))} (revision {rev}) to {settings.path}")
        settings = load_settings(env)
    if argv_ns.show_settings:
        print(json.dumps({"path": settings.path, "revision": settings.revision, "locked": settings.locked,
                          "errors": settings.errors, "settings": settings.values}, indent=2, ensure_ascii=False))
    return 2 if settings.errors else 0


def run_standalone(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(prog="ipaws_emergency_alerts.py", add_help=False)
    for flag in ("--once", "--serve", "--show-settings", "--list-codes", "--queue-test-message", "--validate"):
        ap.add_argument(flag, action="store_true")
    ap.add_argument("--set", action="append", default=[])
    ap.add_argument("--find-area", default=None)
    ns, _unknown = ap.parse_known_args(argv)
    env = dict(os.environ)

    if ns.list_codes:
        for key, label, emoji in CATEGORIES:
            print(f"\n{emoji} {label} [cat:{key}]")
            for c, (n, cat, e, d) in EVENT_REGISTRY.items():
                if cat == key:
                    print(f"  {'✔' if d else ' '} {c:<14} {e} {n}")
        print("\n✔ = enabled by default. Tests/exercises also need their message-type toggle.")
        return 0
    if ns.find_area is not None:
        res = find_areas(ns.find_area, 50)
        for r in res:
            print(f"{r['type']:<7} {r['code']:<6} {r['label']}")
        if not res:
            print("No match. Try a county name, 'Name, ST', a state name or a FIPS code.")
        return 0 if res else 1
    if ns.set or ns.show_settings or ns.validate:
        return cli_settings(ns, env)

    settings = load_settings(env)
    if ns.queue_test_message:
        Store(settings.data_dir).queue_test_message(time.time(), "command line")
        print("🧪 Relay test message queued for the next Timer Trigger run" + test_message_note(settings))
        return 0

    _status(f"🚨 {IPAWS_NAME} started ({IPAWS_VERSION})")
    _status(f"ℹ️ {DISCLAIMER}")
    if settings.errors:
        for e in settings.errors:
            _status(f"⚠️ Config error: {e}")
        return 2
    if ns.serve:
        return run_server(env, settings)

    settings = demo_settings(settings)
    v = settings.values
    _status(f"Mode: {v['mode']}{' (simulated alerts only)' if v['mode'] == 'demo' else ''}")
    _status(f"Areas: {Engine(settings).cmd_areas()}")
    _status(f"Relay: {'on' if v['relay_enabled'] else 'off'} | Codes: {len(v['event_codes'])} | Feed: {settings.feed_base}/{v['feed']}")
    _status(f"Data: {settings.data_dir}")
    engine = Engine(settings)
    if v["mode"] == "demo":
        # Show what relaying would look like, without needing relay_enabled.
        engine.values = dict(v, relay_enabled=True)
    _status(f"Polling every {v['poll_seconds']}s")
    while True:
        try:
            with FileLock(engine.store.lock_path):
                engine.store.reload()
                for o in engine.cycle():
                    for m in o.messages:
                        print(m, flush=True)
                if engine.last_poll.get("error"):
                    _status(f"⚠️ Feed: {engine.last_poll['error']}")
                engine.store.flush(engine.now_fn().timestamp(), v["history_days"])
        except ProviderError as e:
            _status(f"⚠️ {e}")
        except OSError as e:
            _status(f"⚠️ Could not write state: {e}")
        if ns.once or v["mode"] == "demo":
            return 0
        time.sleep(v["poll_seconds"])


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--version" in argv:
        print(f"{IPAWS_NAME} {IPAWS_VERSION}")
        return 0
    if "--help" in argv or "-h" in argv:
        print(help_text(False))
        return 0
    msg = os.getenv("MESSAGE")
    if msg is not None:
        return run_meshmonitor_command(msg)
    if os.getenv("TIMER_NAME") is not None:
        return run_timer()
    return run_standalone(argv)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        if not running_in_meshmonitor():
            _status("⏹ Stopped")
        sys.exit(0)
