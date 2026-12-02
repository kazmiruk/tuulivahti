"""Parquet store for time series: canonical rows, idempotent upsert, resolution-change log.

Purpose: keep every value exactly as delivered, together with the time it became available, in
one place that DuckDB can query without any source-specific code.
Inputs: frames in the canonical schema (see `schema.py`) and the validated `Catalog`.
Outputs: Parquet files `<data_dir>/raw/series/key=<key>/month=<YYYY-MM>/part.parquet`
(partitioned by key and by the UTC month of `ts_start_utc`), the table
`<data_dir>/raw/resolution_changes.parquet`, and a DuckDB connection (`Store.connect`) exposing the
views `series` and `resolution_changes`.

Concurrent writers (`vahti update` during a backfill) are serialised by an exclusive file lock
(`raw/.store.lock`); readers never see a half-written file because files are replaced atomically.

A change of resolution is a run of at least `MIN_RUN_ROWS` consecutive intervals at a new length.

Rules enforced on write: a row is identified by `(key, entity_id, ts_start_utc, issued_at_utc)` and
the row with the newest `ingested_at_utc` wins; forecast keys must carry `issued_at_utc` and other
keys must not; an interval must be positive and equal `resolution_s`. Rejected rows are counted,
logged per key and never written. Earlier snapshots are never modified because a new snapshot has
a new `issued_at_utc` and therefore a new row identity.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", steps 3-4) and
design.md (D1-D4).
"""

from __future__ import annotations

import fcntl
import logging
import os
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import polars as pl

from tuulivahti.data.catalog import Catalog
from tuulivahti.data.schema import (
    REQUIRED_NOT_NULL,
    ROW_ID,
    SERIES_SCHEMA,
    UTC_TS,
    SchemaError,
    empty_frame,
    normalize_frame,
)

log = logging.getLogger("tuulivahti.store")

RESOLUTION_CHANGES_SCHEMA: dict[str, pl.DataType] = {
    "key": pl.String(),
    "entity_id": pl.String(),
    "change_ts_utc": UTC_TS,
    "old_resolution_s": pl.Int32(),
    "new_resolution_s": pl.Int32(),
    "detected_at_utc": UTC_TS,
}
#: Runs of fewer rows than this are noise, not a change of resolution.
MIN_RUN_ROWS = 3
_CHANGE_ID = ["key", "entity_id", "change_ts_utc", "old_resolution_s", "new_resolution_s"]


class StoreError(ValueError):
    """The frame cannot be stored at all (for example it contains an uncatalogued key)."""


@dataclass
class UpsertResult:
    """What one `Store.upsert` call did."""

    rows_in: int = 0
    inserted: int = 0
    replaced: int = 0
    rejected: Counter[tuple[str, str]] = field(default_factory=Counter)  # (key, reason) -> rows
    resolution_changes: int = 0

    @property
    def rejected_total(self) -> int:
        return sum(self.rejected.values())


