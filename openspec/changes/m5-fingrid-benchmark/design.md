# Design: M5 — Benchmark

Metric definitions and report layout: `docs/benchmark.md`.

## Decisions

### D1. Judge stored forecasts only
- Both Fingrid's and our forecasts are read from stored snapshots with `issued_at_utc`; nothing is recomputed with later data. Replay outputs are reported separately from live outputs.

### D2. Lead-time gain as headline
- Average accuracy hides what matters for balancing: who sees a ramp first. Detection time = earliest `issued_at_utc` at which a competitor forecast ≥50% of the ramp magnitude with the correct sign for the event window. Gain = detection time of FG-RT − detection time of TV-FULL.

### D3. Early warning compared with a Fingrid-only baseline
- The same second-stage classifier is trained with FG-RT information only; the difference measures the incremental value of our wind signal.

### D4. Statistics
- Rolling-origin evaluation; untouched final hold-out; block bootstrap by day (1 000 resamples) for headline numbers.
- Minimum sample for public claims: 3 months live and ≥30 ramp events (reviewed after month 1).

## Risks

- Too few ramp events in a calm season; mitigated by running through winter and reporting counts with intervals.
- Fingrid may change its forecast method during the evaluation; detect level shifts in FG-RT error and report.
