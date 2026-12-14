"""ECMWF open data (IFS 0.25 degree, AWS mirror): client and source plugin.

Purpose: collect the model's 100 m and 10 m wind and 2 m temperature at a few points in Finland,
live (four runs a day) and from the archive, with the time each model file became available,
so that a background wind can be used without leaking information from the future (V3).
Inputs: `config/ecmwf.yaml` (stream, steps, parameters, sampling points), the public bucket
`ecmwf-forecasts` (no key), the catalogue entries of source `ecmwf` (`source_id` = parameter
short name such as `100u`).
Outputs: `EcmwfPlugin.fetch` returning canonical forecast rows per point and parameter. One row
is the instantaneous field valid at `ts_start_utc`; its interval is the step spacing.
`issued_at_utc` is the upload time of the model file (`Last-Modified` of its index), so no row is
dated before the object existed.
How: per step one small JSON-lines index (`<run>-<step>h-oper-fc.index`) gives the byte range of
each message; only the needed messages are downloaded with an HTTP `Range` request, decoded with
ecCodes and interpolated bilinearly to the points. Each run is stored once as a parquet file in
the cache directory, so every key and every re-run reuses it. Requests are sequential through a
shared rate limiter and HTTP 503 (SlowDown) is retried with a growing pause.
Explained in: openspec/changes/m6-demo-prototype/design.md (D1) and specs/ecmwf-open-data/spec.md;
facts in docs/sources.md (ECMWF Open Data) and docs/verification.md (V3).
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import polars as pl

from tuulivahti.config import EcmwfConfig, EcmwfPoint
from tuulivahti.data.asof import apply_issue_rule
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.sources.base import LicenceInfo, SourceError, SourceUnavailable
from tuulivahti.sources.ratelimit import RateLimiter

log = logging.getLogger("tuulivahti.ecmwf")

DAILY_LIMIT = 200_000  # requests per 24 h we allow ourselves (the bucket publishes no limit)
RUN_STEP = timedelta(hours=6)


def ecmwf_limiter(state_dir: Path, cfg: EcmwfConfig) -> RateLimiter:
    """The limiter every ECMWF caller on this machine shares (state under `state_dir`)."""
    return RateLimiter(
        Path(state_dir) / "ecmwf_ratelimit.json",
        min_interval_s=cfg.min_interval_s,
        daily_limit=DAILY_LIMIT,
        stop_fraction=0.95,
    )


# ------------------------------------------------------------------ geometry


@dataclass(frozen=True)
class Grid:
    """A decoded regular lat/lon field and the geometry needed to interpolate it."""

    values: np.ndarray  # shape (nj, ni)
    lat0: float
    lon0: float
    dlat: float  # signed: negative when rows run from north to south
    dlon: float  # signed
    global_lon: bool

    def sample(self, lat: float, lon: float) -> float:
        """Bilinear interpolation at (lat, lon); longitude wraps around on global grids."""
        nj, ni = self.values.shape
        y = (lat - self.lat0) / self.dlat
        if not -1e-9 <= y <= nj - 1 + 1e-9:
            raise SourceError(f"point latitude {lat} is outside the decoded field")
        x = (lon - self.lon0) / self.dlon
        if self.global_lon:
            x %= ni
        j0 = min(max(int(math.floor(y)), 0), nj - 1)
        j1 = min(j0 + 1, nj - 1)
        i0 = int(math.floor(x)) % ni
        i1 = (i0 + 1) % ni if self.global_lon else min(i0 + 1, ni - 1)
        fy, fx = y - j0, x - math.floor(x)
        v = self.values
        top = v[j0, i0] * (1 - fx) + v[j0, i1] * fx
        bottom = v[j1, i0] * (1 - fx) + v[j1, i1] * fx
        return float(top * (1 - fy) + bottom * fy)


def decode_message(raw: bytes) -> Grid:
    """Decode one GRIB message (regular lat/lon) into a `Grid`."""
    import eccodes  # imported lazily: the C library is only needed when data are decoded

    handle = eccodes.codes_new_from_message(raw)
    try:
        if eccodes.codes_get(handle, "gridType") != "regular_ll":
            raise SourceError("only regular_ll grids are supported")
        ni = int(eccodes.codes_get(handle, "Ni"))
        nj = int(eccodes.codes_get(handle, "Nj"))
        di = float(eccodes.codes_get(handle, "iDirectionIncrementInDegrees"))
        dj = float(eccodes.codes_get(handle, "jDirectionIncrementInDegrees"))
        lat0 = float(eccodes.codes_get(handle, "latitudeOfFirstGridPointInDegrees"))
        lon0 = float(eccodes.codes_get(handle, "longitudeOfFirstGridPointInDegrees"))
        north_to_south = not int(eccodes.codes_get(handle, "jScansPositively"))
        west_to_east = not int(eccodes.codes_get(handle, "iScansNegatively"))
        values = np.asarray(eccodes.codes_get_values(handle), dtype=float).reshape(nj, ni)
    finally:
        eccodes.codes_release(handle)
    return Grid(
        values=values,
        lat0=lat0,
        lon0=lon0,
        dlat=-dj if north_to_south else dj,
        dlon=di if west_to_east else -di,
        global_lon=abs(ni * di - 360.0) < 1e-6,
    )


# ------------------------------------------------------------------ client


@dataclass(frozen=True)
class StepIndex:
    """The messages of one forecast step and the time the file became available."""

    entries: list[dict[str, Any]]
    uploaded_at: datetime


def run_prefix(cfg: EcmwfConfig, init: datetime) -> str:
    return f"{init:%Y%m%d}/{init:%H}z/{cfg.stream}/{init:%Y%m%d%H}0000"


class EcmwfClient:
    """Thin client for the public bucket: index files and byte ranges, with polite retries."""

    def __init__(
        self,
        cfg: EcmwfConfig,
        limiter: RateLimiter,
        *,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = cfg
        self.limiter = limiter
        self._http = http or httpx.Client(timeout=120)
        self._sleep = sleep

    def _get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response | None:
        """GET with sequential pacing; `None` when the object does not exist (HTTP 404)."""
        delay = self.cfg.backoff_s
        for attempt in range(1, self.cfg.max_attempts + 1):
            self.limiter.acquire()
            try:
                response = self._http.get(url, headers=headers or {})
            except httpx.TransportError as exc:
                reason = f"network error ({type(exc).__name__})"
            else:
                if response.status_code in (200, 206):
                    return response
                if response.status_code == 404:
                    return None
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise SourceError(f"ECMWF mirror: HTTP {response.status_code} for {url}")
                reason = f"HTTP {response.status_code}"
            if attempt == self.cfg.max_attempts:
                raise SourceUnavailable(f"ECMWF mirror: {reason} after {attempt} attempts")
            log.warning("retry in %.0f s (%s, attempt %d)", delay, reason, attempt)
            self._sleep(delay)
            delay = min(delay * 2, self.cfg.backoff_max_s)
        raise AssertionError("unreachable")  # pragma: no cover

    def step_index(self, init: datetime, step_h: int) -> StepIndex | None:
        """The index of one step, or `None` when the step is not uploaded yet."""
        url = f"{self.cfg.base_url}/{run_prefix(self.cfg, init)}-{step_h}h-oper-fc.index"
        response = self._get(url)
        if response is None:
            return None
        stamp = response.headers.get("Last-Modified")
        if not stamp:
            raise SourceError("ECMWF mirror: index without Last-Modified, cannot date the run")
        entries = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        return StepIndex(entries=entries, uploaded_at=parsedate_to_datetime(stamp).astimezone(UTC))

    def message(self, init: datetime, step_h: int, entry: dict[str, Any]) -> bytes:
        """The bytes of one GRIB message, fetched by byte range."""
        url = f"{self.cfg.base_url}/{run_prefix(self.cfg, init)}-{step_h}h-oper-fc.grib2"
        first = int(entry["_offset"])
        last = first + int(entry["_length"]) - 1
        response = self._get(url, {"Range": f"bytes={first}-{last}"})
        if response is None:
            raise SourceError(f"ECMWF mirror: {url} disappeared after its index was read")
        if len(response.content) != int(entry["_length"]):
            raise SourceError(f"ECMWF mirror: short read for {entry.get('param')} step {step_h}")
        return response.content


# ------------------------------------------------------------------ rows


def find_entry(index: StepIndex, param: str) -> dict[str, Any] | None:
    """The surface forecast message of `param` in an index, if present."""
    for entry in index.entries:
        if (
            entry.get("param") == param
            and entry.get("levtype") == "sfc"
            and entry.get("type") == "fc"
        ):
            return entry
    return None


def rows_for_message(
    grid: Grid,
    entry: CatalogEntry,
    points: list[EcmwfPoint],
    *,
    init: datetime,
    step_h: int,
    spacing_s: int,
    uploaded_at: datetime,
    ingested_at: datetime,
) -> pl.DataFrame:
    """One row per point for one decoded message."""
    valid = init + timedelta(hours=step_h)
    n = len(points)
    columns = {
        "key": [entry.key] * n,
        "entity_id": [p.id for p in points],
        "ts_start_utc": [valid] * n,
        "ts_end_utc": [valid + timedelta(seconds=spacing_s)] * n,
        "value": [grid.sample(p.lat, p.lon) for p in points],
        "unit": [entry.unit] * n,
        "resolution_s": [spacing_s] * n,
        "issued_at_utc": [uploaded_at] * n,
        "source": ["ecmwf"] * n,
        "source_id": [entry.source_id] * n,
        "quality_flag": [None] * n,
        "ingested_at_utc": [ingested_at] * n,
    }
    return normalize_frame(pl.DataFrame(columns, schema=SERIES_SCHEMA))


ECMWF_LICENCE = LicenceInfo(
    source="ecmwf",
    licence="Creative Commons Attribution 4.0 (CC BY 4.0), ECMWF open data terms",
    url="https://apps.ecmwf.int/datasets/licences/general/",
    attribution=(
        "Contains modified ECMWF IFS open data (https://www.ecmwf.int/en/forecasts/datasets/"
        "open-data), CC BY 4.0."
    ),
    notes="Fetched from the public AWS mirror; values are interpolated to points.",
)


class EcmwfPlugin:
    """Source plugin for ECMWF open data (catalogue source `ecmwf`)."""

    name = "ecmwf"

    def __init__(
        self,
        catalog: Catalog,
        client: EcmwfClient,
        cfg: EcmwfConfig,
        cache_dir: Path,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.catalog = catalog
        self.client = client
        self.cfg = cfg
        self.cache_dir = Path(cache_dir) / "ecmwf_runs"
        self._clock = clock
        self._entries = {e.source_id: e for e in catalog if e.source == self.name}
        self._unavailable: set[datetime] = set()  # runs seen missing during this process

    # ------------------------------------------------------------ selection

    def candidate_runs(self, start: datetime, end: datetime, now: datetime) -> list[datetime]:
        """Model runs initialised in `[start, end)` and not after `now`, oldest first."""
        start_utc = start.astimezone(UTC)
        first = start_utc.replace(minute=0, second=0, microsecond=0)
        first -= timedelta(hours=first.hour % 6)
        last = min(end.astimezone(UTC), now)
        runs = []
        current = first
        while current < last:
            if current >= start_utc - RUN_STEP and current.hour in self._hours_for(current, now):
                runs.append(current)
            current += RUN_STEP
        return runs

    def _hours_for(self, init: datetime, now: datetime) -> list[int]:
        recent = now - init <= timedelta(hours=self.cfg.recent_hours)
        return self.cfg.run_hours if recent else self.cfg.backfill_run_hours

    def _params_for(self, init: datetime, now: datetime) -> list[str]:
        recent = now - init <= timedelta(hours=self.cfg.recent_hours)
        return self.cfg.params if recent else self.cfg.backfill_params

    # ------------------------------------------------------------ run cache

    def _cache_path(self, init: datetime) -> Path:
        return self.cache_dir / f"{init:%Y%m%d%H}.parquet"

    def _load(self, init: datetime) -> pl.DataFrame:
        path = self._cache_path(init)
        if path.is_file():
            return pl.read_parquet(path)
        return normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))

    def _save(self, init: datetime, frame: pl.DataFrame) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._cache_path(init)
        tmp = path.with_suffix(".tmp")
        frame.write_parquet(tmp)
        os.replace(tmp, path)

    def ensure_run(self, init: datetime, now: datetime) -> pl.DataFrame:
        """Rows of one run for the wanted steps and parameters; downloads only what is missing."""
        cached = self._load(init)
        done = {
            (r["source_id"], int((r["ts_start_utc"] - init).total_seconds() // 3600))
            for r in cached.select("source_id", "ts_start_utc").iter_rows(named=True)
        }
        params = self._params_for(init, now)
        new_frames: list[pl.DataFrame] = []
        ingested_at = self._clock()
        for step in self.cfg.steps_h:
            wanted = [p for p in params if (p, step) not in done and p in self._entries]
            if not wanted or init in self._unavailable:
                continue
            index = self.client.step_index(init, step)
            if index is None:
                if step == self.cfg.steps_h[0]:
                    self._unavailable.add(init)
                    log.info("run %s is not uploaded yet", init.isoformat())
                break  # later steps are uploaded later; try again at the next cycle
            for param in wanted:
                message = find_entry(index, param)
                if message is None:
                    log.warning("run %s step %d: no message for %s", init, step, param)
                    continue
                grid = decode_message(self.client.message(init, step, message))
                new_frames.append(
                    rows_for_message(
                        grid,
                        self._entries[param],
                        self.cfg.points,
                        init=init,
                        step_h=step,
                        spacing_s=self.cfg.step_interval_s,
                        uploaded_at=index.uploaded_at,
                        ingested_at=ingested_at,
                    )
                )
        if new_frames:
            cached = pl.concat([cached, *new_frames])
            self._save(init, cached)
        return cached

    # ------------------------------------------------------------ plugin API

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        """Rows of `key` from the runs initialised in `[start, end)` (all their steps).

        Unlike observations, a forecast's valid times extend beyond the run time, so rows may lie
        after `end`; storing is idempotent per (key, point, valid time, issue time).
        """
        entry = self.catalog.get(key)
        if entry.source != self.name:
            raise SourceError(f"series {key!r} belongs to source {entry.source!r}, not ecmwf")
        now = self._clock()
        frames = []
        for init in self.candidate_runs(start, end, now):
            run = self.ensure_run(init, now)
            frames.append(run.filter(pl.col("key") == key))
        frame = pl.concat(frames) if frames else normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))
        return apply_issue_rule(frame, entry, fetched_at=now)

    def snapshot(self, key: str) -> pl.DataFrame:
        raise SourceError(f"{key} is not a snapshot series; model runs are fetched by time")

    def licence(self) -> LicenceInfo:
        return ECMWF_LICENCE
