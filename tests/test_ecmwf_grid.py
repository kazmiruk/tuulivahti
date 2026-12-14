"""ECMWF grid cache (M1): prune and crop without network."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np

from tuulivahti.config import EcmwfGridConfig
from tuulivahti.sources.ecmwf import Grid
from tuulivahti.sources.ecmwf_grid import GridStore, crop_to_long


def test_ecmwf_grid__prune_oldest_first(tmp_path) -> None:
    store = GridStore(tmp_path)
    store.root.mkdir(parents=True, exist_ok=True)
    for hour in (0, 6, 12):
        init = datetime(2026, 1, 1, hour, tzinfo=UTC)
        store.path_for(init).write_bytes(b"x" * 1000)
    removed = store.prune(max_bytes=2500)
    assert removed == 1000
    assert len(store.runs()) == 2


def test_ecmwf_grid__crop_to_long_shape() -> None:
    cfg = EcmwfGridConfig.model_validate(
        {"box": {"lat": [-90.0, 90.0], "lon": [-180.0, 180.0]}, "stride": 1}
    )
    values = np.arange(40, dtype=float).reshape(5, 8)
    grid = Grid(values=values, lat0=90.0, lon0=180.0, dlat=-45.0, dlon=45.0, global_lon=True)
    init = datetime(2026, 1, 1, tzinfo=UTC)
    frame = crop_to_long(
        grid,
        cfg,
        init=init,
        valid=init,
        issued=init,
        param="10u",
        level_hpa=None,
    )
    assert frame.height > 0
    assert set(frame.columns) >= {"lat", "lon", "value", "param"}
