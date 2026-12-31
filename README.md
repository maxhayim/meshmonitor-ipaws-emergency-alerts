<p align="center">
  <img src="docs/assets/logo.png"
       alt="MeshMonitor IPAWS Emergency Alerts"
       width="200"/>
</p>

<p align="center">
  <a href="https://www.python.org/">
    <img src="https://img.shields.io/badge/Python-3.8%2B-blue" alt="Python Version">
  </a>
  <a href="https://opensource.org/licenses/MIT">
    <img src="https://img.shields.io/badge/License-MIT-green" alt="License">
  </a>
  <a href="https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts/releases">
    <img src="https://img.shields.io/badge/Release-v1.1.0-orange" alt="Release">
  </a>
  <a href="https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts/actions/workflows/tests.yml">
    <img src="https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts/actions/workflows/tests.yml/badge.svg" alt="Tests">
  </a>
</p>

# 🚨 📡 IPAWS Emergency Alerts

**MeshMonitor IPAWS Emergency Alerts** is an independent integration that relays public **FEMA IPAWS** Common Alerting Protocol (CAP) alerts, including AMBER Alerts, tornado and flash flood warnings, civil emergencies, evacuations, shelter-in-place warnings and nationwide EAS tests, through [**MeshMonitor**](https://github.com/Yeraze/MeshMonitor).

It is a lightweight, single-file Python script that answers `!ipaws` commands and sends **short, emoji-led alerts** over [**Meshtastic**](https://meshtastic.org/), [**MeshCore**](https://meshcore.io), or any other mesh network MeshMonitor supports. You choose which alert types and which states and counties you receive.

MeshMonitor handles **Meshtastic, MeshCore, routing, channels, and delivery**.
IPAWS Emergency Alerts focuses purely on **CAP validation, filtering, deduplication, and alert formatting**.

No scraping.
No API keys.
No dependencies beyond the Python standard library.
No direct radio transmission.
**Relaying is off until you turn it on.**

> **Disclaimer:** This is an independent community project. It is **not affiliated with, endorsed by, or an official product of the Federal Emergency Management Agency (FEMA)**, the U.S. Department of Homeland Security (DHS), the FCC, or NOAA. It is **not a replacement for official emergency alerting systems**: Wireless Emergency Alerts on your phone, the Emergency Alert System on radio and TV, and NOAA Weather Radio. Mesh delivery is best-effort and can be delayed, truncated, or lost. Always follow instructions from official sources.

It is a companion to [National Airspace System Status](https://github.com/maxhayim/meshmonitor-nationalairspacesystem-status) (FAA airport and airspace status). Both are independent: run either one, or both.

---

## Project Overview

| | |
|---|---|
| **What** | Public FEMA IPAWS CAP alerts (AMBER, Blue, civil emergencies, evacuations, severe weather, tests) as short mesh messages, filtered by event type and by state/county |
| **How** | MeshMonitor **Auto Responder** (`!ipaws` commands) and **Timer Triggers** (automatic relaying) |
| **Script** | [`ipaws_emergency_alerts.py`](ipaws_emergency_alerts.py), Python 3.8+, standard library only |
| **Settings** | Persistent `settings.json`, edited with the optional local settings page (`--serve`), the command line (`--set`), or `IPAWS_*` environment variables |
| **Not** | An alert originator, an EAS encoder, a WEA replacement, or a source of SAME headers or attention tones |

---

## How It Works

```
FEMA IPAWS-OPEN public CAP feed  (apps.fema.gov … /rest/public/recent/<UTC time>)
                                   ↓
                         IPAWS Emergency Alerts
   (secure XML parsing + CAP validation, dedupe ledger, updates/cancels,
    event-type + official geocode filtering, airtime budget, formatting)
                                   ↓
                              MeshMonitor
                                   ↓
                     Meshtastic / MeshCore / other networks
```

- **Alerts** come from FEMA's IPAWS-OPEN public alert feed. Each request returns alerts posted since a timestamp (at most 30 minutes back), as CAP 1.2 XML.
- **Every alert is validated** before use: CAP 1.2 namespace, required fields, enumerations, sizes. Documents with DTDs or entities are refused.
- **Filtering uses official coverage only:** SAME geocodes (state + county FIPS) and NWS UGC codes in the alert, never keyword guessing on area text.
- **Changes are tracked locally.** A persistent ledger keyed by CAP `sender,identifier,sent` suppresses duplicates across restarts; updates and cancellations are linked to the alerts they reference.
- **MeshMonitor** sends the replies and relayed alerts over the radio.

---

## Quick Start (5-minute setup)

### 1) Clone or download

```bash
git clone https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts.git
cd meshmonitor-ipaws-emergency-alerts
```

Or download `ipaws_emergency_alerts.py` from the [latest release](https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts/releases).

---

### 2) Run demo mode (no internet, no hardware)

```bash
python3 ipaws_emergency_alerts.py
```

Demo mode is the default. You should see sample 🌪️, 🧒 and 🌊 alerts, each marked `🧪 DEMO` and `SIMULATED`.
Demo alerts are **never** sent by Timer Triggers, so nothing simulated can reach the radio.

---

### 3) Choose what and where

```bash
python3 ipaws_emergency_alerts.py --find-area "miami-dade, fl"      # county FIPS codes
python3 ipaws_emergency_alerts.py --list-codes                      # event-code registry
python3 ipaws_emergency_alerts.py --set mode=live --set counties=12086,12011 --set states=GA
python3 ipaws_emergency_alerts.py --set event_codes=default,+SVA     # defaults plus severe thunderstorm watch
```

Or use the settings page with checkboxes, area search and multi-select:

```bash
python3 ipaws_emergency_alerts.py --serve      # open http://127.0.0.1:8788/
```

---

### 4) Try a live command

```bash
MESSAGE='!ipaws' python3 ipaws_emergency_alerts.py
MESSAGE='!ipaws latest' python3 ipaws_emergency_alerts.py
```

Each prints exactly one JSON object, as MeshMonitor expects.

---

### 5) Run it

#### Option A — Inside MeshMonitor (recommended)

Import the script in **Script Management** (or copy it to `/data/scripts/`), then add an Auto Responder trigger and a Timer Trigger. Step by step: [docs/meshmonitor.md](docs/meshmonitor.md).

When you are satisfied with your filters, turn relaying on:

```bash
docker exec meshmonitor python3 /data/scripts/ipaws_emergency_alerts.py --set relay_enabled=true
```

#### Option B — Standalone poller

```bash
python3 ipaws_emergency_alerts.py          # polls every poll_seconds and prints alerts
python3 ipaws_emergency_alerts.py --once   # one cycle (handy for cron)
```

---

## Features

- 🚨 Public FEMA IPAWS CAP 1.2 alerts: AMBER (`CAE`), Blue (`BLU`), missing persons (`MEP`), civil emergencies (`CEM`, `CDW`, `LAE`), evacuations (`EVI`), shelter in place (`SPW`), tornado (`TOR`), severe thunderstorm (`SVR`), flash flood (`FFW`), hurricanes, tsunamis, hazmat and more
- 🗂️ Extensible event-code registry: 70+ SAME/EAS codes in 13 categories, plus CAP-category classes (`CAP-MET`, `CAP-ENV`, …) for alerts without a registered code
- ✅ Per-code checkboxes with select all / none / defaults, per category and overall
- 🧪 Actual emergencies, nationwide EAS tests (`NPT`), routine tests (`RMT`, `RWT`, status `Test`) and exercises (status `Exercise`, `DMO`) configured independently
- 📍 Nationwide, states and territories, counties, or any mix, using official Census FIPS / SAME codes, with search and multi-select
- 🇺🇸 Alerts addressed to the whole country (SAME `000000`, `EAN`, `NPT`) still reach you when you select only counties
- 🔄 Updates and ✅ cancellations linked to the alerts they reference; a cancellation is announced only if the original was relayed
- ⏳ Expiration handling: expired, cancelled, superseded or stale alerts are never relayed
- 🧾 Persistent deduplication and alert history; restarts never resend an alert
- 📻 Conservative airtime: per-run and per-hour message budgets, most severe first, 200-character messages, optional 2–3 part messages
- 🗣️ Preferred CAP languages with fallback (for example `es-US,en-US`)
- 🔒 Polite polling (2 min default, 1 min floor), exponential backoff, HTTP 429 `Retry-After`, gap detection after outages
- 🌐 Optional local settings and status page, localhost by default, password required for anything else
- 🧪 Offline demo mode and a labeled relay test message

---

## Supported Data Sources (v1.x)

| Data | Source | Notes |
|---|---|---|
| Public CAP alerts | FEMA IPAWS-OPEN `IPAWSOPEN_EAS_SERVICE/rest/public/recent/<time>` | "IPAWS All Hazards Information Feed" (IPAWS-OPEN IDG v4.02 §9.5). No PIN since IPAWS-OPEN 4.02. Requested live during v1.0.0 testing |
| Alternative feeds | `public_non_eas`, `eas`, `PublicWEA`, `nwem` paths on the same service | Selectable with the `feed` setting |
| Staging | `tdl.apps.fema.gov` (FEMA TDL) | For integration testing only: set `IPAWS_FEED_BASE` |
| Counties | U.S. Census Bureau FIPS codes, embedded | Public domain; includes Connecticut planning regions and legacy counties |

FEMA's website describes an MOA (Memorandum of Agreement) process for organizations that redistribute the All-Hazards Information Feed. Read [docs/providers.md](docs/providers.md) before relaying alerts to a wide audience.

---

## Operating Modes

- **demo** — simulated, clearly labeled alerts, no network access (default)
- **live** — FEMA IPAWS public feed

Each mode runs in any of these ways:

| Run mode | Started by | Output |
|---|---|---|
| Auto Responder | MeshMonitor sets `MESSAGE` | one JSON object `{"response": "..."}` |
| Timer Trigger | MeshMonitor sets `TIMER_NAME` | `{"response": ""}` or relayed alerts (live mode and `relay_enabled` only) |
| Standalone poller | `python3 ipaws_emergency_alerts.py [--once]` | alert lines on stdout |
| Settings page | `--serve` | local web page, JSON API |

---

## Requirements

- Python 3.8+ (Python 3.9+ recommended for named time zones; on 3.8 install `backports.zoneinfo` or use UTC)
- Internet access to `apps.fema.gov` for live data (not needed for demo mode)

No pip packages.
No Docker required.
No scraping.
No credentials.
Runs on Linux, Raspberry Pi, macOS, and inside the MeshMonitor Docker container.

---

## Configuration

Settings are stored in `ipaws_data/settings.json` next to the script (`/data/scripts/ipaws_data/` in MeshMonitor, on its persistent volume), written atomically. Precedence: built-in defaults < `settings.json` < `IPAWS_*` environment variables. A setting fixed by an environment variable is shown read-only on the settings page.

Most used:

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `demo` | `demo` or `live` |
| `relay_enabled` | `false` | Timer Triggers relay alerts to the mesh |
| `counties` / `states` | empty | Areas, as FIPS codes (`12086`) or state codes (`FL`, `12`) |
| `nationwide` | `false` | Every alert, anywhere |
| `nationwide_override` | `true` | Keep alerts addressed to the entire United States |
| `event_codes` | warnings and life-safety codes | `all`, `none`, `default`, `cat:<category>`, codes, `-CODE` |
| `receive_national_tests` / `receive_routine_tests` / `receive_exercises` | `false` | Tests and exercises, independently |
| `max_messages_per_run` / `max_messages_per_hour` | `3` / `12` | Airtime budget |

Every setting, with ranges and examples, is documented in [docs/configuration.md](docs/configuration.md). A complete template is in [.env.example](.env.example).

Invalid codes, areas, numbers or time zones are **reported, never silently replaced**.

Settings are **installation-wide**: there are no per-user accounts, and anyone who can open the settings page or run the script can change what the whole installation relays.

---

## MeshMonitor Integration

IPAWS Emergency Alerts uses MeshMonitor's **Auto Responder** and **Timer Trigger** script interfaces, the same approach as National Airspace System Status. It reuses MeshMonitor's delivery entirely.

- `mm_meta` header (name, emoji, version, author, source) for MeshMonitor's script list and **Check for updates**
- JSON-only stdout; diagnostics on stderr
- Messages ≤ 200 characters (`max_len`, MeshMonitor's documented limit), emoji-led
- Time zone falls back to MeshMonitor's `TZ`
- Settings, history and ledger in `/data/scripts/ipaws_data`, separate from other scripts
- Running it from two timers (for example one on Meshtastic and one on MeshCore)? Give one of them `--instance=meshtastic` in **Script arguments**. It then keeps its own folder (`ipaws_data_meshtastic`), so both timers get every alert
- A file lock keeps a Timer Trigger and an Auto Responder that run at the same moment from relaying the same alert twice

```bash
docker cp ipaws_emergency_alerts.py meshmonitor:/data/scripts/
docker exec meshmonitor chmod +x /data/scripts/ipaws_emergency_alerts.py
```

Script Management import, triggers, timers, subscriptions and troubleshooting: [docs/meshmonitor.md](docs/meshmonitor.md).

---

## Commands and Automatic Alerts

| Command | Function |
|---|---|
| `!ipaws` | Active alerts for your areas (same as `!ipaws status`) |
| `!ipaws status` | Active alerts, feed health, relay state |
| `!ipaws amber` | Active AMBER, missing-person and Blue Alerts |
| `!ipaws weather` | Active weather alerts |
| `!ipaws tests` | Tests and exercises seen in the last 7 days, and whether they are relayed |
| `!ipaws areas` | Selected states and counties, nationwide handling |
| `!ipaws latest` | The most recent matching alert |
| `!ipaws sources` | Version, mode, feed, health, relay state |
| `!ipaws help` | Available commands |

`/ipaws` works as an alias for `!ipaws`. Commands are read-only: nothing on the mesh can change settings.

Output (exactly one JSON object on stdout):

```json
{"response":"🚨 IPAWS 2 active | 🌪️ TOR Miami-Dade FL til 15:50 EST | 🧒 CAE Broward FL til 16:05 EST | relay on"}
```

Example alerts (formats only, built from synthetic test fixtures, not real events):

```
🌪️ TORNADO WARNING | Miami-Dade FL | SYNTHETIC: Take shelter now. | until 15:50 EST | NWS Office via IPAWS
🧒 CHILD ABDUCTION EMERGENCY | Broward FL | SYNTHETIC AMBER Alert text | until 16:05 EST | State Police via IPAWS
🔄 UPDATE 🌪️ TORNADO WARNING | Miami-Dade FL | SYNTHETIC: warning extended | until 16:20 EST | NWS Office via IPAWS
✅ CANCELLED | 🌪️ TORNADO WARNING | Miami-Dade FL | NWS Office via IPAWS
🧪 NATIONAL TEST 🧪 NATIONWIDE TEST OF THE EMERGENCY ALERT SYSTEM | United States | until 14:50 EST | Issuing Authority via IPAWS
🧪 RELAY TEST | MeshMonitor IPAWS Emergency Alerts relay check | Not an emergency alert | 09:00 EST
```

Every relayed alert keeps the **event**, **area**, **expiry** and **issuing authority + "via IPAWS"** attribution; only the descriptive text is shortened to fit. When the alert carries FEMA's short WEA text (`CMAMtext`), that official short text is used.

### Automatic alerts (MeshMonitor Timer Triggers)

When started by a Timer Trigger in live mode with `relay_enabled`, the script polls (at most every `poll_seconds`) and prints:

- `{"response": ""}` when nothing is due (MeshMonitor sends nothing), or
- `{"response": "..."}` / `{"responses": ["...", "..."]}` with new alerts, updates and cancellations (at most `max_messages_per_run`, most severe first; the rest wait for the next run while still active).

A schedule of `*/2 * * * *` with the default 120-second poll interval works well. More examples: [docs/examples.md](docs/examples.md).

MeshMonitor handles:
- Meshtastic, MeshCore, and any other mesh network it supports
- Routing
- Channels
- Retries

IPAWS Emergency Alerts never transmits on radios directly.

---

## Safety and Reliability

- **Relaying is off by default** (`relay_enabled=false`) and demo mode never transmits.
- **Never originates alerts.** It relays public CAP alerts as published, marks the issuing authority, and adds "via IPAWS".
- **No EAS imitation.** It never produces EAS attention tones, SAME headers (`ZCZC-…`), or EOM markers; such fragments are stripped from alert text.
- **Tests and exercises are labeled** (`🧪 TEST`, `🧪 NATIONAL TEST`, `🎯 EXERCISE`) and off by default.
- **No feedback loops.** Output never starts with `!` or `/`, commands are read-only, and only `!ipaws` / `/ipaws` messages are acted on.
- **Conservative airtime.** Duplicates are suppressed across restarts; per-run and per-hour budgets apply; old alerts (`max_alert_age_minutes`) are not relayed after an outage.
- **Safe errors.** Feed errors go to stderr and the status reply, never as alerts.

---

## 🌍 Remote Access (VPN)

If you host MeshMonitor or the settings page at home, reach it securely with a VPN such as **Tailscale**: no port forwarding, encrypted, and it works behind NAT / CGNAT. The settings page binds to `127.0.0.1` by default and refuses to start on any other address unless `IPAWS_SETTINGS_PASSWORD` is set. Never expose it to the open internet. Tailscale is optional.

---

## Mesh etiquette

This script follows MeshMonitor's [Bot, Script and Add-on Etiquette](https://meshmonitor.org/features/bot-etiquette). **Before you turn it on:**

1. **Check with your local mesh group.** Ask whether they want public emergency alerts on the mesh, and which channel they use for them. Someone may already run the same alerts: join their channel instead of adding a second copy.
2. **Set up a channel for these alerts** if your mesh doesn't have one, for example `PublicAlert` on Meshtastic (no `#`, 11 characters at most) or `#PublicAlert` on MeshCore. People who want the alerts add the channel, and everyone else never hears them.

- **What it sends:** one message per new public alert for your counties (a cancel or update only when it changes), and replies to `!ipaws` commands.
- **Length:** each message fits in one packet: 200 characters or less (`max_len`; 120 is a good value for MeshCore).
- **Where:** an agreed alerts channel (for example `PublicAlert` on Meshtastic or `#PublicAlert` on MeshCore), or answer `!ipaws` by DM. Never the default public channel (Meshtastic LongFast primary, MeshCore Public) unless your mesh says it's fine.
- **Timer interval:** every 5 minutes. It checks the feed that often but sends only when there is a new alert; most runs send nothing.
- **Cooldown:** set a cooldown on the `!ipaws` Auto Responder trigger, preferably per node. Timer Triggers have no cooldown; the script's ledger sends each alert once.
- **When it has nothing to say** (no new alert, a feed is down, bad input), it sends nothing. Errors go to the log, never to the mesh.

---

## Known Limitations

- **Not an official alerting system.** Mesh delivery is best-effort; alerts can be delayed by the poll interval, MeshMonitor's queue, and the radio network.
- The public feed returns at most 30 minutes of alerts per request. After an outage longer than that, alerts posted during the gap are missed (the gap is logged and shown by `!ipaws sources` / the status page).
- CAP XML digital signatures are **not verified** (that needs third-party cryptography libraries). Authenticity relies on verified HTTPS to `apps.fema.gov`, with redirects refused.
- UGC **zone** codes (for example `FLZ173`) are matched at state level only; they are never guessed down to counties. IPAWS alerts also carry SAME county codes, which are matched exactly.
- Polygon-only targeting is not evaluated; matching uses the alert's geocodes.
- Marine-zone SAME codes are not included in the area selector.
- MeshMonitor stops scripts after 30 seconds. With the default 10 s HTTP timeout, a slow FEMA response can leave a command reply on the existing history.

---

## Testing

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q
```

The test suite runs entirely offline using clearly labeled **synthetic** CAP fixtures (see [tests/fixtures/README.md](tests/fixtures/README.md)); no real alert content is stored in this repository and no alert is broadcast during tests. GitHub Actions runs it on Python 3.8, 3.12, and 3.13.

---

## License

This project is licensed under the MIT License.

See the [LICENSE](LICENSE) file for details.
Full license text: https://opensource.org/licenses/MIT

No third-party runtime dependencies. `pytest` (MIT) is used for testing only. The icon is original artwork (`docs/assets/logo.svg`).

---

## Contributing

Pull requests are welcome. Open an issue first to discuss ideas or report bugs. See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Related Projects

- [MeshMonitor](https://github.com/Yeraze/MeshMonitor): the mesh network monitoring platform this script runs in
- [National Airspace System Status](https://github.com/maxhayim/meshmonitor-nationalairspacesystem-status): companion MeshMonitor script for FAA airport delays, ground stops and closures

IPAWS Emergency Alerts is an independent companion integration with its own version sequence.

---

## Acknowledgments

* MeshMonitor built by [Yeraze](https://github.com/Yeraze)
* [FEMA IPAWS](https://www.fema.gov/emergency-managers/practitioners/integrated-public-alert-warning-system) for the public CAP alert feed
* [U.S. Census Bureau](https://www.census.gov/library/reference/code-lists/ansi.html) for FIPS state and county codes
* Companion to [National Airspace System Status](https://github.com/maxhayim/meshmonitor-nationalairspacesystem-status)

Meshtastic® is a registered trademark of Meshtastic LLC. MeshCore and other names are trademarks of their respective owners. This project is not affiliated with or endorsed by them, or by FEMA, DHS, the FCC, or NOAA. The icon does not use any FEMA or DHS logo, seal, or government insignia.

Discover other community-contributed scripts for MeshMonitor: https://meshmonitor.org/user-scripts.html
