# Tasks: M6 — Demo prototype

## 0. Verification spikes
- [ ] 0.1 V3 (rest): read the 0.25° `oper` index of 2024 runs to find the first date with 100u/100v; poll the portal for availability of late steps; record in `docs/verification.md` (partial result already logged 2026-12-02; spike `spikes/v3_ecmwf_archive.py`)
- [ ] 0.2 V16: from live runs measure the publication lag of datasets 75 and 181 (median, maximum); set `observation_lag` in config
- [ ] 0.3 V14: for 2025 sample IFS 100 m wind at candidate points, compare the weighted mean with Fingrid production per capacity (correlation, bias by speed); decide points and weights, or move the registry (M1) first
- [ ] 0.4 V15: share of intervals outside the invertible range by season; production versus curve around negative day-ahead prices; decide variance inflation and skipping rule

## 1. ECMWF plugin
- [ ] 1.1 Dependency decision for GRIB decoding (eccodes) per `docs/dependencies.md`; verify install on the laptop and on the VM
- [ ] 1.2 Index parser and byte-range fetch of single messages; decode 100u/100v/10u/10v/2t; crop to the configured box
- [ ] 1.3 Plugin with `issued_at_utc` = object upload time; sequential requests, 503 backoff; licence with `redistribution` allowed
- [ ] 1.4 Live collection of the four daily runs for steps 0–48 h, run by the update cycle on the VM
- [ ] 1.5 Archive backfill from 2025-01-01 (00 and 12 UTC first) with checkpoints
- [ ] 1.6 Tests: recorded index responses, a tiny synthetic GRIB fixture, 503 handling, resume after interruption

## 2. Markets prerequisite
- [ ] 2.1 ENTSO-E day-ahead price FI stored (M0 tasks 4.1–4.3); needs `ENTSOE_TOKEN`

## 3. Fleet wind model
- [ ] 3.1 `config/` points and capacity shares; fleet background wind from stored runs with the as-of rule
- [ ] 3.2 Monotone fleet power curve fit with training windows ending before the cutoff; parameters stored with forecasts
- [ ] 3.3 Effective wind by inversion; invertible-range mask
- [ ] 3.4 Tests with synthetic wind and production: curve recovery, inversion, no future rows in the fit

## 4. Kalman nowcast TV-KF
- [ ] 4.1 Filter (propagation and update) with tests on synthetic decaying corrections
- [ ] 4.2 Forecast to P10/P50/P90 for leads 15 min–6 h through the curve
- [ ] 4.3 Replay job 2025-01-01 → now with monthly refits, rows flagged replay, stored with `issued_at_utc`; last two months held out
- [ ] 4.4 Live cycle every 15 minutes on the VM
- [ ] 4.5 Leakage test: altering inputs issued after a cutoff leaves that cutoff's forecast unchanged
- [ ] 4.6 Baselines (plain background curve, persistence, FG-DA) and error by lead on a common sample
- [ ] 4.7 Record tuned τ, σ_obs, σ_clim and the replay numbers in `design.md` and the explainer

## 5. Settlement variant
- [ ] 5.1 Variant `fg-da+tv-kf` from stored nowcast rows (lead time, replay/live separation)
- [ ] 5.2 Spread 0/5/10 table for the replay period; hand-calculated check on three intervals
- [ ] 5.3 Update `docs/benchmark.md` ("Settlement") for nowcast variants

## 6. API
- [ ] 6.1 Application skeleton, `/api/v1/health`, OpenAPI, read-only store access, 405 on writes
- [ ] 6.2 `LicenceInfo.redistribution` and the licence guard for raw series; attribution in responses
- [ ] 6.3 Forecast, comparison and error-by-lead endpoints with `as_of`
- [ ] 6.4 Savings endpoint with `missing_inputs`; monitoring endpoints (series, freshness, gaps, request budget)
- [ ] 6.5 Optional Basic authentication, per-client limit, no secrets in output
- [ ] 6.6 Tests named after the spec scenarios

## 7. UI
- [ ] 7.1 Static pages served by the application; vendored charting library and its row in `docs/dependencies.md`
- [ ] 7.2 Data availability page
- [ ] 7.3 Wind chain page
- [ ] 7.4 Forecast versus actual page with replay label
- [ ] 7.5 Savings page with assumptions and negative results visible
- [ ] 7.6 Method and limits page; link to limits on every results page

## 8. Serving
- [ ] 8.1 Azure DNS label on the VM; Caddy with automatic TLS; network security group opens 80 and 443
- [ ] 8.2 systemd units for the API and for the nowcast cycle; deploy script updated
- [ ] 8.3 Smoke test from outside the VM (health, one forecast, one savings call; with and without Basic authentication)

## E. Explainer results and publication
- [ ] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m6-demo-prototype` passes
- [ ] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [ ] E.3 Publish to `docs/explainers/06-m6-demo-prototype.md` and update `docs/explainers/README.md`; verify the docs check finds both

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
