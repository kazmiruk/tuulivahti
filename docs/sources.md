# Sources

Facts below were checked against the linked pages; items marked (V…) still need verification — see `verification.md`.

## Fingrid Open Data

- Catalogue: https://data.fingrid.fi/en/datasets · API instructions: https://data.fingrid.fi/en/instructions · Developer portal: https://developer-data.fingrid.fi
- API base `https://data.fingrid.fi/api`; key in header `x-api-key`; 10 000 requests per 24 h and one request every 2 seconds per key.
- Data endpoint (V1, checked 2026-12-02): `GET /api/datasets/{id}/data` with `startTime`, `endTime` (ISO 8601 UTC, e.g. `2026-12-01T00:00:00Z`), `format=json`, `pageSize` (max 20 000; larger returns HTTP 422), `page`.
- Response: `{data: [{datasetId, startTime, endTime, value}], pagination: {total, lastPage, nextPage, prevPage, currentPage, perPage, from, to}}`. Times are UTC with milliseconds (`2026-12-01T00:57:00.000Z`). Default order is newest first. Page 1 carries `total`, `lastPage` and `nextPage`; later pages only `currentPage`, `perPage`, `from`, `to`, so loop on page 1's `lastPage`.
- Rows carry no publication or issue time (relevant for V2). No rate-limit headers are returned, so the client counts requests itself.
- Dataset metadata (checked 2026-12-02): `GET /api/datasets/{id}` returns name, `dataPeriodEn`, `updateCadenceEn`, `unitEn`, `dataAvailableFromUtc` and the licence (all M0 datasets: Creative Commons Attribution, CC BY 4.0). Fingrid reports MWh/h for datasets 245, 246 and 124; this is numerically MW and the catalogue stores `MW`.
- The server may answer HTTP 429 with a `Retry-After` header (seen when recording test fixtures at about one request per 2 s); the client waits that long and retries (at most 5 attempts).
- Dataset 245 description: the day-ahead price effect is added to the forecast at about 15:30 on D-1, so the rolling forecast can change at that time without new weather information (relevant to V2 and to the benchmark).
- Some rows are instantaneous samples with `endTime == startTime` (dataset 181 before 2024-04-21). The plugin keeps such a row as the left-labelled interval `[start, start + catalogue resolution)` with `quality_flag = point_sample`.
- A 72 h query of dataset 245 starting at the current quarter-hour returns 288 rows (15 min); future windows are accepted.

| Key | ID | Res. | Notes |
|---|---|---|---|
| `wind_actual_3m` | 181 | 3 min | Real-time; ~2% of capacity estimated. Clean 3-minute intervals only from 2024-04-21: before that the dataset mixes instantaneous samples (`endTime == startTime`, until 2024-04-20) and 1-minute rows (2024-04-03 to 2024-04-16) with values about 200 MW apart; the catalogue starts at 2024-04-21, earlier history is `wind_actual_15m` |
| `wind_actual_15m` | 75 | 15 min | Hourly before 13.06.2023 |
| `wind_fcst_fg_da` | 246 | 15 min | Day-ahead, published 12:00 EET, not updated (V2) |
| `wind_fcst_fg_rt` | 245 | 15 min | 72 h, updated every 15 min, based on park measurements, several weather providers, turbine data, day-ahead price effect; snapshot (V2) |
| `wind_capacity_fcst_basis` | 268 | 1 h | Total wind capacity used in Fingrid's forecast; updated ~weekly |
| `consumption_15m` | 124 | 15 min | |
| `consumption_fcst_rt` | 166 | 15 min | 72 h, every 15 min; snapshot |
| `imbalance_price` | 319 | 15 min | Single price; hourly before 19.3.2025 |
| `mfrr_price_up` / `_down` | 244 / 106 | 15 min | EUR/MWh |
| `mfrr_activated_up` / `_down` | 375 / 376 | 15 min | MW; data from 4.3.2025 |
| `mfrr_dominating_direction` | 369 | 15 min | −1 / 0 / 1 |
| `calculated_imbalance` | 397 | 1 min | Valid from 25.6.2025 |
| `afrr_energy_vwap_up` / `_down` | 347 / 348 | 15 min | EUR/MWh; data from 12.6.2024 |
| `fcrn_price` | 317 | 1 h | EUR/MW |
| `fcrd_up_price` / `fcrd_down_price` | 318 / 283 | 1 h | |
| `ffr_price` | 277 | 1 h | |
| `bess_installed_mw` | 424 | 1 h | Data from 11.3.2026 |
| `bess_charging` / `_discharging` | 399 / 398 | 3 min | Data from 6.8.2025 / 31.7.2025 |

