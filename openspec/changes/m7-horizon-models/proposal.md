# Proposal: M7 — Horizon models: one combination per lead, judged against the best open forecast

## Why

M6 produced a wind-fleet nowcast (TV-KF) that is behind plain persistence of measured production at 15 and 60 minutes and behind Fingrid's day-ahead forecast (FG-DA) beyond about 4 hours, and ahead of both only in between. No single model wins at every lead, and the goal of the project is not a better single model but a result better than any open source taken alone, at every horizon. A first spike (V20) shows that a combination of the open forecasts, weights fitted on earlier months only, already beats the best of them at every lead from 15 minutes to 6 hours on the replay (+4.5 % to +26 % in mean absolute error). M7 turns that finding into a defined, tested and honestly evaluated product: one combination per horizon, and a measurement of what each source contributes at each horizon.

## What Changes

- Horizon definition: short (up to 1 h), medium (1–6 h) and long (6–36 h) leads; leads of 15 minutes to 6 hours exist today, the long horizon is added when its inputs exist (FG-DA covers it; the live ECMWF collection stops at 27 h and the replay forecasts at 6 h, so both are extended first).
- Combination forecast `TV-BLEND`: per lead, persistence of measured production plus a weighted sum of the differences of TV-KF, the background curve and FG-DA from persistence, weights fitted on earlier months only, output limited to 0..capacity; stored with `issued_at_utc`, the fit window and the weights, replay rows flagged.
- Evaluation harness: rolling-origin evaluation over all replay months with the hold-out reported separately; mean absolute error per lead against the best open forecast for that lead; share of months won; bootstrap over days; leave-one-source-out ablation per lead. Negative results are recorded and the open forecast is chosen for that lead.
- Success criterion per lead: the combination has a lower mean absolute error than the better of persistence and FG-DA, on the test months and in the hold-out, a larger saving in euros at 5 €/MWh than the better open forecast in euros on both periods, a 95 % day interval of the euro gap above zero on the test months (both added 2026-12-03, decided by the human), and the 95 % interval of the daily difference does not exceed zero on the test months. A lead that fails keeps the open forecast and says so on the page.
- Settlement variant `fg-da+tv-blend` and a per-lead page in the demo (UI and API) that shows each source's error and weight by lead.
- Include FG-DA's intraday sibling (`wind_fcst_fg_rt`, Fingrid's rolling forecast) as a fourth input when at least three months of snapshots exist (history starts 2026-12-02); until then evaluated without it.
- Later in the change, after the spike results are reviewed with the human: improvements of the base (a production-level-and-trend state for short leads, an extended σ_y grid, further inputs such as 10 m wind, temperature and price). Each is a separate task with its own verification and is decided on the same criterion.

## Capabilities

New:
- `horizon-blend` — the per-lead combination forecast.
- `source-evaluation` — rolling-origin evaluation, ablation and the success criterion.

Modified: none. (The specs of M6 are not archived yet; any change to `hub-wind-nowcast` made for the short-horizon state is raised with the human first and, if agreed, becomes a delta of that capability in this change.)

Modified (ADDED requirements): `settlement` — the variant `fg-da+tv-blend`.

## Impact

- Reuses M6 (replay forecasts, store, settlement, API and UI) and M0 (as-of guard, ENTSO-E prices). New code under `src/tuulivahti/engine/blend.py` and `src/tuulivahti/evaluation.py` (module names are decisions of the design), a config file `config/blend.yaml`, one catalogue series, extensions of the API and one UI page. No new dependencies (numpy only; scipy is not installed and not needed).
- A replay of the combination needs the stored forecasts of M6 and FG-DA; nothing is fetched live in tests.
- Changes defaults or formulas only by adding the blend; TV-KF and its configuration are unchanged.

## Verification items

V20 (combination against the best open forecast, spike result 2026-12-03), V19 (filter behaviour), V17 (rolling refit windows), V11 (spread assumption for euros), V2 (FG-RT history, for the fourth input), V16 (observation lag).

## Out of scope

Own optical flow and imagery (M2/M3); the wind-park registry (M1); learned models beyond a linear combination, such as gradient boosting (M4, only if the linear combination leaves a measurable gap); early-warning classifiers; the live three-month benchmark against Fingrid's rolling forecast (M5), which M7 only feeds; paid data; authentication or public hosting.
