"""Tests of the horizon combination (openspec/changes/m7-horizon-models, specs horizon-blend).

Synthetic tables only: no store, no network. Each test names the requirement and scenario it covers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from tuulivahti.config import BlendConfig
from tuulivahti.engine import blend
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


def _as_forecasts(frame: pl.DataFrame) -> pl.DataFrame:
    """The columns the M6 replay writes for a forecast row (no actual, no day-ahead)."""
    return frame.select(
        "issued_at_utc",
        "target_start_utc",
        "lead_min",
        "persistence_mw",
        "p50_mw",
        "bg_curve_mw",
        "capacity_mw",
    ).with_columns(pl.lit(True).alias("replay"))


def _scrambled_after(frame: pl.DataFrame, cutoff: datetime) -> pl.DataFrame:
    rng = np.random.default_rng(5)
    late = pl.col("target_start_utc") >= cutoff
    values = rng.normal(400, 250, frame.height)
    return frame.with_columns(
        pl.when(late).then(pl.lit(values)).otherwise(pl.col("actual_mw")).alias("actual_mw")
    )


def test_horizon_blend__forecasts_of_a_month_use_only_earlier_weights() -> None:
    """Spec horizon-blend: Weights fitted on earlier data only (rolling origin, leakage check)."""
    frame = pl.concat([synthetic(lead=15, days=220), synthetic(lead=60, days=220)])
    base, fits = blend.replay(frame, cfg(train_months=2))
    assert base.filter(pl.col("fit_month") != pl.col("issued_at_utc").dt.truncate("1mo")).is_empty()
    moved, _ = blend.replay(_scrambled_after(frame, JULY), cfg(train_months=2))
    before = base.filter(pl.col("issued_at_utc") < JULY).sort("issued_at_utc", "lead_min")
    after = moved.filter(pl.col("issued_at_utc") < JULY).sort("issued_at_utc", "lead_min")
    assert before["blend_mw"].to_list() == after["blend_mw"].to_list()
    assert fits.filter(pl.col("available")).height > 0


def test_horizon_blend__day_ahead_issued_after_the_cycle_is_not_used() -> None:
    """Spec horizon-blend: Inputs as of the cycle (day-ahead issue time)."""
    issued = datetime(2025, 3, 1, 12, tzinfo=UTC)
    target = datetime(2025, 3, 1, 13, tzinfo=UTC)
    forecasts = pl.DataFrame(
        {
            "issued_at_utc": [issued],
            "target_start_utc": [target],
            "lead_min": [60],
            "persistence_mw": [100.0],
            "p50_mw": [120.0],
            "bg_curve_mw": [110.0],
            "capacity_mw": [1000.0],
        }
    )
    actual = pl.DataFrame({"target_start_utc": [target], "actual_mw": [130.0]})
    late_day_ahead = pl.DataFrame(
        {
            "target_start_utc": [target],
            "fg_da_mw": [125.0],
            "fg_issued_at_utc": [datetime(2025, 3, 1, 14, tzinfo=UTC)],
        }
    )
    joined = blend.join_inputs(forecasts, actual, late_day_ahead)
    assert joined["fg_da_mw"][0] is None


class _FakeStore:
    """Only `read(key)`, as the blend job uses it; frames in the store's canonical columns."""

    def __init__(self, frames: dict[str, pl.DataFrame]) -> None:
        self._frames = frames

    def read(self, key: str) -> pl.DataFrame:
        return self._frames[key]


def test_blend_job__replay_writes_scored_rows_and_weights(tmp_path) -> None:
    """Spec horizon-blend: Storage and labelling (replay job, weights stored with the forecast)."""
    from tuulivahti.engine.blend_job import replay_blend

    frame = pl.concat([synthetic(lead=15, days=120), synthetic(lead=60, days=120)])
    nowcast_dir = tmp_path / "nowcast"
    (nowcast_dir / "forecasts").mkdir(parents=True)
    _as_forecasts(frame).write_parquet(nowcast_dir / "forecasts" / "2025-01.parquet")
    store = _FakeStore(
        {
            "wind_actual_15m": frame.select(
                pl.col("target_start_utc").alias("ts_start_utc"),
                pl.col("actual_mw").alias("value"),
            ).with_columns(pl.lit(900).alias("resolution_s")),
            "wind_fcst_fg_da": frame.select(
                pl.col("target_start_utc").alias("ts_start_utc"),
                pl.col("fg_da_mw").alias("value"),
                (pl.col("target_start_utc") - pl.duration(hours=24)).alias("issued_at_utc"),
            ),
        }
    )
    summary = replay_blend(store, nowcast_dir, cfg(train_months=2), write_store=False)
    scored = pl.read_parquet(nowcast_dir / "blend" / "forecasts.parquet")
    fits = pl.read_parquet(nowcast_dir / "blend" / "fits.parquet")
    assert summary["rows"] == scored.height > 0
    assert summary["available_fits"] == fits.filter(pl.col("available")).height > 0
    assert {"blend_mw", "fit_month"} <= set(scored.columns)
    assert {"w_tv-kf", "w_fg-da"} <= set(fits.columns)
    assert scored.filter(pl.col("blend_mw").is_not_null()).height > 0


def test_blend_job__live_keeps_earlier_months_and_replaces_the_newest(tmp_path) -> None:
    """Spec horizon-blend: Storage and labelling (live cycle scores the newest month only)."""
    from tuulivahti.engine.blend_job import live_blend, replay_blend

    frame = pl.concat([synthetic(lead=15, days=120), synthetic(lead=60, days=120)])
    nowcast_dir = tmp_path / "nowcast"
    (nowcast_dir / "forecasts").mkdir(parents=True)
    _as_forecasts(frame).write_parquet(nowcast_dir / "forecasts" / "2025-01.parquet")
    store = _FakeStore(
        {
            "wind_actual_15m": frame.select(
                pl.col("target_start_utc").alias("ts_start_utc"),
                pl.col("actual_mw").alias("value"),
            ).with_columns(pl.lit(900).alias("resolution_s")),
            "wind_fcst_fg_da": frame.select(
                pl.col("target_start_utc").alias("ts_start_utc"),
                pl.col("fg_da_mw").alias("value"),
                (pl.col("target_start_utc") - pl.duration(hours=24)).alias("issued_at_utc"),
            ),
        }
    )
    cfg_small = cfg(train_months=2)
    replay_blend(store, nowcast_dir, cfg_small, write_store=False)
    before = pl.read_parquet(nowcast_dir / "blend" / "forecasts.parquet")
    live_blend(store, nowcast_dir, cfg_small, write_store=False)
    after = pl.read_parquet(nowcast_dir / "blend" / "forecasts.parquet")
    april = datetime(2025, 4, 1, tzinfo=UTC)
    earlier_before = before.filter(pl.col("issued_at_utc") < april).sort(
        "issued_at_utc", "lead_min"
    )
    earlier_after = after.filter(pl.col("issued_at_utc") < april).sort("issued_at_utc", "lead_min")
    assert earlier_before["blend_mw"].to_list() == earlier_after["blend_mw"].to_list()
    assert after.height == before.height
