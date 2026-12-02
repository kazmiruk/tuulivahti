# Design: M0 — Markets core

## Context

Sources and dataset IDs are listed in `docs/sources.md`. Fingrid limits: ≤1 request per 2 s and ≤10 000 per 24 h per key.

## Decisions

### D1. Parquet + DuckDB instead of a database server
- Chosen: Parquet partitioned by `key` and month, queried with DuckDB.
- Alternatives: PostgreSQL/TimescaleDB (heavier to operate for a single-user tool); SQLite (weak for analytical scans).
- Why: zero-ops, portable, fast analytical queries, easy to share derived files.

### D2. One long-format table for all time series
- Columns: `key, entity_id, ts_start_utc, ts_end_utc, value, unit, resolution_s, issued_at_utc, source, source_id, quality_flag, ingested_at_utc`.
- Alternative: one wide table per source (simpler joins, but breaks with resolution changes and snapshots).

### D3. Native resolution, no resampling in raw data
- Raw data keeps the delivered resolution; derived tables resample. Resolution switches are logged (a run of at least 3 intervals at a new length counts as a switch).
- Instantaneous samples (`endTime == startTime`) are stored as the left-labelled interval of the catalogue resolution with `quality_flag = point_sample` (found in Fingrid 181 before 2024-04-21, where they were interleaved with 1-minute rows of a different measurement; the catalogue starts that series at 2024-04-21).

### D4. Issued-at semantics
- Observations: `issued_at_utc` null; availability is `ts_end_utc` plus an optional publication lag (default 0). `ingested_at_utc` is not used because backfilled rows are ingested long after the fact; for live data it remains an audit trail (the lag can be calibrated from it).
- Once-published forecasts (Fingrid 246): `issued_at_utc` = 12:00 Europe/Helsinki on D-1, converted to UTC (assumes no revisions — V2).
- Overwritten forecasts (Fingrid 245, ENTSO-E intraday wind, consumption 166): the full current horizon is stored as a snapshot with `issued_at_utc` = fetch time. Snapshot cadence 15 min (matching 245 updates).
- Alternative rejected: trusting historical values of 245 (likely leaks the latest forecast — V2).
- The rule is declared per series in the catalogue as `issue_rule` (`fetch_time` or `day_ahead_noon_helsinki`), so the store and plugins share one definition and a forecast entry without a rule fails validation at startup.

### D5. Rate limiting and backfill
- Token bucket at 0.5 requests/s; daily counter persisted; backfill split into chunks with checkpoints; stops at 95% of the daily budget.

### D6. Settlement formula
- `Δ = Q_actual − Q_da − Q_id`; `C = Δ × (P_da − P_imb) + fee × |Δ|`.
- Finland uses a single imbalance price since 1.11.2021, so one price per interval.
- Intraday trades valued at `P_da` ± spread (default 5 €/MWh) because continuous intraday prices are not open data; sensitivity reported. Made explicit: selling a correction earns `P_da − spread`, buying costs `P_da + spread`, so the total cost is `C = Δ × (P_da − P_imb) + fee × |Δ| + spread × |Q_id|` (derived from revenue against a perfect forecast; `docs/benchmark.md`, "Settlement"). Without corrections the last term is 0 and `C` is the formula of the spec.
- Variants are defined in `config/settle.yaml` as a day-ahead forecast plus an optional correction forecast; a missing correction means no trade. The first listed variant is the baseline of "share of the saving" (the perfect forecast costs 0).
- Portfolio default: national fleet as measured by Fingrid (dataset 75).
- Fee: eSett FI Imbalance Fee, 1.15 €/MWh, constant since 1.11.2021 (V13); the history is read from eSett so a future change is picked up. The Volume Fee is excluded because it is charged on volumes irrespective of forecast error and is identical for all variants (assumption, V13).

## Risks and trade-offs

- If 245 history is not overwritten (V2), snapshots are redundant but harmless.
- Fingrid may retire datasets after market changes (as happened with 4 March 2025); the catalogue handles retired keys.
- Day-ahead price changed from hourly to 15-min resolution; alignment must not assume a fixed resolution (V8).
