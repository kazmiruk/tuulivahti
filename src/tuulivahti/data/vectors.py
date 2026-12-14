"""Store of atmospheric motion vectors at native resolution, one parquet file per product slot.

Purpose: keep every decoded vector (position, pressure, wind components, quality) with the time its
product became available, so that coverage statistics, departures from the weather model and the
nowcast can be computed later without fetching 24 MB products again, and so that replays can
include only vectors available at a cutoff (`issued_by`).
Inputs: frames in `VECTOR_SCHEMA` written by the eumetsat plugin.
Outputs: `<root>/YYYY-MM/YYYYMMDDTHHMM.parquet` files and frames read back from them.
A file is replaced atomically, so an interrupted backfill leaves either the whole slot or nothing
and a re-run never creates duplicates (the slot is the identity).
Explained in: openspec/changes/m6-demo-prototype/design.md (D10) and
specs/satellite-winds/spec.md ("AMV ingestion").
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

UTC_TS = pl.Datetime("us", "UTC")

VECTOR_SCHEMA: dict[str, pl.DataType] = {
    "slot_utc": UTC_TS,  # nominal time of the product (centre of its sensing period)
    "ingested_utc": UTC_TS,  # time the product became available (`issued_at_utc` of the vectors)
    "product_id": pl.String(),
    "channel": pl.Int16(),
    "lat": pl.Float32(),
    "lon": pl.Float32(),
    "pressure_hpa": pl.Float32(),
    "speed": pl.Float32(),  # m/s
    "direction": pl.Float32(),  # degrees, direction the wind blows from
    "u": pl.Float32(),  # m/s, towards east
    "v": pl.Float32(),  # m/s, towards north
    "qi1": pl.Float32(),  # percent
    "qi2": pl.Float32(),  # percent
}


class VectorStoreError(ValueError):
    """A vector frame does not fit the schema."""


class VectorStore:
    """Parquet files of vectors, one per slot."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path_for(self, slot: datetime) -> Path:
        slot = _aware(slot)
        return self.root / f"{slot:%Y-%m}" / f"{slot:%Y%m%dT%H%M}.parquet"

    def has(self, slot: datetime) -> bool:
        return self.path_for(slot).is_file()

    def write(self, slot: datetime, frame: pl.DataFrame) -> Path:
        """Store the vectors of one slot (an empty frame marks a product without vectors)."""
        missing = set(VECTOR_SCHEMA) - set(frame.columns)
        extra = set(frame.columns) - set(VECTOR_SCHEMA)
        if missing or extra:
            raise VectorStoreError(
                f"columns differ: missing {sorted(missing)}, extra {sorted(extra)}"
            )
        frame = frame.select(
            [pl.col(name).cast(dtype) for name, dtype in VECTOR_SCHEMA.items()]
        ).sort("lat", "lon", "pressure_hpa")
        target = self.path_for(slot)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + f".tmp{os.getpid()}")
        frame.write_parquet(tmp, compression="zstd")
        os.replace(tmp, target)
        return target

    def read_slot(self, slot: datetime, columns: list[str] | None = None) -> pl.DataFrame:
        return pl.read_parquet(self.path_for(slot), columns=columns)

    def read(
        self,
        start: datetime,
        end: datetime,
        *,
        issued_by: datetime | None = None,
        columns: list[str] | None = None,
    ) -> pl.DataFrame:
        """Vectors of slots in `[start, end)`; with `issued_by`, only products available by then."""
        start, end = _aware(start), _aware(end)
        files = sorted(self.root.glob("*/*.parquet")) if self.root.is_dir() else []
        selected = [path for path in files if start <= _slot_of(path) < end]
        if not selected:
            empty = pl.DataFrame(schema=VECTOR_SCHEMA)
            return empty.select(columns) if columns else empty
        wanted = None if columns is None else list(dict.fromkeys([*columns, "ingested_utc"]))
        frame = pl.concat([pl.read_parquet(path, columns=wanted) for path in selected])
        if issued_by is not None:
            frame = frame.filter(pl.col("ingested_utc") <= _aware(issued_by))
        return frame.select(columns) if columns else frame


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("naive datetime: use timezone-aware UTC datetimes")
    return value.astimezone(UTC)


def _slot_of(path: Path) -> datetime:
    return datetime.strptime(path.stem, "%Y%m%dT%H%M").replace(tzinfo=UTC)
