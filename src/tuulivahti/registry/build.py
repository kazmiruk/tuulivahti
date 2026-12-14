"""Build and persist a combined registry snapshot.

Purpose: fetch or accept register XLSX files, parse wind rows, match sources, and write Parquet
under `data/registry/`.
Inputs: `RegistryConfig`, optional local bytes; otherwise live HTTPS fetch.
Outputs: `RegistryBuildResult` with row counts and snapshot path.
Reference: openspec/changes/m1-weather-and-fleet/explainer.md (registry and clusters).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import polars as pl

from tuulivahti.config import RegistryConfig
from tuulivahti.data.store import Store
from tuulivahti.registry.capacity_check import build_capacity_report, render_capacity_markdown
from tuulivahti.registry.clusters import ClustersConfig, assign_clusters
from tuulivahti.registry.energiavirasto import parse_energiavirasto_wind
from tuulivahti.registry.fetch import fetch_register_bytes
from tuulivahti.registry.map_report import render_cluster_map_svg
from tuulivahti.registry.match import merge_registry_sources
from tuulivahti.registry.report import render_match_report
from tuulivahti.registry.uusiutuvat import parse_uusiutuvat_operating

REGISTRY_COLUMNS: tuple[tuple[str, pl.DataType], ...] = (
    ("source", pl.String()),
    ("source_name", pl.String()),
    ("company", pl.String()),
    ("municipality", pl.String()),
    ("location_text", pl.String()),
    ("capacity_mw", pl.Float64()),
    ("plant_type", pl.String()),
    ("main_fuel", pl.String()),
    ("online_year", pl.Int32()),
    ("wtg_count", pl.Int32()),
    ("owner", pl.String()),
    ("turbine_manufacturer", pl.String()),
)


def _align(frame: pl.DataFrame) -> pl.DataFrame:
    out = frame
    for name, dtype in REGISTRY_COLUMNS:
        if name not in out.columns:
            out = out.with_columns(pl.lit(None).cast(dtype).alias(name))
    return out.select([name for name, _ in REGISTRY_COLUMNS])


@dataclass(frozen=True)
class RegistryBuildResult:
    built_at_utc: datetime
    output_path: Path
    report_path: Path
    capacity_report_path: Path
    map_path: Path
    energiavirasto_rows: int
    uusiutuvat_rows: int
    parks_rows: int
    matched: int
    ev_only: int
    uu_only: int
    geocoded: int
    fingrid_coverage_pct: float | None
    energiavirasto_url: str
    capacity_mw_ev: float
    capacity_mw_uu: float
    capacity_mw_parks: float


def build_registry_snapshot(
    registry_dir: Path,
    cfg: RegistryConfig,
    clusters_cfg: ClustersConfig,
    *,
    store: Store | None = None,
    ev_bytes: bytes | None = None,
    uu_bytes: bytes | None = None,
    energiavirasto_url: str | None = None,
) -> RegistryBuildResult:
    """Parse sources, match, cluster, and write `registry_dir/built_at=<UTC>/`."""
    built_at = datetime.now(UTC)
    reg_url = energiavirasto_url or ""
    if ev_bytes is None or uu_bytes is None:
        with httpx.Client(follow_redirects=True) as client:
            ev_bytes, uu_bytes, reg_url = fetch_register_bytes(client, cfg)
    ev = _align(parse_energiavirasto_wind(ev_bytes))
    uu = _align(parse_uusiutuvat_operating(uu_bytes))
    parks, match_report = merge_registry_sources(ev, uu, cfg)
    parks = assign_clusters(parks, clusters_cfg)
    stamp = built_at.strftime("%Y%m%dT%H%M%SZ")
    out_dir = registry_dir / f"built_at={stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "wind_parks.parquet"
    report_path = out_dir / "registry_match.md"
    capacity_report_path = out_dir / "registry_capacity.md"
    map_path = out_dir / "clusters_map.svg"
    parks.write_parquet(out_path)
    report_path.write_text(render_match_report(match_report), encoding="utf-8")
    cap_report = build_capacity_report(store, parks, match_report=match_report)
    capacity_report_path.write_text(
        render_capacity_markdown(cap_report, match_report=match_report),
        encoding="utf-8",
    )
    map_path.write_text(render_cluster_map_svg(parks), encoding="utf-8")
    cap_ev = float(ev["capacity_mw"].fill_null(0).sum())
    cap_uu = float(uu["capacity_mw"].fill_null(0).sum())
    cap_parks = float(parks["capacity_mw"].fill_null(0).sum())
    geocoded = parks.filter(pl.col("geocode_quality") != "missing").height
    pct = 100.0 * cap_report.coverage_ratio if cap_report.coverage_ratio is not None else None
    return RegistryBuildResult(
        built_at_utc=built_at,
        output_path=out_path,
        report_path=report_path,
        capacity_report_path=capacity_report_path,
        map_path=map_path,
        energiavirasto_rows=ev.height,
        uusiutuvat_rows=uu.height,
        parks_rows=parks.height,
        matched=match_report.matched,
        ev_only=match_report.ev_only,
        uu_only=match_report.uu_only,
        geocoded=geocoded,
        fingrid_coverage_pct=pct,
        energiavirasto_url=reg_url,
        capacity_mw_ev=cap_ev,
        capacity_mw_uu=cap_uu,
        capacity_mw_parks=cap_parks,
    )
