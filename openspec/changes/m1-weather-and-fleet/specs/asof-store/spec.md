# Delta for asof-store

## ADDED Requirements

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
