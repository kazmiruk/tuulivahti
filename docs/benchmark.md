# Benchmark reference

## Competitors

| ID | Forecast | Source |
|---|---|---|
| FG-DA | Fingrid day-ahead wind forecast | 246 |
| FG-RT | Latest Fingrid rolling forecast issued before each cutoff | 245 snapshots |
| PERS | Persistence of latest actual and of current deviation from FG-RT | 181 / 75 |
| EC | ECMWF-only through stages A/B | own |
| TV-NS | Engine without satellite inputs | own |
| TV-AMV | Engine with EUMETSAT AMVs only | own |
| TV-FULL | Engine with AMVs and own vectors | own |

Main comparison: TV-FULL vs FG-RT. TV-NS and TV-AMV isolate what satellites, and own vectors, add.

## Metrics

1. Accuracy by horizon (10, 30, 60, 120, 240 min): MAE, RMSE as % of capacity (268); skill vs FG-RT; quantile calibration.
2. Ramp detection: events from actuals (≥10% of capacity in 60 min); POD, FAR, CSI.
3. Lead-time gain (headline): detection time = earliest `issued_at_utc` at which a competitor forecast ≥50% of the ramp magnitude with correct sign for the event window; gain = detection(FG-RT) − detection(TV-FULL). Report distribution, median, share > 0 / 30 / 60 min, one-sided detections.

![Lead-time concept](images/lead-time-concept.svg)

*Detection times of both forecasts for one ramp and the resulting 45-minute gain (illustrative data).*
4. Revision anticipation: correlation and sign agreement between `deviation_vs_fg_rt` and the subsequent FG-RT change for the same target.
5. Early warning: ROC AUC, Brier, precision at fixed recall for imbalance direction and price spikes, vs a Fingrid-only classifier.
6. Euros: settlement variants, overall and ramp periods, spreads 0/5/10 €/MWh.

## Protocol

Rolling origin; untouched final hold-out; strata (season, daylight/dark, clear/cloudy, frontal/non-frontal, regime); block bootstrap by day (1 000 resamples); headline claims only with ≥3 months live and ≥30 ramps.

![Rolling origin](images/rolling-origin.svg)

*Models are always trained on the past only; the final period stays untouched until the report.*

![Bootstrap by day](images/bootstrap-by-day.svg)

*With correlated 15-minute errors, resampling intervals understates uncertainty several-fold; resampling whole days matches the true spread.*

## Data availability

- FG-DA, PERS: full history immediately.
- FG-RT: from first snapshot (start day 1).
- TV-* replay: as far back as AMV/FCI archives and an as-of background allow; live evaluation is the reference.

## Report layout

1. Headline: median lead-time gain, share of ramps detected earlier, skill vs FG-RT by horizon, euros per MW per year.
2. Accuracy by horizon chart.
3. Ramp table and lead-time distribution.
4. Day in the life of the 5 costliest days: actual, FG-DA, FG-RT snapshots, TV-FULL P10/P90, imbalance and day-ahead prices, cumulative cost.
5. Satellite panel for those days: AMVs and own vectors, residual field, arrival estimates 1–4 h before the ramp.
6. Early-warning performance.
7. Ablation TV-NS / TV-AMV / TV-FULL.
8. Limitations (see vision.md, honest framing).
