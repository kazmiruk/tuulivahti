"""Data-quality report: what the store holds, what is missing, what looks wrong.

Purpose: make data problems visible before they reach a model or a euro figure. Gaps are listed,
never filled; snapshot cadence shows when the machine collecting the rolling forecast was off.
Inputs: the store (read through DuckDB) and the catalogue; thresholds from `config/ingest.yaml`
(`gap_intervals`, `snapshot_gap_s`, `retired_factor`, `max_listed_gaps`).
Outputs: `QualityReport` and Markdown for `reports/quality.md`. Per series and entity: covered
period, intervals present and expected, gaps longer than `gap_intervals`, overlapping intervals
and duplicates, resolution changes, snapshot count and cadence (gaps longer than `snapshot_gap_s`),
value min/max/null counts, and a "possibly retired" flag when no interval ended within
`retired_factor` native resolutions.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How we know it works") and
specs/data-ingestion/spec.md ("Data-quality report", "Retired datasets").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import polars as pl

from tuulivahti.config import IngestConfig
from tuulivahti.data.catalog import CatalogEntry
from tuulivahti.data.store import Store


@dataclass
class Gap:
    start: datetime
    end: datetime
    missing_intervals: int


@dataclass
class SeriesQuality:
    key: str
    entity_id: str
    unit: str
    rows: int = 0
    first_start: datetime | None = None
    last_end: datetime | None = None
    intervals_present: int = 0
    intervals_expected: int = 0
    gaps: list[Gap] = field(default_factory=list)
    gap_count: int = 0
    overlaps: int = 0
    duplicates: int = 0
    resolutions: dict[int, int] = field(default_factory=dict)
    resolution_changes: list[tuple[datetime, int, int]] = field(default_factory=list)
    value_min: float | None = None
    value_max: float | None = None
    value_nulls: int = 0
    flags: dict[str, int] = field(default_factory=dict)
    snapshots: int = 0
    snapshot_first: datetime | None = None
    snapshot_last: datetime | None = None
    snapshot_median_s: float | None = None
    snapshot_gaps: list[Gap] = field(default_factory=list)
    snapshot_gap_count: int = 0
    possibly_retired: bool = False


@dataclass
class QualityReport:
    generated_at: datetime
    series: list[SeriesQuality] = field(default_factory=list)
    empty_keys: list[str] = field(default_factory=list)


def _gaps(starts: pl.DataFrame, cfg: IngestConfig) -> tuple[list[Gap], int, int]:
    """Gaps between consecutive intervals; returns (listed gaps, gap count, missing intervals)."""
    spans = starts.sort("ts_start_utc").with_columns(
        pl.col("ts_start_utc").shift(-1).alias("_next"),
    )
    spans = spans.with_columns(
        (pl.col("_next") - pl.col("ts_end_utc")).dt.total_seconds().alias("_gap_s")
    ).filter(pl.col("_gap_s") > 0)
    if spans.is_empty():
        return [], 0, 0
    spans = spans.with_columns(
        (pl.col("_gap_s") / pl.col("resolution_s")).round().cast(pl.Int64).alias("_missing")
    ).filter(pl.col("_missing") > 0)
    reported = spans.filter(pl.col("_missing") > cfg.gap_intervals)
    gaps = [
        Gap(r["ts_end_utc"], r["_next"], int(r["_missing"]))
        for r in reported.head(cfg.max_listed_gaps).iter_rows(named=True)
    ]
    return gaps, reported.height, int(spans["_missing"].sum())


def _overlaps(starts: pl.DataFrame) -> int:
    ordered = starts.sort("ts_start_utc")
    prev_end = ordered["ts_end_utc"].shift(1)
    return int((ordered["ts_start_utc"] < prev_end).sum())


def analyse_series(
    frame: pl.DataFrame,
    entry: CatalogEntry,
    changes: pl.DataFrame,
    cfg: IngestConfig,
    now: datetime,
) -> SeriesQuality:
    """Quality figures of one (key, entity) given all its stored rows."""
    q = SeriesQuality(entry.key, frame["entity_id"][0], entry.unit, rows=frame.height)
    q.duplicates = frame.height - frame.select(["ts_start_utc", "issued_at_utc"]).unique().height
    q.first_start, q.last_end = frame["ts_start_utc"].min(), frame["ts_end_utc"].max()
    q.resolutions = {
        int(k): int(v)
        for k, v in frame.group_by("resolution_s").len().sort("resolution_s").iter_rows()
    }
    q.value_min, q.value_max = frame["value"].min(), frame["value"].max()
    q.value_nulls = frame["value"].null_count()
    q.flags = {
        str(k): int(v)
        for k, v in frame.filter(pl.col("quality_flag").is_not_null())
        .group_by("quality_flag")
        .len()
        .iter_rows()
    }
    q.resolution_changes = [
        (r["change_ts_utc"], r["old_resolution_s"], r["new_resolution_s"])
        for r in changes.filter(
            (pl.col("key") == entry.key) & (pl.col("entity_id") == q.entity_id)
        ).iter_rows(named=True)
    ]
    # Coverage is judged on one row per target interval: the newest issue for forecasts.
    per_target = (
        frame.sort("issued_at_utc", nulls_last=False)
        .unique(subset=["ts_start_utc"], keep="last")
        .select("ts_start_utc", "ts_end_utc", "resolution_s")
    )
    if entry.snapshot:
        snaps = frame["issued_at_utc"].drop_nulls().unique().sort()
        q.snapshots = snaps.len()
        if q.snapshots:
            q.snapshot_first, q.snapshot_last = snaps[0], snaps[-1]
            deltas = snaps.diff().drop_nulls().dt.total_seconds()
            if not deltas.is_empty():
                q.snapshot_median_s = float(deltas.median())
            gaps = pl.DataFrame(
                {"start": snaps, "end": snaps.shift(-1)},
                schema={"start": snaps.dtype, "end": snaps.dtype},
            ).drop_nulls()
            gaps = gaps.filter(
                (pl.col("end") - pl.col("start")).dt.total_seconds() > cfg.snapshot_gap_s
            )
            q.snapshot_gap_count = gaps.height
            q.snapshot_gaps = [
                Gap(r["start"], r["end"], 0)
                for r in gaps.head(cfg.max_listed_gaps).iter_rows(named=True)
            ]
    else:
        q.overlaps = _overlaps(per_target)
    listed, count, missing = _gaps(per_target, cfg)
    q.gaps, q.gap_count = listed, count
    q.intervals_present = per_target.height
    q.intervals_expected = per_target.height + missing
    reference_end = q.snapshot_last if entry.snapshot and q.snapshot_last else q.last_end
    horizon = timedelta(seconds=cfg.retired_factor * entry.resolution_s)
    q.possibly_retired = reference_end is not None and now - reference_end > horizon
    return q


def build_report(store: Store, cfg: IngestConfig, *, now: datetime | None = None) -> QualityReport:
    now = now or datetime.now(UTC)
    report = QualityReport(generated_at=now)
    changes = store.resolution_changes()
    for entry in store.catalog:
        frame = store.read(entry.key)
        if frame.is_empty():
            report.empty_keys.append(entry.key)
            continue
        for _, part in frame.group_by("entity_id", maintain_order=True):
            report.series.append(analyse_series(part, entry, changes, cfg, now))
    return report


def _t(moment: datetime | None) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M") if moment else "-"


def render_markdown(report: QualityReport) -> str:
    out = [
        "# Data quality report",
        "",
        f"Generated {_t(report.generated_at)} UTC. Gaps are listed and never filled in raw data.",
        "",
        "| Series | Entity | Covered (UTC) | Present / expected | Gaps | Overlaps | Res. changes "
        "| Nulls | Notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in report.series:
        notes = []
        if s.possibly_retired:
            notes.append("possibly retired")
        if s.snapshot_gap_count:
            notes.append(f"{s.snapshot_gap_count} snapshot gap(s)")
        if s.flags:
            notes.append(", ".join(f"{k}: {v}" for k, v in sorted(s.flags.items())))
        out.append(
            f"| `{s.key}` | {s.entity_id} | {_t(s.first_start)} → {_t(s.last_end)} "
            f"| {s.intervals_present} / {s.intervals_expected} | {s.gap_count} | {s.overlaps} "
            f"| {len(s.resolution_changes)} | {s.value_nulls} | {'; '.join(notes)} |"
        )
    if report.empty_keys:
        out += [
            "",
            "Series in the catalogue with no stored rows: "
            + ", ".join(f"`{k}`" for k in report.empty_keys),
        ]
    for s in report.series:
        out += ["", f"## `{s.key}` ({s.entity_id})", ""]
        out.append(
            f"- Rows: {s.rows}; duplicates: {s.duplicates}; overlapping intervals: {s.overlaps}"
        )
        out.append(
            "- Resolution: " + ", ".join(f"{res} s × {n}" for res, n in s.resolutions.items())
        )
        out.append(
            f"- Values ({s.unit}): min {s.value_min}, max {s.value_max}, null {s.value_nulls}"
        )
        for moment, old, new in s.resolution_changes:
            out.append(f"- Resolution change at {_t(moment)}: {old} s → {new} s")
        if s.possibly_retired:
            out.append(f"- **Possibly retired**: newest data ends {_t(s.last_end)} UTC")
        if s.snapshots:
            median = f"{s.snapshot_median_s / 60:.1f} min" if s.snapshot_median_s else "-"
            out.append(
                f"- Snapshots: {s.snapshots} from {_t(s.snapshot_first)} to {_t(s.snapshot_last)}; "
                f"median cadence {median}"
            )
        if s.snapshot_gaps:
            out.append(f"- Snapshot cadence gaps ({s.snapshot_gap_count}):")
            out += [f"  - {_t(g.start)} → {_t(g.end)}" for g in s.snapshot_gaps]
        if s.gaps:
            out.append(f"- Gaps longer than the threshold ({s.gap_count}):")
            out += [
                f"  - {_t(g.start)} → {_t(g.end)} ({g.missing_intervals} intervals)" for g in s.gaps
            ]
    return "\n".join(out) + "\n"
