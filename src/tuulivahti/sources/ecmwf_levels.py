"""ECMWF pressure-level winds as a coarse regional crop, for the satellite departures.

Purpose: the model wind at the pressure and position of each satellite wind vector is needed to say
how far the observation departs from the model. The full 3-D fields are too large to keep, so the
messages of u and v at a few pressure levels are downloaded, decoded, cut to the region and thinned
to a 1 degree grid, and stored once per run.
Inputs: `config/levels.yaml`, the public bucket (via `EcmwfClient`, same rate limiter as the surface
collector), the time to look back from.
Outputs: `cache/ecmwf_levels/<YYYYMMDDHH>.parquet` with `init_utc`, `issued_at_utc` (upload time of
the step's file), `valid_utc`, `level_hpa`, `lat`, `lon`, `u`, `v`; `LevelStore.read_run`.
How: per step the JSON index is read once, then only the u and v messages of the wanted levels are
downloaded by byte range. A run whose first step is not uploaded yet is left for the next call.
Explained in: openspec/changes/m6-demo-prototype/design.md (D10), docs/sources.md (ECMWF Open Data).
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from tuulivahti.config import LevelsConfig
from tuulivahti.sources.base import SourceError
from tuulivahti.sources.ecmwf import EcmwfClient, Grid, StepIndex, decode_message

log = logging.getLogger("tuulivahti.ecmwf_levels")

UTC_TS = pl.Datetime("us", "UTC")
LEVEL_SCHEMA: dict[str, pl.DataType] = {
    "init_utc": UTC_TS,
    "issued_at_utc": UTC_TS,
    "valid_utc": UTC_TS,
    "level_hpa": pl.Int16(),
    "lat": pl.Float32(),
    "lon": pl.Float32(),
    "u": pl.Float32(),
    "v": pl.Float32(),
}
RUN_STEP = timedelta(hours=6)


def find_level_entry(index: StepIndex, param: str, level_hpa: int) -> dict[str, Any] | None:
    """The pressure-level forecast message of `param` (`u` or `v`) at `level_hpa`."""
    for entry in index.entries:
        if (
            entry.get("param") == param
            and entry.get("levtype") == "pl"
            and entry.get("type") == "fc"
            and str(entry.get("levelist")) == str(level_hpa)
        ):
            return entry
    return None


def crop_grid(grid: Grid, cfg: LevelsConfig) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Latitudes, longitudes (−180..180) and values of the thinned regional crop.

    Every `stride`-th grid index is kept, counted from the first point of the field (which is the
    pole and the antimeridian for the global 0.25 degree grid, so whole degrees stay whole).
    """
    nj, ni = grid.values.shape
    lat = grid.lat0 + np.arange(nj) * grid.dlat
    lon = ((grid.lon0 + np.arange(ni) * grid.dlon + 180.0) % 360.0) - 180.0
    south, north = cfg.box.lat
    west, east = cfg.box.lon
    rows = np.flatnonzero((lat >= south) & (lat <= north) & (np.arange(nj) % cfg.stride == 0))
    cols = np.flatnonzero((lon >= west) & (lon <= east) & (np.arange(ni) % cfg.stride == 0))
    if rows.size < 2 or cols.size < 2:
        raise SourceError("the crop box holds fewer than two grid points")
    # sort ascending by latitude and longitude so that downstream arrays are regular
    order_lat, order_lon = np.argsort(lat[rows]), np.argsort(lon[cols])
    rows, cols = rows[order_lat], cols[order_lon]
    return lat[rows], lon[cols], grid.values[np.ix_(rows, cols)]


