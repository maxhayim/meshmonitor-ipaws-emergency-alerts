---
name: Bug Report
about: Report a problem with IPAWS Emergency Alerts
title: "[BUG]"
labels: bug
assignees: ''
---

## What happened
Describe the problem and the exact reply or output.

## Expected
What did you expect? If an official source (WEA on your phone, NOAA Weather Radio, weather.gov) showed something different at the same time, describe it. Do not paste personal details from missing-person alerts.

## How to reproduce
- Command sent (e.g. `!ipaws amber`) or run mode (standalone / Auto Responder / Timer Trigger / `--serve`)
- Relevant settings (`--show-settings`) (**remove secrets**)

## Environment
- IPAWS Emergency Alerts version (`!ipaws sources`):
- Python version:
- MeshMonitor version:
- Mesh network (Meshtastic / MeshCore / other):

## Logs
Run with `IPAWS_DEBUG=true` and paste the stderr output (redact secrets).
