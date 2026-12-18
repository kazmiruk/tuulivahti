# Delta for data-ingestion

## ADDED Requirements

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
