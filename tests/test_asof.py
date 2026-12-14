"""Tests for issued-at rules and the leakage guard (M0 tasks 2.4-2.5).

Names follow the scenarios in openspec/changes/m0-markets-core/specs/asof-store/spec.md.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import polars as pl
import pytest

from conftest import utc
from tuulivahti.data.asof import (
    AsOfError,
    apply_issue_rule,
    day_ahead_noon_utc,
    latest_issue_per_target,
    table_as_of,
)


def test_once_published_forecasts__fingrid_day_ahead_wind_forecast_summer(catalog, make_frame):
    """Helsinki is UTC+3 in July: delivery on a local day D is issued D-1 12:00 = 09:00 UTC."""
    # 20:00-24:00 UTC on 1 July is local 23:00 on 1 July to 03:00 on 2 July (spans local midnight)
    frame = make_frame("wind_fcst_fg_da", start=utc(2026, 7, 1, 20), n=16)
    stamped = apply_issue_rule(frame, catalog.get("wind_fcst_fg_da"), fetched_at=utc(2026, 7, 5))
    issued = {
        start: at
        for start, at in zip(stamped["ts_start_utc"], stamped["issued_at_utc"], strict=True)
    }
    assert issued[utc(2026, 7, 1, 20, 45)] == utc(2026, 6, 30, 9)  # local 23:45 on 1 July
    assert issued[utc(2026, 7, 1, 21, 0)] == utc(2026, 7, 1, 9)  # local 00:00 on 2 July
    assert stamped["issued_at_utc"].n_unique() == 2


def test_once_published_forecasts__winter_time(catalog, make_frame):
    frame = make_frame("wind_fcst_fg_da", start=utc(2026, 12, 2, 10), n=2)
    stamped = apply_issue_rule(frame, catalog.get("wind_fcst_fg_da"), fetched_at=utc(2026, 12, 3))
    assert stamped["issued_at_utc"].unique().to_list() == [utc(2026, 12, 1, 10)]  # 12:00 EET


@pytest.mark.parametrize(
    "delivery_day, expected_utc",
    [
        (date(2026, 3, 29), utc(2026, 3, 28, 10)),  # D-1 noon still winter time (UTC+2)
        (date(2026, 3, 30), utc(2026, 3, 29, 9)),  # D-1 noon after the switch (UTC+3)
        (date(2026, 10, 25), utc(2026, 10, 24, 9)),  # D-1 summer time
        (date(2026, 10, 26), utc(2026, 10, 25, 10)),  # D-1 noon after fall-back (UTC+2)
    ],
)
def test_once_published_forecasts__day_ahead_noon_across_dst(delivery_day, expected_utc):
    assert day_ahead_noon_utc(delivery_day) == expected_utc


def test_once_published_forecasts__issue_time_precedes_every_delivery_interval(catalog, make_frame):
    frame = make_frame("wind_fcst_fg_da", start=utc(2026, 10, 24, 12), n=4 * 96)
    stamped = apply_issue_rule(frame, catalog.get("wind_fcst_fg_da"), fetched_at=utc(2026, 11, 1))
    assert (stamped["issued_at_utc"] < stamped["ts_start_utc"]).all()
    assert (
        stamped["issued_at_utc"].n_unique() == 5
    )  # one publication per local delivery day (24th-28th)


def test_snapshots_of_overwritten_forecasts__fetch_time_rule(catalog, make_frame):
    fetched = utc(2026, 12, 1, 8, 17)
    frame = make_frame("wind_fcst_fg_rt", start=utc(2026, 12, 1, 8, 15), n=288)
    stamped = apply_issue_rule(frame, catalog.get("wind_fcst_fg_rt"), fetched_at=fetched)
    assert stamped["issued_at_utc"].unique().to_list() == [fetched]
    assert stamped.height == 288 == 72 * 4


def test_issued_time_for_forecasts__observations_keep_null_issue_time(catalog, make_frame):
    stamped = apply_issue_rule(
        make_frame(), catalog.get("wind_actual_15m"), fetched_at=utc(2026, 12, 1)
    )
    assert stamped["issued_at_utc"].null_count() == stamped.height


def test_issued_time_for_forecasts__rule_needs_aware_fetch_time(catalog, make_frame):
    with pytest.raises(AsOfError, match="timezone-aware"):
        apply_issue_rule(
            make_frame(), catalog.get("wind_fcst_fg_rt"), fetched_at=datetime(2026, 1, 1)
        )


def _fill_store(store, catalog, make_frame):
    """Observations 08:00-14:00, day-ahead forecast issued D-1 noon, two snapshots, reanalysis."""
    day = utc(2026, 12, 2, 8)
    store.upsert(make_frame("wind_actual_15m", start=day, n=24))  # 08:00-14:00 UTC
    da = apply_issue_rule(
        make_frame("wind_fcst_fg_da", start=day, n=24),
        catalog.get("wind_fcst_fg_da"),
        fetched_at=utc(2026, 12, 2),
    )
    store.upsert(da)
    for minutes, value in ((0, 500.0), (15, 600.0), (30, 700.0)):
        at = utc(2026, 12, 2, 10, minutes)
        rt = apply_issue_rule(
            make_frame("wind_fcst_fg_rt", start=at, n=8, value=value, ingested_at=at),
            catalog.get("wind_fcst_fg_rt"),
            fetched_at=at,
        )
        store.upsert(rt)
    store.upsert(make_frame("era5_wind100", start=day, n=6, step_s=3600, unit="m/s"))


def test_leakage_guard__day_ahead_cutoff(store, catalog, make_frame):
    """Cutoff 12:00 Helsinki on D-1: no forecast issued later, no observation from later."""
    _fill_store(store, catalog, make_frame)
    cutoff = day_ahead_noon_utc(date(2026, 12, 2))  # 2026-12-01 10:00 UTC
    forecast_late = apply_issue_rule(
        make_frame("wind_fcst_fg_da", start=utc(2026, 12, 2, 8), n=4, value=999.0),
        catalog.get("wind_fcst_fg_da"),
        fetched_at=utc(2026, 12, 2),
    ).with_columns(
        pl.lit(cutoff + timedelta(minutes=5), dtype=pl.Datetime("us", "UTC")).alias("issued_at_utc")
    )
    store.upsert(forecast_late)
    store.upsert(make_frame("wind_actual_15m", start=utc(2026, 12, 1, 9, 0), n=8))  # 09:00-11:00
    table = table_as_of(store, cutoff, ["wind_actual_15m", "wind_fcst_fg_da", "wind_fcst_fg_rt"])
    forecasts = table.filter(pl.col("issued_at_utc").is_not_null())
    observations = table.filter(pl.col("issued_at_utc").is_null())
    assert (forecasts["issued_at_utc"] <= cutoff).all()
    assert 999.0 not in forecasts["value"].to_list()
    assert (observations["ts_end_utc"] <= cutoff).all()
    assert observations.height == 4  # 09:00-10:00 only; 10:00-11:00 ends after the cutoff


def test_leakage_guard__snapshots_are_filtered_by_issue_time(store, catalog, make_frame):
    _fill_store(store, catalog, make_frame)
    table = table_as_of(store, utc(2026, 12, 2, 10, 20), ["wind_fcst_fg_rt"])
    assert sorted(table["issued_at_utc"].unique().to_list()) == [
        utc(2026, 12, 2, 10, 0),
        utc(2026, 12, 2, 10, 15),
    ]
    current = latest_issue_per_target(table)
    # the newest snapshot (10:15) wins where it covers a target, the 10:00 one elsewhere
    by_ts = {
        r["ts_start_utc"]: (r["issued_at_utc"], r["value"]) for r in current.iter_rows(named=True)
    }
    assert by_ts[utc(2026, 12, 2, 10, 0)] == (utc(2026, 12, 2, 10, 0), 500.0)
    assert by_ts[utc(2026, 12, 2, 10, 30)] == (utc(2026, 12, 2, 10, 15), 600.0)
    assert by_ts[utc(2026, 12, 2, 11, 45)] == (utc(2026, 12, 2, 10, 15), 600.0)
    assert current["ts_start_utc"].is_unique().all()


def test_leakage_guard__observation_lag_delays_availability(store, catalog, make_frame):
    store.upsert(make_frame("wind_actual_15m", start=utc(2026, 12, 2, 8), n=4))
    cutoff = utc(2026, 12, 2, 8, 30)
    assert table_as_of(store, cutoff, ["wind_actual_15m"]).height == 2
    lagged = table_as_of(store, cutoff, ["wind_actual_15m"], observation_lag=timedelta(minutes=15))
    assert lagged.height == 1


def test_leakage_guard__reanalysis_excluded(store, catalog, make_frame, caplog):
    _fill_store(store, catalog, make_frame)
    cutoff = utc(2026, 12, 3)  # later than every row: only the flag can exclude ERA5
    table = table_as_of(store, cutoff, ["era5_wind100", "wind_actual_15m"])
    assert "era5_wind100" not in table["key"].unique().to_list()
    assert "wind_actual_15m" in table["key"].unique().to_list()
    assert any("not_as_of" in r.message for r in caplog.records)


def test_leakage_guard__target_window_and_unknown_key(store, catalog, make_frame):
    _fill_store(store, catalog, make_frame)
    table = table_as_of(
        store,
        utc(2026, 12, 3),
        ["wind_actual_15m"],
        target_start=utc(2026, 12, 2, 9),
        target_end=utc(2026, 12, 2, 10),
    )
    assert table.height == 4
    with pytest.raises(KeyError, match="unknown series key"):
        table_as_of(store, utc(2026, 12, 3), ["nope"])


def test_leakage_guard__cutoff_must_be_timezone_aware(store):
    with pytest.raises(AsOfError, match="timezone-aware"):
        table_as_of(store, datetime(2026, 12, 1), ["wind_actual_15m"])


def test_leakage_guard__empty_store_gives_empty_table(store):
    table = table_as_of(store, utc(2026, 12, 1), ["wind_actual_15m", "wind_fcst_fg_rt"])
    assert table.is_empty() and "ts_start_utc" in table.columns
