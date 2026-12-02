# Verification plan

Assumptions that could not be confirmed from documentation alone. Each item has an ID referenced from proposals and designs, the reason it matters, how to check it, and the decision that depends on it. Put spike scripts in `spikes/` and record results in the table at the end.

Order: V1, V2, V3 and V5a first — they decide whether snapshots must start immediately and whether the satellite part is viable.

```mermaid
flowchart LR
  V1[V1 Fingrid API] --> M0
  V2[V2 Fingrid 245/246 history] --> M0
  V8[V8 Day-ahead 15-min switch] --> M0
  V13[V13 eSett fee] --> M0
  V3[V3 ECMWF availability] --> M1
  V4[V4 MEPS] --> M1
  V6[V6 Soundings] --> M1
  V7[V7 ENTSO-E per unit] --> M1
  V9[V9 Terms eSett/UMM/ENTSO-E] --> M1
  V10[V10 Registry sources] --> M1
  V5a[V5a AMV density] --> GATE{{Go / no-go}}
  V5b[V5b Archive] --> M2
  V5c[V5c Latency] --> M2
  V5d[V5d Cropping] --> M2
  GATE --> M2
  V5e[V5e Flow precision] --> M3
  V11[V11 Intraday prices] --> M5
  M0[M0 markets core] --> M1[M1 weather and fleet] --> M2[M2 satellite inputs] --> M3[M3 analysis] --> M4[M4 nowcast] --> M5[M5 benchmark]
```

*Which check gates which milestone. V5a is the only item that can stop the satellite part.*

---

## V1. Fingrid API details
**Question.** Exact data endpoint, query parameters, time format, page size, pagination fields; any per-row metadata (e.g. publication time).
**Why.** Collector design and backfill budget.
**How.**
1. Register at data.fingrid.fi and subscribe to "Open Data starter" in the developer portal; open the API reference there.
2. Try a request (adjust the path to what the portal shows):
   ```bash
   curl -s -H "x-api-key: $FINGRID_API_KEY" \
     "https://data.fingrid.fi/api/datasets/181/data?startTime=2026-12-01T00:00:00Z&endTime=2026-12-01T06:00:00Z&format=json&pageSize=20000" | head -c 2000
   ```
3. Note pagination fields, maximum page size, and whether rows contain anything besides start, end and value.
4. Measure how many requests a full 2024–2026 backfill needs.
**Decision.** Chunk size and backfill duration; whether rows carry publication time (would simplify V2).
**Effort.** 1 hour.

## V2. Does Fingrid 245 overwrite history? Is 246 ever revised?
**Question.** Does the API keep only the latest value of the rolling forecast for each target time? Are day-ahead values changed after publication?
**Why.** If 245 history is overwritten, any historical comparison against it leaks the latest forecast; snapshots from day 1 are mandatory.
**How.**
1. Today: run a snapshot script every 15 minutes saving 245 for the next 72 h (timestamped files), and 246 once daily at 12:30 Helsinki.
2. Pick 10 target intervals. Check whether values for the same target differ across snapshots (they should, if the forecast updates).
3. After the targets have passed, query 245 history for them. If history equals the last snapshot before delivery → overwritten. If it equals an early snapshot → something else (document).
4. Cross-check: historical 245 error vs actual over a past month. A suspiciously small error, close to nowcast level at all horizons, indicates latest-value history.
5. For 246: compare the daily snapshot with a query for the same day made 2 and 7 days later.
**Decision.** Keep or drop snapshotting for 245/246; which history is usable for FG-RT in the benchmark.
**Effort.** Script 1 hour; result after 3 days.

## V3. ECMWF Open Data availability and archives
**Question.** When exactly is each run (and each step) available on the portal and on cloud mirrors? How long do mirrors keep data?
**Why.** As-of time of the background; whether historical replay with an ECMWF background is possible.
**How.**
1. Poll every 10 minutes for 3 days and log when each run first appears:
   ```python
   from ecmwf.opendata import Client

   for src in ["ecmwf", "aws"]:
       c = Client(source=src)
       print(src, c.latest(type="fc", step=0, param="100u"))
   ```
2. For a few runs, try retrieving late steps (e.g. 48 h) to see whether steps appear progressively.
3. List mirror contents back in time (bucket names per the AWS/Azure/GCP open-data registries), e.g.:
   ```bash
   aws s3 ls --no-sign-request s3://<ecmwf-open-data-bucket>/
   ```
   and find the oldest available date.
