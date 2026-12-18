# Explainer: M8 — Can open data predict imbalance direction for a small battery?

## Summary

This change tests whether **direction** — which way the balancing system is stressed and whether the imbalance price will be above or below the day-ahead price — can be forecast 15–120 minutes ahead from **public data we already collect**, and whether that forecast would have paid for a **1 MW virtual battery** that only takes imbalance positions. It is a research experiment: no trading stack, no live deployment. M7 already showed that cutting megawatt error is not the same as cutting euro cost (V23); here we predict the **sign** targets that matter for imbalance settlement directly.

## The problem

A battery that charges when the system is long and power is cheap, and discharges when the system is short and power is expensive, earns from the spread between imbalance and day-ahead prices. Wrong-way positions pay the spread. Wind forecasts help national portfolios mainly through **volume** error; a battery cares about **price direction** and **system direction** at the delivery quarter.

The question is not "beat Fingrid on wind" but: **do lag-respecting open series — including our wind nowcast — add signal over naive market persistence?**

## Key concepts

- **Delivery quarter Q** — a 15-minute interval; all targets refer to **Q**.
- **Lead L** — minutes before `start(Q)` when the forecast is issued (15, 30, 60, 120).
- **Cycle T** — `start(Q) − L`; every input must be known at or before **T** (V27 lags).
- **mFRR dominating direction** — Fingrid's sign of which balancing direction dominated (−1, 0, +1).
- **Spread sign** — whether `P_imb − P_da` is positive or negative at **Q**.
- **Replay** — historical rows with `quality_flag = replay`; never mixed with live rows in this change.
- **Hold-out** — last two calendar months; no tuning on them.

## How it works

1. **V27** measures publication lags for each candidate series from `issued_at_utc` in the store.
2. **V28** maps base rates (how often each direction/spread sign occurs) and naive persistence skill by hour, month and market regime.
3. **V29** collects Fingrid/eSett text on whether deliberately holding imbalance positions with a battery is permitted; gaps stay open questions.
4. At each (**T**, **Q**, **L**), build **as-of features**: recent calculated imbalance and trend; mFRR/aFRR activations and prices; wind actual minus FG-DA; FG-RT minus FG-DA; TV-BLEND minus FG-DA at this lead (replay); day-ahead price level and steps at quarter/hour boundaries; calendar encodings.
5. **Train** baselines and models with monthly rolling origin; **score** on later months and hold-out.
6. **Simulate** a battery with configurable efficiency, SOC limits, degradation and fee; compare policies in €/MW/year with day-bootstrap intervals.

### Worked example (illustrative numbers, not measured results)

Assume **Q** = 10:00–10:15 UTC, **L** = 60 min → **T** = 09:00. Day-ahead price for the quarter is **60 €/MWh** (known before **T**). At **T**, the last published dominating direction was **+1** (system short). Persistence predicts short again at **Q**.

- If at **Q** the imbalance price is **120 €/MWh** and direction stays short, a battery that **discharged** 0.25 MWh at the imbalance price gains roughly `(120 − 60) × 0.25 × 0.88 ≈ 13 €` on energy (fee and degradation extra).
- If the model instead predicted **long** and the battery **charged**, the same spread costs about **13 €** plus fees.

The backtest sums such quarters over months, subtracts degradation, and compares model vs persistence vs a price heuristic. The **oracle** policy uses the realised sign at **Q** — an upper bound only.

## Decisions and why

See `design.md` D1–D7. The human must confirm the **minimum €/MW/year** gain in the proposal before spikes fix the economic bar.

## How we know it works

- Spike tables V27–V29 in `docs/verification.md`.
- Unit tests on synthetic quarters with hand-checked euro totals and as-of cutoffs.
- `vahti imbalance --evaluate` reproduces report sections from fixtures.
- Success criterion in `proposal.md` judged on test months and hold-out separately.

## Limits and risks

- **Small battery:** price impact ignored; results do not scale to large storage.
- **Regulation (V29):** backtest profit does not imply permission to run the strategy.
- **Short history:** calculated imbalance from 25.6.2025; mFRR energy market from 4.3.2025 (`docs/sources.md`).
- **Hold-out length:** two months cannot prove rare regimes; report intervals honestly as "not distinguishable" when they include zero.

## What it enables next

- A **documented yes/no** on lag-respecting open-data sign models for a small imbalance-only battery, without building a trading stack.
- **Lag defaults** (V27) and regime slices for any later feature that needs as-of market and wind inputs at 15–120 min.
- Input to roadmap priority: if sign models stay **not distinguishable**, effort stays on wind-volume nowcasting (M5–M7); if a future regime passes the euro criterion, a separate product change could explore live policies (still subject to V29).

## Results

### Step 0 spikes (2026-12-18, store from VM)

**V27.** Collector-era Fingrid 15 min series appear **~3 h** after quarter end (median ingest lag), p95 **~5.5–6 h**; conservative modelling cutoff **6 h** after `end(Q)`. Day-ahead price and FG-DA: known from auction/issue rules at cycle T. eSett volumes **not in store** — assumed **45 min** lag until backfill (**needs your confirmation**).

