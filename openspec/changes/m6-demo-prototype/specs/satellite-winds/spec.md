# Delta for satellite-winds

## Purpose

Bring Meteosat-12 atmospheric motion vectors into the prototype: stored with their availability time, compared with the weather model at the same height, summarised over Finland and the upwind area, and offered to the filter only when they carry measurable signal.

## ADDED Requirements

### Requirement: AMV ingestion
The satellite plugin SHALL ingest EUMETSAT FCI AMV products (collection EO:EUM:DAT:0998), live and from the archive, decode them to time, latitude, longitude, pressure, speed, direction, quality index and channel, and store them at native resolution with the time the product became available (`ingested_utc`, the publication time the archive provides; V5b: about 29 minutes after the slot), together with per-slot counts by box and layer in the series store.

#### Scenario: As-of for archived vectors
- **WHEN** archived AMVs are replayed for a cutoff
- **THEN** only vectors with `issued_at_utc` at or before the cutoff are used

#### Scenario: Resumable archive
- **WHEN** an archive backfill is interrupted
- **THEN** the next call continues with the first product not yet stored, without duplicates

### Requirement: Coverage statistics and gate
The system SHALL compute the number of vectors per slot in the Finland box and the upwind box, by pressure layer, quality threshold and daylight versus darkness, against a control box at 50–55°N, and SHALL record the go/no-go decision of `m2-satellite-inputs/design.md` together with the figures.

#### Scenario: Gate recorded
- **WHEN** the coverage job runs over at least seven days of vectors
- **THEN** the statistics and the resulting decision are written to the report and to `docs/verification.md`

### Requirement: Departure from the weather model
The system SHALL compute for every accepted vector the difference between the vector and the ECMWF wind of the newest run available at the vector's time, interpolated to its position and pressure, and aggregate the departures per cycle over Finland and the upwind box by layer, with the number of vectors used.

#### Scenario: Too few vectors
- **WHEN** fewer vectors than the configured minimum are available in a cycle
- **THEN** the aggregate is missing for that cycle and is not filled with zero

### Requirement: Use in the filter only when it helps
The nowcast SHALL use the satellite departure as a second observation of the correction only when the coverage gate is a go and the hold-out error with the satellite is lower than without it by the margin set in `design.md`; otherwise the nowcast runs without it and the result is reported.

#### Scenario: No improvement
- **WHEN** the hold-out error with the satellite observation is not lower than without
- **THEN** the published forecast does not use the satellite and the pages state this with the measured difference

### Requirement: Licence and attribution
The plugin MUST declare the EUMETSAT licence ("free and unrestricted, CC BY 4.0" per `docs/sources.md`) and generate its line in `ATTRIBUTION.md`.

#### Scenario: Attribution generated
- **WHEN** `vahti attribution` runs on a store with AMV rows
- **THEN** the EUMETSAT licence and attribution sentence are listed
