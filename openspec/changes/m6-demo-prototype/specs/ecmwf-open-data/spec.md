# Delta for ecmwf-open-data

## Purpose

Provide the ECMWF IFS wind background as stored, as-of-dated series, live and from the archive, within the limits of the public mirror.

## ADDED Requirements

### Requirement: Fields and grid
The ECMWF plugin SHALL read the IFS 0.25° `oper` stream from a public mirror of the open data (Google Cloud by default, AWS selectable by `base_url`) and extract 100 m wind components (100u, 100v), 10 m wind components and 2 m temperature for the configured steps, interpolate them bilinearly to the configured points (store rows per point, not whole fields), and MUST NOT fetch whole GRIB files. Pressure-level fields are added when the satellite departures need them (task 2b.3).

#### Scenario: Single fields by byte range
- **WHEN** a run is fetched
- **THEN** only the messages of the requested parameters and steps are downloaded, located through the step's index file

### Requirement: As-of time of a run
Every stored row MUST carry `issued_at_utc` equal to the upload time of the source object (the mirror's `LastModified`), and the plugin MUST NOT write a run before that object exists.

#### Scenario: Not yet uploaded
- **WHEN** the object of a step does not exist yet
- **THEN** nothing is stored for that step and the next cycle retries

### Requirement: Live collection and archive replay
The plugin SHALL collect the 00, 06, 12 and 18 UTC runs live, and SHALL backfill archive runs from a configured start date (default 2025-01-01) selecting the 00 and 12 UTC runs first, resumable through checkpoints.

#### Scenario: Interrupted backfill
- **WHEN** a backfill stops after some runs
- **THEN** the next call continues with the first run not yet stored, without duplicates

### Requirement: Polite access
The plugin MUST send requests sequentially with at most one request per second and MUST retry HTTP 503 with increasing delay, stopping after the configured number of attempts.

#### Scenario: Throttled bucket
- **WHEN** the mirror answers 503 SlowDown
- **THEN** the plugin waits and retries; after the last attempt it reports the run as failed and continues with the next

### Requirement: Licence and attribution
The plugin MUST declare the ECMWF open-data licence (CC BY 4.0 and ECMWF terms of use), state that redistribution with attribution is allowed, and generate its line in `ATTRIBUTION.md`.

#### Scenario: Attribution generated
- **WHEN** `vahti attribution` runs on a store with ECMWF rows
- **THEN** the ECMWF licence and attribution sentence are listed
