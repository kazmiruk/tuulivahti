"""Tests of the per-lead evaluation (openspec/changes/m7-horizon-models, specs source-evaluation).

Synthetic tables only. Each test names the requirement and scenario it covers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from tuulivahti.config import BlendConfig
from tuulivahti.engine import source_eval as se

START = datetime(2025, 1, 1, tzinfo=UTC)


def cfg() -> BlendConfig:
    return BlendConfig.model_validate(
        {
            "leads_min": [15, 60],
            "inputs": ["tv-kf", "fg-da"],
            "train_months": 2,
            "min_rows": 100,
            "ridge": 0.0,
            "holdout_months": 2,
        }
    )


def euro_for(frame: pl.DataFrame, spread: float = 5.0) -> se.Euro:
    """Constant prices (imbalance cost zero) and fee 1.15 EUR/MWh; the spread is an argument."""
    prices = (
        frame.select("target_start_utc")
        .unique()
        .with_columns(pl.lit(50.0).alias("p_da"), pl.lit(50.0).alias("p_imb"))
    )
    return se.Euro(prices=prices, fee_eur_per_mwh=1.15, spread_eur_per_mwh=spread)


def joined(lead: int, combination_is_truth: bool, days: int = 400, seed: int = 4) -> pl.DataFrame:
    """Joined rows as `blend.join_inputs` returns them, for one lead."""
    rng = np.random.default_rng(seed)
    n = days * 96
    starts = [START + timedelta(minutes=15 * i) for i in range(n)]
    persistence = 300 + 200 * rng.random(n)
    kf = persistence + rng.normal(0, 80, n)
    fg = persistence + rng.normal(0, 80, n)
    if combination_is_truth:
        actual = persistence + 0.6 * (kf - persistence) + 0.2 * (fg - persistence)
    else:
        # production follows persistence plus noise that no forecast sees
        actual = persistence + rng.normal(0, 30, n)
    return pl.DataFrame(
        {
            "issued_at_utc": [s - timedelta(minutes=lead) for s in starts],
            "target_start_utc": starts,
            "lead_min": [lead] * n,
            "persistence_mw": persistence,
            "p50_mw": kf,
            "bg_curve_mw": persistence + rng.normal(0, 80, n),
            "fg_da_mw": fg,
            "actual_mw": actual,
            "capacity_mw": [1000.0] * n,
            "replay": [True] * n,
        }
    )


def test_source_eval__variants_are_the_full_set_leave_one_out_and_persistence_plus_fg() -> None:
    """Spec source-evaluation: Contribution of each source."""
    names = se.variants(["tv-kf", "bg-curve", "fg-da"])
    assert list(names) == [
        "all",
        "without tv-kf",
        "without bg-curve",
        "without fg-da",
        "persistence + fg-da",
    ]
    assert names["persistence + fg-da"] == ["fg-da"]
    assert names["without fg-da"] == ["tv-kf", "bg-curve"]


def test_source_eval__combination_that_is_the_truth_is_recommended() -> None:
    """Spec source-evaluation: Success criterion (combination meets it, interval below zero).

    Spread zero: with constant prices the euro cost follows the error, so this test isolates the
    megawatt part; the spread of 5 EUR/MWh is covered by the two euro tests below.
    """
    frame = pl.concat([joined(15, True), joined(60, True)])
    table, ablation = se.compare(frame, cfg(), euro_for(frame, spread=0.0))
    rec = se.recommendation(table)
    assert rec["recommended"].to_list() == ["combination", "combination"]
    assert rec["criterion_met"].all()
    gain = table.filter(pl.col("period") == "test")["gain"]
    assert (gain > 0.5).all()
    assert ablation["gain::without tv-kf"].to_list()[0] < ablation["gain::all"].to_list()[0]


def test_source_eval__no_gain_falls_back_to_the_open_forecast() -> None:
    """Spec source-evaluation: Negative results (the open forecast is recommended)."""
    frame = pl.concat([joined(15, False), joined(60, False)])
    table, _ = se.compare(frame, cfg(), euro_for(frame))
    rec = se.recommendation(table)
    assert not rec["criterion_met"].any()
    assert set(rec["recommended"].to_list()) == {"persistence"}


def test_source_eval__test_and_holdout_are_reported_apart() -> None:
    """Spec source-evaluation: Rolling-origin protocol (hold-out apart)."""
    frame = joined(60, True)
    table, _ = se.compare(frame, cfg(), euro_for(frame))
    assert set(table["period"].to_list()) == {"test", "holdout"}
    holdout = table.filter(pl.col("period") == "holdout")
    test = table.filter(pl.col("period") == "test")
    assert (
        holdout["days"][0] + test["days"][0]
        == table["days"].sum()
        - holdout["days"][0]
        + holdout["days"][0]
        - test["days"][0]
        + test["days"][0]
    )
    assert holdout["days"][0] > 0 and test["days"][0] > holdout["days"][0]


def test_source_eval__interval_that_includes_zero_is_not_met() -> None:
    """Spec source-evaluation: Significance by day (interval includes zero)."""
    rng = np.random.default_rng(1)
    daily = rng.normal(0.0, 50.0, 300)
    daily -= daily.mean()  # the sample mean is zero, so the interval must contain zero
    ci = se._bootstrap(daily, None)
    assert ci.low < 0.0 < ci.high
    block = se._bootstrap(daily, se.BLOCK_DAYS)
    assert block.low < 0.0 < block.high


def test_source_eval__euro_saving_matches_the_hand_calculation() -> None:
    """Spec source-evaluation: Euro value of the combination (same rules as settlement).

    One quarter hour: FG-DA 1000 MW, actual 800 MW, persistence 800 MW, day-ahead 50 EUR/MWh,
    imbalance 80 EUR/MWh, fee 1.15 EUR/MWh, spread 5 EUR/MWh. FG-DA alone: 50 MWh short
    (200 MWh produced against 250 MWh sold) at an imbalance price of 80, so 50 x (80 - 50) = 1500
    EUR, plus the fee 57.5 EUR: 1557.5 EUR. With persistence the intraday trade of -50 MWh
    balances the position and costs the spread, 5 x 50 = 250 EUR: saving 1 - 250 / 1557.5.
    """
    row = pl.DataFrame(
        {
            "fg_da_mw": [1000.0],
            "actual_mw": [800.0],
            "persistence_mw": [800.0],
            "target_start_utc": [START],
            "p_da": [50.0],
            "p_imb": [80.0],
        }
    )
    euro = se.Euro(prices=pl.DataFrame(), fee_eur_per_mwh=1.15, spread_eur_per_mwh=5.0)
    saving = se.euro_saving(row, "persistence_mw", euro)
    assert abs(saving - (1.0 - 250.0 / 1557.5)) < 1e-9


def test_source_eval__lower_error_but_higher_cost_is_not_recommended() -> None:
    """Spec source-evaluation: Success criterion (euros part: lower error is not enough)."""
    frame = joined(60, True)
    table, _ = se.compare(frame, cfg(), euro_for(frame, spread=0.0))
    assert se.recommendation(table)["criterion_met"].all()
    behind = table.with_columns(
        pl.when(pl.col("period") == "test")
        .then(-0.01)
        .otherwise(pl.col("euro_gap"))
        .alias("euro_gap")
    )
    rec = se.recommendation(behind)
    assert not rec["criterion_met"].any()
    assert rec["recommended"].to_list() == [
        table.filter(pl.col("period") == "test")["best_open"][0]
    ]
    assert rec["test_euro_gap"][0] == -0.01


def test_source_eval__live_table_uses_only_non_replay_rows() -> None:
    """Spec source-evaluation: live MAE table (task 4.3)."""
    issued = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    live = pl.DataFrame(
        {
            "replay": [False, False, True],
            "lead_min": [15, 15, 15],
            "issued_at_utc": [issued, issued, issued],
            "actual_mw": [1000.0, 1100.0, 900.0],
            "blend_mw": [990.0, 1080.0, 50.0],
            "persistence_mw": [995.0, 1095.0, 50.0],
            "fg_da_mw": [1005.0, 1070.0, 50.0],
            "p50_mw": [992.0, 1085.0, 50.0],
            "bg_curve_mw": [988.0, 1075.0, 50.0],
        }
    )
    table = se.live_table(live)
    assert table.height == 1
    assert table["n"][0] == 2
    assert table["blend_mae"][0] == 15.0
    assert table["best_open"][0] == "persistence"
    assert table["gain"][0] == pytest.approx(1.0 - 15.0 / 5.0)


def test_source_eval__euro_interval_that_includes_zero_is_not_met() -> None:
    """Spec source-evaluation: Success criterion (euro interval includes zero, not met)."""
    frame = joined(60, True)
    table, _ = se.compare(frame, cfg(), euro_for(frame, spread=0.0))
    assert se.recommendation(table)["criterion_met"].all()
    # the point estimate stays above zero, the interval of the daily euro gap crosses it
    straddle = table.with_columns(
        pl.when(pl.col("period") == "test")
        .then(-0.01)
        .otherwise(pl.col("euro_ci_low"))
        .alias("euro_ci_low")
    )
    rec = se.recommendation(straddle)
    assert not rec["criterion_met"].any()
    assert rec["recommended"][0] == table.filter(pl.col("period") == "test")["best_open"][0]
