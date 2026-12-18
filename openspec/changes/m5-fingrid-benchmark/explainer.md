# Explainer: M5 — Benchmark against Fingrid and report

## Summary

M5 answers the project's question with numbers: do satellite-informed nowcasts detect wind deviations earlier than Fingrid's rolling forecast, by how many minutes, and what is that worth in euros? It compares Fingrid's forecasts, simple baselines and the engine's variants on stored, as-of-correct forecasts, adds uncertainty intervals, and publishes a report that includes its own limitations — and a negative result if that is what the data shows.

## The problem

Forecast comparisons are easy to get wrong in ways that flatter the author:

1. **Leakage** — using information from after the forecast moment (e.g. Fingrid's overwritten history, reanalysis inputs).
2. **Averages hide events** — a model can match Fingrid on average and still be useless on the hours that cost money, or vice versa.
3. **Cherry-picking** — choosing a calm month, or the best of many model variants, after seeing results.
4. **False precision** — 15-minute errors within a day are strongly correlated; treating 96 intervals per day as independent can make uncertainty look up to ~10 times smaller than it is (√96 ≈ 10).

## Key concepts

- **Competitors** — FG-DA, FG-RT, PERS (persistence), EC (ECMWF-only), TV-NS, TV-AMV, TV-FULL.
- **Cutoff** — the issue moment of a forecast; all competitors are compared at the same cutoffs.
- **Lead-time gain** — how much earlier TV-FULL detects a ramp than FG-RT.
- **Rolling origin** — fit on the past, test on the next window, move forward.
- **Hold-out** — a final period nobody looks at until the report.
- **Block bootstrap by day** — resample whole days to estimate uncertainty while respecting within-day correlation.

## How it works

1. **Read stored forecasts only.** Both Fingrid's snapshots and our outputs carry `issued_at_utc`. For each cutoff, each competitor contributes the latest forecast issued at or before it. Nothing is recomputed with later data. Replayed periods are reported separately from live ones.
2. **Accuracy by horizon.** MAE and RMSE as a percentage of capacity at 10, 30, 60, 120 and 240 minutes; skill vs FG-RT = 1 − MAE(TD) / MAE(FG-RT); quantile calibration.
3. **Ramps and lead time.** Ramps are found in actual production (≥10% of capacity within 60 minutes). A competitor *detects* a ramp at the earliest issue time at which it forecast at least half of the ramp's magnitude, with the right sign, for the ramp window. Half, not all: a forecast that sees most of a ramp early is useful; requiring 100% would reward only last-minute forecasts.

   **Example timeline.** A front makes production drop 1 200 MW between 10:30 and 11:30. TV-FULL first forecasts a drop of ≥600 MW for that window in its 09:20 cycle; FG-RT first shows it in its 10:05 update. Lead-time gain = 45 minutes. The report gives the distribution over all ramps: median gain, share with gain > 0, > 30 and > 60 minutes, and ramps only one side saw.

   ![Lead-time concept](/docs/images/lead-time-concept.svg)

   *The example timeline: TV-FULL crosses the 50% threshold at 09:20, FG-RT at 10:05.*
4. **Anticipating official revisions.** If at 12:00 we predict Δ(14:00) = −400 MW and at 13:00 Fingrid revises its 14:00 value down by 300 MW, the signs agree and the sizes correlate. Across many cycles this measures whether we systematically see what Fingrid will see later.
5. **Early warning against a Fingrid-only baseline.** The same classifier for imbalance direction and price spikes is trained twice: with our Δ and with FG-RT information only. The difference in AUC (e.g., illustratively, 0.72 vs 0.68) with a bootstrap interval is the value of our wind signal for market timing.
6. **Euros.** The settlement calculator from M0 values each correction source on top of the same day-ahead position: FG-DA alone, + FG-RT corrections, + TV-NS, + TV-AMV, + TV-FULL, and a perfect forecast. Results are shown overall and for ramp periods only, at intraday spreads of 0, 5 and 10 €/MWh.
7. **Statistics.**
   - Rolling origin with an untouched final hold-out.

   ![Rolling origin](/docs/images/rolling-origin.svg)

   *Train only on the past, test on the next window, keep a final hold-out untouched.*
   - Strata: season, daylight vs dark, clear vs cloudy over clusters, frontal vs non-frontal, market regime.
   - Block bootstrap by day, 1 000 resamples, for every headline number.

   ![Bootstrap by day](/docs/images/bootstrap-by-day.svg)

   *Resampling 15-minute intervals makes uncertainty look several times smaller than it really is.*
   - Minimum sample for headline claims: 3 months of live data and at least 30 ramps. With fewer ramps, the interval on the median lead-time gain spans tens of minutes and says little; the report is then marked "preliminary".
8. **Report.** Headline numbers; accuracy by horizon; ramp table and lead-time distribution; the five costliest days with forecasts, prices and cumulative cost; a satellite panel for those days (vectors, residual field, arrival estimates 1–4 hours before the ramp); early-warning performance; ablation; limitations.

## Decisions and why

### Lead-time gain as the headline
- **Chosen:** median lead-time gain on ramps.
- **Alternatives:** MAE or RMSE as headline.
- **Why they lose:** average accuracy is dominated by calm periods where nobody needs a better forecast; balancing value is in seeing changes first.
- **What it costs us:** a definition (50% of magnitude) that must be justified; we report sensitivity to 30% and 70% as well.

### Fingrid-only baseline for early warning
- **Chosen:** same model, two input sets.
- **Alternatives:** compare against a naive base rate.
- **Why they lose:** beating a base rate is easy; beating what any market participant can do with free Fingrid data is the relevant bar.

### Block bootstrap by day
- **Chosen:** resample days.
- **Alternatives:** resample intervals; analytical intervals.
- **Why they lose:** both ignore within-day correlation and produce intervals that are far too narrow.

### Publish negative results
- **Chosen:** the report is generated whatever the outcome.
- **Why:** "satellites add nothing over Finland at this latitude" is a useful finding for the community and for whoever considers building this commercially.

## How we know it works

- Unit tests with synthetic forecasts where the true lead-time gain is known.
- A check that every competitor uses only rows issued before each cutoff.
- The report refuses to build without the limitations section.
- **What would prove the hypothesis wrong:** a median lead-time gain whose interval includes zero or is negative; TV-FULL not better than TV-NS; no AUC gain over the Fingrid-only classifier. Any of these is reported plainly.

## Limits and risks

- Calm seasons yield few ramps → run through winter; report counts and intervals.
- Fingrid may change its forecast method mid-evaluation → detect level shifts in FG-RT error and split the period.
- Costs are hypothetical and national → stated in every report.
- Replay results depend on archive availability → kept separate from live results.

## What it enables next

- A public report and article with reproducible numbers.
- Battery strategy backtests that use the early-warning signals.
- Extension to Swedish and Estonian zones with the same benchmark.

## Results

### Preliminary replay slice (2026-12-19)

`vahti benchmark --evaluate` on the VM pull (2026-12-19): **PRELIMINARY** (1 live FG-RT month; 358 ramp events on actuals). Overlap window where FG-RT snapshots exist (~1.6k quarters/lead): at **15 min** MAE **1.93 %** cap (FG-RT) vs **2.00 %** (TV-KF replay) vs **2.09 %** (persistence). Lead-time gain table empty so far — FG-RT history starts Dec 2026; TV-KF replay issued times do not yet detect ramps under the 50 % rule. TV-NS/TV-AMV/TV-FULL pending M4. Report: `reports/fingrid_benchmark.md`.

## Glossary

- **AUC** — area under the ROC curve; 0.5 is random, 1.0 is perfect ranking.
- **Brier score** — mean squared error of probability forecasts.
- **CSI** — critical success index: hits / (hits + misses + false alarms).
- **Skill score** — 1 − error of model / error of reference.
