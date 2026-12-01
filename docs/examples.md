# Examples

All alert texts below are **formats only**, built from the synthetic test fixtures. They are not real alerts.

## Commands

```text
!ipaws
🚨 IPAWS 2 active | 🌪️ TOR Miami-Dade FL til 15:50 EST | 🧒 CAE Broward FL til 16:05 EST | relay on

!ipaws amber
🧒 CHILD ABDUCTION EMERGENCY | Broward FL | SYNTHETIC AMBER Alert text | until 16:05 EST | State Police via IPAWS

!ipaws weather
🌦️ Weather alerts 2 | 🌪️ TOR Miami-Dade FL | 🌊 FFW Palm Beach FL

!ipaws tests
🧪 Tests 7d: 1 | NPT United States 14:20 EST | relay: NPT off routine off exercise off

!ipaws areas
📍 GA, Broward FL, Miami-Dade FL | nationwide alerts included

!ipaws latest
📭 (expired) 🌊 FLASH FLOOD WARNING | Palm Beach FL | SYNTHETIC: Avoid flooded roads. | until 13:10 EST | NWS Office via IPAWS

!ipaws sources
🚨 IPAWS v1.0.0 | live | feed public@apps.fema.gov | ok 1M | relay on | 40 codes | not FEMA-affiliated

!ipaws help
🚨 IPAWS cmds: !ipaws [status|amber|weather|tests|areas|latest|sources|help] · not FEMA-affiliated
```

When nothing is active: `🚨 IPAWS | ✅ no active alerts for your areas | relay on`.
When the feed has failed for a while, replies end with `⚠️ feed error 14M`.

## Relayed alerts (Timer Trigger)

```text
🌪️ TORNADO WARNING | Miami-Dade FL | SYNTHETIC: Take shelter now. | until 15:50 EST | NWS Office via IPAWS
🔄 UPDATE 🌪️ TORNADO WARNING | Miami-Dade FL | SYNTHETIC: warning extended | until 16:20 EST | NWS Office via IPAWS
✅ CANCELLED | 🌪️ TORNADO WARNING | Miami-Dade FL | NWS Office via IPAWS
🏃 EVACUATION IMMEDIATE | Miami-Dade FL | SYNTHETIC evacuation text | until 18:00 EST | County EM via IPAWS
🧪 TEST 🧪 REQUIRED WEEKLY TEST | Miami-Dade FL | until 13:15 EST | Broadcaster via IPAWS
🎯 EXERCISE 🌪️ TORNADO WARNING | Miami-Dade FL | until 11:00 EST | County EM via IPAWS
🧪 RELAY TEST | MeshMonitor IPAWS Emergency Alerts relay check | Not an emergency alert | 09:00 EST
```

With `parts_per_alert=2`, a long alert becomes:

```text
🚨 CIVIL EMERGENCY MESSAGE | Anoka MN | SYNTHETIC first part of the official text … (1/2)
… rest of the official text | until 22:25 CST | County ECC via IPAWS (2/2)
```

## Timer Trigger JSON

```json
{"response": ""}
{"response": "🌪️ TORNADO WARNING | Miami-Dade FL | SYNTHETIC: Take shelter now. | until 15:50 EST | NWS Office via IPAWS"}
{"responses": ["🌪️ TORNADO WARNING | …", "🧒 CHILD ABDUCTION EMERGENCY | …"]}
```

## Typical setups

**One county, warnings only (defaults)**

```bash
python3 ipaws_emergency_alerts.py --set mode=live --set counties=12086 --set relay_enabled=true
```

**A family across two states, AMBER and severe weather only**

```bash
python3 ipaws_emergency_alerts.py --set counties=12086,13121 \
  --set event_codes=cat:missing,cat:severe,cat:flood,EVI,SPW,CEM
```

**Statewide coverage with tests and exercises, Spanish first**

```bash
python3 ipaws_emergency_alerts.py --set states=PR --set receive_routine_tests=true \
  --set receive_exercises=true --set languages=es-US,en-US
```

**Low-airtime MeshCore channel**

```bash
python3 ipaws_emergency_alerts.py --set max_len=140 --set max_messages_per_run=2 --set max_messages_per_hour=6
```

**docker-compose (environment locks the values)**

```yaml
environment:
  - TZ=America/Chicago
  - IPAWS_MODE=live
  - IPAWS_STATES=OK
  - IPAWS_EVENT_CODES=default,+TOA,+SVA
  - IPAWS_RELAY_ENABLED=true
```

## Standalone

```bash
python3 ipaws_emergency_alerts.py              # demo: prints labeled simulated alerts and exits
IPAWS_MODE=live python3 ipaws_emergency_alerts.py --once
IPAWS_MODE=live IPAWS_RELAY_ENABLED=true python3 ipaws_emergency_alerts.py   # poll forever, print alerts
```

Cron, every two minutes:

```cron
*/2 * * * * cd /opt/ipaws && IPAWS_MODE=live IPAWS_RELAY_ENABLED=true python3 ipaws_emergency_alerts.py --once >> relayed.log 2>&1
```