Market regime dates: aFRR energy market from 12 June 2024; mFRR energy activation market from 4 March 2025 (older mFRR series stop then); single imbalance settlement since 1.11.2021.

## ENTSO-E Transparency Platform

- Token on request; FI bidding zone EIC `10YFI-1--------U`. Plugin uses `httpx` and the standard XML parser (no `entsoe-py`, no pandas); the token is a query parameter, so the httpx request log is kept at WARNING.
- Day-ahead prices (A44, V8, checked 2026-12-02): `PT60M` up to delivery 30 Sep 2025, `PT15M` from 1 Oct 2025 (UTC intervals). Positions are 1-based; the curve type is A03 (variable sized block): an omitted position repeats the previous price, so the plugin fills it (V8). Errors: `Acknowledgement_MarketDocument` (code 999 = no data). Series `da_price_fi`, unit EUR/MWh.
- Day-ahead price (A44, switch to 15-min resolution: V8). Wind generation forecast 14.1.D (A69, wind onshore B19): day-ahead process A01 (`wind_fcst_entsoe_da`, 15 min, MAW); intraday process A40 snapshotted (`wind_fcst_entsoe_id`, V14). Actual generation per unit 16.1.A (A73): **no FI wind units** in probes (V7). Unavailability 15.1: `biddingZone_Domain`, document types **A77** (production units) and **A80** (generation units); HTTP 200 returns a **ZIP** of `Unavailability_MarketDocument` XML (V20). Keys `entsoe_unavail_a77` / `entsoe_unavail_a80` in the events store (`data/raw/events/`), each `(message_id, revision)` kept with `published_at_utc`.

## eSett Open Data

- Free, open REST API for everyone; imbalance prices and fees, aggregated consumption, production and imbalance volumes; 15-min resolution since 22.5.2023. Licence: **CC0** (V9, 2026-12-15).
- API base `https://api.opendata.esett.com`, no key; OpenAPI at `/openapi?format=json`. No rate limit is stated; keep requests few. EXP13/EXP16 time-range queries return at most **~20 000** rows per response (no pagination); use `backfill_chunk_days: 31` in the catalogue so each backfill window stays under that cap.
- Fees (V13, checked 2026-12-02): `GET /EXP05/History?country=FI&fee=<CODE>` lists the periods in which a fee value was valid (codes from `/EXP05/FeeOptions`, e.g. `IMBALANCE_FEE`). FI `IMBALANCE_FEE` = 1.15, valid since 2021-11-01 and never changed; `REGULATION_IMBALANCE_FEE` = 1.15 since 2025-06-05; `HOURLY_IMBALANCE_FEE` 1.15 from 2023-05-22, 0 from 2025-10-01; `VOLUME_FEE` changes every few months (0 to 1.73). The API does not state the unit; €/MWh is an assumption consistent with eSett's price list.

## Nord Pool REMIT UMM

- Free API for registered users; public RSS feeds. Internal storage/analysis allowed; no redistribution without Nord Pool consent (V9, 2026-12-15).

## Wind fleet registry

