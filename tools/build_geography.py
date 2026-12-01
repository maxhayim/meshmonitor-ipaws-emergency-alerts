#!/usr/bin/env python3
"""Embed official U.S. Census Bureau FIPS state and county codes into the script.

SAME geocodes in IPAWS CAP alerts are P + state FIPS + county FIPS, so the
county list used for geographic selection comes straight from the Census
Bureau's public-domain code files:

    national_state2020.txt   https://www2.census.gov/geo/docs/reference/codes2020/national_state2020.txt
    national_county2020.txt  https://www2.census.gov/geo/docs/reference/codes2020/national_county2020.txt
    2024_Gaz_counties_national.txt (optional, adds Connecticut planning regions 09110-09190)
        https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_counties_national.zip

Connecticut's legacy counties (09001-09015) are kept alongside the planning
regions because alert originators may use either during the transition.

Usage (developer tool; standard library only):
    python3 tools/build_geography.py national_state2020.txt national_county2020.txt [2024_Gaz_counties_national.txt]
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "ipaws_emergency_alerts.py")
BEGIN = "# --- BEGIN GENERATED GEOGRAPHY (tools/build_geography.py) ---"
END = "# --- END GENERATED GEOGRAPHY ---"


def read_pipe(path):
    with open(path, encoding="utf-8-sig") as f:
        rows = [line.rstrip("\r\n").split("|") for line in f if line.strip()]
    head = rows[0]
    return [dict(zip(head, r)) for r in rows[1:]]


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    states = read_pipe(argv[0])
    counties = {}
    for r in read_pipe(argv[1]):
        code = r["STATEFP"] + r["COUNTYFP"]
        name = r["COUNTYNAME"]
        if r["STATE"] == "CT" and r["COUNTYFP"] in ("001", "003", "005", "007", "009", "011", "013", "015"):
            name += " (legacy)"
        counties[code] = name
    if len(argv) > 2:
        with open(argv[2], encoding="utf-8-sig") as f:
            lines = [l.rstrip("\r\n").split("\t") for l in f if l.strip()]
        head = [h.strip() for h in lines[0]]
        for row in lines[1:]:
            d = dict(zip(head, [c.strip() for c in row]))
            if re.match(r"^\d{5}$", d.get("GEOID", "")) and d["GEOID"] not in counties:
                counties[d["GEOID"]] = d["NAME"]
    for name in counties.values():
        if "|" in name or ";" in name:
            sys.exit(f"unexpected separator in county name: {name}")

    st_lines = ",\n".join(f'    ("{s["STATEFP"]}", "{s["STATE"]}", "{s["STATE_NAME"]}")'
                          for s in sorted(states, key=lambda s: s["STATEFP"]))
    by_state = {}
    for code in sorted(counties):
        by_state.setdefault(code[:2], []).append(code[2:] + counties[code])
    packed = "\n".join(f"{st}|" + ";".join(items) for st, items in sorted(by_state.items()))
    block = (
        f"{BEGIN}\n"
        f'GEO_SOURCE = "U.S. Census Bureau FIPS codes (2020 state/county files; 2024 gazetteer for CT planning regions)"\n'
        f"GEO_STATES: List[Tuple[str, str, str]] = [\n{st_lines},\n]\n"
        f'GEO_COUNTIES_PACKED = """\n{packed}\n"""\n'
        f"{END}"
    )
    with open(SCRIPT, encoding="utf-8") as f:
        src = f.read()
    start, end = src.index(BEGIN), src.index(END) + len(END)
    src = src[:start] + block + src[end:]
    with open(SCRIPT, "w", encoding="utf-8") as f:
        f.write(src)
    print(f"{len(states)} states/territories, {len(counties)} counties/equivalents embedded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
