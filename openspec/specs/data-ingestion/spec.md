# data-ingestion Specification

## Purpose
Ingest public market and weather time series through source plugins driven by the catalogue, with rate limits, checkpoints and resilience suitable for backfill and live update.
## Requirements
### Requirement: Configurable catalogue
The system SHALL read every series, its source, source ID, unit, expected resolution, backfill start and flags (`forecast`, `snapshot`, `not_as_of`) from `config/catalog.yaml`.

#### Scenario: Adding a series
- **WHEN** a new Fingrid dataset ID is added to the catalogue
- **THEN** `vahti backfill` and `vahti update` include it without code changes

#### Scenario: Invalid entry
- **WHEN** a catalogue entry misses a required field
- **THEN** startup fails with a message naming the entry and the field

### Requirement: Source plugins
Each source SHALL be implemented as a plugin exposing `fetch(key, start, end)`, `snapshot(key)` for overwritten forecasts, and `licence()`.

#### Scenario: New source
- **WHEN** a contributor adds a plugin and catalogue entries
- **THEN** storage, quality and settlement code work with it unchanged

### Requirement: Rate limits and resilience
Plugins SHALL respect published source limits, retry transient errors with exponential backoff (maximum 5 attempts) and checkpoint long backfills.

#### Scenario: Fingrid daily budget
- **WHEN** a backfill would exceed 95% of 10 000 requests in 24 hours
- **THEN** it stops, saves a checkpoint, and the next run resumes from the last completed chunk

#### Scenario: Transient error
- **WHEN** the source returns HTTP 429 or 5xx
- **THEN** the request is retried with backoff and, after 5 failures, the key is marked failed for this run while other keys continue

### Requirement: Idempotent ingestion
Re-fetching the same period SHALL NOT create duplicate rows for `(key, entity_id, ts_start_utc, issued_at_utc)`; the row with the newest `ingested_at_utc` SHALL win.

#### Scenario: Repeated update
- **WHEN** `vahti update` runs twice without new source data
- **THEN** the store row count is unchanged

### Requirement: Time handling
All timestamps SHALL be stored in UTC.

#### Scenario: DST day
- **WHEN** data covers the last Sunday of March or October
- **THEN** the corresponding Helsinki local day contains 92 or 100 quarter-hours with no gaps or duplicates

### Requirement: Native resolution
Series SHALL be stored at native resolution, and every change of resolution SHALL be recorded in `resolution_changes` with key, time, old and new interval.

#### Scenario: Hourly to 15-minute switch
- **WHEN** a series changes from hourly to 15-minute data
- **THEN** both parts are kept as delivered and one row is added to `resolution_changes`

### Requirement: Retired datasets
The system MUST tolerate datasets that stop updating.

#### Scenario: Dataset retired after a market change
- **WHEN** a dataset returns no new data for longer than its expected update interval times 10
- **THEN** the quality report marks it as possibly retired with its last timestamp, and runs continue

### Requirement: Credentials
Credentials SHALL be read from environment variables (via a git-ignored `.env`) and MUST NOT appear in logs, URLs or committed files.

#### Scenario: Header-based key
- **WHEN** the Fingrid client sends a request
- **THEN** the key is in the `x-api-key` header and request logs show it masked

### Requirement: No redistribution
The repository MUST NOT contain real source data; tests SHALL use synthetic fixtures or tiny recorded samples only where the source licence allows.

#### Scenario: CI check
- **WHEN** CI runs
- **THEN** a check fails if files under `data/` or `cache/` are tracked by git

### Requirement: Attribution
`vahti attribution` SHALL generate `ATTRIBUTION.md` listing every source and licence present in the local store.

#### Scenario: Mixed sources
- **WHEN** the store contains Fingrid and ENTSO-E data
- **THEN** both sources, their licences and access dates appear in `ATTRIBUTION.md`

### Requirement: Data-quality report
`vahti quality` SHALL write `reports/quality.md` with, per key and entity: covered period, expected vs actual intervals, gaps longer than two intervals, duplicates found, resolution changes, snapshot counts and cadence, min/max/null counts.

#### Scenario: Source gap
- **WHEN** the source has no data for part of a period
- **THEN** the gap is listed in the report and is not filled in raw data

### Requirement: ECMWF background ingestion
The system SHALL ingest every ECMWF Open Data run (00, 06, 12, 18 UTC) for the configured fields, cropped to the extended box, and store it as a snapshot.

#### Scenario: New run available
- **WHEN** polling detects that a new run's files are available
- **THEN** the cropped fields are stored with `issued_at_utc` equal to the detection time and the run's base time recorded separately

#### Scenario: Partial run
- **WHEN** only some forecast steps of a run are available
- **THEN** available steps are stored and missing steps are fetched on later polls without duplicating stored steps

### Requirement: FMI observations
The system SHALL ingest FMI station observations (wind speed, direction, gust, temperature) for stations configured per wind cluster and upwind area.

#### Scenario: Station silent
- **WHEN** a station reports no data for more than one hour
- **THEN** the gap is recorded and the station is flagged stale in the quality report

### Requirement: FMI soundings
The system SHALL ingest FMI sounding profiles (height, wind speed, wind direction, temperature) for all available stations.

#### Scenario: Profile stored
- **WHEN** a sounding is ingested
- **THEN** each level is stored with station, launch time and height, and is queryable for 100–200 m

### Requirement: MEPS snapshots
The system SHALL store each available FMI MEPS surface run as a snapshot with `issued_at_utc` equal to detection time.

#### Scenario: Retention limit
- **WHEN** older MEPS runs disappear from the service
- **THEN** previously stored snapshots remain unchanged

### Requirement: eSett ingestion
The system SHALL ingest eSett Open Data for Finland (imbalance volumes, production, imbalance fees) with preliminary and final values distinguished.

#### Scenario: Preliminary replaced by final
- **WHEN** eSett publishes final values for a period that had preliminary values
- **THEN** both are kept with `quality_flag` preliminary or final

### Requirement: Nord Pool UMM ingestion (optional; M1 deferred per V9)
When enabled, the system SHALL ingest Nord Pool REMIT UMM messages for Finnish units with every message version kept. M1 does not require this collector; ENTSO-E unavailability events cover system-level outages until M4 needs park-level UMM.

#### Scenario: UMM update
- **WHEN** an outage message is updated
- **THEN** a new version row is stored with its own `published_at`

### Requirement: ERA5 ingestion
The system SHALL ingest ERA5 10 m and 100 m wind at registry park locations and flag the key `not_as_of`.

#### Scenario: Leakage guard applies
- **WHEN** a cutoff-based table is built
- **THEN** ERA5 rows are absent

