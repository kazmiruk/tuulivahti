# Design: M1 — Weather inputs and wind fleet

## Decisions

### D1. ECMWF Open Data as the background model
- Chosen: IFS open data (0.1° where available, else 0.25°): 10u/10v, 100u/100v, u/v/t at 1000, 925, 850, 700 (and 500) hPa, 2t, tcc; four runs per day.
- Alternatives: MEPS only (open data is surface level only, no 100 m or pressure levels); AIFS (6-hourly steps; kept as optional second background).
- `issued_at_utc` = time the run's files were actually available to us (polled), not base time. ECMWF open data is released at the end of the dissemination schedule, i.e. hours after base time (V3).

### D2. Crop early
- Crop to the extended box (lon 10–35°E, lat 57–71°N) at download time; keep cropped GRIB in a size-capped cache and extracted fields as Parquet.

### D3. Registry from two sources
- Energy Authority power plant register as the primary list; Suomen Uusiutuvat lists as cross-check for coordinates and hub heights; ENTSO-E installed capacity per unit for EIC codes of ≥100 MW parks.
- Matching by normalised name + municipality + capacity tolerance; unmatched entries kept and reported.

### D4. Wind clusters
- k-means on park coordinates weighted by capacity, 8–15 clusters (configurable in `config/clusters.yaml`), manually reviewed once; cluster IDs are stable across registry snapshots (new parks assigned to the nearest cluster).

### D5. ERA5 flagged not as-of
- Used only for power-curve pretraining and climatology; excluded by the leakage guard.

## Risks

- ECMWF mirror retention may be short; replay then depends on our own snapshots (V3).
- FMI station coverage near some inland clusters may be sparse; use nearest stations with distance as a feature.
