# settlement Specification

## Purpose
Turn forecasts and prices into per-interval imbalance positions and euro costs for benchmark and portfolio variants.

## Requirements

### Requirement: Variant from the horizon combination
`vahti settle` SHALL accept the variant `fg-da+tv-blend`, whose correction comes from stored combination rows (`nowcast_blend`), using for each delivery interval the latest value whose `issued_at_utc` is at least the lead time before the interval start and whose lead equals the configured lead.

#### Scenario: Correction from the combination
- **WHEN** variant `fg-da+tv-blend` is requested for a period with stored combination rows
- **THEN** each interval uses the combination issued at least 60 minutes before delivery for the 60-minute lead as its corrected position, and an interval without such a row uses no correction and is reported as excluded

### Requirement: Imbalance cost calculation
`vahti settle` SHALL compute per 15-minute interval: `Δ = Q_actual − Q_da − Q_id` and `C = Δ × (P_da − P_imb) + fee × |Δ|`, where `P_da` is the FI day-ahead price, `P_imb` the FI imbalance price and `fee` the eSett imbalance fee.

#### Scenario: Hand-calculated days
- **WHEN** settlement runs on three sample days with hand-calculated expected results
- **THEN** results match to the cent

### Requirement: Intraday adjustments
Intraday adjustments SHALL use only forecasts issued at least the configured lead time (default 60 minutes) before the start of the delivery interval, and SHALL be valued at `P_da` plus or minus a configurable spread (default 5 €/MWh).

#### Scenario: Late correction ignored
- **WHEN** a correction for an interval was issued 30 minutes before delivery and the lead time is 60 minutes
- **THEN** it is not used for that interval

### Requirement: Portfolio definition
The calculator SHALL support the national wind fleet as measured by Fingrid (default) and a virtual park of N MW scaled by the national capacity factor.

#### Scenario: Virtual park
- **WHEN** `--portfolio park:100` is given
- **THEN** positions and actuals are scaled to 100 MW using `wind_capacity_fcst_basis`

### Requirement: Variant comparison
`vahti settle --variants` SHALL produce one table with imbalance volume (MWh), cost (€), cost per produced MWh, cost per MW per year and share of the perfect-forecast saving captured, for every variant and a perfect-forecast reference, using identical prices and portfolio.

#### Scenario: Fingrid forecasts compared
- **WHEN** variants `fg-da` and `fg-da+fg-rt` are requested for 2025
- **THEN** both rows and the perfect-forecast reference are produced for the same intervals

### Requirement: Missing prices
Intervals without a day-ahead or imbalance price SHALL be excluded for all variants and counted in the output.

#### Scenario: Price gap
- **WHEN** the imbalance price is missing for 4 intervals
- **THEN** those intervals are excluded for every variant and the count 4 is reported

### Requirement: Report v0
`vahti report --showcase fg-da` SHALL produce a static HTML report with FG-DA error and imbalance cost by month and market regime, the five most expensive days, and a limitations section.

#### Scenario: Regimes marked
- **WHEN** the report covers 2024–2026
- **THEN** the aFRR energy market start (12 June 2024) and mFRR energy activation market start (4 March 2025) are marked on the monthly chart

### Requirement: Battery backtest fee alignment

Battery imbalance settlement MUST use the same eSett imbalance fee defaults and unit assumptions as `vahti settle` / `config/settle.yaml` (V13), unless a sensitivity run explicitly overrides them in config.

#### Scenario: Fee default
- **WHEN** the battery backtest runs with default config
- **THEN** the fee per MWh matches the settlement module's Finland imbalance fee for the quarter's date

### Requirement: Benchmark documentation

`docs/benchmark.md` MUST describe the virtual-battery imbalance-only euro formulas (energy at `P_imb`, degradation on throughput, fee on absolute energy) and how they relate to the wind-portfolio settlement formula.

#### Scenario: Docs check
- **WHEN** `python tools/docs_check.py` runs after the doc update
- **THEN** the benchmark section contains a subsection referenceable from the M8 explainer