class Store:
    """Parquet store rooted at `data_dir`; rows are validated against the catalogue."""

    def __init__(self, data_dir: Path, catalog: Catalog) -> None:
        self.data_dir = Path(data_dir)
        self.catalog = catalog
        self.series_dir = self.data_dir / "raw" / "series"
        self.changes_path = self.data_dir / "raw" / "resolution_changes.parquet"
        self.lock_path = self.data_dir / "raw" / ".store.lock"

    @contextmanager
    def _write_lock(self) -> Iterator[None]:
        """Exclusive cross-process lock: `update` and `backfill` may run at the same time."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    # ------------------------------------------------------------------ validation

    def validate(self, frame: pl.DataFrame) -> tuple[pl.DataFrame, Counter[tuple[str, str]]]:
        """Split a normalised frame into storable rows and rejection counts per (key, reason)."""
        unknown = sorted(set(frame["key"].unique().to_list()) - set(self.catalog.keys))
        if unknown:
            raise StoreError(f"unknown series key(s) {unknown}; add them to config/catalog.yaml")
        forecast_keys = [e.key for e in self.catalog if e.forecast]
        reasons = {
            "missing_value_in_required_column": pl.any_horizontal(
                [pl.col(c).is_null() for c in REQUIRED_NOT_NULL]
            ),
            "missing_issued_at": pl.col("key").is_in(forecast_keys)
            & pl.col("issued_at_utc").is_null(),
            "unexpected_issued_at": ~pl.col("key").is_in(forecast_keys)
            & pl.col("issued_at_utc").is_not_null(),
            "interval_mismatch": (pl.col("ts_end_utc") <= pl.col("ts_start_utc"))
            | (
                (pl.col("ts_end_utc") - pl.col("ts_start_utc")).dt.total_seconds()
                != pl.col("resolution_s")
            ),
            "source_mismatch": pl.col("source")
            != pl.col("key").replace_strict(
                {e.key: e.source for e in self.catalog}, default=None, return_dtype=pl.String
            ),
        }
        # The first failing rule names the rejection; a row is counted once.
        reason = pl.lit(None, dtype=pl.String)
        for name, condition in reversed(list(reasons.items())):
            reason = pl.when(condition.fill_null(True)).then(pl.lit(name)).otherwise(reason)
        tagged = frame.with_columns(reason.alias("_reject"))
        bad = tagged.filter(pl.col("_reject").is_not_null())
        counts: Counter[tuple[str, str]] = Counter()
        for (key, why), group in bad.group_by(["key", "_reject"]):
            counts[(key, why)] = group.height
        return tagged.filter(pl.col("_reject").is_null()).drop("_reject"), counts

    # ------------------------------------------------------------------ writing

    def _partition_path(self, key: str, month: str) -> Path:
        return self.series_dir / f"key={key}" / f"month={month}" / "part.parquet"

    def upsert(self, frame: pl.DataFrame, *, ingested_at: datetime | None = None) -> UpsertResult:
        """Validate and merge `frame` into the store; idempotent for repeated input."""
        try:
            rows = normalize_frame(frame, ingested_at=ingested_at or datetime.now(UTC))
        except SchemaError as exc:
            raise StoreError(str(exc)) from exc
        result = UpsertResult(rows_in=rows.height)
        if rows.is_empty():
            return result
        rows, result.rejected = self.validate(rows)
        for (key, reason), count in sorted(result.rejected.items()):
            log.error("rejected rows key=%s reason=%s rows=%d", key, reason, count)
        if rows.is_empty():
            return result

        rows = rows.with_columns(pl.col("ts_start_utc").dt.strftime("%Y-%m").alias("_month"))
        touched: set[str] = set()
        with self._write_lock():
            for (key, month), part in rows.partition_by(["key", "_month"], as_dict=True).items():
                inserted, replaced = self._merge_partition(key, month, part.drop("_month"))
                result.inserted += inserted
                result.replaced += replaced
                touched.add(key)
            for key in sorted(touched):
                result.resolution_changes += self._update_resolution_changes(key)
        log.info(
            "upsert rows_in=%d inserted=%d replaced=%d rejected=%d",
            result.rows_in,
            result.inserted,
            result.replaced,
            result.rejected_total,
        )
        return result

    def _merge_partition(self, key: str, month: str, new: pl.DataFrame) -> tuple[int, int]:
        path = self._partition_path(key, month)
        existing = normalize_frame(pl.read_parquet(path)) if path.exists() else empty_frame()
        # Stable sort: for equal ingested_at the newer input row (later in the concat) wins.
        combined = pl.concat([existing, new]).sort("ingested_at_utc", maintain_order=True)
        merged = combined.unique(subset=ROW_ID, keep="last", maintain_order=True)
        merged = merged.sort(["entity_id", "ts_start_utc", "issued_at_utc"], nulls_last=False)
        new_ids = new.select(ROW_ID).unique()
        already = new_ids.join(existing.select(ROW_ID), on=ROW_ID, how="semi", nulls_equal=True)
        replaced, inserted = already.height, new_ids.height - already.height
        if merged.equals(existing):
            return 0, replaced
        _atomic_write(merged, path)
        return inserted, replaced

    # ------------------------------------------------------------------ resolution changes

    def _update_resolution_changes(self, key: str) -> int:
        """Recompute the resolution changes of `key`; return how many are new."""
        pattern = self.series_dir / f"key={key}" / "month=*" / "part.parquet"
        per_start = (
            pl.scan_parquet(pattern)
            .group_by(["entity_id", "ts_start_utc"])
            .agg(pl.col("resolution_s").min())
            .sort(["entity_id", "ts_start_utc"])
            .collect()
        )
        now = datetime.now(UTC)
        # Collapse the series into runs of equal resolution and ignore runs shorter than
        # MIN_RUN_ROWS: interleaved or glitchy rows must not produce a flood of "changes".
        runs = (
            per_start.with_columns(
                (pl.col("resolution_s") != pl.col("resolution_s").shift(1))
                .fill_null(True)
                .over("entity_id")
                .alias("_new_run")
            )
            .with_columns(pl.col("_new_run").cum_sum().over("entity_id").alias("_run"))
            .group_by(["entity_id", "_run"], maintain_order=True)
            .agg(
                pl.col("ts_start_utc").first().alias("change_ts_utc"),
                pl.col("resolution_s").first().alias("new_resolution_s"),
                pl.len().alias("_rows"),
            )
            .filter(pl.col("_rows") >= MIN_RUN_ROWS)
        )
        found = (
            runs.with_columns(
                pl.col("new_resolution_s").shift(1).over("entity_id").alias("old_resolution_s")
            )
            .filter(
                pl.col("old_resolution_s").is_not_null()
                & (pl.col("old_resolution_s") != pl.col("new_resolution_s"))
            )
            .select(
                pl.lit(key).alias("key"),
                "entity_id",
                "change_ts_utc",
                pl.col("old_resolution_s").cast(pl.Int32),
                pl.col("new_resolution_s").cast(pl.Int32),
                pl.lit(now, dtype=UTC_TS).alias("detected_at_utc"),
            )
        )
        table = self.resolution_changes()
        others = table.filter(pl.col("key") != key)
        before = table.filter(pl.col("key") == key)
        # Keep the original detection time of changes that are already known.
        known = before.select([*_CHANGE_ID, "detected_at_utc"])
        found = found.drop("detected_at_utc").join(known, on=_CHANGE_ID, how="left")
        found = found.with_columns(pl.col("detected_at_utc").fill_null(now)).select(
            list(RESOLUTION_CHANGES_SCHEMA)
        )
        fresh = found.join(before.select(_CHANGE_ID), on=_CHANGE_ID, how="anti")
        updated = pl.concat([others, found]).sort(["key", "entity_id", "change_ts_utc"])
        if not updated.equals(table):
            _atomic_write(updated, self.changes_path)
        for row in fresh.iter_rows(named=True):
            log.warning(
                "resolution change key=%s entity=%s at=%s %ds -> %ds",
                key,
                row["entity_id"],
                row["change_ts_utc"].isoformat(),
                row["old_resolution_s"],
                row["new_resolution_s"],
            )
        return fresh.height

    def drop_key(self, key: str) -> int:
        """Delete every stored row of `key` and its resolution changes; return rows removed.

        A maintenance tool for reprocessing (for example after narrowing a series' backfill
        start). Other keys are untouched.
        """
        with self._write_lock():
            removed = self.row_count(key)
            directory = self.series_dir / f"key={key}"
            for path in sorted(directory.glob("month=*/part.parquet")):
                path.unlink()
                path.parent.rmdir()
            if directory.is_dir():
                directory.rmdir()
            table = self.resolution_changes()
            kept = table.filter(pl.col("key") != key)
            if kept.height != table.height:
                _atomic_write(kept, self.changes_path)
            return removed

    def resolution_changes(self) -> pl.DataFrame:
        if not self.changes_path.exists():
            return pl.DataFrame(schema=RESOLUTION_CHANGES_SCHEMA)
        return pl.read_parquet(self.changes_path).select(
            [pl.col(n).cast(t) for n, t in RESOLUTION_CHANGES_SCHEMA.items()]
        )

    # ------------------------------------------------------------------ reading

    def files(self) -> list[Path]:
        return sorted(self.series_dir.glob("key=*/month=*/part.parquet"))

    def connect(self) -> duckdb.DuckDBPyConnection:
        """In-memory DuckDB connection with views `series` and `resolution_changes` (UTC)."""
        con = duckdb.connect(":memory:")
        con.execute("SET TimeZone = 'UTC'")
        if self.files():
            pattern = str(self.series_dir / "key=*" / "month=*" / "part.parquet").replace("'", "''")
            con.execute(
                f"CREATE VIEW series AS SELECT * FROM read_parquet('{pattern}', "
                "hive_partitioning = false, union_by_name = true)"
            )
        else:
            con.register("_empty_series", empty_frame().to_arrow())
            con.execute("CREATE VIEW series AS SELECT * FROM _empty_series")
        con.register("_changes", self.resolution_changes().to_arrow())
        con.execute("CREATE VIEW resolution_changes AS SELECT * FROM _changes")
        return con

    def read(self, key: str) -> pl.DataFrame:
        """All stored rows of one key (mainly for tests and small queries)."""
        paths = sorted((self.series_dir / f"key={key}").glob("month=*/part.parquet"))
        if not paths:
            return empty_frame()
        return pl.concat([pl.read_parquet(p) for p in paths]).select(list(SERIES_SCHEMA))

    def latest_ts_start(self, key: str) -> datetime | None:
        """Newest `ts_start_utc` stored for `key`, or None when nothing is stored."""
        paths = sorted((self.series_dir / f"key={key}").glob("month=*/part.parquet"))
        if not paths:
            return None
        latest = pl.scan_parquet(paths[-1]).select(pl.col("ts_start_utc").max()).collect().item()
        return latest

    def row_count(self, key: str | None = None) -> int:
        pattern = f"key={key}" if key else "key=*"
        total = 0
        for path in sorted(self.series_dir.glob(f"{pattern}/month=*/part.parquet")):
            total += pl.scan_parquet(path).select(pl.len()).collect().item()
        return total


def _atomic_write(frame: pl.DataFrame, path: Path) -> None:
    """Write via a temporary file and rename, so readers never see a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    try:
        frame.write_parquet(tmp, compression="zstd")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
