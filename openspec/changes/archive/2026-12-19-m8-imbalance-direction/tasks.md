# Tasks: M8 — Imbalance direction research

**Checkpoint:** minimum floor **1 500 €/MW/year** confirmed 2026-12-18 — Section 1 may start after Step 0 checkpoint.

## 0. Verification spikes (CHECKPOINT — stop after reporting)

- [x] 0.1 **V27** Publication lags: `spikes/v27_publication_lags.py` measures availability of each listed series relative to `end(Q)` from store timestamps; record in `docs/verification.md`; conservative defaults for unknowns; ask human where needed.
- [x] 0.2 **V28** Base rates and naive skill: `spikes/v28_imbalance_base_rates.py` — direction and spread-sign distributions by month/hour/regime; persistence skill at 15/30/60/120 min; record in `docs/verification.md`.
- [x] 0.3 **V29** Rules check: `spikes/v29_battery_rules.md` or script with citations to Fingrid/eSett documents; open questions in explainer; no legal conclusion assumed.
- [x] 0.4 Review spike outcomes with human; update design/explainer if scope shifts.

## 1. Configuration and lag table

- [x] 1.1 `config/imbalance.yaml` + pydantic model: leads, training window, hold-out months, battery defaults, policy thresholds, spread buckets, regimes.
- [x] 1.2 Lag table module fed by V27 outputs (defaults overridable only from verification rows).

## 2. Features and targets (replay only)

- [x] 2.1 Build as-of feature frame at (**T**, **Q**, **L**) for all series in design D2; tests that moving `issued_at_utc` after **T** removes the row.
- [x] 2.2 Target builders for dominating direction and spread sign (+ size bucket).

## 3. Baselines and models

- [x] 3.1 Climatology, persistence, calculated-imbalance sign baselines.
- [x] 3.2 Multinomial logistic regression pipeline with rolling monthly refit.
- [x] 3.3 HistGradientBoosting classifier (scikit-learn); pin dependency in `docs/dependencies.md` and lock file.
- [x] 3.4 Metrics: log loss, Brier, accuracy vs base rate, calibration plots data for report; day-bootstrap CIs.
- [x] 3.5 Leave-one-group-out ablation (market vs +wind vs +blend).

## 4. Battery backtest

- [x] 4.1 `engine/imbalance_battery.py` (or equivalent): SOC dynamics, efficiency, degradation, fee; imbalance-only settlement; reuse `settle.py` where possible.
- [x] 4.2 Policies: idle, persistence-direction, price heuristic, model, oracle (labelled).
- [x] 4.3 Threshold tuning on training months only; €/MW/year by month and regime; sensitivity table.
- [x] 4.4 Update `docs/benchmark.md` with battery slice formulas; unit tests on synthetic quarter-hours.

## 5. CLI and report

- [x] 5.1 `vahti imbalance --evaluate` → `reports/imbalance_direction.md`.
- [x] 5.2 Explainer Results filled with measured numbers; criterion verdict per lead.

## 6. Quality gate (no archive without human approval)

- [x] 6.1 `ruff`, `pytest`, `tools/docs_check.py`, `openspec validate m8-imbalance-direction --strict`. Approved for archive 2026-12-19.