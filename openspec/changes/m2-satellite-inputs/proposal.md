# Proposal: M2 — Satellite inputs and coverage gate

## Why

Satellite data is the project's differentiator, but its value over Finland is unproven. Geostationary satellites see Finland at a very oblique angle, and the MSG AMV product guide shows AMVs exploited up to about 60° latitude, while Finland lies at 60–70°N. Before building the analysis engine, we must measure how many usable vectors exist over Finland and upwind areas.

## What Changes

- EUMETSAT AMV ingestion (Meteosat-12 FCI 0°), live and archive, with publication time.
- FCI L1c regional crop ingestion every 10 minutes (IR 10.5 µm, WV 6.3/7.3 µm, VIS 0.8 µm).
- Coverage statistics and a documented go/no-go gate.

## Capabilities

New:
- `satellite-inputs`

## Impact

- EUMETSAT Data Store credentials.
- Network and disk for FCI crops (V5 measures volume).

## Depends on verification items

V5 (AMV density, archive depth, publication time, FCI latency, cropping, volume).

## Out of scope

Own optical flow and calibration (M3).
