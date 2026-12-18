# wind-registry Specification

## Purpose
Versioned Finnish wind park registry (locations, capacities, clusters) for satellite-to-fleet and power-curve nowcasts; reconciled against public registers and Fingrid fleet totals.
## Requirements
### Requirement: Registry build
The system SHALL build `registry_wind_parks` from the Energy Authority register, enrich it from the Suomen Uusiutuvat lists and ENTSO-E installed capacity per unit, and assign a stable `park_id` to each park.

#### Scenario: Park in one source only
- **WHEN** a park exists in only one source
- **THEN** it is kept with its `source` and listed as unmatched in the quality report

### Requirement: Versioned snapshots
Each registry build SHALL be stored as a snapshot with its date, and derived data SHALL use the snapshot valid at each timestamp.

#### Scenario: Capacity change
- **WHEN** a later snapshot shows a different capacity for a park
- **THEN** both snapshots are kept and earlier timestamps use the earlier capacity

### Requirement: Wind clusters
Parks SHALL be grouped into configurable wind clusters with stable IDs, and new parks SHALL be assigned to the nearest existing cluster.

#### Scenario: New park
- **WHEN** a new park appears in a registry snapshot
- **THEN** it is assigned to the nearest cluster and the cluster capacity series changes from the park's commissioning date

### Requirement: Consistency with Fingrid capacity
The quality report SHALL compare total registry capacity over time with Fingrid dataset 268.

#### Scenario: Coverage below target
- **WHEN** registry capacity is below 90% of Fingrid's forecast capacity
- **THEN** the report flags the difference and lists the largest unmatched parks

