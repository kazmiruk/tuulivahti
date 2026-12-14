#!/usr/bin/env python3
"""V20 spike: does a blend of the open-data forecasts beat the best of them at every lead?

Purpose: step one of the horizon models. For each lead, combine persistence of measured
production, the TV-KF nowcast, the ECMWF background through the fleet curve and Fingrid's
day-ahead forecast (FG-DA) with weights fitted on earlier months only, and compare the result with
the best single open-data forecast for that lead.
Inputs: the replay forecasts in `data/nowcast/forecasts/`, actual production and FG-DA from the
local store. No live calls.
Outputs: a table on stdout (MAE in MW per lead, skill against the best single forecast, share of
test months won, 95 % interval of the daily paired difference) and the same table as markdown in
`spikes/output/v20_horizon_blend.md`.
Method: for each test month and lead, ridge regression of (actual - persistence) on
(other forecast - persistence), fitted on the preceding `--train-months` months whose targets were
known before the month started; the forecast is then persistence plus the fitted combination,
limited to 0..capacity. The hold-out (last replay months) is reported separately.
Reference: openspec/changes/m6-demo-prototype/explainer.md (Results), docs/verification.md (V20).

Run: .venv/bin/python spikes/v20_horizon_blend.py [--train-months 6] [--first-test 2025-06]
"""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tuulivahti.cli import _open_project
from tuulivahti.config import load_nowcast_config
from tuulivahti.engine.job import read_forecasts

LEADS = [15, 30, 60, 90, 120, 180, 240, 300, 360]
SOURCES = {
    "persistence": "persistence_mw",
    "tv-kf": "p50_mw",
    "bg-curve": "bg_curve_mw",
    "fg-da": "fg_da_mw",
}
OPEN = ["persistence", "fg-da"]  # the open-data forecasts a user could take directly
RIDGE = 1e-3
LAG_S = 22 * 60  # publication lag of wind_actual_15m (V16); the interval is known at its end + lag


def month_start(day: date, shift: int = 0) -> datetime:
    index = day.year * 12 + day.month - 1 + shift
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)


def load(path: str) -> pl.DataFrame:
    paths, _catalog, store, _ = _open_project(Path(path))
    forecasts = read_forecasts(paths.data_dir / "nowcast").filter(pl.col("lead_min").is_in(LEADS))
    actual = (
        store.read("wind_actual_15m")
        .filter(pl.col("resolution_s") == 900)
        .select(
            pl.col("ts_start_utc").alias("target_start_utc"), pl.col("value").alias("actual_mw")
        )
    )
    day_ahead = (
        store.read("wind_fcst_fg_da")
        .sort("issued_at_utc")
        .group_by("ts_start_utc")
        .agg(
            pl.col("value").last().alias("fg_da_mw"),
            pl.col("issued_at_utc").last().alias("fg_issued"),
        )
        .rename({"ts_start_utc": "target_start_utc"})
    )
    joined = forecasts.join(actual, on="target_start_utc").join(day_ahead, on="target_start_utc")
    # as-of rule: FG-DA must have been issued by the cycle time
    joined = joined.filter(pl.col("fg_issued") <= pl.col("issued_at_utc")).drop("fg_issued")
    return joined.drop_nulls(["actual_mw", *SOURCES.values()]).with_columns(
        pl.col("issued_at_utc").dt.truncate("1mo").alias("month"),
        pl.col("issued_at_utc").dt.truncate("1d").alias("day"),
    )


FEATURES = {"tv-kf": "p50_mw", "bg-curve": "bg_curve_mw", "fg-da": "fg_da_mw"}
# variants: which forecasts are combined with persistence (the full set first)
VARIANTS = {
    "all": ["tv-kf", "bg-curve", "fg-da"],
    "no tv-kf": ["bg-curve", "fg-da"],
    "no background": ["tv-kf", "fg-da"],
    "no FG-DA": ["tv-kf", "bg-curve"],
    "persistence + FG-DA": ["fg-da"],
}


def design(frame: pl.DataFrame, names: list[str]) -> tuple[np.ndarray, np.ndarray]:
    persistence = frame["persistence_mw"].to_numpy()
    x = np.column_stack([frame[FEATURES[n]].to_numpy() - persistence for n in names])
    return persistence, x


def fit_weights(frame: pl.DataFrame, names: list[str], ridge: float = RIDGE) -> np.ndarray:
    persistence, x = design(frame, names)
    y = frame["actual_mw"].to_numpy() - persistence
    gram = x.T @ x
    gram += ridge * np.mean(np.diag(gram)) * np.eye(len(names))
    return np.linalg.solve(gram, x.T @ y)


def predict(frame: pl.DataFrame, weights: np.ndarray, names: list[str]) -> np.ndarray:
    persistence, x = design(frame, names)
    return np.clip(persistence + x @ weights, 0.0, frame["capacity_mw"].to_numpy())


