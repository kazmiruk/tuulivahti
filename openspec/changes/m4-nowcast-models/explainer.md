# Explainer: M4 — Profile, power and nowcast models

## Summary

M4 turns the analysed wind field from M3 into the things a market participant cares about: wind at turbine height, national wind production, and a 10-minute to 4-hour forecast of how far actual production will deviate from Fingrid's rolling forecast. On top of that it issues early warnings — ramps, forecast breaks, likely direction of system imbalance and balancing-price spikes — every 10 minutes.

## The problem

M3 tells us wind at 10 m and at cloud level. Turbines sit in between, at 100–200 m, and the relation between the levels changes with the weather. Production then depends on wind in a strongly non-linear way, and the official forecast already captures most of what is predictable. Value exists only in what the official forecast misses, and only if we see it in time to act.

## Key concepts

- **Wind profile and stability** — how wind speed grows with height. In well-mixed daytime air the growth is modest; on a clear, cold night the air near the ground decouples and the wind above can be much stronger than at 10 m.
- **Power law** — a common approximation: U(z) = U_ref × (z / z_ref)^α. α ≈ 0.14 is the textbook neutral value; stable nights over land often show α of 0.3–0.5 (typical literature ranges, to be fitted on Finnish soundings).
- **Power curve** — turbine output versus wind speed: zero below cut-in (typically ~3 m/s), roughly cubic growth up to rated speed (typically ~11–13 m/s), flat at rated power, shut-down above cut-out (typically ~25 m/s).
- **Deviation target** — actual production minus Fingrid's latest rolling forecast (FG-RT) issued before our cycle.
- **Quantiles P10/P50/P90** — values the outcome should fall below 10%, 50% and 90% of the time.
- **Ramp** — production change of at least 10% of capacity within 60 minutes (configurable).
- **mFRR dominating direction** — whether Fingrid activated more up- or down-regulation in a 15-minute period (dataset 369).

## How it works

```mermaid
flowchart LR
  AN[Analysis: S and L winds, variance] --> A[Stage A: hub-height wind per cluster]
  EC[ECMWF 100 m, temperatures] --> A
  A --> B[Stage B: national production]
  REG[Registry capacity, UMM outages] --> B
  B --> N[Nowcast: deviation from FG-RT, 10 min–4 h]
  FGRT[Latest FG-RT, recent actuals] --> N
  N --> W[Early warning: ramps, breaks]
  N --> M[Market classifier: imbalance direction, price spikes]
  CTX[Consumption forecast, flows, calculated imbalance] --> M
```

1. **Stage A — hub height.** Why stability decides everything — example: 4 m/s measured at 10 m. With α = 0.14, wind at 150 m ≈ 4 × 15^0.14 ≈ 5.8 m/s. With α = 0.4 (stable night) it is ≈ 4 × 15^0.4 ≈ 11.8 m/s — double. A model that ignores stability is wrong by a factor of two on exactly the nights when the official forecast may also be uncertain.

   ![Wind profile](/docs/images/wind-profile.svg)

   *Same 4 m/s at 10 m, three stability regimes: 5.8, 7.9 or 11.8 m/s at 150 m.* Stage A starts with a power law whose exponent depends on stability proxies (2 m temperature and its trend, gust factor relative to mean wind, cloud cover, hour, season), fitted on FMI soundings at 100–200 m; a gradient-boosting model then learns what the formula misses, using the analysed L-layer wind as an upper anchor when clouds exist.
2. **Stage B — megawatts.** Each cluster's hub-height wind goes through a learned power curve, multiplied by the cluster's capacity valid at that time, minus capacity reported unavailable in UMM messages published before the cycle. Curtailment features (e.g. negative day-ahead prices) let the model learn when parks deliberately produce less.

   **Why the power curve concentrates value.** In the cubic region, a 10% wind error at 8 m/s is roughly a third of extra power error: 1.1³ ≈ 1.33, and 35% on the generic curve in the figure. Above rated speed the same wind error costs nothing. So the engine's value is concentrated in mid-range winds and in transitions — ramps.

   ![Power curve](/docs/images/power-curve.svg)

   *Top: generic power curve. Bottom: percent power error per percent wind error — about 3 between cut-in and rated, zero above rated.*
3. **Nowcast.** We predict the deviation Δ = actual − FG-RT, not production itself.

   **Example.** At 12:00 FG-RT says 3 000 MW for 14:00. Our cycle sees an area of weaker winds behind a front 110 km upwind of the coastal cluster, moving at 15 m/s — it arrives in about 2 hours (110 000 m ÷ 15 m/s ≈ 7 300 s). The model predicts Δ(14:00) = −400 MW (P10 −700, P90 −100). If at 13:00 Fingrid revises to 2 700 MW, we were an hour early; if actual is 2 600 MW, we were also right in size.

   ![Nowcast deviation](/docs/images/nowcast-deviation.svg)

   *A nowcast issued at 12:00: Fingrid's forecast, our P50 and P10–P90, and the actual known later (illustrative data).*

   Predicting Δ is more data-efficient than predicting production: Fingrid's forecast already explains most of the variance, and the target directly measures what we add.
