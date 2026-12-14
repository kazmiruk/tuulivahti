"""As-of rules: when did a value become available, and what may be used at a cutoff time.

Purpose: make "no information from the future" a property of the code, not of discipline. Two
parts: (1) `issued_at_utc` rules per series (`apply_issue_rule`), (2) the leakage guard
(`table_as_of`) that every training or evaluation table must go through.
Inputs: frames in the canonical schema, catalogue entries (`forecast`, `snapshot`, `not_as_of`,
`issue_rule`), a cutoff time.
Outputs: frames with `issued_at_utc` filled according to the rule, and as-of tables that contain
only forecast rows with `issued_at_utc` <= cutoff, only observations whose interval ended (plus
an optional publication lag) at or before the cutoff, and nothing from `not_as_of` keys.

Observation availability: an interval cannot be known before it ends, so an observation is
treated as available at `ts_end_utc + observation_lag`. The row's `ingested_at_utc` is not used
because backfilled history is ingested long after the fact and would hide valid observations.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", steps 4-5) and
design.md (D4).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import polars as pl

from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import UTC_TS
from tuulivahti.data.store import Store

log = logging.getLogger("tuulivahti.asof")

HELSINKI = ZoneInfo("Europe/Helsinki")
DAY_AHEAD_PUBLICATION = time(12, 0)  # Fingrid publishes the day-ahead wind forecast at noon


class AsOfError(ValueError):
    """An as-of rule was violated or cannot be applied."""


def day_ahead_noon_utc(delivery_day: date) -> datetime:
    """12:00 Europe/Helsinki on the day before `delivery_day`, as an aware UTC datetime."""
    local = datetime.combine(delivery_day - timedelta(days=1), DAY_AHEAD_PUBLICATION, HELSINKI)
    return local.astimezone(UTC)


def apply_issue_rule(
    frame: pl.DataFrame, entry: CatalogEntry, *, fetched_at: datetime
) -> pl.DataFrame:
    """Fill `issued_at_utc` of `frame` as the catalogue entry prescribes.

    `source_issue_time` keeps the issue time the plugin set (and rejects rows without one);
    `fetch_time` stamps every row with `fetched_at` (snapshots of overwritten forecasts);
    `day_ahead_noon_helsinki` stamps each row with 12:00 Helsinki on the day before the Helsinki
    local day of its `ts_start_utc`. Series that are not forecasts keep a null `issued_at_utc`.
    """
    if fetched_at.tzinfo is None:
        raise AsOfError("fetched_at must be timezone-aware")
    if not entry.forecast:
        return frame.with_columns(pl.lit(None, dtype=UTC_TS).alias("issued_at_utc"))
    if entry.issue_rule == "fetch_time":
        return frame.with_columns(
            pl.lit(fetched_at.astimezone(UTC), dtype=UTC_TS).alias("issued_at_utc")
        )
    if entry.issue_rule == "day_ahead_noon_helsinki":
        days = (
            frame.select(
                pl.col("ts_start_utc").dt.convert_time_zone("Europe/Helsinki").dt.date().unique()
            )
            .to_series()
            .to_list()
        )
        mapping = {day: day_ahead_noon_utc(day) for day in days}
        return frame.with_columns(
            pl.col("ts_start_utc")
            .dt.convert_time_zone("Europe/Helsinki")
            .dt.date()
            .replace_strict(mapping, return_dtype=UTC_TS)
            .alias("issued_at_utc")
        )
    if entry.issue_rule == "source_issue_time":
        # The plugin dates every row itself (e.g. the upload time of a weather-model file).
        if frame.height and frame["issued_at_utc"].null_count():
            raise AsOfError(f"series {entry.key!r}: rows must carry the source's issue time")
        return frame
    raise AsOfError(f"series {entry.key!r} is a forecast without an issue rule")


def table_as_of(
    store: Store,
    cutoff: datetime,
    keys: Sequence[str],
    *,
    target_start: datetime | None = None,
    target_end: datetime | None = None,
    observation_lag: timedelta = timedelta(0),
) -> pl.DataFrame:
    """Rows of `keys` that were knowable at `cutoff` (the leakage guard).

    Forecast keys: `issued_at_utc <= cutoff`. Observation keys: `ts_end_utc + observation_lag <=
    cutoff`. Keys flagged `not_as_of` (e.g. reanalysis) are dropped with a warning.
    `target_start`/`target_end` optionally limit the rows by `ts_start_utc` (half-open interval).
    """
    for name, value in (
        ("cutoff", cutoff),
        ("target_start", target_start),
        ("target_end", target_end),
    ):
        if value is not None and value.tzinfo is None:
            raise AsOfError(f"{name} must be timezone-aware")
    catalog: Catalog = store.catalog
    forecast_keys: list[str] = []
    observation_keys: list[str] = []
    for key in keys:
        entry = catalog.get(key)  # raises KeyError for unknown keys
        if entry.not_as_of:
            log.warning("key %s is flagged not_as_of and is excluded from as-of tables", key)
        elif entry.forecast:
            forecast_keys.append(key)
        else:
            observation_keys.append(key)

    sql = """
        SELECT * FROM series
        WHERE (
            (list_contains($forecast_keys, key) AND issued_at_utc <= $cutoff)
            OR (list_contains($observation_keys, key)
                AND ts_end_utc + to_seconds($lag_s) <= $cutoff)
        )
        AND ($target_start IS NULL OR ts_start_utc >= $target_start)
        AND ($target_end IS NULL OR ts_start_utc < $target_end)
        ORDER BY key, entity_id, ts_start_utc, issued_at_utc
    """
    params = {
        "forecast_keys": forecast_keys,
        "observation_keys": observation_keys,
        "cutoff": cutoff,
        "lag_s": int(observation_lag.total_seconds()),
        "target_start": target_start,
        "target_end": target_end,
    }
    with store.connect() as con:
        return pl.from_arrow(con.sql(sql, params=params).to_arrow_table())


def latest_issue_per_target(frame: pl.DataFrame) -> pl.DataFrame:
    """Keep, per target interval, the forecast row with the newest `issued_at_utc`.

    Applied to the output of `table_as_of` this gives "the forecast that was current at the
    cutoff" for every target time.
    """
    return (
        frame.sort("issued_at_utc", nulls_last=False)
        .unique(subset=["key", "entity_id", "ts_start_utc"], keep="last", maintain_order=True)
        .sort(["key", "entity_id", "ts_start_utc"])
    )
