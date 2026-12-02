# Delta for wind-nowcast

## Purpose

Turn the analysed wind into hub-height wind, national wind production and a 10-minute to 4-hour nowcast of the deviation from Fingrid's rolling forecast, plus early-warning signals for ramps, imbalance direction and balancing-price spikes.

## ADDED Requirements

### Requirement: Hub-height profile
Stage A SHALL output hub-height wind speed and direction per wind cluster every cycle, with an uncertainty estimate.

#### Scenario: Stable night
- **WHEN** surface wind is weak and stability proxies indicate an inversion
- **THEN** stage A can output hub-height wind substantially above the surface-based estimate, as learned from soundings

#### Scenario: Training truth
- **WHEN** stage A is trained
- **THEN** sounding winds at 100–200 m are the target and evaluation uses held-out launches

### Requirement: Power conversion
Stage B SHALL convert cluster hub-height winds into national production using registry capacities valid at each timestamp.

#### Scenario: Known outage
- **WHEN** a UMM message published before the cycle reports a park unavailable
- **THEN** that park's capacity is excluded from the conversion for the outage period

### Requirement: Deviation nowcast
The nowcast SHALL predict the deviation of actual production from the latest Fingrid rolling forecast issued before the cycle, for horizons 10 minutes to 4 hours at 15-minute resolution, with P10, P50 and P90.

#### Scenario: Output per cycle
- **WHEN** a cycle completes
- **THEN** `nowcast_mw` and `deviation_vs_fg_rt` for all horizons are stored with `issued_at_utc` and input flags

### Requirement: Model ladder gating
A model step SHALL be adopted only if it beats the previous step on rolling-origin validation in both MAE of the deviation and ramp critical success index.

#### Scenario: Neural model not better
- **WHEN** the neural model does not beat boosting
- **THEN** boosting remains the production model and the result is recorded

### Requirement: Early-warning outputs
Each cycle SHALL output `ramp_prob` (with direction and expected arrival), `forecast_break_flag`, `imbalance_direction_prob` (up, none, down per 15-minute step 15–120 minutes ahead) and `price_spike_prob`.

#### Scenario: Approaching front
- **WHEN** the analysis shows a strong-wind feature arriving at clusters holding most capacity within 2 hours
- **THEN** `ramp_prob` rises and the expected arrival time is reported

### Requirement: Ablation variants
The engine SHALL run variants TV-NS (no satellite inputs), TV-AMV (AMVs only) and TV-FULL (AMVs and own vectors) on identical other inputs, each storing outputs under its own key.

#### Scenario: Parallel variants
- **WHEN** a cycle runs with all variants enabled
- **THEN** three sets of outputs with the same `issued_at_utc` are stored
