# Roadmap

| Milestone | Change | Outcome | Gate |
|---|---|---|---|
| M0 | `m0-markets-core` | Fingrid + ENTSO-E data, FG-RT snapshots live, settlement, FG-DA cost report (first showcase) | Hand-check settlement to the cent |
| M1 | `m1-weather-and-fleet` | ECMWF/MEPS snapshots, FMI obs and soundings, eSett, UMM, ERA5, registry and clusters | Registry ≥90% of Fingrid capacity |
| M2 | `m2-satellite-inputs` | AMVs live and archive, FCI crops, coverage stats | **Go/no-go on AMV density over Finland** |
| M3 | `m3-analysis-cycle` | Own flow, superobs, 10-min residual analysis | Synthetic anticyclone test; p95 latency ≤ 5 min |
| M4 | `m4-nowcast-models` | Stages A/B, nowcast ladder, early warning, ablation variants | Each model step beats the previous one |
| M5 | `m5-fingrid-benchmark` | Benchmark vs Fingrid, euros, report, article | ≥3 months live, ≥30 ramps |
| M6 (proposed) | `m6-demo-prototype` | Working prototype within weeks: ECMWF hub-height wind, Kalman correction from Fingrid production, replay backtest in euros, AMV satellite winds as comparison and optional second observation, read-only API and web UI served locally (no auth) | Replay result stated with its limits; AMV go/no-go recorded |

```mermaid
flowchart LR
  M0[M0 markets core<br/>first showcase: FG-DA cost] --> M1[M1 weather and fleet]
  M0 --> M2[M2 satellite inputs]
  M2 --> G{{Go / no-go:<br/>AMV density over Finland}}
  G -- go --> M3[M3 analysis cycle]
  G -- no-go --> ALT[Widen box, own flow earlier,<br/>or polar AMVs]
  ALT --> M3
  M1 --> M3
  M3 --> M4[M4 nowcast models] --> M5[M5 benchmark vs Fingrid<br/>≥3 months live, ≥30 ramps]
```

*M1 and M2 can run in parallel once M0 is live; the satellite gate decides the path into M3.*

Releases: v0.1 after M0 + M1; v0.2 after M3; v1.0 after M5.

Timing notes:
- Start FG-RT and ECMWF snapshots in the first week; they cannot be recovered later.
- Winter is a good evaluation season: frequent fronts and long dark periods (IR-only behaviour).
- M2 can start in parallel with M1 once M0 is running.

Later work: battery strategy backtest using early-warning signals; icing features from cloud-phase products; learned optical flow and image-sequence models; polar-orbiter AMVs; SE1–SE4 and EE.
