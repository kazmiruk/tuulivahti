"""Nowcast jobs: replay over the archive, live cycles, scoring and storage of the results.

Purpose: connect the store to the filter. `replay` recomputes every forecast cycle since the
start of the weather-model archive with monthly refits; `live` computes the cycles since the last
stored one with the newest fit; `score` compares the forecasts with the measured production, the
plain background and persistence on the same intervals.
Inputs: the series store (ECMWF 100 m wind, production, capacity, Fingrid day-ahead forecast),
`config/nowcast.yaml`, `config/ecmwf.yaml` (point shares).
Outputs under `<data>/nowcast/`: `forecasts/<YYYY-MM>.parquet` (all leads, P10/P50/P90 and the
baselines, `replay` flag), `fits.json` (curve knots and parameters of each monthly refit),
`metrics.parquet` (error by lead, variant and period), and the median forecasts at the leads in
`store_leads_min` as store series `nowcast_tvkf`, `nowcast_bgcurve` and `nowcast_persist` for
settlement.
Explained in: openspec/changes/m6-demo-prototype/explainer.md and design.md (D3-D6).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tuulivahti.config import EcmwfConfig, NowcastConfig
from tuulivahti.data.schema import SERIES_SCHEMA
from tuulivahti.data.store import Store
from tuulivahti.engine.background import fleet_speed_table, sweep_background
from tuulivahti.engine.curve import PowerCurve
from tuulivahti.engine.nowcast import (
    INTERVAL_S,
    MID_S,
    MonthFit,
    Observations,
    add_months,
    build_observations,
    capacity_at,
    empty_forecasts,
    epoch,
    forecast_cycles,
    run_replay,
)

log = logging.getLogger("tuulivahti.nowcast")

VARIANTS = {
    "tv-kf": "p50_mw",
    "bg-curve": "bg_curve_mw",
    "persistence": "persistence_mw",
    "fg-da": "fg_da_mw",
}
STORE_KEYS = {
    "nowcast_tvkf": "p50_mw",
    "nowcast_bgcurve": "bg_curve_mw",
    "nowcast_persist": "persistence_mw",
}
STORE_SOURCE_IDS = {
    "nowcast_tvkf": "tv-kf-p50",
    "nowcast_bgcurve": "bg-curve",
    "nowcast_persist": "persistence",
}


@dataclass
class Inputs:
    cycles_s: np.ndarray
    bg_future: np.ndarray
    bg_obs: np.ndarray
    obs: Observations
    capacity_cycle: np.ndarray


def floor_cycle(moment: datetime, cfg: NowcastConfig) -> int:
    step = cfg.cycle_minutes * 60
    return int(moment.timestamp()) // step * step


def load_inputs(
    store: Store,
    cfg: NowcastConfig,
    ecmwf: EcmwfConfig,
    *,
    first_cycle_s: int,
    last_cycle_s: int,
) -> Inputs:
    """Read the store and compute the background for every cycle in `[first, last]`."""
    shares = {point.id: point.share for point in ecmwf.points}
    table = fleet_speed_table(store.read("ecmwf_u100"), store.read("ecmwf_v100"), shares)
    actual, capacity = store.read(cfg.observation_key), store.read(cfg.capacity_key)
    obs = build_observations(actual, capacity, min_rows=cfg.min_rows_per_interval)
    step = cfg.cycle_minutes * 60
    cycles = np.arange(first_cycle_s, last_cycle_s + 1, step, dtype=np.int64)
    lead_s = np.array([m * 60 for m in cfg.leads_min], dtype=np.int64)
    # Observation i becomes usable at the first cycle at or after its availability time.
    avail = obs.available_s(cfg.observation_lag_s)
    obs_cycle = np.searchsorted(cycles, avail, side="left")
    bg_future, bg_obs = sweep_background(
        table, cycles, lead_s + MID_S, obs.start_s + MID_S, obs_cycle
    )
    return Inputs(cycles, bg_future, bg_obs, obs, capacity_at(capacity, cycles))


# ---------------------------------------------------------------------- fits on disk


def fit_to_json(fit: MonthFit) -> dict[str, object]:
    return {
        "month": fit.month.isoformat(),
        "tau_min": fit.tau_s / 60.0,
        "sigma_y": fit.sigma_y,
        "sigma_clim": fit.sigma_clim,
        "train_pairs": fit.train_pairs,
        "tune_mae": fit.tune_mae,
        "tune_mae_background": fit.tune_mae_background,
        "curve_wind": fit.curve.wind.tolist(),
        "curve_share": fit.curve.share.tolist(),
        "curve_samples": fit.curve.samples,
    }


def fit_from_json(item: dict[str, object]) -> MonthFit:
    return MonthFit(
        month=date.fromisoformat(str(item["month"])),
        curve=PowerCurve(
            np.array(item["curve_wind"], float),
            np.array(item["curve_share"], float),
            int(item.get("curve_samples", 0)),  # type: ignore[arg-type]
        ),
        tau_s=float(item["tau_min"]) * 60.0,  # type: ignore[arg-type]
        sigma_y=float(item["sigma_y"]),  # type: ignore[arg-type]
        sigma_clim=float(item["sigma_clim"]),  # type: ignore[arg-type]
        train_pairs=int(item["train_pairs"]),  # type: ignore[arg-type]
        tune_mae=dict(item["tune_mae"]),  # type: ignore[arg-type]
        tune_mae_background=float(item["tune_mae_background"]),  # type: ignore[arg-type]
    )


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=1))
    os.replace(tmp, path)


def read_fits(directory: Path) -> list[MonthFit]:
    path = directory / "fits.json"
    if not path.is_file():
        return []
    return [fit_from_json(item) for item in json.loads(path.read_text())]


def write_month_files(directory: Path, forecasts: pl.DataFrame, *, replace_all: bool) -> None:
    """One parquet file per issue month; a replay replaces everything, live appends."""
    target = directory / "forecasts"
    target.mkdir(parents=True, exist_ok=True)
    if replace_all:
        for old in target.glob("*.parquet"):
            old.unlink()
    if forecasts.is_empty():
        return
    months = forecasts.with_columns(
        pl.col("issued_at_utc").dt.strftime("%Y-%m").alias("_month")
    ).partition_by("_month", as_dict=True)
    for (month,), part in months.items():
        path = target / f"{month}.parquet"
        part = part.drop("_month")
        if path.exists() and not replace_all:
            old = pl.read_parquet(path)
            first = part["issued_at_utc"].min()
            part = pl.concat([old.filter(pl.col("issued_at_utc") < first), part])
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        part.sort("issued_at_utc", "lead_min").write_parquet(tmp, compression="zstd")
        os.replace(tmp, path)


def read_forecasts(directory: Path) -> pl.DataFrame:
    files = sorted((directory / "forecasts").glob("*.parquet"))
    return pl.concat([pl.read_parquet(f) for f in files]) if files else empty_forecasts()


# ---------------------------------------------------------------------- store series


def series_rows(
    forecasts: pl.DataFrame, cfg: NowcastConfig, now: datetime
) -> dict[str, pl.DataFrame]:
    """Median forecasts at the store leads in the canonical schema, one frame per store key."""
    chosen = forecasts.filter(pl.col("lead_min").is_in(cfg.store_leads_min))
    out: dict[str, pl.DataFrame] = {}
    for key, column in STORE_KEYS.items():
        part = chosen.drop_nulls(column)
        if part.is_empty():
            out[key] = pl.DataFrame(schema=SERIES_SCHEMA)
            continue
        out[key] = pl.DataFrame(
            {
                "key": [key] * part.height,
                "entity_id": ["FI"] * part.height,
                "ts_start_utc": part["target_start_utc"],
                "ts_end_utc": part["target_start_utc"] + timedelta(seconds=INTERVAL_S),
                "value": part[column],
                "unit": ["MW"] * part.height,
                "resolution_s": [INTERVAL_S] * part.height,
                "issued_at_utc": part["issued_at_utc"],
                "source": ["tuulivahti"] * part.height,
                "source_id": [STORE_SOURCE_IDS[key]] * part.height,
                "quality_flag": pl.Series(
                    ["replay" if flag else None for flag in part["replay"]], dtype=pl.String
                ),
                "ingested_at_utc": [now] * part.height,
            },
            schema=SERIES_SCHEMA,
        )
    return out


# ---------------------------------------------------------------------- scoring


def score(
    forecasts: pl.DataFrame,
    actual_15m: pl.DataFrame,
    fg_da: pl.DataFrame,
    *,
    holdout_start: date | None,
) -> pl.DataFrame:
    """Error in MW by lead, variant and period on the intervals where every variant exists.

    Periods: `all` (every replay month) and `holdout` (from `holdout_start`, never tuned on).
    The coverage row reports the share of actuals inside P10..P90.
    """
    if forecasts.is_empty():
        return pl.DataFrame()
    actual = actual_15m.filter(pl.col("resolution_s") == INTERVAL_S).select(
        pl.col("ts_start_utc").alias("target_start_utc"), pl.col("value").alias("actual_mw")
    )
    day_ahead = (
        fg_da.sort("issued_at_utc")
        .group_by("ts_start_utc")
        .agg(pl.col("value").last().alias("fg_da_mw"))
        .rename({"ts_start_utc": "target_start_utc"})
    )
    joined = (
        forecasts.join(actual, on="target_start_utc", how="inner")
        .join(day_ahead, on="target_start_utc", how="left")
        .drop_nulls(["actual_mw", "p50_mw", "bg_curve_mw", "persistence_mw", "fg_da_mw"])
    )
    periods: dict[str, pl.DataFrame] = {"all": joined}
    if holdout_start is not None:
        cut = datetime(holdout_start.year, holdout_start.month, holdout_start.day, tzinfo=UTC)
        periods["holdout"] = joined.filter(pl.col("issued_at_utc") >= cut)
    rows: list[pl.DataFrame] = []
    for period, data in periods.items():
        if data.is_empty():
            continue
        for variant, column in VARIANTS.items():
            error = pl.col(column) - pl.col("actual_mw")
            rows.append(
                data.group_by("lead_min")
                .agg(
                    pl.len().alias("n"),
                    error.abs().mean().alias("mae_mw"),
                    (error**2).mean().sqrt().alias("rmse_mw"),
                    error.mean().alias("bias_mw"),
                    pl.col("actual_mw").mean().alias("mean_actual_mw"),
                )
                .with_columns(pl.lit(variant).alias("variant"), pl.lit(period).alias("period"))
            )
        rows.append(
            data.group_by("lead_min")
            .agg(
                pl.len().alias("n"),
                (
                    (pl.col("actual_mw") >= pl.col("p10_mw"))
                    & (pl.col("actual_mw") <= pl.col("p90_mw"))
                )
                .mean()
                .alias("coverage_p10_p90"),
            )
            .with_columns(pl.lit("tv-kf band").alias("variant"), pl.lit(period).alias("period"))
        )
    return pl.concat(rows, how="diagonal").sort("period", "variant", "lead_min")


# ---------------------------------------------------------------------- jobs


@dataclass
class JobSummary:
    cycles: int
    rows: int
    months_fitted: int
    note: str = ""


def holdout_start(cfg: NowcastConfig, last_cycle_s: int) -> date | None:
    if cfg.holdout_months <= 0:
        return None
    last = datetime.fromtimestamp(last_cycle_s, UTC).date()
    return add_months(date(last.year, last.month, 1), -(cfg.holdout_months - 1))


def replay_job(
    store: Store,
    directory: Path,
    cfg: NowcastConfig,
    ecmwf: EcmwfConfig,
    *,
    now: datetime,
    write_store: bool = True,
) -> JobSummary:
    """Recompute every cycle from the replay start to the last cycle with data."""
    last = floor_cycle(now, cfg)
    first = epoch(cfg.replay_start)
    inputs = load_inputs(store, cfg, ecmwf, first_cycle_s=first, last_cycle_s=last)
    result = run_replay(
        cfg=cfg,
        cycles_s=inputs.cycles_s,
        bg_future=inputs.bg_future,
        bg_obs=inputs.bg_obs,
        obs=inputs.obs,
        capacity_cycle=inputs.capacity_cycle,
    )
    forecasts = result.forecasts
    write_month_files(directory, forecasts, replace_all=True)
    write_json(directory / "fits.json", [fit_to_json(fit) for fit in result.fits])
    metrics = score(
        forecasts,
        store.read("wind_actual_15m"),
        store.read("wind_fcst_fg_da"),
        holdout_start=holdout_start(cfg, last),
    )
    if not metrics.is_empty():
        metrics.write_parquet(directory / "metrics.parquet")
    if write_store:
        _write_series(store, forecasts, cfg, now)
    return JobSummary(inputs.cycles_s.size, forecasts.height, len(result.fits))


def live_job(
    store: Store,
    directory: Path,
    cfg: NowcastConfig,
    ecmwf: EcmwfConfig,
    *,
    now: datetime,
    history_days: int = 3,
    write_store: bool = True,
) -> JobSummary:
    """Forecast the cycles since the newest stored one, with the newest monthly fit."""
    fits = read_fits(directory)
    if not fits:
        return JobSummary(0, 0, 0, "no fit yet: run `vahti nowcast --replay` first")
    fit = max(fits, key=lambda item: item.month)
    last = floor_cycle(now, cfg)
    stored = read_forecasts(directory)
    step = cfg.cycle_minutes * 60
    newest = (
        int(stored["issued_at_utc"].max().timestamp()) if not stored.is_empty() else last - step
    )
    first_new = min(newest + step, last)
    warm = first_new - history_days * 86400
    inputs = load_inputs(store, cfg, ecmwf, first_cycle_s=warm, last_cycle_s=last)
    lo = int(np.searchsorted(inputs.cycles_s, first_new, side="left"))
    forecasts = forecast_cycles(
        fit,
        cfg=cfg,
        cycles_s=inputs.cycles_s,
        lo=lo,
        hi=inputs.cycles_s.size,
        lead_s=np.array([m * 60 for m in cfg.leads_min], dtype=np.int64),
        bg_future=inputs.bg_future,
        bg_obs=inputs.bg_obs,
        obs=inputs.obs,
        capacity_cycle=inputs.capacity_cycle,
        warm_from=0,
        replay=False,
    )
    write_month_files(directory, forecasts, replace_all=False)
    if write_store:
        _write_series(store, forecasts, cfg, now)
    return JobSummary(inputs.cycles_s.size - lo, forecasts.height, 0, f"fit of {fit.month}")


def _write_series(store: Store, forecasts: pl.DataFrame, cfg: NowcastConfig, now: datetime) -> None:
    for key, frame in series_rows(forecasts, cfg, now).items():
        if frame.is_empty():
            continue
        result = store.upsert(frame)
        log.info("store %s rows=%d inserted=%d", key, result.rows_in, result.inserted)
