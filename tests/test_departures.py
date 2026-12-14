"""Satellite departures (M6 tasks 2b.x): crop, interpolation, as-of run choice, summaries.

Synthetic fields only. Spec: openspec/changes/m6-demo-prototype/specs/satellite-winds/spec.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from tuulivahti.config import AmvConfig, LevelsConfig
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.data.vectors import VECTOR_SCHEMA, VectorStore
from tuulivahti.engine.departures import (
    RunFields,
    compare_slot,
    load_run,
    model_wind,
    run_departures,
    select_run,
    slot_departures,
    summarise,
)
from tuulivahti.sources.base import SourceError
from tuulivahti.sources.ecmwf import Grid, StepIndex
from tuulivahti.sources.ecmwf_levels import (
    LEVEL_SCHEMA,
    LevelCollector,
    LevelStore,
    crop_grid,
    find_level_entry,
)

ROOT = Path(__file__).resolve().parent.parent
INIT = datetime(2026, 12, 1, 0, tzinfo=UTC)
CFG = LevelsConfig()
AMV = AmvConfig()
LEVELS = [925, 850, 700, 600, 500]


def global_grid(fn) -> Grid:
    lat = 90 - 0.25 * np.arange(721)
    lon = ((180 + 0.25 * np.arange(1440) + 180) % 360) - 180
    values = fn(lat[:, None], lon[None, :])
    return Grid(values=values, lat0=90.0, lon0=180.0, dlat=-0.25, dlon=0.25, global_lon=True)


def run_frame(init: datetime, uploaded: dict[int, datetime], u_fn, v_fn) -> pl.DataFrame:
    """Crop rows for steps in `uploaded` (step -> upload time) on a 1 degree grid."""
    lat = np.arange(49.0, 74.0)
    lon = np.arange(-12.0, 43.0)
    mesh_lat, mesh_lon = np.meshgrid(lat, lon, indexing="ij")
    pieces = []
    for step, issued in uploaded.items():
        for level in LEVELS:
            n = mesh_lat.size
            pieces.append(
                pl.DataFrame(
                    {
                        "init_utc": [init] * n,
                        "issued_at_utc": [issued] * n,
                        "valid_utc": [init + timedelta(hours=step)] * n,
                        "level_hpa": [level] * n,
                        "lat": mesh_lat.ravel(),
                        "lon": mesh_lon.ravel(),
                        "u": u_fn(step, level, mesh_lat, mesh_lon).ravel(),
                        "v": v_fn(step, level, mesh_lat, mesh_lon).ravel(),
                    },
                    schema=LEVEL_SCHEMA,
                )
            )
    return pl.concat(pieces)


def linear_u(step, level, lat, lon):
    return 3.0 + 0.2 * lat - 0.1 * lon + 0.5 * step + 4.0 * np.log(level)


def linear_v(step, level, lat, lon):
    return -1.0 + 0.05 * lat + 0.02 * lon - 0.1 * step + 1.0 * np.log(level)


@pytest.fixture
def levels(tmp_path):
    store = LevelStore(tmp_path / "levels")
    store.write_run(
        INIT,
        run_frame(
            INIT,
            {
                6: INIT + timedelta(hours=7.5),
                9: INIT + timedelta(hours=7.7),
                12: INIT + timedelta(hours=7.9),
            },
            linear_u,
            linear_v,
        ),
    )
    return store


def test_satellite_winds__crop_keeps_whole_degrees_and_orders_the_axes():
    grid = global_grid(lambda lat, lon: lat + 0.01 * lon)
    lat, lon, values = crop_grid(grid, CFG)
    assert lat[0] == 49.0 and lat[-1] == 73.0 and np.all(np.diff(lat) == 1.0)
    assert lon[0] == -12.0 and lon[-1] == 42.0 and np.all(np.diff(lon) == 1.0)
    assert values.shape == (lat.size, lon.size)
    assert values[3, 5] == pytest.approx(52.0 + 0.01 * -7.0)


def test_satellite_winds__model_wind_is_exact_on_a_field_linear_in_every_dimension(levels):
    run = load_run(levels, INIT)
    assert run is not None and run.levels_hpa.tolist() == LEVELS
    when = INIT + timedelta(hours=7.5)  # one half way between steps 6 and 9
    lat = np.array([60.3, 65.9, 49.2])
    lon = np.array([25.7, 20.1, -11.5])
    pressure = np.array([780.0, 910.0, 520.0])
    u, v, ok = model_wind(run, when.timestamp(), lat, lon, pressure)
    assert ok.all()
    step = 7.5
    assert u == pytest.approx(linear_u(step, pressure, lat, lon), abs=0.02)  # exact in ln p for u
    assert v == pytest.approx(linear_v(step, pressure, lat, lon), abs=0.02)


def test_satellite_winds__points_outside_the_crop_or_levels_are_not_compared(levels):
    run = load_run(levels, INIT)
    when = (INIT + timedelta(hours=8)).timestamp()
    lat = np.array([60.0, 80.0, 60.0, 60.0, 60.0])
    lon = np.array([25.0, 25.0, 50.0, 25.0, 25.0])
    pressure = np.array([800.0, 800.0, 800.0, 300.0, 990.0])
    _, _, ok = model_wind(run, when, lat, lon, pressure)
    assert ok.tolist() == [True, False, False, False, False]
    _, _, late = model_wind(
        run, (INIT + timedelta(hours=20)).timestamp(), lat[:1], lon[:1], pressure[:1]
    )
    assert late.tolist() == [False]


def test_satellite_winds__run_choice_follows_the_upload_times(tmp_path):
    store = LevelStore(tmp_path / "levels")
    previous = INIT - timedelta(hours=12)
    store.write_run(
        previous,
        run_frame(
            previous,
            {step: previous + timedelta(hours=7.5) for step in (15, 18, 21, 24)},
            linear_u,
            linear_v,
        ),
    )
    store.write_run(
        INIT,
        run_frame(
            INIT,
            {
                6: INIT + timedelta(hours=7.5),
                9: INIT + timedelta(hours=7.9),
                12: INIT + timedelta(hours=8.3),
            },
            linear_u,
            linear_v,
        ),
    )
    slot = INIT + timedelta(hours=7)  # valid time inside both runs
    # the 00 UTC run is not covering 07:00 (steps start at 06 but 06 and 09 were uploaded later)
    cache: dict = {}
    before = select_run(store, slot, INIT + timedelta(hours=7.6), CFG, cache)
    assert before is not None and before.init == previous
    after = select_run(store, slot, INIT + timedelta(hours=8.0), CFG, cache)
    assert after is not None and after.init == INIT
    none = select_run(store, slot, INIT - timedelta(days=3), CFG, {})
    assert none is None


def vectors_frame(
    slot: datetime, ingested: datetime, n: int, run: RunFields, offset: float = 2.0
) -> pl.DataFrame:
    rng = np.random.default_rng(1)
    lat = rng.uniform(56.0, 68.0, n)
    lon = rng.uniform(20.0, 30.0, n)
    pressure = rng.uniform(610.0, 900.0, n)
    u, v, ok = model_wind(run, slot.timestamp(), lat, lon, pressure)
    assert ok.all()
    speed = np.hypot(u, v) + offset
    scale = speed / np.hypot(u, v)
    return pl.DataFrame(
        {
            "slot_utc": [slot] * n,
            "ingested_utc": [ingested] * n,
            "product_id": ["p"] * n,
            "channel": [10] * n,
            "lat": lat,
            "lon": lon,
            "pressure_hpa": pressure,
            "speed": speed,
            "direction": [270.0] * n,
            "u": u * scale,
            "v": v * scale,
            "qi1": [90.0] * n,
            "qi2": [90.0] * n,
        },
        schema=VECTOR_SCHEMA,
    )


def test_satellite_winds__departure_is_the_known_offset_and_needs_enough_vectors(levels):
    run = load_run(levels, INIT)
    slot = INIT + timedelta(hours=8)
    frame = vectors_frame(slot, slot + timedelta(minutes=45), 400, run)
    compared, used = slot_departures(frame, slot, levels, AMV, CFG, {})
    assert used is not None and used.init == INIT and compared["compared"].all()
    summary = summarise(compared, AMV, CFG)
    finland = summary.filter((pl.col("box") == "finland") & (pl.col("layer") == "mid"))
    assert finland.height == 1
    assert finland["bias_ms"][0] == pytest.approx(2.0, abs=1e-3)  # speed offset by construction
    assert finland["rmse_ms"][0] == pytest.approx(
        2.0, abs=1e-3
    )  # same direction: vector offset = speed offset
    few = summarise(compare_slot(frame.head(10), run, slot), AMV, CFG)
    assert few.is_empty()


def test_satellite_winds__poor_quality_and_implausible_vectors_are_not_compared(levels):
    run = load_run(levels, INIT)
    slot = INIT + timedelta(hours=8)
    frame = vectors_frame(slot, slot + timedelta(minutes=45), 100, run)
    frame = frame.with_columns(
        pl.when(pl.int_range(pl.len()) < 30).then(40.0).otherwise(pl.col("qi1")).alias("qi1"),
        pl.when(pl.int_range(pl.len()).is_between(30, 39))
        .then(150.0)
        .otherwise(pl.col("speed"))
        .alias("speed"),
    )
    compared, _ = slot_departures(frame, slot, levels, AMV, CFG, {})
    assert compared.height == 60


def test_satellite_winds__series_are_written_for_slots_with_a_model_run(tmp_path, levels):
    run = load_run(levels, INIT)
    store = Store(tmp_path / "data", load_catalog(ROOT / "config" / "catalog.yaml"))
    vectors = VectorStore(tmp_path / "data" / "amv")
    good = INIT + timedelta(hours=8)
    vectors.write(good, vectors_frame(good, good + timedelta(minutes=45), 300, run))
    orphan = INIT + timedelta(days=5)  # no model run covers it
    vectors.write(
        orphan,
        vectors_frame(good, orphan + timedelta(minutes=45), 50, run).with_columns(
            pl.lit(orphan).dt.cast_time_unit("us").alias("slot_utc")
        ),
    )
    result = run_departures(
        store,
        vectors,
        levels,
        AMV,
        CFG,
        start=INIT,
        end=INIT + timedelta(days=10),
        now=INIT + timedelta(days=11),
    )
    assert result.slots == 1 and result.no_run == 1 and result.skipped_slots == [orphan]
    bias = store.read("amv_dep_bias_mid")
    assert (
        set(bias["entity_id"]) >= {"finland"} and bias["issued_at_utc"].null_count() == bias.height
    )
    assert bias["value"].mean() == pytest.approx(2.0, abs=1e-3)
    assert set(store.read("amv_dep_rmse_mid")["source_id"]) == {"dep-rmse-mid"}


# --------------------------------------------------------------------------- collector


class FakeClient:
    """Serves synthetic indexes and messages; steps beyond `uploaded_steps` do not exist yet."""

    def __init__(self, uploaded_steps: set[int]) -> None:
        self.uploaded_steps = uploaded_steps
        self.messages = 0

    def step_index(self, init: datetime, step_h: int) -> StepIndex | None:
        if step_h not in self.uploaded_steps:
            return None
        entries = [
            {
                "param": p,
                "levtype": "pl",
                "type": "fc",
                "levelist": str(level),
                "_offset": 0,
                "_length": 1,
            }
            for p in ("u", "v")
            for level in (1000, *LEVELS, 300)
        ] + [{"param": "u", "levtype": "sfc", "type": "fc", "_offset": 0, "_length": 1}]
        return StepIndex(entries=entries, uploaded_at=init + timedelta(hours=7, minutes=step_h))

    def message(self, init, step_h, entry) -> bytes:
        self.messages += 1
        return b"x"


def fake_decode(monkeypatch):
    monkeypatch.setattr(
        "tuulivahti.sources.ecmwf_levels.decode_message",
        lambda raw: global_grid(lambda lat, lon: lat + lon),
    )


def test_satellite_winds__collector_stores_steps_and_resumes_when_the_rest_is_uploaded(
    tmp_path, monkeypatch
):
    fake_decode(monkeypatch)
    store = LevelStore(tmp_path / "levels")
    client = FakeClient({6, 9})
    collector = LevelCollector(client, CFG, store)  # type: ignore[arg-type]
    assert collector.ensure_run(INIT) is False
    first = store.read_run(INIT)
    assert sorted({int((v - INIT).total_seconds() // 3600) for v in first["valid_utc"]}) == [6, 9]
    assert client.messages == 2 * len(LEVELS) * 2  # u and v at five levels for two steps
    assert first["issued_at_utc"].min() == INIT + timedelta(hours=7, minutes=6)
    assert set(first["level_hpa"]) == set(LEVELS)
    client.uploaded_steps = set(CFG.steps_h)
    before = client.messages
    assert collector.ensure_run(INIT) is True
    assert client.messages - before == 2 * len(LEVELS) * (len(CFG.steps_h) - 2)  # only new steps
    assert store.read_run(INIT).height == len(CFG.steps_h) * len(LEVELS) * 25 * 55


def test_satellite_winds__collector_picks_configured_runs_only():
    collector = LevelCollector(FakeClient(set()), CFG, LevelStore(Path("unused")))  # type: ignore[arg-type]
    runs = collector.candidate_runs(
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2026, 12, 3, tzinfo=UTC),
        datetime(2026, 12, 2, 13, tzinfo=UTC),
    )
    assert [r.strftime("%d%H") for r in runs] == ["0100", "0112", "0200", "0212"]


def test_satellite_winds__missing_level_message_is_an_error(tmp_path, monkeypatch):
    fake_decode(monkeypatch)
    index = StepIndex(
        entries=[{"param": "u", "levtype": "pl", "type": "fc", "levelist": "850"}], uploaded_at=INIT
    )
    assert (
        find_level_entry(index, "u", 850) is not None and find_level_entry(index, "v", 850) is None
    )

    class Sparse(FakeClient):
        def step_index(self, init, step_h):
            return index

    collector = LevelCollector(Sparse(set()), CFG, LevelStore(tmp_path / "levels"))  # type: ignore[arg-type]
    with pytest.raises(SourceError):
        collector.ensure_run(INIT)
