# Delta for satellite-inputs

## Purpose

Ingest satellite observations over Finland and upwind areas — EUMETSAT atmospheric motion vectors and regional FCI imagery — with as-of times and coverage statistics, and derive calibrated own motion vectors from the imagery.

## ADDED Requirements

### Requirement: AMV ingestion
The system SHALL ingest Meteosat-12 FCI AMV products, keep vectors inside the extended box, and store latitude, longitude, pressure, speed, direction, quality index, channel, `obs_time_utc` and `published_at_utc`.

#### Scenario: Live product
- **WHEN** a new AMV product appears in the Data Store
- **THEN** its vectors inside the box are stored within 5 minutes of detection

#### Scenario: No vectors in the box
- **WHEN** a product contains no vectors inside the box
- **THEN** an empty-result marker is stored for that `obs_time_utc`, distinguishable from a failed download

### Requirement: AMV archive backfill
The system SHALL backfill AMVs from the archive for a requested period with as-of times per the design (publication time, else measured latency).

#### Scenario: Archive without publication time
- **WHEN** archived products lack publication time
- **THEN** `published_at_utc` is set to `obs_time_utc` plus the configured latency and flagged `estimated`

### Requirement: FCI regional imagery
The system SHALL ingest FCI L1c imagery every 10 minutes for the configured channels, cropped to the extended box, and keep it for a configurable retention window.

#### Scenario: Missed slot
- **WHEN** an image slot is missing
- **THEN** the slot is recorded as missing and the next slot is processed normally

### Requirement: Coverage statistics
The quality report SHALL show, per 30-minute slot, AMV counts and superob cells with data per layer inside each cluster's upwind sector, split by daylight and dark hours.

#### Scenario: Gate evaluation
- **WHEN** four weeks of data are available
- **THEN** the report states whether the go/no-go thresholds in the design are met
