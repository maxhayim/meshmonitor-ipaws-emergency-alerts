# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in IPAWS Emergency Alerts, please report it privately through [GitHub's private vulnerability reporting](https://github.com/maxhayim/meshmonitor-ipaws-emergency-alerts/security/advisories/new) or contact the maintainer directly.

Do not publish exploit details publicly before coordination.

## Supported Versions

| Version | Supported |
|---|---|
| v1.0.x | ✅ |

## Not an Official Alerting System

This project relays public FEMA IPAWS alerts for situational awareness. It is not affiliated with FEMA or DHS, is not a replacement for Wireless Emergency Alerts, the Emergency Alert System, or NOAA Weather Radio, and can be delayed, incomplete, or interrupted. Always follow instructions from official sources.

It never originates alerts, never reproduces EAS attention tones or SAME headers, and keeps the issuing authority's name in every relayed message.

## RF Network Warning

Mesh traffic (Meshtastic, MeshCore, or any other mesh network MeshMonitor supports) may be observable depending on network configuration.

Do not transmit API keys, secrets, or sensitive information over public mesh channels.

Use Direct Messages when possible.

Relaying emergency alerts uses shared airtime. Keep the default message budgets unless your mesh can carry more.

## Secure Development Practices

- No credentials are needed for the data source. The only optional secret, the settings-page password (`IPAWS_SETTINGS_PASSWORD` or `IPAWS_SETTINGS_PASSWORD_FILE`), is never logged, stored, or included in mesh messages or API responses.
- `.env` files are git-ignored. `.env.example` contains no real secrets.
- Network access is limited to the configured IPAWS feed base, which must be `https://` (TLS certificates verified, redirects refused). No scraping.
- The XML parser refuses any document containing a DTD, entity, element or attribute-list declaration (billion-laughs and external-entity protection) and responses are size-capped (10 MiB).
- Every CAP alert is validated (namespace, identifiers, times, enumerations, references, geocode formats) and every text field is length-bounded before use or storage. Control and bidirectional-override characters and SAME header fragments are stripped from mesh text.
- Mesh commands are read-only. Nothing received over the mesh can change settings or trigger a relay. Output never begins with `!` or `/`, so it cannot trigger another responder.
- Settings, history and state are written atomically; history is bounded. A file lock prevents duplicate relays from concurrent runs.
- In MeshMonitor mode stdout carries only the JSON response. Errors go to stderr, so tracebacks never reach the mesh.
- CAP XML digital signatures are not verified (standard library only); authenticity relies on verified HTTPS.

## Optional Settings Page (`--serve`)

- Binds to `127.0.0.1` by default. It refuses to start on any other address unless a password of at least 12 characters is configured (HTTP Basic; compared in constant time).
- Prefer a VPN such as Tailscale, or an SSH tunnel, over exposing the port. Never expose it to the open internet. HTTP Basic credentials are only protected in transit by the VPN or tunnel.
- Rejects requests whose `Host` header is not an expected local name (DNS-rebinding protection; add names with `IPAWS_WEB_ALLOWED_HOSTS`).
- State-changing requests require a per-process CSRF token, `application/json`, a same-origin `Origin` when present, and are capped at 64 KiB.
- Ten failed logins from one address within five minutes block further attempts for that period.
- No inline script; a strict Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff` and `no-referrer` are sent. Feed text is rendered with `textContent` only.
- Settings are installation-wide: anyone with access to the page can change what the whole installation relays.
