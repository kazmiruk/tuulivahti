# Explainer: M6 — Demo prototype: hub-height wind, Kalman correction, euros, API and UI

## Summary

M6 builds, in weeks rather than months, one complete and honest chain on data that is available today: a weather model's wind at turbine height, corrected by a Kalman filter that watches how much the Finnish wind fleet actually produces, turned into a production forecast with uncertainty, valued in balancing euros, and published as a web page and an API. It does not use satellites and does not claim to beat Fingrid's rolling forecast; those need months of live data (M2–M5). What it shows is the mechanism, the data behind it and the size of the effect on a replayed history.

## The problem

Three things make a quick demo risky:

1. **Leakage.** A forecast that quietly uses a weather run published after the forecast moment, or reanalysis data, looks far better than it is. Every input here carries the time it became available to us (V3).
2. **Wind is not power.** Production depends on wind speed through a curve that is steep in the middle and flat near cut-in and rated power. A wind error there matters 3 times more than its size suggests, and above rated power it does not matter at all.
3. **Money, not metres per second.** A correction is only useful if it changes the imbalance cost after fees and the cost of trading the correction.

## Key concepts

- **Background wind** — the ECMWF IFS 100 m wind averaged over capacity-weighted points in Finland; our proxy for hub-height wind (assumption, V14).
- **Fleet power curve** — fleet production per unit of capacity as a function of wind, fitted on past data.
- **Effective wind** — the wind at which the curve gives the production actually measured now.
- **Kalman filter** — a method to combine a prediction with a noisy measurement, weighting each by its uncertainty. Here the quantity tracked is the *correction*: effective wind minus background wind.
- **Decay time τ** — how long the correction stays useful; after τ·ln 2 half of it is gone.
- **Replay** — running the system over past data with every input restricted to what existed at each moment; labelled so it is never confused with live results.

## How it works

1. **Background.** At each 15-minute cycle the newest ECMWF run that already existed (its upload time is at or before the cycle) gives the 100 m wind at about a dozen points (V3, D1). The points and capacity shares are configured (assumption, V14, D2); a fleet background wind is their weighted mean.
2. **Power curve.** A monotone curve maps fleet wind to production per unit of capacity (`wind_capacity_fcst_basis`), fitted monthly on the preceding six months (D3, D5). Illustrative values: 6 m/s → 30 %, 7 → 45 %, 8 → 62 %, 9 → 78 %, 10 → 90 %.
3. **Effective wind.** From the latest actual production the curve is inverted. Between about 10 % and 85 % of capacity this is well defined; outside it the wind cannot be read from production, so the filter takes no update (V15).
4. **Filter.** The state is the correction r (m/s). Between cycles it decays, `r → e^(−Δt/τ) r`, and its uncertainty grows toward its long-run value (`docs/engine.md` section 4); an invertible observation pulls it toward the measured difference in proportion to how much it is trusted (D4).
5. **Forecast.** For a lead h the corrected wind is the background at that time plus `e^(−h/τ)` times the current correction. Its uncertainty is passed through the curve to get P10, P50 and P90 production for leads of 15 minutes to 6 hours, stored with the cycle time as `issued_at_utc`.
6. **Euros.** The settlement calculator of M0 values the day-ahead forecast alone against the same position corrected with the TV-KF P50 issued at least 60 minutes before delivery, with the correction traded at the day-ahead price ± a spread of 0, 5 or 10 €/MWh (D6).
7. **Publishing.** A read-only API and a web page show the data that exist, the wind chain, forecast versus actual and the savings. Raw series are served only from sources that allow redistribution, with attribution; derived results are served by default (D7, D8).

