# asof-store Specification

## Purpose
Store every series in one canonical, timezone-aware schema and build cutoff-based views that exclude future information and flagged reanalysis keys.
## Requirements
### Requirement: Canonical series schema
Time series SHALL be stored in one long-format schema: `key, entity_id, ts_start_utc, ts_end_utc, value, unit, resolution_s, issued_at_utc, source, source_id, quality_flag, ingested_at_utc`, as Parquet partitioned by key and month.

#### Scenario: Query across sources
- **WHEN** a DuckDB query joins Fingrid and ENTSO-E series on `ts_start_utc`
- **THEN** it runs on the raw store without source-specific code

### Requirement: Issued time for forecasts
Every row of a key flagged `forecast: true` MUST have `issued_at_utc`; rows without it SHALL be rejected.

#### Scenario: Missing issue time
- **WHEN** a plugin returns forecast rows without `issued_at_utc`
- **THEN** the rows are rejected and the run logs an error for that key

### Requirement: Once-published forecasts
For forecasts published once per day and not revised, `issued_at_utc` SHALL be the publication time.

#### Scenario: Fingrid day-ahead wind forecast
- **WHEN** dataset 246 is ingested
- **THEN** `issued_at_utc` equals 12:00 Europe/Helsinki on the day before delivery, converted to UTC

### Requirement: Snapshots of overwritten forecasts
For keys flagged `snapshot: true`, every `vahti update` SHALL store the full current forecast horizon as a new snapshot with `issued_at_utc` equal to the fetch time, and MUST NOT modify earlier snapshots.

#### Scenario: Fingrid rolling wind forecast
- **WHEN** `vahti update` fetches dataset 245
- **THEN** a snapshot covering the next 72 hours is appended with `issued_at_utc` = fetch time

#### Scenario: Snapshot gap
- **WHEN** no update ran for more than 30 minutes
- **THEN** the quality report lists the gap in snapshot cadence

### Requirement: Leakage guard
Any training or evaluation table built for a cutoff time SHALL contain only forecast rows with `issued_at_utc` ≤ cutoff, only observations with availability time ≤ cutoff, and no rows from keys flagged `not_as_of`.

#### Scenario: Day-ahead cutoff
- **WHEN** a table is built with cutoff 12:00 Europe/Helsinki on D-1
- **THEN** no forecast issued after that time and no observation from after that time is present

#### Scenario: Reanalysis excluded
- **WHEN** a key is flagged `not_as_of`
- **THEN** it is excluded from every table built with a cutoff

### Requirement: NWP availability time
For NWP snapshots, `issued_at_utc` SHALL be the time the data became available to the system, not the model base time; base time SHALL be stored as `run_time_utc`.

#### Scenario: Late run
- **WHEN** the 00 UTC run becomes available at 07:30 UTC
- **THEN** a cutoff at 06:00 UTC uses the previous run

### Requirement: Message versions
Event sources (UMM, unavailability) SHALL store each message version with `published_at_utc`, and cutoff-based tables SHALL use only versions published at or before the cutoff.

#### Scenario: Outage extended later
- **WHEN** an outage end time is extended in a later version
- **THEN** a table built before that version shows the original end time

