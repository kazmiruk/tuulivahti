# Delta for wind-analysis

## Purpose

Produce, every 10 minutes, an analysed wind field over Finland by correcting the latest ECMWF background with satellite and surface observations, with uncertainty, degraded modes and deterministic replay.

## ADDED Requirements

### Requirement: Grid and layers
The analysis SHALL run on a configurable regular grid (default 10 × 10 km over lon 10–35°E, lat 57–71°N) with layers S (10 m), L (1000–850 hPa) and M (850–600 hPa).

#### Scenario: Configuration change
- **WHEN** the grid resolution in `config/engine.yaml` changes
- **THEN** the next cycle uses it without code changes

### Requirement: Background selection
Each cycle SHALL use the latest ECMWF run with `issued_at_utc` at or before the cycle time, interpolated in time to the cycle time.

#### Scenario: New run mid-day
- **WHEN** a new run becomes available between two cycles
- **THEN** the next cycle switches to it and records the run used

### Requirement: Superobservations
Vectors SHALL be averaged per grid cell and layer by u and v components, keeping count and spread; cells without vectors SHALL remain empty.

#### Scenario: Large cloud
- **WHEN** a large cloud produces 200 vectors over 20 cells
- **THEN** 20 superobs are produced, not 200 observations

### Requirement: Residual analysis
Each cycle SHALL analyse the residual field (observation minus background) using optimal interpolation with a background term, and SHALL output analysed wind and analysis variance per cell and layer.

#### Scenario: Clear-sky anticyclone
- **WHEN** a synthetic anticyclone has no vectors within 2·L of its centre
- **THEN** the analysed wind at the centre equals the background within tolerance and the variance equals the background variance

#### Scenario: Dense observations
- **WHEN** several superobs surround a cell within L
- **THEN** the analysed residual is close to their weighted mean and the variance is reduced

### Requirement: Temporal propagation
Between cycles the residual field SHALL be advected with the background wind of its layer and decayed toward zero with time constant τ.

#### Scenario: No new observations
- **WHEN** no observations arrive for three cycles
- **THEN** the residual magnitude decreases according to τ and the variance increases

### Requirement: Observation error model
Each observation type SHALL have an error model (σ) depending on quality indicators, and analysis weights SHALL be proportional to 1/σ².

#### Scenario: AMV vs own vector
- **WHEN** an AMV and an own vector fall in the same cell and cycle
- **THEN** the AMV receives a higher weight according to the calibrated σ values

### Requirement: Cycle schedule and latency
The analysis SHALL run every 10 minutes aligned to FCI image times and SHALL store outputs with `issued_at_utc` within 5 minutes of image availability on the reference machine.

#### Scenario: Latency measured
- **WHEN** the system runs for 24 hours
- **THEN** the quality report shows p50 and p95 latency, with p95 ≤ 5 minutes

### Requirement: Degraded modes
The analysis SHALL continue when inputs are missing or stale, inflate variance accordingly, and set flags `amv_missing`, `flow_missing`, `background_stale` or `actuals_stale`.

#### Scenario: AMV outage
- **WHEN** no AMV product arrives for 90 minutes
- **THEN** cycles continue with own vectors and stations, and outputs carry `amv_missing`

### Requirement: Deterministic replay
`vahti replay` SHALL rerun cycles on archived inputs with strict as-of rules and produce identical outputs for identical inputs and configuration.

#### Scenario: Replay equals live
- **WHEN** a live day is replayed with the same inputs and configuration
- **THEN** analysed fields match the stored live outputs exactly
