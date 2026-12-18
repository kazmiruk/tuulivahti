#!/usr/bin/env bash
# M8 follow-up on the Azure VM: eSett volume backfill for V27 (no Fingrid FG-RT history backfill).
# Run on the VM: bash spikes/m8_vm_followup.sh
#
# eSett responses cap at ~20k rows per request; catalogue uses backfill_chunk_days: 31 for EXP13/16.
set -euo pipefail
cd /opt/tuulivahti
FROM=2023-05-22
KEYS=(
  esett_imbalance_mwh
  esett_production_wind_mwh
  esett_production_total_mwh
  esett_fee_imbalance
)
for k in "${KEYS[@]}"; do
  echo "==> vahti backfill --from ${FROM} --restart --key ${k}"
  .venv/bin/vahti backfill --from "${FROM}" --restart --key "${k}"
done
echo "==> row counts"
.venv/bin/python - <<'PY'
from pathlib import Path
from tuulivahti.cli import _open_project

_, _, store, _, _ = _open_project(Path("."))
for key in (
    "esett_imbalance_mwh",
    "esett_production_wind_mwh",
    "esett_production_total_mwh",
    "wind_fcst_fg_rt",
):
    n = store.row_count(key)
    if n == 0:
        print(key, 0)
        continue
    df = store.read(key).select("ts_start_utc")
    print(key, n, df["ts_start_utc"].min(), df["ts_start_utc"].max())
PY
echo "Done. Pull data locally: deploy/vm/pull-data.sh — then spikes/v27_publication_lags.py"