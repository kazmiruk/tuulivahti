# Delta for settlement

## ADDED Requirements

### Requirement: Nowcast variants
`vahti settle` SHALL accept engine outputs (TV-NS, TV-AMV, TV-FULL) and FG-RT as intraday correction sources on top of a day-ahead position, and SHALL report results overall and for ramp periods only.

#### Scenario: Satellite value in euros
- **WHEN** variants `fg-da+fg-rt` and `fg-da+tv-full` are settled for the same period
- **THEN** the table shows both, the difference in euros, and the same breakdown for ramp periods

### Requirement: Spread sensitivity
Settlement reports SHALL include results for intraday spreads of 0, 5 and 10 €/MWh.

#### Scenario: Sensitivity table
- **WHEN** a settlement report is generated
- **THEN** each variant has three rows, one per spread value
