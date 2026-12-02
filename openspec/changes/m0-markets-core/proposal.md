# Proposal: M0 — Markets core and first showcase

## Why

Every later milestone depends on as-of-correct market and wind data for Finland. Fingrid's rolling wind forecast (dataset 245) probably keeps only the latest value per timestamp, so its history must be snapshotted from the first day; every week of delay is a week of benchmark data lost. The same data already supports a first showcase: what Fingrid's day-ahead wind forecast error cost in imbalance euros in 2024–2026.

## What Changes

- Repository skeleton, configuration-driven catalogue and source-plugin interface.
- Fingrid and ENTSO-E collectors (wind, balancing, reserves, imbalance, day-ahead price).
- Canonical Parquet store with as-of handling and snapshotting of overwritten forecasts.
- Scheduler-friendly `vahti update` (every 5 minutes) and resumable `vahti backfill`.
- Data-quality report and generated attribution.
- Settlement calculator (`vahti settle`) and report v0: cost of trading on Fingrid's day-ahead forecast.
- Documentation workflow: project schema with a mandatory explainer per change, docs check in CI, published explainers in `docs/explainers/`.

## Capabilities

New:
- `data-ingestion` — catalogue, plugins, rate limits, idempotency, time handling, credentials, quality, attribution.
- `asof-store` — canonical schema, issued-at semantics, snapshots, leakage guard.
- `settlement` — imbalance cost of any forecast on real Finnish prices.
- `project-documentation` — every change ships a plain-language explainer; CI keeps explainers present and in sync with code.

## Impact

- Requires `FINGRID_API_KEY` and `ENTSOE_TOKEN`.
- Requires a machine that runs `vahti update` 24/7 (home server or small VM).
- Establishes storage layout used by all later changes.

## Depends on verification items

V1 (Fingrid API), V2 (Fingrid 245/246 history behaviour), V8 (ENTSO-E A44 resolution switch), V13 (eSett imbalance fee) — see `docs/verification.md`.

## Out of scope

Weather, satellite and registry inputs (M1–M2); nowcasting (M3–M4); benchmark against own forecasts (M5); dashboards.
