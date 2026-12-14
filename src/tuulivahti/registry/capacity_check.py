"""Compare registry capacity totals with Fingrid dataset 268.

Reference: openspec/changes/m1-weather-and-fleet/specs/wind-registry/spec.md (Fingrid consistency).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import polars as pl

from tuulivahti.data.store import Store
from tuulivahti.registry.clusters import cluster_capacity_table
from tuulivahti.registry.match import RegistryMatchReport


@dataclass(frozen=True)
class RegistryCapacityReport:
    registry_mw_ev: float
    registry_mw_all: float
    fingrid_fcst_basis_mw: float | None
    coverage_ratio: float | None
    below_target: bool
    target_ratio: float = 0.9
    min_coverage_ratio: float | None = None
    min_coverage_at_utc: datetime | None = None
    by_cluster: pl.DataFrame = field(default_factory=pl.DataFrame)
    coverage_vs_fingrid: pl.DataFrame = field(default_factory=pl.DataFrame)
    cluster_capacity_by_year: pl.DataFrame = field(default_factory=pl.DataFrame)


def _ev_parks(parks: pl.DataFrame) -> pl.DataFrame:
    return parks.filter(pl.col("primary_source") == "energiavirasto")


def registry_capacity_mw_at(parks: pl.DataFrame, as_of: datetime) -> float:
    """Sum EV-primary capacity commissioned on or before ``as_of`` (UTC)."""
    if as_of.tzinfo is None:
        msg = "as_of must be timezone-aware"
        raise ValueError(msg)
    total = 0.0
    for row in _ev_parks(parks).iter_rows(named=True):
        year = row.get("online_year")
        if year is not None:
            start = datetime(int(year), 1, 1, tzinfo=UTC)
            if as_of < start:
                continue
        cap = row.get("capacity_mw")
        if cap is not None:
            total += float(cap)
    return total


def cluster_capacity_by_commission_year(parks: pl.DataFrame) -> pl.DataFrame:
    """MW added per cluster and commission year (``online_year``; missing → 1990)."""
    rows: list[dict[str, object]] = []
    for row in parks.filter(pl.col("cluster_id").is_not_null()).iter_rows(named=True):
        year = row.get("online_year")
        y = int(year) if year is not None else 1990
        cap = float(row.get("capacity_mw") or 0.0)
        rows.append(
            {
                "commission_year": y,
                "cluster_id": row["cluster_id"],
                "cluster_label": row.get("cluster_label"),
                "capacity_mw": cap,
            }
        )
    if not rows:
        return pl.DataFrame(
            schema={
                "commission_year": pl.Int32,
                "cluster_id": pl.String,
                "cluster_label": pl.String,
                "capacity_mw": pl.Float64,
            }
        )
    return (
        pl.DataFrame(rows)
        .group_by("commission_year", "cluster_id", "cluster_label")
        .agg(pl.col("capacity_mw").sum().alias("capacity_mw"))
        .sort("commission_year", "cluster_id")
    )


def coverage_vs_fingrid_series(store: Store, parks: pl.DataFrame) -> pl.DataFrame:
    """Registry EV MW vs Fingrid 268 at each capacity timestamp in the local store."""
    frame = store.read("wind_capacity_fcst_basis")
    if frame.is_empty():
        return pl.DataFrame()
    rows: list[dict[str, object]] = []
    for row in frame.sort("ts_start_utc").iter_rows(named=True):
        ts = row["ts_start_utc"]
        if not isinstance(ts, datetime):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        fg = float(row["value"])
        reg = registry_capacity_mw_at(parks, ts)
        ratio = reg / fg if fg > 0 else None
        rows.append(
            {
                "ts_start_utc": ts,
                "registry_ev_mw": reg,
                "fingrid_fcst_basis_mw": fg,
                "coverage_ratio": ratio,
            }
        )
    return pl.DataFrame(rows)


def fingrid_basis_mw(store: Store) -> float | None:
    try:
        frame = store.read("wind_capacity_fcst_basis")
    except KeyError:
        return None
    if frame.is_empty():
        return None
    latest = frame.sort("ts_start_utc").tail(1)
    return float(latest["value"][0])


def build_capacity_report(
    store: Store | None,
    parks: pl.DataFrame,
    *,
    match_report: RegistryMatchReport | None = None,
) -> RegistryCapacityReport:
    registry_ev = registry_capacity_mw_at(parks, datetime.now(UTC))
    registry_all = float(parks["capacity_mw"].fill_null(0).sum())
    series = coverage_vs_fingrid_series(store, parks) if store is not None else pl.DataFrame()
    fg = fingrid_basis_mw(store) if store is not None else None
    ratio = registry_ev / fg if fg and fg > 0 else None
    below = ratio is not None and ratio < 0.9
    min_ratio: float | None = None
    min_at: datetime | None = None
    if not series.is_empty() and "coverage_ratio" in series.columns:
        valid = series.filter(pl.col("coverage_ratio").is_not_null())
        if not valid.is_empty():
            worst = valid.sort("coverage_ratio").head(1)
            min_ratio = float(worst["coverage_ratio"][0])
            min_at = worst["ts_start_utc"][0]
    _ = match_report  # used in render for unmatched list
    return RegistryCapacityReport(
        registry_mw_ev=registry_ev,
        registry_mw_all=registry_all,
        fingrid_fcst_basis_mw=fg,
        coverage_ratio=ratio,
        below_target=below,
        min_coverage_ratio=min_ratio,
        min_coverage_at_utc=min_at,
        by_cluster=cluster_capacity_table(parks),
        coverage_vs_fingrid=series,
        cluster_capacity_by_year=cluster_capacity_by_commission_year(parks),
    )


def _largest_unmatched_ev(match_report: RegistryMatchReport | None) -> list[dict[str, object]]:
    if match_report is None or not match_report.ev_only_rows:
        return []
    return sorted(
        match_report.ev_only_rows,
        key=lambda r: float(r.get("capacity_mw") or 0.0),
        reverse=True,
    )[:20]


def render_capacity_markdown(
    report: RegistryCapacityReport,
    *,
    match_report: RegistryMatchReport | None = None,
) -> str:
    lines = [
        "# Registry capacity check",
        "",
        f"- Energiavirasto total (primary rows, as-of now): **{report.registry_mw_ev:.0f} MW**",
        f"- All parks in snapshot: **{report.registry_mw_all:.0f} MW**",
    ]
    if report.fingrid_fcst_basis_mw is not None:
        pct = 100.0 * report.coverage_ratio if report.coverage_ratio is not None else float("nan")
        flag = " **below 90 % target**" if report.below_target else ""
        fg = report.fingrid_fcst_basis_mw
        lines.append(f"- Fingrid 268 forecast basis (latest): **{fg:.0f} MW**")
        lines.append(f"- EV register / Fingrid (latest): **{pct:.1f} %**{flag}")
        if report.min_coverage_ratio is not None and report.min_coverage_at_utc is not None:
            lines.append(
                f"- Worst overlap in store: **{100.0 * report.min_coverage_ratio:.1f} %** "
                f"at {report.min_coverage_at_utc.isoformat()}"
            )
    else:
        lines.append("- Fingrid 268: *not in local store*")
    if report.below_target:
        unmatched = _largest_unmatched_ev(match_report)
        if unmatched:
            lines.extend(["", "## Largest Energiavirasto-only parks (unmatched)", ""])
            for row in unmatched:
                cap = float(row.get("capacity_mw") or 0.0)
                lines.append(f"- {row.get('source_name')} ({cap:.1f} MW)")
    lines.extend(["", "## Capacity by cluster (snapshot)", ""])
    if report.by_cluster.is_empty():
        lines.append("_No clustered parks._")
    else:
        lines.append("| Cluster | MW | Parks |")
        lines.append("|---------|-----|-------|")
        for row in report.by_cluster.iter_rows(named=True):
            lines.append(
                f"| {row['cluster_label']} (`{row['cluster_id']}`) | "
                f"{row['capacity_mw']:.0f} | {row['park_count']} |"
            )
    if not report.cluster_capacity_by_year.is_empty():
        lines.extend(["", "## Cluster capacity additions by commission year", ""])
        lines.append("| Year | Cluster | MW added |")
        lines.append("|------|---------|----------|")
        for row in report.cluster_capacity_by_year.iter_rows(named=True):
            lines.append(
                f"| {row['commission_year']} | {row['cluster_label']} "
                f"(`{row['cluster_id']}`) | {row['capacity_mw']:.0f} |"
            )
    if not report.coverage_vs_fingrid.is_empty():
        lines.extend(["", "## Registry vs Fingrid 268 (store timestamps)", ""])
        lines.append("| Timestamp (UTC) | Registry EV MW | Fingrid MW | Coverage % |")
        lines.append("|-----------------|----------------|------------|------------|")
        tail = report.coverage_vs_fingrid.tail(12)
        for row in tail.iter_rows(named=True):
            cov = row["coverage_ratio"]
            pct = f"{100.0 * cov:.1f}" if cov is not None else "—"
            lines.append(
                f"| {row['ts_start_utc']} | {row['registry_ev_mw']:.0f} | "
                f"{row['fingrid_fcst_basis_mw']:.0f} | {pct} |"
            )
        if report.coverage_vs_fingrid.height > 12:
            lines.append(f"| … | | | ({report.coverage_vs_fingrid.height} rows in store) |")
    lines.append("")
    return "\n".join(lines)
