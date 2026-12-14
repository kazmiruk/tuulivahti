# Architecture

```mermaid
flowchart LR
  subgraph Inputs
    EC[ECMWF runs<br/>4 per day, hours late]
    FMI[FMI stations<br/>10 m wind, ~10 min]
    AMV[EUMETSAT AMVs<br/>every 30 min]
    IMG[FCI images<br/>every 10 min]
    FG[Fingrid<br/>actuals 3–15 min,<br/>forecasts 15 min]
  end
  IMG --> OF[Own optical flow<br/>+ height + confidence]
  AMV --> SO[Superobs grid<br/>per layer]
  OF --> SO
  FMI --> AN
  SO --> AN[Analysis every 10 min<br/>residual field vs ECMWF]
  EC --> AN
  AN --> PR[Hub-height profile<br/>per wind cluster]
  PR --> PW[Power model]
  FG --> PW
  PW --> NC[Nowcast 0–4 h<br/>+ early warning]
  FG --> BM[Benchmark vs Fingrid]
  NC --> BM
  NC --> ST[Settlement in euros]
  BM --> RP[Report]
  ST --> RP
```

## Layers

- **Data layer** — collectors, canonical store, as-of handling, registry, quality, attribution, settlement (changes M0–M2).
- **Nowcast engine** — superobs, optical flow, analysis cycle, profile/power/nowcast models, early warning (M3–M4).
- **Benchmark and report** (M5).

![Region map](images/region-map.svg)

*Spatial scope: Finland box for outputs, extended box for weather and satellite inputs, wind clusters, and an upwind sector used for satellite features.*

## Inputs and update rates

![Information freshness](images/information-freshness.svg)

*Age range of the newest information per source; ECMWF and EUMETSAT latencies are assumptions until V3 and V5c are measured.*

| Input | Update rate | Latency | Role |
|---|---|---|---|
| ECMWF Open Data | 4 runs per day | hours after base time (V3) | Background |
| FMI MEPS (surface only in open data) | several per day (V4) | V4 | Optional near-surface background |
| FMI stations | ~10 min | minutes | Surface anchor, stability proxies |
| FMI soundings | ~2 per day, few sites (V6) | hours | Stage A training truth |
| EUMETSAT AMVs | 30 min | V5 | Accurate cloud-level anchor |
| FCI L1c images | 10 min | V5 | Own vectors |
| Fingrid actuals | 3 / 15 min | minutes | Ground truth, strongest nowcast input |
| Fingrid forecasts | daily / 15 min | — | Benchmarks |
| Markets (Fingrid, ENTSO-E, eSett) | 15 min – 1 h | minutes–hours | Early-warning targets, euros |

## Storage

```
data/raw/series/        # long-format time series (Parquet, key=<key>/month=<YYYY-MM>/part.parquet)
data/raw/resolution_changes.parquet   # key, entity, time, old and new resolution
data/state/             # rate-limit counters and backfill checkpoints (small JSON files)
data/raw/nwp/           # extracted NWP fields with issued_at
data/raw/amv/           # AMV vectors
data/raw/events/        # UMM, unavailability (message versions)
data/registry/          # registry snapshots
data/derived/           # superobs, flow, features, training tables
data/nowcast/           # engine outputs with issued_at
cache/                  # cropped GRIB, FCI crops (size-capped)
reports/                # quality, benchmark, showcase
```

## CLI

```
vahti init | catalog | backfill | update | registry | quality | attribution
vahti nowcast run | serve
vahti replay --from … --to … [--variant tv-full|tv-amv|tv-ns]
vahti settle --from … --to … --variants …
vahti benchmark --from … --to … --against fg-rt,fg-da,pers
vahti report --period … [--showcase fg-da]
```

## Repository layout

```
tuulivahti/
├── openspec/
├── docs/
├── config/{catalog.yaml, clusters.yaml, engine.yaml}
├── src/tuulivahti/
│   ├── cli.py
│   ├── data/       # catalog, store, asof, registry, quality, attribution
│   ├── sources/    # fingrid, entsoe, esett, nordpool_umm, energiavirasto, fmi, ecmwf, eumetsat, era5
│   ├── engine/     # grid, superobs, flow, calibrate, analysis, profile, power, nowcast, warning
│   ├── settle.py
│   ├── benchmark.py
│   └── report/
├── spikes/         # verification scripts (docs/verification.md)
└── tests/
```

## Compute

Reference machine: 8 cores, 32 GB RAM, ~500 GB disk, no GPU, running 24/7 (home server or small VM). GPU only if a neural nowcast model proves better than boosting.
