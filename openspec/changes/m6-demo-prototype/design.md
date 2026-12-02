# Design: M6 — Demo prototype

Formulas and the propagation step: `docs/engine.md` section 4; settlement: `docs/benchmark.md`.

## Decisions

### D1. Background wind: ECMWF IFS 100 m from the AWS mirror
- Alternatives: ERA5 (reanalysis, flagged `not_as_of`, never a model input at prediction time); MEPS (10 m only in open data, V4); ICON or other models (not in the project's source list).
- Chosen because it is open, keyless, has an archive from 2025-01-01 with 100 m wind verified (V3) and a single field is a 1.3 MB byte-range download.
- Each run is dated by object upload time (V3). Unverified: availability of late steps on the portal, 2024 parameters (V3).

### D2. Fixed capacity-weighted points instead of the registry
- A configured list of about a dozen points in the main wind regions with assumed capacity shares in `config/`. Alternative: the Energy Authority registry and clusters (M1 section 5), more faithful but weeks of work (V10).
- Assumption: a few points reproduce fleet production well (V14). If V14 fails, the registry moves ahead of the public demo.

### D3. Fleet power curve and effective wind
- The curve maps fleet wind to production per unit of capacity; it is monotone and fitted on training periods ending before each cutoff, between the ECMWF fleet wind and `wind_actual_15m / wind_capacity_fcst_basis`. Effective wind = the wind at which the curve gives the actual production. Alternative: a physical turbine curve scaled to capacity (needs per-turbine data not available).
- Outside roughly 10–85 % of capacity the mapping is flat or nearly so: the observation variance is inflated and the update is skipped (V15).

### D4. One-state Kalman filter on the wind correction
- State r = effective wind − background wind (m/s). Propagation `r(t+Δt) = e^(−Δt/τ) r(t)`, `σ²(t+Δt) = e^(−2Δt/τ) σ² + (1 − e^(−2Δt/τ)) σ²_clim` (the formula of `docs/engine.md` section 4). Update with the observation when inside the invertible range. Forecast for lead h: background(t+h) + `e^(−h/τ)` r̂, uncertainty from the same decay; quantiles are mapped through the monotone curve.
- Parameters τ, σ_obs, σ_clim are tuned on the training window only and stored in `config/`; defaults are recorded here after the first replay.
- Alternatives: a learned residual model (no clean uncertainty, harder to explain, M4 scope); an ensemble filter or one state per region (the data do not observe regions separately); using Fingrid's rolling forecast as input (not available as history, V2).

### D5. Replay protocol
- Rolling origin: the curve and filter parameters are refitted monthly on the preceding six months; the last two months are not looked at until the report. Every forecast is written with `issued_at_utc` equal to the cycle time; replay rows carry `quality_flag = replay`, live rows none; results of the two are never mixed.
- Observation availability uses `ts_end + observation_lag` (V16); the background uses the object upload time.

### D6. Economics through the existing settlement
- Variant `fg-da+tv-kf`: the day-ahead position is FG-DA; the correction is the TV-KF P50 issued at least the lead time (60 minutes) before delivery, minus `Q_da`, valued at `P_da ± spread` (0, 5, 10). If the correction is worse than doing nothing the saving is negative and is shown.
- Day-ahead prices come from ENTSO-E (M0 section 4); without them the savings page says so.

### D7. API: FastAPI, read-only, derived results first
- DuckDB connections are opened read-only per request; there are no write endpoints. Versioned path `/api/v1`. Responses carry the attribution lines of the sources used.
- Raw series are served only when the source's `licence()` declares redistribution allowed (a new field `redistribution` on `LicenceInfo`, default false) and attribution is attached (Fingrid and ECMWF: CC BY 4.0); ENTSO-E stays off until V9. Derived results (forecasts, errors, savings, monitoring) are served by default.
- Per-IP request limit in process; optional HTTP Basic authentication switched on by `BASIC_AUTH_USER` and `BASIC_AUTH_PASSWORD` in `.env`, health check exempt. Secrets are never part of any response or log.
- Alternatives: Flask (no typed schema, no OpenAPI for free); Django (heavy); Grafana (AGPL, not allowed).

### D8. UI: static pages and a small charting library
- Plain HTML and JavaScript served by the same application, no build step; a vendored MIT charting library (uPlot) with its licence added to `docs/dependencies.md`. Alternatives: Streamlit or Dash (no clean separation from the API, heavier); Plotly (large); server-rendered images (no zoom, no hover).

### D9. Serving: Caddy with automatic TLS on the Azure DNS label
- The application listens on 127.0.0.1; Caddy (Apache-2.0) terminates TLS (Let's Encrypt) on `<label>.westeurope.cloudapp.azure.com`; the network security group opens 80 and 443 in addition to SSH from the admin IP. Alternative: exposing uvicorn directly (no TLS, no basic-auth hardening).

## Risks

- The filter may not beat the plain background or FG-DA after the first hours of lead; the report shows that outcome as it is.
- The fixed points and weights are an assumption (V14); the effective wind is poorly defined near rated power (V15).
- S3 throttling slows the archive replay; the plan is sequential downloads with backoff and a sample of runs (00 and 12 UTC) first.
- A public endpoint can expose data whose terms forbid redistribution; mitigated by the licence guard (D7) and the default of derived results only.
- Fingrid's rolling forecast is not part of this prototype, so no claim about beating it is made; the explainer and UI say so.
