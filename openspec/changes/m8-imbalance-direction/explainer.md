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

## Results

### Step 0 spikes (2026-12-18, store from VM)

**V27.** Collector-era Fingrid 15 min series appear **~3 h** after quarter end (median ingest lag), p95 **~5.5–6 h**; conservative modelling cutoff **6 h** after `end(Q)`. Day-ahead price and FG-DA: known from auction/issue rules at cycle T. eSett volumes **not in store** — assumed **45 min** lag until backfill (**needs your confirmation**).

**V28.** Over 53 k quarters (2024-06 .. 2025-12): direction skew **short (−1)** ~59 %; spread `P_imb − P_da` **negative** ~61 %. **Persistence of direction is below the base rate** (58 % accuracy at 15 min vs 59.5 % mode) — a weak naive policy on this history.

**V29.** Public rules require BRP agreements, **split metering** for batteries, and **no within-period netting** of charge/discharge; **≥1 MW** needs production plans to discharge. **Deliberate imbalance arbitrage** and the **2026-06-01 pricing change** are **not verified** — see `spikes/v29_battery_rules.md`.

| Item | Status |
|------|--------|
| Model vs naive €/MW/year | pending (Section 3–4) |