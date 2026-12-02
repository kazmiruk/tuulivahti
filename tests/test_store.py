"""Tests for the canonical store (M0 tasks 2.1-2.3).

Names follow the spec requirement and scenario they cover:
openspec/changes/m0-markets-core/specs/asof-store/spec.md and data-ingestion/spec.md.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from conftest import T0, utc
from tuulivahti.data.schema import SERIES_SCHEMA, SchemaError, normalize_frame
from tuulivahti.data.store import Store, StoreError


def test_canonical_series_schema__columns_types_and_partitions(store, make_frame):
    store.upsert(make_frame("wind_actual_15m", n=3))
    expected = store.series_dir / "key=wind_actual_15m" / "month=2026-12" / "part.parquet"
    assert [p for p in store.files()] == [expected]
    stored = store.read("wind_actual_15m")
    assert stored.schema == pl.Schema(SERIES_SCHEMA)
    assert stored.columns == list(SERIES_SCHEMA)


def test_canonical_series_schema__partitions_by_key_and_utc_month(store, make_frame):
    store.upsert(make_frame(start=utc(2026, 11, 30, 23, 30), n=4))  # crosses the month boundary
    store.upsert(make_frame("da_price_fi", n=2, step_s=3600, unit="EUR/MWh"))
    names = sorted(str(p.relative_to(store.series_dir)) for p in store.files())
    assert names == [
        "key=da_price_fi/month=2026-12/part.parquet",
        "key=wind_actual_15m/month=2026-11/part.parquet",
        "key=wind_actual_15m/month=2026-12/part.parquet",
    ]


def test_canonical_series_schema__query_across_sources(store, make_frame):
    """A DuckDB query joins Fingrid and ENTSO-E series on ts_start_utc without source code."""
    store.upsert(make_frame("wind_actual_15m", n=8, value=lambda i: 1000.0 + i))
    store.upsert(make_frame("da_price_fi", n=2, step_s=3600, value=50.0, unit="EUR/MWh"))
    with store.connect() as con:
        rows = con.execute(
            """
            SELECT w.ts_start_utc, w.value AS mw, p.value AS price
            FROM series w JOIN series p
              ON w.ts_start_utc = p.ts_start_utc
            WHERE w.key = 'wind_actual_15m' AND p.key = 'da_price_fi'
            ORDER BY 1
            """
        ).fetchall()
    assert [(r[1], r[2]) for r in rows] == [(1000.0, 50.0), (1004.0, 50.0)]


def test_canonical_series_schema__empty_store_is_queryable(store):
    with store.connect() as con:
        assert con.execute("SELECT count(*) FROM series").fetchone() == (0,)
        assert con.execute("SELECT count(*) FROM resolution_changes").fetchone() == (0,)


def test_time_handling__naive_datetimes_are_rejected(store, make_frame):
    naive = make_frame().with_columns(pl.col("ts_start_utc").dt.replace_time_zone(None))
    with pytest.raises(StoreError, match="naive"):
        store.upsert(naive)
    with pytest.raises(SchemaError, match="naive"):
        normalize_frame(naive)


def test_time_handling__non_utc_zones_are_converted(store, make_frame):
    helsinki = make_frame().with_columns(
        pl.col("ts_start_utc").dt.convert_time_zone("Europe/Helsinki"),
        pl.col("ts_end_utc").dt.convert_time_zone("Europe/Helsinki"),
    )
    store.upsert(helsinki)
    stored = store.read("wind_actual_15m")
    assert stored["ts_start_utc"].dtype == SERIES_SCHEMA["ts_start_utc"]
    assert stored["ts_start_utc"][0] == T0


def test_time_handling__dst_days_have_92_and_100_quarter_hours(store, make_frame):
    """Helsinki local days on the last Sunday of March/October hold 92/100 quarter-hours."""
    for start in (utc(2026, 3, 27), utc(2026, 10, 23)):  # four UTC days around each switch
        store.upsert(make_frame(start=start, n=4 * 96))
    with store.connect() as con:
        counts = dict(
            con.execute(
                """
                SELECT CAST(timezone('Europe/Helsinki', ts_start_utc) AS DATE) AS day, count(*)
                FROM series GROUP BY 1 ORDER BY 1
                """
            ).fetchall()
        )
    assert counts[date(2026, 3, 29)] == 92
    assert counts[date(2026, 10, 25)] == 100
    assert counts[date(2026, 3, 28)] == 96
    # no gaps or duplicates in the underlying UTC grid: every step inside a window is 15 minutes
    stored = store.read("wind_actual_15m").sort("ts_start_utc")
    assert stored["ts_start_utc"].is_unique().all()
    for window in (
        stored.filter(pl.col("ts_start_utc") < utc(2026, 6, 1)),
        stored.filter(pl.col("ts_start_utc") > utc(2026, 6, 1)),
    ):
        assert window["ts_start_utc"].diff().drop_nulls().unique().to_list() == [
            timedelta(minutes=15)
        ]


def test_issued_time_for_forecasts__missing_issue_time_is_rejected_and_logged(
    store, make_frame, caplog
):
    forecast = make_frame("wind_fcst_fg_rt", n=4)  # issued_at_utc is null
    with caplog.at_level(logging.ERROR, logger="tuulivahti.store"):
        result = store.upsert(forecast)
    assert result.inserted == 0
    assert result.rejected[("wind_fcst_fg_rt", "missing_issued_at")] == 4
    assert store.row_count() == 0
    assert any(
        "key=wind_fcst_fg_rt" in r.message and "missing_issued_at" in r.message
        for r in caplog.records
    )


def test_issued_time_for_forecasts__only_bad_rows_are_rejected(store, make_frame):
    good = make_frame("wind_fcst_fg_rt", n=2, issued_at=T0)
    bad = make_frame("wind_fcst_fg_rt", start=T0 + timedelta(hours=1), n=2)
    result = store.upsert(pl.concat([good, bad]))
    assert (result.inserted, result.rejected_total) == (2, 2)


def test_issued_time_for_forecasts__observations_must_not_carry_one(store, make_frame):
    result = store.upsert(make_frame("wind_actual_15m", issued_at=T0))
    assert result.rejected[("wind_actual_15m", "unexpected_issued_at")] == 4


@pytest.mark.parametrize(
    "mutation, reason",
    [
        ({"resolution_s": 600}, "interval_mismatch"),
        ({"source": "entsoe"}, "source_mismatch"),
        ({"unit": None}, "missing_value_in_required_column"),
    ],
)
def test_canonical_series_schema__invalid_rows_are_rejected_with_a_reason(
    store, make_frame, mutation, reason
):
    ((column, value),) = mutation.items()
    frame = make_frame().with_columns(pl.lit(value, dtype=SERIES_SCHEMA[column]).alias(column))
    result = store.upsert(frame)
    assert result.rejected[("wind_actual_15m", reason)] == 4
    assert store.row_count() == 0


def test_canonical_series_schema__unknown_key_fails_the_whole_frame(store, make_frame):
    frame = make_frame().with_columns(pl.lit("surprise").alias("key"))
    with pytest.raises(StoreError, match="unknown series key"):
        store.upsert(frame)


def test_idempotent_ingestion__repeated_update_keeps_row_count(store, make_frame):
    frame = make_frame(n=96)
    first = store.upsert(frame)
    second = store.upsert(frame)
    assert (first.inserted, first.replaced) == (96, 0)
    assert (second.inserted, second.replaced) == (0, 96)
    assert store.row_count() == 96
    third = store.upsert(frame.with_columns(pl.col("ingested_at_utc") + pl.duration(hours=1)))
    assert third.inserted == 0 and store.row_count() == 96


def test_idempotent_ingestion__newest_ingested_row_wins(store, make_frame):
    store.upsert(make_frame(n=2, value=100.0, ingested_at=T0 + timedelta(hours=1)))
    store.upsert(make_frame(n=2, value=150.0, ingested_at=T0 + timedelta(hours=2)))
    assert store.read("wind_actual_15m")["value"].to_list() == [150.0, 150.0]
    # an older re-delivery must not overwrite newer data
    store.upsert(make_frame(n=2, value=90.0, ingested_at=T0 + timedelta(hours=1, minutes=30)))
    assert store.read("wind_actual_15m")["value"].to_list() == [150.0, 150.0]


def test_idempotent_ingestion__duplicates_inside_one_frame_collapse(store, make_frame):
    frame = make_frame(n=2)
    store.upsert(pl.concat([frame, frame]))
    assert store.row_count() == 2


def test_snapshots_of_overwritten_forecasts__earlier_snapshots_are_never_modified(
    store, make_frame
):
    first = make_frame("wind_fcst_fg_rt", n=288, value=500.0, issued_at=T0, ingested_at=T0)
    later_at = T0 + timedelta(minutes=15)
    second = make_frame(
        "wind_fcst_fg_rt", n=288, value=600.0, issued_at=later_at, ingested_at=later_at
    )
    store.upsert(first)
    store.upsert(second)
    rows = store.read("wind_fcst_fg_rt")
    assert rows.height == 576
    by_issue = rows.group_by("issued_at_utc").agg(pl.col("value").unique().alias("v"), pl.len())
    assert sorted(
        (r["issued_at_utc"], r["v"][0], r["len"]) for r in by_issue.iter_rows(named=True)
    ) == [
        (T0, 500.0, 288),
        (later_at, 600.0, 288),
    ]


def test_native_resolution__hourly_to_15_minute_switch_is_logged_once(store, make_frame, caplog):
    hourly = make_frame("wind_actual_15m", n=3, step_s=3600, start=utc(2026, 11, 1, 0))
    quarter = make_frame("wind_actual_15m", n=4, step_s=900, start=utc(2026, 11, 1, 3))
    with caplog.at_level(logging.WARNING, logger="tuulivahti.store"):
        first = store.upsert(hourly)
        second = store.upsert(quarter)
    assert (first.resolution_changes, second.resolution_changes) == (0, 1)
    changes = store.resolution_changes()
    assert changes.height == 1
    row = changes.row(0, named=True)
    assert (row["key"], row["old_resolution_s"], row["new_resolution_s"]) == (
        "wind_actual_15m",
        3600,
        900,
    )
    assert row["change_ts_utc"] == utc(2026, 11, 1, 3)
    # both parts are kept as delivered
    stored = store.read("wind_actual_15m")
    assert sorted(stored["resolution_s"].unique().to_list()) == [900, 3600]
    assert stored.height == 7
    assert any("resolution change" in r.message for r in caplog.records)


def test_native_resolution__rerun_does_not_duplicate_the_change(store, make_frame):
    hourly = make_frame("wind_actual_15m", n=3, step_s=3600, start=utc(2026, 11, 1, 0))
    quarter = make_frame("wind_actual_15m", n=4, step_s=900, start=utc(2026, 11, 1, 3))
    store.upsert(hourly)
    store.upsert(quarter)
    detected = store.resolution_changes()["detected_at_utc"][0]
    again = store.upsert(quarter)
    assert again.resolution_changes == 0
    changes = store.resolution_changes()
    assert changes.height == 1 and changes["detected_at_utc"][0] == detected


def test_native_resolution__out_of_order_backfill_is_detected(store, make_frame):
    store.upsert(make_frame("wind_actual_15m", n=4, step_s=900, start=utc(2026, 11, 1, 3)))
    store.upsert(make_frame("wind_actual_15m", n=3, step_s=3600, start=utc(2026, 11, 1, 0)))
    assert store.resolution_changes().height == 1


def test_native_resolution__constant_resolution_logs_nothing(store, make_frame):
    store.upsert(make_frame(n=50))
    assert store.resolution_changes().is_empty()


def test_native_resolution__changes_are_kept_per_key(store, make_frame):
    store.upsert(make_frame("wind_actual_15m", n=3, step_s=3600, start=utc(2026, 11, 1, 0)))
    store.upsert(make_frame("wind_actual_15m", n=4, step_s=900, start=utc(2026, 11, 1, 3)))
    store.upsert(make_frame("da_price_fi", n=3, step_s=3600, unit="EUR/MWh"))
    assert store.resolution_changes()["key"].to_list() == ["wind_actual_15m"]


def test_store__survives_a_new_instance(store, make_frame, tmp_path):
    store.upsert(make_frame(n=5))
    again = Store(store.data_dir, store.catalog)
    assert again.row_count("wind_actual_15m") == 5
    assert datetime(2026, 12, 1, tzinfo=UTC) == again.read("wind_actual_15m")["ts_start_utc"][0]


def test_idempotent_ingestion__concurrent_writers_lose_no_rows(store, make_frame):
    """`vahti update` may run during a backfill: parallel upserts into one partition all land."""
    from concurrent.futures import ThreadPoolExecutor

    frames = [make_frame(start=T0 + timedelta(hours=i), n=4, value=float(i)) for i in range(16)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(store.upsert, frames))
    assert sum(r.inserted for r in results) == 64
    assert store.row_count("wind_actual_15m") == 64


def test_native_resolution__interleaved_rows_do_not_flood_the_change_log(store, make_frame):
    """Two measurements interleaved under one key (dataset 181 early 2024) are not 'changes'."""
    quarter = make_frame(n=40, step_s=180, start=utc(2026, 11, 1, 0))
    glitches = make_frame(n=40, step_s=60, start=utc(2026, 11, 1, 0, 1), value=5.0)
    glitches = glitches.filter(pl.int_range(pl.len()) % 3 == 0)  # a 1-minute row every 3 minutes
    store.upsert(pl.concat([quarter, glitches]))
    assert store.resolution_changes().is_empty()


def test_native_resolution__a_real_switch_is_found_despite_noise(store, make_frame):
    hourly = make_frame(n=10, step_s=3600, start=utc(2026, 11, 1, 0))
    noise = make_frame(n=1, step_s=900, start=utc(2026, 11, 1, 5, 30), value=1.0)  # one stray row
    quarter = make_frame(n=20, step_s=900, start=utc(2026, 11, 1, 10))
    store.upsert(pl.concat([hourly, noise, quarter]))
    changes = store.resolution_changes()
    assert changes.height == 1
    assert changes["change_ts_utc"][0] == utc(2026, 11, 1, 10)


def test_store__drop_key_removes_only_that_key(store, make_frame):
    store.upsert(make_frame("wind_actual_15m", n=3, step_s=3600, start=utc(2026, 11, 1, 0)))
    store.upsert(make_frame("wind_actual_15m", n=4, step_s=900, start=utc(2026, 11, 1, 3)))
    store.upsert(make_frame("da_price_fi", n=2, step_s=3600, unit="EUR/MWh"))
    assert store.drop_key("wind_actual_15m") == 7
    assert store.row_count("wind_actual_15m") == 0 and store.row_count("da_price_fi") == 2
    assert store.resolution_changes().is_empty()
    assert store.drop_key("wind_actual_15m") == 0  # idempotent
