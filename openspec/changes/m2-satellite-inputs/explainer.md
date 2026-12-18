# Explainer: M2 — Satellite inputs and coverage gate

## Summary

M2 brings satellite data into the store — EUMETSAT's ready-made wind vectors from cloud motion and the raw 10-minute images they are made from — and answers the question the whole project depends on: are there enough usable vectors over Finland? The milestone ends with an explicit go/no-go decision, so we do not build an analysis engine on data that is too sparse.

## The problem

Satellites are the project's edge: they see weather systems approaching wind areas before production changes. But they have not been tested for this over Finland, and there are physical reasons to doubt them:

- Meteosat sits over the equator at 0° longitude. Finland is seen at a grazing angle.
- The MSG wind-vector product guide shows vectors exploited up to about 60° latitude; Finland lies at 60–70°N.
- In winter most of the day is dark, so visible-light images are unavailable.

If vectors are too sparse, the analysis in M3 would just return the weather-model background, and every later result would be noise.

## Key concepts

- **Geostationary satellite** — orbits 35 786 km above the equator, staying over one longitude; sees the same hemisphere continuously. Meteosat-12 is at 0°.
- **FCI** — the imager on Meteosat-12; produces a full-disk image every 10 minutes in several channels.
- **Channels** — VIS 0.8 µm (reflected sunlight, daytime only), IR 10.5 µm (thermal emission; gives cloud-top temperature day and night), WV 6.3/7.3 µm (water-vapour patterns, mostly mid and upper levels).
- **Atmospheric Motion Vector (AMV)** — wind estimated by tracking a cloud or water-vapour feature across consecutive images; its height comes from the feature's temperature compared with a temperature profile. EUMETSAT publishes AMVs from Meteosat-12 half-hourly with a quality index (QI), free and unrestricted under CC BY 4.0.
- **Viewing zenith angle** — angle between local vertical and the line to the satellite. Large angles stretch pixels and shift clouds sideways (parallax).
- **Go/no-go gate** — a pre-agreed test that decides whether to continue on the current plan.

## How it works

1. **How badly does Finland see the satellite?** Computed for a satellite at 0° longitude:

   | Place | Viewing zenith | Pixel stretch (≈1/cos) | Parallax of a cloud at 1.5 km |
   |---|---|---|---|
   | Frankfurt (reference) | 58° | 1.9× | 2.4 km |
   | Helsinki | 71° | 3.1× | 4.5 km |
   | Vaasa | 74° | 3.5× | 5.0 km |
   | Oulu | 76° | 4.1× | 6.0 km |
   | Utsjoki | 81° | 6.2× | 9.2 km |

   So an IR pixel of about 2 km at the sub-satellite point becomes several kilometres long over Finland, and a low cloud is drawn 4–9 km away from where it really is. Parallax barely affects *motion* (the same shift applies to consecutive images) but affects *where* a vector is placed.

   ![Viewing zenith map](/docs/images/viewing-zenith-map.svg)

   *Viewing zenith angle from Meteosat at 0°: the further north, the more stretched the pixels and the larger the parallax.*
2. **AMV ingestion.** Products are downloaded from the EUMETSAT Data Store, decoded from BUFR, cropped to the extended box (lon 10–35°E, lat 57–71°N) and stored with position, pressure, speed, direction, QI, channel, observation time and publication time. An empty product over the box is stored as "empty", not confused with a failed download.
3. **Archive.** Past AMVs are backfilled for the period covered by M0 data. If archived files lack publication time, we use observation time plus the 95th-percentile live latency measured in V5c, flagged as estimated — never earlier than a live system could have had it.
4. **Images.** FCI crops every 10 minutes for IR, WV and VIS channels, cut server-side if possible (Data Tailor or chunk download, V5d), kept for a retention window.
5. **Coverage metric.** For each cluster we look at its upwind sector: 300 km along the background wind direction, ±45°. That area is about π × 300² × 90/360 ≈ 70 700 km², or ~700 cells of 10 × 10 km. Per 30-minute slot we count cells with at least one vector in layer L (1000–850 hPa) or M (850–600 hPa).

   **Gate (provisional).** Over 4 weeks including dark hours, at least 50% of slots must have ≥5 such cells for the clusters holding ≥70% of capacity. Five cells out of ~700 is a low bar on purpose: it asks only whether there is *any* usable signal upwind most of the time. Thresholds are reviewed after two weeks of data.

   ![Upwind sector](/docs/images/region-map.svg)

   *The green wedge is one cluster's upwind sector (300 km, ±45°) in which vectors are counted for the gate.*

