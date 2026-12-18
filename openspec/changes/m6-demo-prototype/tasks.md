# Tasks: M6 — Demo prototype

## 0. Verification spikes
- [x] 0.1 V3 (rest; result 2026-12-02: first 100u/100v on 2024-03-06, portal polling dropped): read the 0.25° `oper` index of 2024 runs to find the first date with 100u/100v; poll the portal for availability of late steps; record in `docs/verification.md` (partial result already logged 2026-12-02; spike `spikes/v3_ecmwf_archive.py`)
- [x] 0.5 V5a–V5c (V5a and V5b first results 2026-12-02: preliminary go, archive from 2025-01-27, publication ~29 min; V5c live latency over days and a four-week density figure remain): seven days of FCI AMVs (EO:EUM:DAT:0998) with the EUMETSAT key; decode BUFR; density per slot in the Finland, upwind and control boxes by layer, quality and daylight; archive depth; publication time versus sensing time; record the go/no-go in `docs/verification.md`
- [ ] 0.2 V16 (first measurement 2026-12-02 recorded; **24 h VM run started 2026-12-19** via `sudo systemctl start vahti-spike-v16-day.service`, log `reports/v16_actual_lag.log`): from live runs measure the publication lag of datasets 75 and 181 (median, maximum); set `observation_lag` in config
- [x] 0.3 V14: for 2025 sample IFS 100 m wind at candidate points, compare the weighted mean with Fingrid production per capacity (correlation, bias by speed); decide points and weights, or move the registry (M1) first
- [x] 0.4 V15: share of intervals outside the invertible range by season; production versus curve around negative day-ahead prices; decide variance inflation and skipping rule

## 1. ECMWF plugin
- [x] 1.1 Dependency decision for GRIB decoding (eccodes) per `docs/dependencies.md`; verify install on the laptop and on the VM (eccodes and eccodeslib in `requirements.lock`, licence check passes; eccodes 2.50.0 imports on the VM)
- [x] 1.2 Index parser and byte-range fetch of single messages; decode 100u/100v/10u/10v/2t; bilinear sampling at the configured points (live check 2026-12-02: 108 rows for one run, 100 m wind 8.8 m/s vs 5.2 m/s at 10 m)
- [x] 1.3 Plugin with `issued_at_utc` = object upload time (index `Last-Modified`); sequential requests, 503 backoff; licence CC BY 4.0
- [x] 1.4 Live collection of the four daily runs for steps 0–27 h, run by the update cycle on the VM (first manual run 2026-12-02: 480 rows per key, 4 runs; check that the timer keeps it up for a day); pressure-level fields confirmed or dropped
  Done 2026-12-14: `spikes/v17_ecmwf_cadence.py` on VM store — 6/7 days with 480 rows, 7/7 with ≥4 distinct issue times; 2026-12-14 partial (360 rows, backfill day).
- [x] 1.5 Archive backfill from 2025-01-01 (00 and 12 UTC first) with checkpoints (done 2026-12-02 on the Google Cloud mirror: 62 or 56 files per month from 2025-01 to 2026-12, 00 and 12 UTC runs; the replay starts 2025-02-01 because the first month is the training window)
- [x] 1.6 Tests: synthetic GRIB messages built with ecCodes, mocked index and range responses, 503 handling, partial-run resume, one download per run for all keys (`tests/test_ecmwf.py`)

## 2. Markets prerequisite
- [x] 2.1 ENTSO-E day-ahead price FI stored (M0 tasks 4.1–4.3). Plugin and live fetch done (`da_price_fi`, V8); store backfill from 2024-01-01 done on the VM (56 426 rows, 0 gaps, 0 duplicates; omitted A03 positions filled); the timer collects new days

