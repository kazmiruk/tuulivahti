"""Satellite departures: how far Meteosat wind vectors are from the ECMWF wind at the same place.

Purpose: compare every accepted atmospheric motion vector with the model wind at its own position,
pressure and time, and summarise the differences per box and layer, so that the satellite wind can
be shown next to the model and tested as a second observation.
Inputs: the vector store (one parquet per 30-minute slot), the pressure-level crops of
`sources/ecmwf_levels.py`, `config/amv.yaml` (boxes, layers, quality limit) and
`config/levels.yaml`.
Outputs: per vector the model wind (`compare_slot`), and per slot, box and layer the mean speed
difference (observation minus model) and the root mean square vector difference, written as the
series `amv_dep_bias_*` and `amv_dep_rmse_*` (`run_departures`).
As-of rule: the model run used for a slot is the newest one whose files for both bracketing valid
times were uploaded no later than the time the vectors became available (`ingested_utc`).
Explained in: openspec/changes/m6-demo-prototype/design.md (D10) and explainer.md (How it works).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl

from tuulivahti.config import AmvConfig, LevelsConfig
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.data.store import Store
from tuulivahti.data.vectors import VectorStore
from tuulivahti.sources.ecmwf_levels import LevelStore
from tuulivahti.sources.eumetsat import LAYERS, box_filter, layer_filter

log = logging.getLogger("tuulivahti.departures")

SLOT = timedelta(minutes=30)
MAX_RUN_AGE = timedelta(hours=36)
KEYS = {"bias": "amv_dep_bias_{layer}", "rmse": "amv_dep_rmse_{layer}"}


@dataclass
class RunFields:
    """One model run as regular arrays `[time, level, lat, lon]` of u and v (m/s)."""

    init: datetime
    valid_s: np.ndarray  # epoch seconds, ascending
    issued_s: np.ndarray  # epoch seconds of the upload of each valid time's file
    levels_hpa: np.ndarray  # descending
    lat: np.ndarray  # ascending
    lon: np.ndarray  # ascending
    u: np.ndarray = field(repr=False)
    v: np.ndarray = field(repr=False)


def load_run(store: LevelStore, init: datetime) -> RunFields | None:
    """The crops of one run as arrays, or `None` when absent or irregular."""
    frame = store.read_run(init)
    if frame.is_empty():
        return None
    frame = frame.sort("valid_utc", pl.col("level_hpa") * -1, "lat", "lon")
    valid = frame["valid_utc"].unique(maintain_order=True)
    levels = frame["level_hpa"].unique(maintain_order=True).to_numpy().astype(float)
    lat = np.sort(frame["lat"].unique().to_numpy().astype(float))
    lon = np.sort(frame["lon"].unique().to_numpy().astype(float))
    shape = (valid.len(), levels.size, lat.size, lon.size)
    if frame.height != int(np.prod(shape)):
        log.warning(
            "run %s is irregular (%d rows, expected %d)", init, frame.height, np.prod(shape)
        )
        return None
    issued = frame.group_by("valid_utc", maintain_order=True).agg(pl.col("issued_at_utc").max())
    return RunFields(
        init=init,
        valid_s=valid.dt.epoch("s").to_numpy().astype(float),
        issued_s=issued["issued_at_utc"].dt.epoch("s").to_numpy().astype(float),
        levels_hpa=levels,
        lat=lat,
        lon=lon,
        u=frame["u"].to_numpy().astype(float).reshape(shape),
        v=frame["v"].to_numpy().astype(float).reshape(shape),
    )


def bracket(run: RunFields, when_s: float) -> tuple[int, float] | None:
    """Index of the earlier valid time around `when_s` and the weight of the later one."""
    valid = run.valid_s
    if when_s < valid[0] or when_s > valid[-1]:
        return None
    k = min(int(np.searchsorted(valid, when_s, side="right")) - 1, valid.size - 2)
    return k, float((when_s - valid[k]) / (valid[k + 1] - valid[k]))


def select_run(
    store: LevelStore,
    slot: datetime,
    cutoff: datetime,
    cfg: LevelsConfig,
    cache: dict[datetime, RunFields | None],
) -> RunFields | None:
    """Newest run that covers `slot` with files uploaded by `cutoff` (as-of rule)."""
    when_s = slot.timestamp()
    start = cutoff.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    start -= timedelta(hours=start.hour % 6)
    init = start
    while cutoff - init <= MAX_RUN_AGE:
        if init.hour in cfg.run_hours and store.has(init):
            if init not in cache:
                cache[init] = load_run(store, init)
            run = cache[init]
            if run is not None:
                found = bracket(run, when_s)
                if found is not None:
                    k = found[0]
                    if (
                        run.issued_s[k] <= cutoff.timestamp()
                        and run.issued_s[k + 1] <= cutoff.timestamp()
                    ):
                        return run
        init -= timedelta(hours=6)
    return None


def model_wind(
    run: RunFields, when_s: float, lat: np.ndarray, lon: np.ndarray, pressure_hpa: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Model u, v and a mask of valid comparisons at positions, pressures and one time.

    Linear in time between valid times, bilinear in position, linear in log-pressure between levels.
    Points outside the crop or outside the pressure range of the levels are not compared.
    """
    found = bracket(run, when_s)
    n = lat.size
    if found is None or n == 0:
        return np.full(n, np.nan), np.full(n, np.nan), np.zeros(n, dtype=bool)
    k, wt = found
    ok = (
        (lat >= run.lat[0])
        & (lat <= run.lat[-1])
        & (lon >= run.lon[0])
        & (lon <= run.lon[-1])
        & (pressure_hpa >= run.levels_hpa.min())
        & (pressure_hpa <= run.levels_hpa.max())
    )
    fi = np.interp(lat, run.lat, np.arange(run.lat.size))
    fj = np.interp(lon, run.lon, np.arange(run.lon.size))
    asc_levels = run.levels_hpa[::-1]  # ascending pressure
    fl_asc = np.interp(
        np.log(np.clip(pressure_hpa, 1e-3, None)), np.log(asc_levels), np.arange(asc_levels.size)
    )
    fl = (asc_levels.size - 1) - fl_asc  # index into the descending level axis
    i0 = np.clip(np.floor(fi).astype(int), 0, run.lat.size - 2)
    j0 = np.clip(np.floor(fj).astype(int), 0, run.lon.size - 2)
    l0 = np.clip(np.floor(fl).astype(int), 0, run.levels_hpa.size - 2)
    wi, wj, wl = fi - i0, fj - j0, fl - l0
    out = []
    for field_ in (run.u, run.v):
        total = np.zeros(n)
        for dt, wdt in ((0, 1 - wt), (1, wt)):
            for dl, wdl in ((0, 1 - wl), (1, wl)):
                for di, wdi in ((0, 1 - wi), (1, wi)):
                    for dj, wdj in ((0, 1 - wj), (1, wj)):
                        total += wdt * wdl * wdi * wdj * field_[k + dt, l0 + dl, i0 + di, j0 + dj]
        out.append(np.where(ok, total, np.nan))
    return out[0], out[1], ok


