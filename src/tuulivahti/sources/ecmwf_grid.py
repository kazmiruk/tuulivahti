"""ECMWF cropped regional grid snapshots and cluster point publish (M1).

Purpose: keep cropped IFS open-data fields for the extended Finland box with ``issued_at_utc`` from
the mirror index (same objects as the ``ecmwf-opendata`` client; we use the GCS mirror, V3). Each
poll is incremental: partial runs resume on the next timer tick.
Inputs: ``config/ecmwf.yaml``, ``config/ecmwf_grid.yaml``, ``EcmwfClient``.
Outputs: ``cache/ecmwf_grid/<YYYYMMDDHH>.parquet``; surface wind/temperature rows at cluster points
in the canonical store.
Reference: openspec/changes/m1-weather-and-fleet/explainer.md; docs/operations.md (VM timers).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tuulivahti.config import EcmwfConfig, EcmwfGridConfig, LevelsConfig
from tuulivahti.data.catalog import Catalog
from tuulivahti.data.schema import normalize_frame
from tuulivahti.data.store import Store
from tuulivahti.sources.ecmwf import (
    EcmwfClient,
    Grid,
    decode_message,
    find_entry,
    rows_for_message,
)
from tuulivahti.sources.ecmwf_levels import crop_grid, find_level_entry

log = logging.getLogger("tuulivahti.ecmwf_grid")

UTC_TS = pl.Datetime("us", "UTC")
GRID_SCHEMA: dict[str, pl.DataType] = {
    "init_utc": UTC_TS,
    "issued_at_utc": UTC_TS,
    "valid_utc": UTC_TS,
    "param": pl.String(),
    "level_hpa": pl.Int16(),
    "lat": pl.Float32(),
    "lon": pl.Float32(),
    "value": pl.Float32(),
}
RUN_STEP = timedelta(hours=6)
STORE_PARAMS = frozenset({"10u", "10v", "100u", "100v", "2t"})


def _levels_proxy(cfg: EcmwfGridConfig) -> LevelsConfig:
    return LevelsConfig(
        version=1,
        levels_hpa=[925, 500],
        run_hours=[0],
        steps_h=[6, 12],
        box=cfg.box,
        stride=cfg.stride,
    )


def crop_to_long(
    grid: Grid,
    cfg: EcmwfGridConfig,
    *,
    init: datetime,
    valid: datetime,
    issued: datetime,
    param: str,
    level_hpa: int | None,
) -> pl.DataFrame:
    """Regional crop of one field as a long table."""
    lat, lon, values = crop_grid(grid, _levels_proxy(cfg))
    mesh_lat, mesh_lon = np.meshgrid(lat, lon, indexing="ij")
    n = values.size
    return pl.DataFrame(
        {
            "init_utc": [init] * n,
            "issued_at_utc": [issued] * n,
            "valid_utc": [valid] * n,
            "param": [param] * n,
            "level_hpa": [level_hpa if level_hpa is not None else -1] * n,
            "lat": mesh_lat.ravel(),
            "lon": mesh_lon.ravel(),
            "value": values.ravel(),
        },
        schema=GRID_SCHEMA,
    )


class GridStore:
    """One parquet per model run under ``cache/ecmwf_grid/``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path_for(self, init: datetime) -> Path:
        return self.root / f"{init:%Y%m%d%H}.parquet"

    def read_run(self, init: datetime) -> pl.DataFrame:
        path = self.path_for(init)
        return pl.read_parquet(path) if path.is_file() else pl.DataFrame(schema=GRID_SCHEMA)

    def write_run(self, init: datetime, frame: pl.DataFrame) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path_for(init)
        tmp = target.with_name(target.name + f".tmp{os.getpid()}")
        frame.select(list(GRID_SCHEMA)).write_parquet(tmp, compression="zstd")
        os.replace(tmp, target)

    def runs(self) -> list[tuple[datetime, Path]]:
        if not self.root.is_dir():
            return []
        out: list[tuple[datetime, Path]] = []
        for path in self.root.glob("??????????.parquet"):
            out.append((datetime.strptime(path.stem, "%Y%m%d%H").replace(tzinfo=UTC), path))
        return sorted(out, key=lambda t: t[0])

    def total_bytes(self) -> int:
        return sum(p.stat().st_size for _, p in self.runs())

    def prune(self, max_bytes: int) -> int:
        """Drop oldest runs until total size is at most ``max_bytes``."""
        removed = 0
        while self.total_bytes() > max_bytes:
            runs = self.runs()
            if not runs:
                break
            _, path = runs[0]
            size = path.stat().st_size
            path.unlink(missing_ok=True)
            removed += size
            log.info("pruned grid cache %s (%d bytes)", path.name, size)
        return removed


@dataclass(frozen=True)
class GridPollResult:
    runs_complete: int
    runs_incomplete: int
    rows_stored: int
    points_inserted: int
    cache_bytes: int
    pruned_bytes: int