4. Confirm the exact parameter list (100u/100v, pressure levels, 2t, tcc) at 0.1° and 0.25°.
**Decision.** `issued_at` lag per run; replay window for TV-* with ECMWF background (or MEPS / no-background fallback).
**Effort.** Script 1 hour; result after 3 days.

## V4. FMI MEPS in open data
**Question.** Run frequency, forecast horizon, retention of past runs; confirm surface-only parameters.
**Why.** Whether MEPS is worth snapshotting as a second background.
**How.**
Use plain WFS requests (no `fmiopendata`: it is GPL-3.0+, see `docs/dependencies.md`):
```python
import httpx, re

WFS = "https://opendata.fmi.fi/wfs"
q = {
    "service": "WFS",
    "version": "2.0.0",
    "request": "getFeature",
    "storedquery_id": "fmi::forecast::harmonie::surface::grid",
    "starttime": "2026-12-02T00:00:00Z",
    "endtime": "2026-12-04T00:00:00Z",
}
xml = httpx.get(WFS, params=q, timeout=60).text
open("spikes/output/v4_meps.xml", "w").write(xml)
print(
    sorted(set(re.findall(r"<gml:timePosition>([^<]+)</gml:timePosition>", xml)))
)  # run/result times
print(len(re.findall(r"fileReference>", xml)), "GRIB file references")
```
Repeat daily for 3 days; record which runs disappear and when. Download one referenced GRIB and inspect parameters and levels with eccodes (`grib_ls`). List all stored queries with `request=describeStoredQueries` if names have changed.
**Decision.** Include MEPS snapshots (yes/no); polling frequency.
**Effort.** 1 hour + 3 days.

## V5. EUMETSAT satellite data
### V5a. AMV density over Finland (most important)
**How.**
1. Register at the EUMETSAT Data Store; get API key and secret.
2. Download 7 days of Meteosat-12 FCI AMVs (collection EO:EUM:DAT:0998):
   ```python
   import eumdac, datetime as dt

   token = eumdac.AccessToken((KEY, SECRET))
   coll = eumdac.DataStore(token).get_collection("EO:EUM:DAT:0998")
   for p in coll.search(dtstart=dt.datetime(2026, 11, 25), dtend=dt.datetime(2026, 12, 2)):
       with p.open() as fsrc, open(f"amv/{p}.bin", "wb") as fdst:
           fdst.write(fsrc.read())
   ```
3. Decode BUFR (e.g. `pdbufr` or eccodes) to latitude, longitude, pressure, speed, direction, quality index, channel.
4. Count vectors per 30-min slot in the Finland box (59–71°N, 19–32°E) and the extended upwind box, by layer (1000–850, 850–600 hPa), QI ≥ 60/80, and daylight vs dark. Compare with a control box at 50–55°N.
5. Compute the go/no-go metric from `m2-satellite-inputs/design.md`.
**Decision.** Go / no-go for the satellite part; whether own optical flow is needed from the start.
**Effort.** 1–2 days.

### V5b. Archive depth and publication time
**How.** Search the collection for the earliest date; inspect product metadata for publication/ingestion time vs sensing time.
**Decision.** Historical replay window; as-of rule for archived AMVs.

### V5c. Live latency
**How.** Poll the Data Store every 2 minutes for 3 days; record first-seen time vs sensing end time for AMV and FCI L1c products; compute p50/p95.
**Decision.** Realistic cycle timing and latency budget.

### V5d. Cropping and volume
**How.** Check FCI L1c product structure (chunks) and whether northern chunks can be downloaded alone; test Data Tailor with a region of interest; measure MB per 10-minute crop for the chosen channels.
**Decision.** Download strategy; disk and bandwidth sizing.

### V5e. Own optical-flow precision
**How.** For one week of crops, compute flow with 10-, 20- and 30-minute windows; compare with co-located AMVs (same cell, layer, ±15 min): speed bias, RMSE, direction error; split daylight/dark and by confidence.
**Decision.** Window length; confidence threshold; whether own vectors add value over AMVs.
**Effort.** 2–3 days.

