# Proposal: M6 — Demo prototype: hub-height wind, Kalman correction, euros, API and UI

## Why

The full pipeline (satellite winds, analysis cycle, benchmark against live Fingrid snapshots) needs months of live data. A working end-to-end prototype is needed within weeks that shows the whole chain on data that exists today: which wind data are available, how a Kalman filter turns a weather-model wind at turbine height into a forecast that follows the real fleet, how that compares with measured production, and what the difference is worth in balancing euros. It runs locally on the maintainer's laptop as a web page and an API, with no authentication and no public exposure; the data are collected by the always-on VM and pulled to the laptop. Satellite winds are part of the prototype from the start (see below).

## What Changes

- ECMWF open-data plugin: IFS 0.25° 100 m wind (and 10 m wind, 2 m temperature) from a public mirror (Google Cloud by default, AWS selectable); live four runs a day, archive replay from 2025-01-01; each run dated by its object upload time.
- Fleet wind model: a configured set of capacity-weighted points, a fleet power curve fitted on Fingrid actual production, and the wind implied by actual production ("effective wind").
- Kalman nowcast `TV-KF`: a one-state filter on the difference between effective wind and the ECMWF background, decaying with time constant τ (the propagation step of `docs/engine.md` section 4, fed by production instead of satellite vectors); forecasts P10/P50/P90 from 15 minutes to 6 hours every 15 minutes, stored with `issued_at_utc`.
- Replay backtest 2025-01-01 → now with rolling refits, labelled as replay, plus a live cycle on the collector VM.
- Settlement variant `fg-da+tv-kf` on the stored forecasts (needs the ENTSO-E day-ahead price, M0 section 4).
- Satellite winds: Meteosat-12 FCI atmospheric motion vectors (AMV) ingested live and from the archive (the M2 ingestion subset), compared with ECMWF winds at the same pressure level, summarised as a "satellite departure" over Finland and the upwind box, shown on the wind chain page and offered to the filter as a second observation when the coverage gate passes and the hold-out error improves.
- Read-only HTTP API and a web UI served locally on 127.0.0.1: data availability and monitoring, the wind chain with satellite vectors, forecast versus actual, savings, method page. No authentication, no rate limit, no TLS; exposing the service beyond the laptop is a separate decision.

## Capabilities

New:
- `ecmwf-open-data`
- `hub-wind-nowcast`
- `satellite-winds`
- `demo-api`
- `demo-ui`

Reduced scope of M2: only the AMV ingestion and coverage statistics are implemented here.

Modified (ADDED requirements):
- `settlement` — variants from stored nowcasts.

## Impact

- Reuses M0 (store, as-of guard, Fingrid plugin, settlement). Replaces nothing in M1–M5; implements, in reduced form, M1 section 1 (ECMWF), part of M3 section 3 (propagation step) and part of M4 (a nowcast baseline).
- New dependencies (to be added to `docs/dependencies.md` when used): FastAPI, uvicorn, an ECMWF GRIB decoder (eccodes), a small charting library for the UI (vendored, MIT).
- The VM keeps collecting (now also ECMWF runs and AMVs); the API, UI and nowcast cycle run locally on data pulled from the VM. No new ports on the VM.

## Verification items

V3 (ECMWF mirror, partly checked), V5a/V5b/V5c (AMV density, archive depth and latency, the gate), V8 (day-ahead 15-minute switch), V14 (100 m wind and fixed points), V15 (inverting production to wind), V16 (publication lag of actual production). V9 (ENTSO-E terms) decides whether ENTSO-E series may be served raw.

## Out of scope

Own optical flow, FCI image crops and the 10-minute analysis cycle (M2 imagery part, M3); the wind-park registry and clusters (M1); sounding-based profile fit (stage A); learned models and early-warning classifiers (M4); the three-month live benchmark against Fingrid's rolling forecast (M5); intraday prices (assumed spread); authentication, public hosting, user accounts and write endpoints.
