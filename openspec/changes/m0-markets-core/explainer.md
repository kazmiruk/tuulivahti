# Explainer: M0 — Markets core and first showcase

## Summary

M0 builds the foundation everything else is measured on. It collects Finnish market and wind data from Fingrid and ENTSO-E into a local store that remembers *when* each forecast was known, starts recording Fingrid's rolling wind forecast every 15 minutes, and adds a calculator that turns any wind forecast into imbalance euros. Its first output is already a result: how much Fingrid's day-ahead wind forecast error would have cost a portfolio equal to the Finnish wind fleet in 2024–2026. Later milestones (satellites, nowcasts, the benchmark) all plug into this store and this calculator.

## The problem

The project claims it can see wind deviations earlier than the official forecast. To test that claim we need three things that do not exist in one place today:

1. **Fingrid's forecasts as they were at each moment.** If you download Fingrid's rolling forecast for yesterday 14:00 today, you probably get the last version issued minutes before 14:00 (to be confirmed in V2). Its error is tiny. Compare a model that forecasts two hours ahead against that number and Fingrid looks unbeatable; use it as a model input and the model looks brilliant. Either way the result is wrong. The history has to be recorded while it happens — it cannot be reconstructed later.

   ![As-of snapshots](/docs/images/asof-snapshots.svg)

   *Two hours before delivery the forecast was still far off; an overwritten history only shows the last, nearly correct value (illustrative data).*
2. **Market prices aligned with wind data**, at their native resolution, across market changes in 2024–2025.
3. **A way to express forecast quality in money**, because a forecast that is slightly worse on average but right on the expensive hours is worth more.

## Key concepts

- **Day-ahead market** — an auction on day D-1 (gate 12:00 CET) that sets a price for every delivery interval of day D in each bidding zone; Finland is zone FI. Resolution moved from hourly to 15 minutes (exact date: V8).
- **Intraday market** — trading after the day-ahead auction to correct positions until shortly before delivery (gate closure: V11).
- **Balance responsible party and imbalance** — every producer or retailer belongs to a party that must match its traded position with actual production or consumption in each 15-minute period. The difference is its imbalance.
- **Single imbalance price** — since 1.11.2021 Finland settles all imbalances at one price per period, regardless of direction. Fingrid publishes it (dataset 319).
- **mFRR** — manual frequency restoration reserve: bids that Fingrid activates up or down to balance the system. Since 4 March 2025 activations run on the Nordic mFRR energy activation market at 15-minute resolution. The direction that dominates in a period is published (dataset 369).
- **FG-DA and FG-RT** — Fingrid's day-ahead wind forecast (dataset 246, published once at 12:00 EET for the next day) and its rolling forecast (dataset 245, 72 hours ahead, updated every 15 minutes using measurements from individual parks and several weather providers).
- **As-of, `issued_at_utc`** — the moment a forecast value became available. A comparison or a model is only fair if it uses values issued before its cutoff.
- **Snapshot** — a full copy of a forecast horizon saved at a moment in time, so that later overwrites at the source do not erase what was known then.

## How it works

```mermaid
flowchart LR
  CAT[config/catalog.yaml] --> PL[Source plugins<br/>Fingrid, ENTSO-E]
  PL -->|update every 5 min<br/>backfill with checkpoints| ST[(Parquet store<br/>long format)]
  ST --> Q[Quality report]
  ST --> SE[Settlement]
  SE --> R[Report v0]
```

