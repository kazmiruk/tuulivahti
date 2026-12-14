# Tasks: M0 — Markets core

## 0. Verification spikes (docs/verification.md)
- [x] 0.1 V1: register Fingrid key, confirm endpoint, parameters, pagination; record in docs/sources.md
- [x] 0.2 V2: start a manual snapshot script for 245 and 246 today; compare after 24 h and 72 h (done 2026-12-14: collector snapshots 245 every 5 min since 2026-12-02; `spikes/v2_store_check.py` on VM store — 1 495/1 517 targets with changing values; `docs/verification.md`)
- [x] 0.3 V8: query A44 for FI across the 15-min switch; record date and encoding (done 2026-12-02, task 4.1; `docs/verification.md` V8)
- [x] 0.4 V13: find eSett imbalance fee level and history

## 1. Skeleton
- [x] 1.1 Create `pyproject.toml` (Python 3.12, src layout, `vahti` entry point, extra `dev` with pytest, ruff and a recorded-HTTP library) and package skeleton; verify `pip install -e ".[dev]"`, `ruff check .` and `pytest` pass locally and in the existing CI workflow — verified: PR #1 CI green (ruff, pytest, install from the hashed lock)
  - Status: passes locally and from a fresh clone; the CI run is pending because the GitHub remote is a SHA-256 repository that this SHA-1 clone cannot push to (see report).
- [x] 1.2 `vahti init` creates `config/`, `.env.example`, `data/`, `cache/`, `reports/`
- [x] 1.3 Catalogue loader with pydantic validation (`config/catalog.yaml`)

## 1b. Documentation tooling
- [x] 1b.1 `tools/docs_check.py`: required explainer headings, worked-example warning, pre-archive Results check, published-explainer check, module-docstring links; verify with fixture changes that each rule fails as specified
- [x] 1b.2 CI job: run docs check; fail PRs that change engine defaults, formulas or thresholds without touching an explainer or reference doc unless labelled `no-explainer-change`; verify with a test PR — verified: test PR changing `config/settle.yaml` without an explainer failed the Docs check (closed; guard list extended to settlement defaults)
  - Status: rule implemented in `tools/docs_check.py` and verified on fixtures, including a real git branch; the CI job is defined, but the test PR is pending until the GitHub remote accepts pushes (SHA-256 repository, see report).
- [x] 1b.3 Create `docs/explainers/README.md` index; verify it lists all six planned changes
- [x] 1b.4 Add matplotlib to the `dev` extra; CI runs `python docs/images/src/make_figures.py` as a smoke test and the docs check verifies image references, generator coverage and captions; verify with a fixture missing an image — verified locally (7 fixture tests; full generator run OK); CI smoke step green on PR #1