- Energy Authority (Energiavirasto) power plant register, published as XLSX on the [Toimitusvarmuus](https://energiavirasto.fi/toimitusvarmuus) page (filename dated; V10 probe 2026-05-22: 534 plants, 203 wind rows, MW and location text, no coordinates).
- Suomen Uusiutuvat: free [operating wind farms Excel](https://suomenuusiutuvat.fi/media/tuotannossa-olevat-tuulivoimalat-30.6.2026.xlsx) with coordinates; planning-stage Excel is paid; viranomainen GIS on request (V10).
- ENTSO-E installed capacity per production unit (≥100 MW).
- Formats, coordinates, hub heights, licences: V10.

## FMI Open Data

- WFS `https://opendata.fmi.fi/wfs`; CC BY 4.0. Accessed with direct HTTP requests (`httpx`) and eccodes for GRIB — not with `fmiopendata`, which is GPL-3.0+ (see `dependencies.md`).
- Observations (10-min), soundings (V6), MEPS forecasts (open data surface level only; stored query `fmi::forecast::harmonie::surface::grid`; runs/retention: V4).

## ECMWF Open Data

- https://www.ecmwf.int/en/forecasts/datasets/open-data · CC BY 4.0 and ECMWF Terms of Use.
- IFS and AIFS subsets; four runs per day (00, 06, 12, 18 UTC); IFS at 0.25° and 0.1° (from 20 October 2026).
- Parameters include 100 m wind components (100u, 100v) and pressure levels 1000, 925, 850, 700, 600, 500, … hPa.
- Portal keeps the most recent 12 runs (~2–3 days); mirrored on AWS, Azure and GCP; client `ecmwf-opendata`. IFS data released at the end of the dissemination schedule. Exact availability times and mirror archives: V3.
- AWS mirror (checked 2026-12-02, V3): `https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com/<YYYYMMDD>/<HH>z/ifs/0p25/oper/<YYYYMMDDHH>0000-<step>h-oper-fc.{grib2,index}`; public, no key; an archive back to at least 2024-03; one GRIB2 and one JSON-lines index per step, so single fields are fetched by byte range; object `LastModified` (upload time) is used as the availability time. The bucket answers bursts with HTTP 503 SlowDown: one request per second, sequential, with backoff. On 2026-12-02 the throttling was heavy for hours (about one range request in three succeeded, the 503 reply comes in 0.1 s, both from the laptop and from the Azure VM), so a backfill of one pressure-level run took 10 to 20 minutes. The Google Cloud mirror of the same open data, `https://storage.googleapis.com/ecmwf-open-data/<same path>`, is not throttled: the same paths and indexes, a range request of 0.6 MB in 0.75 s, `Last-Modified` equal to the AWS value within one second for the runs 2025-06-01, 2026-06-01, 2026-10-15 and 2026-11-01, and 35 s later for 2025-01-01 (checked 2026-12-02). It is the configured `base_url` since then; AWS stays a drop-in alternative. The client retries up to 12 times with a pause that doubles from 2 s to 10 s, and long backfills can run in a retry loop (finished runs are cached).
- Decoding facts (plugin run 2026-12-02): the 0.25° grid is global regular lat/lon (1440 × 721), first point 90°N 180°E, so longitude 0 is column 720 and sampling wraps around; each surface message is ~0.75 MB; the index (JSON lines, ~190 entries per step) gives `_offset` and `_length`, and `Last-Modified` of the index equals the upload time (00 UTC run of 2026-12-02: 07:34). 100 m wind at twelve points in Finland averaged 8.8 m/s against 5.2 m/s at 10 m (ratio 1.75). Message order is not contiguous, so every message needs its own range request.
- Pressure-level facts (checked 2026-12-02, run 2026-12-01 00 UTC step 12): the index lists u and v (`levtype: pl`, `levelist` as text) at 1000, 925, 850, 700, 600, 500, 400, 300, 250, 200, 150, 100, 50 and 10 hPa; one global message is ~0.6 MB, so five levels of u and v for seven steps are about 40 MB per run. The `levels` collector keeps a 1° crop of 49–73°N, 12°W–42°E (1 375 points) at 925, 850, 700, 600 and 500 hPa for steps 6–24 h of the 00 and 12 UTC runs (~220 KB per run), with the upload time of each step's file; a run takes about 4 minutes when the mirror does not throttle.

## EUMETSAT

- Data Store https://data.eumetsat.int · client `eumdac`.
- Meteosat-12 FCI AMV product (collection EO:EUM:DAT:0998): BUFR, from tracking clouds/water vapour in consecutive FCI images; channels VIS 0.8, IR 3.8 (night), IR 10.5, WV 6.3, WV 7.3; licence "free and unrestricted, CC BY 4.0"; half-hourly.
- FCI L1c image collections for cropping (V5d): **EO:EUM:DAT:0662** (FDHSI, full disk high spatial resolution), **EO:EUM:DAT:0665** (HRFI). Search uses `dtstart`/`dtend` on the Data Store collection object. **EO:EUM:DAT:0660** returns HTTP 403 in probes and is not used. If search returns 403 or no products, enable the MTG FCI L1c licence/subscription on the EUMETSAT user account (same portal as AMV); API keys alone are not enough without the product package.
- FCI produces full-disk images every 10 minutes.
- Plugin facts (checked 2026-12-02, V5): one product per 30 minutes, sensing period 20 minutes (07:50–08:10 for the 08:00 slot), published about 29 minutes after the slot (`product.ingested`); the BUFR file is ~23 MB, ~90 compressed messages of 5 000 vectors each (whole disc, one message per channel and sequence), template 3 10 077; elements used: latitude, longitude, pressure (Pa), windSpeed, windDirection, u, v, percentConfidence (QI1 first, QI2 second), channelNumber (constant per message). Missing integers are 2 147 483 647 and become missing values. The window kept is 49–73°N, 12°W–42°E; a product gives ~9 000 vectors there, ~150 KB in parquet. Vectors with speed above 100 m/s, missing pressure or QI1 below 60 are possible and are filtered when used, not at storage. Some degraded products (seen for the slot 2026-09-06 15:00, 0.67 MB, 6 messages) contain messages with zero subsets that ecCodes cannot unpack; the decoder skips such a message with a warning and keeps the rest, so that product is stored with 0 vectors in the window.
- Data Tailor (`eumdac.DataTailor`) subsets L1c before download: tailor product **FCIL1FDHSI** for collection 0662; ROI `NSWE` = `[north, south, west, east]` degrees; filters **`fcil1fdhsi_2km`** (~18 MB for the Finland box, all 2 km IR/WV) and **`fcil1fdhsi_natural_color`** (~9 MB, three VIS bands). Spike: `python spikes/v5d_fci_crop_probe.py --tailor`.
- MSG AMV product guide shows coverage exploited up to about 60° latitude — density over Finland: V5.

![Viewing zenith over Finland](images/viewing-zenith-map.svg)

*Geostationary geometry: Finland is seen at 71–81° from vertical, so pixels stretch 3–6× and low clouds shift 4–9 km.*

## Copernicus ERA5

- [CDS API](https://cds.climate.copernicus.eu/) (`CDSAPI_URL`, `CDSAPI_KEY` in `.env`); dataset `reanalysis-era5-single-levels`.
- 10 m and 100 m wind components over the extended Finland box; bilinear sample at each registry `park_id` (run `vahti registry build` first).
- Hourly rows, keys `era5_wind10` and `era5_wind100`, catalogue flag `not_as_of: true` (excluded from cutoff tables; pretraining only).
- History via `vahti backfill --key era5_wind10` (not the update timer — reanalysis is not live).

## Natural Earth (figures only)

- Country borders for maps in `docs/images/`: Natural Earth 1:50m admin-0 countries (public domain), subset stored in `docs/images/src/nordics.geojson`; the same file is copied to `src/tuulivahti/web/vendor/nordics.geojson` for the satellite map in the demo UI.