4. **Model ladder.** Each step is kept only if it beats the previous one on rolling-origin validation, in both MAE of Δ and ramp detection skill:
   1. persistence of the current deviation;
   2. kinematic: move the analysed field forward with the wind and convert with stages A/B — no learning;
   3. gradient boosting per horizon with quantile outputs;
   4. a neural model on superob grids — only if it beats step 3.

   Why not start with a neural network: with half-hourly AMVs there are about 17 500 slots per year — tens of thousands of training examples for one national target, small for deep models and easy to overfit. Boosting is the honest baseline.
5. **Early warning.** Every cycle publishes:
   - `ramp_prob` with direction and expected arrival time;
   - `forecast_break_flag` when expected |Δ| exceeds 5% of capacity within 2 hours;
   - `imbalance_direction_prob` — probabilities of up / none / down dominance per 15 minutes, 15–120 minutes ahead;
   - `price_spike_prob` — probability that |imbalance price − day-ahead price| exceeds the 95th percentile of the last 90 days.

   The last two come from a second-stage classifier that combines our Δ with market context: consumption forecast, calculated imbalance, interconnector flows, time of day.

   **Why this matters to a battery optimiser (example).** If at 13:00 the system shows a 70% chance of up-regulation dominance and a price spike between 14:00 and 14:30, the operator can keep charge available instead of committing it elsewhere. Our job is to deliver the probability early and calibrated; what to do with it is the user's strategy.
6. **Ablation variants.** The same pipeline runs three times per cycle: TV-NS (no satellite inputs), TV-AMV (EUMETSAT vectors only), TV-FULL (plus own vectors). Without TV-NS we could not claim that satellites, rather than stations and recent actuals, produced any gain.

## Decisions and why

### Two stages (profile, power) before the nowcast
- **Chosen:** explicit hub-height and power stages, with an end-to-end model as control.
- **Alternatives:** end-to-end from features to production.
- **Why they lose:** end-to-end may be as accurate but cannot be inspected or mapped, and has no use for soundings.
- **What it costs us:** two models to maintain; if end-to-end clearly wins, we switch and record it.

### Target = deviation from FG-RT
- **Chosen:** Δ = actual − FG-RT.
- **Alternatives:** predict production; predict deviation from FG-DA.
- **Why they lose:** production wastes model capacity on what Fingrid already knows; FG-DA is a day old by the afternoon.
- **What it costs us:** dependency on our FG-RT snapshots; no FG-RT history before M0 started.

### Gated model ladder
- **Chosen:** persistence → kinematic → boosting → neural, each gated.
- **Alternatives:** start with the most expressive model.
- **Why they lose:** without baselines, no way to know whether complexity helps; overfitting risk with tens of thousands of samples.
- **What it costs us:** time spent on simple models that may be replaced.

## How we know it works

- Stage A: held-out soundings, error at 100–200 m, split by stable vs mixed conditions.
- Stage B: production error against Fingrid 75, by cluster-weather regime.
- Nowcast: rolling-origin MAE of Δ per horizon, quantile calibration (P10 should be exceeded about 90% of the time), ramp critical success index.
- Early warning: AUC and Brier score against the same classifier without our Δ (full comparison in M5).
- **What would prove it wrong:** the kinematic and boosting steps never beat persistence of the current deviation; or TV-FULL is not better than TV-NS.

## Limits and risks

- Few soundings → physics-first stage A; indirect validation through production.
- Rare events (ramps, spikes) → class-imbalance-aware metrics and calibration.
- Curtailment and outages not reported → appear as model errors; flagged in analysis.
- Fingrid may change its forecast method → monitored as level shifts in FG-RT error (M5).

## What it enables next

- M5 benchmarks every output against Fingrid and in euros.
- Later: battery strategy backtests using the early-warning signals.

## Results

To be filled after implementation.

## Glossary

- **α** — power-law exponent of the wind profile.
- **Cut-in / rated / cut-out** — wind speeds where a turbine starts, reaches full power, and stops.
- **Δ** — deviation of actual production from FG-RT.
- **Rolling origin** — training only on data before each test window, then moving forward.
- **TV-NS / TV-AMV / TV-FULL** — engine without satellites / with EUMETSAT vectors / with EUMETSAT and own vectors.