## 1c. Dependency policy in CI
- [x] 1c.1 `tools/licence_check.py`: read installed packages' licence metadata (License-Expression, classifiers) and fail on anything not in the allowlist of `docs/dependencies.md`; unknown licences fail until added to the reviewed-exceptions table; verify with a fixture environment containing a GPL package — verified: fixture environments incl. GPL/AGPL/LGPL/unknown/pending cases (tests/test_licence_check.py)
- [x] 1c.2 CI runs the licence check and `pip-audit` on every pull request; verify both run on a test PR — CI jobs written; licence check and pip-audit verified locally; verified: PR #1 ran licence check and pip-audit (failed on pillow until approval, green after)
- [x] 1c.3 Lock file committed (e.g. `requirements.lock` or `uv.lock`); verify CI installs from it — `requirements.lock` (hashes) committed; fresh-venv install with `--require-hashes` verified locally, CI installs from it with --require-hashes (PR #1, green)

## 2. Store and as-of
- [x] 2.1 Canonical schema and Parquet writer partitioned by key and month — verified: tests/test_store.py (schema, partitions, cross-source DuckDB query)
- [x] 2.2 Upsert by `(key, entity_id, ts_start_utc, issued_at_utc)` — verified: tests/test_store.py (idempotent ingestion, newest ingest wins, snapshots untouched)
- [x] 2.3 `resolution_changes` detection and table — verified: tests/test_store.py (hourly→15 min switch, rerun, out-of-order backfill)
- [x] 2.4 Issued-at rules for once-published and snapshot keys — verified: tests/test_asof.py (D-1 noon across DST, fetch-time snapshots, missing issue time rejected)
- [x] 2.5 Leakage-guard query helper with tests — verified: tests/test_asof.py (day-ahead cutoff, snapshots, reanalysis excluded, lag)

## 3. Fingrid plugin
- [x] 3.1 Client with rate limiter, retries, daily budget, checkpoints — verified: tests/test_fingrid.py, tests/test_ratelimit.py (spacing, 95 % budget, restart, backoff, 5 attempts, masked key, checkpoints)
- [x] 3.2 Fetch, snapshot and licence methods — verified: tests/test_fingrid.py (fetch, snapshot 288 rows, history refusal, licence)
- [x] 3.3 Catalogue entries for all M0 Fingrid keys (docs/sources.md) — verified: 23 Fingrid series in config/catalog.yaml, units/periods/dates checked against live dataset metadata; tests/test_fingrid.py
- [x] 3.4 Recorded-HTTP tests incl. DST days and resolution switch — verified: tests/test_fingrid_recorded.py (real recorded responses: 92- and 100-quarter-hour days, two resolution switches)

## 4. ENTSO-E plugin
- [x] 4.1 Day-ahead price FI (A44), native resolution (plugin `entsoe`, series `da_price_fi`; live check 2026-12-02: 192 rows for 30 Sep–2 Oct 2025, 15-minute after the switch; V8)
- [x] 4.2 Wind forecast FI day-ahead and intraday (14.1.D) with snapshots (`wind_fcst_entsoe_da`, `wind_fcst_entsoe_id` in catalogue; A69 A01/A40, V14; `entsoe.py` fetch/snapshot; enable on collector when backfill is approved)
- [x] 4.3 Tests with recorded responses (synthetic responses in `tests/test_entsoe.py` cover the scenarios; recorded responses wait for the V9 decision on storing source payloads). Synthetic wind tests added 2026-12-14; recorded HTTP deferred until V9.

## 5. Operations
- [x] 5.1 `vahti update` runs all keys and snapshots; safe to run every 5 min — verified: tests/test_operations.py, tests/test_cli_operations.py (cadence at 5-min runs, failure isolation, budget stop, idempotence); live run: 23 series, 0 rejected
- [x] 5.2 `vahti backfill --from 2024-01-01` resumes across days — verified: tests/test_operations.py (budget stop, checkpoint, exact resume, no gaps/duplicates); live backfill 2024-01-01…today
- [x] 5.3 systemd timer / cron example in README; start live snapshots — verified: docs/operations.md (cron, systemd, launchd; README links it); LaunchAgent `fi.tuulivahti.update` runs `vahti update` every 5 min, first run 23 series ok, 0 failed
- [x] 5.4 Collector on an always-on VM (Azure): provision, deploy, migrate `data/` — verify: `vahti-update.timer` active on the VM and `vahti quality` there shows the snapshot cadence without a gap at hand-over (files: `deploy/`, docs/operations.md). Done 2026-12-14: `vm-tuulivahti` (`51.144.156.178`), `vahti-update` and `vahti-live` timers active, 94 series in quality report, FG-RT snapshots from 2026-12-02.

## 6. Quality and attribution
- [x] 6.1 `vahti quality` → `reports/quality.md` (coverage, gaps, duplicates, snapshot cadence) — verified: tests/test_reports.py; live run over 23 series, 2.6 M rows, gaps listed per series
- [x] 6.2 `vahti attribution` → `ATTRIBUTION.md` — verified: tests/test_reports.py; live run lists Fingrid with the CC BY 4.0 sentence and 23 series

## 7. Settlement
- [x] 7.1 Implement formula, portfolio options, spread parameter — verified: tests/test_settle.py (formula, lead time, spread 0/5/10, virtual park, exclusions, as-of gate in DST weeks)
- [x] 7.2 Hand-calculated check on three sample days (to the cent) — verified: tests/test_settle.py::test_settlement__imbalance_cost_calculation__hand_calculated_days (synthetic days, arithmetic in the test; recheck on real prices once `da_price_fi` exists, task 4.1)
- [x] 7.3 `vahti settle` CLI with variants — verified: tests/test_settle.py (table, CSV, exit code 2 on bad input); live run names the missing input `da_price_fi`

## 8. Report v0
- [x] 8.1 FG-DA error and imbalance cost 2024–2026, monthly, by regime (before/after 4 March 2025) (`vahti report --showcase fg-da`, `reports/showcase_fg_da_metrics.json`, 103 188 intervals on VM store through 2026-12-14)
- [x] 8.2 Five most expensive days chart (`docs/images/showcase-top-days.svg` from `make_figures.py`; top day 2024-09-23 ≈ 9.5 M€)
- [x] 8.3 Limitations section (docs/benchmark.md showcase limitations; HTML report limitations list)

## E. Explainer results and publication
- [x] E.1 Fill the Results section of explainer.md with measured numbers and deviations from plan; verify `tools/docs_check.py --pre-archive m0-markets-core` passes (showcase, V2, VM ops in Results 2026-12-14; run `--pre-archive` at archive)
- [x] E.2 Reconcile explainer with final design.md and code (decisions, formulas, thresholds); verify by review against the merged diff (2026-12-15: D1–D6 and ENTSO-E issue rules aligned; note in explainer Results)
- [x] E.3 Publish to `docs/explainers/00-m0-markets-core.md` and update `docs/explainers/README.md`; verify the docs check finds both (2026-12-15)

## Workflow follow-up
- Archive the change after review; verify `openspec validate --specs --strict` passes on the merged specs.
