# CLAUDE.md

All project instructions for coding agents live in AGENTS.md:

@AGENTS.md

Claude Code specifics:
- Use the OpenSpec skills in `.claude/skills/` (created by `openspec init`): `/openspec-explore`, `/openspec-apply-change <change>`, `/openspec-update-change`, `/openspec-archive-change` (archive only with explicit approval).
- Before editing, read the active change's `explainer.md`; after editing logic, update it in the same task group.
