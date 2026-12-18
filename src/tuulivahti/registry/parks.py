"""Load wind parks from the latest registry snapshot on disk.

Purpose: ERA5 and other collectors sample fields at ``park_id`` locations from
``data/registry/built_at=…/wind_parks.parquet``.
Inputs: ``data/registry/`` directory.
Outputs: parks table with ``park_id``, ``lat``, ``lon``, and cluster columns.
Reference: openspec/changes/m1-weather-and-fleet/explainer.md (registry and clusters).
"""

from __future__ import annotations

from pathlib import Path

import polars as pl


class RegistrySnapshotMissing(LookupError):
    """No ``wind_parks.parquet`` under ``data/registry/``."""


def latest_wind_parks(registry_dir: Path) -> pl.DataFrame:
    """Newest ``wind_parks.parquet`` by ``built_at=*`` directory name."""
    root = Path(registry_dir)
    if not root.is_dir():
        raise RegistrySnapshotMissing(f"registry directory missing: {root}")
    candidates: list[tuple[str, Path]] = []
    for child in root.iterdir():
        if not child.is_dir() or not child.name.startswith("built_at="):
            continue
        path = child / "wind_parks.parquet"
        if path.is_file():
            candidates.append((child.name.removeprefix("built_at="), path))
    if not candidates:
        raise RegistrySnapshotMissing(f"no wind_parks.parquet under {root}")
    candidates.sort(key=lambda t: t[0], reverse=True)
    return pl.read_parquet(candidates[0][1])


def geocoded_parks(parks: pl.DataFrame) -> pl.DataFrame:
    """Parks with finite coordinates (municipality centroids or better)."""
    if parks.is_empty():
        return parks
    return parks.filter(
        pl.col("lat").is_not_null() & pl.col("lon").is_not_null() & pl.col("park_id").is_not_null()
    )
