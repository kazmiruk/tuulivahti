#!/usr/bin/env python3
"""V20 addendum: training window and ridge of the horizon combination, chosen before the hold-out.

Purpose: task 0.2 of m7-horizon-models. Compares training windows of 3, 6 and 12 months and
ridge values of 1e-4, 1e-3 and 1e-2 on the same test months, chooses one setting on the test
months before the hold-out, and only then reports the hold-out. Adds a moving-block bootstrap
over seven days, so that a weekly weather regime is not counted as independent days.
Inputs: the replay forecasts and actuals in the local store (through `spikes/v20_horizon_blend.py`).
Outputs: `spikes/output/v20b_window_ridge.md`, printed to stdout.
Selection rule: the lowest mean over leads of the combination's MAE divided by the MAE of the
better open forecast, on the common test months before the hold-out (2026-02 .. the month before
the hold-out). Test months start in 2026-02 so that a 12-month window has a full training set
for every test month; the hold-out is the last two replay months.
Reference: docs/verification.md (V20), openspec/changes/m7-horizon-models/tasks.md (0.2).

Run: .venv/bin/python spikes/v20b_window_ridge.py
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v20_horizon_blend as v20  # noqa: E402

WINDOWS = [3, 6, 12]
RIDGES = [1e-4, 1e-3, 1e-2]
FIRST_TEST = date(2026, 2, 1)
BLOCK_DAYS = 7
DRAWS = 2000


def moving_block_ci(values: np.ndarray, block: int, seed: int = 11) -> tuple[float, float]:
    """95 % interval of the mean of a moving-block bootstrap over consecutive days."""
    rng = np.random.default_rng(seed)
    n = values.size
    starts_needed = -(-n // block)
    means = np.empty(DRAWS)
    for i in range(DRAWS):
        starts = rng.integers(0, n - block + 1, starts_needed)
        sample = np.concatenate([values[s : s + block] for s in starts])[:n]
        means[i] = sample.mean()
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def per_lead(frame: pl.DataFrame) -> dict[int, dict[str, float]]:
    """MAE of the combination and the open forecasts per lead, with the daily paired difference."""
    out: dict[int, dict[str, float]] = {}
    for lead in v20.LEADS:
        sub = frame.filter(pl.col("lead_min") == lead)
        if sub.is_empty():
            continue
        best = min(v20.OPEN, key=lambda n: v20.mae(sub, v20.SOURCES[n]))
        out[lead] = {
            "blend": v20.mae(sub, "blend_mw"),
            "best": v20.mae(sub, v20.SOURCES[best]),
            "best_name": best,
        }
    return out


def daily_diff(frame: pl.DataFrame, lead: int) -> np.ndarray:
    sub = frame.filter(pl.col("lead_min") == lead)
    best = min(v20.OPEN, key=lambda n: v20.mae(sub, v20.SOURCES[n]))
    sub = sub.with_columns(
        (
            (pl.col("blend_mw") - pl.col("actual_mw")).abs()
            - (pl.col(v20.SOURCES[best]) - pl.col("actual_mw")).abs()
        ).alias("diff")
    )
    return sub.group_by("day").agg(pl.col("diff").mean()).sort("day")["diff"].to_numpy()


def main() -> None:
    data = v20.load(".")
    last = max(data["month"].unique().to_list())
    holdout_from = v20.month_start(date(last.year, last.month, 1), -1)
    # results of every setting on all months from FIRST_TEST; split afterwards
    runs: dict[tuple[int, float], pl.DataFrame] = {}
    for window in WINDOWS:
        for ridge in RIDGES:
            runs[(window, ridge)] = v20.evaluate(data, window, FIRST_TEST, ridge)

    # selection: test months before the hold-out only
    selection: dict[tuple[int, float], float] = {}
    for key, frame in runs.items():
        pre = frame.filter(pl.col("month") < holdout_from)
        ratios = [(stats["blend"] / stats["best"]) for stats in per_lead(pre).values()]
        selection[key] = float(np.mean(ratios))
    chosen = min(selection, key=selection.get)

    lines = [
        "# V20b: training window and ridge of the horizon combination",
        "",
        f"Common test months {FIRST_TEST.isoformat()} to the month before the hold-out; "
        f"hold-out from {holdout_from.date().isoformat()} (read after the choice).",
        "Selection score: mean over leads of combination MAE / better open MAE, "
        "before the hold-out.",
        "",
        "## Selection (test months before the hold-out)",
        "",
        "| window (months) | ridge | score | "
        + " | ".join(f"{lead} min" for lead in v20.LEADS)
        + " |",
        "|---|---|---|" + "---|" * len(v20.LEADS),
    ]
    for key in sorted(runs, key=lambda k: selection[k]):
        window, ridge = key
        pre = runs[key].filter(pl.col("month") < holdout_from)
        stats = per_lead(pre)
        cells = [
            f"{(stats[lead]['blend'] / stats[lead]['best'] - 1) * 100:+.1f} %"
            if lead in stats
            else "-"
            for lead in v20.LEADS
        ]
        mark = " (chosen)" if key == chosen else ""
        lines.append(
            f"| {window}{mark} | {ridge:g} | {selection[key]:.4f} | " + " | ".join(cells) + " |"
        )
    lines += [
        "",
        f"Chosen: window {chosen[0]} months, ridge {chosen[1]:g}.",
        "",
        "## Chosen setting, common test months before the hold-out: gain over better open forecast",
        "",
        "| lead | best open | blend MAE | gain | 95 % interval, daily, 7-day blocks (MW) |",
        "|---|---|---|---|---|",
    ]
    chosen_pre = runs[chosen].filter(pl.col("month") < holdout_from)
    for lead, stats in per_lead(chosen_pre).items():
        ci = moving_block_ci(daily_diff(chosen_pre, lead), BLOCK_DAYS)
        gain = (1 - stats["blend"] / stats["best"]) * 100
        lines.append(
            f"| {lead} min | {stats['best_name']} {stats['best']:.0f} | {stats['blend']:.0f} "
            f"| {gain:+.1f} % | {ci[0]:+.1f} .. {ci[1]:+.1f} |"
        )

    # context: the chosen setting on the longer test period of V20 (from 2025-06), same protocol
    long_runs = v20.evaluate(data, chosen[0], date(2025, 6, 1), chosen[1])
    long_pre = long_runs.filter(pl.col("month") < holdout_from)
    lines += [
        "",
        "## Context: chosen setting on the longer test period (from 2025-06, before the hold-out)",
        "",
        "| lead | best open | gain | 95 % interval, daily, 7-day blocks (MW) |",
        "|---|---|---|---|",
    ]
    for lead, stats in per_lead(long_pre).items():
        ci = moving_block_ci(daily_diff(long_pre, lead), BLOCK_DAYS)
        gain = (1 - stats["blend"] / stats["best"]) * 100
        lines.append(
            f"| {lead} min | {stats['best_name']} {stats['best']:.0f} "
            f"| {gain:+.1f} % | {ci[0]:+.1f} .. {ci[1]:+.1f} |"
        )

    # hold-out read only now
    lines += [
        "",
        "## Hold-out (read after the choice)",
        "",
        "| window | ridge | " + " | ".join(f"{lead} min" for lead in v20.LEADS) + " |",
        "|---|---|" + "---|" * len(v20.LEADS),
    ]
    for key in sorted(runs):
        window, ridge = key
        hold = runs[key].filter(pl.col("month") >= holdout_from)
        stats = per_lead(hold)
        cells = [
            f"{(1 - stats[lead]['blend'] / stats[lead]['best']) * 100:+.1f} %"
            if lead in stats
            else "-"
            for lead in v20.LEADS
        ]
        mark = " (chosen)" if key == chosen else ""
        lines.append(f"| {window}{mark} | {ridge:g} | " + " | ".join(cells) + " |")

    text = "\n".join(lines) + "\n"
    print(text)
    out = Path("spikes/output/v20b_window_ridge.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)


if __name__ == "__main__":
    main()
