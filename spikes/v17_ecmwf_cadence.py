#!/usr/bin/env python3
"""Check ECMWF open-data row counts and distinct issue times per day (M6 task 1.4)."""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

from tuulivahti.config import resolve_paths
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store

KEY = "ecmwf_u100"
EXPECTED_ROWS = 480  # four runs × 120 quarter-hourly steps (0–27 h at 3 h)
EXPECTED_RUNS_MIN = 4


def main() -> None:
    paths = resolve_paths(Path(__file__).resolve().parents[1])
    store = Store(paths.data_dir, load_catalog(paths.config_dir / "catalog.yaml"))
    frame = store.read(KEY)
    if frame.is_empty():
        print(f"no rows for {KEY}")
        sys.exit(1)
    daily = (
        frame.with_columns(pl.col("issued_at_utc").dt.date().alias("day"))
        .group_by("day")
        .agg(pl.col("issued_at_utc").n_unique().alias("issues"), pl.len().alias("rows"))
        .sort("day", descending=True)
    )
    print(daily.head(14))
    recent = daily.head(7)
    ok_rows = (recent["rows"] >= EXPECTED_ROWS).sum()
    ok_issues = (recent["issues"] >= EXPECTED_RUNS_MIN).sum()
    print(
        f"last 7 days: rows>={EXPECTED_ROWS} on {ok_rows}/7, "
        f"issues>={EXPECTED_RUNS_MIN} on {ok_issues}/7"
    )


if __name__ == "__main__":
    main()
