"""Jobs of the horizon combination: replay over the archive and the live cycle.

Purpose: read the nowcast forecasts written by `engine/job.py` and the store (measured production
at 15 minutes, Fingrid's day-ahead forecast), fit the per-lead weights of `engine/blend.py` on
earlier months only, write the scored forecasts and the fitted weights, and store the combination
as series `nowcast_blend` for the settlement variant `fg-da+tv-blend`.
Inputs: `data/nowcast/forecasts/*.parquet` (M6 replay or live rows), the store series
`wind_actual_15m` and `wind_fcst_fg_da`, `config/blend.yaml`.
Outputs: `data/nowcast/blend/forecasts.parquet` (one row per cycle, lead and target with
`blend_mw` and `fit_month`), `data/nowcast/blend/fits.parquet` (one row per fit month and lead),
and the store series `nowcast_blend`.
Explained in: openspec/changes/m7-horizon-models/explainer.md (How it works) and design.md (D3-D5).
"""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from tuulivahti.config import BlendConfig, SettleConfig
from tuulivahti.data.schema import SERIES_SCHEMA
from tuulivahti.data.store import Store
from tuulivahti.engine import blend
from tuulivahti.engine.job import read_forecasts
from tuulivahti.engine.source_eval import Euro
from tuulivahti.settle import to_quarter_hours

log = logging.getLogger(__name__)

ACTUAL_KEY = "wind_actual_15m"
SERIES_KEY = "nowcast_blend"
SERIES_SOURCE_ID = "horizon-blend"
DAY_AHEAD_KEY = "wind_fcst_fg_da"
DAY_AHEAD_PRICE_KEY = "da_price_fi"
IMBALANCE_PRICE_KEY = "imbalance_price"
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


def euro_prices(store: Store) -> pl.DataFrame:
    """Day-ahead and imbalance prices on the quarter-hour grid, as settlement reads them."""

    def quarters(key: str, column: str) -> pl.DataFrame:
        frame = to_quarter_hours(store.read(key))
        frame = frame.unique("ts_start_utc", keep="last", maintain_order=True)
        return frame.select(
            pl.col("ts_start_utc").alias("target_start_utc"), pl.col("value").alias(column)
        )

    return quarters(DAY_AHEAD_PRICE_KEY, "p_da").join(
        quarters(IMBALANCE_PRICE_KEY, "p_imb"), on="target_start_utc", how="inner"
    )


def evaluation_euro(store: Store, cfg: BlendConfig, settle: SettleConfig) -> Euro:
    """Euro rules of the criterion: prices and fee of settlement, the criterion spread of `cfg`."""
    return Euro(
        prices=euro_prices(store),
        fee_eur_per_mwh=settle.fee_eur_per_mwh,
        spread_eur_per_mwh=cfg.criterion_spread_eur_per_mwh,
    )


EVALUATION_FILES = ("evaluation", "ablation", "recommendation")
LIVE_EVAL_FILE = "live_evaluation"


def write_evaluation(
    directory: Path, table: pl.DataFrame, ablation: pl.DataFrame, rec: pl.DataFrame
) -> dict[str, Path]:
    """Store the per-lead evaluation as read-only tables for the API (`data/nowcast/blend/`)."""
    target = directory / "blend"
    target.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, frame in zip(EVALUATION_FILES, (table, ablation, rec), strict=True):
        path = target / f"{name}.parquet"
        frame.write_parquet(path, compression="zstd")
        paths[name] = path
    return paths


def write_live_evaluation(directory: Path, table: pl.DataFrame) -> Path:
    """Store the live MAE table for the API and reports (`data/nowcast/blend/`)."""
    target = directory / "blend"
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{LIVE_EVAL_FILE}.parquet"
    table.write_parquet(path, compression="zstd")
    return path


def replay_blend(
    store: Store, directory: Path, cfg: BlendConfig, *, write_store: bool = True
) -> dict[str, int]:
    """Recompute the combination for every replay cycle and replace the stored blend."""
    frame = _inputs(store, directory, cfg)
    scored, fits = blend.replay(frame, cfg)
    target = directory / "blend"
    target.mkdir(parents=True, exist_ok=True)
    scored.write_parquet(target / "forecasts.parquet", compression="zstd")
    fits.write_parquet(target / "fits.parquet", compression="zstd")
    stored = _store_series(store, scored) if write_store else 0
    return {
        "stored": stored,
        "rows": scored.height,
        "fits": fits.height,
        "available_fits": int(fits.filter(pl.col("available")).height)
        if not fits.is_empty()
        else 0,
    }


def live_blend(
    store: Store, directory: Path, cfg: BlendConfig, *, write_store: bool = True
) -> dict[str, int]:
    """Score the cycles of the newest issue month with weights fitted before that month.

    Earlier months already stored are kept; the newest month is replaced, so a cycle that arrives
    later in the month is scored with the same weights as the cycles before it.
    """
    frame = _inputs(store, directory, cfg)
    if frame.is_empty():
        return {"stored": 0, "rows": 0, "fits": 0, "available_fits": 0}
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
    stored = _store_series(store, part) if write_store else 0
    return {
        "stored": stored,
        "rows": part.height,
        "fits": len(fits),
        "available_fits": sum(1 for fit in fits.values() if fit.available),
    }


def series_frame(scored: pl.DataFrame, now: datetime) -> pl.DataFrame:
    """The scored combination in the store's canonical schema (key `nowcast_blend`)."""
    part = scored.drop_nulls("blend_mw")
    if part.is_empty():
        return pl.DataFrame(schema=SERIES_SCHEMA)
    return pl.DataFrame(
        {
            "key": [SERIES_KEY] * part.height,
            "entity_id": ["FI"] * part.height,
            "ts_start_utc": part["target_start_utc"],
            "ts_end_utc": part["target_start_utc"] + timedelta(seconds=INTERVAL_S),
            "value": part["blend_mw"],
            "unit": ["MW"] * part.height,
            "resolution_s": [INTERVAL_S] * part.height,
            "issued_at_utc": part["issued_at_utc"],
            "source": ["tuulivahti"] * part.height,
            "source_id": [SERIES_SOURCE_ID] * part.height,
            "quality_flag": pl.Series(
                ["replay" if flag else None for flag in part["replay"]], dtype=pl.String
            ),
            "ingested_at_utc": [now] * part.height,
        },
        schema=SERIES_SCHEMA,
    )


def _store_series(store: Store, scored: pl.DataFrame) -> int:
    frame = series_frame(scored, datetime.now(UTC))
    if frame.is_empty():
        return 0
    result = store.upsert(frame)
    log.info("store %s rows=%d inserted=%d", SERIES_KEY, result.rows_in, result.inserted)
    return result.inserted
