"""Tests for the ENTSO-E day-ahead plugin (M0 tasks 4.1 and 4.3), with synthetic responses.

No live calls: documents are built in memory and served by respx. The shape follows the
publication document 7:3 observed in V8 (spikes/v8_entsoe_dayahead.py); no real response is stored.
Spec: openspec/changes/m0-markets-core/specs/data-ingestion/spec.md (source plugins, time handling).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from conftest import FakeClock
from tuulivahti.data.catalog import load_catalog
from tuulivahti.sources.base import (
    AuthenticationError,
    SourceError,
    SourceUnavailable,
)
from tuulivahti.sources.entsoe import (
    API_BASE,
    EntsoeClient,
    EntsoePlugin,
    entsoe_limiter,
    parse_day_ahead,
    parse_wind_forecast,
)
from tuulivahti.sources.registry import build_plugins

TOKEN = "TEST-TOKEN-ZZ9Z"
CATALOG = Path(__file__).resolve().parent.parent / "config" / "catalog.yaml"
NS = "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"


def _catalog_entry():
    return load_catalog(CATALOG).get("da_price_fi")


def document(
    periods: list[tuple[str, str, str, list[tuple[int, float]]]],
    *,
    currency="EUR",
    unit="MWH",
    curve: str = "A01",
) -> str:
    """Build an A44 document: periods of (start, end, resolution, [(position, price), ...])."""
    body = ""
    for start, end, resolution, points in periods:
        pts = "".join(
            f"<Point><position>{pos}</position><price.amount>{price}</price.amount></Point>"
            for pos, price in points
        )
        body += (
            "<TimeSeries>"
            f"<curveType>{curve}</curveType>"
            f"<currency_Unit.name>{currency}</currency_Unit.name>"
            f"<price_Measure_Unit.name>{unit}</price_Measure_Unit.name>"
            "<Period>"
            f"<timeInterval><start>{start}</start><end>{end}</end></timeInterval>"
            f"<resolution>{resolution}</resolution>{pts}"
            "</Period></TimeSeries>"
        )
    head = f'<?xml version="1.0" encoding="UTF-8"?><Publication_MarketDocument xmlns="{NS}">'
    return head + body + "</Publication_MarketDocument>"


def acknowledgement(code: str, text: str) -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Acknowledgement_MarketDocument xmlns="{NS}">'
        f"<Reason><code>{code}</code><text>{text}</text></Reason></Acknowledgement_MarketDocument>"
    )


def full_period(start: str, end: str, resolution: str, count: int, price: float = 50.0):
    return (start, end, resolution, [(i, price + i) for i in range(1, count + 1)])


def wind_document(
    periods: list[tuple[str, str, str, list[tuple[int, float]]]],
    *,
    curve: str = "A03",
    psr_type: str | None = "B19",
) -> str:
    body = ""
    for start, end, resolution, points in periods:
        pts = "".join(
            f"<Point><position>{pos}</position><quantity>{qty}</quantity></Point>"
            for pos, qty in points
        )
        psr = f"<MktPSRType><psrType>{psr_type}</psrType></MktPSRType>" if psr_type else ""
        body += (
            "<TimeSeries>"
            f"<curveType>{curve}</curveType>"
            f"{psr}"
            "<quantity_Measure_Unit.name>MAW</quantity_Measure_Unit.name>"
            "<Period>"
            f"<timeInterval><start>{start}</start><end>{end}</end></timeInterval>"
            f"<resolution>{resolution}</resolution>{pts}"
            "</Period></TimeSeries>"
        )
    head = f'<?xml version="1.0" encoding="UTF-8"?><GL_MarketDocument xmlns="{NS}">'
    return head + body + "</GL_MarketDocument>"


def _wind_entry(key: str):
    return load_catalog(CATALOG).get(key)


NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def test_entsoe__dayahead_hourly_before_switch():
    xml = document([full_period("2025-09-27T22:00Z", "2025-09-28T22:00Z", "PT60M", 24)])
    parsed = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW)
    frame = parsed.frame
    assert frame.height == 24
    assert set(frame["resolution_s"].to_list()) == {3600}
    assert frame["ts_start_utc"][0] == datetime(2025, 9, 27, 22, tzinfo=UTC)
    assert frame["source"].unique().to_list() == ["entsoe"]
    assert frame["issued_at_utc"].null_count() == frame.height  # observations carry no issue time
    assert parsed.missing_positions == []


def test_entsoe__dayahead_15min_after_switch():
    xml = document([full_period("2025-09-30T22:00Z", "2025-10-01T22:00Z", "PT15M", 96)])
    frame = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW).frame
    assert frame.height == 96
    assert set(frame["resolution_s"].to_list()) == {900}
    assert frame["ts_start_utc"][1] == datetime(2025, 9, 30, 22, 15, tzinfo=UTC)
    assert frame["ts_end_utc"][1] == datetime(2025, 9, 30, 22, 30, tzinfo=UTC)


def test_entsoe__positions_are_utc_across_daylight_saving():
    # Helsinki switches to summer time on 2026-03-29; the position grid is UTC, so 96 quarters
    # still start at 22:00 UTC of the previous day.
    xml = document([full_period("2026-03-28T22:00Z", "2026-03-29T21:00Z", "PT15M", 92)])
    frame = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW).frame
    assert frame.height == 92
    assert frame["ts_start_utc"].max() == datetime(2026, 3, 29, 20, 45, tzinfo=UTC)


def test_entsoe__missing_positions_are_gaps_not_zeros_on_a_fixed_curve():
    points = [(i, 40.0) for i in range(1, 97) if i not in (6, 11, 12)]
    xml = document([("2025-10-01T22:00Z", "2025-10-02T22:00Z", "PT15M", points)])
    parsed = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW)
    assert parsed.frame.height == 93
    assert parsed.frame["value"].min() == 40.0  # no zero rows were invented
    assert [pos for _, pos in parsed.missing_positions] == [6, 11, 12]


def test_entsoe__repeated_prices_are_omitted_on_a_variable_block_curve():
    # A03 (variable sized block): a position equal to the previous one is not sent. Shape taken
    # from the response of 2025-10-03 (positions 6, 11 and 12 repeat their predecessor).
    points = [(1, 4.0), (2, 3.45), (5, 3.01), (7, 3.0), (10, 2.97), (13, 2.91)]
    # 13 quarters: 22:00 to 01:15 UTC
    xml = document([("2025-10-02T22:00Z", "2025-10-03T01:15Z", "PT15M", points)], curve="A03")
    parsed = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW)
    assert parsed.frame["value"].to_list() == [
        4.0, 3.45, 3.45, 3.45, 3.01, 3.01, 3.0, 3.0, 3.0, 2.97, 2.97, 2.97, 2.91,
    ]  # fmt: skip
    assert parsed.missing_positions == []


def test_entsoe__trailing_omitted_positions_repeat_the_last_price():
    xml = document(
        [("2025-10-02T22:00Z", "2025-10-02T23:00Z", "PT15M", [(1, 10.0), (2, 12.0)])], curve="A03"
    )
    frame = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW).frame
    assert frame["value"].to_list() == [10.0, 12.0, 12.0, 12.0]


def test_entsoe__missing_first_position_is_a_gap_even_on_a_variable_block_curve():
    xml = document([("2025-10-02T22:00Z", "2025-10-02T23:00Z", "PT15M", [(2, 12.0)])], curve="A03")
    parsed = parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW)
    assert [pos for _, pos in parsed.missing_positions] == [1]
    assert parsed.frame["value"].to_list() == [12.0, 12.0, 12.0]


def test_entsoe__no_data_acknowledgement_is_empty():
    parsed = parse_day_ahead(
        acknowledgement("999", "No matching data found"), _catalog_entry(), ingested_at=NOW
    )
    assert parsed.frame.height == 0


def test_entsoe__other_acknowledgement_is_an_error():
    with pytest.raises(SourceError, match="acknowledgement 200"):
        parse_day_ahead(
            acknowledgement("200", "Invalid parameter"), _catalog_entry(), ingested_at=NOW
        )


def test_entsoe__unit_must_be_eur_per_mwh():
    xml = document(
        [full_period("2025-09-27T22:00Z", "2025-09-28T22:00Z", "PT60M", 24)], currency="SEK"
    )
    with pytest.raises(SourceError, match="not EUR/MWH"):
        parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW)


def test_entsoe__unsupported_resolution_is_rejected():
    xml = document([full_period("2025-09-27T22:00Z", "2025-09-28T22:00Z", "P1D", 1)])
    with pytest.raises(SourceError, match="resolution"):
        parse_day_ahead(xml, _catalog_entry(), ingested_at=NOW)


@respx.mock
def test_entsoe__fetch_sends_token_and_document_type(tmp_path: Path):
    route = respx.get(API_BASE).mock(
        return_value=httpx.Response(
            200, text=document([full_period("2025-09-27T22:00Z", "2025-09-28T22:00Z", "PT60M", 24)])
        )
    )
    clock = FakeClock()
    client = EntsoeClient(
        TOKEN, entsoe_limiter(tmp_path, clock=clock.time, sleep=clock.sleep), sleep=clock.sleep
    )
    plugin = EntsoePlugin(load_catalog(CATALOG), client, clock=lambda: NOW)
    frame = plugin.fetch(
        "da_price_fi", datetime(2025, 9, 27, 22, tzinfo=UTC), datetime(2025, 9, 28, 22, tzinfo=UTC)
    )
    assert frame.height == 24
    query = route.calls[0].request.url.params
    assert query["documentType"] == "A44"
    assert query["in_Domain"] == "10YFI-1--------U"
    assert query["periodStart"] == "202509272200"
    assert query["securityToken"] == TOKEN


@respx.mock
def test_entsoe__gateway_timeout_is_retried(tmp_path: Path):
    ok = document([full_period("2025-09-27T22:00Z", "2025-09-28T22:00Z", "PT60M", 24)])
    respx.get(API_BASE).mock(
        side_effect=[httpx.Response(599, text="timeout"), httpx.Response(200, text=ok)]
    )
    clock = FakeClock()
    client = EntsoeClient(
        TOKEN, entsoe_limiter(tmp_path, clock=clock.time, sleep=clock.sleep), sleep=clock.sleep
    )
    assert "Publication_MarketDocument" in client.day_ahead_xml(
        datetime(2025, 9, 27, 22, tzinfo=UTC), datetime(2025, 9, 28, 22, tzinfo=UTC)
    )
    assert clock.sleeps == [5.0]


@respx.mock
def test_entsoe__token_is_not_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    respx.get(API_BASE).mock(return_value=httpx.Response(503, text="busy"))
    clock = FakeClock()
    client = EntsoeClient(
        TOKEN,
        entsoe_limiter(tmp_path, clock=clock.time, sleep=clock.sleep),
        sleep=clock.sleep,
        max_attempts=2,
    )
    with pytest.raises(SourceUnavailable):
        client.day_ahead_xml(datetime(2025, 9, 27, tzinfo=UTC), datetime(2025, 9, 28, tzinfo=UTC))
    assert TOKEN not in caplog.text


@respx.mock
def test_entsoe__rejected_token_is_authentication_error(tmp_path: Path):
    respx.get(API_BASE).mock(return_value=httpx.Response(401, text="unauthorised"))
    clock = FakeClock()
    client = EntsoeClient(
        TOKEN, entsoe_limiter(tmp_path, clock=clock.time, sleep=clock.sleep), sleep=clock.sleep
    )
    with pytest.raises(AuthenticationError):
        client.day_ahead_xml(datetime(2025, 9, 27, tzinfo=UTC), datetime(2025, 9, 28, tzinfo=UTC))


def test_entsoe__snapshot_is_not_a_forecast():
    clock = FakeClock()
    client = EntsoeClient(TOKEN, entsoe_limiter(Path("."), clock=clock.time, sleep=clock.sleep))
    plugin = EntsoePlugin(load_catalog(CATALOG), client)
    with pytest.raises(SourceError):
        plugin.snapshot("da_price_fi")


def test_entsoe__wind_forecast_15min_parses_mw():
    xml = wind_document([full_period("2025-12-10T00:00Z", "2025-12-10T01:00Z", "PT15M", 4, 100.0)])
    frame = parse_wind_forecast(xml, _wind_entry("wind_fcst_entsoe_da"), ingested_at=NOW).frame
    assert frame.height == 4
    assert frame["unit"].unique().to_list() == ["MW"]
    assert frame["value"][0] == 101.0


def test_entsoe__wind_forecast_accepts_a93_psr_when_querying_onshore():
    period = full_period("2025-12-10T00:00Z", "2025-12-10T00:45Z", "PT15M", 3, 200.0)
    xml = wind_document([period], psr_type="A93")
    frame = parse_wind_forecast(xml, _wind_entry("wind_fcst_entsoe_da"), ingested_at=NOW).frame
    assert frame.height == 3


@respx.mock
def test_entsoe__wind_day_ahead_fetch_uses_a69(tmp_path: Path):
    route = respx.get(API_BASE).mock(
        return_value=httpx.Response(
            200,
            text=wind_document([full_period("2025-12-10T00:00Z", "2025-12-10T01:00Z", "PT15M", 4)]),
        )
    )
    clock = FakeClock()
    client = EntsoeClient(
        TOKEN, entsoe_limiter(tmp_path, clock=clock.time, sleep=clock.sleep), sleep=clock.sleep
    )
    plugin = EntsoePlugin(load_catalog(CATALOG), client, clock=lambda: NOW)
    frame = plugin.fetch(
        "wind_fcst_entsoe_da",
        datetime(2025, 12, 10, 0, tzinfo=UTC),
        datetime(2025, 12, 10, 1, tzinfo=UTC),
    )
    assert frame.height == 4
    query = route.calls[0].request.url.params
    assert query["documentType"] == "A69"
    assert query["processType"] == "A01"
    assert query["psrType"] == "B19"


@respx.mock
def test_entsoe__wind_intraday_snapshot_uses_a40(tmp_path: Path):
    route = respx.get(API_BASE).mock(
        return_value=httpx.Response(
            200,
            text=wind_document(
                [full_period("2026-12-02T00:00Z", "2026-12-02T12:00Z", "PT15M", 48)]
            ),
        )
    )
    clock = FakeClock()
    client = EntsoeClient(
        TOKEN, entsoe_limiter(tmp_path, clock=clock.time, sleep=clock.sleep), sleep=clock.sleep
    )
    plugin = EntsoePlugin(load_catalog(CATALOG), client, clock=lambda: NOW)
    frame = plugin.snapshot("wind_fcst_entsoe_id")
    assert frame.height == 8
    assert route.calls[0].request.url.params["processType"] == "A40"
    assert route.calls[0].request.url.params["periodStart"].startswith("202612020000")


def test_registry__entsoe_requires_token(tmp_path: Path):
    plugins = build_plugins(load_catalog(CATALOG), {"FINGRID_API_KEY": "x"}, tmp_path)
    assert "entsoe" in plugins.unavailable
    assert "ENTSOE_TOKEN" in plugins.unavailable["entsoe"]
    plugins = build_plugins(
        load_catalog(CATALOG), {"FINGRID_API_KEY": "x", "ENTSOE_TOKEN": TOKEN}, tmp_path
    )
    assert "entsoe" in plugins.available
