# Design: M4 — Nowcast models

## Decisions

### D1. Two stages before the nowcast
- Stage A: hub-height wind per cluster from analysed S and L winds, ECMWF 100 m wind, stability proxies (2 m temperature and trend, gust factor, cloud cover, hour, season), analysis variance. Start with a power-law/log profile with stability-dependent exponent fitted on FMI soundings; then boosting on residuals.
- Stage B: capacity-weighted cluster winds → national production, learned on Fingrid dataset 75; ERA5 pretraining allowed (not as-of); curtailment and UMM outages as inputs/masks.
- Alternative: end-to-end model from analysis features to production. Kept as a control; two-stage is preferred if not worse, because it is explainable and mappable.

### D2. Target = deviation from Fingrid's rolling forecast
- Δ(t+h) = actual − latest FG-RT issued before the cycle, h = 10 min … 4 h at 15-minute resolution.
- Why: more data-efficient than predicting production; directly measures added value over the official forecast.

### D3. Model ladder with gating
1. Persistence of current deviation.
2. Kinematic: advect analysed fields to clusters, convert with stages A/B.
3. Gradient boosting per horizon with quantile outputs (P10/P50/P90).
4. Neural model on superob grids (small CNN or set-based) — only if it beats step 3.
- A step is kept only if it beats the previous one on rolling-origin validation (MAE on Δ and ramp CSI).

### D4. Early warning
- Ramp: ≥10% of capacity within 60 minutes (configurable).
- Forecast break: expected |Δ| above 5% of capacity within 2 hours.
- Imbalance direction: target Fingrid dataset 369 (mFRR dominating direction) per 15 minutes, 15–120 minutes ahead.
- Price spike: |imbalance price − day-ahead price| above the 95th percentile of the last 90 days.
- Second-stage classifier combines Δ estimates with market context (consumption forecast, calculated imbalance, interconnector flows, time).

## Risks

- Few soundings for stage A; mitigated by physics-based form and indirect validation via stage B.
- Class imbalance for spikes and ramps; use appropriate metrics and calibration.
