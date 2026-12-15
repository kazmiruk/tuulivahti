# Tasks: M1 — Weather inputs and wind fleet

## 0. Verification spikes
- [x] 0.1 V3: poll ECMWF open data for 3 days; record availability time per run and step; list archive depth on cloud mirrors
- [x] 0.2 V4: list MEPS runs available in FMI WFS over 3 days (frequency, horizon, retention)
- [x] 0.3 V6: list sounding stations and times in FMI WFS for one month
- [x] 0.4 V7: query ENTSO-E per-unit generation for FI; check for wind units
- [x] 0.5 V9: read eSett and Nord Pool UMM terms; contact providers if unclear
- [x] 0.6 V10: download latest Energy Authority register; inspect columns and licence

## 1. ECMWF
- [x] 1.1 Plugin with `ecmwf-opendata`, crop, availability-time polling
- [x] 1.2 Extract to analysis grid and to cluster points; Parquet with `issued_at_utc`
- [x] 1.3 Cache size cap and cleanup

## 2. FMI
- [x] 2.1 Station observations (wind, gust, direction, temperature) for configured stations
- [x] 2.2 Soundings
- [x] 2.3 MEPS surface snapshots

## 3. Markets extras
- [x] 3.1 eSett Open Data (imbalance volumes, production, fees) with preliminary/final flag
- [x] 3.3 ENTSO-E unavailability; per-unit wind generation if available (V7: no A73 wind units — not ingested)
- [ ] 3.2 Nord Pool UMM (FI units), message versions — **deferred (V9)**; not in M1; enable for M4 outage-aware capacity

## 4. ERA5
- [x] 4.1 CDS plugin for 10 m and 100 m wind at park locations since 2018, flagged `not_as_of`

## 5. Registry and clusters
- [x] 5.1 Energy Authority parser; Suomen Uusiutuvat parser
- [x] 5.2 Matching and stable `park_id`; unmatched report
- [x] 5.3 Clusters in `config/clusters.yaml`; review map in report
- [x] 5.4 Capacity per cluster over time vs Fingrid 268

## E. Explainer results and publication
- [x] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m1-weather-and-fleet` passes
- [x] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff
- [x] E.3 Publish to `docs/explainers/01-m1-weather-and-fleet.md` and update `docs/explainers/README.md`; verify the docs check finds both

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