**V28.** Over 53 k quarters (2024-06 .. 2025-12): direction skew **short (−1)** ~59 %; spread `P_imb − P_da` **negative** ~61 %. **Persistence of direction is below the base rate** (58 % accuracy at 15 min vs 59.5 % mode) — a weak naive policy on this history.

**V29.** Public rules require BRP agreements, **split metering** for batteries, and **no within-period netting** of charge/discharge; **≥1 MW** needs production plans to discharge. **Deliberate imbalance arbitrage** and the **2026-06-01 pricing change** are **not verified** — see `spikes/v29_battery_rules.md`.

| Item | Status |
|------|--------|
| Model vs naive €/MW/year | **not distinguishable** on test months (2026-12-18 replay) |

### Full replay (2026-12-18, ~67k quarters 2024-06–2026-12)

Rolling monthly origin, 6-month minimum train, hold-out **2025-11** and **2025-12** (4 590 quarters each lead). FG-RT missing before ~2026-12 is filled from FG-DA; calculated imbalance before 2025-06 is zero-filled (heuristic weak). Blend feature only where replay parquet has rows.

**Spread sign (test months, lead 15 min).** HGB accuracy **0.627** vs climatology **0.619** and spread persistence **0.569**; base rate **0.484**. Logistic log loss **0.799** beats HGB **0.915** on the long test window.

**Spread sign (hold-out, lead 15 min).** HGB **0.695** vs persistence **0.652**; climatology **0.663** (mode class skewed: base rate **0.715**). HGB ablation on hold-out: market **0.641** → wind **0.688** → full **0.695**.

**Direction** follows the same pattern: small lift on test, ~3–5 pp on hold-out over persistence; calc-imb sign remains well below base rate (~0.35 accuracy).

**Virtual 1 MW / 1 MWh battery (imbalance-only).** All realistic policies show **negative** €/MW/year on test (fees + degradation; wrong-way trades). HGB **−10 441** vs heuristic **−28 384** or persistence **−32 936** (lead 15, test) — model **cuts losses** but does not reach profitability. Perfect-foresight oracle **+52 931** on test shows headroom if sign were known.

**Success criterion (≥1 500 €/MW/year vs best naive, bootstrap > 0 on test).** Mean HGB−naive gap on test is positive (e.g. **+14 150 €/MW/year** at 15 min) but **day-bootstrap 95 % interval crosses zero** → formal verdict **not distinguishable from naive**. Hold-out months look better in gap terms but are only two calendar months and cannot carry the criterion alone.

**Conclusion.** Open data carries **modest** lag-respecting signal for spread/direction in recent regimes, and wind features help on hold-out ablation, but on the long test history the approach **does not yet prove** a deployable imbalance-only battery edge under the pre-registered euro test.

### Follow-up (2026-12-18): regimes, thresholds, sensitivity, VM eSett

**`calc_imbalance_era` slice** (non-zero calc imbalance, from 2025-06-25): ~32k test quarters. Spread sign at 15 min: logistic **0.651** accuracy vs HGB **0.632** (test); `sign(calc)` **0.417** — calc helps vs zero-filled history but does not beat climatology. **`hgb_thresh`** (probability threshold tuned on train): on this slice test battery **−1 437 €/MW/year** vs hard **HGB −10 4k** on full history — less trading, smaller losses; gap vs naive often passes bootstrap on test but **absolute €/MW/year stays negative**.

**`fg_rt_snapshot_era`** (from 2026-12-02, real FG-RT only): **no scored months** locally — fewer than six train months before hold-out in snapshot era; report section omitted until VM/local store has longer FG-RT history.

**Sensitivity** (lead 15, pooled test, `hgb_thresh`): fee ×0.5–1.5 and degradation 0–20 €/MWh move net result by **~3–4 k €/MW/year**; all grid points **remain negative** on `calc_imbalance_era`.

**VM eSett backfill** (`spikes/m8_vm_followup.sh`, 2026-12-18/19): after chunking fix (`backfill_chunk_days: 31`) and deploy **`bcf828d`**, **`esett_imbalance_mwh`**, wind and total production each **~124k rows** from **2023-05-22** through **2026-12**; `esett_fee_imbalance` backfilled. Bulk rows still share one `issued_at_utc` per pull — **V27 keeps assumed 45 min** for eSett until live `vahti update` revisions accumulate. FG-RT cannot be backfilled (snapshots only from collector start).

## Glossary

| Term | Meaning |
| --- | --- |
| Spread sign | Sign of `P_imb − P_da` at delivery quarter **Q** (−1, 0, +1). |
| Dominating direction | Fingrid mFRR dominating direction at **Q** (market stress sign). |
| Virtual battery | Counterfactual 1 MW storage with imbalance-only settlement in replay. |
| Best naive | Better of persistence-direction and calculated-imbalance heuristic per period. |
| `hgb_thresh` | Model policy that trades only when class probability exceeds a threshold tuned on train months. |