def accepted(vectors: pl.DataFrame, amv: AmvConfig, cfg: LevelsConfig) -> pl.DataFrame:
    """Vectors fit for comparison: finite, quality at or above the limit, plausible speed."""
    return vectors.filter(
        (
            pl.col("pressure_hpa").is_finite() & pl.col("u").is_finite() & pl.col("v").is_finite()
        ).fill_null(False)
        & (pl.col("qi1").fill_nan(None) >= amv.qi_min).fill_null(False)
        & (pl.col("speed").fill_nan(None) <= cfg.max_speed_ms).fill_null(False)
    )


def compare_slot(vectors: pl.DataFrame, run: RunFields | None, slot: datetime) -> pl.DataFrame:
    """Add `model_u`, `model_v` and `compared` to accepted vectors (null/False without a run)."""
    if run is None or vectors.is_empty():
        return vectors.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("model_u"),
            pl.lit(None, dtype=pl.Float64).alias("model_v"),
            pl.lit(False).alias("compared"),
        )
    u, v, ok = model_wind(
        run,
        slot.timestamp(),
        vectors["lat"].to_numpy().astype(float),
        vectors["lon"].to_numpy().astype(float),
        vectors["pressure_hpa"].to_numpy().astype(float),
    )
    return vectors.with_columns(
        pl.Series("model_u", np.where(ok, u, np.nan)).fill_nan(None),
        pl.Series("model_v", np.where(ok, v, np.nan)).fill_nan(None),
        pl.Series("compared", ok),
    )


