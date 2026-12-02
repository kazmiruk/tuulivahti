# Setup

From the downloaded archive to a coding agent working on milestone M0. Private repository; licence PolyForm Noncommercial 1.0.0.

## 0. Prerequisites

- git, Python 3.12, Node.js 20+, a GitHub account (optional: GitHub CLI `gh`).
- A coding agent, e.g. Claude Code.
- A machine that can run 24/7 for data collection (home server or small VM). Fingrid's rolling forecast must be recorded continuously from day one; gaps cannot be recovered.

## 1. Accounts and keys (start today; some take days)

| Service | What to do | Needed for |
|---|---|---|
| Fingrid Open Data | Sign up at data.fingrid.fi → developer portal → subscribe to "Open Data starter" → copy API key | M0, V1, V2 |
| ENTSO-E Transparency | Register on the Transparency Platform, then request RESTful API access by email as described in ENTSO-E's API guide; a security token is issued afterwards (can take days) | M0 |
| EUMETSAT Data Store | Create an EUMETSAT account; get API key and secret for the Data Store | M2, V5a |
| Copernicus CDS | Create an account, accept the ERA5 licence, copy the API key from your profile | M1 |
| Nord Pool REMIT UMM | Optional; register for API access (terms: V9) | M1 |

## 2. Create the private repository

```bash
gh repo create tuulivahti --private \
  --description "Satellite-informed wind nowcasting and imbalance early warning for Finland. Spots deviations from Fingrid's wind forecast earlier than the official update — measured in minutes and euros."
```

Or create it in the web UI **without** README, licence or .gitignore (they are in the archive).

## 3. Unpack and initialise

```bash
unzip tuulivahti.zip && cd tuulivahti
ls -la                      # .gitignore, .github/, .env.example, .editorconfig, .gitattributes must be present
git init -b main
cp .env.example .env        # fill in the keys you already have; .env is git-ignored
```

## 4. OpenSpec and agent skills

```bash
npm install -g @fission-ai/openspec@2.2.0
export OPENSPEC_TELEMETRY=0
openspec init --tools claude --scope project    # use your tools instead of "claude" if needed
openspec list                                   # expect six changes: m0 … m5
for c in openspec/changes/m*; do openspec validate "$(basename $c)" --strict; done
```

`openspec init` keeps `openspec/config.yaml`, `AGENTS.md` and `CLAUDE.md`, and adds agent skills to `.agents/` and `.claude/` — commit them.

Optional: check the figures build (`python -m venv .venv && . .venv/bin/activate && pip install matplotlib numpy && python docs/images/src/make_figures.py`). SVGs may differ byte-wise across matplotlib versions; commit only if you changed a figure on purpose.

## 5. First commit and push

```bash
git add -A
git status                  # must NOT list .env, data/, cache/ or reports/
git commit -m "chore: planning package — OpenSpec changes, docs, explainers, figures"
git remote add origin git@github.com:<your-user>/tuulivahti.git
git push -u origin main
```

CI runs two jobs now (no tracked data/secrets; OpenSpec validation); the Python job starts once `pyproject.toml` exists. Private repositories use your GitHub Actions minutes; this CI is light.

## 6. GitHub settings

- About: description above; topics `wind-power nowcasting energy-forecasting satellite-data eumetsat ecmwf fingrid electricity-market balancing-market finland openspec python`.
- Branch protection for `main` (require pull request and passing CI). On a free personal account this may not be available for private repositories; then follow the rule by convention.
- No repository secrets are needed: CI never calls live APIs.

## 7. First agent session — verification V1 and V2

Open the agent in the repository root and give it this prompt:

> Read AGENTS.md and all artifacts of `openspec/changes/m0-markets-core`. Do only section 0 of its tasks for now, starting with V1 and V2 (`docs/verification.md`).
> V1: using `FINGRID_API_KEY` from `.env`, determine the data endpoint, parameters, time format and pagination; record them in `docs/sources.md` and in the results table of `docs/verification.md`.
> V2: write `spikes/v2_fingrid_snapshots.py` that, respecting the rate limit, saves the full 72-hour horizon of dataset 245 every 15 minutes and dataset 246 once a day at 12:30 Europe/Helsinki, into `spikes/output/` with the fetch time in each file name. Give me the exact command to run it continuously (systemd timer or cron) on my always-on machine.
> Then stop and report. Do not start task 1.1.

Start the V2 script on the always-on machine the same day. After 3 days ask the agent to analyse the snapshots as described in V2 and record the decision.

## 8. Continue M0

> Continue `m0-markets-core`: finish section 0 (V8, V13), then implement tasks in order on branch `change/m0-markets-core`. Follow AGENTS.md; keep `explainer.md` true in the same task group; open a pull request per task group; do not archive.

Claude Code shortcut: `/openspec-apply-change m0-markets-core`.

Your loop: review each pull request against its checklist → merge → keep the results table in `docs/verification.md` up to date.

## 9. In parallel

- **V5a (AMV density over Finland)** as soon as EUMETSAT credentials arrive — it decides whether the satellite part goes ahead (`docs/roadmap.md`).
- M1 checks V3, V4, V6, V7, V9, V10 while M0 is being built.

## 10. Later: publishing under Apache-2.0

1. Replace `LICENSE` with the Apache-2.0 text and add a `NOTICE`; update the licence sections in `README.md`, `CONTRIBUTING.md`, `docs/vision.md` and `openspec/config.yaml`.
2. Confirm all code is yours or under compatible licences (check dependency licences; no external contributions without agreement).
3. Scan the full git history for secrets and data (e.g. gitleaks or trufflehog) and clean it before switching visibility.
4. Consider publishing only the data layer under Apache-2.0 and keeping the nowcast engine noncommercial or private.
