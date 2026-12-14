# Design: M7 — Horizon models

Formulas for the sources: `docs/engine.md`; settlement: `docs/benchmark.md`; the spike behind the numbers: `docs/verification.md` V20.

## Context

M6 stores, per 15-minute cycle and lead 15 min–6 h, the TV-KF quantiles, the background curve and persistence of the newest measured production; FG-DA (one value per target, issued 12–37 h before it, median 24 h) is in the store; so it is available as-of at every cycle of a lead up to 6 h. In the replay, ECMWF backgrounds come from the 00 and 12 UTC runs only (up to 12 h old), so the replay is conservative for every ECMWF-based input.

## Goals / Non-Goals

**Goals:** one forecast per lead that beats the best open forecast of that lead, on a protocol that cannot leak; a per-lead account of what each source adds; a clear fallback when it does not win.
**Non-Goals:** beating each source at every step in a different sense than the criterion; non-linear learned models; own satellite imagery; changing TV-KF itself (done in the improvement tasks only, with their own verification).

## Decisions

### D1. Horizons by lead, not by model
- Short ≤ 1 h, medium 1–6 h, long 6–36 h. The combination is fitted per lead and the horizon is a label for the page and the config (leads belong to a horizon). Alternative: one model per horizon with shared weights across its leads; rejected because the weights change smoothly but strongly with lead (FG-DA weight 0.09 at 15 min, 0.59 at 6 h, V20) and a per-lead fit is cheap (24 numbers per month).

### D2. Linear combination around persistence, fitted by ridge least squares
- Forecast = persistence + Σ w_i (forecast_i − persistence) for TV-KF, background curve, FG-DA, limited to 0..capacity. Chosen because it is explainable (a weight is a trust), has no tuning beyond one ridge value, cannot leave the range spanned by its inputs by much, and gave +4.5 % to +26 % over the best open forecast in V20.
- Alternatives: a Kalman-style filter with the other forecasts as measurements (principled, needs error covariances per lead; kept for the improvement phase); gradient boosting (M4, non-linear gain unknown, harder to explain and to guard against leakage); picking the best forecast per lead (the baseline of the criterion).
- Loss: the fit minimises squared error and the criterion is absolute error (MAE is the metric of the Fingrid benchmark and of the pages); fitting a least-absolute-deviation line is a candidate in the improvement phase (task 3.3). No intercept: persistence is the anchor, an intercept would add a bias learned on one season.
- Checked (V20 addendum, task 0.2): six months and ridge 1e-3 chosen before the hold-out; the ridge has no effect in 1e-4 to 1e-2. The hold-out prefers twelve months by about 1.5 points; this is not switched on, and the question is open until more test months exist.

### D3. As-of discipline
- Inputs come from stored rows with `issued_at_utc ≤ cycle`; FG-DA rows are filtered on their issue time; training rows must have targets ending before the test month begins minus the lag (22 minutes); the weights of a month are stored with the forecast. A test changes an actual after the cutoff and checks that weights and forecasts do not move (as in M6's leakage test).
- If an input is missing at a cycle (for example no ECMWF run for a gap, or a day-ahead value issued after the cycle), the combination for that cycle and lead is unavailable (null); it never fills the input with zero. A fallback with the weights of a reduced input set is possible but not built: the spec allows unavailable, and reduced sets would need their own fits and evaluation.

### D4. Evaluation protocol
- Rolling origin from the seventh month on (six months of training, first test month 2025-06), the last two months as hold-out, reported separately; settings chosen only on the test months before the hold-out. Metrics: MAE per lead on identical intervals; relative gain over the better of persistence and FG-DA; share of months won; bootstrap over whole days (2 000 draws), 95 % interval; leave-one-out ablation and persistence plus FG-DA alone.
- Alternatives: random cross-validation (leaks through autocorrelation, rejected); a single split (hides season, rejected); block bootstrap over weeks (more conservative, available as a check; days chosen because errors are mostly independent after a day).
- The criterion treats the better open forecast per lead as the baseline, so it measures the value of combining, not of any one source. Since 2026-12-03 the baseline is also taken in euros at 5 €/MWh (the better of FG-DA alone and FG-DA with the persistence correction), because a lower error did not imply a lower cost at 15–120 minutes (V21). Cost: with 19 test months and one hold-out of two months the hold-out cannot separate small gains (4–6 %) from zero (V20); the criterion therefore also requires the interval on the test months. Since 2026-12-03 the euro gap has the same requirement: its 95 % day interval on the test months lies above zero (V23 showed that every euro interval included zero, so the rule is the decisive one).

### D5. Settlement and pages
- The combination is stored as `nowcast_blend` (series with `lead_min` as a key like the existing nowcast rows, the weights in a sidecar file like `fits.json`); the settlement variant reads it as the other variants do. The page shows, per lead, the error of each source, the weights, the recommendation and a replay label. Alternatives: hide the sources behind a single number (rejected: the user wants to see which source matters when).

### D6. Fourth input: Fingrid's rolling forecast
- `wind_fcst_fg_rt` is collected as snapshots from 2026-12-02 only (V2). It enters the combination as a candidate input when three months exist (about 2027-03-02), tested by the same ablation; before that the combination is evaluated without it and the page says so. Replay with it is impossible earlier; live is the only evidence and is labelled live.

### D7. Improvement phase
- After the first combination is in place the base forecasts are improved one change at a time (each a task with a verification, each decided by the criterion, none changing defaults silently): production level and trend as the state for short leads (TV-KF has no state for production; weather enters as an external input), the σ_y grid extended below 0.01 (the lowest value was chosen in all 23 fits), further inputs (10 m wind, 2 m temperature, intraday prices), a least-absolute-deviation fit, a bias term by season. A change to the `hub-wind-nowcast` requirements is raised with the human before it is made.

## Risks / Trade-offs

- [Replay is conservative for ECMWF inputs (00 and 12 UTC only)] → live runs use four runs a day; the live evaluation labelled live is the real test (task 4.3); do not quote replay gains as live gains.
- [A hold-out of two autumn–winter months] → report it separately, add summer months to the test period when the next summer exists; a 2025 summer is inside the test months already, but the hold-out has none.
- [Weights fitted on six months drift with the season] → monthly refit; check windows of 3, 6 and 12 months on the test months (task 0.2).
- [Persistence at 15 minutes is already strong, so the gain is small there (4.5 %)] → accept; the criterion is only that it is not worse; the page shows the interval.
- [Euros do not follow MAE] → the settlement variant is computed for every combination before it is recommended; the page shows both.
- [Linear form leaves a gap that a non-linear model could close] → M4, only if the gap is measured.

## Open Questions

- Whether the long horizon (6–36 h) is tested in M7 or left to a follow-up depends on extending the replay forecasts beyond 6 h (cost: the replay run for a day-long lead); decided after task 1.3 has timing.
