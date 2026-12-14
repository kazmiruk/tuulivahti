# Delta for project-documentation

## Purpose

Make every change understandable without reading code: each change ships a plain-language explainer of the problem, the logic, the technical decisions, how we know it works and the measured results, and the repository checks that explainers exist and stay in sync.

## ADDED Requirements

### Requirement: Explainer per change
Every change SHALL contain `explainer.md` before its task list is created and before implementation starts, as enforced by the project schema `spec-driven-explained`.

#### Scenario: Tasks requested without explainer
- **WHEN** a change has proposal, specs and design but neither `explainer.md` nor `tasks.md`
- **THEN** `openspec status` shows tasks as blocked by the explainer and names the explainer as the next artifact

#### Scenario: Implementation requested without explainer
- **WHEN** `openspec instructions apply` runs for a change without `explainer.md`
- **THEN** the apply instructions report the change as blocked with missing artifact explainer

### Requirement: Explainer structure
`explainer.md` SHALL contain the headings Summary, The problem, Key concepts, How it works, Decisions and why, How we know it works, Limits and risks, What it enables next, Results and Glossary.

#### Scenario: Heading missing
- **WHEN** the docs check runs on a change whose explainer lacks "How we know it works"
- **THEN** the check fails and names the change and the missing heading

### Requirement: Worked example
Each explainer SHALL include at least one worked example with numbers in "How it works".

#### Scenario: No numbers
- **WHEN** the "How it works" section contains no numeric example
- **THEN** the docs check reports a warning for that change

### Requirement: Results before archive
Before a change is archived, the Results section of its explainer MUST contain measured results and deviations from plan instead of the placeholder text.

#### Scenario: Placeholder left
- **WHEN** the docs check runs in pre-archive mode and Results still says "To be filled after implementation"
- **THEN** the check fails

### Requirement: Published explainers
After a change is archived, `docs/explainers/<NN>-<change-name>.md` SHALL contain its final explainer and `docs/explainers/README.md` SHALL list it with milestone, date and status.

#### Scenario: Archived change without published explainer
- **WHEN** the docs check finds an archived change with no matching file in `docs/explainers/`
- **THEN** the check fails

### Requirement: Explainers stay in sync with code
A pull request that changes engine configuration defaults, formulas or thresholds (`config/engine.yaml`, `src/tuulivahti/engine/`, `src/tuulivahti/settle.py`, `src/tuulivahti/benchmark.py`) SHALL also change the related explainer or `docs/engine.md` / `docs/benchmark.md`.

#### Scenario: Silent threshold change
- **WHEN** a pull request changes the default decay time τ in `config/engine.yaml` without touching any explainer or `docs/engine.md`
- **THEN** CI fails with a message asking to update the explanation

#### Scenario: Explicit exemption
- **WHEN** the pull request carries the label `no-explainer-change` with a one-line reason in its description
- **THEN** the check passes and the reason is kept in the CI log

### Requirement: Module documentation
Every public Python module SHALL start with a docstring stating its purpose, inputs and outputs, and a link to the explainer section or reference doc that explains its logic.

#### Scenario: Module without link
- **WHEN** a module docstring has no link to `docs/` or an explainer
- **THEN** the docs check reports the module

### Requirement: Reproducible figures
Every image referenced from docs or explainers SHALL exist under `docs/images/` and SHALL be produced by a function in `docs/images/src/make_figures.py`; hand-made images and screenshots MUST NOT be used.

#### Scenario: Missing image
- **WHEN** an explainer references `/docs/images/x.svg` that does not exist
- **THEN** the docs check fails and names the file and the reference

#### Scenario: Image without generator
- **WHEN** `docs/images/` contains an SVG that no function in the generator writes
- **THEN** the docs check fails and names the file

### Requirement: Figure captions
Every embedded figure SHALL be followed by a one-line caption stating what the reader should notice.

#### Scenario: Caption missing
- **WHEN** an image line is not followed by an italic caption line
- **THEN** the docs check reports a warning with file and line

