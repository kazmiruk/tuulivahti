# Tasks: M5 — Benchmark

## 1. Benchmark engine
- [x] 1.1 Competitor loaders from stored snapshots (FG-DA, FG-RT, PERS, EC, TV-*) — **2026-12-19:** FG-DA/FG-RT/PERS/TV-KF replay via `engine/fingrid_benchmark.py`; EC/TV-NS/TV-AMV/TV-FULL pending M4.
- [x] 1.2 Accuracy by horizon and quantile calibration — MAE/RMSE/% capacity and skill vs FG-RT at 15–240 min (`vahti benchmark --evaluate`); quantile calibration **open**.
- [x] 1.3 Ramp events, detection metrics, lead-time gain — ramp list + TV-KF vs FG-RT detection (50 % rule); POD on events in report; FAR/CSI **open**.
- [x] 1.4 Revision anticipation — Pearson + sign agreement TV-KF−FG-RT vs next FG-RT snapshot (`revision_anticipation_metrics`, report section)
- [x] 1.5 Early-warning evaluation vs Fingrid-only baseline — logistic replay table (`benchmark_early_warning.py`, hold-out); bootstrap CIs **open**
- [ ] 1.6 Rolling origin, strata, bootstrap, minimum-sample gate

## 2. Euros
- [ ] 2.1 Settlement variants with nowcast corrections; ramp-period breakdown; spread sensitivity — ramp-window slice in report (`euro_ramp_table`); full breakdown **open**

## 3. Report
- [ ] 3.1 HTML report sections per docs/benchmark.md
- [ ] 3.2 Satellite panel for the costliest days
- [ ] 3.3 Limitations section
- [ ] 3.4 Article draft from the report

## E. Explainer results and publication
- [ ] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m5-fingrid-benchmark` passes
- [ ] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [ ] E.3 Publish to `docs/explainers/05-m5-fingrid-benchmark.md` and update `docs/explainers/README.md`; verify the docs check finds both

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
