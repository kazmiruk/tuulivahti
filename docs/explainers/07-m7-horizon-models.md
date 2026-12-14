# Explainer: M7 — Horizon models: one combination per lead

## Summary

No single forecast of Finnish wind production is best at every look-ahead. Holding the last measured production (persistence) is best for the next hour, the day-ahead forecast of Fingrid (FG-DA) is best beyond about four hours, and our Kalman nowcast (TV-KF) is best in between. M7 combines them: for each look-ahead (lead) it learns, from earlier months only, how much to trust each source, and publishes one forecast that is better than the best single open forecast at that lead. It also measures what each source adds at each lead, so the answer to "what do satellites, weather runs or Fingrid's own forecasts bring, and when" is a table, not an opinion. The product goal is unchanged: a forecast of the deviation from the official forecast that is better than what open data give alone, measured in megawatts and in euros; the combination is the first step, the improvement of the individual sources is the second.

## The problem

At a 60-minute lead the mean absolute error of the first nowcast on the replay was 289 MW, of persistence 296 MW and of FG-DA 427 MW (M6, Results). At 15 minutes persistence (175 MW) beat TV-KF (221 MW); at 6 hours FG-DA (427 MW) beat TV-KF (466 MW). Picking the best source per lead would give a patchwork. And the sources are not redundant: at 60 minutes the last production says where the fleet is, the filter says where the weather is taking it, and FG-DA says what the market already expects. A forecast that ignores two of the three throws away information.

## Key concepts

- **Lead** — how far ahead of the cycle the target interval is (15 min … 6 h now, up to 36 h later).
- **Horizon** — a group of leads: short (up to 1 h), medium (1–6 h), long (6–36 h).
- **Open forecast** — a forecast anyone can take from open data without our model: persistence and FG-DA. The *best open forecast* of a lead is the one with the lower error there.
- **Combination (TV-BLEND)** — persistence plus a weighted sum of how much each other forecast differs from persistence.
- **Rolling origin** — evaluating each month with weights learned on earlier months only, so that nothing from the future reaches a forecast.
- **Ablation (leave one out)** — refitting the combination without one source to see how much that source added.

## How it works

1. **Collect the inputs at the cycle time T**: the newest measured production (persistence), the TV-KF median for each lead, the background curve (ECMWF wind through the fleet power curve) and FG-DA for the target interval. Only rows issued at or before T count (D3). FG-DA is issued 12–37 h before its target, so it is always available for leads up to 6 h.
2. **Form the differences** of each forecast from persistence. Persistence is the anchor because at short leads it is already close to the truth, and the other sources only say how far to move away from it.
3. **Fit weights per lead** by ridge least squares on the previous six months (targets known before the month starts), mapping those differences to the later error of persistence (D2).
4. **Predict** persistence plus the weighted differences, limited to 0 and the capacity basis.
5. **Evaluate** each month with weights from earlier months, the hold-out apart, with the error on identical intervals, the gain over the best open forecast, the share of months won, a bootstrap over days, and the ablation (D4).

Worked example (illustrative numbers, weights of the 60-minute row of V20: 0.51 for TV-KF, −0.12 for the background curve, 0.21 for FG-DA). Persistence 2 000 MW, TV-KF 2 300, background curve 2 600, FG-DA 2 800. Differences: +300, +600, +800. Combination = 2 000 + 0.51·300 − 0.12·600 + 0.21·800 = 2 000 + 153 − 72 + 168 = 2 249 MW. The filter and the day-ahead forecast agree that production is rising; the background curve is the most extreme, and a negative weight says that, when it is above the filter, the filter has usually already accounted for it.

```mermaid
flowchart LR
  A[Measured production] --> P[Persistence]
  W[ECMWF 100 m wind] --> K[TV-KF]
  W --> B[Background curve]
  F[FG-DA] --> C
  P --> C[Combination per lead]
  K --> C
  B --> C
  C --> E[Evaluation vs best open forecast]
  C --> S[Settlement in euros]
```

## Decisions and why

