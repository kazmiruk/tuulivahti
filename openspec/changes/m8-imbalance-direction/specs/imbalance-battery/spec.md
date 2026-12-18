# Delta for imbalance-battery

## Purpose

Virtual-battery backtest that values direction and spread-sign predictions in €/MW/year under declared physical and fee assumptions, without price impact.

## ADDED Requirements

### Requirement: Battery configurations

The system MUST simulate at least two assets: 1 MW / 1 MWh and 1 MW / 2 MWh, with defaults for round-trip efficiency, state-of-charge bounds, degradation cost per MWh throughput, and eSett imbalance fee taken from project config (V13).

#### Scenario: Defaults loaded
- **WHEN** `config/imbalance.yaml` is absent fields
- **THEN** documented defaults match the change proposal (efficiency 0.88, SOC 10–90 %, degradation 10 €/MWh)

### Requirement: Imbalance-only positions

The virtual battery MUST NOT trade day-ahead or intraday products; each quarter it MAY charge, idle, or discharge, settling energy at the realised imbalance price for that quarter.

#### Scenario: No DA trade
- **WHEN** settlement is computed for a quarter
- **THEN** no day-ahead revenue term is credited except through the spread definition used in the explainer

### Requirement: Compared policies

The backtest MUST compare: do nothing; persistence-direction; a simple price-threshold heuristic using only information allowed at **T**; the model policy; and a perfect-foresight oracle labelled as an upper bound.

#### Scenario: Oracle labelling
- **WHEN** the oracle result is shown in the report
- **THEN** it is marked as not achievable by any real policy

### Requirement: Economic reporting

The system MUST report net profit in €/MW/year on test months and hold-out separately, with splits by calendar month and market regime, day-bootstrap 95 % intervals, and sensitivity to efficiency, degradation and fee assumptions.

#### Scenario: Hand-checked quarter
- **WHEN** a synthetic quarter has known prices and a single discharge
- **THEN** net euro matches a unit test hand calculation including fee and degradation

### Requirement: Success criterion evaluation

The report MUST state, per lead, whether the model policy beats the better of persistence-direction and the price heuristic in €/MW/year on test months and hold-out, whether the test-month day-bootstrap interval of the difference lies above zero, and whether the human-confirmed minimum gain is met; otherwise it MUST state **not distinguishable from naive**.

#### Scenario: Interval includes zero
- **WHEN** the 95 % day-bootstrap interval of (model − best naive) includes zero on test months
- **THEN** the lead is reported as not distinguishable regardless of point estimate

### Requirement: Small-battery limitation

The report MUST state that price impact is ignored and results apply to small batteries only.

#### Scenario: Report header
- **WHEN** `reports/imbalance_direction.md` is written
- **THEN** the limitation appears in the opening summary section