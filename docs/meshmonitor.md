# MeshMonitor Integration

IPAWS Emergency Alerts runs as a [MeshMonitor](https://github.com/Yeraze/MeshMonitor) user script. MeshMonitor delivers replies and relayed alerts over **Meshtastic**, **MeshCore**, and any other mesh network it supports. IPAWS Emergency Alerts never transmits on a radio itself.

It uses the same two MeshMonitor features as its companion script [National Airspace System Status](https://github.com/maxhayim/meshmonitor-nationalairspacesystem-status):

| Feature | Started when | What the script prints |
|---|---|---|
| **Auto Responder** (on-demand `!ipaws` commands) | MeshMonitor sets `MESSAGE` | Exactly one JSON object: `{"response": "..."}` |
| **Timer Triggers** (automatic relaying on a cron schedule) | MeshMonitor sets `TIMER_NAME` (no `MESSAGE`) | `{"response": ""}` when nothing is due, otherwise `{"response": "..."}` or `{"responses": ["...", ...]}` (at most `max_messages_per_run`, hard maximum 5) |

Diagnostics go to stderr only, so stdout always holds valid JSON. Each message is at most 200 characters (`max_len`), the limit MeshMonitor documents for script responses. For MeshCore channels with shorter payloads, lower `max_len` (for example 140) or enable MeshCore's multi-part replies in MeshMonitor.

The script needs **only the Python standard library**, so there is nothing to install inside the container.

> Relaying is **off** until you set `relay_enabled=true`, and demo mode never transmits. You can install, configure and test commands first without anything reaching the mesh on its own.

---

## 1. Install the script

**Script Management (recommended):** Settings → Automation → Auto Responder → Script Management → **Import Script** → select `ipaws_emergency_alerts.py`.

**Manual copy into `/data/scripts/`:**

```bash
docker cp ipaws_emergency_alerts.py meshmonitor:/data/scripts/
docker exec meshmonitor chmod +x /data/scripts/ipaws_emergency_alerts.py
```

The `mm_meta` header gives it the name **🚨 IPAWS Emergency Alerts** in MeshMonitor's script lists, plus `version` and `source` so **Settings → Scripts → Check for updates** can find new releases. MeshMonitor never updates a script on its own: an admin presses **Check for updates**, reads what changed, and presses **Update**. Your settings and history live in `/data/scripts/ipaws_data/`, so they are kept when the script file is replaced.

## 2. Configure alert subscriptions

Settings are installation-wide and stored in `/data/scripts/ipaws_data/settings.json` on MeshMonitor's persistent volume, so they survive container restarts and image upgrades. Pick one of three ways to change them.

**a) Command line inside the container**

```bash
docker exec meshmonitor python3 /data/scripts/ipaws_emergency_alerts.py --find-area "broward, fl"
docker exec meshmonitor python3 /data/scripts/ipaws_emergency_alerts.py \
  --set mode=live --set counties=12011,12086 --set states=GA \
  --set event_codes=default,+SVA,-BZW --set receive_national_tests=true
docker exec meshmonitor python3 /data/scripts/ipaws_emergency_alerts.py --show-settings
```

**b) Local settings page** (checkboxes, select all/none, area search and multi-select, history, feed health)

```bash
docker exec -it meshmonitor python3 /data/scripts/ipaws_emergency_alerts.py --serve
```

Inside the container the page listens on `127.0.0.1:8788`, which only the container itself can reach. Two ways to open it:

- **Simplest:** run the page on the Docker host, pointing `IPAWS_DATA_DIR` at the same `ipaws_data` folder on the mounted volume. It edits the same `settings.json` the MeshMonitor script reads:

  ```bash
  IPAWS_DATA_DIR=./scripts/ipaws_data python3 ipaws_emergency_alerts.py --serve
  # open http://127.0.0.1:8788/ on the host (or through an SSH tunnel: ssh -L 8788:127.0.0.1:8788 host)
  ```

- **Inside the container:** bind to all interfaces with a password, and publish the port to the host's loopback only:

  ```yaml
      ports:
        - "127.0.0.1:8788:8788"
      environment:
        - IPAWS_WEB_HOST=0.0.0.0
        - IPAWS_SETTINGS_PASSWORD_FILE=/data/scripts/ipaws_data/.settings_password
  ```

  ```bash
  docker exec -d meshmonitor python3 /data/scripts/ipaws_emergency_alerts.py --serve
  ```

  The page refuses to start on a non-loopback address without a password of at least 12 characters.

The settings page is optional. The MeshMonitor script never needs it to be running.

**c) Environment variables** in `docker-compose.yml` (these lock the setting; the page shows them read-only):

```yaml
services:
  meshmonitor:
    image: yeraze/meshmonitor:latest
    volumes:
      - ./scripts:/data/scripts
      - ./data:/data
    environment:
      - TZ=America/New_York
      - IPAWS_MODE=live
      - IPAWS_COUNTIES=12011,12086
      - IPAWS_EVENT_CODES=default,+SVA
      - IPAWS_RELAY_ENABLED=false
```

