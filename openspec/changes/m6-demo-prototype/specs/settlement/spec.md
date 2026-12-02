# Delta for settlement

## ADDED Requirements

### Requirement: Variants from stored nowcasts
`vahti settle` SHALL accept variants whose correction comes from stored nowcast rows, using for each delivery interval the latest P50 whose `issued_at_utc` is at least the lead time (default 60 minutes) before the interval start, and SHALL record in the output whether the rows are replay or live.

#### Scenario: Correction from TV-KF
- **WHEN** variant `fg-da+tv-kf` is requested for a period with stored TV-KF rows
- **THEN** each interval uses the TV-KF P50 issued at least 60 minutes before delivery as its corrected position, and an interval without such a row uses no correction

#### Scenario: Persistence baseline
- **WHEN** variant `fg-da+persistence` is requested
- **THEN** each interval uses the newest measured national production held constant (stored `nowcast_persist` rows, same issue-time rule and lead time) as its corrected position

### Requirement: Replay and live are not mixed
The settlement summary MUST report replay and live intervals separately for nowcast variants.

#### Scenario: Mixed period
- **WHEN** a period contains both replayed and live forecasts
- **THEN** the summary has one row per variant and origin, and no combined row
