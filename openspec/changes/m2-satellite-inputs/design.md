# Design: M2 — Satellite inputs

## Decisions

### D1. Use EUMETSAT AMVs as the accurate anchor
- Chosen: operational Meteosat-12 FCI AMV product (BUFR, half-hourly, CC BY 4.0) with quality index and height assignment.
- Alternative: only own optical flow (higher cadence but noisier, needs own height assignment and calibration).

### D2. Regional crop of FCI imagery
- Prefer server-side cropping (Data Tailor) or downloading only northern chunks if the product structure allows (V5); fall back to full download + local crop with immediate deletion of the full file.

### D3. As-of for observations
- `published_at_utc` from Data Store metadata when available; otherwise the time our poller first saw the product; for archive backfill without publication time, `obs_time + p95 live latency` measured in V5.

### D4. Coverage gate
- Metric: per 30-minute slot, number of superob cells (10 × 10 km) with ≥1 AMV in layer L (1000–850 hPa) and M (850–600 hPa) inside each cluster's upwind sector (default 300 km, ±45° around the background wind direction).
- Go if, over 4 weeks including dark hours, at least 50% of slots have ≥5 cells in L or M for the clusters holding ≥70% of capacity. Thresholds are provisional and reviewed with the first two weeks of data.
- If no-go: extend the box, add own optical flow earlier, or evaluate polar AMVs (later work).

### D5. Own FCI reader instead of satpy
- Chosen: a thin reader with xarray/netCDF4 and pyproj: read the needed channels from L1c netCDF chunks, compute lat/lon from the fixed-grid geostationary projection, convert radiance to brightness temperature (IR) or reflectance (VIS) with the calibration coefficients in the file, crop to the extended box.
- Alternatives: satpy (complete and well tested, but GPL-3.0+, incompatible with the project licence policy — docs/dependencies.md).
- Cost: 2–4 days including tests; mitigated by cross-checking our output against satpy locally, outside the repository, on a few images (record the comparison, not the code).

## Risks

- Low AMV density at high latitude and in winter darkness (VIS unavailable).
- Archive may lack publication time; mitigated by D3.
