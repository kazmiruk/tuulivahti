# Proposal: M8 — Imbalance direction and price-spread sign (research)

## Why

M7 showed that megawatt accuracy and euro savings diverge: signed imbalance cost follows the forecast error times the price spread, not mean absolute error (V23). Wind nowcasts that reduce volume error can still lose euros when they trade on the wrong side of the spread. This change asks a narrower research question: from open data already in the store, can we predict **(a)** the mFRR dominating direction and **(b)** the sign of (imbalance price − day-ahead price) at leads of 15–120 minutes well enough that a **small virtual battery** taking imbalance-only positions would earn more than simple naive policies, measured honestly in €/MW/year with day-bootstrap uncertainty?

Positive and negative answers are both valid. This is not a product: no trading connectivity, no live service, no archive without explicit human approval.

## Success criterion (fixed before any result)

At **default** battery and cost assumptions in `config/imbalance.yaml` (round-trip efficiency 0.88, state of charge 10–90 %, degradation 10 €/MWh throughput, eSett imbalance fee from existing settlement config):

1. At **one or more leads** (15, 30, 60 or 120 minutes), the **model policy** beats the **best naive policy** (whichever is higher in €/MW/year between persistence-direction and the simple price-threshold heuristic) on **both** the **test months** and the **hold-out** (last two calendar months, never used for tuning).
2. On the **test months**, the **95 % day-bootstrap interval** of the euro difference (model minus best naive) lies **strictly above zero**.
3. That same difference meets or exceeds the **minimum economically meaningful gain** in €/MW/year that the human confirms in Step 1 (proposed below).

If any of these fail, the reported result is **"not distinguishable from naive"** at that lead (or overall), with all numbers shown plainly. Negative results are success for the experiment.

## Proposed minimum gain (human confirmation required)

**Proposed floor: 1 500 €/MW/year** of model-over-best-naive net profit on the 1 MW / 1 MWh configuration, required on test months and hold-out.

**Reasoning.**

- The default degradation cost is 10 €/MWh of throughput. A battery that cycles roughly one full charge equivalent per day moves on the order of 0.5 MWh/day → ~1 800 €/year of degradation alone at 1 MW nameplate. Gains smaller than ~1 000 €/MW/year are hard to separate from assumption noise (efficiency, fee, threshold tuning) and bootstrap width.
- At illustrative spreads of 30–80 €/MWh (MWh-scale imbalance vs day-ahead), one correctly timed 15-minute leg captures order of 0.25 MWh × spread × efficiency → roughly 7–18 € per quarter-hour. **1 500 €/year** is on the order of **one to two such legs per day** on average, after costs — ambitious but not fantasy for a sign model, and low enough that we do not require national-fleet scale.
- The hold-out is only two months; requiring the same €/MW/year floor there avoids declaring victory on autumn/winter test months alone.

**Confirmed by the human on 2026-12-18: 1 500 €/MW/year** (Step 2 may proceed after commit of this change set).

## What changes

- Verification spikes **V27** (publication lags), **V28** (base rates and naive skill), **V29** (regulatory rules check) recorded in `docs/verification.md` with scripts in `spikes/`.
- As-of feature table at prediction cycle **T** = `start(Q) − lead` for targets on delivery interval **Q**; rolling monthly origin refit; hold-out apart; replay rows only (`quality_flag = replay`).
- Baselines: climatology (hour × month), persistence of last published dominating direction, sign of latest `calculated_imbalance`.
- Models: multinomial logistic regression, then gradient boosting (`sklearn.ensemble.HistGradientBoostingClassifier`; LightGBM only if already pinned and justified in `docs/dependencies.md`).
- Metrics per lead: log loss, Brier score, accuracy vs base rate, calibration, day-bootstrap 95 % intervals.
- Virtual battery backtest (1 MW / 1 MWh and 1 MW / 2 MWh): imbalance-only positions; policies compared — do nothing, persistence-direction, price-threshold heuristic, model policy, perfect-foresight oracle (upper bound, labelled).
- CLI `vahti imbalance --evaluate` → `reports/imbalance_direction.md` (gitignored).
- Formulas in explainer and `docs/benchmark.md`; reuse `settle.py` fee and price fields where possible.

## Capabilities

New:

- `imbalance-direction` — lag-respecting features, baselines, models, probability metrics.
- `imbalance-battery` — euro backtest, policies, sensitivity, report.

Modified (ADDED requirements):

- `settlement` — document battery imbalance-only settlement slice and shared fee assumptions (no new trading product).

## Impact

- Depends on store series documented in `docs/sources.md` (Fingrid imbalance and mFRR/aFRR, ENTSO-E day-ahead price, eSett volumes, wind actual, FG-DA, FG-RT snapshots, `nowcast_blend` replay).
- New runtime dependency: **scikit-learn** (BSD) for logistic regression and HistGradientBoosting; add to `requirements.lock` with licence row in `docs/dependencies.md`.
- Long spikes and full replays run on the **VM** (`AGENTS.md`, `docs/operations.md`).

## Verification items

**New (this change):** V27, V28, V29.

**Existing:** V2 (FG-RT as-of), V8 (day-ahead 15-min), V11 (spread context), V13 (fee), V16 (actual lag), V20/V21 (blend replay, hold-out protocol), V23 (signed euros vs MAE).

## Out of scope

- New data sources, paid data, or non-public feeds without explicit human approval.
- Live trading, bids, orders, or real battery control.
- Intraday market prices (not open; V11).
- Portfolio optimisation across wind and battery; price impact and market power (explicitly ignored — small battery only).
- Archiving this change or shipping a public service.
- Mixing live and replay rows in one evaluation table.