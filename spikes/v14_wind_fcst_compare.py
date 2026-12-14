#!/usr/bin/env python3
"""Compare ENTSO-E day-ahead wind (A69) with Fingrid FG-DA on overlapping intervals.

Purpose: internal sanity-check after backfill (V14); not a benchmark (different issue times).
Inputs: local store under VAHTI_DATA_DIR or ./data (via `vahti` paths).
Outputs: printed MAE in MW and row count; JSON under spikes/output/.
Reference: docs/verification.md (V14).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "spikes" / "output" / "v14_wind_fcst_compare.json"


def main() -> None:
    series = ROOT / "data" / "raw" / "series"
    if not series.is_dir():
        raise SystemExit(f"no {series}; run deploy/vm/pull-data.sh first")
    con = duckdb.connect()
    con.execute("INSTALL parquet; LOAD parquet;")
    root = str(series)
    sql = """
    WITH ent AS (
      SELECT ts_start_utc, value AS entsoe_mw
      FROM read_parquet(? || '/key=wind_fcst_entsoe_da/**/*.parquet', hive_partitioning=true)
    ),
    fg AS (
      SELECT ts_start_utc, arg_max(value, issued_at_utc) AS fg_mw
      FROM read_parquet(? || '/key=wind_fcst_fg_da/**/*.parquet', hive_partitioning=true)
      GROUP BY 1
    ),
    j AS (
      SELECT e.ts_start_utc, e.entsoe_mw, f.fg_mw
      FROM ent e INNER JOIN fg f ON e.ts_start_utc = f.ts_start_utc
    )
    SELECT
      count(*) AS n,
      avg(abs(entsoe_mw - fg_mw)) AS mae_mw,
      min(ts_start_utc) AS t0,
      max(ts_start_utc) AS t1
    FROM j
    """
    row = con.execute(sql, [root, root]).fetchone()
    n, mae, t0, t1 = row
    payload = {
        "n": int(n or 0),
        "mae_mw": float(mae) if mae is not None else None,
        "ts_start_min": str(t0) if t0 else None,
        "ts_start_max": str(t1) if t1 else None,
        "generated_at": datetime.now(UTC).isoformat(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