class GridCollector:
    """Incremental crop download for configured runs."""

    def __init__(
        self,
        surface_cfg: EcmwfConfig,
        grid_cfg: EcmwfGridConfig,
        client: EcmwfClient,
        grid_store: GridStore,
        catalog: Catalog,
        store: Store,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.surface_cfg = surface_cfg
        self.grid_cfg = grid_cfg
        self.client = client
        self.grid_store = grid_store
        self.catalog = catalog
        self.store = store
        self._clock = clock
        self._entries = {e.source_id: e for e in catalog if e.source == "ecmwf"}

    def candidate_runs(self, start: datetime, end: datetime, now: datetime) -> list[datetime]:
        current = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        current -= timedelta(hours=current.hour % 6)
        last = min(end.astimezone(UTC), now)
        runs: list[datetime] = []
        while current < last:
            if current >= start and current.hour in self.surface_cfg.run_hours:
                runs.append(current)
            current += RUN_STEP
        return runs

    def _done_steps(self, cached: pl.DataFrame, init: datetime) -> set[int]:
        if cached.is_empty():
            return set()
        return {int((v - init).total_seconds() // 3600) for v in cached["valid_utc"].unique()}

    def ensure_run(self, init: datetime, now: datetime) -> tuple[bool, int]:
        """Fetch missing steps and upsert cluster surface points; returns (complete, inserted)."""
        cached = self.grid_store.read_run(init)
        done = self._done_steps(cached, init)
        frames = [cached] if not cached.is_empty() else []
        ingested_at = self._clock()
        points_inserted = 0
        steps = self.surface_cfg.steps_h
        complete = True
        for step in steps:
            if step in done:
                continue
            index = self.client.step_index(init, step)
            if index is None:
                complete = False
                break
            step_frames: list[pl.DataFrame] = []
            point_frames: list[pl.DataFrame] = []
            valid = init + timedelta(hours=step)
            for param in self.grid_cfg.surface_params:
                entry_msg = find_entry(index, param)
                if entry_msg is None:
                    if param in self.grid_cfg.surface_params[:5]:
                        log.warning("run %s step %d: missing surface %s", init, step, param)
                    continue
                grid = decode_message(self.client.message(init, step, entry_msg))
                step_frames.append(
                    crop_to_long(
                        grid,
                        self.grid_cfg,
                        init=init,
                        valid=valid,
                        issued=index.uploaded_at,
                        param=param,
                        level_hpa=None,
                    )
                )
                if param in STORE_PARAMS and param in self._entries:
                    point_frames.append(
                        rows_for_message(
                            grid,
                            self._entries[param],
                            self.surface_cfg.points,
                            init=init,
                            step_h=step,
                            spacing_s=self.surface_cfg.step_interval_s,
                            uploaded_at=index.uploaded_at,
                            ingested_at=ingested_at,
                        )
                    )
            for level in self.grid_cfg.levels_hpa:
                for param in ("u", "v"):
                    entry_msg = find_level_entry(index, param, level)
                    if entry_msg is None:
                        log.warning(
                            "run %s step %d: missing %s at %d hPa",
                            init,
                            step,
                            param,
                            level,
                        )
                        continue
                    grid = decode_message(self.client.message(init, step, entry_msg))
                    step_frames.append(
                        crop_to_long(
                            grid,
                            self.grid_cfg,
                            init=init,
                            valid=valid,
                            issued=index.uploaded_at,
                            param=param,
                            level_hpa=level,
                        )
                    )
            if step_frames:
                frames.append(pl.concat(step_frames))
                self.grid_store.write_run(init, pl.concat(frames))
            if point_frames:
                frame = normalize_frame(pl.concat(point_frames))
                result = self.store.upsert(frame)
                points_inserted += result.inserted
        return complete, points_inserted

    def poll(self, now: datetime | None = None) -> GridPollResult:
        """Poll recent runs, publish points, prune cache."""
        now = now or self._clock()
        start = now - timedelta(hours=self.grid_cfg.poll_hours)
        complete = incomplete = rows_stored = points_inserted = 0
        for init in self.candidate_runs(start, now, now):
            ok, inserted = self.ensure_run(init, now)
            points_inserted += inserted
            run_rows = self.grid_store.read_run(init).height
            rows_stored += run_rows
            if ok:
                complete += 1
            else:
                incomplete += 1
        max_bytes = int(self.grid_cfg.cache_max_gb * 1e9)
        pruned = self.grid_store.prune(max_bytes)
        return GridPollResult(
            runs_complete=complete,
            runs_incomplete=incomplete,
            rows_stored=rows_stored,
            points_inserted=points_inserted,
            cache_bytes=self.grid_store.total_bytes(),
            pruned_bytes=pruned,
        )
