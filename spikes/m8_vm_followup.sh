#!/usr/bin/env bash
# M8 follow-up on the Azure VM: eSett backfill for V27 lags (no Fingrid FG-RT history backfill).
# Run on the VM: bash spikes/m8_vm_followup.sh
set -euo pipefail
cd /opt/tuulivahti
ESETT_KEYS=(
  esett_imbalance_mwh
  esett_production_wind_mwh
  esett_production_total_mwh
  esett_fee_imbalance
)
args=(backfill --from 2024-01-01)
for k in "${ESETT_KEYS[@]}"; do
  args+=(--key "$k")
done
echo "==> vahti ${args[*]}"
.venv/bin/vahti "${args[@]}"
echo "==> row counts"
.venv/bin/python - <<'PY'
from pathlib import Path
from tuulivahti.cli import _open_project

_, _, store, _, _ = _open_project(Path("."))
for key in (
    "esett_imbalance_mwh",
    "esett_production_wind_mwh",
    "wind_fcst_fg_rt",
):
    print(key, store.row_count(key))
PY
echo "Done. Pull data locally: deploy/vm/pull-data.sh — then re-run spikes/v27_publication_lags.py"