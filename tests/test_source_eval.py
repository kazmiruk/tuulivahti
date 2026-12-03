"""Tests of the per-lead evaluation (openspec/changes/m7-horizon-models, specs source-evaluation).

Synthetic tables only. Each test names the requirement and scenario it covers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl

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
    """Spec source-evaluation: Success criterion (combination meets it, interval below zero)."""
    frame = pl.concat([joined(15, True), joined(60, True)])
    table, ablation = se.compare(frame, cfg())
    rec = se.recommendation(table)
    assert rec["recommended"].to_list() == ["combination", "combination"]
    assert rec["criterion_met"].all()
    gain = table.filter(pl.col("period") == "test")["gain"]
    assert (gain > 0.5).all()
    assert ablation["gain::without tv-kf"].to_list()[0] < ablation["gain::all"].to_list()[0]


def test_source_eval__no_gain_falls_back_to_the_open_forecast() -> None:
    """Spec source-evaluation: Negative results (the open forecast is recommended)."""
    frame = pl.concat([joined(15, False), joined(60, False)])
    table, _ = se.compare(frame, cfg())
    rec = se.recommendation(table)
    assert not rec["criterion_met"].any()
    assert set(rec["recommended"].to_list()) == {"persistence"}


def test_source_eval__test_and_holdout_are_reported_apart() -> None:
    """Spec source-evaluation: Rolling-origin protocol (hold-out apart)."""
    frame = joined(60, True)
    table, _ = se.compare(frame, cfg())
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
