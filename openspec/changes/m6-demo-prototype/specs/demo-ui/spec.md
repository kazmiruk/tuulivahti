# Delta for demo-ui

## Purpose

Show, on one site, the available data, the wind chain from weather model to production, the comparison with reality and the value in euros, with the limits stated.

## ADDED Requirements

### Requirement: Data availability page
The UI SHALL list every series with source, licence, covered period, freshness and gaps, taken from the same figures as the quality report.

#### Scenario: Stale series
- **WHEN** a series has not received data for more than ten of its native intervals
- **THEN** the page marks it as stale with the time since the last row

### Requirement: Wind chain page
The UI SHALL chart, for a selected period, the ECMWF background wind, the effective wind implied by production and the Kalman-corrected wind, with the correction and its uncertainty, and SHALL show on a map the AMV vectors of a selected time next to the model wind at the same level, with their count and the aggregated satellite departure.

#### Scenario: Vectors on the map
- **WHEN** a time with stored AMVs is selected
- **THEN** the map shows each accepted vector with its pressure layer and quality and the page lists how many were rejected and why

#### Scenario: Not invertible intervals
- **WHEN** intervals are not invertible
- **THEN** they are shown as gaps in the effective wind, not as zero

### Requirement: Forecast versus actual page
The UI SHALL chart actual production, FG-DA and the TV-KF quantiles for a selected period and lead, and show error by lead against the baselines.

#### Scenario: Replay labelled
- **WHEN** the selected period contains replay forecasts
- **THEN** the chart and the table carry a visible "replay" label

### Requirement: Savings page
The UI SHALL show imbalance volume, cost and saving per variant and spread, by month and by market regime, and MUST show the assumptions (fee, spread, lead time, hypothetical portfolio) next to the numbers.

#### Scenario: Negative result
- **WHEN** a variant costs more than the baseline
- **THEN** the page shows the negative saving without hiding it

### Requirement: Method and limits page
The UI SHALL include a page that explains the chain in plain language, lists what is not included (comparison with Fingrid's rolling forecast, real intraday prices, satellite imagery analysis) and states whether the satellite observation is used in the published forecast and why and links to the API description and attributions.

#### Scenario: Limits visible
- **WHEN** any results page is opened
- **THEN** a link to the limits page is visible without scrolling