1. **Catalogue.** Each series is one entry: key, source, dataset ID, unit, expected resolution and flags (`forecast`, `snapshot`, `not_as_of`). Forecast entries also say how their issue time is determined (`issue_rule`, see step 4), and snapshot entries how far ahead one snapshot reaches (`snapshot_horizon_s`, 259 200 s = 72 h for FG-RT). The shipped catalogue holds the 23 Fingrid series of M0 plus ENTSO-E day-ahead price FI (`da_price_fi`, V8) and wind generation forecasts (`wind_fcst_entsoe_da`, `wind_fcst_entsoe_id`, V14), each with unit, period and `backfill_start` checked against source metadata. The file is validated when a command starts; a faulty entry fails with its name and field (for example `series 'wind_actual_3m' (entry #1): field 'unit': Field required`). Adding a dataset is a config change.
2. **Plugins.** A plugin knows how to fetch a period, take a snapshot and state its licence. The Fingrid client respects the published limits — 10 000 requests per 24 hours and one request every 2 seconds per key — with a token bucket, retries, and a persisted daily counter. A long backfill stops at 95% of the budget and resumes the next day from its checkpoint (one small file per series holding the end of the last chunk that was stored). The request counter lives in the data directory, so it survives restarts and is shared by every process on the machine. The key is sent only in the `x-api-key` header; logs show it as `****` plus the last four characters. The client follows the pages announced by page 1, retries HTTP 429/5xx and network errors with waits of 2, 4, 8 and 16 seconds (or the server's `Retry-After`), and gives up on that series after 5 attempts while other series continue. Example: a 15-minute series needs 96 rows a day, so one request of 20 000 rows covers 208 days and a 2024–2026 backfill is a handful of requests per series. `vahti update` asks each series only as often as it changes (once per native resolution, never more often than every 5 minutes), which is about 2 000 requests a day for all 23 series, and re-fetches from 24 hours before the newest stored row so late corrections and outages are healed; `vahti backfill` fills history in whole-day chunks with a checkpoint after every chunk. Both can run at the same time because writes take a file lock. Dataset 181 (3-minute wind) mixed two different measurements until 2024-04-20, so its catalogue entry starts on 2024-04-21 and earlier history comes from dataset 75. Overwritten forecasts (245, 166) can only be fetched as snapshots: asking for their history is refused, because history that Fingrid may have rewritten would leak the future.
3. **Store.** Every value becomes one row: `key, entity_id, ts_start_utc, ts_end_utc, value, unit, resolution_s, issued_at_utc, source, source_id, quality_flag, ingested_at_utc`. Example: `wind_actual_15m, FI, 2026-12-01 10:00, 10:15, 3412.7, MW, 900, null, fingrid, 75, null, 2026-12-01 10:21`. Resolution is kept as delivered (an instantaneous sample with `endTime == startTime` is stored as a flagged `point_sample` covering the catalogue resolution); when a series switches from hourly to 15 minutes (the imbalance price did on 19.3.2025) one row goes into `resolution_changes` (key, entity, first interval at the new resolution, old and new seconds, detection time) and a warning is logged. A change is a run of at least 3 consecutive intervals at the new length, so glitchy or interleaved rows do not flood the log. Files are Parquet, partitioned `key=<key>/month=<YYYY-MM>/` by the UTC month of `ts_start_utc`; DuckDB reads them all through one view called `series`. Writing is idempotent: a row is identified by `(key, entity_id, ts_start_utc, issued_at_utc)` and the row with the newest `ingested_at_utc` wins, so running an update twice leaves the row count unchanged. `vahti quality` writes `reports/quality.md`: per series covered period, intervals present and expected, gaps longer than 2 intervals (listed, never filled), overlapping intervals, resolution changes, value min/max/null counts, snapshot count with cadence gaps longer than 30 minutes, and a "possibly retired" flag when nothing ended within 10 native resolutions. Example: a 15-minute series with 16 rows and a 3-hour hole shows 16 / 28 intervals and one gap of 12 intervals. `vahti attribution` writes `ATTRIBUTION.md` from what is actually stored: each source with licence, attribution sentence, series and access dates. Rows are rejected (counted, logged per key, never written) when a forecast has no `issued_at_utc`, an observation has one, the interval is not `resolution_s` long, or the source differs from the catalogue.
4. **Issue times.**
   - FG-DA (246): `issued_at_utc` = 12:00 Helsinki time on D-1, i.e. 10:00 UTC in winter and 09:00 UTC in summer. D-1 is counted from the *Helsinki* delivery day, so a quarter-hour at 21:00 UTC on 1 July (00:00 local on 2 July) is issued at 09:00 UTC on 1 July, while 20:45 UTC the same evening (23:45 local on 1 July) was issued a day earlier.
   - FG-RT (245): every `vahti update` saves the whole next 72 hours as a snapshot with `issued_at_utc` = fetch time. That is 72 × 4 = 288 values per snapshot and 96 snapshots a day, about 27 600 rows per day or 10 million per year — small for Parquet.
   - ENTSO-E intraday wind (`wind_fcst_entsoe_id`, 14.1.D, document A69): snapshot like FG-RT with `issue_rule: fetch_time` and `snapshot_horizon_s: 172800` (design D4).
   - ENTSO-E day-ahead wind (`wind_fcst_entsoe_da`, 14.1.D, A01): fetch history in day chunks with `issued_at_utc` = fetch time (V14); internal store only until V9 confirms redistribution.
5. **Leakage guard.** Any table built "as of" a cutoff keeps only forecasts issued at or before it and observations available at or before it; keys flagged `not_as_of` (ERA5) are dropped. An observation counts as available when its interval has ended (`ts_end_utc` plus an optional publication lag, default 0), not at `ingested_at_utc`, because backfilled history is ingested long after the fact. For a day-ahead experiment with cutoff 12:00 Helsinki on D-1, nothing issued at 12:05 can leak in: with cutoff 10:00 UTC, an observation for 09:45–10:00 is in, one for 10:00–10:15 is out. `latest_issue_per_target` then picks, per target interval, the forecast that was current at the cutoff.
6. **Settlement.** For each 15-minute interval:
   - day-ahead position `Q_da` (MWh) from a day-ahead forecast,
   - intraday adjustment `Q_id` from corrections issued at least the lead time (default 60 min) before delivery,
   - imbalance `Δ = Q_actual − Q_da − Q_id`,
   - cost `C = Δ × (P_da − P_imb) + fee × |Δ| + spread × |Q_id|`; the last term is the price of trading a correction at the day-ahead price minus (selling) or plus (buying) the spread, and drops out when there are no corrections (derivation: `docs/benchmark.md`, "Settlement"), where `fee` is eSett's imbalance fee: 1.15 €/MWh in Finland, unchanged since 1.11.2021 (V13; unit assumed €/MWh). eSett also charges a separate volume fee that varies over time; it applies to volumes whatever the forecast error, so it is the same for every variant and left out (assumption, V13).

   **Worked example** (the fee is left out here to keep the arithmetic visible; it would add 1.15 × 25 = 28.75 €). Forecast 1 000 MW for 10:00–10:15, sold day-ahead at 60 €/MWh: `Q_da` = 1 000 × 0.25 = 250 MWh. Actual production 900 MW: 225 MWh, so `Δ` = −25 MWh. The system was short and the imbalance price is 150 €/MWh. Cost = (−25) × (60 − 150) = +2 250 €. Check: revenue = 250 × 60 + (−25) × 150 = 11 250 €; with a perfect forecast it would have been 225 × 60 = 13 500 €; the difference is 2 250 €. If instead the system had been long and the imbalance price were 20 €/MWh, cost = (−25) × (60 − 20) = −1 000 €, a gain. An individual error can earn money when it happens to help the system; a fleet-wide wind error usually *is* the system's error, so it tends to be costly.

   ![Settlement example](/docs/images/settlement-example.svg)

   *The worked example above as a chart: identical −25 MWh error, cost 2 250 € when the system is short, gain 1 000 € when it is long.*

   Intraday corrections are valued at the day-ahead price plus or minus a spread (default 5 €/MWh), because continuous intraday prices are not open data. The report shows 0, 5 and 10 €/MWh.
7. **Documentation workflow.** The project uses its own OpenSpec schema, `spec-driven-explained`: a change cannot get a task list until it has an `explainer.md` like this one. A docs check in CI verifies the required headings, warns when "How it works" has no numbers, blocks archive while Results is still a placeholder, and fails a pull request that changes engine defaults, formulas or thresholds without touching an explainer or reference doc (unless explicitly labelled). Archived explainers are published to `docs/explainers/`.
8. **Report v0.** FG-DA error and its cost by month, with the aFRR energy market (12 June 2024) and the mFRR energy activation market (4 March 2025) marked, plus the five costliest days.

## Decisions and why

### Parquet + DuckDB
- **Chosen:** Parquet files partitioned by key and month, queried with DuckDB.
- **Alternatives:** PostgreSQL/TimescaleDB; SQLite.
- **Why they lose:** a database server is operational overhead for a single-user tool; SQLite is slow for the analytical scans we do (months × series).
- **What it costs us:** no concurrent writers; updates are append-and-deduplicate rather than in-place.

### One long table instead of one table per source
- **Chosen:** long format with `key` and `entity_id`.
- **Alternatives:** wide tables per source.
- **Why they lose:** wide tables break on resolution changes and snapshots (the same target time appears many times with different issue times).
- **What it costs us:** pivots in derived tables.

### Issue time = availability, snapshots for overwritten forecasts
- **Chosen:** publication time for once-published forecasts; fetch time for snapshots.
- **Alternatives:** trust the source's history.
- **Why they lose:** if 245 history keeps only the latest value (V2), it leaks the future.
- **What it costs us:** history of FG-RT starts on the day we start; we must run 24/7.

### Settlement assumptions
- **Chosen:** national fleet as the portfolio; intraday valued at day-ahead ± spread; eSett fee added.
- **Alternatives:** per-park portfolios; real intraday prices.
- **Why they lose:** per-park production is not public (only units ≥100 MW might be, V7); continuous intraday prices are not open (V11).
- **What it costs us:** results are a lower bound (national errors are smoothed) and depend on the spread, so we always show the sensitivity.

### Explainer per change, enforced by tooling
- **Chosen:** a mandatory explainer artifact in the schema plus a CI docs check.
- **Alternatives:** a wiki or README written at the end.
- **Why they lose:** documentation written at the end describes what the code does, not why; it drifts from the code within weeks.
- **What it costs us:** writing time before coding, and occasional label-based exemptions for trivial changes.

## How we know it works

- Settlement matches hand calculations on three sample days to the cent.
- DST days have 92 or 100 quarter-hours locally; recorded tests cover both.
- Running `vahti update` twice adds no rows.
- The quality report shows a snapshot every 15 minutes and lists the known resolution change of the imbalance price on 19.3.2025.
- V2 tells us whether snapshots were necessary. If 245 turns out to keep every issue time, snapshots are redundant but harmless.
- The showcase is weak if FG-DA errors cost almost nothing per MWh; then the story shifts to rare expensive events, which the report already isolates.

## Limits and risks

- Costs are hypothetical; real portfolios trade on their own forecasts → stated in every report.
- National errors are smoothed across parks → results are a lower bound.
- Fingrid retires datasets after market changes → catalogue tolerates retired keys and the quality report flags them.
- API changes → recorded-HTTP tests fail early.
- If FG-DA is ever revised after publication (V2), its issue time rule must change.

## What it enables next

- M1–M2 add weather and satellite sources through the same plugin and store contracts.
- M3–M4 store their own nowcasts with `issued_at_utc`, so they are judged exactly like Fingrid's.
- M5 uses the settlement calculator for the euro comparison and the FG-RT snapshots that start in this milestone.

## Results

Measured on the VM store copied to the laptop on 2026-12-14 (`deploy/vm/pull-data.sh`). Settlement and showcase use the national fleet, spread 5 €/MWh, fee 1.15 €/MWh (V13).

**Showcase (task 8, `vahti report --showcase fg-da`).** 103 188 quarter-hours from 2024-01-01 through 2026-12-14 with day-ahead price, imbalance price, actual production and FG-DA. Monthly mean absolute error of FG-DA (MW) and hypothetical imbalance cost (€); regime label splits at the mFRR energy activation market (4 March 2025); aFRR energy from 12 June 2024 marked on the chart. Illustrative months: 2024-01 MAE 523 MW, cost 15.2 M€; 2024-09 9.5 M€ on 23 September alone (top day); 2025-04-11 8.9 M€ (second). Five costliest Helsinki days: 2024-09-23, 2025-04-11, 2024-12-19, 2025-10-13, 2024-12-20 (`docs/images/showcase-top-days.svg`). Figures and JSON: `reports/showcase_fg_da_metrics.json`, regenerate with `make_figures.py`.

**V2 (task 0.2).** From 2026-12-02 the VM keeps FG-RT snapshots every five minutes. On the store: 1 495 of 1 517 target intervals have more than one forecast value across issue times (up to 280 snapshots per target). FG-DA backfill rows show no revised values per target under the noon issue rule. Snapshots are mandatory; API history alone would not be safe for FG-RT.

**Operations (task 5.4).** Azure VM `vm-tuulivahti`: `vahti-update.timer` and `vahti-live.timer` active; quality report lists 94 series with data (26 flagged gaps or retired keys).

**ENTSO-E wind (tasks 4.2–4.3, V14).** Plugin and catalogue keys shipped 2026-12-14; collector on the VM after deploy. Recorded HTTP fixtures wait for V9; raw ENTSO-E rows stay internal in API/UI until redistribution is confirmed.

**Reconciliation (E.2, 2026-12-15).** `design.md` D1–D6 match this explainer (store shape, issue rules including ENTSO-E intraday snapshots, settlement formula, rate limits). Engine thresholds live in `config/settle.yaml` and catalogue `issue_rule` entries, not in hidden code constants.

**Still open for M0.** V9 token-holder sign-off and recorded responses (4.3); archive of the OpenSpec change when the human approves.

## Glossary

- **BRP** — balance responsible party.
- **Cutoff** — the moment an experiment pretends to be in; nothing issued later may be used.
- **FG-DA / FG-RT** — Fingrid day-ahead (246) / rolling (245) wind forecast.
- **Lead time (intraday)** — how long before delivery a correction must be issued to be tradable.
- **Snapshot** — a saved copy of a forecast horizon at a moment in time.
