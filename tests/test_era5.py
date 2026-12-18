"""ERA5 CDS plugin: sampling and update policy (no network)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from conftest import CATALOG_YAML, utc
from tuulivahti.config import Era5Config, IngestConfig
from tuulivahti.data.catalog import CatalogEntry
from tuulivahti.data.events import EventStore
from tuulivahti.data.store import Store
from tuulivahti.ops import run_update
from tuulivahti.sources.ecmwf import Grid
from tuulivahti.sources.era5 import (
    CdsRetrieve,
    Era5Plugin,
    _months_in_window,
    fields_to_rows,
    wind_speed,
)
from tuulivahti.sources.registry import Plugins

ENTRY_10 = CatalogEntry.model_validate(
    {
        "key": "era5_wind10",
        "source": "cds",
        "source_id": "era5",
        "unit": "m/s",
        "resolution_s": 3600,
        "backfill_start": "2018-01-01",
        "not_as_of": True,
    }
)


def _constant_grid(value: float) -> Grid:
    values = np.full((3, 3), value, dtype=float)
    return Grid(values=values, lat0=61.0, lon0=24.0, dlat=-0.25, dlon=0.25, global_lon=False)


def test_wind_speed_hypot() -> None:
    assert wind_speed(3.0, 4.0) == pytest.approx(5.0)


def test_fields_to_rows_samples_parks() -> None:
    ts = utc(2024, 6, 1, 12)
    parks = pl.DataFrame(
        {"park_id": ["park_a"], "lat": [61.0], "lon": [24.0]},
    )
    fields = {
        (ts, "10u"): _constant_grid(3.0),
        (ts, "10v"): _constant_grid(4.0),
    }
    rows = fields_to_rows(
        parks,
        fields,
        entry=ENTRY_10,
        u_name="10u",
        v_name="10v",
        start=ts,
        end=ts + timedelta(hours=2),
        ingested_at=utc(2026, 1, 1),
    )
    assert len(rows) == 1
    assert rows[0]["entity_id"] == "park_a"
    assert rows[0]["value"] == pytest.approx(5.0)
    assert rows[0]["issued_at_utc"] is None


def test_months_in_window_splits_days() -> None:
    start = utc(2024, 1, 30)
    end = utc(2024, 2, 2)
    groups = _months_in_window(start, end)
    assert groups == [("2024", "01", ["30", "31"]), ("2024", "02", ["01"])]


def test_era5_fetch_uses_cached_grib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tuulivahti.data.catalog import load_catalog

    path = tmp_path / "catalog.yaml"
    path.write_text(CATALOG_YAML)
    catalog = load_catalog(path)
    parks = pl.DataFrame({"park_id": ["p1"], "lat": [61.0], "lon": [24.0]})
    ts = utc(2024, 3, 15, 6)
    grids = [(ts, "100u", _constant_grid(6.0)), (ts, "100v", _constant_grid(8.0))]

    def fake_iter(path: Path):
        yield from grids

    monkeypatch.setattr("tuulivahti.sources.era5.iter_grib_messages", fake_iter)

    calls: list[tuple[str, dict, str]] = []

    def fake_retrieve(dataset: str, request: dict, target: str) -> None:
        calls.append((dataset, request, target))
        Path(target).write_bytes(b"stub")

    client = CdsRetrieve(
        url="https://example.test/api",
        key="test-key",
        cache_dir=tmp_path / "cache",
        retrieve_fn=fake_retrieve,
    )
    plugin = Era5Plugin(catalog, client, Era5Config(), parks)
    frame = plugin.fetch("era5_wind100", utc(2024, 3, 15), utc(2024, 3, 16))
    assert frame.height == 1
    assert frame["value"][0] == pytest.approx(10.0)
    assert len(calls) == 1

    frame2 = plugin.fetch("era5_wind100", utc(2024, 3, 15), utc(2024, 3, 16))
    assert frame2.height == 1
    assert len(calls) == 1


def test_update_skips_not_as_of(tmp_path: Path) -> None:
    from tuulivahti.data.catalog import load_catalog

    path = tmp_path / "catalog.yaml"
    path.write_text(CATALOG_YAML)
    catalog = load_catalog(path)
    store = Store(tmp_path / "data", catalog)
    event_store = EventStore(store.data_dir, catalog)
    plugins = Plugins(available={}, unavailable={})

    class Stub:
        name = "cds"

        def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
            raise AssertionError("fetch should not run for not_as_of keys")

        def snapshot(self, key: str) -> pl.DataFrame:
            raise AssertionError("snapshot")

        def licence(self):
            raise AssertionError

    plugins.available["cds"] = Stub()  # type: ignore[assignment]
    from tuulivahti.ops import UpdateState

    state = UpdateState(tmp_path / "state")
    report = run_update(
        catalog,
        store,
        event_store,
        plugins,
        state,
        IngestConfig(),
        now=utc(2026, 12, 15),
        keys=["era5_wind100"],
        force=True,
    )
    assert report.outcomes[0].status == "skipped"
    assert "backfill" in report.outcomes[0].detail
