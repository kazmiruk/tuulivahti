# Delta for horizon-blend

## Purpose

Produce, for each lead, one forecast of national wind production that combines the open forecasts available at the cycle time with weights learned only from earlier data, so that it is more accurate than the best single open forecast at that lead.

## ADDED Requirements

### Requirement: Horizons and leads
The system SHALL define the horizons in `config/blend.yaml` as lists of leads (default: 15, 30, 60, 90, 120, 180, 240, 300 and 360 minutes, the leads of V20; the short, medium and long groups are labels on these leads, and leads beyond 6 hours are added when their replay exists) and SHALL fit and store the combination separately for each lead.

#### Scenario: Weights per lead
- **WHEN** the combination is fitted for a month
- **THEN** each configured lead has its own weight vector, and a lead without enough training rows (default minimum 2 000) gets no combination and is reported as unavailable instead of falling back silently

### Requirement: Inputs as of the cycle
The combination SHALL use, for a cycle at time T and a target interval, only forecast rows whose `issued_at_utc` is at or before T and the newest measured production available at T (as defined by the observation lag), and MUST NOT use any value published after T.

#### Scenario: Day-ahead forecast issued after the cycle
- **WHEN** the FG-DA value for a target interval was issued after the cycle time
- **THEN** the value is not used and the combination for that cycle and lead is built from the remaining inputs with the weights fitted for that input set, or is unavailable

#### Scenario: Persistence input
- **WHEN** the newest production known at the cycle is 700 MW
- **THEN** the persistence input for every lead of that cycle is 700 MW

### Requirement: Weights fitted on earlier data only
The system SHALL fit the weights of a month on a rolling window of preceding months (default 6) restricted to rows whose target interval was known before the month began, and MUST record the window and the weights with every stored forecast.

#### Scenario: No future target in the fit
- **WHEN** weights are fitted for a month starting at time M
- **THEN** no training row has a target interval ending after M minus the observation lag, and changing any actual or forecast after M leaves the weights unchanged

### Requirement: Combination form
The combination SHALL equal persistence plus a weighted sum of the differences of the configured forecasts from persistence, limited to 0 and the capacity basis, with weights obtained by regularised least squares (default relative ridge 0.001).

#### Scenario: Identical inputs
- **WHEN** all configured forecasts equal persistence
- **THEN** the combination equals persistence

#### Scenario: Output limits
- **WHEN** the weighted sum would exceed the capacity basis or fall below zero
- **THEN** the stored value is limited to the capacity basis or zero

### Requirement: Storage and labelling
The system SHALL store the combination as a derived series with `issued_at_utc` equal to the cycle time, the lead, the fit window and the weights, and SHALL flag replay rows as replay.

#### Scenario: Replay flag
- **WHEN** the combination is computed over a past period
- **THEN** every row carries the replay flag and the settlement and the pages report it apart from live rows
