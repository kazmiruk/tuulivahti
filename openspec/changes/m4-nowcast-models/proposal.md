# Proposal: M4 — Profile, power and nowcast models

## Why

The analysis gives wind at cloud level and near the surface. Value appears only when it is turned into hub-height wind, production, and a correction to the official forecast that arrives earlier than Fingrid's own updates — plus early-warning signals for ramps, imbalance direction and balancing-price spikes.

## What Changes

- Stage A: hub-height profile model per wind cluster.
- Stage B: power model from cluster hub-height wind to national production.
- Nowcast of the deviation from Fingrid's rolling forecast, 10 minutes to 4 hours, with quantiles.
- Early-warning outputs: ramp probability, forecast-break flag, imbalance-direction and price-spike probabilities.
- Model ladder with gating, and ablation variants TV-NS, TV-AMV, TV-FULL.

## Capabilities

New:
- `wind-nowcast`

## Impact

- Training jobs (CPU); optional GPU only if step 4 of the ladder is pursued.

## Depends on verification items

V6 (soundings for stage A training).

## Out of scope

Benchmark report (M5); battery strategy backtest (later).