- **D1 — by lead, not by model.** Weights change smoothly but strongly with lead (FG-DA weight 0.09 at 15 min, 0.59 at 6 h, V20); one set of weights per lead costs 24 numbers a month. A shared model would blur that.
- **D2 — a linear combination around persistence.** It is explainable (a weight is a trust) and needs one tuning parameter. Rejected: gradient boosting (M4; non-linear gain unknown, harder to guard against leakage), a Kalman filter with the other forecasts as measurements (needs error covariances per lead; kept for the improvement phase), choosing the best source per lead (it is the baseline we want to beat). Cost: the fit minimises squared error while we report absolute error.
- **D3 — as-of.** The same rule as everywhere: issue time at or before the cycle, targets known before the training month. A missing input never becomes zero.
- **D4 — rolling origin, hold-out apart, day bootstrap.** Random cross-validation leaks through autocorrelation; a single split hides the season. The criterion is deliberately demanding: lower error on the test months and the hold-out, a bootstrap interval below zero, and (decided by the human on 2026-12-03) a saving in euros at 5 €/MWh above the better open forecast on both periods.
- **D6 — Fingrid's rolling forecast joins when history exists.** It has been collected since 2026-12-02 (V2) and cannot be replayed; until about March 2027 the combination is evaluated without it.
- **D7 — improvement after the combination.** The combination is the floor; changes to the sources are judged by whether they raise the combination's gain at some lead, not by their own error.

## How we know it works

- Unit tests on synthetic series: identical inputs give persistence, output limits hold, weights are per lead, a lead with too few rows is reported as unavailable, changing data after the cutoff changes neither weights nor forecasts.
- Evaluation tests on synthetic fixtures: identical intervals in every column, the best open forecast changes with the lead, an interval that includes zero is "not distinguishable", a lead that fails the criterion recommends the open forecast, a lower error with a higher euro cost is not recommended, and the euro saving of one quarter hour matches a hand calculation.
- The replay reproduces the numbers of V20 within 1 MW (task 1.3, 2.1).
- Settlement hand calculation of `fg-da+tv-blend` (task 2.2).
- **What would prove the approach wrong:** the hold-out gain over the best open forecast negative at a lead, or no gain in euros at the 60-minute lead at spread 5 €/MWh, or weights that jump between months so that the gain disappears with a shorter window (task 0.2).

## Limits and risks

- The numbers so far are replay: ECMWF 00 and 12 UTC runs only, so backgrounds are up to 12 hours old; live runs should do better, and the live evaluation is the real test (task 4.3).
- The hold-out is two autumn–winter months; it cannot separate a gain of 4–6 % from zero at 15 min and 6 h (V20). The test months (19, including a summer) can.
- MAE is not euros: since 2026-12-03 the euro saving at 5 €/MWh is part of the criterion, and the cost is signed (imbalance price by direction), so a lower error does not imply a lower cost (Results).
- Leads beyond 6 h need the replay forecasts extended (open question in the design).
- Persistence needs fresh measurements; if the observation lag grows, the short leads degrade (V16).
- Curtailment and negative prices move production without any wind change (V15); the combination learns an average of them, no more.

## What it enables next

