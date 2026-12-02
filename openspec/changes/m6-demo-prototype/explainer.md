# Explainer: M6 — Demo prototype: hub-height wind, Kalman correction, euros, API and UI

## Summary

M6 builds, in weeks rather than months, one complete and honest chain on data that is available today: a weather model's wind at turbine height, corrected by a Kalman filter that watches how much the Finnish wind fleet actually produces, turned into a production forecast with uncertainty, valued in balancing euros, and published as a web page and an API. Satellites are included as a measured input, not as a promise: whether they help over Finland at 60–70°N is itself a result of this change (V5). It does not claim to beat Fingrid's rolling forecast; those need months of live data (M2–M5). It runs locally; the VM only collects. What it shows is the mechanism, the data behind it and the size of the effect on a replayed history.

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
- **AMV (atmospheric motion vector)** — a wind estimate from tracking clouds or water-vapour patterns between consecutive satellite images; it belongs to a pressure level, not to turbine height.
- **Satellite departure** — satellite vector minus model wind at the same place and level; a large consistent departure upwind says the model is wrong there.
- **Replay** — running the system over past data with every input restricted to what existed at each moment; labelled so it is never confused with live results.

## How it works

1. **Background.** At each 15-minute cycle, for every valid time, the ECMWF row issued last at or before the cycle gives the 100 m wind at about a dozen points (V3, D1). The points and capacity shares are configured (assumption, V14, D2); the fleet background wind is the weighted mean of the point speeds (speed first, then mean) and is interpolated linearly between the 3-hourly valid times. A newer run replaces an older one only after its upload time; in the replay the archive has the 00 and 12 UTC runs only, so replay backgrounds are up to 12 hours old where live ones are up to 6 (a conservative bias).
2. **Power curve.** A monotone curve maps fleet wind to production per unit of capacity (`wind_capacity_fcst_basis`): bin means in 0.5 m/s wind bins made non-decreasing by isotonic regression, fitted at the start of each month on the preceding month (D3, D5, V17; a month needs at least 25 days of history; a longer window mixes seasons and biases the curve). A short window lacks the strongest winds, so above the winds it has seen the curve follows one fitted on the preceding 12 months (V19). Illustrative values: 6 m/s → 30 %, 7 → 45 %, 8 → 62 %, 9 → 78 %, 10 → 90 %. The curve flattens below 1 (the fleet never produces all of its capacity at once); that plateau is the reference for the next step.
3. **Effective wind.** Each measured production share (the 3-minute series averaged to 15 minutes, known 6 minutes after the interval ends, V16) is turned into a wind through the inverse curve. Between 10 % and 85 % of the curve's plateau this is well defined; outside it the wind cannot be read from production as a number, but it is still a bound: on the plateau the wind is at least that of the upper edge, near zero at most that of the lower edge, and the filter moves the correction to that edge only if the current estimate is on the wrong side of it (V15, V19). Inside the range, the noise of the observation in m/s is `sqrt(floor² + (σ_y / slope)²)`: where the curve is flat a production error means a large wind error, so the update is weak.
4. **Filter.** The state is the correction r (m/s) at the time of the last usable observation. Later, it decays, `r → e^(−Δt/τ) r`, and its uncertainty grows toward its long-run value σ_clim (`docs/engine.md` section 4); an invertible observation pulls it toward the measured difference in proportion to how much it is trusted (D4). Before each month, σ_clim is measured on the training window (the spread of effective wind minus background) and τ (45 minutes to 12 hours) and σ_y are chosen from a small grid by the error of 1-hour and 3-hour forecasts on that window only.
5. **Forecast.** For a lead h the corrected wind is the background at the target time plus `e^(−Δt/τ)` times the current correction, where Δt counts from the last usable observation (about 45 minutes old at a cycle: the interval's length, the publication lag and the cycle alignment). Its uncertainty is passed through the curve to get P10, P50 and P90 production for leads of 15 minutes to 6 hours, stored with the cycle time as `issued_at_utc`.
6. **Euros.** The settlement calculator of M0 values the day-ahead forecast alone against the same position corrected with the TV-KF P50 issued at least 60 minutes before delivery (and, for comparison, with the plain background through the curve and with persistence of production), with the correction traded at the day-ahead price ± a spread of 0, 5 or 10 €/MWh (D6).
7. **Publishing.** A satellite step runs alongside: Meteosat atmospheric motion vectors are compared with the model wind at their own height, giving a "satellite departure" over Finland and upwind of it; it is displayed on a map; it would enter the filter only if it measurably helped (D10), and in the test it did not (V18). A read-only API and a web page, both served locally, show the data that exist, the wind chain with the vectors, forecast versus actual and the savings (D7, D8). The savings page splits the result by month and by market regime (imbalance price above, close to or below the day-ahead price, threshold 10 €/MWh by default) and shows negative savings as they are. The map draws only the accepted vectors and states how many were rejected and why (low quality index, missing pressure or wind, implausible speed above 100 m/s); the black lines are the ECMWF wind at the same position and pressure. The departure (vector minus model, per box and layer, with the number of vectors) is computed for every slot from the newest model run that had been uploaded when the vectors were published, and charted; the method page states that the satellite is not used in the filter and why.

**Worked example (illustrative numbers).** Fleet capacity 8 000 MW. At 14:00 the background says 8.0 m/s, i.e. 62 % = 4 960 MW expected; the fleet delivers 3 600 MW = 45 %, which the curve reads as 7.0 m/s. The correction is −1.0 m/s. For 15:00 the background says 9.0 m/s (6 240 MW, which is also close to what the day-ahead forecast promised). With τ = 90 minutes the correction is still `−1.0 · e^(−60/90)` = −0.51 m/s, so the corrected wind is 8.49 m/s ≈ 69.8 % = 5 584 MW. Suppose production at 15:00 is 5 600 MW. Without the correction the 15-minute interval is short by (6 240 − 5 600) × 0.25 = 160 MWh; at a day-ahead price of 60 and an imbalance price of 150 €/MWh the cost is 160 × 90 = 14 400 € (fee left out). With the correction the position is lowered by 164 MWh, which costs 164 × 5 = 820 € of spread; the remaining imbalance is +4 MWh, a gain of 360 €. Net cost 460 €, saving about 13 900 €. One interval is no evidence; the report sums over months and shows the days where the correction hurt.

## Decisions and why

### ECMWF 100 m wind as the background
- **Chosen:** IFS 0.25° from the public Google Cloud mirror of the open data (the AWS bucket throttled on the day of the backfill; same files and upload times, a config switch; open, keyless, archive from 2025-01-01 with 100 m wind verified, single fields by byte range).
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

### Local service, no authentication
- **Chosen:** API and UI on 127.0.0.1 over a locally pulled store; the VM only collects (D9).
- **Alternative:** public hosting with TLS, authentication and a licence guard. Dropped for now: it adds an attack surface and the ENTSO-E terms question (V9), and the interview does not need it.
- **Cost:** others cannot open the page without the maintainer; exposing it later needs the licence guard first.

### Satellite as optional second observation
- **Chosen:** use AMV departures in the filter only if the coverage gate passes and the hold-out error improves (D10). Outcome: the gate passed (through the upwind box), the test found no gain, so the satellite is a map and a departure chart, not a filter input.
- **Alternatives:** own optical flow on images (M3, too long for the prototype); AMV speed used directly as hub-height wind (wrong height).
- **Cost:** a negative result: the satellite adds nothing to the nowcast here. It is documented with the map still shown.

## How we know it works

- Synthetic data with a known decaying correction (`tests/test_engine_curve_kalman.py`, `tests/test_nowcast.py`): the filter recovers the correction, its 15-minute and 1-hour forecasts are closer to the truth than the plain background by the amounts theory gives, the monotone curve is recovered, and the P10–P90 band covers 65–92 % of actuals (80 % nominal). In that synthetic world persistence of production is stronger than the filter at the shortest leads, because the wind there is smoother than the model error; the real replay decides how the filter compares with persistence (baseline in the report).
- A leakage test: changing any input issued after a cutoff leaves the forecast for that cutoff unchanged.
- Hand-calculated settlement of the variant on a few intervals, as in M0.
- API tests for read-only behaviour, the as-of query, loopback binding, attribution and the absence of secrets in responses (`tests/test_api.py`); UI tests that every page links to the limits page, loads no external resource and that the method page states the satellite status.
- Satellite: a recorded BUFR fixture decodes to the expected vectors; departures use only runs and vectors available at the cutoff (`tests/test_departures.py`: interpolation exact on a linear field, run choice follows upload times, the known offset is recovered, too few vectors give no value); the use decision rests on a regression test of the correction and of the nowcast error on the departure (`spikes/v18_amv_signal.py`, V18), run on the stored real vectors.
- One-sided observations and the curve tail (V19): a single plateau observation raises the correction to the edge and does nothing when the background is already above it, a near-zero observation does the mirror image, both are inert when switched off, and a curve fitted on winds up to 9 m/s takes the plateau of a longer curve without changing its own part (`tests/test_nowcast.py`, `tests/test_engine_curve_kalman.py`). Their value on real data was measured on the months before the hold-out and then in it.
- A leakage test on a five-month synthetic replay: changing observations and background issued after a cutoff leaves every forecast issued before it unchanged, and the fit of a month ignores the month itself.
- **What would prove the idea wrong:** TV-KF no better than the plain background curve after the first hour of lead, or no saving against FG-DA in the replay. The pages show that outcome unchanged.

## Limits and risks

- Satellite vectors over Finland (60–70°N) may be sparse, especially in the dark and at low levels (V5a); they may add nothing. No comparison with Fingrid's rolling forecast (not available as history, V2). The prototype shows a mechanism, not a win over the official forecast.
- Replay on 2025 onward only; results are labelled replay and are not live evidence.
- The filter is behind persistence of production at 15 and 60 minutes ahead (hold-out); its value is at 1–4 hours, where it beats persistence and, up to about 2.5–4 hours, the day-ahead forecast. In euros persistence is the better correction at a 60-minute lead. A blend of persistence and the filter at short leads is the obvious next step and is not built.
- The hold-out is one autumn month; one winter month and no summer month, so the seasonal behaviour of the one-month curve is only tested by the monthly refit itself.
- The wind implied by production is unreliable near rated power and during curtailment (V15).
- The fleet points and weights are assumptions (V14).
- Savings are hypothetical for a national portfolio at an assumed intraday spread (V11).
- The service has no authentication and is meant for the local machine only; it must not be exposed without a licence guard and access control.

## What it enables next

- Replacing the fixed points with the registry and clusters (M1).
- Own optical flow and image-based analysis on top of the vector comparison (M3); full satellite inputs with FCI imagery (M2).
- Running the benchmark against Fingrid's rolling forecast once enough live snapshots exist (M5).

## Results

Measured on the local store on 2026-12-02; every number can be reproduced with `vahti nowcast --replay`, `GET /api/v1/...` and the spikes named in `docs/verification.md`. All nowcast numbers are **replay**: ECMWF runs 00 and 12 UTC only, monthly refit on earlier data, 2025-02-01 to 2026-12-02 (January 2025 has no training month), 63 281 intervals per lead (mean production 2 483 MW). The hold-out is the last two replay months, here 2026-11-01 to 2026-12-02 (3 009 intervals per lead), which no setting was chosen on.

**Forecast error (mean absolute error in MW, whole replay | hold-out).**

| Lead | TV-KF | Persistence | Background curve | FG-DA |
|---|---|---|---|---|
| 15 min | 221 \| 267 | 175 \| 176 | 505 \| 596 | 427 \| 407 |
| 60 min | 289 \| 330 | 296 \| 296 | 506 \| 596 | 427 \| 408 |
| 120 min | 355 \| 390 | 440 \| 448 | 508 \| 595 | 427 \| 408 |
| 180 min | 398 \| 431 | 566 \| 584 | 509 \| 591 | 427 \| 409 |
| 360 min | 466 \| 508 | 856 \| 933 | 514 \| 582 | 427 \| 408 |

What this says: the filter cuts the error of the plain weather-model curve by 56 % at 15 minutes, 43 % at 60 minutes, 30 % at 2 hours, 22 % at 3 hours and 9 % at 6 hours (the main result); it beats persistence from about 1 hour (replay) or 2 hours (hold-out) ahead, and beats the day-ahead forecast up to 4 hours in the replay (up to about 2.5 hours in the hold-out); it is **worse than persistence at 15 minutes (by 26 % in the replay, 52 % in the hold-out) and, in the hold-out, at 60 minutes (330 vs 296)**, and worse than FG-DA beyond 4 hours. The P10–P90 band holds 82 % (15 min) to 74 % (6 h) of the actuals (80 % nominal). The hold-out has a bias of −150 to −250 MW (the autumn curve fitted on October underestimates November); over the whole replay the bias is −13 MW.

**Euros (hypothetical national portfolio, lead time 60 minutes, share of the baseline imbalance cost saved).** The baseline, FG-DA alone, costs 186.7 M€ over the replay (11 300 €/MW and year; imbalance costs of the whole fleet, an upper bound for any single portfolio).

| Spread | TV-KF, replay \| hold-out | Persistence, replay \| hold-out | Background curve, replay \| hold-out |
|---|---|---|---|
| 0 €/MWh | 46.5 % \| 62.3 % | 58.9 % \| 81.3 % | −8.9 % \| 24.8 % |
| 5 €/MWh | 29.7 % \| 49.9 % | 37.8 % \| 66.6 % | −26.8 % \| 11.1 % |
| 10 €/MWh | 12.8 % \| 37.5 % | 16.7 % \| 51.9 % | −44.7 % \| −2.5 % |

At a 60-minute lead persistence is the better correction in euros as well. At a 180-minute lead TV-KF is ahead of persistence over the replay (14.3 % against 5.0 % at spread 0) and in the hold-out at spreads 5 and 10 (27.3 % against 19.9 %, 15.4 % against −0.6 %), level at spread 0 (39.2 % against 40.4 %); over the replay both lose money at spread 5 and 10 and a 180-minute lead (TV-KF −2.9 % and −20.1 %). The saving shrinks quickly with the assumed spread because intraday prices are not open data: the spread is an assumption, not a measurement. 1 021 of 64 272 intervals (1.6 %) are excluded because the replay has no correction for them.

**Satellite (Meteosat AMV, 2026-09-01 to 2026-12-02, 4 416 half-hour slots).** The coverage gate passes (98 % of the slots in finland + upwind hold at least 5 vectors) only through the box upwind of Finland; over Finland itself it is 48 % (67 % by day) and almost zero in December. The AMV departure from ECMWF (observation minus model at the vector's own position, pressure and time) carries no usable information about the fleet's wind correction or the nowcast error on 636 hours (V18): correlations −0.35 to +0.27 without a stable sign, hold-out skill at most 5 % of the variance, change of the TV-KF error −2.3 % to +2.8 % against a bias-only correction. **The satellite is therefore not used in the filter.** The map, the counts and the departures remain as an inspection tool.

**Deviations from the plan.**
- *ECMWF mirror.* The AWS bucket throttled (HTTP 503) on the day of the backfill; the Google Cloud mirror (same files and upload times) is the default `base_url`; the archive backfill takes only the 00 and 12 UTC runs.
- *Training window.* One month instead of six (V17): with six months the autumn bias was about −450 MW.
- *Filter changes after the first replay (V19).* The first replay showed the filter blind at the ends of the curve and its curve plateau too low in quiet months; one-sided observations and a 12-month curve tail were added (spec scenario added). They cut the error before the hold-out by 2–16 % (15 min 258 → 218 MW, 60 min 321 → 287, 360 min 475 → 464) and the hold-out error by 17 % at 15 minutes, 9 % at 60 and 4 % at 120; at 180 and 360 minutes the hold-out is within ±1 % (436 → 431, 505 → 508).
- *Persistence variant.* Added to the settlement (`fg-da+persistence`) because the filter has to beat it; it does not at short leads.
- *Second observation (2b.5).* Not built as a filter variant; tested as a regression on the departure, which found nothing (V18).
- *Satellite archive.* Backfilled from 2026-09-01 (three months), departures from 2026-10-15 (pressure-level crops).
- *VM.* It collects only (ECMWF, AMV, Fingrid, ENTSO-E on a 5-minute timer); the nowcast, API and UI run locally (D9). Two laptop addresses are allowed through the VM's network security group.
- *Gap.* The local store has no ECMWF run for 2026-12-01 03:00–11:00 UTC (the 00 UTC run reached the mirror at 11:17); the replay shows a gap in the forecast there.

**What the numbers do not show.** No comparison with Fingrid's rolling forecast (no history, V2); no live forecast has been evaluated yet (the VM collects, the live nowcast runs locally on pulled data); the prices behind the savings are day-ahead and imbalance prices, not intraday prices; the hold-out is one autumn month.

## Glossary

- **Capacity-weighted mean** — an average in which each point counts in proportion to the wind capacity it stands for.
- **Cut-in and rated speed** — the wind at which a turbine starts producing, and the wind at which it reaches full power.
- **P10, P50, P90** — values that the outcome is expected to stay below with probability 10 %, 50 % and 90 %.
- **AMV (atmospheric motion vector)** — a wind estimate from tracking clouds or water-vapour patterns between consecutive satellite images; it belongs to a pressure level, not to turbine height.
- **Satellite departure** — satellite vector minus model wind at the same place and level; a large consistent departure upwind says the model is wrong there.
- **Replay** — a past period run through the system with every input limited to what existed at the time.
