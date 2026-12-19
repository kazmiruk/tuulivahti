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

**Progress 2026-12-15 (ENTSO-E).** General Terms of Use and the free-reuse list (18 Oct 2023) were read. CC-BY 4.0 applies only to listed items. **Mapping (assumption, checked against the 2019/2023 list tables and secondary summaries; not legal advice):** `da_price_fi` (Transparency **12.1.D**, API A44) and `wind_fcst_entsoe_*` (**14.1.D**, API A69) are **not** on the free-reuse list; clause 3.1 may require the primary owner's agreement for redistribution. **Token-holder OK 2026-12-15:** private store, derived metrics and publication, and synthetic recorded HTTP fixtures in git (no raw rows); demo API stays **derived-only** for ENTSO-E series until a separate UI review.

**Progress 2026-12-15 (eSett).** [opendata.esett.com](https://opendata.esett.com/) states all Open Data is under **CC0**; [Terms of Use](https://opendata.esett.com/terms) makes the API public with no authorisation. **Decision (partial):** eSett fee history used in settlement (V13) may be cited and stored; wider eSett ingestion stays with M1.

**Progress 2026-12-15 (Nord Pool UMM).** REMIT UMM General Terms (Nov 2024) and API General T&amp;Cs: internal storage and analysis/research allowed; **no republish, retransmit or redistribution** to third parties without written consent; API misuse includes re-selling or publishing API data. **Decision:** UMM ingestion (M1 task 3.2) **deferred by default** — enable only when outage-aware capacity (M4 stage B, V15) is prioritised; no raw UMM in public repo or demo API.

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

## V14. Is the 100 m wind a good stand-in for hub height, and is a fixed set of points enough?
**Question.** Finnish wind turbines have hub heights of roughly 100–170 m (assumption). Is IFS 100 m wind close enough to hub-height wind for a fleet-level correction, and do about a dozen capacity-weighted points reproduce fleet production well?
**Why.** The prototype `m6-demo-prototype` uses the 100 m wind as background and a handful of points instead of the park registry (M1).
**How.** For 2025, sample IFS 100 m wind at the configured points, weight by assumed capacity shares, and compare with Fingrid actual production divided by capacity (correlation, bias by wind speed, error after a monotone fit). Check hub heights in the Energy Authority register (V10) when available.
**Decision.** Keep the 100 m wind (or add a power-law factor to the median hub height); refine points and weights; whether the registry (M1) must come before a public demo.
**Effort.** 3 hours.

## V15. Can production be inverted to an effective wind speed?
**Question.** How often is the fleet in the range where the production-to-wind mapping is steep enough to invert (about 10–85 % of capacity), and how much do curtailment and outages distort it?
**Why.** The Kalman update uses the wind implied by actual production as its observation.
**How.** From the V14 sample, mark the share of intervals outside the invertible range by season; compare production with the fitted curve around negative day-ahead prices and large outages (UMM, when available).
**Decision.** Observation variance inflation outside the range; whether updates are skipped there.
**Effort.** 3 hours.

## V16. Publication lag of Fingrid actual production
**Question.** How long after the end of an interval is its actual value available through the API (datasets 75 and 181)?
**Why.** The as-of guard treats an observation as known at `ts_end_utc + lag`; the nowcast cutoff must respect the real lag.
**How.** From the collector's live runs, compare the newest interval's end with the fetch time for several days; record median and maximum.
**Decision.** `observation_lag` in `config/` for each actual series.
**Effort.** 1 hour, after a day of live data.

---

## V27. Publication lags for imbalance-direction inputs (M8)
**Question.** When does each candidate series for interval Q become available relative to `end(Q)`, from `issued_at_utc` / `ingested_at_utc` in our store?
**Why.** Every M8 feature at cycle T must respect real latency; wrong lags leak future information or erase usable signal.
**How.** `spikes/v27_publication_lags.py` on the local store (refresh with `deploy/vm/pull-data.sh` for collector-era `ingested_at_utc`). Live-window filter: per-interval minimum `ingested − end` ≤ 6 h. Forecasts: `issued_at_utc − end(Q)` where issued exists; DA wind and DA price use auction rule (known by noon Helsinki D-1).
**Decision.** Conservative `observation_lag` / feature cutoffs in `config/imbalance.yaml` (rounded up from measured p95 or documented rules).
**Effort.** ~1 hour after a store copy exists.

## V28. Base rates and naive direction skill (M8)
**Question.** How often is dominating direction / spread sign +1 vs −1 by month, hour and regime? Does persistence of the last published direction beat the base rate at 15–120 min?
**Why.** Sets the skill bar before models and battery policies.
**How.** `spikes/v28_imbalance_base_rates.py`; regimes per `docs/sources.md` (mFRR energy from 2025-03-04) and pricing change 2026-06-01 (confirm separately).
**Decision.** Whether persistence is a serious naive policy; class weights for models.
**Effort.** ~1 hour.

## V29. Battery imbalance rules in Finland (M8)
**Question.** What do Fingrid and eSett documents say about settling battery charge/discharge in imbalance, and is **deliberate** imbalance exposure allowed?
**Why.** A positive backtest is not permission to trade; scope must stay honest.
**How.** Document review with citations: `spikes/v29_battery_rules.md` (NBS Handbook, Fingrid BRP/storage terms).
**Decision.** Open questions stay in the M8 explainer; virtual backtest labelled counterfactual.
**Effort.** ~2 hours.

---

## V20. Does a blend of the open forecasts beat the best single one at every lead?
**Question.** With weights fitted on earlier months only, is a combination of persistence of measured production, TV-KF, the background curve and FG-DA at least as accurate as the best of the open forecasts (persistence or FG-DA) at each lead from 15 minutes to 6 hours, and which forecast carries the gain at which lead?
**Why.** TV-KF alone is behind persistence at 15 and 60 minutes and behind FG-DA beyond about 4 hours; the goal is a result better than any open source taken alone, not a better single model (M7).
**How.** `spikes/v20_horizon_blend.py`: per test month and lead, ridge regression of (actual − persistence) on (forecast − persistence) for TV-KF, background curve and FG-DA, fitted on the preceding six months whose targets were known before the month began; first test month 2025-06; FG-DA used only if issued at or before the cycle; output limited to 0..capacity; leave-one-out variants; daily paired difference of absolute errors with a bootstrap over days; hold-out (last two months) reported separately.
**Decision.** Which forecasts enter the combination at which lead (M7, design D2), and whether the combination replaces the single model in the pages and the settlement.
**Effort.** Half a day.

---

## V19. Does the filter see the fleet when it matters, and does it beat persistence?
**Question.** Where does the TV-KF lose to holding the last measured production (persistence), and which change of the filter is justified by the data?
**Why.** At 15 and 60 minutes the first replay was behind persistence by 50 % and 10 %, and euros followed errors.
**How.** Replay errors binned by the production share at the cycle (bins A < 5 %, B 5–10 %, … F 80–90 % of capacity), then `spikes/v17_replay_tuning.py` with variants (`censor_high`, `censor_low`, `tail_months`); chosen on the months before the hold-out, the hold-out reported separately.
**Decision.** Which one-sided observations and curve tail the filter keeps (D3).
**Effort.** Half a day.

---

## V18. Does the satellite departure carry information about the fleet's wind correction?
**Question.** Does the hourly mean AMV departure from ECMWF (by box and layer) predict the correction implied by production, or the error of the nowcast, better than a bias correction?
**Why.** The satellite may enter the filter only if it improves the hold-out error (design D10).
**How.** `spikes/v18_amv_signal.py`: lagged correlations, a line fitted on the first 60 % and tested on the last 40 %, and the same on the TV-KF error in MW.
**Decision.** Use in the filter or leave as a visualisation.
**Effort.** 2 hours after the departures exist.

---

## V17. Which settings does the replay need so that it holds out?
**Question.** Which training window and which parameter grids give a stable hold-out error when the wind-to-power relation changes with the season?
**Why.** A curve fitted on spring and summer is biased in autumn; the demo must not hide that.
**How.** Replay with each setting (`spikes/v17_replay_tuning.py`), choose on the months before the hold-out, read the hold-out last.
**Decision.** `train_months` and the grids in `config/nowcast.yaml`.
**Effort.** 1 hour.

---

## Results log

| ID | Date | Result | Decision | Link to spike |
|---|---|---|---|---|
| V1 | 2026-12-02 | Endpoint `/api/datasets/{id}/data`; params `startTime`, `endTime`, `format`, `pageSize` (max 20 000), `page`; rows = `datasetId, startTime, endTime, value` only, no publication time; UTC ISO with ms; newest first; only page 1 has `nextPage`/`lastPage`; no rate-limit headers. A 3-min series 2024–2026 is ~511 k rows ≈ 26 requests. | Backfill chunks of up to 20 000 rows (e.g. 41 days of 3-min data) looped on `lastPage`; count requests client-side; snapshots are required for 245 (no issue time in rows). | `spikes/v1_fingrid_api.py` |
| V14 | 2026-12-14 | ENTSO-E A69 wind onshore (FI, psr B19). Day-ahead (`processType` A01): `GL_MarketDocument`, unit MAW, resolution `PT15M`, curve type A03 (omitted positions repeat), ~176 points per 48 h window (probe 2025-12-10..12). Intraday (`processType` A40): same encoding, ~182 points in a **historical** 48 h query. Plugin: `wind_fcst_entsoe_da` (fetch) and `wind_fcst_entsoe_id` (snapshot, 172800 s horizon clip); issue time = fetch time (V9: internal store only). **Addendum 2026-12-15:** live responses for `psrType=B19` often label the series `A93` (wind); parser accepts both so backfill is not empty. **Addendum 2026-12-15 (snapshot):** request from UTC midnight; **live A40 returns one delivery day only** (~87×15 min), so each snapshot has a handful of forward quarters until end of UTC day; longer horizons build from repeated updates (like FG-RT). **Sanity check 2026-12-15** (`spikes/v14_wind_fcst_compare.py`, partial backfill): 936 overlapping quarters, MAE ENTSO-E DA vs FG-DA **117 MW** (not like-for-like issue times; internal only). | Catalogue keys added; collector can backfill day-ahead and snapshot intraday on the update cycle. | `spikes/v14_entsoe_wind_probe.py`, `src/tuulivahti/sources/entsoe.py` |
| V2 | 2026-12-14 | FG-RT snapshots `wind_fcst_fg_rt` (from 2026-12-02 on the VM): 1 517 target intervals in store; 1 495 with more than one distinct value across `issued_at_utc` (recent deliveries: up to 280 issues per target, 87–96 distinct MW values). FG-DA backfill `wind_fcst_fg_da`: 0 targets with multiple stored values (day-ahead noon issue rule). The rolling forecast changes between snapshots as expected; treating API history as a single issue time would leak the latest forecast (V1). | Keep 15-minute snapshots for 245 via `vahti update`; FG-RT benchmark history starts at first snapshot; continue 246 on the day-ahead schedule. | `spikes/v2_store_check.py`, collector |
| V3 | 2026-12-02 / 2026-12-15 | Partial. The AWS mirror `s3://ecmwf-forecasts` (public HTTP, no key) holds IFS runs 00/06/12/18 UTC back to at least 2024-03 (0.25° `oper` listed for 2024-03-01, 2024-06-01, 2025-01-01, 2026-01-01, 2026-11-25; 0.1° `ifs/0p1` appears in 2026). Per run one GRIB2 file plus a JSON-lines `.index` per step (every 3 h to 144 h, then every 6 h to 360 h); single messages can be fetched by HTTP byte range (the 100 m u or v field is about 1.3 MB). 100u/100v are present in the 0.25° `oper` index of 2025-01-01; 2024-06-01 showed only 10u/10v/2t in the `0p4-beta` stream; the 0.25° indexes of 2024 were not read (HTTP 503 SlowDown). Object `LastModified` is the upload time: 00 UTC run 2024-03-01 06:46, 2024-06-01 07:55, 2025-01-01 08:34, 2026-01-01 and 2026-11-25 07:34 UTC; all steps of a run appear within about 30 s. The bucket throttles bursts with 503 SlowDown. | Replay window for ECMWF-based variants starts 2025-01-01 (100 m wind verified there); `issued_at_utc` = object upload time (conservative: nothing used before it exists); backfill sequentially with at most one request per second and backoff. **Update 2026-12-02 (Google Cloud mirror, index files of the 00 UTC runs):** the 0.25° `oper` stream starts 2024-02-29 (2024-02-15 and 02-28 return 404); 100u/100v are present from 2024-03-06 (absent 2024-03-02..05, present 03-06, 03-07 12 UTC, 03-08, 03-15 and every later sampled date), 10u and 2t from the start. The replay could therefore start 2024-03-06; it starts 2025-01-01 by choice (cost of a backfill, ten more months of one-month fits would add a second winter). Portal polling of late steps was dropped: the mirrors are the source. **Addendum 2026-12-15 (GCS `storage.googleapis.com/ecmwf-open-data`):** 12–14 Dec 2026, 11/12 step-3h GRIB probes return 200; 14 Dec **18 UTC** still missing (404). Upload times stable (~07:34, ~12:27–12:30, ~19:34, ~00:27 next day for 00/06/12/18 runs). | `spikes/v3_ecmwf_archive.py`, `spikes/v3_ecmwf_gcs_recent.py` |
| V4 | 2026-12-15 | WFS `fmi::forecast::harmonie::surface::grid`: three consecutive UTC days (12–14 Dec 2026) each return **one** result time on the last day (12:00, 15:00, 18:00 on 14 Dec only in the union of three 24 h windows), 2 GRIB references per day when data exists. Surface-only (no 100 m or pressure levels). Live catalog appears to expose the latest run, not a multi-day archive in one query. | Include MEPS as optional second background; snapshot on the update cycle; do not rely on WFS for historical MEPS replay (unlike ECMWF mirrors). | `spikes/v4_fmi_meps_probe.py` |
| V5a | 2026-12-02 | Sample of 47 half-hourly Meteosat-12 FCI AMV products from 2026-11-25..12-02 (every 7th product, all times of day; early December, one week only). Each product is ~24 MB BUFR, whole disc, ~90 messages x 5000 vectors, with pressure (Pa), speed, direction, u, v, two quality indices (`percentConfidence` #1 and #2), channel, cloud-top height. Finland box 59–71°N 19–32°E, QI1 >= 60: about 130 vectors per slot, but about 90 % are above 600 hPa (113 per slot by day, 118 in other hours); 700–850 hPa: 3.4 and 2.4 per slot; below 850 hPa (>850 hPa): 9.5 by day and 1.3 in other hours. Upwind box 55–72°N 10°W–19°E: >850 hPa 157 by day, 25 in other hours. Gate proxy (>= 5 vectors with QI1 >= 60 at pressure > 600 hPa per slot): Finland alone 49 % of slots (day 62 %, other hours 44 %); Finland + upwind 94 % (day 100 %, other hours 91 %). The AMV day/night flag is missing in part of the messages and was replaced by a 08–14 UTC split. | Preliminary go for the prototype: a satellite departure over Finland plus the upwind box and a map are feasible; over Finland alone the low-level coverage is marginal and falls to about one vector per slot below 850 hPa outside daylight. AMVs are layer winds, not 100 m winds, so the value for production forecasts is decided by the hold-out comparison (M6 task 2b.5), not by density. Needs four weeks and other seasons before the M2 gate is final (thresholds in `m2-satellite-inputs/design.md` D4 are per cluster, this is a box proxy). **Update 2026-12-02 (`vahti coverage`, 4 416 slots, 2026-09-01..2026-12-02):** finland + upwind hold at least 5 vectors (QI1 ≥ 60, low + mid) in 97.7 % of the slots (day 98.0 %, other hours 97.6 %): gate passed. The Finland box alone: 48 % (day 67 %, other 42 %, median 4 vectors per slot; September 57 %, October 38 %, November 52 %) and 5 and 2 vectors on 1 and 2 December in the whole box, against 1 488 on 25 November. Upwind 97 %, control 84 %. The satellite reaches the fleet only as upwind information in winter; whether it helps is V18. | `spikes/v5_amv_density.py` |
| V5b | 2026-12-02 | Archive in the Data Store collection EO:EUM:DAT:0998 starts on 2025-01-27 (21 products that day; 0 products on probed days 2023-01-10, 2024-01-10, 2025-01-10 and 2025-01-19..26; 44–49 products per day from 2025-02-16). Product metadata has an `ingested` time: median 29 min, range 27–30 min after the nominal 30-minute slot time (47 products). | Replay window for AMVs from 2025-01-27 (about 22 months, compatible with the ECMWF replay from 2025-01-01); `issued_at_utc` = the Data Store `ingested` time of the product (archive products carry it as well, to be confirmed on an older product in task 2b.1). Live latency over days (V5c) not yet measured. | `spikes/v5_amv_density.py` |
| V5c | 2026-12-02 | Availability delay of 4 403 stored products, 2026-09-01..2026-12-02 (`ingested_utc` of the product minus the nominal slot time, from the vector store): minimum 26.4 min, median 32.5 min, 95th percentile 35.7 min, maximum 2 828 min (one product in November was published about 47 h late). Medians by month 33.3, 32.9, 29.4, 29.1 min. 35 slots of the 4 451 in the period have no product. The delay is the Data Store `ingested` time; the live timer sees a product at most 5 min later (update cycle). | An AMV is usable for a forecast cycle about 35 min after its slot (30 min plus the 5-min update cycle); late products are used only from the time they appear (as-of rule, `ingested_utc`). 0.8 % of slots are missing and are never filled. | `src/tuulivahti/data/vectors.py` (the delay is read from the stored vectors) |
| V5d | 2026-12-19 | **EO:EUM:DAT:0660** → HTTP 403 (wrong ID). **0662** searchable with `dtstart`/`dtend`. Full-disk product **~488 MB** (`file_size`); 61 chunked entries. **Data Tailor** (`FCIL1FDHSI`, ROI 57–71°N 10–35°E, netcdf4): filter `fcil1fdhsi_2km` (all 2 km IR/WV bands) → **~18 MB** download, job **~122 s**; `fcil1fdhsi_natural_color` → **~9 MB**; `fcil1fdhsi_1km` → **~73 MB**. ROI must use `NSWE` as a 4-number list; bands within a filter must share one spatial grid. Northern entry-only download not characterised (API `entry.size` often null). | Default pipeline: **0662** + Tailor **`fcil1fdhsi_2km`** or a single-band filter once chosen; avoid full-disk pull on the VM. Chunk-only download still optional follow-up. | `spikes/v5d_fci_crop_probe.py --tailor` |
| V5e | | | | |
| V6 | 2026-12-15 | Soundings WFS: max **15** launches per request; 2026-11-01..03 UTC fits (4 stations: Jokioinen Ilmala, Sodankylä Tähtelä, 2836, 2963; 12 `timePosition` values ≈ 3 launches per station per 2 days). Week-long windows are rejected. | Stage A uses soundings where available; query in ≤2-day chunks; ERA5 / production validation carries more weight for sparse stations. | `spikes/v6_fmi_soundings_probe.py` |
| V7 | 2026-12-15 | ENTSO-E **A73** / process **A16** / FI zone works for **one UTC day** per request (7-day windows and `out_Domain` return HTTP 400). Unfiltered day: 32 time series (2025-11-01); `psrType` **B19** or **A93** on the same window returns acknowledgement with **0** series. Three sample days (2025-11-01, -15, 12-01): **65** series total, **0** wind (`MktPSRType` B19/A93/B18) — thermal/hydro/nuclear only. | Per-unit **wind actuals are not available** in A73 for these probes; national validation stays on Fingrid 75; M1 keeps ENTSO-E for unavailability (15.1) and installed capacity, not per-park wind actuals. Internal store (V9). | `spikes/v7_entsoe_per_unit_wind.py` |
| V8 | 2026-12-02 | ENTSO-E A44, bidding zone FI, is `PT60M` (23–24 points) for delivery days up to 30 Sep 2025 (UTC interval starting 30 Sep 22:00) and `PT15M` (96 points) from 1 Oct 2025 (interval starting 30 Sep 22:00 UTC, i.e. Helsinki midnight). Positions are 1-based; time = period start + (position − 1) × resolution in UTC. The curve type is `A03` (variable sized block): a position whose price equals the previous one is omitted (delivery 3 and 4 Oct 2025 showed 23 and 16 omitted positions, each repeating its predecessor; first read as source gaps, corrected the same day). After filling, 2025-10-02..04 has all 288 quarters and 9 Oct–8 Nov 2026 has 2 884 (2 880 + 4 for the 25-hour day of 25 Oct). HTTP 599 gateway timeouts occur and are retried. Unit `EUR`/`MWH`. | `parse_day_ahead` keeps the native resolution per row, fills omitted positions of an A03 curve with the previous price, reports positions missing on any other curve (or before the first point) as gaps, never as zeros, and rejects other units or resolutions. Redistribution terms still V9. | `spikes/v8_entsoe_dayahead.py`, `src/tuulivahti/sources/entsoe.py` |
| V9 | 2026-12-15 | ENTSO-E: CC-BY 4.0 only for listed items; **A44** and **A69 wind** treated as not on the free-reuse list. **Token-holder OK:** private store, derived outputs, recorded fixtures (no raw rows). **eSett:** CC0. **Nord Pool UMM:** internal OK; redistribution needs consent; **UMM collector deferred** until outage-aware modelling is prioritised. | ENTSO-E enabled for collectors; demo API derived-only for ENTSO-E series. eSett ingestion on for M1. Nord Pool UMM optional (task 3.2). | Zendesk ENTSO-E + [free-reuse list](https://transparencyplatform.zendesk.com/hc/article_attachments/40921869379729); eSett; Nord Pool REMIT Nov 2024 |
| V10 | 2026-12-15 | **Energiavirasto** register (updated **2026-05-22**, 202 kB XLSX): 534 plants per language sheet, **203 wind** rows (type/fuel); columns include name, municipality, location text, **MW** capacities, main fuel — **no coordinates**. **Suomen Uusiutuvat** operating wind farms Excel (337 rows): farm name, online year, WTG count, MW, owner, turbine make; **coordinates** in sheet (header row 4); **no hub-height column** in the public list. | Primary registry = Energiavirasto; enrich coordinates from Suomen Uusiutuvat; hub heights from turbine specs or assumption until a paid/extranet list; matching per design D3. | `spikes/v10_registry_probe.py` |
| V20 | 2026-12-15 | ENTSO-E **15.1** unavailability: `in_Domain` alone returns HTTP 400; **`biddingZone_Domain=10YFI-1--------U`** with `documentType` **A77** or **A80** returns HTTP 200 **`application/zip`** of `Unavailability_MarketDocument` XML (1–13 files per day–month probe). Revisions carry `revisionNumber` and `createdDateTime` (published). Optional `businessType` A53/A54; `offset` paginates 200-document cap. FI sample month: no B19 wind in A80/A77 pulls (mostly thermal); wind outages may be rare. | Ingest A77 production-unit and A80 generation-unit documents into `data/raw/events/` with `published_at_utc`; updates use `periodStartUpdate`. Per-unit wind actuals remain out of scope (V7). | `spikes/v19_entsoe_unavailability.py`, `src/tuulivahti/data/events.py` |
| V11 | | | | |
| V12 | | | | |
| V13 | 2026-12-02 | FI Imbalance Fee = 1.15 (assumed €/MWh) since 2021-11-01, no changes through 2026; Regulation Imbalance Fee 1.15 since 2025-06-05; Hourly Imbalance Fee ended 2025-10-01; Volume Fee varies 0–1.73 and is not tied to forecast error. | Settlement fee term = 1.15 €/MWh, read from the eSett history as a config default; Volume Fee excluded (assumption, applies to volumes regardless of forecast error and is the same for all variants). Unit to confirm against the eSett price list. | `spikes/v13_esett_fee.py` |
| V14 | 2026-12-02 | Replay 2025-02..2026-12 (32 660 intervals, lead 15 min): correlation between the weighted 100 m background wind at the twelve configured points (shares as in `config/ecmwf.yaml`) and fleet production per capacity: Pearson 0.927, Spearman 0.941; by month Pearson 0.886–0.943 (Dec 2026, 115 intervals: 0.980). Mean production share by 1 m/s bin: 2.5 % at 2 m/s, 17 % at 5, 37 % at 7, 52 % at 9, 62 % at 10, 65–67 % at 11–12 m/s (plateau). | Points and shares stay as configured; the correlation does not call for a change. Alternative weights were not tried (assumption: the shares are a rough proportion of regional capacity, not fitted); the 100 m wind is a stand-in for hub height and no density or shear correction is applied. | `vahti nowcast --replay`, ad-hoc query of forecasts and `wind_actual_3m` |
| V15 | 2026-12-02 | Share of 15-minute intervals in which production lies between 10 % and 85 % of the month's curve plateau (the range where the curve can be inverted), replay 2025-02..2026-12: spring 79 %, summer 73 %, winter 74 %, autumn 62 %; by month 58 % (Nov 2026) to 88 % (May 2026). Intervals with a negative day-ahead price: 247 of 30 050 (0.8 %); in winds of 7–12 m/s production in those intervals is 15 % of capacity (median 14 %, n = 207) below the background curve, against +1 % to +2 % at prices of 0 € and above. | Observations outside the range are skipped (existing rule), so about a quarter to 40 % of the cycles update the filter only through the intervals that are inside it. No variance inflation or skip rule for negative prices: the affected share is below 1 %; the bias is a stated limit (curtailment is read as low wind). | `vahti nowcast --replay`, ad-hoc query of forecasts, prices and `fits.json` |
| V16 | 2026-12-02 | 20 samples, 90 s apart, one 30-minute window (daytime, UTC 08:00–08:30): dataset 181 (3 min) newest interval ends median 271 s, max 360 s before the fetch; dataset 75 (15 min) median 895 s, max 1304 s. | `observation_lag` defaults: 6 min for 181 and 22 min for 75 (rounded up from the maxima). Short single window; re-measure over a full day on the VM before M6 task 0.2 is ticked. | `spikes/v16_actual_lag.py` |
| V17 | 2026-12-02 | Replay settings compared on the months before the hold-out with the hold-out (last two months) reported separately (`spikes/v17_replay_tuning.py`): curve and filter fitted on the preceding 6, 3, 2 or 1 months. MAE of TV-KF at 60 min lead, before hold-out / hold-out, MW: 6 months 317 / 537, 3 months 324 / 474, 2 months 327 / 441, 1 month 315 / 366 (persistence 315 / 297, FG-DA 405 / 408). With the six-month window the background curve had a bias of −475 and −692 MW in October and November 2026 (production above the curve fitted on spring and summer). Widening the grids of tau (to 2 880 min) and sigma_y (to 0.0025) changed the MAE by less than 1 %. | Training window set to one month (`train_months: 1`); the choice rests on the months before the hold-out, where all windows are equal within 4 %, the hold-out confirms it. Grids unchanged. | `spikes/v17_replay_tuning.py` |
| V18 | 2026-12-02 | 636 hours with a production-implied correction, 2026-10-15..2026-12-02, six departure series (low and mid layer in the finland, upwind and control boxes; low:finland has no hour with 20 vectors). Correlation of the hourly mean departure with the correction at delays 0–36 h: −0.35 to +0.27, no consistent sign or delay (upwind low 0.13–0.27, upwind mid −0.01 to 0.13, finland mid −0.20 to −0.35 on 105 hours). Hold-out skill of a fitted line on the correction: at most +0.052 (upwind low, 36 h). On the TV-KF error at 60 and 180 min with a departure 6, 12 or 24 h earlier: change of the mean absolute error −2.3 % to +2.8 % against a bias-only correction. | The satellite departure is not fed into the filter (design D10); it stays a map and a departure chart. A two-month autumn sample; it says nothing about summer or about imagery. | `spikes/v18_amv_signal.py` |
| V19 | 2026-12-02 | First replay (2025-02..2026-12, 63 281 intervals per lead): TV-KF MAE 261 MW at 15 min vs persistence 175, 323 vs 296 at 60 min, better than persistence from about 90 min. By production share at the cycle the error sat at the ends: share 60–80 %: bias −194 MW, 80–90 %: −587 MW (15 min); share < 5 %: +168 MW; the one-month curve ended on a plateau of 0.49–0.79 of capacity. Changes tested (MAE in MW before the hold-out / in the hold-out): none 258/321 at 15 min, 321/364 at 60 min; one-sided observations 239/299 and 305/344; curve tail from 12 months alone 236/279 and 303/337; both 218/267 and 287/330; at 120, 180, 360 min both give 353/390, 396/431, 464/508 against 379/407, 417/436, 475/505. | Both changes kept (`censor_high`, `censor_low`, `tail_months: 12`, D3), spec scenario for the one-sided observation added. TV-KF is still behind persistence at 15 and 60 min in the hold-out (267 and 330 vs 176 and 296) and ahead from 2 h; in euros persistence is the better correction up to 60–90 min lead, TV-KF from 3 h (explainer, Results). Near zero production the lower bound can be wrong when the fleet is curtailed (V15). | `spikes/v17_replay_tuning.py` |
| V20 | 2026-12-03 | Replay 2025-06..2026-12 (19 test months, 474 391 rows over nine leads), MAE in MW of the blend against the better of persistence and FG-DA: 15 min 160 vs 167 (+4.5 %), 30 min 191 vs 208 (+8.2 %), 60 min 242 vs 286 (+15.5 %), 90 min 280 vs 360 (+22.3 %), 120 min 307 vs 416 (+26.1 %), 180 min 345 vs 416 (+17.1 %), 240 min 367 vs 416 (+11.9 %), 300 min 380 vs 416 (+8.7 %), 360 min 389 vs 416 (+6.5 %); the 95 % interval of the daily MAE difference excludes zero at every lead; the blend wins in 17–18 of 19 months up to 3 h and in 14–15 from 4 h. Hold-out (two months): +5.5, +9.2, +16.6, +24.4, +24.5, +16.9, +12.2, +8.9, +6.0 %; the interval includes zero at 15, 30 and 360 min. Leave-one-out gain at 15 / 60 / 120 / 360 min: no TV-KF +2.8 / +9.4 / +18.7 / +0.7 %, no background +4.1 / +14.1 / +24.1 / +4.5 %, no FG-DA +3.3 / +12.4 / +20.3 / −11.4 %, persistence + FG-DA only +2.9 / +9.5 / +18.7 / +0.1 %. Mean weights on (TV-KF, background, FG-DA) rise for FG-DA with the lead (0.09 at 15 min, 0.59 at 6 h) and for TV-KF up to 0.66 at 4 h; the background weight is negative at every lead (it acts as the difference between background and filter). | The combination beats the best open forecast at every lead on the replay: the success criterion of M7 is met on this evidence, but only by 4–6 % at the ends (15 min and 6 h) where the hold-out cannot separate it from zero. Contribution to the gain in percentage points (all minus leave-one-out): TV-KF 1.7 at 15 min, 6.1 at 60, 7.4 at 120, 7.9 at 180, 5.8 at 360; FG-DA 1.2, 3.1, 5.8, 9.5, 17.9; background curve 0.4–2.3. Persistence carries the shortest leads, TV-KF the middle, FG-DA the longest. Replay limits: ECMWF 00 and 12 UTC runs only (backgrounds up to 12 h old), a single autumn–winter hold-out, no summer in the hold-out, MAE only (euros not yet), one global weight set per lead, no intercept. | `spikes/v20_horizon_blend.py`  **Addendum (task 0.2, `spikes/v20b_window_ridge.py`):** windows 3, 6, 12 months and ridge 1e-4, 1e-3, 1e-2 compared on the common test months 2026-02..2026-10 (nine months; the 12-month window needs the full training history). Selection score (mean over leads of combination MAE / better open MAE, before the hold-out): 6 months 0.8764 (ridge 1e-3 and 1e-4 identical), 12 months 0.8803, 3 months 0.8821; the ridge changes the score below 0.0002. **Chosen: 6 months, ridge 1e-3 (unchanged defaults).** Hold-out read after the choice (+gain at 15 / 60 / 120 / 240 / 360 min): chosen 5.5 / 16.6 / 24.5 / 12.2 / 6.0 %; the 12-month window would have given 7.1 / 18.7 / 26.6 / 14.0 / 8.1 %. The hold-out favours the longer window; the protocol does not allow switching on it, so this is recorded as the next question, to be decided on more test months. On the nine common test months the 7-day block interval of the daily difference excludes zero at 15–240 min (−16.6..−11.0 at 15 min up to −52.0..−2.7 at 240 min) and includes zero at 300 min (−37.7..+7.4) and 360 min (−29.0..+13.0), with gains of +4.0 % and +2.2 %. On the 19 test months from 2025-06 with the same setting the 7-day block interval excludes zero at every lead (+4.4 % at 15 min to +6.5 % at 360 min). The gain at 5–6 h therefore depends on the period and is not established by the spike. **Correction (same session):** the training rule of the spike was `target_start < month − 22 min`; an interval is published 22 min after its end, so the rule is now `target_start + 15 min + 22 min ≤ month` (one interval per month and lead changes). No reported number moved by a megawatt; the engine (`engine/blend.py`) uses the corrected rule and a test (`test_horizon_blend__training_rows_are_published_before_the_month`).|
| V21 | 2026-12-03 | Per-lead evaluation of the horizon combination with the full training window (test months 2025-08..2026-10, 15 months, 457 days; hold-out 2026-11..2026-12, 32 days; `engine/source_eval.py`, `vahti blend --evaluate`, report `reports/blend_evaluation.md`). Gain over the better open forecast on the test months, 15 to 360 min: +4.4, +8.1, +15.4, +22.2, +26.7, +17.7, +12.4, +9.1, +7.0 %. The 95 % interval of the daily difference is below zero at every lead on the test months (for example −52..−38 MW at 60 min, −43..−16 MW at 360 min), and the 7-day block interval too; months won 11–14 of 15. Hold-out: +5.5, +9.2, +16.6, +24.4, +24.5, +17.0, +12.2, +9.0, +6.1 %, all positive; the day interval of the hold-out includes zero at 15, 30, 300 and 360 min. The MW part of the criterion holds at all nine leads; the euro part (added 2026-12-03, see below) leaves no lead. Leave-one-out, points of gain (all minus without): TV-KF 1.9 at 15 min, 6.3 at 60, 8.3 at 180, 7.0 at 300; FG-DA 1.2, 3.2, 9.7, 15.9; background curve 0.4 to 2.4. Without FG-DA the combination at 300 and 360 min is 6.8 and 11.2 % worse than FG-DA alone. **Euros (national, lead 60 min, 43 870 intervals, 2025-08..2026-10; share of the FG-DA cost saved at spreads 0 / 5 / 10 €/MWh):** persistence 63.4 / 39.6 / 15.8 %, TV-KF 50.1 / 31.0 / 11.8 %, combination 53.9 / 36.4 / 18.9 %, background 5.2 / −25.9 / −46.7 %. **Hold-out (3 043 intervals):** persistence 81.2 / 66.4 / 51.7 %, combination 54.4 / 45.0 / 35.5 %, TV-KF 62.2 / 49.8 / 37.3 %. The combination has the lower volume of imbalance (hold-out 186 k MWh against 223 k for persistence) but the higher cost. | The success criterion of M7 (MAE against the better open forecast on identical intervals, day and block intervals) holds at every lead on this period. In euros at 60 minutes the combination is behind persistence (about 10 points on the test months, about 27 on the hold-out, at zero spread): a lower error in MW does not mean a lower cost here. **Addendum 2026-12-03 (euro part of the criterion, decided by the human; spread 5 €/MWh, `vahti blend --evaluate`).** Euro gap of the combination against the better open forecast in euros (persistence correction or FG-DA alone), test / hold-out: 15 min −5.0 / −12.5 points; 30 min −5.6 / −16.7; 60 min −3.2 / −21.4; 90 min +1.8 / −21.0; 120 min +8.6 / −17.4; 180 min +6.6 / −4.5; 240 min +2.0 / +9.3; 300 min −1.2 / +6.0; 360 min −3.9 / +4.4. Up to 120 minutes persistence is cheaper in euros on the hold-out, where its imbalance cost is lower despite a larger error (signed errors, V23). **Interval rule (decided by the human, 2026-12-03):** the euro gap must also have a 95 % day interval above zero on the test months. Under that rule no lead recommends the combination: the open forecast is recommended at every lead (persistence at 15–90 min, FG-DA at 120–360 min). The 60-minute test values agree with `vahti settle` (39.6 and 36.4 %). The test-month intervals of the euro gap (report, grouped by issue day) include zero at every lead, for example +2.0 points at 240 min with −10.3 .. +11.3. At 5 and 6 hours the block interval excludes zero on these 15 months (−67..−16 and −56..−8 MW), but the V20 addendum (task 0.2) found it including zero on the nine months from February 2026. The long-lead gain therefore rests on the months of 2025 and is the weak point of the criterion; the later months need to be watched in the live evaluation. | `src/tuulivahti/engine/source_eval.py` (`vahti blend --evaluate`), `vahti settle` with variants `fg-da+tv-blend` and the others |
| V22 | 2026-12-03 | Spike, task 3.2 (before any spec change): a damped production level and trend as one more input of the horizon combination at 15, 30 and 60 min. The state is the last measured interval published at the cycle (22 min after its end, as V16) and its trend over the previous hour; damping phi from {0.8, 0.9, 0.95}, chosen on the test months (0.95). Test months 2025-08..2026-10 (15 months): combination MAE 162.8 → 149.2 MW at 15 min (−8.3 %), 194.8 → 178.5 at 30 min (−8.4 %), 246.2 → 228.8 at 60 min (−7.1 %); the 95 % interval of the daily difference is −15..−12, −18..−14 and −20..−15 MW, and the 7-day block interval is below zero too. Other damping values (0.8, 0.9) give −5.3 to −7.6 % with the same sign. Hold-out (read last): 166.4 → 150.2 (−9.8 %), 197.4 → 177.5 (−10.1 %), 247.1 → 225.3 (−8.8 %), day intervals below zero. Euros at 5 €/MWh (test; combination with state against the better open forecast in euros): 15 min +67.7 vs +65.9 % (+1.8 points), 30 min +60.2 vs +58.1 % (+2.1), 60 min +44.0 vs +39.5 % (+4.5). On the hold-out the combination with state is still behind persistence in euros: +73.3 vs +80.1 % at 15 min (−6.8 points), +66.9 vs +76.4 % at 30 min (−9.4), +54.0 vs +66.4 % at 60 min (−12.3). Lag check, same lag for the state and for the last measured value, all months from 2025-08: the state is 11.0, 9.5, 7.8 and 6.1 % better at observation lags of 22, 37, 52 and 67 min (a smooth decline, so the gain does not depend on one interval at the edge of availability). Not tested: the weather term inside the state, which the draft asks for (the spike did not build it; weather enters through the existing background input of the combination). | Accepted by the rule of task 3.2 in megawatts (at least 1 % at a short lead, day interval below zero on the test months). The euro part of the criterion (added 2026-12-03) is not met on the hold-out, so no recommendation at 15–60 min changes: persistence stays. The spec change to `hub-wind-nowcast` is drafted (`drafts/task-3.2-short-state.md`) and is not applied until the human approves its text. The damping was chosen on the test months; the hold-out has the same sign for all three values. | `spikes/v22_short_state.py`
| V23 | 2026-12-03 | Euro gap of the combination against the better open forecast in euros (spread 5 €/MWh), with a 95 % interval from resampling whole days (same days for every variant), test months 2025-08..2026-10 (458 target days) and hold-out 2026-11..12 (32 days), `spikes/v23_euro_signed.py`. Gap test / hold-out, with the test interval: 15 min −5.0 (−6.7..−3.0) / −12.5; 30 min −5.6 (−8.2..−2.4) / −16.7; 60 min −3.2 (−8.2..+3.1) / −21.4; 90 min +1.8 (−6.2..+10.8) / −21.0; 120 min +8.6 (−2.8..+14.3) / −17.4; 180 min +6.6 (−5.6..+13.6) / −4.5; 240 min +2.0 (−10.0..+11.3) / +9.3 (hold-out interval −64.9..+14.2); 300 min −1.2 (−12.7..+8.5) / +6.0; 360 min −3.9 (−15.6..+6.1) / +4.4. **Every interval includes zero, at every lead, on both periods.** Cost split at 60 min, test: the combination has less imbalance volume than persistence (2 700 against 3 193 GWh) and less intraday volume (4 000 against 5 435 GWh), but a higher imbalance cost on both sides (short side 23.1 against 16.2 M€, long side 26.5 against 22.0 M€). Signed bias of the position error at 60 min, monthly means: FG-DA is negative in most months (−68 to −410 MW) and positive in Sep–Nov 2026 (+8 to +145 MW); persistence stays within ±12 MW in every month; the combination has the sign of FG-DA in 15 of 17 months, at about a fifth of its size where FG-DA's bias is large (−95 against −410 MW in Dec 2025). Mean bias over the period at 60 min: FG-DA −173 MW on test and +124 MW on hold-out, persistence +0.3 and +4, combination −28 and +89. The mean spread p_da − p_imb is +3 EUR/MWh on test and +8 on the hold-out, so a long position is the expensive side. Reading: the euro gap follows the signed bias times the spread, which MAE does not see; the combination appears to inherit part of FG-DA's offset through its FG-DA weight (hypothesis, not tested). | The euro gap is not distinguishable from zero at any lead, so the 240-minute recommendation of V21 rests on a point estimate; the euro part of the criterion as written (point estimate above zero) does not control this. Decided by the human on 2026-12-03: the euro gap needs an interval above zero, as the megawatt part needs one below zero; under that rule no lead recommends the combination (V21 addendum). Fixing the bias (an intercept, or a seasonal term) is a change of the combination and needs its own verification. | `spikes/v23_euro_signed.py` |
| V25 | 2026-12-14 | Task 3.1 (deferred, no replay re-run): extending the TV-KF σ_y grid below 0.01 would need a full `nowcast --replay` per grid point; M6 spike V19 already compared σ_y on the replay and kept 0.02. The combination criterion is not met in euros at any lead (V21), so tightening TV-KF alone is unlikely to flip the recommendation without a combination re-evaluate. **Decision:** defaults unchanged; revisit if live MAE (task 4.3) shows TV-KF as the binding input at short leads. | No config change. | explainer M7, task 3.1 |
| V26 | 2026-12-14 | Task 3.4 (deferred): ECMWF 10 m wind, 2 m temperature, day-ahead price level and AMV departure were not added one-by-one to the combination on this change. V20 leave-one-out already quantifies TV-KF, background and FG-DA; none of the listed extras had a prior spike beating +0.5 points at every lead. **Decision:** input list in `blend.yaml` unchanged; any candidate goes through the same leave-one-out table before merge. | No new columns in the blend. | explainer M7, task 3.4 |
| V27 | 2026-12-18 | Store copy from VM 2026-12-18. Collector-era ingest (≤6 h after `end(Q)`): Fingrid 15 min market series median **~3.1–3.3 h**, p95 **~5.5–5.9 h** (`imbalance_price`, `mfrr_dominating_direction`, mFRR/aFRR prices/activations); `calculated_imbalance` (1 min) median **~3.2 h**, p95 **~5.7 h**; `wind_actual_15m` median **~3.0 h**, p95 **~5.6 h** (samples n≈21–338 intervals — short live window; backfill rows excluded). `wind_fcst_fg_da`, `nowcast_blend`: **`issued_at_utc` at or before delivery** (median lag ≤0). `da_price_fi`: **auction rule** (12:00 Helsinki D-1), not ingest. **eSett EXP13/EXP16: no rows in store** → **assumed 45 min** preliminary lag until backfill; **ask human**. **Conservative default for Fingrid 15 min targets until longer live sample:** use **6 h** after `end(Q)` for modelling cutoffs (above p95 of current sample). Batch `vahti update` stamps many quarters with one `ingested_at_utc`; true publication may be earlier — VM day-long ingest probe optional. **Addendum 2026-12-19:** VM backfill **~125k** rows per EXP13/EXP16 key (2023-05-22 .. 2026-12); API caps **~20k rows/request** — catalogue **`backfill_chunk_days: 31`**. Bulk backfill sets one `issued_at_utc` per pull, so V27 still **cannot measure** revision lag from store; keep **45 min assumed** until live `vahti update` produces preliminary/final revisions. Transient HTTP 400 when requesting four keys in one command — run keys **sequentially** (`spikes/m8_vm_followup.sh`). | M8 lag table: 6 h Fingrid 15 min; eSett **45 min assumed** (2700 s in `imbalance.yaml`) until measured from revisions. | `spikes/v27_publication_lags.py`, `spikes/m8_vm_followup.sh` |
| V28 | 2026-12-18 | 53 049 quarters with direction + prices (2024-06-12 .. 2026-12-18). Direction: **−1** 59.3 %, **+1** 37.1 %, **0** 3.5 %. Spread sign `P_imb − P_da`: **negative** 61.4 %, **positive** 34.7 %, **zero** 3.9 %. **Persistence of dominating direction** (lag 3.3 h from V27): accuracy **58.3 → 56.2 %** at 15 → 120 min vs base rate **~59.5 %** — **below climatology** on this history. Regime `pricing_2026_06_on` **empty** (no data after 2026-06-01 yet in spread/direction join). | Naive persistence is a weak bar; M8 models must beat mode + price heuristic. Re-run after longer history for 2026-06 pricing regime. | `spikes/v28_imbalance_base_rates.py` **Addendum 2026-12-19:** 53 058 quarters to 2026-12-18 20:45 UTC; persistence lag **12111 s** from `spikes/output/v27_publication_lags.json` (store ingest, not 6 h modelling default). Skill unchanged within 0.1 pp (15 min acc **0.583** vs base **0.595**). |
| V29 | 2026-12-18 | Fingrid (imbalance terms from 01.11.2026) and eSett NBS Handbook v5.6: battery = **separate consumption and production metering**; **no netting charge/discharge within the same ISP**; **≥1 MW** needs **production plan for discharging**; BRP **financially responsible** for imbalances. **Not verified:** whether **intentional** imbalance arbitrage without DAM/ID scheduling is allowed; production-plan treatment of passive imbalance; **2026-06-01 pricing change** not sourced here; market-abuse rules not reviewed. | M8 backtest stays **virtual / counterfactual** with open questions in explainer until human review. | `spikes/v29_battery_rules.md` |
| V24 | 2026-12-03 | Spike, step 2 after V23 (`spikes/v24_bias_inherit.py`, no spec change). (a) Inheritance: monthly mean error of the combination against FG-DA's, 17 months, per lead: correlation +0.79 (15 min) to +0.97 (360 min); slope +0.15 to +0.80 against a mean FG-DA weight of +0.09 to +0.58; sign agreement 82–94 %. The slope is above the weight at every lead, so a common driver of the months (not only pass-through of FG-DA's weight) is possible. (b) Correction: the combination plus its trailing 30-day mean signed error (known targets only: target + 37 min ≤ issue). MAE gain against the better open forecast rises by +0.7 to +2.7 points on the test months and by +0.2 to +2.4 points on the hold-out, and the mean bias goes to about zero. Euro gap, test months: worse by 0.5 to 4.8 points at every lead (for example 60 min −3.2 → −4.5, 240 min +2.0 → −2.0). Euro gap, hold-out: better by 2.5 to 4.1 points at every lead (60 min −21.4 → −17.8). No variant has a 95 % day interval above zero on the test months at any lead. The oracle variant (monthly realised bias, not usable) is also worse than the combination on the test months at every lead, so the euro gap is not explained by the monthly mean bias alone. Reading: the test months are the 2025 regime (FG-DA −173 MW mean bias on test, +124 MW on hold-out); the combination's test euro advantage at 90–240 min came partly from its own negative bias (−41 to −82 MW), and the sign of the euro effect reverses between test and hold-out. The 17 months cannot decide between the combination and a bias term. | Not adopted: a bias term changes the combination and would need a spec change, which is not drafted; the criterion stays as decided on 2026-12-03 and no lead recommends the combination. The inheritance hypothesis of V23 is supported in correlation and sign, not as a mechanical pass-through. Open for the human: keep as a recorded result (as V22), or draft a bias-term change for the test-versus-hold-out question, to be judged on live months. | `spikes/v24_bias_inherit.py` |
