"""Horizon combination: per lead, persistence plus weighted differences of the open forecasts.

Purpose: for each lead, one forecast of national wind production that is more accurate than the
better of the two open forecasts at that lead (persistence of measured production and Fingrid's
day-ahead forecast). The weights say how far each forecast moves the anchor, and they are
learned only from earlier months.
Inputs: a table with one row per (cycle, lead, target interval) holding `persistence_mw`, the
input forecasts (`p50_mw` for TV-KF, `bg_curve_mw`, `fg_da_mw`), the measured `actual_mw`,
`capacity_mw`, `lead_min`, `target_start_utc` and `issued_at_utc`; the configuration `BlendConfig`.
Outputs: `LeadFit` per lead (weights, rows used, the training window, or the reason it is
unavailable) and the combined forecast `blend_mw` per row (null where a lead or an input is
missing; never zero).
Explained in: openspec/changes/m7-horizon-models/explainer.md (How it works, D2-D4) and
docs/verification.md (V20, addendum on the window and ridge).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import polars as pl

from tuulivahti.config import BlendConfig

PERSISTENCE = "persistence_mw"
INPUT_COLUMNS: dict[str, str] = {
    "tv-kf": "p50_mw",
    "bg-curve": "bg_curve_mw",
    "fg-da": "fg_da_mw",
}


class BlendError(ValueError):
    """The combination cannot be built from the given inputs (configuration or table)."""


def shift_months(moment: datetime, months: int) -> datetime:
    """First instant of the month `months` after (or before) the month that starts at `moment`."""
    index = moment.year * 12 + moment.month - 1 + months
    return moment.replace(year=index // 12, month=index % 12 + 1, day=1)


def usable_targets(frame: pl.DataFrame, month_start: datetime, cfg: BlendConfig) -> pl.DataFrame:
    """Rows whose measured interval was published before `month_start` (the training rule).

    An interval is known at its end plus the observation lag, so it is usable when
    `target_start + interval + lag <= month_start`. Rows are not used before the window starts.
    """
    known_by = pl.col("target_start_utc") + pl.duration(
        minutes=cfg.interval_min + cfg.observation_lag_min
    )
    window_start = shift_months(month_start, -cfg.train_months)
    return frame.filter((pl.col("target_start_utc") >= window_start) & (known_by <= month_start))


@dataclass(frozen=True)
class LeadFit:
    """Weights of one lead, or the reason it has none."""

    lead_min: int
    inputs: tuple[str, ...] = ()
    weights: tuple[float, ...] = ()
    n_rows: int = 0
    train_from: datetime | None = None
    train_until: datetime | None = None
    unavailable_reason: str | None = None

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None


def fit_weights(
    persistence: np.ndarray,
    forecasts: Mapping[str, np.ndarray],
    actual: np.ndarray,
    ridge: float,
) -> np.ndarray:
    """Ridge least squares of (actual - persistence) on (forecast - persistence), one weight each.

    The penalty is `ridge` times the mean diagonal of the Gram matrix, so it is relative to the
    scale of the inputs. Without any spread in the inputs the weights are zero (the combination is
    persistence).
    """
    names = list(forecasts)
    x = np.column_stack([forecasts[name] - persistence for name in names])
    y = actual - persistence
    gram = x.T @ x
    scale = float(np.mean(np.diag(gram))) if names else 0.0
    if scale <= 0.0:
        return np.zeros(len(names))
    gram = gram + ridge * scale * np.eye(len(names))
    return np.linalg.solve(gram, x.T @ y)


def combine(
    persistence: np.ndarray,
    forecasts: Mapping[str, np.ndarray],
    weights: np.ndarray,
    capacity: np.ndarray,
) -> np.ndarray:
    """Persistence plus the weighted differences, limited to 0 and the capacity."""
    names = list(forecasts)
    shift = np.zeros_like(persistence, dtype=float)
    for weight, name in zip(weights, names, strict=True):
        shift = shift + weight * (forecasts[name] - persistence)
    return np.clip(persistence + shift, 0.0, capacity)


def fit_lead(
    frame: pl.DataFrame, lead_min: int, month_start: datetime, cfg: BlendConfig
) -> LeadFit:
    """Fit the weights of one lead on the training rows before `month_start`."""
    if not cfg.inputs:
        raise BlendError("at least one input forecast is needed")
    unknown = [name for name in cfg.inputs if name not in INPUT_COLUMNS]
    if unknown:
        raise BlendError(f"unknown inputs in config: {unknown}")
    rows = usable_targets(frame, month_start, cfg).filter(pl.col("lead_min") == lead_min)
    columns = [PERSISTENCE, "actual_mw", *(INPUT_COLUMNS[name] for name in cfg.inputs)]
    rows = rows.drop_nulls(columns)
    if rows.height < cfg.min_rows:
        return LeadFit(
            lead_min=lead_min,
            n_rows=rows.height,
            unavailable_reason=f"{rows.height} training rows, {cfg.min_rows} required",
        )
    forecasts = {name: rows[INPUT_COLUMNS[name]].to_numpy() for name in cfg.inputs}
    weights = fit_weights(
        rows[PERSISTENCE].to_numpy(), forecasts, rows["actual_mw"].to_numpy(), cfg.ridge
    )
    return LeadFit(
        lead_min=lead_min,
        inputs=tuple(cfg.inputs),
        weights=tuple(float(w) for w in weights),
        n_rows=rows.height,
        train_from=rows["target_start_utc"].min(),
        train_until=month_start,
    )


def fit_month(frame: pl.DataFrame, month_start: datetime, cfg: BlendConfig) -> dict[int, LeadFit]:
    """Fit every configured lead for the month that starts at `month_start`."""
    return {lead: fit_lead(frame, lead, month_start, cfg) for lead in cfg.leads_min}


def apply(frame: pl.DataFrame, fits: Mapping[int, LeadFit]) -> pl.DataFrame:
    """Add `blend_mw` to every row using the weights of its lead.

    A missing input makes the row null (NaN propagates through the sum), and a lead without
    weights gives null for all its rows, so a gap is never read as zero.
    """
    parts: list[pl.DataFrame] = []
    for lead, fit in fits.items():
        layer = frame.filter(pl.col("lead_min") == lead)
        if layer.is_empty():
            continue
        if not fit.available:
            parts.append(layer.with_columns(pl.lit(None, dtype=pl.Float64).alias("blend_mw")))
            continue
        values = combine(
            layer[PERSISTENCE].cast(pl.Float64).to_numpy(),
            {n: layer[INPUT_COLUMNS[n]].cast(pl.Float64).to_numpy() for n in fit.inputs},
            np.asarray(fit.weights),
            layer["capacity_mw"].cast(pl.Float64).to_numpy(),
        )
        parts.append(layer.with_columns(pl.Series("blend_mw", values, nan_to_null=True)))
    if not parts:
        return frame.with_columns(pl.lit(None, dtype=pl.Float64).alias("blend_mw"))
    return pl.concat(parts)


__all__ = [
    "BlendError",
    "INPUT_COLUMNS",
    "LeadFit",
    "PERSISTENCE",
    "apply",
    "combine",
    "fit_lead",
    "fit_month",
    "fit_weights",
    "shift_months",
    "usable_targets",
]
