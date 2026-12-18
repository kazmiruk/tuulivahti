# Design: M8 — Imbalance direction research

Market series and regime dates: `docs/sources.md`. Settlement notation: `docs/benchmark.md`. Publication lags: spike **V27** (this change).

## Context

Finland uses single imbalance pricing (since 1.11.2021). Fingrid publishes dominating mFRR direction (dataset 369), imbalance price (319), mFRR/aFRR activations and prices, and from 25.6.2025 calculated imbalance (397, 1 min). The mFRR **energy activation market** starts **4.3.2025** (older mFRR activation series stop). aFRR energy VWAP from **12.6.2024**. ENTSO-E provides day-ahead price (15-min from V8). eSett provides imbalance volumes and fees (V13). Wind actual, FG-DA and FG-RT snapshots are in the M0 store; TV-BLEND replay rows exist from M7.

M7's combination improved MAE but not euros at 15–120 min (V23). This design predicts **directional** targets that map directly to which side of imbalance a small battery would want.

## Goals / non-goals

**Goals:** honest replay evaluation of sign predictability; euro backtest for a 1 MW virtual battery with declared assumptions; clear fallbacks when criteria fail.

**Non-goals:** proving profitability for real assets; regulatory approval of a strategy (V29 only collects citations and open questions).

## Decisions

### D1. Targets and issue times

For each 15-minute delivery interval **Q** and lead **L** ∈ {15, 30, 60, 120} minutes:

- Cycle **T** = `start(Q) − L` (UTC-aware).
- Target **(a):** `mfrr_dominating_direction` at **Q** (−1, 0, +1). Treat as multiclass; optional collapse of rare classes per V28.
- Target **(b):** `sign(P_imb(Q) − P_da(Q))` with a **size bucket** for |spread| (tertiles or fixed €/MWh bands from training months only).

Only rows with both prices and direction observed for **Q** enter evaluation.

### D2. As-of and lags (V27)

Every feature at **T** MUST use store rows with `issued_at_utc ≤ T` (or `ingested_at_utc` only where the catalogue defines no issue time and the verification item allows it).

Spike **V27** measures, per series, the lag from `end(Q)` to the earliest `issued_at_utc` in our store for that value. Features derived from a series apply **`end(Q) + lag_series`** availability, not the interval end itself. If lag cannot be measured, mark **unknown**, use a **conservative default** documented in V27, and **ask the human** before modelling.

Wind actual, FG-RT, FG-DA, blend nowcast: use existing M6/M7/V16 rules.

### D3. Regimes

Stratify reports by:

- Calendar month and hour of **Q** (Helsinki for labels only; storage stays UTC).
- **mFRR energy market:** before vs from **2025-03-04** (`docs/sources.md`).
- **Imbalance pricing change:** before vs from **2026-06-01** (user-specified; **V28 has no quarters in `pricing_2026_06_on` yet** — confirm date in V29 follow-up from Fingrid notices).

Optional: eSett preliminary vs final only for descriptive tables, not as features at **T** unless issue time supports as-of use.

### D4. Training and hold-out

- Rolling **monthly** origin: refit on all complete months strictly before the scored month; first scored month after minimum training window (default 6 months, tuned only on pre-hold-out months).
- **Hold-out:** last two calendar months in the replay window; **no** threshold, feature list, bucket edges or hyperparameters chosen using them.
- **Replay only:** `quality_flag = replay` for blend and any engineered forecast features; live rows excluded from metrics and backtest.

### D5. Models and ablation

Order: climatology → persistence direction → `sign(calculated_imbalance)` → multinomial logistic regression → HistGradientBoosting (same feature matrix). Hyperparameters chosen by rolling validation on pre-hold-out months only.

**Leave-one-group-out** feature ablation: market-only vs adding wind (`actual − FG-DA`, `FG-RT − FG-DA`) vs adding `nowcast_blend − FG-DA` at the lead. Key question: does wind nowcast improve sign metrics beyond market series?

LightGBM only if sklearn insufficient and licence already recorded; default is sklearn.

### D6. Battery backtest

**Assets:** 1 MW / 1 MWh and 1 MW / 2 MWh (second gives more energy-constrained cycling).

**Defaults** in `config/imbalance.yaml`: RTE 0.88, SOC 10–90 %, degradation 10 €/MWh throughput, imbalance fee from `config/settle.yaml` (V13).

**Position:** imbalance-only; no day-ahead or intraday trades. Each quarter, policy chooses charge (take long imbalance exposure), idle, or discharge (short exposure) from predicted class probabilities and expected spread; **decision threshold** fit on training months only.

**Settlement:** actual `P_imb` for energy; fee on |Δenergy|; degradation on throughput. Reuse `settle.py` helpers for fee and price alignment where possible; battery-specific energy accounting in `engine/imbalance_battery.py` (name tentative).

**Policies:** (0) do nothing; (1) persistence-direction; (2) price-threshold heuristic on published prices/lags only; (3) model policy; (4) perfect-foresight oracle — **labelled upper bound, not achievable**.

**Reporting:** €/MW/year (nameplate power), split by month and regime; day-bootstrap 95 % CI; sensitivity to efficiency, degradation and fee ± documented deltas.

**Explicit limitation:** no price impact; valid for small batteries only.

### D7. Success criterion linkage

See `proposal.md`. Euro comparison uses **best naive** between policies (1) and (2) per period. Model must win on test and hold-out with interval rule on test months and ≥ human-confirmed €/MW/year floor.

## Risks / trade-offs

- [Short history for calculated imbalance and mFRR energy] → restrict early months in reports; V28 documents coverage.
- [Regulatory ambiguity for deliberate imbalance taking] → V29; may limit interpretation even if backtest looks positive.
- [Single-zone price; direction vs spread sign may decouple] → report both targets separately.
- [Class imbalance] → metrics include log loss and calibration, not accuracy alone.
- [sklearn new dependency] → pin in lock file; tests synthetic only.

## Open questions

- Exact Fingrid imbalance pricing rule change on **2026-06-01** (confirm in V28/V29).
- Whether **0** dominating direction should be its own class or merged (decide from V28 prevalence).
- Minimum training window length (default 6; spike may suggest 12).