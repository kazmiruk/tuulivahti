"""Jobs of the horizon combination: replay over the archive and the live cycle.

Purpose: read the nowcast forecasts written by `engine/job.py` and the store (measured production
at 15 minutes, Fingrid's day-ahead forecast), fit the per-lead weights of `engine/blend.py` on
earlier months only, and write the scored forecasts and the fitted weights.
Inputs: `data/nowcast/forecasts/*.parquet` (M6 replay or live rows), the store series
`wind_actual_15m` and `wind_fcst_fg_da`, `config/blend.yaml`.
Outputs: `data/nowcast/blend/forecasts.parquet` (one row per cycle, lead and target with
`blend_mw` and `fit_month`) and `data/nowcast/blend/fits.parquet` (one row per fit month and lead).
Explained in: openspec/changes/m7-horizon-models/explainer.md (How it works) and design.md (D3-D5).
"""

from __future__ import annotations

from pathlib import Path

import polars as pl

from tuulivahti.config import BlendConfig
from tuulivahti.data.store import Store
from tuulivahti.engine import blend
from tuulivahti.engine.job import read_forecasts

ACTUAL_KEY = "wind_actual_15m"
DAY_AHEAD_KEY = "wind_fcst_fg_da"
INTERVAL_S = 900


def _inputs(store: Store, directory: Path, cfg: BlendConfig) -> pl.DataFrame:
    """Forecast rows of the leads in `cfg` joined with the measured and day-ahead values."""
    forecasts = read_forecasts(directory).filter(pl.col("lead_min").is_in(cfg.leads_min))
    actual = (
        store.read(ACTUAL_KEY)
        .filter(pl.col("resolution_s") == INTERVAL_S)
        .select(
            pl.col("ts_start_utc").alias("target_start_utc"),
            pl.col("value").alias("actual_mw"),
        )
    )
    day_ahead = (
        store.read(DAY_AHEAD_KEY)
        .select(
            pl.col("ts_start_utc").alias("target_start_utc"),
            pl.col("value").alias("fg_da_mw"),
            pl.col("issued_at_utc").alias("fg_issued_at_utc"),
        )
        .sort("fg_issued_at_utc")
    )
    return blend.join_inputs(forecasts, actual, day_ahead)


def replay_blend(store: Store, directory: Path, cfg: BlendConfig) -> dict[str, int]:
    """Recompute the combination for every replay cycle and replace the stored blend."""
    frame = _inputs(store, directory, cfg)
    scored, fits = blend.replay(frame, cfg)
    target = directory / "blend"
    target.mkdir(parents=True, exist_ok=True)
    scored.write_parquet(target / "forecasts.parquet", compression="zstd")
    fits.write_parquet(target / "fits.parquet", compression="zstd")
    return {
        "rows": scored.height,
        "fits": fits.height,
        "available_fits": int(fits.filter(pl.col("available")).height)
        if not fits.is_empty()
        else 0,
    }


def live_blend(store: Store, directory: Path, cfg: BlendConfig) -> dict[str, int]:
    """Score the cycles of the newest issue month with weights fitted before that month.

    Earlier months already stored are kept; the newest month is replaced, so a cycle that arrives
    later in the month is scored with the same weights as the cycles before it.
    """
    frame = _inputs(store, directory, cfg)
    if frame.is_empty():
        return {"rows": 0, "fits": 0, "available_fits": 0}
    newest = frame["issued_at_utc"].dt.truncate("1mo").max()
    part, fits = blend.apply_month(frame, newest, cfg)
    target = directory / "blend"
    target.mkdir(parents=True, exist_ok=True)
    path = target / "forecasts.parquet"
    if path.exists():
        kept = pl.read_parquet(path).filter(pl.col("fit_month") != newest)
        part = pl.concat([kept, part.select(kept.columns)], how="diagonal_relaxed")
    part.write_parquet(path, compression="zstd")
    records = [blend._fit_record(newest, fit) for fit in fits.values()]
    fits_path = target / "fits.parquet"
    fit_frame = pl.from_dicts(records, infer_schema_length=None)
    if fits_path.exists():
        old = pl.read_parquet(fits_path).filter(pl.col("fit_month") != newest)
        fit_frame = pl.concat([old, fit_frame], how="diagonal_relaxed")
    fit_frame.write_parquet(fits_path, compression="zstd")
    return {
        "rows": part.height,
        "fits": len(fits),
        "available_fits": sum(1 for fit in fits.values() if fit.available),
    }
