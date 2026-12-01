# Data Providers

IPAWS Emergency Alerts uses one data source: FEMA's IPAWS-OPEN public alert feed. No scraping, no API keys, no third-party aggregators.

## FEMA IPAWS-OPEN public CAP feed

| | |
|---|---|
| **Endpoint** | `https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest/public/recent/<UTC time>` |
| **Time format** | Zulu time, e.g. `2026-12-01T14:31:00Z` |
| **Returns** | Alerts posted since that time, at most 30 minutes back (IDG §9.6 default limit) |
| **Format** | `<ns1:alerts xmlns:ns1="http://gov.fema.ipaws.services/feed">` wrapping CAP 1.2 `<alert>` elements (`urn:oasis:names:tc:emergency:cap:1.2`), each with an XML digital signature |
| **Empty result** | `<ns1:alerts …></ns1:alerts>` |
| **Access** | No PIN, no key. "As of IPAWS-OPEN 4.02, a PIN in the HTTPS Request is not required." (IDG §9.1) |
| **Reference** | *IPAWS-OPEN v4.02.06 Interface Design Guidance (draft, September 2024)*, section 9 "Public feeds" |

The `public` path is the **IPAWS All Hazards Information Feed** (IDG §9.5): any alert that passes CAP 1.2 and IPAWS Profile processing, regardless of dissemination path. It includes alerting authorities' AMBER, civil and evacuation alerts and the National Weather Service warnings that are sent through IPAWS.

Other paths on the same service, selectable with the `feed` setting:

| `feed` | Path | Content (IDG §9) |
|---|---|---|
| `public` (default) | `rest/public/recent/<time>` | all public alerts |
| `public_non_eas` | `rest/public_non_eas/recent/<time>` | public alerts not intended for EAS |
| `eas` | `rest/eas/recent/<time>` | alerts valid for EAS dissemination |
| `PublicWEA` | `rest/PublicWEA/recent/<time>` | alerts valid for WEA dissemination (CAP, not the carrier CMAC format) |
| `nwem` | `rest/nwem/recent/<time>` | alerts valid for NOAA Weather Radio (NWEM) |

FEMA's staging system (TDL) uses the host `tdl.apps.fema.gov`. Set `IPAWS_FEED_BASE=https://tdl.apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest` only for integration testing; TDL alerts are test traffic.

### Verified live

On 2026-12-01 the production `public/recent` endpoint was requested from this project without a PIN and returned HTTP 200 with `application/xml`, the `ns1:alerts` wrapper, and signed CAP 1.2 alerts carrying SAME geocodes, a SAME event code, and the `CMAMtext` / `CMAMlongtext` parameters. The script's parser, classifier, area matcher and formatter were run against that live response. No live alert content is stored in this repository.

### Access terms and redistribution

- FEMA's website describes the All-Hazards Information Feed as free of charge and describes a **Memorandum of Agreement (MOA)** process, through the IPAWS Program Management Office, for organizations that access and redistribute it. The public REST endpoint above does not require a PIN or credentials since IPAWS-OPEN 4.02.
- This project does not hold an MOA, and nothing here grants you redistribution rights. If you relay alerts to a wide or public audience, or operate this for an organization, review FEMA's current terms and contact the IPAWS Program Management Office (ipaws@fema.dhs.gov).
- IPAWS alert content is U.S. government information issued by the alerting authority named in each alert. This project keeps that authority's name in every relayed message ("… via IPAWS") and never alters alert meaning.
- The feed is not a tool to originate alerts. This project cannot send anything to IPAWS.
- Do not stress FEMA's servers: the poll interval has a 60-second floor, failures back off exponentially (30 s doubling to 30 min), and HTTP 429 `Retry-After` is honored (10 minutes if absent).

### What the script does with each response

1. Refuses non-HTTPS bases and redirects; verifies the TLS certificate; caps the response at 10 MiB.
2. Refuses any document with a DTD or entity declaration, then parses with the standard library.
3. Requires the `ns1:alerts` wrapper (or a single CAP 1.2 `<alert>`); rejects other namespaces.
4. Validates each alert (identifier, sender, sent, status, msgType, scope; references for Update/Cancel; SAME and UGC code formats) and bounds every text field. Invalid alerts are logged and skipped; valid ones are kept.
5. Records each alert once in the history, keyed by `sender,identifier,sent` (the CAP `references` format).

**Not verified:** the XML digital signature. Verifying it needs XML canonicalization and RSA code beyond the Python standard library. Authenticity relies on verified HTTPS to `apps.fema.gov` with redirects refused.

## U.S. Census Bureau FIPS codes (embedded)

County and state codes for the area selector come from the Census Bureau's public-domain code files (2020 state and county lists, plus the 2024 county gazetteer for Connecticut's planning regions), embedded by `tools/build_geography.py`. They are only used for validation, search and display; matching compares them with the geocodes inside each alert.

## Not used

| Source | Why not |
|---|---|
| NWS `api.weather.gov/alerts` | NWS alerts that matter for public warning also reach IPAWS; one source keeps deduplication simple. A future version could add it. |
| IPAWS PIN-based CAP exchange interfaces | For alerting authorities, not for receiving public alerts |
| IPAWS AWS SNS pilot | Pilot program that needs prior arrangement with IPAWS |
| OpenFEMA "IPAWS Archived Alerts" | Historical archive, not a live feed |
| Scraping any website | Never |