Without the `timezone` setting, MeshMonitor's `TZ` is used.

MeshMonitor removes variables that look like secrets (`*PASSWORD*`, `*TOKEN*`, …) before running scripts. The only secret here, `IPAWS_SETTINGS_PASSWORD`, is used only by `--serve`, never by the script MeshMonitor runs.

## 3. Auto Responder trigger

Settings → Automation → Auto Responder → **Add Trigger**:

| Field | Value |
|---|---|
| Trigger | `!ipaws, !ipaws {cmd}` (or one trigger per command) |
| Type | Script |
| Response | `/data/scripts/ipaws_emergency_alerts.py` |

The script reads the full message from `MESSAGE` and parses it itself, so `!ipaws`, `/ipaws`, `!ipaws amber`, `!ipaws latest`, etc. all work through the same script. Commands are read-only.

### Commands

| Command | Reply |
|---|---|
| `!ipaws` / `!ipaws status` | Active alerts for your areas, feed health warning if any, relay state |
| `!ipaws amber` | Active AMBER (`CAE`), missing-person (`MEP`) and Blue (`BLU`) alerts |
| `!ipaws weather` | Active weather alerts (severe, flood, tropical, winter, geophysical, other) |
| `!ipaws tests` | `NPT`, `RMT`, `RWT`, `DMO`, status Test and Exercise messages seen in 7 days, and which are relayed |
| `!ipaws areas` | Selected states and counties; whether nationwide alerts are included |
| `!ipaws latest` | Most recent matching alert, marked `(expired)`, `(cancelled)` or `(updated)` if no longer active |
| `!ipaws sources` | Version, mode, feed and host, feed health, relay state, number of enabled codes |
| `!ipaws help` | Command list |

A command checks the feed first when a poll is due, so replies are current even if no Timer Trigger is configured.

## 4. Timer Trigger (automatic relaying)

Open the source's **Automation** tab → **Timer Triggers**:

| Field | Value |
|---|---|
| Name | IPAWS Emergency Alerts (auto-filled from `mm_meta`) |
| Schedule | `*/2 * * * *` |
| Type | Script |
| Script | `/data/scripts/ipaws_emergency_alerts.py` |
| Channel | the channel that should receive alerts |

Each run:

- Polls the feed if `poll_seconds` (default 120, minimum 60) have passed, requesting alerts posted since the last successful poll (minus a 2-minute overlap; at most 29 minutes back).
- Records every alert in the persistent history, keyed by CAP `sender,identifier,sent`, so an alert is relayed once, even across restarts.
- Relays new alerts that pass **all** filters: message type toggle, event code, area, preferred language, `Public` scope, not expired, not older than `max_alert_age_minutes`.
- Relays an **update** (`🔄 UPDATE`) and marks the original superseded (`announce_updates`).
- Relays a **cancellation** (`✅ CANCELLED`) only when the cancelled alert was relayed (`announce_cancels`).
- Sends at most `max_messages_per_run` messages (most severe and most urgent first) and `max_messages_per_hour` per hour. Alerts over budget wait for the next run while still active and recent.
- Sends a queued **relay test message** (`--queue-test-message` or the settings page button), labeled `Not an emergency alert`.

Nothing is relayed while `relay_enabled` is false, in demo mode, or when the settings contain errors. Relaying is never triggered by text on the mesh.

## Managing subscriptions

| Goal | Setting |
|---|---|
| Only my county | `counties=12086` |
| My county and the whole neighboring state | `counties=12086` `states=GA` |
| The whole country | `nationwide=true` |
| Ignore national alerts when only counties are chosen | `nationwide_override=false` |
| Only AMBER / Blue / missing persons | `event_codes=cat:missing` |
| Defaults without blizzard warnings, plus tornado watches | `event_codes=default,-BZW,+TOA` |
| Monthly and weekly tests too | `receive_routine_tests=true` (codes `RMT`, `RWT` are enabled by default) |
| Nationwide EAS tests | `receive_national_tests=true` |
| Spanish first, English fallback | `languages=es-US,en-US` |

## Troubleshooting

| Reply | Fix |
|---|---|
| `⚠️ Config: IPAWS_COUNTIES: unknown county FIPS code '99999'` | Correct the value shown. Use `--find-area` to look up codes. |
| `🚨 IPAWS \| no areas selected` | Add states or counties, or set `nationwide=true` |
| `… \| ⚠️ feed error 12M` | FEMA unreachable or rejected the request for 12 minutes; the reply uses stored history. Check network access to `apps.fema.gov` from the container. |
| `… \| ⚠️ feed stale 20M` | No successful poll recently: no Timer Trigger is running and no command has polled |
| `{"response": ""}` from the timer | Nothing due. Check `relay_enabled`, `mode=live`, and `!ipaws sources` |
| `⏳ IPAWS busy (…)` | Another run held the lock for more than 8 seconds; try again |

Run with `IPAWS_DEBUG=true` (or `log_level=debug`) to write diagnostics to MeshMonitor's logs (stderr).
