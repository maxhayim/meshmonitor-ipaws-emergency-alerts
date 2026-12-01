# Configuration

IPAWS Emergency Alerts is configured without editing the Python source.

## Where settings live

| Layer | Location | Written by |
|---|---|---|
| Built-in defaults | the script | — |
| Settings file | `<IPAWS_DATA_DIR>/settings.json` (default `ipaws_data/` next to the script; `/data/scripts/ipaws_data/` in MeshMonitor) | `--serve` settings page, `--set` |
| Environment | `IPAWS_<SETTING>` variables | `docker-compose.yml`, shell |

Later layers win. A setting given in the environment is **locked**: the settings page shows it read-only and `--set` refuses to change it.

`settings.json` is written atomically (temporary file + rename) and carries a revision number. If two people save at once, the second save is refused with "settings changed elsewhere" instead of overwriting the first.

Settings are **installation-wide**. There are no per-user accounts or per-channel subscriptions: anyone who can open the settings page, run the script with `--set`, or edit the environment changes what the whole installation relays.

Invalid values are **reported and never silently replaced**. In MeshMonitor, a configuration error makes commands reply `⚠️ Config: …` and makes Timer Triggers send nothing.

## Changing settings

```bash
python3 ipaws_emergency_alerts.py --show-settings                       # effective settings (JSON)
python3 ipaws_emergency_alerts.py --set relay_enabled=true              # one change
python3 ipaws_emergency_alerts.py --set counties=12086,12011 --set states=GA
python3 ipaws_emergency_alerts.py --serve                               # settings page on 127.0.0.1:8788
python3 ipaws_emergency_alerts.py --find-area "anoka, mn"               # look up county FIPS codes
python3 ipaws_emergency_alerts.py --list-codes                          # event-code registry
python3 ipaws_emergency_alerts.py --queue-test-message                  # one labeled relay test
```

List values are comma-separated on the command line and in the environment.

## Operation

| Setting | Env | Default | Values |
|---|---|---|---|
| `mode` | `IPAWS_MODE` | `demo` | `demo` (simulated alerts, never transmitted) or `live` (FEMA IPAWS) |
| `relay_enabled` | `IPAWS_RELAY_ENABLED` | `false` | Timer Triggers relay alerts to the mesh. Commands answer either way. |
| `feed` | `IPAWS_FEED` | `public` | `public` (all public alerts), `public_non_eas`, `eas`, `PublicWEA`, `nwem` |

## Message types

Each message type is enabled independently. An alert is relayed only if its type **and** its event code are enabled.

| Setting | Env | Default | Covers |
|---|---|---|---|
| `receive_actual` | `IPAWS_RECEIVE_ACTUAL` | `true` | `status=Actual` alerts that are not tests |
| `receive_national_tests` | `IPAWS_RECEIVE_NATIONAL_TESTS` | `false` | Nationwide EAS tests (`NPT`) |
| `receive_routine_tests` | `IPAWS_RECEIVE_ROUTINE_TESTS` | `false` | Required Monthly / Weekly Tests (`RMT`, `RWT`) and any `status=Test` message |
| `receive_exercises` | `IPAWS_RECEIVE_EXERCISES` | `false` | `status=Exercise` messages and Practice/Demo Warnings (`DMO`) |

`status=System` and `status=Draft` messages, `Ack` and `Error` messages, and `Restricted` / `Private` scope alerts are never relayed.

## Event codes

| Setting | Env | Default |
|---|---|---|
| `event_codes` | `IPAWS_EVENT_CODES` | warnings and life-safety codes (✔ in `--list-codes`) |
| `include_unregistered` | `IPAWS_INCLUDE_UNREGISTERED` | `false`: relay SAME codes that are not in the registry |

`event_codes` accepts tokens, applied left to right:

| Token | Effect |
|---|---|
| `all` | every registered code |
| `none` | clear the selection |
| `default` | the default selection |
| `cat:<category>` | every code in a category |
| `TOR` or `+TOR` | add a code |
| `-TOR` / `-cat:<category>` | remove |

Examples: `default,+SVA,+TOA` · `cat:missing,cat:severe,EVI,SPW` · `all,-cat:cap,-cat:weather`.

Categories: `national`, `tests`, `missing`, `civil`, `hazmat`, `health`, `severe`, `flood`, `tropical`, `winter`, `geo`, `weather`, `cap`.

Alerts without a SAME event code are classified by their CAP `<category>` as `CAP-GEO`, `CAP-MET`, `CAP-SAFETY`, `CAP-SECURITY`, `CAP-RESCUE`, `CAP-FIRE`, `CAP-HEALTH`, `CAP-ENV`, `CAP-TRANSPORT`, `CAP-INFRA`, `CAP-CBRNE` or `CAP-OTHER`, and can be selected like any other code. To add a new SAME code, append one line to `EVENT_REGISTRY` in the script.

## Areas

| Setting | Env | Default | Values |
|---|---|---|---|
| `nationwide` | `IPAWS_NATIONWIDE` | `false` | every alert, wherever it applies |
| `states` | `IPAWS_STATES` | empty | `FL`, `12`, `Florida`, territories (`PR`, `GU`, `VI`, `AS`, `MP`, …) |
| `counties` | `IPAWS_COUNTIES` | empty | 5-digit county FIPS (`12086`) or 6-digit SAME (`012086`) |
| `nationwide_override` | `IPAWS_NATIONWIDE_OVERRIDE` | `true` | always include alerts addressed to the entire United States |

