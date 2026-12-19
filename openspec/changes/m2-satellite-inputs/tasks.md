# Tasks: M2 — Satellite inputs

## 0. Verification spike
- [x] 0.1 V5a: download 7 days of Meteosat-12 AMVs; count vectors in the Finland box by layer, QI and hour; compare with a 50–55°N control box (first pass **2026-12-02**, M6 task 0.5 / `spikes/v5_amv_density.py`; recorded in `docs/verification.md` V5a; four-week figure and control box formalisation still for M2 gate)
- [x] 0.2 V5b: find archive start date and publication-time fields (M6 **2026-12-02**, archive from **2025-01-27**, `ingested` **~29 min**; V5b row in `docs/verification.md`)
- [ ] 0.3 V5c: measure live latency of AMV and FCI L1c products for 3 days — `spikes/v5c_live_latency.py` + `deploy/vm/vahti-spike-v5c.service` (**start on VM 2026-12-19**; FCI collection TBD after catalogue access)
- [ ] 0.4 V5d: test Data Tailor ROI crop and chunk-level download; measure MB per 10-min crop — **2026-12-19:** metadata + Tailor ROI on 0662 (`--tailor`, ~9–18 MB vs ~488 MB full disk; chunk-only TBD — `docs/verification.md` V5d)

## 1. AMV ingestion
- [x] 1.1 Plugin with `eumdac`, BUFR decoding with eccodes (**prototype in M6** `src/tuulivahti/sources/eumetsat.py`; M2 = productionise retention, archive depth, tests against M2 spec scenarios)
- [x] 1.2 Crop to extended box; store fields incl. QI, pressure, channel, obs and publication times (**M6** live + partial archive; M2 extends backfill to M0 window)
- [ ] 1.3 Archive backfill for the period covered by M0 data

## 2. FCI imagery
- [ ] 2.0 Own FCI L1c reader (no satpy): channels, geolocation via pyproj, calibration to brightness temperature/reflectance, crop; verify against a locally produced satpy reference for 3 images (max abs difference in brightness temperature and lat/lon recorded in the explainer Results) — **2026-12-19:** `sources/fci_l1c.py` reads Tailor netCDF radiance + `pyproj` lon/lat; BT calibration **open**
- [ ] 2.1 Regional crop pipeline every 10 minutes (live) — **2026-12-19:** `vahti fci fetch`, `sources/fci_tailor.py`, VM units `vahti-fci-crop.*` (timer manual enable)
- [x] 2.2 Retention window and cleanup — `FciCropStore.prune()` + `--prune` on fetch (`retention_days` in `config/fci.yaml`)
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