## 3. Fleet wind model
- [x] 3.1 `config/` points and capacity shares; fleet background wind from stored runs with the as-of rule (`engine/background.py`)
- [x] 3.2 Monotone fleet power curve fit with training windows ending before the cutoff; parameters stored with forecasts (`engine/curve.py`, `data/nowcast/fits.json`)
- [x] 3.3 Effective wind by inversion; invertible-range mask (10–85 % of the curve's plateau)
- [x] 3.4 Tests with synthetic wind and production: curve recovery, inversion, no future rows in the fit

## 4. Kalman nowcast TV-KF
- [x] 4.1 Filter (propagation and update) with tests on synthetic decaying corrections (`engine/kalman.py`)
- [x] 4.2 Forecast to P10/P50/P90 for leads 15 min–6 h through the curve (`engine/nowcast.py`)
- [x] 4.3 Replay job 2025-01-01 → now with monthly refits, rows flagged replay, stored with `issued_at_utc`; last two months held out
- [x] 4.4 Live cycle: `vahti nowcast` computes the cycles since the last stored one on the local store after `pull-data.sh` (works, 1 cycle on 2026-12-02); running it every 15 minutes on the VM was dropped by D9 (the VM only collects)
- [x] 4.5 Leakage test: altering inputs issued after a cutoff leaves that cutoff's forecast unchanged
- [x] 4.6 Baselines (plain background curve, persistence, FG-DA) and error by lead on a common sample
- [x] 4.7 Record tuned τ, σ_obs, σ_clim and the replay numbers in `design.md` and the explainer

## 5. Settlement variant
- [x] 5.1 Variant `fg-da+tv-kf` from stored nowcast rows (lead time, replay/live separation); baseline variant `fg-da+bg-curve`
- [x] 5.2 Spread 0/5/10 table for the replay period (explainer Results; `GET /api/v1/savings`); hand-calculated check on four intervals and three days (`tests/test_nowcast_settlement.py`, `tests/test_settle.py`)
- [x] 5.3 Update `docs/benchmark.md` ("Settlement") for nowcast variants

## 2b. Satellite winds
- [x] 2b.1 Plugin `eumetsat`: live and archive AMV ingestion with availability time (`ingested_utc`), BUFR decode, quality filter, licence and attribution; tests with synthetic BUFR built with ecCodes (`tests/test_eumetsat.py`); live check 2026-12-02: three products in 45 s, 26 505 vectors in the window
- [x] 2b.2 Coverage statistics job and the gate (`vahti coverage`, `engine/amv_gate.py`, `GET /satellite/gate`, card on the wind chain page; result in `docs/verification.md` V5a and design D10; the figure is the page card, there is no report in M6)
- [x] 2b.3 Departure from ECMWF at the vector's position and pressure; per-slot aggregates with counts and missing handling (`vahti levels`, `vahti departures`, `tests/test_departures.py`; first real run 2026-12-02: 44 slots, upwind mid layer bias −1.6 m/s, RMS vector difference 3.2 m/s)
- [x] 2b.4 Collection of AMVs on the VM (live: update timer every 5 minutes, latest slot present), archive backfill from 2026-09-01 (4 416 slots; shallower than the depth found in V5b on purpose, D10: three months suffice for the hold-out)
- [x] 2b.5 Decision on the second observation recorded in `design.md` D10: not used. Deviation from the task as written: the test is a regression of the correction and of the TV-KF error on the departure (V18), not a filter variant, because even the free regression shows no gain

## 6. API
- [x] 6.1 Application skeleton, `/api/v1/health`, OpenAPI, read-only store access, 405 on writes
- [x] 6.2 Bind to 127.0.0.1 by default; attribution lines in responses; no authentication
- [x] 6.3 Forecast, comparison and error-by-lead endpoints with `as_of`
- [x] 6.4 Savings endpoint with `missing_inputs`; monitoring endpoints (series, freshness, gaps, request budget)
- [x] 6.5 No secrets in output; generic error with request identifier
- [x] 6.6 Tests named after the spec scenarios

## 7. UI
- [x] 7.1 Static pages served by the application; vendored charting library and its row in `docs/dependencies.md`
- [x] 7.2 Data availability page
- [x] 7.3 Wind chain page with the AMV map (vectors, layers, quality, rejected count) and the satellite departure series
- [x] 7.4 Forecast versus actual page with replay label
- [x] 7.5 Savings page with assumptions and negative results visible
- [x] 7.6 Method and limits page; link to limits on every results page

## 8. Running locally
- [x] 8.1 `vahti serve` starts API and UI on 127.0.0.1; `vahti nowcast` runs the replay and the live cycle on the local store; README section on the workflow `pull-data.sh` → `vahti nowcast` → `vahti serve`
- [x] 8.2 VM: the systemd update cycle (every 5 minutes) collects ECMWF runs, AMVs, Fingrid and ENTSO-E; `deploy/vm/deploy.sh` updated and run (Google Cloud mirror, 2026-12-02); `.env` on the VM carries the EUMETSAT and Fingrid settings. The pressure-level crops (`vahti levels`) and the departures run locally on the pulled data, by decision (D9)
- [x] 8.3 Smoke test on a fresh clone with the pulled data (2026-12-02: clone, `pip install -e .`, `vahti serve --port 8766` on the real data directory: health, forecast, savings and the AMV vectors endpoint answer; departures are empty there because the pressure-level cache is local to the working copy)

## E. Explainer results and publication
- [x] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m6-demo-prototype` passes
- [x] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [x] E.3 Publish to `docs/explainers/06-m6-demo-prototype.md` and update `docs/explainers/README.md`; verify the docs check finds both (2026-12-14; archive still waits on human approval)

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
