# Tuulivahti

*Seeing Finland's wind-forecast errors before the grid does.*

Satellite-informed wind nowcasting and imbalance early warning for Finland. The name is Finnish: *tuuli* — wind, *vahti* — watch.

> Wind forecast error is a main driver of imbalance in Finland. Tuulivahti measures whether satellites can see that error coming earlier than the official forecast — how many minutes earlier, and what it is worth in euros.

Every 10 minutes the system will estimate wind at turbine height and Finnish wind production for the next 0–4 hours from open weather forecasts (ECMWF), ground observations (FMI), satellite cloud-motion vectors (EUMETSAT) and live production data (Fingrid), and compare itself fairly — as-of, in minutes and in euros — with Fingrid's own forecasts.

![Who sees the ramp first](docs/images/lead-time-concept.svg)

*The headline metric: how many minutes earlier the system forecasts a production ramp than Fingrid's rolling forecast (illustrative data).*

![Age of information by source](docs/images/information-freshness.svg)

*Why satellites: the weather-model background is hours old, satellite and production data are minutes old.*

**Status:** planning complete; implementation starts with milestone M0. See `docs/roadmap.md`.

## Repository map

```
AGENTS.md / CLAUDE.md        instructions for coding agents
LICENSE                      PolyForm Noncommercial 1.0.0
openspec/
  config.yaml                project context and authoring rules
  schemas/spec-driven-explained/   workflow: proposal → specs → design → explainer → tasks
  specs/                     source of truth (filled as milestones are archived)
  changes/m0 … m5            one change per milestone, applied in order
docs/
  vision, architecture, sources, engine, benchmark, verification, roadmap, operations
  explainers/                published explainers of finished milestones
spikes/                      verification scripts (docs/verification.md)
.github/                     CI (data guard, OpenSpec validation, lint/tests) and PR template
```

## Getting started

Full step-by-step setup, including the first prompts for the coding agent: [`SETUP.md`](SETUP.md). Short version:

1. **Create the repository** and copy the contents of this package into its root (including hidden files: `.gitignore`, `.github/`, `.env.example`, `.editorconfig`, `.gitattributes`).
2. **Credentials:** `cp .env.example .env` and fill in at least `FINGRID_API_KEY` (free, data.fingrid.fi → developer portal) and `ENTSOE_TOKEN`.
3. **OpenSpec:**
   ```bash
   npm install -g @fission-ai/openspec@2.2.0
   openspec init --tools claude --scope project      # or your tools; keeps config.yaml, AGENTS.md, CLAUDE.md
   OPENSPEC_TELEMETRY=0 openspec list               # six changes, m0 … m5
   openspec validate m0-markets-core --strict
   ```
   Commit the generated `.agents/` and `.claude/` skill folders so cloud agents get them too.
4. **Push.** CI checks that no data or secrets are tracked and validates all OpenSpec changes.
5. **Start the urgent spike today:** V2 — record Fingrid's rolling wind forecast every 15 minutes (`docs/verification.md`, `spikes/README.md`). Its history cannot be recovered later.
6. **Launch the coding agent on M0.** Claude Code: `/openspec-apply-change m0-markets-core`; other tools: ask "openspec apply m0-markets-core". The agent follows `AGENTS.md`: verification spikes first, tests and explainer updates with each task group, no archive without your approval.

## Running continuously

`vahti update` (every 5 minutes) keeps the store current and records Fingrid's rolling forecast as snapshots; `vahti backfill --from 2024-01-01` fills history and resumes after a stop. Cron, systemd and launchd examples, exit codes and the request budget are in [`docs/operations.md`](docs/operations.md). `vahti settle --from 2025-01-01 --to 2026-01-01 --variants fg-da,fg-da+fg-rt [--portfolio park:100] [--spread 5]` values forecast variants in euros ([`docs/benchmark.md`](docs/benchmark.md), "Settlement"); it needs the day-ahead price from ENTSO-E.

## Local demo (M6)

The VM only collects data; analysis, API and UI run on the laptop, on a copy of the store. The demo has no authentication and listens on `127.0.0.1` only.

```bash
bash deploy/vm/pull-data.sh <vm-ip>          # copy the store (read-only on the VM)
vahti levels --from 2026-09-01               # ECMWF pressure-level crops for the satellite comparison (slow, resumable)
vahti departures --from 2026-09-01           # AMV minus ECMWF per slot, box and layer
vahti nowcast --replay                       # hub-wind nowcast over the archive (replay rows are labelled)
vahti coverage                               # satellite coverage gate -> data/nowcast/amv_gate.json
vahti serve                                  # API at http://127.0.0.1:8765/api/v1 (docs at /api/v1/docs), UI at /
```

The pages: data availability (`/`), wind chain with the satellite map and the coverage gate (`/chain.html`), forecast against actual (`/forecast.html`), balancing savings (`/savings.html`), method and limits (`/method.html`). Replay results are labelled as such; the page "Method and limits" lists what the demo does not claim.

## Explainers

Every change contains `explainer.md`: the problem, the logic step by step with worked numbers, technical decisions with alternatives and costs, how we know it works, limits, and — after implementation — measured results. The project schema makes it mandatory before tasks and implementation. Start with `openspec/changes/m0-markets-core/explainer.md`.

## Licence

Source-available under the **PolyForm Noncommercial License 1.0.0** (`LICENSE`):

- free for personal, research, educational and other noncommercial use, and for noncommercial organisations as defined in the licence;
- commercial use requires a separate licence from the copyright holder;
- data downloaded by the software stays under its providers' terms (`docs/sources.md`, generated `ATTRIBUTION.md`).

This is not an OSI-approved open-source licence.

## Contact

Evgenii Kazmiruk · https://www.linkedin.com/in/ekazmiruk