## Decisions and why

### Use EUMETSAT AMVs as the anchor
- **Chosen:** the operational Meteosat-12 AMV product.
- **Alternatives:** only our own optical flow from images.
- **Why they lose:** EUMETSAT vectors come with tested height assignment and quality control; ours would need both built and calibrated from scratch.
- **What it costs us:** half-hourly cadence and an unknown publication delay (V5c). M3 adds our own 10-minute vectors on top.

### Crop at the source
- **Chosen:** server-side region cropping or chunk-level download; else download and crop immediately.
- **Alternatives:** keep full-disk images.
- **Why they lose:** full disks every 10 minutes are mostly ocean and Africa — wasted bandwidth and disk.
- **What it costs us:** dependency on Data Tailor or the product's chunk layout (V5d).

### Our own image reader instead of satpy
- **Chosen:** a thin reader on xarray and pyproj that reads only the channels we need, computes latitude and longitude from the satellite's fixed grid, applies the calibration coefficients stored in each file and crops to our box.
- **Alternatives:** satpy, the standard library for Meteosat data.
- **Why it loses:** satpy is GPL-3.0+, which conflicts with the project licence policy (`docs/dependencies.md`).
- **What it costs us:** about 2–4 days of work and our own tests; we cross-check the reader against satpy locally on a few images.

### Decide go/no-go before building M3
- **Chosen:** explicit gate with numbers.
- **Alternatives:** build the engine and see.
- **Why they lose:** an engine on sparse data quietly degrades to the background; we would discover it months later in the benchmark.
- **What it costs us:** a few weeks of waiting for data; M1 work continues meanwhile.

## How we know it works

- V5a: 7 days of AMVs counted in the Finland box against a control box at 50–55°N, by layer, QI and daylight. If Finland has an order of magnitude fewer low-level vectors than the control box, expect a no-go.
- Live latency (V5c) is logged; the archive as-of rule uses it.
- The quality report shows coverage per slot and the gate verdict after four weeks.
- **What would prove the plan wrong:** low-level vectors upwind of the main clusters in fewer than half of the slots, especially in dark hours. Then options are: widen the box further upwind, rely more on own optical flow (M3), or add polar-orbiter vectors (later work).

## Limits and risks

- Water-vapour vectors are mostly mid and upper level; for turbines we care about low clouds, visible only in IR/VIS → layer statistics separate them.
- Clear skies produce no cloud vectors → expected; the analysis falls back to the background there (M3).
- Data volume of crops is unknown until V5d → retention window is configurable.

## What it enables next

- M3 uses AMVs as accurate observations and the image crops for own 10-minute vectors.
- M5 reports results split by daylight/dark and clear/cloudy using the same statistics.

## Results

### Spike progress (2026-12-19)

V5a/V5b satisfied from M6 (`docs/verification.md`). **V5c** polling spike added (`spikes/v5c_live_latency.py`, VM unit `vahti-spike-v5c.service`) — 3-day AMV first-seen run **to start on VM**. **V5d** metadata probe (`spikes/v5d_fci_crop_probe.py`): FCI L1c collection **EO:EUM:DAT:0660** returns **403** on this key; **0662/0665** need `dtstart`/`dtend` search — human must confirm catalogue subscription before ROI sizing.

## Glossary

- **AMV** — atmospheric motion vector.
- **BUFR** — WMO binary format for observations.
- **FCI** — Flexible Combined Imager on Meteosat Third Generation.
- **Parallax** — apparent sideways shift of an elevated object seen at an angle.
- **QI** — quality index of an AMV (0–100).
