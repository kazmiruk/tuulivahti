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

## Settlement

`vahti settle` (`src/tuulivahti/settle.py`, defaults in `config/settle.yaml`) values forecasts in euros. Per 15-minute interval, with power in MW and energy in MWh (MW × 0.25 h):

- `Q_da` = day-ahead position, from the variant's day-ahead forecast as it stood at 12:00 Helsinki on D-1;
- `Q_id` = (latest correction forecast issued at least the lead time, default 60 min, before the start of the interval − `Q_da`) × 0.25; no eligible correction means no trade, `Q_id` = 0;
- `Δ = Q_actual − Q_da − Q_id`;
- `C = Δ × (P_da − P_imb) + fee × |Δ| + spread × |Q_id|`.

`fee` is eSett's imbalance fee (1.15 €/MWh, V13). The last term is the price of trading corrections at `P_da ∓ spread` (sell below, buy above the day-ahead price) instead of at `P_da`: comparing revenue `Q_da·P_da + Q_id·(P_da ∓ spread) + Δ·P_imb` with the revenue of a perfect forecast, `Q_actual·P_da`, gives exactly this `C`. Without corrections the term vanishes and `C` is the formula of the settlement spec.

Hourly prices and capacity are repeated in each of their quarter hours (derived table; raw data stay native). Intervals without day-ahead price, imbalance price, actual production or day-ahead forecast (for a park also capacity) are excluded for all variants and counted by reason. The perfect forecast (`Q_da = Q_actual`) costs 0. "Share of the saving captured" is `(C_baseline − C_variant) / C_baseline`, the baseline being the first listed variant (`fg-da` by default). A virtual park of N MW scales actual, `Q_da` and `Q_id` by N / `wind_capacity_fcst_basis`; cost per MW and year uses the park size, or the mean capacity for the national fleet, and 8 766 h per year.

Costs are hypothetical: real portfolios trade on their own forecasts and positions. Intraday prices are not open data, hence the assumed spread.

## M8 virtual battery (imbalance-only research)

`vahti imbalance --evaluate` (`engine/imbalance_direction.py`, `config/imbalance.yaml`) values a **hypothetical** 1 MW battery that trades **only at the imbalance price** (no day-ahead or intraday positions). Each 15-minute step: choose charge, idle or discharge up to `power_mw × 0.25` MWh subject to state-of-charge limits and round-trip efficiency; settlement at the realised `P_imb` for the quarter; subtract eSett imbalance fee on absolute energy and a configurable degradation €/MWh on throughput. Net result is reported in €/MW/year (nameplate power). The **model policy** may use a hard class prediction (`hgb`) or a **probability threshold** (`hgb_thresh`) tuned on training months only (`policy_threshold_grid`); idle when neither spread sign clears the threshold. Sensitivity tables vary fee (× default from `settle.yaml`) and degradation. Price impact and regulatory permission to run the strategy are **not** modelled (V29).

Nowcast variants (M6): `fg-da+tv-kf` takes the median of the TV-KF nowcast (series `nowcast_tvkf`, one row per cycle and lead, written by `vahti nowcast`) as the correction forecast; `fg-da+bg-curve` takes the ECMWF background wind through the fleet power curve (`nowcast_bgcurve`) as the correction, to show what the filter adds over the background; `fg-da+persistence` takes the newest measured national production held constant (`nowcast_persist`), the simplest correction a trader could make and therefore the bar the filter has to clear. `fg-da+tv-blend` (M7) takes the horizon combination at the 60-minute lead (series `nowcast_blend`, written by `vahti blend`): persistence plus weighted differences of the open forecasts, weights fitted on earlier months only (`docs/verification.md` V20, V21). All of these are valued with the same formula, lead time (default 60 min, must be one of `store_leads_min`) and spread. Replay rows carry `quality_flag = replay` and are never mixed with live rows in a table or in a headline; the replay's last two months are the hold-out that parameters were never tuned on. The ECMWF archive used by the replay holds only the 00 and 12 UTC runs, so a replayed background is on average older than a live one; replay savings are therefore a conservative estimate of live savings, not evidence of live performance. Where the replay has gaps (months without ECMWF runs), `vahti settle` lets the missing correction mean no trade, as for any variant; the API and the savings page set `require_corrections`, which excludes an interval for all variants when any variant has no correction (reason `missing_correction`, counted in the response), so the totals are not diluted by intervals in which the nowcast did not exist.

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

## M0 showcase limitations (report v0)

The static showcase (`vahti report --showcase fg-da`, `reports/showcase_fg_da.html`) values **FG-DA only**
(no intraday correction): costs are **hypothetical** on the national fleet; park-level portfolios would see
larger errors. Intraday trades use day-ahead ± spread, not continuous intraday prices. FG-RT enters the
benchmark only from the first snapshot; FG-DA revisions are monitored via V2. Figures
`/docs/images/showcase-monthly.svg` and `/docs/images/showcase-top-days.svg` come from stored data when
`reports/showcase_fg_da_metrics.json` exists (regenerate after `vahti report` and `make_figures.py`).

## Report layout

1. Headline: median lead-time gain, share of ramps detected earlier, skill vs FG-RT by horizon, euros per MW per year.
2. Accuracy by horizon chart.
3. Ramp table and lead-time distribution.
4. Day in the life of the 5 costliest days: actual, FG-DA, FG-RT snapshots, TV-FULL P10/P90, imbalance and day-ahead prices, cumulative cost.
5. Satellite panel for those days: AMVs and own vectors, residual field, arrival estimates 1–4 h before the ramp.
6. Early-warning performance.
7. Ablation TV-NS / TV-AMV / TV-FULL.
8. Limitations (see vision.md, honest framing).