def summarise(compared: pl.DataFrame, amv: AmvConfig, cfg: LevelsConfig) -> pl.DataFrame:
    """Per box and layer: n, mean speed difference, RMS vector difference (n >= min_vectors)."""
    rows = []
    usable = compared.filter(pl.col("compared"))
    if usable.is_empty():
        return pl.DataFrame(
            schema={
                "box": pl.String,
                "layer": pl.String,
                "n": pl.Int64,
                "bias_ms": pl.Float64,
                "rmse_ms": pl.Float64,
            }
        )
    usable = usable.with_columns(
        (
            pl.col("speed").cast(pl.Float64)
            - (pl.col("model_u") ** 2 + pl.col("model_v") ** 2).sqrt()
        ).alias("dspeed"),
        ((pl.col("u") - pl.col("model_u")) ** 2 + (pl.col("v") - pl.col("model_v")) ** 2).alias(
            "dvec2"
        ),
    )
    for layer in LAYERS:
        in_layer = usable.filter(layer_filter(layer, amv))
        for name, box in amv.boxes.items():
            part = in_layer.filter(box_filter(box))
            if part.height >= cfg.min_vectors:
                rows.append(
                    {
                        "box": name,
                        "layer": layer,
                        "n": part.height,
                        "bias_ms": float(part["dspeed"].mean()),
                        "rmse_ms": float(part["dvec2"].mean() ** 0.5),
                    }
                )
    return pl.DataFrame(
        rows,
        schema={
            "box": pl.String,
            "layer": pl.String,
            "n": pl.Int64,
            "bias_ms": pl.Float64,
            "rmse_ms": pl.Float64,
        },
    )


@dataclass
class DepartureResult:
    slots: int = 0
    no_run: int = 0
    rows: int = 0
    skipped_slots: list[datetime] = field(default_factory=list)


def departure_rows(summary: pl.DataFrame, slot: datetime, ingested_at: datetime) -> pl.DataFrame:
    rows = []
    for item in summary.iter_rows(named=True):
        for kind, column in (("bias", "bias_ms"), ("rmse", "rmse_ms")):
            rows.append(
                {
                    "key": KEYS[kind].format(layer=item["layer"]),
                    "entity_id": item["box"],
                    "ts_start_utc": slot,
                    "ts_end_utc": slot + SLOT,
                    "value": float(item[column]),
                    "unit": "m/s",
                    "resolution_s": int(SLOT.total_seconds()),
                    "issued_at_utc": None,
                    "source": "tuulivahti",
                    "source_id": f"dep-{kind}-{item['layer']}",
                    "quality_flag": None,
                    "ingested_at_utc": ingested_at,
                }
            )
    if not rows:
        return pl.DataFrame(schema=SERIES_SCHEMA)
    return normalize_frame(pl.DataFrame(rows, schema=SERIES_SCHEMA))


def slot_departures(
    vectors: pl.DataFrame,
    slot: datetime,
    levels: LevelStore,
    amv: AmvConfig,
    cfg: LevelsConfig,
    cache: dict[datetime, RunFields | None],
    *,
    cutoff: datetime | None = None,
) -> tuple[pl.DataFrame, RunFields | None]:
    """Accepted vectors of a slot with the model wind of the as-of run attached.

    The cutoff defaults to the time the vectors became available.
    """
    use = accepted(vectors, amv, cfg)
    if cutoff is None and not vectors.is_empty():
        cutoff = vectors["ingested_utc"].min()
    run = select_run(levels, slot, cutoff, cfg, cache) if cutoff is not None else None
    return compare_slot(use, run, slot), run


def run_departures(
    store: Store,
    vectors: VectorStore,
    levels: LevelStore,
    amv: AmvConfig,
    cfg: LevelsConfig,
    *,
    start: datetime,
    end: datetime,
    now: datetime,
) -> DepartureResult:
    """Compute and store the departure series for every vector slot in `[start, end)`."""
    result = DepartureResult()
    cache: dict[datetime, RunFields | None] = {}
    slots = sorted(
        {
            datetime.strptime(path.stem, "%Y%m%dT%H%M").replace(tzinfo=UTC)
            for path in (vectors.root.glob("*/*.parquet") if vectors.root.is_dir() else [])
        }
    )
    batch: list[pl.DataFrame] = []
    for slot in (s for s in slots if start <= s < end):
        frame = vectors.read_slot(slot)
        if frame.is_empty():
            continue
        compared, run = slot_departures(frame, slot, levels, amv, cfg, cache)
        if run is None:
            result.no_run += 1
            result.skipped_slots.append(slot)
            continue
        result.slots += 1
        rows = departure_rows(summarise(compared, amv, cfg), slot, now)
        result.rows += rows.height
        if not rows.is_empty():
            batch.append(rows)
        if len(cache) > 6:  # keep memory bounded: runs are visited in time order
            for key in sorted(cache)[:-4]:
                del cache[key]
        if len(batch) >= 500:
            store.upsert(pl.concat(batch))
            batch = []
    if batch:
        store.upsert(pl.concat(batch))
    return result
