# AGENTS.md — instructions for coding agents

Tuulivahti: satellite-informed wind nowcasting and imbalance early warning for Finland. Goal: detect deviations of Finnish wind production from the official forecast earlier than Fingrid's rolling forecast reflects them, and measure the gain in minutes and euros. Source-available, noncommercial licence (PolyForm Noncommercial 1.0.0).

## Read first, in this order

1. `openspec/config.yaml` — project context and authoring rules.
2. The active change in `openspec/changes/<change>/`: `proposal.md`, `specs/`, `design.md`, `explainer.md`, `tasks.md`.
3. `docs/verification.md` for any verification item (V1–V13) the change depends on.
4. `docs/sources.md` before touching a data source; `docs/engine.md` and `docs/benchmark.md` before touching formulas or metrics.

## Workflow (OpenSpec, schema `spec-driven-explained`)

- Changes are milestones and are applied in order: `m0-markets-core` → `m1-weather-and-fleet` → `m2-satellite-inputs` → `m3-analysis-cycle` → `m4-nowcast-models` → `m5-fingrid-benchmark`. Work on one change at a time unless the human says otherwise.
- Use the OpenSpec skills installed by `openspec init` (`openspec-apply-change`, `openspec-update-change`, `openspec-archive-change`, `openspec-propose`, `openspec-explore`). In Claude Code: `/openspec-apply-change m0-markets-core`; in other tools ask "openspec apply m0-markets-core". CLI fallback: `openspec instructions apply --change <change> --json`. Apply is blocked until the change has an explainer.
- Do tasks in order. Section 0 (verification spikes) comes before any task that depends on its result.
- If a spike result or an implementation finding changes specs, design or task breakdown: stop, update the artifacts (including `explainer.md`), and ask the human before continuing if scope changes.
- Mark a task `[x]` only when the verification written in the task passes.
- Keep `explainer.md` true in the same task group as the code change. Fill its Results section with measured numbers before archive.
- Validate before every commit that touches `openspec/`: `openspec validate <change> --strict`.
- Never archive a change (`openspec-archive-change`) without explicit human approval.

## Hard rules

- **No real data or secrets in git.** `data/`, `cache/`, `reports/`, `.env` are ignored; tests use recorded HTTP or synthetic fixtures only.
- **No live API calls in tests or CI.** Live calls only in collectors, spikes and manual runs.
- **Long jobs on the VM.** Spikes, backfills, and any live pull expected to run longer than ~1 h run on the Azure VM (`deploy/vm/`, `docs/operations.md`), not on a developer laptop. Use the manual spike units or `nohup` there; pull results or `data/` locally for analysis.
- **Respect rate limits.** Fingrid: ≤1 request per 2 s and ≤10 000 per 24 h per key. Every live call goes through the shared rate limiter, including spikes and backfills.
- **As-of correctness.** Every forecast-like row has `issued_at_utc` = time it became available to us. Never use information from after a cutoff. ERA5 is `not_as_of` and is never a model input at prediction time.
- **UTC, timezone-aware datetimes only.** Naive datetimes are bugs.
- **Native resolution in raw data.** Resample only in derived tables.
- **No silent logic changes.** Changing defaults, formulas or thresholds (`config/engine.yaml`, `src/tuulivahti/engine/`, `settle.py`, `benchmark.py`) requires updating the explainer or `docs/engine.md` / `docs/benchmark.md` in the same pull request.
- **Dependencies.** Follow `docs/dependencies.md`: permissive licences only (MIT, BSD, Apache-2.0, ISC, PSF, MPL-2.0, CC0); never GPL/AGPL, non-commercial or source-available packages; LGPL only with human approval. Do not copy code from other projects or AI-recalled snippets of known projects without a licence check. Pin versions in the lock file. No paid data sources.
- **Figures are code.** Never hand-draw or paste screenshots; add or change a function in `docs/images/src/make_figures.py`, regenerate, and keep captions true.
- **Ask, don't guess** on scope, data licences/terms, or anything that would change specs.

## Setup and commands

The Python skeleton is created by task 1.1 of `m0-markets-core`; until then only OpenSpec commands work.

```bash
# Python 3.12, editable install with dev tools (defined in pyproject.toml as extra "dev")
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

ruff check . && ruff format --check .
pytest -q
python tools/docs_check.py            # explainers, docstrings, figures (after M0 task 1b.1)
python docs/images/src/make_figures.py  # regenerate all figures after changing logic they illustrate

npm install -g @fission-ai/openspec@2.2.0
OPENSPEC_TELEMETRY=0 openspec validate <change> --strict
```

Credentials come from `.env` (copy `.env.example`); never print them.

## Code conventions

- Layout per `docs/architecture.md`: `src/tuulivahti/{data,sources,engine}/`, `settle.py`, `benchmark.py`, `report/`, CLI in `cli.py` (`vahti` command).
- Python 3.12, type hints everywhere, `pydantic` for configuration, `polars` for frames, `duckdb` for queries, `httpx` for HTTP.
- Every source is a plugin with `fetch`, `snapshot`, `licence`; no source-specific code in store, settlement or benchmark.
- Defaults live in `config/*.yaml`, not in code constants.
- Every public module starts with a docstring: purpose, inputs, outputs, and a link to the explainer section or reference doc that explains its logic.
- Logs are structured; secrets are masked.
- Tests: `pytest`; recorded HTTP for sources; synthetic fields for the engine. Name tests after the spec requirement and scenario they cover (e.g. `test_snapshots__fingrid_rolling_wind_forecast`), so every scenario in `specs/` maps to at least one test.

## Git and pull requests

- One branch per change: `change/<change-name>`; small commits; messages like `feat(m0): fingrid plugin with rate limiter`.
- Fill `.github/pull_request_template.md`. Use the label `no-explainer-change` only with a one-line reason in the PR description.

## Definition of done (per task group)

Tests pass · ruff clean · docs check passes · explainer updated if logic changed · `openspec validate <change> --strict` passes · no data or secrets staged.

## Environment variables

`FINGRID_API_KEY`, `ENTSOE_TOKEN`, `EUMETSAT_KEY`, `EUMETSAT_SECRET`, `CDSAPI_URL`, `CDSAPI_KEY`, `NORDPOOL_UMM_USERNAME`, `NORDPOOL_UMM_PASSWORD`, `VAHTI_DATA_DIR`, `VAHTI_CACHE_DIR`. See `.env.example`.
