"""M5 Fingrid benchmark scenarios from openspec/changes/m5-fingrid-benchmark/specs/."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl

from tuulivahti.config import BenchmarkConfig
from tuulivahti.engine import fingrid_benchmark as fb


def _series_row(
    key: str,
    start: datetime,
    value: float,
    *,
    issued: datetime | None = None,
    quality: str = "replay",
) -> dict:
    end = start + timedelta(minutes=15)
    return {
        "key": key,
        "entity_id": "FI",
        "ts_start_utc": start,
        "ts_end_utc": end,
        "value": value,
        "unit": "MW",
        "resolution_s": 900,
        "issued_at_utc": issued,
        "source": "test",
        "source_id": "test",
        "quality_flag": quality,
        "ingested_at_utc": start,
    }


def test_fingrid_benchmark__lead_time_gain_known_ramp():
    """Scenario: Earlier detection — TV-KF 45 min before FG-RT on a synthetic ramp."""
    cfg = BenchmarkConfig(ramp_window_min=60, ramp_fraction_capacity=0.05, detect_fraction=0.5)
    t0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    actual_rows = []
    value = 2000.0
    ts = t0
    ramp_start = t0 + timedelta(hours=1, minutes=45)
    ramp_end = ramp_start + timedelta(minutes=60)
    while ts <= ramp_end + timedelta(hours=1):
        if ts >= ramp_start:
            value += 200.0
        actual_rows.append(_series_row("wind_actual_15m", ts, value))
        ts += timedelta(minutes=15)

    capacity = [_series_row("wind_capacity_fcst_basis", t0, 6000.0, issued=t0)]

    class FakeStoreEarly:
        def read(self, key: str) -> pl.DataFrame:
            if key == "wind_actual_15m":
                return pl.DataFrame(actual_rows)
            if key == "wind_capacity_fcst_basis":
                return pl.DataFrame(capacity)
            raise KeyError(key)

    event = fb.detect_ramps_from_store(FakeStoreEarly(), cfg)[0]  # type: ignore[arg-type]
    ramp_start, ramp_end = event.start_utc, event.end_utc
    fg_rows = []
    for target in (ramp_start, ramp_end):
        fg_rows.append(
            _series_row(
                "wind_fcst_fg_rt",
                target,
                2000.0 if target == ramp_start else 2850.0,
                issued=ramp_start - timedelta(minutes=30),
            )
        )
        fg_rows.append(
            _series_row(
                "wind_fcst_fg_rt",
                target,
                2000.0 if target == ramp_start else 2600.0,
                issued=ramp_start - timedelta(minutes=90),
            )
        )
    tv_rows = []
    for target in (ramp_start, ramp_end):
        tv_rows.append(
            _series_row(
                "nowcast_tvkf",
                target,
                2000.0 if target == ramp_start else 2500.0,
                issued=ramp_start - timedelta(minutes=120),
            )
        )

    class FakeStore:
        def read(self, key: str) -> pl.DataFrame:
            if key == "wind_actual_15m":
                return pl.DataFrame(actual_rows)
            if key == "wind_capacity_fcst_basis":
                return pl.DataFrame(capacity)
            if key == "wind_fcst_fg_rt":
                return pl.DataFrame(fg_rows)
            if key == "wind_fcst_fg_da":
                return pl.DataFrame([_series_row("wind_fcst_fg_da", ramp_start, 2000.0, issued=t0)])
            if key == "nowcast_tvkf":
                return pl.DataFrame(tv_rows)
            raise KeyError(key)

    events = fb.detect_ramps_from_store(FakeStore(), cfg)  # type: ignore[arg-type]
    assert events
    table = fb.lead_time_gains_nowcast(
        FakeStore(),  # type: ignore[arg-type]
        __import__("pathlib").Path("/nonexistent"),
        events,
        cfg,
        lead_min=60,
    )
    gain = table["gain_min"][0]
    assert gain is not None
    assert gain > 0


def test_fingrid_benchmark__revision_anticipation_sign_agreement():
    """Scenario: Official revision follows — TV-KF deviation sign matches next FG-RT step."""
    cfg = BenchmarkConfig()
    t0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    targets = [t0 + timedelta(hours=2), t0 + timedelta(hours=3)]
    fg_rows = []
    tv_rows = []
    for target in targets:
        issue = target - timedelta(minutes=60)
        fg_rows.extend(
            [
                _series_row("wind_fcst_fg_rt", target, 2000.0, issued=issue),
                _series_row(
                    "wind_fcst_fg_rt",
                    target,
                    2150.0,
                    issued=issue + timedelta(minutes=30),
                ),
            ]
        )
        tv_rows.append(_series_row("nowcast_tvkf", target, 2100.0, issued=issue))
    issue = targets[0] - timedelta(minutes=60)
    actual = []
    ts = t0
    while ts <= targets[1]:
        actual.append(_series_row("wind_actual_15m", ts, 2050.0))
        ts += timedelta(minutes=15)
    # Persistence lag (22 min): need an actual interval available before issue_time.
    actual.append(_series_row("wind_actual_15m", issue - timedelta(minutes=45), 2040.0))
    capacity = [_series_row("wind_capacity_fcst_basis", t0, 6000.0, issued=t0)]
    da = [_series_row("wind_fcst_fg_da", target, 2000.0, issued=t0) for target in targets]

    class FakeStoreRev:
        def read(self, key: str) -> pl.DataFrame:
            if key == "wind_fcst_fg_rt":
                return pl.DataFrame(fg_rows)
            if key == "nowcast_tvkf":
                return pl.DataFrame(tv_rows)
            if key == "wind_actual_15m":
                return pl.DataFrame(actual)
            if key == "wind_capacity_fcst_basis":
                return pl.DataFrame(capacity)
            if key == "wind_fcst_fg_da":
                return pl.DataFrame(da)
            raise KeyError(key)

    metrics = fb.revision_anticipation_metrics(
        FakeStoreRev(),  # type: ignore[arg-type]
        __import__("pathlib").Path("/nonexistent"),
        cfg,
        lead_min=60,
    )
    assert metrics["n"] >= 1
    assert metrics["sign_agreement_pct"] == 100.0


def test_fingrid_benchmark__ramp_detection_pod_far_csi():
    """Scenario: POD/FAR/CSI — TV-KF detects ramp; FG-RT misses; FP counted on calm windows."""
    cfg = BenchmarkConfig(ramp_window_min=60, ramp_fraction_capacity=0.05, detect_fraction=0.5)
    t0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    actual_rows = []
    value = 2000.0
    ts = t0
    ramp_start = t0 + timedelta(hours=1, minutes=45)
    ramp_end = ramp_start + timedelta(minutes=60)
    while ts <= ramp_end + timedelta(hours=1):
        if ts >= ramp_start:
            value += 200.0
        actual_rows.append(_series_row("wind_actual_15m", ts, value))
        ts += timedelta(minutes=15)
    capacity = [_series_row("wind_capacity_fcst_basis", t0, 6000.0, issued=t0)]
    issue_tv = ramp_start - timedelta(minutes=30)
    issue_fg = ramp_start + timedelta(minutes=30)
    fg_rows = [
        _series_row("wind_fcst_fg_rt", ramp_start, 2000.0, issued=issue_fg),
        _series_row("wind_fcst_fg_rt", ramp_end, 2050.0, issued=issue_fg),
    ]
    tv_rows = [
        _series_row("nowcast_tvkf", ramp_start, 2000.0, issued=issue_tv),
        _series_row("nowcast_tvkf", ramp_end, 2500.0, issued=issue_tv),
    ]

    class FakeStore:
        def read(self, key: str) -> pl.DataFrame:
            if key == "wind_actual_15m":
                return pl.DataFrame(actual_rows)
            if key == "wind_capacity_fcst_basis":
                return pl.DataFrame(capacity)
            if key == "wind_fcst_fg_rt":
                return pl.DataFrame(fg_rows)
            if key == "nowcast_tvkf":
                return pl.DataFrame(tv_rows)
            raise KeyError(key)

    store = FakeStore()  # type: ignore[arg-type]
    event = fb.RampEvent(ramp_start, ramp_end, delta_mw=800.0, capacity_mw=6000.0)
    rows = fb.ramp_detection_metrics(
        store,
        __import__("pathlib").Path("/nonexistent"),
        [event],
        cfg,
    )
    by_name = {row["competitor"]: row for row in rows}
    assert by_name["TV-KF"]["tp"] == 1
    assert by_name["FG-RT"]["tp"] == 0
    assert by_name["TV-KF"]["pod"] == 1.0
    assert 0.0 <= by_name["TV-KF"]["far"] <= 1.0
