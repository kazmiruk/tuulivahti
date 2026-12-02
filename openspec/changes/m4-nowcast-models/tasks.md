# Tasks: M4 — Nowcast models

## 1. Datasets
- [ ] 1.1 Training tables with leakage guard for each cycle time (rolling origin)
- [ ] 1.2 Event labels: ramps, forecast breaks, mFRR direction, price spikes

## 2. Stage A
- [ ] 2.1 Physics-based profile fit on soundings
- [ ] 2.2 Boosting residual model; validation on held-out soundings

## 3. Stage B
- [ ] 3.1 Cluster-weighted power model; ERA5 pretraining
- [ ] 3.2 Curtailment and outage handling
- [ ] 3.3 End-to-end control model

## 4. Nowcast ladder
- [ ] 4.1 Persistence baseline
- [ ] 4.2 Kinematic baseline
- [ ] 4.3 Quantile boosting per horizon
- [ ] 4.4 Gate decision recorded; neural step only if justified

## 5. Early warning
- [ ] 5.1 Ramp probability and arrival time
- [ ] 5.2 Forecast-break flag
- [ ] 5.3 Imbalance-direction and price-spike classifiers

## 6. Variants and operations
- [ ] 6.1 TV-NS, TV-AMV, TV-FULL switches
- [ ] 6.2 Store outputs every cycle with `issued_at_utc` and flags

## E. Explainer results and publication
- [ ] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m4-nowcast-models` passes
- [ ] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [ ] E.3 Publish to `docs/explainers/04-m4-nowcast-models.md` and update `docs/explainers/README.md`; verify the docs check finds both

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
