"""Tests for the Fingrid client and plugin (M0 tasks 3.1-3.3), with mocked HTTP.

No live calls: responses are built in memory with respx. Recorded real responses for DST days
and the resolution switch are covered in tests/test_fingrid_recorded.py.
Spec: openspec/changes/m0-markets-core/specs/data-ingestion/spec.md and asof-store/spec.md.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx

from conftest import FakeClock, fingrid_row, utc
from tuulivahti.sources.base import (
    AuthenticationError,
    BudgetExhausted,
    SnapshotOnly,
    SourceError,
    SourcePlugin,
    SourceUnavailable,
    chunk_windows,
)
from tuulivahti.sources.fingrid import (
    FingridClient,
    FingridPlugin,
    fingrid_limiter,
)

KEY = "TEST-KEY-ABCDEF123456"
BASE = "https://data.fingrid.fi/api"


def make_client(tmp_path: Path, clock: FakeClock, **kwargs) -> FingridClient:
    limiter = fingrid_limiter(tmp_path / "state", clock=clock.time, sleep=clock.sleep)
    return FingridClient(KEY, limiter, sleep=clock.sleep, **kwargs)


def page(rows, *, total=None, last_page=None) -> dict:
    body: dict = {"data": rows}
    if last_page is not None:
        body["pagination"] = {"total": total, "lastPage": last_page, "currentPage": 1}
    return body


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


# ---------------------------------------------------------------- client


@respx.mock
def test_credentials__header_based_key_and_masked_logs(tmp_path, clock, caplog):
    route = respx.get(f"{BASE}/datasets/75/data").mock(
        return_value=httpx.Response(200, json=page([]))
    )
    with caplog.at_level(logging.INFO):
        make_client(tmp_path, clock).dataset_rows("75", utc(2026, 12, 1), utc(2026, 12, 2))
    request = route.calls.last.request
    assert request.headers["x-api-key"] == KEY
    assert KEY not in str(request.url)
    assert KEY not in caplog.text and "****3456" in caplog.text


@respx.mock
def test_fingrid_client__query_parameters(tmp_path, clock):
    route = respx.get(f"{BASE}/datasets/245/data").mock(
        return_value=httpx.Response(200, json=page([]))
    )
    make_client(tmp_path, clock).dataset_rows("245", utc(2026, 12, 1, 10), utc(2026, 12, 4, 10))
    params = dict(route.calls.last.request.url.params)
    assert params == {
        "startTime": "2026-12-01T10:00:00Z",
        "endTime": "2026-12-04T10:00:00Z",
        "format": "json",
        "pageSize": "20000",
        "page": "1",
    }


@respx.mock
def test_fingrid_client__follows_last_page_from_the_first_response(tmp_path, clock):
    rows = [
        fingrid_row(75, utc(2026, 12, 1) + timedelta(minutes=15 * i), 15, float(i))
        for i in range(5)
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        number = int(request.url.params["page"])
        chunk = rows[(number - 1) * 2 : number * 2]
        # only page 1 carries total and lastPage (V1)
        return httpx.Response(
            200, json=page(chunk, total=5, last_page=3) if number == 1 else {"data": chunk}
        )

    route = respx.get(f"{BASE}/datasets/75/data").mock(side_effect=respond)
    got = make_client(tmp_path, clock, page_size=2).dataset_rows(
        "75", utc(2026, 12, 1), utc(2026, 12, 2)
    )
    assert [r["value"] for r in got] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert route.call_count == 3


@respx.mock
def test_rate_limits_and_resilience__transient_error_is_retried_with_backoff(tmp_path, clock):
    route = respx.get(f"{BASE}/datasets/75/data").mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(503),
            httpx.TransportError("boom"),
            httpx.Response(200, json=page([fingrid_row(75, utc(2026, 12, 1), 15, 1.0)])),
        ]
    )
    rows = make_client(tmp_path, clock).dataset_rows("75", utc(2026, 12, 1), utc(2026, 12, 2))
    assert len(rows) == 1 and route.call_count == 4
    # waits between attempts double: 2, 4, 8 s (rate-limiter spacing waits are <= 2 s)
    assert [s for s in clock.sleeps if s >= 4.0] == [4.0, 8.0]


@respx.mock
def test_rate_limits_and_resilience__retry_after_header_is_honoured(tmp_path, clock):
    respx.get(f"{BASE}/datasets/75/data").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "30"}),
            httpx.Response(200, json=page([])),
        ]
    )
    make_client(tmp_path, clock).dataset_rows("75", utc(2026, 12, 1), utc(2026, 12, 2))
    assert 30.0 in clock.sleeps


@respx.mock
def test_rate_limits_and_resilience__key_fails_after_five_attempts(tmp_path, clock):
    route = respx.get(f"{BASE}/datasets/75/data").mock(return_value=httpx.Response(500))
    with pytest.raises(SourceUnavailable, match="5 attempts"):
        make_client(tmp_path, clock).dataset_rows("75", utc(2026, 12, 1), utc(2026, 12, 2))
    assert route.call_count == 5
    assert make_client(tmp_path, clock).limiter.used_last_24h() == 5  # every attempt is counted


@respx.mock
def test_rate_limits_and_resilience__client_errors_are_not_retried(tmp_path, clock):
    respx.get(f"{BASE}/datasets/1/data").mock(return_value=httpx.Response(401))
    respx.get(f"{BASE}/datasets/2/data").mock(
        return_value=httpx.Response(422, text="pageSize too big")
    )
    with pytest.raises(AuthenticationError, match="401"):
        make_client(tmp_path, clock).dataset_rows("1", utc(2026, 12, 1), utc(2026, 12, 2))
    with pytest.raises(SourceError, match="422"):
        make_client(tmp_path, clock).dataset_rows("2", utc(2026, 12, 1), utc(2026, 12, 2))
    assert KEY not in str(AuthenticationError("x"))


@respx.mock
def test_rate_limits_and_resilience__spent_budget_stops_before_any_request(tmp_path, clock):
    route = respx.get(f"{BASE}/datasets/75/data").mock(
        return_value=httpx.Response(200, json=page([]))
    )
    limiter = fingrid_limiter(
        tmp_path / "state", clock=clock.time, sleep=clock.sleep, daily_limit=20
    )
    client = FingridClient(KEY, limiter, sleep=clock.sleep)
    for _ in range(19):
        client.dataset_rows("75", utc(2026, 12, 1), utc(2026, 12, 2))
    with pytest.raises(BudgetExhausted):
        client.dataset_rows("75", utc(2026, 12, 1), utc(2026, 12, 2))
    assert route.call_count == 19


def test_credentials__missing_key_is_reported_without_a_request(tmp_path, clock):
    limiter = fingrid_limiter(tmp_path, clock=clock.time, sleep=clock.sleep)
    with pytest.raises(AuthenticationError, match="FINGRID_API_KEY"):
        FingridClient("  ", limiter)
    with pytest.raises(AuthenticationError):
        FingridClient.from_env({}, tmp_path)


def test_fingrid_client__naive_times_are_rejected(tmp_path, clock):
    from datetime import datetime

    with pytest.raises(ValueError, match="timezone-aware"):
        make_client(tmp_path, clock).dataset_rows("75", datetime(2026, 1, 1), utc(2026, 1, 2))


# ---------------------------------------------------------------- plugin


def make_plugin(catalog, tmp_path, clock, *, now):
    client = make_client(tmp_path, clock)
    return FingridPlugin(catalog, client, clock=lambda: now)


@respx.mock
def test_source_plugins__fetch_observations_in_native_resolution(catalog, tmp_path, clock):
    rows = [
        fingrid_row(75, utc(2026, 12, 1, 0) + timedelta(minutes=15 * i), 15, 1000 + i)
        for i in range(4)
    ]
    respx.get(f"{BASE}/datasets/75/data").mock(
        return_value=httpx.Response(200, json=page(rows[::-1]))
    )
    plugin = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 1, 6))
    frame = plugin.fetch("wind_actual_15m", utc(2026, 12, 1), utc(2026, 12, 1, 1))
    assert frame.height == 4
    assert frame["resolution_s"].unique().to_list() == [900]
    assert frame["issued_at_utc"].null_count() == 4
    assert frame["ingested_at_utc"].unique().to_list() == [utc(2026, 12, 1, 6)]
    assert frame["source_id"].unique().to_list() == ["75"] and frame["source"][0] == "fingrid"
    assert isinstance(plugin, SourcePlugin)


@respx.mock
def test_source_plugins__fetch_keeps_only_the_requested_window(catalog, tmp_path, clock):
    rows = [
        fingrid_row(75, utc(2026, 12, 1) + timedelta(minutes=15 * i), 15, 1.0) for i in range(6)
    ]
    respx.get(f"{BASE}/datasets/75/data").mock(return_value=httpx.Response(200, json=page(rows)))
    plugin = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 2))
    frame = plugin.fetch("wind_actual_15m", utc(2026, 12, 1), utc(2026, 12, 1, 1))
    assert frame["ts_start_utc"].max() == utc(2026, 12, 1, 0, 45)


@respx.mock
def test_once_published_forecasts__fingrid_day_ahead_wind_forecast(catalog, tmp_path, clock):
    rows = [
        fingrid_row(246, utc(2026, 12, 2) + timedelta(minutes=15 * i), 15, 900.0) for i in range(4)
    ]
    respx.get(f"{BASE}/datasets/246/data").mock(return_value=httpx.Response(200, json=page(rows)))
    plugin = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 2, 9))
    frame = plugin.fetch("wind_fcst_fg_da", utc(2026, 12, 2), utc(2026, 12, 3))
    # delivery day 2 Dec (Helsinki, UTC+2): issued 1 Dec 12:00 local = 10:00 UTC
    assert frame["issued_at_utc"].unique().to_list() == [utc(2026, 12, 1, 10)]


@respx.mock
def test_snapshots_of_overwritten_forecasts__fingrid_rolling_wind_forecast(
    catalog, tmp_path, clock
):
    now = utc(2026, 12, 2, 8, 17, 41)
    window_start = utc(2026, 12, 2, 8, 15)
    rows = [
        fingrid_row(245, window_start + timedelta(minutes=15 * i), 15, 500.0 + i)
        for i in range(288)
    ]
    route = respx.get(f"{BASE}/datasets/245/data").mock(
        return_value=httpx.Response(200, json=page(rows[::-1], total=288, last_page=1))
    )
    plugin = make_plugin(catalog, tmp_path, clock, now=now)
    frame = plugin.snapshot("wind_fcst_fg_rt")
    params = dict(route.calls.last.request.url.params)
    assert params["startTime"] == "2026-12-02T08:15:00Z"  # floored to the quarter-hour
    assert params["endTime"] == "2026-12-05T08:15:00Z"  # +72 h from the catalogue horizon
    assert frame.height == 288 == 72 * 4
    assert frame["issued_at_utc"].unique().to_list() == [now]


@respx.mock
def test_snapshots_of_overwritten_forecasts__history_fetch_is_refused(catalog, tmp_path, clock):
    plugin = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 2))
    with pytest.raises(SnapshotOnly, match="snapshot"):
        plugin.fetch("wind_fcst_fg_rt", utc(2026, 11, 1), utc(2026, 11, 2))
    with pytest.raises(SourceError, match="not a snapshot series"):
        plugin.snapshot("wind_actual_15m")


@respx.mock
def test_snapshots_of_overwritten_forecasts__stored_snapshots_accumulate(
    catalog, tmp_path, clock, store
):
    base = utc(2026, 12, 2, 8, 15)
    for fetch_at, value in ((utc(2026, 12, 2, 8, 16), 500.0), (utc(2026, 12, 2, 8, 31), 600.0)):
        start = base if value == 500.0 else base + timedelta(minutes=15)
        rows = [fingrid_row(245, start + timedelta(minutes=15 * i), 15, value) for i in range(288)]
        respx.get(f"{BASE}/datasets/245/data").mock(
            return_value=httpx.Response(200, json=page(rows))
        )
        plugin = make_plugin(catalog, tmp_path, clock, now=fetch_at)
        result = store.upsert(plugin.snapshot("wind_fcst_fg_rt"))
        assert result.inserted == 288 and result.rejected_total == 0
    assert store.row_count("wind_fcst_fg_rt") == 576
    assert store.read("wind_fcst_fg_rt")["issued_at_utc"].n_unique() == 2


@respx.mock
def test_source_plugins__wrong_source_and_unknown_key(catalog, tmp_path, clock):
    plugin = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 2))
    with pytest.raises(SourceError, match="not fingrid"):
        plugin.fetch("da_price_fi", utc(2026, 12, 1), utc(2026, 12, 2))
    with pytest.raises(KeyError, match="unknown series key"):
        plugin.fetch("nope", utc(2026, 12, 1), utc(2026, 12, 2))


@respx.mock
def test_source_plugins__null_values_are_kept_as_null(catalog, tmp_path, clock):
    rows = [fingrid_row(75, utc(2026, 12, 1), 15, 5.0) | {"value": None}]
    respx.get(f"{BASE}/datasets/75/data").mock(return_value=httpx.Response(200, json=page(rows)))
    plugin = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 2))
    assert (
        plugin.fetch("wind_actual_15m", utc(2026, 12, 1), utc(2026, 12, 2))["value"].null_count()
        == 1
    )


def test_source_plugins__licence_for_attribution(catalog, tmp_path, clock):
    info = make_plugin(catalog, tmp_path, clock, now=utc(2026, 12, 2)).licence()
    assert (
        info.source == "fingrid" and "CC BY 4.0" in info.licence and "Fingrid" in info.attribution
    )


def test_fingrid_client__chunks_cover_the_period_without_gaps(catalog):
    start, end = utc(2024, 1, 1), utc(2026, 12, 1)
    quarter = list(chunk_windows(catalog.get("wind_actual_15m"), start, end))
    assert quarter[0][0] == start and quarter[-1][1] == end
    assert all(a[1] == b[0] for a, b in zip(quarter, quarter[1:], strict=False))
    assert (quarter[0][1] - quarter[0][0]).days == 208  # 20 000 rows of 15 min = 208 days
    hourly = list(chunk_windows(catalog.get("da_price_fi"), start, end))
    assert len(hourly) == 2 and (hourly[0][1] - hourly[0][0]).days == 833


def test_fingrid_client__shipped_catalogue_has_every_m0_series():
    from tuulivahti.data.catalog import load_catalog

    root = Path(__file__).resolve().parent.parent
    shipped = load_catalog(root / "config" / "catalog.yaml")
    fingrid_ids = {e.source_id for e in shipped.by_source("fingrid")}
    wanted = {
        "181",
        "75",
        "246",
        "245",
        "268",
        "124",
        "166",
        "319",
        "244",
        "106",
        "375",
        "376",
        "369",
        "397",
        "347",
        "348",
        "317",
        "318",
        "283",
        "277",
        "424",
        "399",
        "398",
    }
    assert fingrid_ids == wanted
    snapshot_keys = {e.key for e in shipped if e.snapshot}
    assert snapshot_keys == {
        "wind_fcst_fg_rt",
        "consumption_fcst_rt",
        "wind_fcst_entsoe_id",
        "fmi_meps_ws_10m",
    }
    # no snapshot series may use an unsafe chunked history fetch: horizon is declared
    assert shipped.get("wind_fcst_fg_rt").snapshot_horizon_s == 259_200
    assert shipped.get("consumption_fcst_rt").snapshot_horizon_s == 259_200
    assert shipped.get("wind_fcst_entsoe_id").snapshot_horizon_s == 172_800
