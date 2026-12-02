# Proposal: M6 — Demo prototype: hub-height wind, Kalman correction, euros, API and UI

## Why

The full pipeline (satellite winds, analysis cycle, benchmark against live Fingrid snapshots) needs months of live data. A working end-to-end prototype is needed within weeks that shows the whole chain on data that exists today: which wind data are available, how a Kalman filter turns a weather-model wind at turbine height into a forecast that follows the real fleet, how that compares with measured production, and what the difference is worth in balancing euros. It must be reachable by others as a web page and an API.

## What Changes

- ECMWF open-data plugin: IFS 0.25° 100 m wind (and 10 m wind, 2 m temperature) from the AWS mirror; live four runs a day, archive replay from 2025-01-01; each run dated by its object upload time.
- Fleet wind model: a configured set of capacity-weighted points, a fleet power curve fitted on Fingrid actual production, and the wind implied by actual production ("effective wind").
- Kalman nowcast `TV-KF`: a one-state filter on the difference between effective wind and the ECMWF background, decaying with time constant τ (the propagation step of `docs/engine.md` section 4, fed by production instead of satellite vectors); forecasts P10/P50/P90 from 15 minutes to 6 hours every 15 minutes, stored with `issued_at_utc`.
- Replay backtest 2025-01-01 → now with rolling refits, labelled as replay, plus a live cycle on the collector VM.
- Settlement variant `fg-da+tv-kf` on the stored forecasts (needs the ENTSO-E day-ahead price, M0 section 4).
- Read-only HTTP API and a web UI: data availability and monitoring, the wind chain, forecast versus actual, savings, method page; optional HTTP Basic authentication; raw series served only from sources whose licence allows redistribution.

## Capabilities

New:
- `ecmwf-open-data`
- `hub-wind-nowcast`
- `demo-api`
- `demo-ui`

Modified (ADDED requirements):
- `settlement` — variants from stored nowcasts.

## Impact

- Reuses M0 (store, as-of guard, Fingrid plugin, settlement). Replaces nothing in M1–M5; implements, in reduced form, M1 section 1 (ECMWF), part of M3 section 3 (propagation step) and part of M4 (a nowcast baseline).
- New dependencies (to be added to `docs/dependencies.md` when used): FastAPI, uvicorn, an ECMWF GRIB decoder (eccodes), a small charting library for the UI (vendored, MIT).
- The VM gets ports 80/443 and two more services (API, nowcast cycle).

## Verification items

V3 (ECMWF mirror, partly checked), V8 (day-ahead 15-minute switch), V14 (100 m wind and fixed points), V15 (inverting production to wind), V16 (publication lag of actual production). V9 (ENTSO-E terms) decides whether ENTSO-E series may be served raw.

## Out of scope

Satellite winds and optical flow (M2, M3); the wind-park registry and clusters (M1); sounding-based profile fit (stage A); learned models and early-warning classifiers (M4); the three-month live benchmark against Fingrid's rolling forecast (M5); intraday prices (assumed spread); user accounts, write endpoints and anything beyond Basic authentication.
