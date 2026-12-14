"""Recorded-HTTP tests for the Fingrid plugin: DST days and resolution switches (M0 task 3.4).

The fixtures in tests/fixtures/fingrid/ are real responses (CC BY 4.0, see the README there),
replayed through respx; no network is used. Spec: data-ingestion ("Time handling", "Native
resolution").
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import polars as pl
import pytest
import respx

from conftest import FakeClock
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.sources.fingrid import FingridClient, FingridPlugin, fingrid_limiter

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "fingrid"
BASE = "https://data.fingrid.fi/api"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def replay(tmp_path: Path, name: str, key: str):
    """Return (plugin, store, window start, window end) with the recorded response mocked."""
    recorded = load(name)
    request = recorded["request"]
    rows = recorded["data"]
    body = {"data": rows, "pagination": {"total": len(rows), "lastPage": 1, "currentPage": 1}}
    respx.get(f"{BASE}/datasets/{request['dataset']}/data").mock(
        return_value=httpx.Response(200, json=body)
    )
    clock = FakeClock()
    limiter = fingrid_limiter(tmp_path / "state", clock=clock.time, sleep=clock.sleep)
    catalog = load_catalog(ROOT / "config" / "catalog.yaml")
    fetched_at = datetime.fromisoformat("2026-12-02T12:00:00+00:00")
    plugin = FingridPlugin(
        catalog,
        FingridClient("TEST-KEY-123456", limiter, sleep=clock.sleep),
        clock=lambda: fetched_at,
    )
    store = Store(tmp_path / "data", catalog)
    start = datetime.fromisoformat(request["startTime"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(request["endTime"].replace("Z", "+00:00"))
    return plugin, store, start, end


def local_day_counts(store: Store, key: str) -> dict[date, int]:
    with store.connect() as con:
        rows = con.execute(
            "SELECT CAST(timezone('Europe/Helsinki', ts_start_utc) AS DATE), count(*) "
            "FROM series WHERE key = ? GROUP BY 1 ORDER BY 1",
            [key],
        ).fetchall()
    return dict(rows)


def assert_gapless(frame: pl.DataFrame, step: timedelta) -> None:
    ordered = frame.sort("ts_start_utc")["ts_start_utc"]
    assert ordered.is_unique().all()
    assert ordered.diff().drop_nulls().unique().to_list() == [step]


@respx.mock
def test_time_handling__dst_day_in_spring_has_92_quarter_hours(tmp_path):
    plugin, store, start, end = replay(tmp_path, "wind_75_dst_spring_2026-03-29", "wind_actual_15m")
    frame = plugin.fetch("wind_actual_15m", start, end)
    result = store.upsert(frame)
    assert result.rejected_total == 0
    assert local_day_counts(store, "wind_actual_15m") == {date(2026, 3, 29): 92}
    assert_gapless(store.read("wind_actual_15m"), timedelta(minutes=15))


@respx.mock
def test_time_handling__dst_day_in_autumn_has_100_quarter_hours(tmp_path):
    plugin, store, start, end = replay(tmp_path, "wind_75_dst_autumn_2026-10-25", "wind_actual_15m")
    store.upsert(plugin.fetch("wind_actual_15m", start, end))
    assert local_day_counts(store, "wind_actual_15m") == {date(2026, 10, 25): 100}
    assert_gapless(store.read("wind_actual_15m"), timedelta(minutes=15))


@respx.mock
@pytest.mark.parametrize("name", ["wind_75_dst_spring_2026-03-29", "wind_75_dst_autumn_2026-10-25"])
def test_idempotent_ingestion__repeated_update_of_a_recorded_day(tmp_path, name):
    plugin, store, start, end = replay(tmp_path, name, "wind_actual_15m")
    store.upsert(plugin.fetch("wind_actual_15m", start, end))
    count = store.row_count()
    again = store.upsert(plugin.fetch("wind_actual_15m", start, end))
    assert again.inserted == 0 and store.row_count() == count


@respx.mock
def test_native_resolution__wind_production_hourly_to_15_minute_switch(tmp_path):
    plugin, store, start, end = replay(
        tmp_path, "wind_75_resolution_switch_2023-06", "wind_actual_15m"
    )
    frame = plugin.fetch("wind_actual_15m", start, end)
    result = store.upsert(frame)
    assert result.rejected_total == 0 and result.resolution_changes == 1
    stored = store.read("wind_actual_15m")
    assert sorted(stored["resolution_s"].unique().to_list()) == [900, 3600]
    first_quarter = stored.filter(pl.col("resolution_s") == 900)["ts_start_utc"].min()
    change = store.resolution_changes().row(0, named=True)
    assert (change["old_resolution_s"], change["new_resolution_s"]) == (3600, 900)
    assert change["change_ts_utc"] == first_quarter
    # both parts are kept as delivered: no resampling in the raw store
    assert stored.height == frame.height


@respx.mock
def test_native_resolution__imbalance_price_hourly_to_15_minute_switch(tmp_path):
    plugin, store, start, end = replay(
        tmp_path, "imbalance_319_resolution_switch_2025-03", "imbalance_price"
    )
    store.upsert(plugin.fetch("imbalance_price", start, end))
    changes = store.resolution_changes()
    assert changes.height == 1
    row = changes.row(0, named=True)
    assert row["key"] == "imbalance_price" and (
        row["old_resolution_s"],
        row["new_resolution_s"],
    ) == (3600, 900)
    # the first 15-minute value is 2025-03-19 01:00 Helsinki time (23:00 UTC on the 18th)
    assert row["change_ts_utc"].astimezone(ZoneInfo("Europe/Helsinki")).date() == date(2025, 3, 19)


def test_no_redistribution__fixtures_hold_only_rows_and_request_parameters():
    """Recorded fixtures must never carry headers, URLs with keys, or extra fields."""
    names = sorted(p.stem for p in FIXTURES.glob("*.json"))
    assert len(names) >= 4
    for name in names:
        recorded = load(name)
        assert set(recorded) == {"recorded_at_utc", "why", "request", "data"}
        assert set(recorded["request"]) == {"dataset", "startTime", "endTime"}
        assert all(
            set(row) == {"datasetId", "startTime", "endTime", "value"} for row in recorded["data"]
        )
        assert len(recorded["data"]) <= 200  # tiny samples only


@respx.mock
def test_native_resolution__instantaneous_samples_are_kept_and_flagged(tmp_path):
    """Dataset 181 delivered point samples (endTime == startTime) before mid-April 2024."""
    plugin, store, start, end = replay(
        tmp_path, "wind_181_point_samples_2024-04-16", "wind_actual_3m"
    )
    recorded = load("wind_181_point_samples_2024-04-16")["data"]
    points = [r for r in recorded if r["startTime"] == r["endTime"]]
    assert points and len(points) < len(recorded)  # the fixture mixes both kinds of row
    result = store.upsert(plugin.fetch("wind_actual_3m", start, end))
    assert result.rejected_total == 0 and result.inserted == len(recorded)
    stored = store.read("wind_actual_3m")
    flagged = stored.filter(pl.col("quality_flag") == "point_sample")
    assert flagged.height == len(points)
    # a point sample is the left-labelled interval of the catalogue resolution (3 minutes)
    assert (flagged["ts_end_utc"] - flagged["ts_start_utc"]).unique().to_list() == [
        timedelta(minutes=3)
    ]
    assert flagged["resolution_s"].unique().to_list() == [180]
    # proper intervals are untouched and carry no flag
    assert stored.filter(pl.col("quality_flag").is_null()).height == len(recorded) - len(points)
