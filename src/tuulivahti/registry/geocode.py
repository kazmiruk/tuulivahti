"""Attach approximate coordinates to registry parks.

Reference: openspec/changes/m1-weather-and-fleet/design.md (D4).
"""

from __future__ import annotations

import polars as pl

from tuulivahti.registry.municipalities import municipality_centroid
from tuulivahti.registry.normalize import split_uu_farm_label


def geocode_parks(parks: pl.DataFrame) -> pl.DataFrame:
    """Add `lat`, `lon`, and `geocode_quality` columns."""
    rows = []
    for row in parks.iter_rows(named=True):
        lat, lon, quality = _geocode_row(row)
        rows.append({**row, "lat": lat, "lon": lon, "geocode_quality": quality})
    return pl.DataFrame(rows)


def _geocode_row(row: dict[str, object]) -> tuple[float | None, float | None, str]:
    mun = str(row.get("municipality") or "")
    centroid = municipality_centroid(mun)
    if centroid:
        return centroid[0], centroid[1], "municipality"
    label = str(row.get("source_name") or "")
    uu_mun, _ = split_uu_farm_label(label)
    centroid = municipality_centroid(uu_mun)
    if centroid:
        return centroid[0], centroid[1], "uu_municipality"
    for part in label.replace(",", " ").split():
        centroid = municipality_centroid(part)
        if centroid:
            return centroid[0], centroid[1], "name_token"
    return None, None, "missing"