- The improvement phase (σ_y grid, production-level-and-trend state, least-absolute-deviation fit, more inputs, Fingrid's rolling forecast) measured against a number to beat rather than against a single source.
- The M5 benchmark against Fingrid's rolling forecast with a stronger candidate.
- The early-warning classifier (M4) with the combination's error as a feature.

## Results

Spike V20 (`spikes/v20_horizon_blend.py`, replay 2025-06..2026-12, 19 test months, mean absolute error in MW; the best open forecast is persistence up to 90 minutes and FG-DA from 2 hours).

| Lead | Combination | Best open | Gain | Months won | 95 % interval of the daily difference (MW) |
|---|---|---|---|---|---|
| 15 min | 160 | 167 | +4.5 % | 17/19 | −10.2 … −5.2 |
| 60 min | 242 | 286 | +15.5 % | 18/19 | −51.5 … −38.2 |
| 120 min | 307 | 416 | +26.1 % | 18/19 | −125.0 … −92.3 |
| 180 min | 345 | 416 | +17.1 % | 17/19 | −86.2 … −56.8 |
| 360 min | 389 | 416 | +6.5 % | 14/19 | −38.9 … −14.8 |

Hold-out (two months): gain +5.5, +16.6, +24.5, +16.9 and +6.0 % at the same leads; the interval includes zero at 15, 30 and 360 minutes. Leave-one-out: persistence plus FG-DA alone gives +2.9, +9.5, +18.7 and +0.1 % at 15, 60, 120 and 360 minutes; without TV-KF +2.8, +9.4, +18.7, +0.7 %; without FG-DA +3.3, +12.4, +20.3, −11.4 %. TV-KF adds 1.7 points at 15 min, 6.1 at 60, 7.4 at 120 and 5.8 at 360; FG-DA 1.2, 3.1, 5.8 and 17.9; the background curve 0.4–2.3. **Window and ridge (task 0.2, `spikes/v20b_window_ridge.py`).** On the nine test months from February 2026 to October 2026, before the hold-out, the rule picked six months and a ridge of 0.001, which are the defaults. Windows of 3, 6 and 12 months and ridges from 0.0001 to 0.01 differ by less than 1 % in the selection score (0.876 to 0.883), and the ridge changes it in the fourth decimal. The hold-out, read after the choice, prefers twelve months by about 1.5 points at 60 minutes (18.7 % against 16.6 %); the rule does not allow switching on it, so this stays an open question for the next test months.

**The gain at 5 and 6 hours depends on the period.** With the chosen setting, the 7-day block interval of the daily difference excludes zero at every lead on the 19 test months from June 2025 (+4.4 % at 15 minutes to +6.5 % at 6 hours). On the nine months from February 2026 it excludes zero up to 4 hours and includes it at 5 hours (gain +4.0 %) and at 6 hours (+2.2 %). On the later nine months FG-DA is more accurate (393 MW against 417 MW at 6 hours) and the combination less so (384 against 389 MW), which leaves less room for the combination. The success criterion is therefore met at 15 minutes to 4 hours on both sets and at 5–6 hours only on the longer one. A lead that does not meet it keeps the open forecast (spec source-evaluation), and this is the case to watch when the live results arrive.

**Engine.** The rule that a training interval must be published before the month starts was corrected in the spike during this task (one interval per month and lead changed; no reported number moved). The combination is implemented in `engine/blend.py` and tested (weights recovered on a known relation, per-lead weights, output limits, too few rows, a gap is never a zero, leakage). The replay (`vahti blend --replay`) and the live run (`vahti blend`) are built. The replay on the store through 2026-12-14 (VM-synchronised copy) gives 588 247 replay combination rows, 207 monthly fits (198 available), 23 nowcast fit months; numbers at 60 minutes match V21 within about 1 MW on the test months. The live run scores the newest month with weights fitted before it. A cycle whose input is missing gets no combination (null), not a zero. Settlement variant `fg-da+tv-blend` is built (task 2.2). On `vm-tuulivahti`, `vahti-live.timer` runs every five minutes (`vahti nowcast` then `vahti blend`) since 2026-12-14 UTC; ECMWF on the VM was backfilled from 2025-01-01 before the full replay.

**Evaluation per lead (task 2.1, V21, `vahti blend --evaluate`).** The test months start when the training window is complete, August 2025 (15 months, 457 days), and the last two months are the hold-out. Mean absolute error in MW on identical intervals:

| Lead | Combination (test) | Better open (test) | Gain (test) | Day interval (MW) | Gain (hold-out) |
|---|---|---|---|---|---|
| 15 min | 163 | 170 (persistence) | +4.4 % | −10 … −4 | +5.5 % |
| 60 min | 246 | 291 (persistence) | +15.4 % | −52 … −38 | +16.6 % |
| 120 min | 313 | 428 (FG-DA) | +26.7 % | −133 … −94 | +24.5 % |
| 180 min | 352 | 428 (FG-DA) | +17.7 % | −92 … −58 | +17.0 % |
| 300 min | 389 | 428 (FG-DA) | +9.1 % | −53 … −24 | +9.0 % |
| 360 min | 398 | 428 (FG-DA) | +7.0 % | −43 … −16 | +6.1 % |

The megawatt part of the criterion holds at all nine leads (the euro part, added on 2026-12-03, changes the recommendation, see below). The 7-day block interval also excludes zero on the test months. The gain of the combination over FG-DA alone is what TV-KF and the background add to it: without FG-DA the combination is 6.8 % worse than FG-DA at 5 hours and 11.2 % worse at 6 hours, so FG-DA carries the long leads, and TV-KF carries the middle (leave-one-out, V21).

**The long-lead result is the weak point.** The V20 addendum (task 0.2) found the 5- and 6-hour gain not significant on the nine test months from February 2026; on the fifteen months from August 2025 it is significant. So it rests on the 2025 months, and the later months are where it is least certain. The live evaluation has to show it.

**Euros (task 2.3, V21, `vahti settle`).** National portfolio, lead 60 minutes, share of the FG-DA cost saved:

| Variant | Test months, 0 / 5 / 10 €/MWh | Hold-out, 0 / 5 / 10 €/MWh |
|---|---|---|
| Persistence | 63.4 / 39.6 / 15.8 % | 81.2 / 66.4 / 51.7 % |
| Combination (`fg-da+tv-blend`) | 53.9 / 36.4 / 18.9 % | 54.4 / 45.0 / 35.5 % |
| TV-KF | 50.1 / 31.0 / 11.8 % | 62.2 / 49.8 / 37.3 % |
| Background curve | −5.2 / −25.9 / −46.7 % | 24.7 / 11.0 / −2.7 % |

**Euro part of the criterion (decided by the human on 2026-12-03; `vahti blend --evaluate`, criterion spread 5 €/MWh).** A lead now recommends the combination only if it is better in MW and in euros, on the test months and on the hold-out, and the 95 % day interval of the euro gap on the test months lies above zero (the interval rule, decided by the human on the same day). The better open forecast in euros is the larger of zero (FG-DA alone) and the saving of FG-DA with the persistence correction. Share of the FG-DA settlement cost saved, and the euro gap in points (combination minus the better open forecast):

| Lead | Test: combination | Test: better open | Test: gap | Hold-out: combination | Hold-out: better open | Hold-out: gap | Recommended |
|---|---|---|---|---|---|---|---|
| 15 min | 60.9 % | 65.9 % | −5.0 | 67.7 % | 80.1 % | −12.5 | persistence |
| 30 min | 52.5 % | 58.1 % | −5.6 | 59.6 % | 76.4 % | −16.7 | persistence |
| 60 min | 36.4 % | 39.6 % | −3.2 | 44.9 % | 66.4 % | −21.4 | persistence |
| 90 min | 24.5 % | 22.7 % | +1.8 | 34.4 % | 55.4 % | −21.0 | persistence |
| 120 min | 16.0 % | 7.4 % | +8.6 | 26.3 % | 43.7 % | −17.4 | FG-DA |
| 180 min | 6.6 % | 0.0 % | +6.6 | 15.0 % | 19.5 % | −4.5 | FG-DA |
| 240 min | 2.0 % | 0.0 % | +2.0 | 9.3 % | 0.0 % | +9.3 | FG-DA |
| 300 min | −1.2 % | 0.0 % | −1.2 | 6.0 % | 0.0 % | +6.0 | FG-DA |
| 360 min | −3.9 % | 0.0 % | −3.9 | 4.4 % | 0.0 % | +4.4 | FG-DA |

No lead meets every condition. At 240 minutes the point estimate on the test months is +2.0 points, but the 95 % day interval runs from −10.3 to +11.3 points (report; V23 by target day gives −10.0 to +11.3); on the hold-out it runs from −64.5 to +14.2. The euro gap is not distinguishable from zero at any lead on either period, so under the interval rule the open forecast is recommended at every lead. Up to two hours the combination has the lower error in MW but a lower euro saving than persistence on the hold-out (November–December 2026), and at 15–60 minutes on the test months as well. The MW result is unchanged: the combination is published at every lead, and the recommendation says which open forecast to use, because the criterion is not met at any lead.

The sign of the errors matters for euros and not for MAE. At 60 minutes on the test months the combination has 15 % less imbalance volume than persistence (2.70 against 3.19 million MWh) and 26 % less intraday volume (4.0 against 5.4 million MWh), but a higher imbalance cost (49.6 against 38.2 million EUR), because the imbalance price depends on the direction of the deviation. The signed-error analysis (V23) explains where the cost comes from: the combination's monthly bias has the sign of FG-DA's in 15 of 17 months, at about a fifth of its size where FG-DA's bias is large, while persistence's bias stays within ±12 MW. The euro cost follows the signed bias times the price spread, which MAE does not see. V24 (step 2, spike only) tested inheritance and a trailing 30-day bias correction. Monthly combination bias tracks FG-DA's (correlation 0.79 to 0.97 per lead; sign agreement 82–94 %); the slope on FG-DA's monthly bias is above the mean FG-DA weight at every lead, so a shared monthly driver is plausible as well as weight pass-through. Adding the trailing bias term improves MW gain on test and hold-out but lowers the euro gap on the test months at every lead and raises it on the hold-out; no lead gets a 95 % day interval above zero. Not adopted; the criterion and the combination formula are unchanged. The 60-minute test value agrees with `vahti settle` (39.6 and 36.4 %); on the hold-out it differs by 0.1 point (44.9 against 45.0), because `settle` takes the latest issue at least 60 minutes before delivery and the evaluation the row at exactly the lead.

**Live operation (tasks 1.4 and 4.3).** Live rows are stored with `replay = false` in `data/nowcast/blend/forecasts.parquet` and are not fed into `vahti blend --evaluate` (replay rows only). As of the store copied from the VM on 2026-12-14:

| Label | First live cycle (UTC) | Live blend rows | Live issue cycles | Scored MAE vs open |
|---|---|---|---|---|
| VM `vahti-live` | 2026-12-14 20:30 | 18 (two cycles, nine leads each) | 2 | `vahti blend --evaluate-live` reports zero scored leads until `actual_mw` is known (targets still in the future at issue) |

The replay recommendation table above is unchanged. Live MAE is written by `vahti blend --evaluate-live` to `reports/blend_live_evaluation.md` and `data/nowcast/blend/live_evaluation.parquet`; do not mix live rows into `vahti blend --evaluate`.

**API and UI (tasks 4.1–4.2).** `GET /api/v1/horizon` serves the evaluation tables in `data/nowcast/blend/` and counts live versus replay rows in `forecasts.parquet`. Page `web/horizon.html` is linked from the nav; UI tests pass in `tests/test_api.py`.

**Deviations.** The test months start in August 2025, not June (V20): the full training window is required so that no month is fitted on less than six months. The results of V20 on June 2025 onwards were reported with partial windows. After syncing the VM store, per-lead gains on the test months move slightly (for example +4.9 % at 15 min, +15.9 % at 60 min in `reports/blend_evaluation.md`); the criterion outcome is unchanged (open forecast recommended at every lead).

**Improvement phase (task 3, closed without default changes).** σ_y grid below 0.01 not re-run (V25): M6 already chose 0.02; no config change. Short-horizon state spike V22 recorded, not implemented (human 2026-12-03). LAD and seasonal bias: V24 tested trailing bias only; ridge combination kept. Extra inputs one-by-one not run (V26); V20 leave-one-out already guides which inputs matter. `wind_fcst_fg_rt`: collect until about 2027-03-02, then live ablation only (D6).

Not done: a stable live MAE table with many cycles (4.3, sample size); optional manual browser check of `horizon.html` (4.2).

## Glossary

- **Ablation** — the same evaluation with one input removed.
- **Best open forecast** — the better of persistence and FG-DA at a lead.
- **Ridge** — least squares with a small penalty on the weights so that correlated inputs do not produce extreme weights.
- **Bootstrap over days** — resampling whole days with replacement to see how much the average difference would vary.
- **Hold-out** — the last months, not used to choose any setting, reported separately.
