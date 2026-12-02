# Delta for fingrid-benchmark

## Purpose

Compare Fingrid's forecasts, simple baselines and the engine's variants fairly and as-of-correctly — in accuracy, lead time on ramps, early-warning skill and euros — and publish the results with uncertainty and limitations.

## ADDED Requirements

### Requirement: Competitors
The benchmark SHALL evaluate FG-DA (Fingrid 246), FG-RT (latest Fingrid 245 snapshot before each cutoff), PERS (persistence), EC (ECMWF-only through stages A/B) and the engine variants TV-NS, TV-AMV and TV-FULL on identical cutoffs and target intervals.

#### Scenario: Common sample
- **WHEN** a competitor lacks a forecast for a cutoff
- **THEN** that cutoff is excluded for all competitors and counted

### Requirement: As-of fairness
The benchmark MUST read all forecasts, including the engine's own, from stored rows with `issued_at_utc` at or before each cutoff, and MUST report live and replay results separately.

#### Scenario: Replay labelled
- **WHEN** results include replayed periods
- **THEN** they appear in a separate section and are excluded from headline numbers

### Requirement: Accuracy by horizon
The benchmark SHALL report MAE and RMSE as percent of `wind_capacity_fcst_basis`, skill versus FG-RT, and quantile calibration for horizons 10, 30, 60, 120 and 240 minutes.

#### Scenario: Skill score
- **WHEN** TV-FULL has lower MAE than FG-RT at 60 minutes
- **THEN** a positive skill score with a bootstrap interval is reported for that horizon

### Requirement: Ramp detection
The benchmark SHALL identify ramp events from actuals (default ≥10% of capacity within 60 minutes) and report probability of detection, false-alarm ratio and critical success index per competitor.

#### Scenario: Event list
- **WHEN** the report is generated
- **THEN** it includes the list of ramp events with time, direction and magnitude

### Requirement: Lead-time gain
For each ramp event the benchmark SHALL compute each competitor's detection time and the lead-time gain of TV-FULL over FG-RT, and SHALL report the distribution, median, and shares of events with gain above 0, 30 and 60 minutes, plus events detected by only one side.

#### Scenario: Earlier detection
- **WHEN** TV-FULL first forecasts ≥50% of a ramp at 09:20 and FG-RT first does so at 10:05
- **THEN** the lead-time gain for that event is 45 minutes

### Requirement: Revision anticipation
The benchmark SHALL measure correlation and sign agreement between the engine's `deviation_vs_fg_rt` and the subsequent change of FG-RT for the same target interval.

#### Scenario: Official revision follows
- **WHEN** FG-RT is revised upward one hour after TV-FULL predicted a positive deviation
- **THEN** the pair counts as sign agreement

### Requirement: Early-warning evaluation
The benchmark SHALL report ROC AUC, Brier score and precision at fixed recall for `imbalance_direction_prob` and `price_spike_prob` at 15–120 minutes ahead, compared with the same classifier trained on Fingrid-only inputs.

#### Scenario: Incremental value
- **WHEN** both classifiers are evaluated on the same intervals
- **THEN** the difference in AUC with a bootstrap interval is reported

### Requirement: Protocol and uncertainty
Evaluation SHALL use rolling origin with an untouched final hold-out, stratify by season, daylight vs dark, clear vs cloudy, frontal vs non-frontal and market regime, and give block-bootstrap-by-day intervals for headline numbers.

#### Scenario: Strata table
- **WHEN** the report is generated
- **THEN** each headline metric is also shown per stratum with sample sizes

### Requirement: Minimum sample gate
Headline claims SHALL be produced only with at least 3 months of live data and at least 30 ramp events; otherwise the report SHALL be marked preliminary.

#### Scenario: Insufficient data
- **WHEN** only 6 weeks of live data exist
- **THEN** the report title and headline section carry "preliminary"

### Requirement: Report and limitations
`vahti report` SHALL produce a static HTML report with the sections listed in docs/benchmark.md, and MUST include a limitations section stating that costs are hypothetical, national errors are smoothed, intraday valuation uses an assumed spread unless open prices exist, and results apply to Finland and the evaluated period.

#### Scenario: Missing limitations
- **WHEN** the limitations section cannot be generated
- **THEN** report generation fails