def evaluate(
    data: pl.DataFrame, train_months: int, first_test: date, ridge: float = RIDGE
) -> pl.DataFrame:
    parts = []
    months = sorted(data["month"].unique().to_list())
    for month in months:
        if month < month_start(first_test):
            continue
        lo = month_start(month.date(), -train_months)
        for lead in LEADS:
            layer = data.filter(pl.col("lead_min") == lead)
            train = layer.filter(
                (pl.col("month") >= lo)
                & (pl.col("target_start_utc") < month - timedelta(seconds=LAG_S + 900))
            )
            test = layer.filter(pl.col("month") == month)
            if train.height < 2000 or test.is_empty():
                continue
            extra = []
            for name, columns in VARIANTS.items():
                weights = fit_weights(train, columns, ridge)
                key = "blend_mw" if name == "all" else f"blend_{name}"
                extra.append(pl.Series(key, predict(test, weights, columns)))
                if name == "all":
                    extra += [
                        pl.lit(float(weights[0])).alias("w_kf"),
                        pl.lit(float(weights[1])).alias("w_bg"),
                        pl.lit(float(weights[2])).alias("w_fg"),
                    ]
            parts.append(
                test.select(
                    "month", "day", "lead_min", "actual_mw", *SOURCES.values()
                ).with_columns(*extra)
            )
    return pl.concat(parts)


def mae(frame: pl.DataFrame, column: str) -> float:
    return float((frame[column] - frame["actual_mw"]).abs().mean())


def bootstrap(diff_by_day: np.ndarray, draws: int = 2000, seed: int = 7) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    means = diff_by_day[rng.integers(0, diff_by_day.size, (draws, diff_by_day.size))].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def table(frame: pl.DataFrame, title: str) -> list[str]:
    lines = [
        f"### {title}",
        "",
        "| Lead | blend | persistence | TV-KF | background | FG-DA | best open | gain vs best open "
        "| months won | 95 % CI of daily MAE difference (MW) | weights KF/bg/FG-DA |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for lead in LEADS:
        sub = frame.filter(pl.col("lead_min") == lead)
        if sub.is_empty():
            continue
        values = {name: mae(sub, col) for name, col in SOURCES.items()}
        values["blend"] = mae(sub, "blend_mw")
        best_open = min(OPEN, key=lambda name: values[name])
        sub = sub.with_columns(
            (
                (pl.col("blend_mw") - pl.col("actual_mw")).abs()
                - (pl.col(SOURCES[best_open]) - pl.col("actual_mw")).abs()
            ).alias("diff")
        )
        daily = sub.group_by("day").agg(pl.col("diff").mean()).sort("day")["diff"].to_numpy()
        ci = bootstrap(daily)
        monthly = sub.group_by("month").agg(pl.col("diff").mean())
        won = int((monthly["diff"] < 0).sum())
        gain = 1.0 - values["blend"] / values[best_open]
        weights = sub.select(
            pl.col("w_kf").mean(), pl.col("w_bg").mean(), pl.col("w_fg").mean()
        ).row(0)
        lines.append(
            f"| {lead} min | {values['blend']:.0f} | {values['persistence']:.0f} "
            f"| {values['tv-kf']:.0f} | {values['bg-curve']:.0f} | {values['fg-da']:.0f} "
            f"| {best_open} {values[best_open]:.0f} "
            f"| {gain * 100:+.1f} % | {won}/{monthly.height} | {ci[0]:+.1f} .. {ci[1]:+.1f} "
            f"| {weights[0]:.2f}/{weights[1]:.2f}/{weights[2]:.2f} |"
        )
    lines.append("")
    return lines


def ablation(frame: pl.DataFrame, title: str) -> list[str]:
    names = list(VARIANTS)
    lines = [
        f"### {title}",
        "",
        "| Lead | best open | " + " | ".join(names) + " |",
        "|---|---|" + "---|" * len(names),
    ]
    for lead in LEADS:
        sub = frame.filter(pl.col("lead_min") == lead)
        if sub.is_empty():
            continue
        best = min(OPEN, key=lambda n: mae(sub, SOURCES[n]))
        cells = []
        for name in names:
            column = "blend_mw" if name == "all" else f"blend_{name}"
            value = mae(sub, column)
            cells.append(f"{value:.0f} ({(1 - value / mae(sub, SOURCES[best])) * 100:+.1f} %)")
        lines.append(
            f"| {lead} min | {best} {mae(sub, SOURCES[best]):.0f} | " + " | ".join(cells) + " |"
        )
    lines.append("")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", default=".")
    parser.add_argument("--train-months", type=int, default=6)
    parser.add_argument("--first-test", default="2025-06")
    args = parser.parse_args()
    first = date.fromisoformat(args.first_test + "-01")
    cfg = load_nowcast_config(Path(args.path) / "config" / "nowcast.yaml")
    data = load(args.path)
    result = evaluate(data, args.train_months, first)
    last = max(result["month"].unique().to_list())
    holdout_from = month_start(date(last.year, last.month, 1), -(cfg.holdout_months - 1))
    lines = [
        "# V20: blend of open-data forecasts against the best single forecast",
        "",
        f"Training window {args.train_months} months, test months from {args.first_test}, "
        f"{result.height} rows. Mean absolute error in MW.",
        "",
        *table(result, "All test months"),
        *table(result.filter(pl.col("month") >= holdout_from), "Hold-out months"),
        "## Which forecast matters (MAE in MW, gain against the best open forecast)",
        "",
        *ablation(result, "All test months"),
        *ablation(result.filter(pl.col("month") >= holdout_from), "Hold-out months"),
    ]
    text = "\n".join(lines)
    print(text)
    out = Path(args.path) / "spikes" / "output" / "v20_horizon_blend.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)


if __name__ == "__main__":
    main()
