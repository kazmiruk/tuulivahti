"""Tests for the ECMWF open-data plugin (M6 tasks 1.2-1.6), without network access.

GRIB messages are synthetic (built with ecCodes from a sample on a tiny global grid); the bucket is
replaced by a fake client or by respx. No real model data is stored in the repository.
Spec: openspec/changes/m6-demo-prototype/specs/ecmwf-open-data/spec.md.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import eccodes
import httpx
import numpy as np
import polars as pl
import pytest
import respx

from conftest import FakeClock
from tuulivahti.config import EcmwfConfig, EcmwfPoint, load_ecmwf_config
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.sources.base import SourceError, SourceUnavailable
from tuulivahti.sources.ecmwf import (
    EcmwfClient,
    EcmwfPlugin,
    StepIndex,
    decode_message,
    ecmwf_limiter,
    run_prefix,
)
from tuulivahti.sources.registry import build_plugins

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "config" / "catalog.yaml"
INIT = datetime(2026, 12, 2, 0, tzinfo=UTC)
UPLOADED = datetime(2026, 12, 2, 7, 34, 4, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
POINTS = [
    EcmwfPoint(id="west", lat=45.0, lon=0.0, share=0.5),
    EcmwfPoint(id="north", lat=67.5, lon=22.5, share=0.5),
]


def grib(values: np.ndarray) -> bytes:
    """A global 8 x 5 regular lat/lon message (first point 90 N, 180 E) holding `values`."""
    handle = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    for key, value in [
        ("Ni", 8),
        ("Nj", 5),
        ("latitudeOfFirstGridPointInDegrees", 90.0),
        ("latitudeOfLastGridPointInDegrees", -90.0),
        ("longitudeOfFirstGridPointInDegrees", 180.0),
        ("longitudeOfLastGridPointInDegrees", 135.0),
        ("iDirectionIncrementInDegrees", 45.0),
        ("jDirectionIncrementInDegrees", 45.0),
    ]:
        eccodes.codes_set(handle, key, value)
    eccodes.codes_set_values(handle, values.astype(float).ravel())
    message = eccodes.codes_get_message(handle)
    eccodes.codes_release(handle)
    return message


def field(offset: float = 0.0) -> np.ndarray:
    """value(j, i) = 8 j + i + offset: linear in the grid indices, so bilinear is exact."""
    return np.arange(40, dtype=float).reshape(5, 8) + offset


class FakeClient:
    """Stands in for the bucket: `uploaded` steps exist, each with all five parameters."""

    def __init__(self, uploaded_steps: set[int], *, uploaded_at: datetime = UPLOADED) -> None:
        self.uploaded_steps = set(uploaded_steps)
        self.uploaded_at = uploaded_at
        self.index_calls: list[tuple[datetime, int]] = []
        self.message_calls: list[tuple[datetime, int, str]] = []

    def step_index(self, init: datetime, step_h: int) -> StepIndex | None:
        self.index_calls.append((init, step_h))
        if step_h not in self.uploaded_steps:
            return None
        entries = [
            {"param": p, "levtype": "sfc", "type": "fc", "_offset": i * 1000, "_length": 299}
            for i, p in enumerate(["10u", "10v", "100u", "100v", "2t"])
        ]
        return StepIndex(entries=entries, uploaded_at=self.uploaded_at)

    def message(self, init: datetime, step_h: int, entry: dict) -> bytes:
        self.message_calls.append((init, step_h, entry["param"]))
        return grib(field(offset=step_h * 100.0 + entry["_offset"] / 1000))


def make_plugin(tmp_path: Path, client, **config) -> EcmwfPlugin:
    cfg = EcmwfConfig(points=POINTS, steps_h=[0, 3, 6], **config)
    return EcmwfPlugin(load_catalog(CATALOG), client, cfg, tmp_path / "cache", clock=lambda: NOW)


# ------------------------------------------------------------------ decoding and sampling


def test_ecmwf__bilinear_sampling_wraps_longitude():
    grid = decode_message(grib(field()))
    assert grid.lon0 == 180.0 and grid.global_lon
    # lat 45 / lon 0 is grid row 1, column 4 (the grid starts at 180 E): 8 * 1 + 4
    assert grid.sample(45.0, 0.0) == pytest.approx(12.0, abs=1e-3)
    # half-way between rows 0 and 1 and columns 4 and 5: 8 * 0.5 + 4.5
    assert grid.sample(67.5, 22.5) == pytest.approx(8.5, abs=1e-3)
    # west of the first column wraps to the last one (lon -180 == 180)
    assert grid.sample(90.0, -135.0) == pytest.approx(grid.sample(90.0, 225.0), abs=1e-6)


def test_ecmwf__sampling_outside_the_grid_is_an_error():
    grid = decode_message(grib(field()))
    with pytest.raises(SourceError, match="outside"):
        grid.sample(95.0, 10.0)


# ------------------------------------------------------------------ run selection


def test_ecmwf__runs_older_than_recent_use_backfill_hours(tmp_path: Path):
    plugin = make_plugin(tmp_path, FakeClient(set()), recent_hours=48)
    runs = plugin.candidate_runs(
        datetime(2026, 11, 20, tzinfo=UTC), datetime(2026, 11, 21, tzinfo=UTC), NOW
    )
    assert [r.hour for r in runs] == [0, 12]  # 06 and 18 UTC are skipped in the archive
    recent = plugin.candidate_runs(
        datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 3, tzinfo=UTC), NOW
    )
    assert [r.hour for r in recent] == [0, 6, 12, 18, 0, 6]  # every run, none after NOW
    assert all(r <= NOW for r in recent)  # a run in the future never exists


# ------------------------------------------------------------------ rows


def test_ecmwf__rows_are_dated_by_upload_time_per_point(tmp_path: Path):
    client = FakeClient({0, 3, 6})
    plugin = make_plugin(tmp_path, client)
    frame = plugin.fetch("ecmwf_u100", INIT, INIT + timedelta(hours=1))
    assert frame.height == 3 * len(POINTS)  # three steps, two points
    assert set(frame["issued_at_utc"].to_list()) == {UPLOADED}
    assert set(frame["entity_id"].to_list()) == {"west", "north"}
    first = frame.filter((pl.col("entity_id") == "west") & (pl.col("ts_start_utc") == INIT))
    assert first["value"][0] == pytest.approx(12.0 + 0 * 100 + 2, abs=1e-2)  # 100u is index 2
    assert frame["ts_end_utc"][0] - frame["ts_start_utc"][0] == timedelta(hours=3)
    assert frame["source"].unique().to_list() == ["ecmwf"]


def test_ecmwf__run_not_uploaded_yet_gives_nothing_and_one_request(tmp_path: Path):
    client = FakeClient(set())
    plugin = make_plugin(tmp_path, client)
    frame = plugin.fetch("ecmwf_u100", INIT, INIT + timedelta(hours=1))
    assert frame.height == 0
    assert client.index_calls == [(INIT, 0)]  # later steps are not probed


def test_ecmwf__partial_run_is_completed_at_the_next_cycle(tmp_path: Path):
    client = FakeClient({0, 3})
    plugin = make_plugin(tmp_path, client)
    assert plugin.fetch("ecmwf_u100", INIT, INIT + timedelta(hours=1)).height == 2 * len(POINTS)
    client.uploaded_steps.add(6)
    client.message_calls.clear()
    later = make_plugin(tmp_path, client)  # a new process reuses the cache
    frame = later.fetch("ecmwf_u100", INIT, INIT + timedelta(hours=1))
    assert frame.height == 3 * len(POINTS)
    assert {step for _, step, _ in client.message_calls} == {6}  # only the missing step


def test_ecmwf__run_is_downloaded_once_for_all_keys(tmp_path: Path):
    client = FakeClient({0, 3, 6})
    plugin = make_plugin(tmp_path, client)
    plugin.fetch("ecmwf_u100", INIT, INIT + timedelta(hours=1))
    calls = len(client.message_calls)
    assert calls == 5 * 3  # five parameters, three steps
    other = plugin.fetch("ecmwf_v100", INIT, INIT + timedelta(hours=1))
    assert len(client.message_calls) == calls
    assert other.height == 3 * len(POINTS)


def test_ecmwf__old_runs_download_only_backfill_parameters(tmp_path: Path):
    client = FakeClient({0, 3, 6})
    plugin = make_plugin(tmp_path, client, recent_hours=48)
    old = datetime(2026, 11, 20, tzinfo=UTC)
    plugin.fetch("ecmwf_u100", old, old + timedelta(hours=1))
    assert {p for _, _, p in client.message_calls} == {"100u", "100v"}
    assert plugin.fetch("ecmwf_t2m", old, old + timedelta(hours=1)).height == 0


def test_ecmwf__rows_are_accepted_by_the_store(tmp_path: Path):
    plugin = make_plugin(tmp_path, FakeClient({0, 3, 6}))
    catalog = load_catalog(CATALOG)
    store = Store(tmp_path / "data", catalog)
    frame = plugin.fetch("ecmwf_u100", INIT, INIT + timedelta(hours=1))
    first = store.upsert(frame)
    assert first.inserted == frame.height and first.rejected_total == 0
    again = store.upsert(frame)
    assert again.inserted == 0  # idempotent


# ------------------------------------------------------------------ HTTP client


def make_client(tmp_path: Path, clock: FakeClock, **config) -> EcmwfClient:
    cfg = EcmwfConfig(points=POINTS, **config)
    limiter = ecmwf_limiter(tmp_path / "state", cfg)
    limiter._clock, limiter._sleep = clock.time, clock.sleep  # noqa: SLF001
    return EcmwfClient(cfg, limiter, sleep=clock.sleep)


@respx.mock
def test_ecmwf__index_gives_upload_time_and_missing_step_is_none(tmp_path: Path):
    prefix = run_prefix(EcmwfConfig(points=POINTS), INIT)
    base = EcmwfConfig(points=POINTS).base_url
    lines = "\n".join(
        json.dumps({"param": "100u", "levtype": "sfc", "type": "fc"}) for _ in range(2)
    )
    respx.get(f"{base}/{prefix}-3h-oper-fc.index").mock(
        return_value=httpx.Response(
            200, text=lines, headers={"Last-Modified": "Wed, 02 Dec 2026 07:34:04 GMT"}
        )
    )
    respx.get(f"{base}/{prefix}-6h-oper-fc.index").mock(return_value=httpx.Response(404))
    client = make_client(tmp_path, FakeClock())
    index = client.step_index(INIT, 3)
    assert index is not None and index.uploaded_at == UPLOADED and len(index.entries) == 2
    assert client.step_index(INIT, 6) is None


@respx.mock
def test_ecmwf__message_is_fetched_by_byte_range(tmp_path: Path):
    prefix = run_prefix(EcmwfConfig(points=POINTS), INIT)
    base = EcmwfConfig(points=POINTS).base_url
    route = respx.get(f"{base}/{prefix}-3h-oper-fc.grib2").mock(
        return_value=httpx.Response(206, content=b"x" * 100)
    )
    client = make_client(tmp_path, FakeClock())
    data = client.message(INIT, 3, {"param": "100u", "_offset": 1000, "_length": 100})
    assert data == b"x" * 100
    assert route.calls[0].request.headers["Range"] == "bytes=1000-1099"


@respx.mock
def test_ecmwf__slowdown_is_retried_with_growing_pause(tmp_path: Path):
    prefix = run_prefix(EcmwfConfig(points=POINTS), INIT)
    base = EcmwfConfig(points=POINTS).base_url
    respx.get(f"{base}/{prefix}-3h-oper-fc.index").mock(
        side_effect=[
            httpx.Response(503, text="SlowDown"),
            httpx.Response(503, text="SlowDown"),
            httpx.Response(
                200, text="", headers={"Last-Modified": "Wed, 02 Dec 2026 07:34:04 GMT"}
            ),
        ]
    )
    clock = FakeClock()
    client = make_client(tmp_path, clock)
    assert client.step_index(INIT, 3) is not None
    assert [s for s in clock.sleeps if s >= 5] == [5.0, 10.0]


@respx.mock
def test_ecmwf__gives_up_after_the_configured_attempts(tmp_path: Path):
    prefix = run_prefix(EcmwfConfig(points=POINTS), INIT)
    base = EcmwfConfig(points=POINTS).base_url
    respx.get(f"{base}/{prefix}-3h-oper-fc.index").mock(return_value=httpx.Response(503))
    client = make_client(tmp_path, FakeClock(), max_attempts=2)
    with pytest.raises(SourceUnavailable):
        client.step_index(INIT, 3)


@respx.mock
def test_ecmwf__retry_pause_stops_growing_at_the_cap(tmp_path: Path):
    prefix = run_prefix(EcmwfConfig(points=POINTS), INIT)
    base = EcmwfConfig(points=POINTS).base_url
    respx.get(f"{base}/{prefix}-3h-oper-fc.index").mock(return_value=httpx.Response(503))
    clock = FakeClock()
    client = make_client(tmp_path, clock, max_attempts=6, backoff_s=2.0, backoff_max_s=5.0)
    with pytest.raises(SourceUnavailable):
        client.step_index(INIT, 3)
    assert [s for s in clock.sleeps if s >= 2] == [2.0, 4.0, 5.0, 5.0, 5.0]


# ------------------------------------------------------------------ configuration and registry


def test_ecmwf__packaged_default_matches_the_shipped_config():
    shipped = (ROOT / "config" / "ecmwf.yaml").read_text(encoding="utf-8")
    packaged = (ROOT / "src" / "tuulivahti" / "defaults" / "ecmwf.yaml").read_text(encoding="utf-8")
    assert packaged == shipped
    cfg = load_ecmwf_config(ROOT / "config" / "ecmwf.yaml")
    assert cfg.points and abs(sum(p.share for p in cfg.points) - 1.0) < 1e-9


def test_registry__ecmwf_needs_project_paths(tmp_path: Path):
    from tuulivahti.config import resolve_paths

    catalog = load_catalog(CATALOG)
    assert "ecmwf" in build_plugins(catalog, {}, tmp_path).unavailable
    paths = resolve_paths(ROOT, {})
    assert "ecmwf" in build_plugins(catalog, {}, tmp_path, paths).available
