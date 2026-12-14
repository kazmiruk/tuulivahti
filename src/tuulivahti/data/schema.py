"""Canonical long-format schema for every time series in the store.

Purpose: one table shape for all sources, so storage, quality, settlement and benchmark code never
contain source-specific logic. Observations and forecasts, hourly and 15-minute data, Fingrid and
ENTSO-E all share these columns.
Inputs: a polars frame produced by a source plugin (any column order, times timezone-aware).
Outputs: the same rows cast to the exact canonical schema (`normalize_frame`), or a `SchemaError`
that names the problem. Naive datetimes are rejected on purpose: they are bugs (AGENTS.md).
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 3) and
docs/architecture.md (Storage).
"""

from __future__ import annotations

from datetime import datetime

import polars as pl

UTC_TS = pl.Datetime("us", "UTC")

#: Canonical columns in storage order. `issued_at_utc` is null for observations.
SERIES_SCHEMA: dict[str, pl.DataType] = {
    "key": pl.String(),
    "entity_id": pl.String(),
    "ts_start_utc": UTC_TS,
    "ts_end_utc": UTC_TS,
    "value": pl.Float64(),
    "unit": pl.String(),
    "resolution_s": pl.Int32(),
    "issued_at_utc": UTC_TS,
    "source": pl.String(),
    "source_id": pl.String(),
    "quality_flag": pl.String(),
    "ingested_at_utc": UTC_TS,
}

#: Identity of a row: re-fetching the same period must not create a second row for it.
ROW_ID = ["key", "entity_id", "ts_start_utc", "issued_at_utc"]

REQUIRED_NOT_NULL = [
    "key",
    "entity_id",
    "ts_start_utc",
    "ts_end_utc",
    "unit",
    "resolution_s",
    "source",
    "source_id",
    "ingested_at_utc",
]

_TIME_COLUMNS = [name for name, dtype in SERIES_SCHEMA.items() if dtype == UTC_TS]


class SchemaError(ValueError):
    """A frame does not fit the canonical schema (missing column, naive datetime, bad type)."""


def empty_frame() -> pl.DataFrame:
    return pl.DataFrame(schema=SERIES_SCHEMA)


def normalize_frame(frame: pl.DataFrame, *, ingested_at: datetime | None = None) -> pl.DataFrame:
    """Cast `frame` to the canonical schema and column order.

    Missing nullable columns (`issued_at_utc`, `quality_flag`) become null; a missing
    `ingested_at_utc` is filled from `ingested_at` when given. Datetime columns must be
    timezone-aware; they are converted to UTC with microsecond precision.
    """
    if ingested_at is not None and ingested_at.tzinfo is None:
        raise SchemaError("ingested_at must be timezone-aware (UTC)")
    columns = set(frame.columns)
    extra = columns - set(SERIES_SCHEMA)
    if extra:
        raise SchemaError(f"unexpected column(s): {sorted(extra)}")

    out = frame
    for name in ("issued_at_utc", "quality_flag"):
        if name not in columns:
            out = out.with_columns(pl.lit(None, dtype=SERIES_SCHEMA[name]).alias(name))
    if "ingested_at_utc" not in columns and ingested_at is not None:
        out = out.with_columns(pl.lit(ingested_at, dtype=UTC_TS).alias("ingested_at_utc"))
    missing = [name for name in SERIES_SCHEMA if name not in out.columns]
    if missing:
        raise SchemaError(f"missing column(s): {missing}")

    for name in _TIME_COLUMNS:
        dtype = out.schema[name]
        if dtype == pl.Null:
            out = out.with_columns(pl.col(name).cast(UTC_TS))
        elif isinstance(dtype, pl.Datetime):
            if dtype.time_zone is None:
                raise SchemaError(f"column {name} holds naive datetimes; use timezone-aware UTC")
            out = out.with_columns(pl.col(name).dt.convert_time_zone("UTC").dt.cast_time_unit("us"))
        else:
            raise SchemaError(f"column {name} must be a datetime, got {dtype}")
    try:
        return out.select([pl.col(n).cast(t) for n, t in SERIES_SCHEMA.items()])
    except pl.exceptions.PolarsError as exc:
        raise SchemaError(f"cannot cast frame to the canonical schema: {exc}") from exc
