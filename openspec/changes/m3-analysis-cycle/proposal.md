# Proposal: M3 — Analysis cycle and own optical flow

## Why

Weather models arrive hours late and update four times a day; AMVs arrive every 30 minutes; images every 10 minutes. A 10-minute analysis that corrects the latest model background with satellite and surface observations gives a fresh estimate of wind over Finland between model runs — the basis for detecting deviations early.

## What Changes

- Own dense optical flow on FCI crops with confidence mask, height assignment and calibration against AMVs.
- Superobservations on a 10 × 10 km grid per layer.
- Residual analysis (observation minus ECMWF background) with optimal interpolation, advection and decay — effectively a Kalman filter where own vectors update every 10 minutes and AMVs correct drift every 30 minutes.
- Degraded modes, latency budget, deterministic replay.

## Capabilities

New:
- `wind-analysis`

Modified (ADDED requirements):
- `satellite-inputs` — own optical flow and calibration.

## Impact

- CPU load every 10 minutes; reference machine 8 cores, 32 GB RAM, no GPU.

## Depends on verification items

V5e (optical-flow precision and window length).

## Out of scope

Hub-height, power and nowcast models (M4).
