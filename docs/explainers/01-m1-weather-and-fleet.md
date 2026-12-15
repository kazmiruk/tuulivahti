# Explainer: M1 — Weather inputs and wind fleet

## Summary

M1 adds what the engine needs to reason about the atmosphere and about where turbines are: weather-model forecasts (ECMWF, and FMI's MEPS near the surface), measured wind at weather stations and from weather balloons, a registry of Finnish wind parks grouped into clusters, and market context (eSett settlement data and ENTSO-E unavailability events). Nord Pool REMIT UMM outage messages are deferred to when M4 needs park-level outages (V9). Everything ingested for modelling is stored as-of so later experiments know exactly what was available when; ERA5 is flagged `not_as_of` for pretraining only.

## The problem

Fingrid publishes one number for Finnish wind production, but weather is spatial: a front reaching the Ostrobothnian coast affects only the parks there. To turn weather into megawatts we need (a) a forecast of wind at turbine height over the whole region, (b) observations to check and correct that forecast, and (c) the location and capacity of the parks.

Public weather-model history is short. ECMWF's open-data portal keeps only the most recent 12 runs, about 2–3 days. If we do not save each run when it appears, we cannot later test "what would our system have known on 15 January at 09:00".

## Key concepts

- **Numerical weather prediction (NWP) run** — one execution of a weather model. It has a *base time* (the analysis moment, e.g. 00 UTC) and *steps* (forecast hours from the base time). ECMWF runs four times a day (00, 06, 12, 18 UTC).
- **Availability time** — when a run's files can actually be downloaded. For ECMWF open data this is hours after base time (exact times: V3).
- **Pressure levels** — weather models report wind at constant pressure rather than height. Roughly: 1000 hPa ≈ near the surface, 925 hPa ≈ 700–800 m, 850 hPa ≈ 1.5 km, 700 hPa ≈ 3 km (approximate; varies with weather).
- **Hub height** — the height of the turbine rotor centre, typically 100–200 m for modern parks.
- **MEPS** — FMI's regional high-resolution model. Its open data is surface level only (10 m wind), so it cannot replace ECMWF's 100 m wind and pressure levels.
- **Sounding** — a weather balloon measuring temperature and wind as it rises; gives real wind at 100–200 m, but only at a few stations, typically twice a day (V6).
- **Reanalysis (ERA5)** — a re-run of a weather model over the past using all observations, including ones made *after* each moment. Excellent climatology, but not something you could have had in real time.
- **Wind cluster** — a group of nearby parks treated as one unit in modelling.

## How it works

```mermaid
flowchart LR
  EC[ECMWF open data] -->|poll, crop, snapshot| ST[(Store)]
  MEPS[FMI MEPS] -->|snapshot| ST
  OBS[FMI stations, soundings] --> ST
  ESETT[eSett] --> ST
  UMM[Nord Pool UMM] --> ST
  ERA[ERA5, not as-of] --> ST
  REG[Energy Authority + Suomen Uusiutuvat + ENTSO-E] --> RG[Registry snapshots] --> CL[Wind clusters]
```

1. **ECMWF snapshots.** A poller checks the mirrors every few minutes. When a run appears, the fields we need — 10 m and 100 m wind, wind and temperature at 1000/925/850/700 hPa, 2 m temperature, cloud cover — are cropped to lon 10–35°E, lat 57–71°N and stored with `issued_at_utc` = the time we saw them, plus `run_time_utc` = base time.

   **Why availability matters — example.** A nowcast cycle at 06:00 UTC cannot use the 00 UTC run if that run only becomes available around 06:00–08:00 UTC (V3). It must use the 18 UTC run of the previous day. At that moment the freshest model background is already 12 hours old. This gap is exactly what observations and satellites are meant to fill.

   ![NWP availability](/docs/images/nwp-availability.svg)

   *Each run becomes usable hours after its base time (assumed ~7 h until V3): a 06:00 cycle still runs on the 18 UTC run of the previous day.*

   **Size — rough estimate.** The box at 0.1° is 250 × 140 = 35 000 grid points. About 18 fields × 17 steps (0–48 h every 3 h) ≈ 10.7 million values per run, roughly 40 MB as float32 before compression, ~170 MB per day. Manageable on the reference machine.
2. **FMI.** Station observations (wind, gust, direction, temperature, roughly every 10 minutes) for stations near clusters and upwind; soundings for training the hub-height model; MEPS surface runs as an optional second background.
3. **Market context.** eSett settlement data (imbalance volumes, production, fees) is stored with preliminary and final values kept apart. Nord Pool UMM outage messages are stored per version: if an outage end time is extended at 15:00, a table built for a 14:00 cutoff still sees the original end time.
4. **ERA5.** 10 m and 100 m wind at park locations since 2018, flagged `not_as_of`. It is used to pretrain power curves only. Why the flag: a reanalysis value at 14:00 is built from observations in a window around 14:00, including later ones, so it carries information a real-time system could not have.
5. **Registry and clusters.** The Energy Authority power plant register gives the list of plants; Suomen Uusiutuvat lists add coordinates and hub heights where available; ENTSO-E adds codes for parks ≥100 MW. Parks are matched by normalised name, municipality and capacity, get a stable `park_id`, and are grouped into 8–15 clusters by capacity-weighted k-means, reviewed once by hand. Each registry build is a snapshot: a park commissioned in June contributes capacity only from June.

   **Example.** If a coastal cluster holds 25% of capacity and an inland cluster 10%, a 3 m/s wind error at the coast matters 2.5 times more for national production than the same error inland. Clusters make that weighting explicit.

   ![Region map](/docs/images/region-map.svg)

   *Spatial scope: Finland box, extended input box and wind clusters (locations illustrative until the registry is built).*

## Decisions and why

### ECMWF as the background, MEPS optional
- **Chosen:** ECMWF open data (IFS; AIFS optional).
- **Alternatives:** MEPS only.
- **Why they lose:** MEPS open data has no 100 m wind and no pressure levels, which we need for both hub height and matching satellite vectors by height.
- **What it costs us:** coarser resolution than MEPS (0.1° at best); mitigated by observations.

### Save availability time, not just base time
- **Chosen:** `issued_at_utc` = detection time; base time stored separately.
- **Alternatives:** base time as issue time.
- **Why they lose:** base time pretends a run existed hours before it could be downloaded — a hidden leak of several hours.
- **What it costs us:** we need a poller running 24/7.

### Registry from two sources, clusters by k-means
- **Chosen:** Energy Authority as primary, Suomen Uusiutuvat as enrichment; k-means clusters with manual review.
- **Alternatives:** one source; administrative regions as clusters.
- **Why they lose:** one source misses coordinates or hub heights (V10); administrative regions ignore where capacity actually sits.
- **What it costs us:** matching effort and an unmatched-parks report to maintain.

### ERA5 kept but quarantined
- **Chosen:** ingest, flag `not_as_of`, exclude from any cutoff-based table.
- **Alternatives:** skip ERA5; use it as an input.
- **Why they lose:** skipping loses years of training data for power curves; using it as an input leaks future information.

## How we know it works

- Registry capacity over time reaches at least 90% of Fingrid's forecast capacity (dataset 268); the report lists the largest unmatched parks.
- Availability logs show each ECMWF run's detection time; a test confirms that a cutoff before availability uses the previous run.
- UMM version tests: a table built before an update shows the old version.
- Snapshot completeness: no run missed for more than 24 hours.
- The approach is wrong if registry capacity cannot be reconciled with Fingrid's (then cluster weights are unreliable) or if V3 shows availability so late that the background is always 12+ hours old — which strengthens, not weakens, the case for satellites, but changes expectations.

## Limits and risks

- Few soundings → the hub-height model relies on physics plus indirect validation via production (M4).
- Station coverage inland may be sparse → distance to the nearest station becomes a feature.
- Terms of eSett and UMM data (V9) may restrict use → those sources are optional.
- ECMWF mirror retention may be short → replay depends on our own snapshots.

## What it enables next

- M3 uses ECMWF as the background and FMI stations as surface observations.
- M4 uses soundings for the hub-height model, the registry and clusters for power conversion, UMM for outages and ERA5 for pretraining.
- M5 uses eSett fees in settlement.

## Results

### Verification (section 0, 2026-12-15)

- **V3:** GCS mirror 12–14 Dec 2026 — four runs/day through 18 UTC when published; `issued_at_utc` = `Last-Modified` (see `spikes/v3_ecmwf_gcs_recent.py`). Archive depth unchanged from the December 2026 V3 row in `docs/verification.md`. M6 already snapshots 100 m wind on GCS; M1 extends pressure levels and aligns with design D1 rather than a second collector path until task 1.1 is scoped.
- **V4:** three daily WFS windows (12–14 Dec 2026) show the latest MEPS surface grid only, not a multi-day archive; snapshot collector, not WFS backfill.
- **V6:** Four sounding sites; WFS limits queries to ≤15 launches (~2-day windows).
- **V7:** ENTSO-E A73 returns large-unit actuals for thermal/hydro on sample days; **no wind units** in November/December 2025 probes — per-park wind validation remains Fingrid-only.
- **V9:** Token-holder OK for ENTSO-E private use and derived publication; Nord Pool UMM deferred (task 3.2 optional).
- **V10:** Energiavirasto 203 wind rows without coordinates; Suomen Uusiutuvat 337 farms with coordinates, no public hub-height column.

- **5.1 (2026-12-15):** parsers + `vahti registry build` fetch public XLSX files.
- **5.2 (2026-12-15):** name + municipality + capacity matching (defaults in `config/registry.yaml`); stable `park_id` slugs; `registry_match.md` lists unmatched rows. Live run (register 2026-05-22): **203** EV wind rows, **337** UU farms → **394** parks (**81** matched, **122** ev-only, **191** uu-only). Coordinates still missing in the public UU sheet (V10).

- **5.3 (2026-12-15):** twelve stable clusters in `config/clusters.yaml`; parks geocoded via municipality centroids (`262`/`394` geocoded in live build); `clusters_map.svg` in each snapshot.
- **5.4 (2026-12-15):** `registry_capacity.md` compares EV-primary MW to Fingrid **268** over store timestamps, lists cluster MW and commission-year additions, and flags coverage **&lt; 90 %**. Live build: **8572** MW EV-primary vs **9581** MW Fingrid (**89.5 %**); largest gaps are unmatched EV parks (e.g. Pjelax 380 MW).

- **ECMWF / VM (2026-12-15):** cropped grid snapshots and cluster points are collected by `vahti ecmwf poll` on a **systemd timer** on the VM (`deploy/vm/vahti-ecmwf-poll.timer`, every 10 min, `Persistent=true`). Same public objects as the `ecmwf-opendata` client; we use the GCS mirror (`config/ecmwf.yaml`, V3). Partial runs resume on the next tick; cache capped in `config/ecmwf_grid.yaml`. Long spikes (e.g. V16 over 24 h) use `vahti-spike-v16-day.service` on the VM only — not a laptop left on overnight.

- **FMI (2026-12-15):** `fmi` source plugin via WFS (`httpx`, no GPL client): **12** AWS in `config/fmi.yaml` (airport AWS where old `fmisid` values were invalid — Kajaani/Jyväskylä/Rovaniemi/Vaasa/Kuopio lentoasema, Dec 2025), keys `fmi_ws_10m` … `fmi_t2m` on `vahti update`; backfill chunks **7 days**; soundings in ≤48 h chunks (`fmi_sounding_*`, 100–200 m); MEPS Harmonie surface snapshot `fmi_meps_ws_10m` at ECMWF cluster points.

- **eSett (2026-12-15):** `esett` plugin (no key) pulls EXP13 imbalance volumes, EXP16 aggregated production (wind and total), and EXP05 fee steps for FI (`config/esett.yaml`, MBA `10YFI_1________U`). Catalogue keys use `forecast: true` and `issue_rule: source_issue_time` so each revision has its own `issued_at_utc`; `apply_esett_versions` stamps the first value as `quality_flag=preliminary` and keeps a separate row when a later fetch changes the number (`final`). Picked up automatically by `vahti update` (24 h overlap catches late revisions).

- **ENTSO-E unavailability (2026-12-15):** `entsoe_unavail_a77` / `entsoe_unavail_a80` in the **events** store (`data/raw/events/`): each XML revision keeps `message_id`, `document_version`, and `published_at_utc`; value = minimum **available** MW in the document’s curve. API uses `biddingZone_Domain` (not `in_Domain`) and returns a ZIP (V20). Updates poll `periodStartUpdate` after the first backfill. **A73 per-unit wind actuals:** still absent for FI (V7) — not catalogued.

- **ERA5 (2026-12-15):** `cds` plugin (`cdsapi`, `CDSAPI_KEY`): keys `era5_wind10` / `era5_wind100`, hourly wind speed at each geocoded `park_id` from the latest registry snapshot, Finland box in `config/era5.yaml`, `not_as_of: true`. `vahti update` skips `not_as_of` series; history via `vahti backfill` from 2018-01-01 (monthly CDS chunks, GRIB cached under `cache/era5/`).

- **Nord Pool UMM (task 3.2, 2026-12-15):** **not implemented in M1.** V9: internal storage and analysis are allowed; republication needs Nord Pool consent. Revisit when M4 stage B needs UMM for outage-aware capacity (ENTSO-E unavailability events are ingested instead for system-level outages).

### M1 closure (2026-12-15)

Shipped on branch `change/m1-weather-and-fleet`: ECMWF grid poll on VM, FMI AWS/soundings/MEPS, registry and clusters (~**89.5 %** EV capacity vs Fingrid 268), eSett, ENTSO-E unavailability events, ERA5 at parks. **Out of scope for this milestone:** Nord Pool UMM collector (3.2). VM runs `vahti-update` and ECMWF poll; long backfills (ERA5 from 2018, ENTSO-E unavailability from 2024) are manual/background jobs with CDS and ENTSO-E rate limits.

## Glossary

- **Base time / step** — model start time / forecast hour from it.
- **Background** — the model forecast we correct with observations.
- **Cluster** — group of nearby parks modelled together.
- **hPa** — hectopascal, unit of air pressure used as a height coordinate.
- **Reanalysis** — past weather re-computed with all observations, including later ones.
