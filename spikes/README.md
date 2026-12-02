# Verification spikes

Small, throw-away scripts that answer the open questions in `docs/verification.md` (V1–V13) before code depends on them.

Rules:
- One script per item: `v<ID>_<topic>.py` (e.g. `v2_fingrid_snapshots.py`).
- Live API calls are allowed here, but must respect rate limits (Fingrid: ≤1 request per 2 s, ≤10 000 per 24 h).
- Outputs go to `spikes/output/` (git-ignored). Never commit raw data.
- Record the result, date and decision in the results table of `docs/verification.md`, and update affected proposals/designs/explainers.

Priority: V2 (start Fingrid snapshots today), V1, V3, V5a.
