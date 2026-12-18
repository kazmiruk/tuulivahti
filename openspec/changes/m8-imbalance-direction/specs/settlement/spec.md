# Delta for settlement (M8)

## Purpose

Document shared fee and price fields used by the imbalance battery backtest; no new trading product.

## ADDED Requirements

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