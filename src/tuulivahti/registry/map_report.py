"""SVG cluster review map for registry snapshots.

Reference: openspec/changes/m1-weather-and-fleet/tasks.md (task 5.3).
"""

from __future__ import annotations

import math

import polars as pl


def render_cluster_map_svg(parks: pl.DataFrame, *, width: int = 800, height: int = 900) -> str:
    """Simple Finland-box scatter: parks sized by sqrt(capacity), coloured by cluster."""
    usable = parks.filter(pl.col("lat").is_not_null() & pl.col("lon").is_not_null())
    if usable.is_empty():
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
            "<text x='20' y='40'>No geocoded parks</text></svg>"
        )
    lon_min, lon_max = 19.0, 32.0
    lat_min, lat_max = 59.5, 70.5

    def x(lon: float) -> float:
        return 40 + (lon - lon_min) / (lon_max - lon_min) * (width - 80)

    def y(lat: float) -> float:
        return height - 40 - (lat - lat_min) / (lat_max - lat_min) * (height - 80)

    palette = [
        "#1f77b4",
        "#ff7f0e",
        "#2ca02c",
        "#d62728",
        "#9467bd",
        "#8c564b",
        "#e377c2",
        "#7f7f7f",
        "#bcbd22",
        "#17becf",
        "#aec7e8",
        "#ffbb78",
    ]
    cluster_ids = usable["cluster_id"].drop_nulls().unique().sort().to_list()
    color = {cid: palette[i % len(palette)] for i, cid in enumerate(cluster_ids)}

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<rect width='100%' height='100%' fill='#fafafa'/>",
        "<text x='40' y='28' font-size='14'>"
        "Wind parks by cluster (approx. municipality centres)</text>",
    ]
    for row in usable.iter_rows(named=True):
        lat_v, lon_v = float(row["lat"]), float(row["lon"])
        cap = float(row["capacity_mw"] or 1.0)
        r = min(14.0, max(2.0, math.sqrt(cap) * 0.8))
        cid = row.get("cluster_id")
        fill = color.get(cid, "#333333") if cid else "#aaaaaa"
        parts.append(
            f"<circle cx='{x(lon_v):.1f}' cy='{y(lat_v):.1f}' r='{r:.1f}' fill='{fill}' "
            f"fill-opacity='0.55' stroke='#333' stroke-width='0.5'>"
            f"<title>{row.get('source_name')} {cap:.0f} MW</title></circle>"
        )
    ly = 50
    for cid in cluster_ids:
        parts.append(
            f"<rect x='{width - 220}' y='{ly}' width='10' height='10' fill='{color[cid]}'/>"
            f"<text x='{width - 204}' y='{ly + 9}' font-size='11'>{cid}</text>"
        )
        ly += 16
    parts.append("</svg>")
    return "\n".join(parts)
