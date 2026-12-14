#!/usr/bin/env python3
"""V2 check on the local store: do FG-RT snapshots differ before delivery? Is FG-DA stable?

Purpose: fill docs/verification.md V2 from collected snapshots (no live API required).
Run: python spikes/v2_store_check.py
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from tuulivahti.config import resolve_paths
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store

RT = "wind_fcst_fg_rt"
DA = "wind_fcst_fg_da"


def main() -> None:
    paths = resolve_paths(Path(__file__).resolve().parents[1])
    catalog = load_catalog(paths.config_dir / "catalog.yaml")
    store = Store(paths.data_dir, catalog)
    rt = store.read(RT)
    if rt.is_empty():
        print("no wind_fcst_fg_rt rows")
        return
    by_target = (
        rt.group_by("ts_start_utc")
        .agg(
            pl.len().alias("snapshots"),
            pl.col("value").n_unique().alias("distinct_values"),
            pl.col("issued_at_utc").min().alias("first_issue"),
            pl.col("issued_at_utc").max().alias("last_issue"),
        )
        .sort("ts_start_utc")
    )
    moving = by_target.filter(pl.col("distinct_values") > 1)
    print(f"targets with snapshots: {by_target.height}")
    print(f"targets with >1 distinct value across issues: {moving.height}")
    passed = by_target.filter(pl.col("ts_start_utc") < datetime.now(UTC) - timedelta(hours=1))
    if passed.height:
        sample = passed.sort("ts_start_utc", descending=True).head(10)
        print("\nlast 10 delivered targets:")
        print(sample)
    da = store.read(DA)
    rev = (
        da.group_by("ts_start_utc")
        .agg(pl.col("value").n_unique().alias("distinct_values"), pl.len().alias("rows"))
        .filter(pl.col("distinct_values") > 1)
    )
    print(f"\nFG-DA targets with >1 stored value: {rev.height} (revisions or duplicates)")


if __name__ == "__main__":
    main()
