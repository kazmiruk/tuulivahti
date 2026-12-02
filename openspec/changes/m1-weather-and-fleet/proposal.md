# Proposal: M1 — Weather inputs and wind fleet

## Why

The nowcast engine needs a forecast background (ECMWF), surface observations and soundings (FMI), and a map of where the wind capacity is (registry and clusters). Public NWP history is short (ECMWF Open Data keeps about the last 12 runs), so snapshots must start early. Settlement and market context also gain from eSett volumes and Nord Pool UMM outages.

## What Changes

- ECMWF Open Data collector with per-run snapshots over the extended box.
- FMI collectors: station observations, soundings, MEPS surface forecasts.
- eSett Open Data and Nord Pool REMIT UMM collectors; ENTSO-E unavailability and per-unit generation (if published for FI wind).
- ERA5 collector for park locations, flagged not as-of.
- Wind fleet registry with versioned snapshots and wind clusters.

## Capabilities

New:
- `wind-registry`

Modified (ADDED requirements):
- `data-ingestion` — new sources.
- `asof-store` — NWP availability time, message versions.

## Impact

- New credentials: CDS (ERA5), optional Nord Pool UMM account.
- Disk: NWP cache (cropped GRIB), size-capped.

## Depends on verification items

V3 (ECMWF availability and archives), V4 (MEPS), V6 (soundings), V7 (ENTSO-E per-unit wind), V9 (eSett/UMM terms), V10 (registry sources), V12 (name).

## Out of scope

Satellite inputs (M2); analysis cycle (M3).
