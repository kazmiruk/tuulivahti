"""Tests of the horizon combination (openspec/changes/m7-horizon-models, specs horizon-blend).

Synthetic tables only: no store, no network. Each test names the requirement and scenario it covers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from tuulivahti.config import BlendConfig
from tuulivahti.engine.blend import (
    BlendError,
    apply,
    combine,
    fit_lead,
    fit_month,
    fit_weights,
    shift_months,
    usable_targets,
)

START = datetime(2025, 1, 1, tzinfo=UTC)
JULY = datetime(2025, 7, 1, tzinfo=UTC)


def cfg(**overrides: object) -> BlendConfig:
    base: dict[str, object] = {
        "leads_min": [15, 60],
        "inputs": ["tv-kf", "fg-da"],
        "train_months": 6,
        "min_rows": 100,
        "ridge": 0.0,
        "observation_lag_min": 22,
        "interval_min": 15,
    }
    base.update(overrides)
    return BlendConfig.model_validate(base)


def synthetic(
    lead: int,
    kf_weight: float = 0.6,
    fg_weight: float = 0.2,
    days: int = 220,
    seed: int = 3,
    capacity: float = 1000.0,
) -> pl.DataFrame:
    """Targets every 15 minutes for `days` days; actual is an exact combination of the inputs."""
    rng = np.random.default_rng(seed)
    n = days * 96
    starts = [START + timedelta(minutes=15 * i) for i in range(n)]
    persistence = 300 + 200 * rng.random(n)
    kf = persistence + rng.normal(0, 80, n)
    fg = persistence + rng.normal(0, 80, n)
    bg = persistence + rng.normal(0, 80, n)
    actual = persistence + kf_weight * (kf - persistence) + fg_weight * (fg - persistence)
    return pl.DataFrame(
        {
            "lead_min": [lead] * n,
            "target_start_utc": starts,
            "issued_at_utc": [s - timedelta(minutes=lead) for s in starts],
            "persistence_mw": persistence,
            "p50_mw": kf,
            "bg_curve_mw": bg,
            "fg_da_mw": fg,
            "actual_mw": np.clip(actual, 0, capacity),
            "capacity_mw": [capacity] * n,
        }
    )


def test_horizon_blend__identical_inputs_give_persistence() -> None:
    """Spec horizon-blend: Combination form, identical inputs."""
    persistence = np.array([100.0, 500.0, 900.0])
    same = {"tv-kf": persistence.copy(), "fg-da": persistence.copy()}
    weights = fit_weights(persistence, same, persistence + 37.0, ridge=0.001)
    assert np.allclose(weights, 0.0)
    out = combine(persistence, same, weights, np.full(3, 1000.0))
    assert np.allclose(out, persistence)


def test_horizon_blend__output_limits() -> None:
    """Spec horizon-blend: Combination form, output limits."""
    capacity = np.full(2, 950.0)
    above = combine(
        np.array([900.0, 900.0]), {"a": np.array([1000.0, 1000.0])}, np.array([1.0]), capacity
    )
    below = combine(np.array([10.0, 10.0]), {"a": np.array([0.0, 0.0])}, np.array([1.0]), capacity)
    assert np.allclose(above, 950.0)
    assert np.allclose(below, 0.0)


def test_horizon_blend__weights_recover_the_known_combination() -> None:
    """Spec horizon-blend: Combination form (fit on an exact relation, no ridge)."""
    frame = synthetic(lead=15)
    fit = fit_lead(frame, 15, JULY, cfg())
    assert fit.available
    assert fit.inputs == ("tv-kf", "fg-da")
    assert fit.weights == pytest.approx((0.6, 0.2), abs=1e-6)


def test_horizon_blend__weights_per_lead() -> None:
    """Spec horizon-blend: Horizons and leads, weights per lead."""
    frame = pl.concat([synthetic(lead=15, kf_weight=0.9), synthetic(lead=60, kf_weight=0.1)])
    fits = fit_month(frame, JULY, cfg())
    assert fits[15].weights[0] == pytest.approx(0.9, abs=1e-6)
    assert fits[60].weights[0] == pytest.approx(0.1, abs=1e-6)


def test_horizon_blend__lead_without_enough_rows_is_unavailable() -> None:
    """Spec horizon-blend: Horizons and leads, too few rows gives no combination."""
    frame = synthetic(lead=15)
    fit = fit_lead(frame, 15, JULY, cfg(min_rows=10**9))
    assert not fit.available
    assert "required" in (fit.unavailable_reason or "")
    marked = apply(frame.head(50), {15: fit})
    assert marked["blend_mw"].null_count() == marked.height


def test_horizon_blend__training_rows_are_published_before_the_month() -> None:
    """Spec horizon-blend: Weights fitted on earlier data only (publication rule)."""
    lag_cfg = cfg()
    # 15-minute intervals: one starting 45 min before the month is known 8 min before it;
    # one starting 30 min before is known 7 min after it and must not be used
    frame = pl.DataFrame(
        {
            "lead_min": [15, 15],
            "target_start_utc": [JULY - timedelta(minutes=45), JULY - timedelta(minutes=30)],
            "issued_at_utc": [JULY - timedelta(minutes=60), JULY - timedelta(minutes=45)],
            "persistence_mw": [1.0, 1.0],
            "p50_mw": [1.0, 1.0],
            "bg_curve_mw": [1.0, 1.0],
            "fg_da_mw": [1.0, 1.0],
            "actual_mw": [1.0, 1.0],
            "capacity_mw": [10.0, 10.0],
        }
    )
    kept = usable_targets(frame, JULY, lag_cfg)["target_start_utc"].to_list()
    assert kept == [JULY - timedelta(minutes=45)]


def test_horizon_blend__window_is_rolling_over_train_months() -> None:
    """Spec horizon-blend: Weights fitted on earlier data only (rolling window)."""
    frame = synthetic(lead=15)
    fit = fit_lead(frame, 15, JULY, cfg(train_months=2))
    assert fit.train_from == shift_months(JULY, -2)
    assert fit.train_until == JULY
    assert shift_months(JULY, -1) == datetime(2025, 6, 1, tzinfo=UTC)


def test_horizon_blend__changing_data_after_the_cutoff_does_not_move_weights_or_forecasts() -> None:
    """Spec horizon-blend: No future target in the fit (leakage check)."""
    frame = synthetic(lead=15)
    base = fit_lead(frame, 15, JULY, cfg(ridge=0.001))
    rng = np.random.default_rng(99)
    late = pl.col("target_start_utc") >= JULY
    scrambled = frame.with_columns(
        pl.when(late)
        .then(pl.lit(rng.normal(500, 300, frame.height)))
        .otherwise(pl.col("actual_mw"))
        .alias("actual_mw"),
        pl.when(late)
        .then(pl.lit(rng.normal(500, 300, frame.height)))
        .otherwise(pl.col("p50_mw"))
        .alias("p50_mw"),
    )
    moved = fit_lead(scrambled, 15, JULY, cfg(ridge=0.001))
    assert moved.weights == base.weights
    assert moved.n_rows == base.n_rows


def test_horizon_blend__missing_input_gives_no_value_not_zero() -> None:
    """Spec horizon-blend: Inputs as of the cycle (a gap is not a zero forecast)."""
    frame = synthetic(lead=15).head(400)
    fits = fit_month(synthetic(lead=15), JULY, cfg())
    with_gap = frame.with_columns(
        pl.when(pl.int_range(pl.len()) < 10)
        .then(None)
        .otherwise(pl.col("fg_da_mw"))
        .alias("fg_da_mw")
    )
    out = apply(with_gap, fits)
    assert out["blend_mw"].head(10).null_count() == 10
    assert out["blend_mw"].tail(390).null_count() == 0


def test_horizon_blend__unknown_input_is_rejected() -> None:
    """Spec horizon-blend: Inputs as of the cycle (config is checked before fitting)."""
    with pytest.raises(BlendError):
        fit_lead(synthetic(lead=15), 15, JULY, cfg(inputs=["tv-kf", "crystal-ball"]))


def test_blend_config__rejects_repeated_inputs_and_empty_leads() -> None:
    """Spec horizon-blend: Horizons and leads (configuration is validated on load)."""
    with pytest.raises(ValueError):
        cfg(inputs=["tv-kf", "tv-kf"])
    with pytest.raises(ValueError):
        cfg(leads_min=[])
