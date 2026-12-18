# V29: Rules check — battery and deliberate imbalance positions (Finland)

Purpose: record what public Fingrid and eSett documents say about how a battery is settled in imbalance, and what remains unverified for **deliberately** taking imbalance exposure. This is not legal advice.

References (checked 2026-12-18):

- [Nordic Imbalance Settlement Handbook v5.6](https://www.esett.com/app/uploads/2026/11/NBS-Handbook-v5.6.pdf) (eSett, effective 16 Nov 2026 in handbook header).
- [Fingrid general terms concerning imbalance settlement (from 01.11.2026)](https://www.fingrid.fi/globalassets/dokumentit/en/electricity-market/reserves/valid-from-01.11.2026-fingrid-oyj-general-terms-and-conditions-concerning-imbalance-settlement.pdf).
- [Fingrid: Reserve Market and Balance Service Days 2026](https://www.fingrid.fi/globalassets/dokumentit/fi/sahkomarkkinat/tasesahko/tasepalvelupaiva-2026-eng.pdf).

## What the documents say (summarised)

**Balance responsible party (BRP).** A market participant with agreements to Fingrid and eSett plans schedules per imbalance settlement period and is **financially responsible for imbalances** in each period (Fingrid terms §3; NBS Handbook §4).

**Energy storage metering (Finland).** Storage is registered as **two metering points**: consumption when charging, production when discharging. **Netting charge and discharge within the same imbalance settlement period is not permitted** for energy storage, except where national rules expressly allow (NBS Handbook §4.6, Table 8; Fingrid terms §8.2.4).

**≥ 1 MW storage.** Discharging is production; charging is consumption; a **production plan is required for discharging** (NBS Handbook §4.6.1; Fingrid terms §8.2.4).

**&lt; 1 MW storage.** Same consumption/production split; handbook table states **no production plan** required for &lt; 1 MW in Finland.

**Co-location with another production unit.** Discharge may be **netted and reported as production** of the connected unit; **charging must be reported separately as consumption** and not netted against that unit’s production (NBS Handbook §4.6.1; Fingrid terms §8.2.4).

**Imbalance settlement mechanics.** Imbalances combine scheduled trades, metered consumption/generation, and imbalance corrections per period; eSett invoices automatically (Fingrid terms §3).

## Open questions (not verified from these sources)

1. **“Deliberate” imbalance arbitrage.** Neither handbook nor Fingrid terms reviewed here define whether a BRP may **intentionally** leave storage positions that create imbalance exposure to earn the single imbalance price, as opposed to scheduling errors. The M8 backtest models **financial settlement** of imbalance-only energy; it does **not** prove such behaviour is allowed or practical under scheduling, production-plan, and market-manipulation rules.

2. **Production plans vs passive imbalance.** For ≥ 1 MW, discharging requires production plans. Whether a strategy framed as “take imbalance via charging/discharging without DAM/ID trades” must be pre-declared in plans is **not** confirmed in this spike.

3. **Imbalance pricing change 2026-06-01.** Referenced in the M8 brief; **not** located in the documents read for V29. Confirm from Fingrid market notices before stratifying regimes on that date.

4. **eSett volumes in our store.** EXP13/EXP16 rows are absent locally; preliminary vs final timing for features at prediction time is **assumed** 45 min in V27 until eSett backfill exists on the VM.

5. **Market abuse / manipulation.** ENTSO-E and national supervision frameworks were **not** searched in this spike.

## Implication for M8

Proceed with the **virtual** imbalance-only backtest as a **counterfactual** on published prices, label results as ignoring scheduling and regulatory constraints, and keep V29 open questions in the explainer until the human or a legal review closes them.