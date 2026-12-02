# Proposal: M5 — Benchmark against Fingrid and report

## Why

The project's claim — satellites help detect wind-forecast deviations earlier than the official forecast — is only credible with a fair, as-of-correct comparison against Fingrid's forecasts, an ablation without satellites, uncertainty intervals and a translation into euros.

## What Changes

- Benchmark engine comparing FG-DA, FG-RT, persistence, ECMWF-only and the engine variants TV-NS, TV-AMV, TV-FULL.
- Metrics: accuracy by horizon, ramp detection, lead-time gain (headline), anticipation of official revisions, early-warning skill, euros.
- Rolling-origin protocol, stratification, block bootstrap, minimum-sample gate.
- Static HTML report with mandatory limitations section.

## Capabilities

New:
- `fingrid-benchmark`

Modified (ADDED requirements):
- `settlement` — nowcast variants.

## Impact

- Requires ≥3 months of live FG-RT snapshots and engine outputs for headline claims.

## Out of scope

Battery strategy backtest, other countries.
