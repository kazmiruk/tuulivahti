# Delta for satellite-inputs

## ADDED Requirements

### Requirement: Own optical flow
The system SHALL compute dense motion vectors from consecutive FCI crops every 10 minutes over a configurable displacement window (default 20 minutes).

#### Scenario: New image
- **WHEN** a new FCI crop is available
- **THEN** vectors are computed against the image one window earlier and stored with `obs_time_utc` and `issued_at_utc`

### Requirement: Confidence mask
Each own vector SHALL have a confidence score from texture strength, forward–backward consistency and temporal consistency, and vectors below the configured threshold SHALL be discarded.

#### Scenario: Uniform cloud deck
- **WHEN** a region has no texture
- **THEN** its vectors are discarded rather than filled by regularisation

### Requirement: Height assignment
Own vectors SHALL be assigned a pressure level from cloud-top brightness temperature matched to the ECMWF temperature profile, and the method SHALL be recorded per vector.

#### Scenario: Low-cloud restriction
- **WHEN** `flow.low_clouds_only` is enabled
- **THEN** only vectors assigned to layer L are kept

### Requirement: Calibration against AMVs
Every 30 minutes the system SHALL estimate speed bias, direction bias and σ of own vectors against co-located AMVs and store the parameters with time.

#### Scenario: Calibration drift
- **WHEN** speed bias exceeds the threshold for 6 consecutive calibrations
- **THEN** a warning is logged and own-vector σ is inflated until calibration recovers