How matching works, using only the official geocodes in the alert:

- SAME code `PSSCCC`: `SS` state FIPS, `CCC` county FIPS, `P` county part (0 = whole county). A selected **state** matches any county in it. A selected **county** matches its own code (any part) and statewide codes (`SS000`) for its state.
- `000000` (and the national codes `EAN`, `NPT`) means the entire United States and matches whenever `nationwide_override` is on.
- NWS UGC county codes (`FLC086`) match like SAME codes. UGC zone codes (`FLZ173`) match a selected state only; they are never guessed down to a county.
- Area descriptions (`<areaDesc>`) are shown in messages but never used for matching.

With no state, county or `nationwide`, only nationwide alerts can match. `!ipaws` then replies `no areas selected`.

The county table is the U.S. Census Bureau FIPS list (2020 county codes, plus Connecticut's nine planning regions `09110`–`09190` from the 2024 gazetteer; Connecticut's legacy counties are kept as well).

## Delivery

| Setting | Env | Default | Range / values |
|---|---|---|---|
| `max_messages_per_run` | `IPAWS_MAX_MESSAGES_PER_RUN` | `3` | 1–5 |
| `max_messages_per_hour` | `IPAWS_MAX_MESSAGES_PER_HOUR` | `12` | 1–120 |
| `parts_per_alert` | `IPAWS_PARTS_PER_ALERT` | `1` | 1–3 messages per alert, marked `(1/2)` |
| `max_len` | `IPAWS_MAX_LEN` | `200` | 80–200 characters per message |
| `include_area` | `IPAWS_INCLUDE_AREA` | `true` | area (your matched county first) |
| `include_expires` | `IPAWS_INCLUDE_EXPIRES` | `true` | `until 15:50 EST` |
| `include_sender` | `IPAWS_INCLUDE_SENDER` | `true` | issuing authority before "via IPAWS" |
| `include_instruction` | `IPAWS_INCLUDE_INSTRUCTION` | `false` | append CAP `<instruction>` when there is no short WEA text |
| `announce_updates` | `IPAWS_ANNOUNCE_UPDATES` | `true` | relay `Update` messages for relayed alerts |
| `announce_cancels` | `IPAWS_ANNOUNCE_CANCELS` | `true` | relay `Cancel` messages for relayed alerts |
| `languages` | `IPAWS_LANGUAGES` | `en-US` | preferred CAP `<info>` languages, in order (up to 5) |
| `language_fallback` | `IPAWS_LANGUAGE_FALLBACK` | `true` | use the first `<info>` block when no preferred language is present; when `false`, such alerts are skipped |
| `timezone` | `IPAWS_TIMEZONE` | blank (= `TZ`, else UTC) | IANA name, e.g. `America/Chicago` |

The event, area, expiry and attribution are never cut; only the descriptive text is shortened.

## Polling, history and logging

| Setting | Env | Default | Range / values |
|---|---|---|---|
| `poll_seconds` | `IPAWS_POLL_SECONDS` | `120` | 60–1620 (the feed returns at most 30 minutes per request) |
| `max_alert_age_minutes` | `IPAWS_MAX_ALERT_AGE_MINUTES` | `60` | 5–1440; older alerts are recorded but not relayed |
| `history_days` | `IPAWS_HISTORY_DAYS` | `7` | 1–90 days after expiry |
| `log_level` | `IPAWS_LOG_LEVEL` | `info` | `quiet`, `info`, `debug` (stderr) |

## Environment-only variables

| Variable | Default | Meaning |
|---|---|---|
| `IPAWS_DATA_DIR` | `ipaws_data` next to the script | settings, history, state, lock |
| `IPAWS_FEED_BASE` | `https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest` | `https://` only. Staging: `https://tdl.apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest` |
| `IPAWS_HTTP_TIMEOUT` | `10` | seconds, 1–25 |
| `IPAWS_DEBUG` | `false` | `true` forces debug logging |
| `IPAWS_WEB_HOST` | `127.0.0.1` | settings page address |
| `IPAWS_WEB_PORT` | `8788` | settings page port |
| `IPAWS_WEB_ALLOWED_HOSTS` | empty | extra `Host` header values (e.g. a Tailscale name) accepted by the settings page |
| `IPAWS_SETTINGS_PASSWORD` | empty | HTTP Basic password for the settings page (any user name), at least 12 characters; required for a non-loopback `IPAWS_WEB_HOST` |
| `IPAWS_SETTINGS_PASSWORD_FILE` | empty | read the password from a file instead |

## Data files

| File | Content |
|---|---|
| `settings.json` | settings and revision |
| `history.json` | alert history and dedupe ledger (bounded: 5,000 alerts, `history_days`) |
| `state.json` | feed health, backoff, last poll window, hourly send log |
| `test_request.json` | a queued relay test (deleted when sent) |
| `.lock` | advisory lock between concurrent runs |
| `demo/` | separate history for demo mode |
