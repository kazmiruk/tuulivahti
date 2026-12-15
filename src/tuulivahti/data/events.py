"""Event store: versioned messages (UMM, ENTSO-E unavailability) with ``published_at_utc``.

Purpose: keep every published revision of an outage or market message so cutoff-based tables
never see updates that were not yet public.
Inputs: frames with the canonical event schema below.
Outputs: Parquet under ``<data_dir>/raw/events/key=<key>/month=<YYYY-MM>/part.parquet``.
Row identity: ``(key, message_id, document_version, entity_id)``; re-ingest replaces the same row.
Explained in: openspec/changes/m1-weather-and-fleet/specs/asof-store/spec.md (message versions).
"""

from __future__ import annotations

import fcntl
import logging
import os
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from tuulivahti.data.catalog import Catalog
from tuulivahti.data.schema import UTC_TS

log = logging.getLogger("tuulivahti.events")

EVENT_SCHEMA: dict[str, pl.DataType] = {
    "key": pl.String(),
    "message_id": pl.String(),
    "document_version": pl.Int32(),
    "published_at_utc": UTC_TS,
    "entity_id": pl.String(),
    "ts_start_utc": UTC_TS,
    "ts_end_utc": UTC_TS,
    "value": pl.Float64(),
    "unit": pl.String(),
    "source": pl.String(),
    "source_id": pl.String(),
    "business_type": pl.String(),
    "psr_type": pl.String(),
    "resource_name": pl.String(),
    "ingested_at_utc": UTC_TS,
}

EVENT_ROW_ID = ["key", "message_id", "document_version", "entity_id"]

REQUIRED = (
    "key",
    "message_id",
    "document_version",
    "published_at_utc",
    "entity_id",
    "ts_start_utc",
    "ts_end_utc",
    "value",
    "unit",
    "source",
    "source_id",
    "business_type",
    "ingested_at_utc",
)


class EventStoreError(ValueError):
    """The frame cannot be stored."""


@dataclass
class EventUpsertResult:
    rows_in: int = 0
    inserted: int = 0
    replaced: int = 0
    rejected: Counter[str] = field(default_factory=Counter)

    @property
    def rejected_total(self) -> int:
        return sum(self.rejected.values())


class EventStore:
    def __init__(self, data_dir: Path, catalog: Catalog) -> None:
        self.data_dir = Path(data_dir)
        self.catalog = catalog
        self.events_dir = self.data_dir / "raw" / "events"
        self.lock_path = self.data_dir / "raw" / ".store.lock"

    @contextmanager
    def _write_lock(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def validate(self, frame: pl.DataFrame) -> tuple[pl.DataFrame, Counter[str]]:
        known = set(self.catalog.keys)
        unknown = sorted(set(frame["key"].unique().to_list()) - known)
        if unknown:
            raise EventStoreError(f"unknown event key(s) {unknown}")
        bad = frame.filter(
            pl.any_horizontal([pl.col(c).is_null() for c in REQUIRED if c in frame.columns])
        )
        counts: Counter[str] = Counter()
        if bad.height:
            counts["missing_value_in_required_column"] = bad.height
        good = frame.filter(
            ~pl.any_horizontal([pl.col(c).is_null() for c in REQUIRED if c in frame.columns])
        )
        return good, counts

    def upsert(
        self, frame: pl.DataFrame, *, ingested_at: datetime | None = None
    ) -> EventUpsertResult:
        ingested = ingested_at or datetime.now(UTC)
        if frame.is_empty():
            return EventUpsertResult()
        if "ingested_at_utc" not in frame.columns:
            frame = frame.with_columns(pl.lit(ingested, dtype=UTC_TS).alias("ingested_at_utc"))
        for col, dtype in EVENT_SCHEMA.items():
            if col not in frame.columns and dtype == pl.String():
                frame = frame.with_columns(pl.lit(None, dtype=dtype).alias(col))
        frame = frame.select(list(EVENT_SCHEMA))
        result = EventUpsertResult(rows_in=frame.height)
        frame, rejected = self.validate(frame)
        result.rejected.update(rejected)
        if frame.is_empty():
            return result
        frame = frame.with_columns(pl.col("published_at_utc").dt.strftime("%Y-%m").alias("_month"))
        with self._write_lock():
            for (key, month), part in frame.partition_by(["key", "_month"], as_dict=True).items():
                inserted, replaced = self._merge_partition(key, month, part.drop("_month"))
                result.inserted += inserted
                result.replaced += replaced
        log.info(
            "event upsert rows_in=%d inserted=%d replaced=%d rejected=%d",
            result.rows_in,
            result.inserted,
            result.replaced,
            result.rejected_total,
        )
        return result

    def _partition_path(self, key: str, month: str) -> Path:
        return self.events_dir / f"key={key}" / f"month={month}" / "part.parquet"

    def _merge_partition(self, key: str, month: str, new: pl.DataFrame) -> tuple[int, int]:
        path = self._partition_path(key, month)
        existing = pl.read_parquet(path) if path.is_file() else pl.DataFrame(schema=EVENT_SCHEMA)
        combined = pl.concat([existing, new], how="diagonal_relaxed")
        merged = combined.unique(subset=EVENT_ROW_ID, keep="last", maintain_order=True)
        new_ids = new.select(EVENT_ROW_ID).unique()
        already = new_ids.join(existing.select(EVENT_ROW_ID), on=EVENT_ROW_ID, how="semi")
        inserted = new_ids.height - already.height
        replaced = already.height
        if not merged.equals(existing):
            _atomic_write(merged, path)
        return inserted, replaced

    def latest_published(self, key: str) -> datetime | None:
        paths = sorted((self.events_dir / f"key={key}").glob("month=*/part.parquet"))
        if not paths:
            return None
        latest = (
            pl.scan_parquet(paths)
            .select(pl.col("published_at_utc").max())
            .collect()
            .item()
        )
        return latest


def _atomic_write(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    try:
        frame.write_parquet(tmp, compression="zstd")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
