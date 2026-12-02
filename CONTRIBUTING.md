# Contributing

Thank you for your interest. Tuulivahti is source-available under the PolyForm Noncommercial License 1.0.0 (see `LICENSE`).

## Licence of contributions

Contributions are accepted under the project licence. Because the copyright holder may offer separate commercial licences, external contributions are accepted only after agreement in an issue on how they may be licensed. Please open an issue before starting substantial work.

## How work is organised

- Plans live in OpenSpec (`openspec/`), schema `spec-driven-explained`: every change has a proposal, specs, a design, an **explainer** and a task list.
- Milestone changes are applied in order (M0 → M5). New work starts as a new change: the `openspec-propose` skill or `openspec new change <name>`.
- Every change explains itself in `explainer.md` — what, why, how it works with numbers, decisions and costs, how we know it works, and measured results. See `docs/explainers/README.md`.

## Before opening a pull request

- `ruff check . && ruff format --check .`
- `pytest -q`
- `python tools/docs_check.py`
- `openspec validate <change> --strict`
- No data, no secrets, no live API calls in tests.
- If you changed defaults, formulas or thresholds, update the explainer or the reference doc in the same pull request.

Coding agents: follow `AGENTS.md`.
