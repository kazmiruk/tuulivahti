# settlement Specification

## Purpose
TBD - created by archiving change m7-horizon-models. Update Purpose after archive.
## Requirements
### Requirement: Variant from the horizon combination
`vahti settle` SHALL accept the variant `fg-da+tv-blend`, whose correction comes from stored combination rows (`nowcast_blend`), using for each delivery interval the latest value whose `issued_at_utc` is at least the lead time before the interval start and whose lead equals the configured lead.

#### Scenario: Correction from the combination
- **WHEN** variant `fg-da+tv-blend` is requested for a period with stored combination rows
- **THEN** each interval uses the combination issued at least 60 minutes before delivery for the 60-minute lead as its corrected position, and an interval without such a row uses no correction and is reported as excluded

