# Tasks: M3 — Analysis cycle

## 0. Verification spike
- [ ] 0.1 V5e: one week of FCI crops; compute flow with 10/20/30-min windows; compare to co-located AMVs (bias, RMSE) by layer, daylight vs dark

## 1. Grid and superobs
- [ ] 1.1 Grid and layer configuration in `config/engine.yaml`
- [ ] 1.2 Superob builder with count and spread

## 2. Own optical flow
- [ ] 2.1 Preprocessing and dense flow
- [ ] 2.2 Confidence mask
- [ ] 2.3 Height assignment with ECMWF profile
- [ ] 2.4 Calibration against AMVs; calibration history table

## 3. Analysis
- [ ] 3.1 Background selection and interpolation in time
- [ ] 3.2 Residual OI with background term and analysis variance
- [ ] 3.3 Advection and decay step
- [ ] 3.4 Cycle scheduler aligned to image times; latency measurement

## 4. Tests and evaluation
- [ ] 4.1 Synthetic fields: uniform flow, rotating anticyclone with clear-sky hole, front passage
- [ ] 4.2 Leave-one-out on real AMVs; error vs distance; clear vs cloudy
- [ ] 4.3 Tune L, anisotropy ratio, τ, σ; record in design.md
- [ ] 4.4 Degraded-mode tests
- [ ] 4.5 Replay determinism test

## E. Explainer results and publication
- [ ] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m3-analysis-cycle` passes
- [ ] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [ ] E.3 Publish to `docs/explainers/03-m3-analysis-cycle.md` and update `docs/explainers/README.md`; verify the docs check finds both

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