## V6. FMI soundings
**Question.** Which stations and launch times are available in open data, and how far back?
**How.**
```python
import httpx, re

q = {
    "service": "WFS",
    "version": "2.0.0",
    "request": "getFeature",
    "storedquery_id": "fmi::observations::weather::sounding::multipointcoverage",
    "starttime": "2026-11-01T00:00:00Z",
    "endtime": "2026-11-08T00:00:00Z",
}
xml = httpx.get("https://opendata.fmi.fi/wfs", params=q, timeout=120).text
open("spikes/output/v6_soundings.xml", "w").write(xml)
print(sorted(set(re.findall(r"<gml:name[^>]*>([^<]+)</gml:name>", xml))))  # stations
```
Query month by month (responses are large); count launches per station; check that 100–200 m levels are present.
**Decision.** Stage A training set size; whether ERA5 or production-based validation must carry more weight.
**Effort.** 2 hours.

## V7. ENTSO-E per-unit wind generation for Finland
**How.** Get a token; query actual generation per unit for FI over a month (e.g. `entsoe-py` `query_generation_per_plant("FI", start, end)` or the corresponding document type in the REST API); list units and production types; check for wind units ≥100 MW.
**Decision.** Whether per-park actuals are available for validation of stages A/B.
**Effort.** 2 hours.

## V8. ENTSO-E day-ahead price resolution for FI
**How.** Query A44 for FI across autumn 2025; inspect `resolution` per Period (PT60M vs PT15M); find the switch date; check how the client library returns mixed resolutions.
**Decision.** Alignment logic for settlement.
**Effort.** 1 hour.

## V9. Terms of use: eSett Open Data, Nord Pool UMM, ENTSO-E
**How.** Read the terms pages; note whether local storage, analysis and publication of derived aggregates are allowed; if unclear, email the providers with the exact use case (source-available noncommercial tool, no redistribution of raw data, publication of aggregated results).
**Decision.** Which sources are enabled by default; wording in ATTRIBUTION and README.
**Effort.** 2 hours + reply time.

## V10. Registry sources
**How.** Download the latest Energy Authority power plant register (XLSX); list columns (type, capacity, location, owner, commissioning). Check Suomen Uusiutuvat for a park list with coordinates and hub heights; check licences of both.
**Decision.** Primary source and matching strategy; whether hub heights are available.
**Effort.** 2 hours.

## V11. Open intraday prices and gate closures (Finland)
**How.** Search the ENTSO-E Transparency Platform energy-prices section for FI intraday auction prices; check Nord Pool public data terms; read Fingrid / Nord Pool market rules for intraday gate closure times in FI.
**Decision.** Replace the assumed spread with real prices if open; default lead time for intraday corrections.
**Effort.** 2 hours.

## V12. Project name
**How.** Check `https://pypi.org/project/tuulivahti/` and GitHub search; also check trademarks informally.
**Decision.** Final name.
**Effort.** 15 minutes.

## V13. eSett imbalance fee
**How.** Check eSett Open Data fee endpoint and eSett price list; record the fee level and change dates for 2024–2026.
**Decision.** Fee term in settlement.
**Effort.** 30 minutes.

---

## Results log

| ID | Date | Result | Decision | Link to spike |
|---|---|---|---|---|
| V1 | 2026-12-02 | Endpoint `/api/datasets/{id}/data`; params `startTime`, `endTime`, `format`, `pageSize` (max 20 000), `page`; rows = `datasetId, startTime, endTime, value` only, no publication time; UTC ISO with ms; newest first; only page 1 has `nextPage`/`lastPage`; no rate-limit headers. A 3-min series 2024–2026 is ~511 k rows ≈ 26 requests. | Backfill chunks of up to 20 000 rows (e.g. 41 days of 3-min data) looped on `lastPage`; count requests client-side; snapshots are required for 245 (no issue time in rows). | `spikes/v1_fingrid_api.py` |
| V2 | | | | |
| V3 | | | | |
| V4 | | | | |
| V5a | | | | |
| V5b | | | | |
| V5c | | | | |
| V5d | | | | |
| V5e | | | | |
| V6 | | | | |
| V7 | | | | |
| V8 | | | | |
| V9 | | | | |
| V10 | | | | |
| V11 | | | | |
| V12 | | | | |
| V13 | 2026-12-02 | FI Imbalance Fee = 1.15 (assumed €/MWh) since 2021-11-01, no changes through 2026; Regulation Imbalance Fee 1.15 since 2025-06-05; Hourly Imbalance Fee ended 2025-10-01; Volume Fee varies 0–1.73 and is not tied to forecast error. | Settlement fee term = 1.15 €/MWh, read from the eSett history as a config default; Volume Fee excluded (assumption, applies to volumes regardless of forecast error and is the same for all variants). Unit to confirm against the eSett price list. | `spikes/v13_esett_fee.py` |
