# Tasks: M2 — Satellite inputs

## 0. Verification spike
- [ ] 0.1 V5a: download 7 days of Meteosat-12 AMVs; count vectors in the Finland box by layer, QI and hour; compare with a 50–55°N control box
- [ ] 0.2 V5b: find archive start date and publication-time fields
- [ ] 0.3 V5c: measure live latency of AMV and FCI L1c products for 3 days
- [ ] 0.4 V5d: test Data Tailor ROI crop and chunk-level download; measure MB per 10-min crop

## 1. AMV ingestion
- [ ] 1.1 Plugin with `eumdac`, BUFR decoding with eccodes
- [ ] 1.2 Crop to extended box; store fields incl. QI, pressure, channel, obs and publication times
- [ ] 1.3 Archive backfill for the period covered by M0 data

## 2. FCI imagery
- [ ] 2.0 Own FCI L1c reader (no satpy): channels, geolocation via pyproj, calibration to brightness temperature/reflectance, crop; verify against a locally produced satpy reference for 3 images (max abs difference in brightness temperature and lat/lon recorded in the explainer Results)
- [ ] 2.1 Regional crop pipeline every 10 minutes (live)
- [ ] 2.2 Retention window and cleanup
- [ ] 2.3 Archive pulls for selected test periods

## 3. Coverage gate
- [ ] 3.1 Coverage statistics in the quality report
- [ ] 3.2 Go/no-go review after 4 weeks; decision recorded in design.md

## E. Explainer results and publication
- [ ] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m2-satellite-inputs` passes
- [ ] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [ ] E.3 Publish to `docs/explainers/02-m2-satellite-inputs.md` and update `docs/explainers/README.md`; verify the docs check finds both

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