**Worked example (illustrative numbers).** Fleet capacity 8 000 MW. At 14:00 the background says 8.0 m/s, i.e. 62 % = 4 960 MW expected; the fleet delivers 3 600 MW = 45 %, which the curve reads as 7.0 m/s. The correction is −1.0 m/s. For 15:00 the background says 9.0 m/s (6 240 MW, which is also close to what the day-ahead forecast promised). With τ = 90 minutes the correction is still `−1.0 · e^(−60/90)` = −0.51 m/s, so the corrected wind is 8.49 m/s ≈ 69.8 % = 5 584 MW. Suppose production at 15:00 is 5 600 MW. Without the correction the 15-minute interval is short by (6 240 − 5 600) × 0.25 = 160 MWh; at a day-ahead price of 60 and an imbalance price of 150 €/MWh the cost is 160 × 90 = 14 400 € (fee left out). With the correction the position is lowered by 164 MWh, which costs 164 × 5 = 820 € of spread; the remaining imbalance is +4 MWh, a gain of 360 €. Net cost 460 €, saving about 13 900 €. One interval is no evidence; the report sums over months and shows the days where the correction hurt.

## Decisions and why

### ECMWF 100 m wind as the background
- **Chosen:** IFS 0.25° from the AWS mirror (open, keyless, archive from 2025-01-01 with 100 m wind verified, single fields by byte range).
- **Alternatives:** ERA5 (it assimilates the very observations it would be used to predict, so it cannot be a forecast input); MEPS (10 m wind only in open data).
- **Cost:** the replay starts in 2025; the 2024 parameters are unverified (V3).

### One-state filter instead of a learned model
- **Chosen:** a filter with two or three parameters whose behaviour can be explained and tested with synthetic data.
- **Alternatives:** gradient boosting on residuals (M4 scope, no clean uncertainty); one state per region (the data do not observe regions separately).
- **Cost:** it can only correct a fleet-wide bias; it cannot place a front.

### Fixed points instead of the park registry
- **Chosen:** a dozen weighted points in `config/`.
- **Alternative:** the Energy Authority registry (M1), better but slow to build (V10).
- **Cost:** weights are an assumption; V14 decides whether the demo is credible without the registry.

### Derived results public, raw series only where the licence allows
- **Chosen:** a licence guard on the API (D7).
- **Alternative:** serve everything. Rejected: ENTSO-E and other terms are not yet confirmed (V9).

## How we know it works

- Synthetic data with a known decaying correction: the filter recovers it and its stated uncertainty covers the truth in at least 90 % of steps.
- A leakage test: changing any input issued after a cutoff leaves the forecast for that cutoff unchanged.
- Hand-calculated settlement of the variant on a few intervals, as in M0.
- API tests for read-only behaviour, the as-of query, the licence guard, authentication and the absence of secrets in responses.
- **What would prove the idea wrong:** TV-KF no better than the plain background curve after the first hour of lead, or no saving against FG-DA in the replay. The pages show that outcome unchanged.

## Limits and risks

- No satellite information; no comparison with Fingrid's rolling forecast (not available as history, V2). The prototype shows a mechanism, not a win over the official forecast.
- Replay on 2025 onward only; results are labelled replay and are not live evidence.
- The wind implied by production is unreliable near rated power and during curtailment (V15).
- The fleet points and weights are assumptions (V14).
- Savings are hypothetical for a national portfolio at an assumed intraday spread (V11).
- A public API needs a licence guard and rate limits; Basic authentication is available but is not a security boundary for sensitive data.

## What it enables next

- Replacing the fixed points with the registry and clusters (M1).
- Adding satellite-derived winds as a second observation type to the same filter (M2, M3).
- Running the benchmark against Fingrid's rolling forecast once enough live snapshots exist (M5).

## Results

To be filled after implementation.

## Glossary

- **Capacity-weighted mean** — an average in which each point counts in proportion to the wind capacity it stands for.
- **Cut-in and rated speed** — the wind at which a turbine starts producing, and the wind at which it reaches full power.
- **P10, P50, P90** — values that the outcome is expected to stay below with probability 10 %, 50 % and 90 %.
- **Replay** — a past period run through the system with every input limited to what existed at the time.
