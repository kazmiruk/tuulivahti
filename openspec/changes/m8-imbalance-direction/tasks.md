# Tasks: M8 — Imbalance direction research

**Checkpoint:** minimum floor **1 500 €/MW/year** confirmed 2026-12-18 — Section 1 may start after Step 0 checkpoint.

## 0. Verification spikes (CHECKPOINT — stop after reporting)

- [ ] 0.1 **V27** Publication lags: `spikes/v27_publication_lags.py` measures availability of each listed series relative to `end(Q)` from store timestamps; record in `docs/verification.md`; conservative defaults for unknowns; ask human where needed.
- [ ] 0.2 **V28** Base rates and naive skill: `spikes/v28_imbalance_base_rates.py` — direction and spread-sign distributions by month/hour/regime; persistence skill at 15/30/60/120 min; record in `docs/verification.md`.
- [ ] 0.3 **V29** Rules check: `spikes/v29_battery_rules.md` or script with citations to Fingrid/eSett documents; open questions in explainer; no legal conclusion assumed.
- [ ] 0.4 Review spike outcomes with human; update design/explainer if scope shifts.

## 1. Configuration and lag table

- [ ] 1.1 `config/imbalance.yaml` + pydantic model: leads, training window, hold-out months, battery defaults, policy thresholds, spread buckets, regimes.
- [ ] 1.2 Lag table module fed by V27 outputs (defaults overridable only from verification rows).

## 2. Features and targets (replay only)

- [ ] 2.1 Build as-of feature frame at (**T**, **Q**, **L**) for all series in design D2; tests that moving `issued_at_utc` after **T** removes the row.
- [ ] 2.2 Target builders for dominating direction and spread sign (+ size bucket).

## 3. Baselines and models

- [ ] 3.1 Climatology, persistence, calculated-imbalance sign baselines.
- [ ] 3.2 Multinomial logistic regression pipeline with rolling monthly refit.
- [ ] 3.3 HistGradientBoosting classifier (scikit-learn); pin dependency in `docs/dependencies.md` and lock file.
- [ ] 3.4 Metrics: log loss, Brier, accuracy vs base rate, calibration plots data for report; day-bootstrap CIs.
- [ ] 3.5 Leave-one-group-out ablation (market vs +wind vs +blend).

## 4. Battery backtest

- [ ] 4.1 `engine/imbalance_battery.py` (or equivalent): SOC dynamics, efficiency, degradation, fee; imbalance-only settlement; reuse `settle.py` where possible.
- [ ] 4.2 Policies: idle, persistence-direction, price heuristic, model, oracle (labelled).
- [ ] 4.3 Threshold tuning on training months only; €/MW/year by month and regime; sensitivity table.
- [ ] 4.4 Update `docs/benchmark.md` with battery slice formulas; unit tests on synthetic quarter-hours.

## 5. CLI and report

- [ ] 5.1 `vahti imbalance --evaluate` → `reports/imbalance_direction.md`.
- [ ] 5.2 Explainer Results filled with measured numbers; criterion verdict per lead.

## 6. Quality gate (no archive without human approval)

- [ ] 6.1 `ruff`, `pytest`, `tools/docs_check.py`, `openspec validate m8-imbalance-direction --strict`.