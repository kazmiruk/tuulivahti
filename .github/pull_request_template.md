## What and why

<!-- One or two sentences. Link the OpenSpec change and task group (e.g. m0-markets-core, section 1). -->

## Checklist (definition of done)

- [ ] Tests pass (`pytest`); new behaviour has tests named after the spec requirement and scenario
- [ ] `ruff check .` and `ruff format --check .` are clean
- [ ] `python tools/docs_check.py` passes (once the docs check exists, M0 task 1b.1)
- [ ] `explainer.md` updated if logic changed (formulas, defaults, thresholds, decisions)
- [ ] `openspec validate <change> --strict` passes
- [ ] No data, caches, reports or secrets staged (`git status` shows no `.env`, `data/`, `cache/`, `reports/`)
- [ ] No live API calls in tests; live calls only in collectors, spikes and manual runs
- [ ] New dependencies follow `docs/dependencies.md` (licence allowed, added to its table)

## Explainer exemption

<!-- Only if the label `no-explainer-change` is set: one line explaining why no explainer or reference doc changed. -->