class LevelStore:
    """Parquet cache of the crops, one file per model run."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path_for(self, init: datetime) -> Path:
        return self.root / f"{init:%Y%m%d%H}.parquet"

    def has(self, init: datetime) -> bool:
        return self.path_for(init).is_file()

    def read_run(self, init: datetime) -> pl.DataFrame:
        path = self.path_for(init)
        return pl.read_parquet(path) if path.is_file() else pl.DataFrame(schema=LEVEL_SCHEMA)

    def write_run(self, init: datetime, frame: pl.DataFrame) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path_for(init)
        tmp = target.with_name(target.name + f".tmp{os.getpid()}")
        frame.select(list(LEVEL_SCHEMA)).write_parquet(tmp, compression="zstd")
        os.replace(tmp, target)

    def runs(self) -> list[datetime]:
        if not self.root.is_dir():
            return []
        return sorted(
            datetime.strptime(p.stem, "%Y%m%d%H").replace(tzinfo=UTC)
            for p in self.root.glob("??????????.parquet")
        )


class LevelCollector:
    """Downloads and stores the crops of model runs."""

    def __init__(self, client: EcmwfClient, cfg: LevelsConfig, store: LevelStore) -> None:
        self.client = client
        self.cfg = cfg
        self.store = store

    def candidate_runs(self, start: datetime, end: datetime, now: datetime) -> list[datetime]:
        """Runs of the configured hours initialised in `[start, end)` and not after `now`."""
        current = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        current -= timedelta(hours=current.hour % 6)
        last = min(end.astimezone(UTC), now)
        runs = []
        while current < last:
            if current >= start and current.hour in self.cfg.run_hours:
                runs.append(current)
            current += RUN_STEP
        return runs

    def ensure_run(self, init: datetime) -> bool:
        """Store the wanted steps of a run; True when the run is complete.

        Steps already stored are kept; a step whose index is not uploaded yet ends the call (later
        steps are uploaded later) and the run stays incomplete until the next call.
        """
        cached = self.store.read_run(init)
        done = {int((v - init).total_seconds() // 3600) for v in cached["valid_utc"].unique()}
        frames = [cached] if not cached.is_empty() else []
        complete = True
        for step in self.cfg.steps_h:
            if step in done:
                continue
            index = self.client.step_index(init, step)
            if index is None:
                complete = False
                break
            frames.append(self._step_frame(init, step, index))
            self.store.write_run(init, pl.concat(frames))
        return complete

    def _step_frame(self, init: datetime, step: int, index: StepIndex) -> pl.DataFrame:
        pieces = []
        valid = init + timedelta(hours=step)
        for level in self.cfg.levels_hpa:
            fields: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
            for param in ("u", "v"):
                entry = find_level_entry(index, param, level)
                if entry is None:
                    raise SourceError(f"run {init:%Y%m%d%H} step {step}: no {param} at {level} hPa")
                fields[param] = crop_grid(
                    decode_message(self.client.message(init, step, entry)), self.cfg
                )
            lat, lon, u = fields["u"]
            lat_v, lon_v, v = fields["v"]
            if not (np.array_equal(lat, lat_v) and np.array_equal(lon, lon_v)):
                raise SourceError("u and v are on different grids")
            mesh_lat, mesh_lon = np.meshgrid(lat, lon, indexing="ij")
            n = u.size
            pieces.append(
                pl.DataFrame(
                    {
                        "init_utc": [init] * n,
                        "issued_at_utc": [index.uploaded_at] * n,
                        "valid_utc": [valid] * n,
                        "level_hpa": [level] * n,
                        "lat": mesh_lat.ravel(),
                        "lon": mesh_lon.ravel(),
                        "u": u.ravel(),
                        "v": v.ravel(),
                    },
                    schema=LEVEL_SCHEMA,
                )
            )
        return pl.concat(pieces)

    def collect(self, start: datetime, end: datetime, now: datetime) -> tuple[int, int]:
        """Fetch the missing runs of a period; returns (runs complete, runs incomplete)."""
        complete = incomplete = 0
        for init in self.candidate_runs(start, end, now):
            if self.ensure_run(init):
                complete += 1
            else:
                incomplete += 1
                log.info("run %s is not complete upstream yet", init.isoformat())
        return complete, incomplete
