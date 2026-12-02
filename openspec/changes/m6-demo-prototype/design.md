# Design: M6 — Demo prototype

Formulas and the propagation step: `docs/engine.md` section 4; settlement: `docs/benchmark.md`.

## Decisions

### D1. Background wind: ECMWF IFS 100 m from the AWS mirror
- Alternatives: ERA5 (reanalysis, flagged `not_as_of`, never a model input at prediction time); MEPS (10 m only in open data, V4); ICON or other models (not in the project's source list).
- Chosen because it is open, keyless, has an archive from 2025-01-01 with 100 m wind verified (V3) and a single field is a 1.3 MB byte-range download.
- Each run is dated by object upload time (V3). Unverified: availability of late steps on the portal, 2024 parameters (V3).
- Storage: rows per point (`entity_id` = point id) and parameter (`ecmwf_u100`, `ecmwf_v100`, `ecmwf_u10`, `ecmwf_v10`, `ecmwf_t2m`), `value` = instantaneous field at `ts_start_utc`, interval = step spacing (3 h). The new catalogue issue rule `source_issue_time` keeps the date the plugin set (the index's `Last-Modified`) and rejects rows without one. A run is cached once as a parquet file in the cache directory, so each key and each re-run reuses it. Archive runs older than 48 h use only 00 and 12 UTC and only the 100 m wind, to keep the replay within a day of sequential requests per year of history.

### D2. Fixed capacity-weighted points instead of the registry
- A configured list of about a dozen points in the main wind regions with assumed capacity shares in `config/`. Alternative: the Energy Authority registry and clusters (M1 section 5), more faithful but weeks of work (V10).
- Assumption: a few points reproduce fleet production well (V14). If V14 fails, the registry moves ahead of the public demo.

### D3. Fleet power curve and effective wind
- The curve maps fleet wind to production per unit of capacity; it is monotone and fitted on training periods ending before each cutoff, between the ECMWF fleet wind and `wind_actual_15m / wind_capacity_fcst_basis`. Effective wind = the wind at which the curve gives the actual production. Alternative: a physical turbine curve scaled to capacity (needs per-turbine data not available).
- Outside 10–85 % of the curve's plateau (the highest share the fleet reaches, below 100 % of capacity) the mapping is flat or nearly so and the update is skipped; inside it the observation noise in wind units is `sqrt(floor² + (σ_y / slope)²)`, so flat parts of the curve count less (V15 checks the share of intervals skipped and the behaviour around negative prices).

### D4. One-state Kalman filter on the wind correction
- State r = effective wind − background wind (m/s). Propagation `r(t+Δt) = e^(−Δt/τ) r(t)`, `σ²(t+Δt) = e^(−2Δt/τ) σ² + (1 − e^(−2Δt/τ)) σ²_clim` (the formula of `docs/engine.md` section 4). Update with the observation when inside the invertible range. Forecast for lead h: background(t+h) + `e^(−h/τ)` r̂, uncertainty from the same decay; quantiles are mapped through the monotone curve.
- Parameters τ, σ_obs, σ_clim are tuned on the training window only and stored in `config/`; defaults are recorded here after the first replay.
- Alternatives: a learned residual model (no clean uncertainty, harder to explain, M4 scope); an ensemble filter or one state per region (the data do not observe regions separately); using Fingrid's rolling forecast as input (not available as history, V2).

### D5. Replay protocol
- Rolling origin: the curve and filter parameters are refitted monthly on the preceding month (V17: the wind-to-power relation shifts with the season, a six-month window left a bias of about −450 MW in autumn); the last two months are not looked at until the report. Every forecast is written with `issued_at_utc` equal to the cycle time; replay rows carry `quality_flag = replay`, live rows none; results of the two are never mixed.
- Observation availability uses `ts_end + observation_lag` (V16); the background uses the object upload time.

### D6. Economics through the existing settlement
- Variant `fg-da+tv-kf`: the day-ahead position is FG-DA; the correction is the TV-KF P50 issued at least the lead time (60 minutes) before delivery, minus `Q_da`, valued at `P_da ± spread` (0, 5, 10). If the correction is worse than doing nothing the saving is negative and is shown.
- Day-ahead prices come from ENTSO-E (M0 section 4); without them the savings page says so.

### D7. API: FastAPI, read-only, derived results first
- DuckDB connections are opened read-only per request; there are no write endpoints. Versioned path `/api/v1`. Responses carry the attribution lines of the sources used.
- Responses carry the attribution of every source used (Fingrid, ECMWF and EUMETSAT: CC BY 4.0; ENTSO-E per its terms, V9). Because the service is local there is no redistribution guard; if it is ever exposed, a licence guard (a `redistribution` field on `LicenceInfo`) becomes a precondition.
- The service binds to 127.0.0.1 and has no authentication or rate limit (decision of the maintainer, 2026-12-02: local use only). Secrets are never part of any response or log.
- Alternatives: Flask (no typed schema, no OpenAPI for free); Django (heavy); Grafana (AGPL, not allowed).

### D8. UI: static pages and a small charting library
- Plain HTML and JavaScript served by the same application, no build step; a vendored MIT charting library (uPlot) with its licence added to `docs/dependencies.md`. Alternatives: Streamlit or Dash (no clean separation from the API, heavier); Plotly (large); server-rendered images (no zoom, no hover).

### D9. Serving: local only; the VM collects
- API, UI and nowcast cycle run on the laptop against the local store, which is refreshed with `deploy/vm/pull-data.sh`. The VM collects Fingrid, ECMWF and AMV data and nothing else. Alternatives: serving from the VM behind TLS and authentication (dropped: not needed for the interview, widens the attack surface and the licence question).

### D10. Satellite winds as comparison and optional second observation
- AMVs (BUFR from EUMETSAT collection EO:EUM:DAT:0998) are decoded to position, pressure, speed, direction and quality index, filtered by quality, and compared with ECMWF u/v interpolated to the same position and pressure (from the pressure-level fields of the same run, to be confirmed on the mirror in V3). The departure (satellite minus model) is aggregated per cycle over Finland and the upwind box, by layer.
- AMVs are cloud-top or layer winds, not hub-height winds (assumption: low-level AMVs below about 850 hPa are rare and mostly absent in the dark, V5a), so they cannot replace the production-based observation. They enter the filter only as a second observation of the same correction r, through a gain fitted on the training window, and only when V5a passes the go/no-go gate and the hold-out error is lower with them than without. Otherwise the satellite appears on the wind chain page only, and the explainer reports the negative or neutral result.
- Storage: the vectors keep their native form in a separate parquet dataset (`data/amv/YYYY-MM/<slot>.parquet`, one file per half-hour slot, replaced atomically, columns in `data/vectors.py`), each with `ingested_utc` = the time the product was published (the as-of time; `VectorStore.read(..., issued_by=cutoff)` returns only vectors available by then). The series store gets derived counts (`amv_count_low` above 850 hPa and `amv_count_mid` 600–850 hPa with QI1 at or above 60, per box `finland`, `upwind`, `control`, 30 min), written by the same plugin call as an observation series. A slot already stored is not downloaded again; a backfill downloads three products at a time (about 13 s per product sequentially) and decodes them one by one; the archive backfill starts 2026-09-01 (three months, about 4 400 products, ~150 KB of vectors per slot) because every product is a 24 MB file and the hold-out test needs only the recent months.
- Departure computation (built): `vahti levels` keeps u and v of the 00 and 12 UTC runs at 925, 850, 700, 600 and 500 hPa, steps 6–24 h, as a 1° crop of the AMV window (`config/levels.yaml`, `cache/ecmwf_levels/<run>.parquet`, each step with the upload time of its file). `vahti departures` takes every accepted vector (QI1 ≥ 60, finite pressure and wind, speed ≤ 100 m/s), picks the newest run whose two files around the slot were uploaded by the time the vectors became available (`ingested_utc`), interpolates the model wind linearly in time, bilinearly in position and linearly in log-pressure between levels, and skips vectors outside the crop or outside 500–925 hPa. Per slot, box and layer with at least 20 compared vectors it stores the mean speed difference (vector minus model) and the root mean square vector difference as `amv_dep_bias_*` and `amv_dep_rmse_*` (observation series, no `issued_at_utc`).
- Gate result (2026-12-02, `vahti coverage`, 4 416 stored slots 2026-09-01..2026-12-02, rule in `config/amv.yaml`): finland + upwind hold at least 5 vectors (QI1 ≥ 60, low + mid) in 97.7 % of the slots (98.0 % inside 08–14 UTC, 97.6 % outside), so the gate is passed. The Finland box alone holds them in 48 % (67 % by day, 42 % otherwise; median 4 vectors per slot) and almost none in the last days: 5 vectors on 1 December and 2 on 2 December in the whole box, against 1 488 on 25 November. The gate is passed through the upwind box; over the fleet itself the winter coverage is nearly empty.
- Decision on the second observation (2026-12-02, `spikes/v18_amv_signal.py`, 636 hours with a production-implied correction, 2026-10-15..2026-12-02 with departures): **not used in the filter.** Hourly mean departure (observation minus ECMWF) by box and layer against the correction (effective minus background wind): correlations between −0.35 and +0.27, changing sign and delay between series (the largest are at 36 h, which has no physical reading, and in a box with 105 hours); a line fitted on the first 60 % of the hours has a skill on the last 40 % of at most +5 % of the mean square correction. At the output, regressing the TV-KF error at 60 and 180 minutes on a departure from 6, 12 or 24 hours earlier changes the mean absolute error by −2.3 % to +2.8 % against a bias-only correction (mean about 0), i.e. nothing. Because even a free linear regression on the final error finds no gain, a Kalman observation built from the same departure cannot be expected to; it was therefore not built, and the satellite stays a map and a departure chart on the wind chain page. The departure series exist only from 2026-10-15 (the pressure-level crops were fetched from that date because of the mirror throttling) and the sample is two months of autumn and early winter; this says nothing about summer or about FCI imagery.
- Alternatives: own optical flow on FCI images (M3, weeks of work); using AMV speed directly as wind at turbine height (wrong height).

## Risks

- The filter may not beat the plain background or FG-DA after the first hours of lead; the report shows that outcome as it is.
- The fixed points and weights are an assumption (V14); the effective wind is poorly defined near rated power (V15).
- S3 throttling slows the archive replay; the plan is sequential downloads with backoff and a sample of runs (00 and 12 UTC) first.
- AMV density over Finland (60–70°N) may be too low for a usable signal (the product guide exploits vectors up to about 60°N); V5a decides, and the satellite then stays a visualisation and a documented negative result.
- Fingrid's rolling forecast is not part of this prototype, so no claim about beating it is made; the explainer and UI say so.
