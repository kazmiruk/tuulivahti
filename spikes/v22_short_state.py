#!/usr/bin/env python3
"""V22 spike: does a production level-and-trend state help the combination at short leads?

Purpose: task 3.2 of m7-horizon-models, step one (spike before any spec change). The wind
correction (TV-KF) has no state for production itself; at 15 to 60 minutes the last measured
production is the strongest predictor. This spike adds a damped level-and-trend state of measured
production as one more input of the horizon combination at 15, 30 and 60 minutes, and asks whether
the combination improves by at least 1 % on the test months with a day interval below zero.
Inputs: the replay forecasts and actuals of `spikes/v20_horizon_blend.py` (local store), the
measured production at 15 minutes (`wind_actual_15m`). No live calls.
Outputs: `spikes/output/v22_short_state.md`, printed to stdout.

State (as of the cycle): the last measured interval that was published at the cycle, that is
start <= issued - 15 min - observation lag (22 min, V16). Level = that value; trend = its change
over the previous hour divided by four steps; forecast for the target h steps ahead =
level + trend * phi * (1 - phi^h) / (1 - phi) (damped trend), limited to 0..capacity. Weather
enters through the combination's background-curve input, as before; the state uses no weather.

Protocol (as V21): test months from 2025-08 (first full six-month training window); the combination
is fitted on the six preceding months with targets published before the month; hold-out = last
two months, read after the decision. The damping phi is chosen on the test months from
{0.8, 0.9, 0.95} by the mean over leads of MAE(combination with state) / MAE(combination);
the hold-out is not used for it.
Acceptance (spec-level rule of task 3.2): at least one short lead with the combination with state
at least 1 % lower in MAE on the test months, and the 95 % day interval of the daily difference
below zero there. Otherwise the change is dropped and recorded.

Run: .venv/bin/python spikes/v22_short_state.py
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v20_horizon_blend as v20  # noqa: E402
import v20b_window_ridge as v20b  # noqa: E402

from tuulivahti.cli import _open_project  # noqa: E402
from tuulivahti.config import load_blend_config, load_settle_config  # noqa: E402
from tuulivahti.engine import source_eval as se  # noqa: E402
from tuulivahti.engine.blend_job import evaluation_euro  # noqa: E402

SHORT = [15, 30, 60]
PHIS = [0.8, 0.9, 0.95]
FIRST_TEST = date(2025, 8, 1)
TRAIN_MONTHS = 6
RIDGE = v20.RIDGE
STEP_S = 900
TREND_STEPS = 4
MIN_ROWS = 2000
DRAWS = 2000
SEED = 7
BASE = ["tv-kf", "bg-curve", "fg-da"]
FEAT = {"tv-kf": "p50_mw", "bg-curve": "bg_curve_mw", "fg-da": "fg_da_mw", "state": "state_mw"}


def measured(path: str) -> pl.DataFrame:
    paths, _catalog, store, _ = _open_project(Path(path))
    frame = store.read("wind_actual_15m").filter(pl.col("resolution_s") == STEP_S)
    frame = frame.sort("ts_start_utc").unique("ts_start_utc", keep="last", maintain_order=True)
    return frame.select("ts_start_utc", pl.col("value").alias("measured_mw"))


def add_state(data: pl.DataFrame, meas: pl.DataFrame) -> pl.DataFrame:
    """Damped level-and-trend state of measured production at each cycle, one column per phi."""
    lag = timedelta(seconds=v20.LAG_S + STEP_S)
    level = meas.select(
        pl.col("ts_start_utc").alias("k_time"), pl.col("measured_mw").alias("level")
    )
    earlier = meas.select(
        (pl.col("ts_start_utc") + pl.duration(minutes=15 * TREND_STEPS)).alias("k_time"),
        pl.col("measured_mw").alias("earlier"),
    )
    out = data.with_columns(
        (pl.col("issued_at_utc") - pl.lit(lag)).dt.truncate("15m").alias("k_time")
    )
    out = out.join(level, on="k_time", how="left").join(earlier, on="k_time", how="left")
    out = out.with_columns(
        ((pl.col("level") - pl.col("earlier")) / TREND_STEPS).alias("trend"),
        ((pl.col("target_start_utc") - pl.col("k_time")).dt.total_seconds() / STEP_S).alias("h"),
    )
    columns = []
    for phi in PHIS:
        damp = phi * (1 - pl.lit(phi).pow(pl.col("h"))) / (1 - phi)
        columns.append((pl.col("level") + pl.col("trend") * damp).alias(f"state_{phi}"))
    out = out.with_columns(columns)
    return out.drop_nulls(["level", "earlier", *[f"state_{phi}" for phi in PHIS]])


def design(frame: pl.DataFrame, names: list[str]) -> tuple[np.ndarray, np.ndarray]:
    persistence = frame["persistence_mw"].to_numpy()
    x = np.column_stack([frame[FEAT[n]].to_numpy() - persistence for n in names])
    return persistence, x


def fit(frame: pl.DataFrame, names: list[str]) -> np.ndarray:
    persistence, x = design(frame, names)
    y = frame["actual_mw"].to_numpy() - persistence
    gram = x.T @ x
    gram += RIDGE * np.mean(np.diag(gram)) * np.eye(len(names))
    return np.linalg.solve(gram, x.T @ y)


def predict(frame: pl.DataFrame, weights: np.ndarray, names: list[str]) -> np.ndarray:
    persistence, x = design(frame, names)
    return np.clip(persistence + x @ weights, 0.0, frame["capacity_mw"].to_numpy())


def run(data: pl.DataFrame, phi: float) -> pl.DataFrame:
    """Rolling-origin predictions of the three variants for the short leads and every test month."""
    frame = data.with_columns(pl.col(f"state_{phi}").alias("state_mw"))
    variants = {"all": BASE, "all+state": [*BASE, "state"], "state only": ["state"]}
    parts = []
    months = sorted(frame["month"].unique().to_list())
    for month in months:
        if month < v20.month_start(FIRST_TEST):
            continue
        lo = v20.month_start(month.date(), -TRAIN_MONTHS)
        for lead in SHORT:
            layer = frame.filter(pl.col("lead_min") == lead)
            train = layer.filter(
                (pl.col("month") >= lo)
                & (pl.col("target_start_utc") < month - timedelta(seconds=v20.LAG_S + STEP_S))
            )
            test = layer.filter(pl.col("month") == month)
            if train.height < MIN_ROWS or test.is_empty():
                continue
            cols = [test.select("issued_at_utc", "lead_min", "target_start_utc", "month", "day")]
            for name, names in variants.items():
                weights = fit(train, names)
                cols.append(pl.DataFrame({f"pred::{name}": predict(test, weights, names)}))
            cols.append(test.select("actual_mw", "persistence_mw", "fg_da_mw", "state_mw"))
            parts.append(pl.concat(cols, how="horizontal"))
    return pl.concat(parts)


def mae(sub: pl.DataFrame, column: str) -> float:
    return float((sub[column] - sub["actual_mw"]).abs().mean())


def day_ci(daily: np.ndarray) -> tuple[float, float]:
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, daily.size, (DRAWS, daily.size))
    means = daily[draws].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def paired(sub: pl.DataFrame, new: str, old: str) -> np.ndarray:
    sub = sub.with_columns(
        (
            (pl.col(new) - pl.col("actual_mw")).abs() - (pl.col(old) - pl.col("actual_mw")).abs()
        ).alias("diff")
    )
    return sub.group_by("day").agg(pl.col("diff").mean()).sort("day")["diff"].to_numpy()


def compare(runs: pl.DataFrame, period: str) -> dict[int, dict[str, float]]:
    """Per short lead: MAE of the variants and their changes on the period (test or hold-out)."""
    out: dict[int, dict[str, float]] = {}
    for lead in SHORT:
        sub = runs.filter(pl.col("lead_min") == lead)
        sub = sub.filter(
            pl.col("month") >= holdout_from
            if period == "holdout"
            else pl.col("month") < holdout_from
        )
        if sub.is_empty():
            continue
        base = mae(sub, "pred::all")
        new = mae(sub, "pred::all+state")
        best = min(mae(sub, "persistence_mw"), mae(sub, "fg_da_mw"))
        ci = day_ci(paired(sub, "pred::all+state", "pred::all"))
        block = v20b.moving_block_ci(paired(sub, "pred::all+state", "pred::all"), 7)
        out[lead] = {
            "days": int(sub["day"].n_unique()),
            "all": base,
            "all+state": new,
            "change": new / base - 1.0,
            "state only": mae(sub, "pred::state only"),
            "persistence": mae(sub, "persistence_mw"),
            "best_open": best,
            "ci_low": ci[0],
            "ci_high": ci[1],
            "block_low": block[0],
            "block_high": block[1],
        }
    return out


holdout_from: object = None
STORE: list = []


def euro_rows(runs: pl.DataFrame, euro: se.Euro, period: str) -> list[dict[str, float]]:
    """Euro saving per short lead at the criterion spread: all, all+state, persistence."""
    frame = runs.join(euro.prices, on="target_start_utc", how="inner").drop_nulls(["p_da", "p_imb"])
    rows = []
    for lead in SHORT:
        sub = frame.filter(pl.col("lead_min") == lead)
        sub = sub.filter(
            pl.col("month") >= holdout_from
            if period == "holdout"
            else pl.col("month") < holdout_from
        )
        if sub.is_empty():
            continue
        pers = se.euro_saving(sub, "persistence_mw", euro)
        rows.append(
            {
                "lead": lead,
                "all": se.euro_saving(sub, "pred::all", euro),
                "all+state": se.euro_saving(sub, "pred::all+state", euro),
                "persistence": pers,
                "open": max(0.0, pers),
            }
        )
    return rows


def main() -> None:
    global holdout_from
    global STORE
    STORE = [_open_project(Path("."))[2]]
    data = v20.load(".")
    data = data.filter(pl.col("lead_min").is_in(SHORT))
    data = add_state(data, measured("."))
    last = max(data["month"].unique().to_list())
    holdout_from = v20.month_start(date(last.year, last.month, 1), -1)

    runs = {phi: run(data, phi) for phi in PHIS}
    # selection on the test months only
    score = {}
    for phi, frame in runs.items():
        pre = compare(frame, "test")
        score[phi] = float(np.mean([stats["change"] for stats in pre.values()]))
    chosen = min(score, key=score.get)

    lines = [
        "# V22: production level and trend as an input of the combination (short leads)",
        "",
        f"Test months {FIRST_TEST.isoformat()} to the month before the hold-out; hold-out from "
        f"{holdout_from.date().isoformat()} (read last). Ridge {RIDGE:g}, training window "
        f"{TRAIN_MONTHS} months, leads {SHORT} min.",
        "",
        "## Selection of the damping (test months only)",
        "",
        "| phi | mean change of the combination with state (test) |",
        "|---|---|",
    ]
    for phi in PHIS:
        mark = " (chosen)" if phi == chosen else ""
        lines.append(f"| {phi:g}{mark} | {score[phi] * 100:+.2f} % |")

    lines += [
        "",
        f"## Test months, phi {chosen:g}",
        "",
        "| lead | days | combination MAE | with state MAE | change | day interval (MW) "
        "| 7-day block interval (MW) | state alone | persistence | better open |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    test_stats = compare(runs[chosen], "test")
    accepted = []
    for lead, s in test_stats.items():
        ok = s["change"] <= -0.01 and s["ci_high"] < 0
        if ok:
            accepted.append(lead)
        lines.append(
            f"| {lead} | {s['days']} | {s['all']:.1f} | {s['all+state']:.1f} "
            f"| {s['change'] * 100:+.2f} % | {s['ci_low']:+.1f} .. {s['ci_high']:+.1f} "
            f"| {s['block_low']:+.1f} .. {s['block_high']:+.1f} | {s['state only']:.1f} "
            f"| {s['persistence']:.1f} | {s['best_open']:.1f} |"
        )
    lines += [
        "",
        "## Other damping values (test months, for the record)",
        "",
        "| phi | lead | change | day interval (MW) |",
        "|---|---|---|---|",
    ]
    for phi in PHIS:
        for lead, s in compare(runs[phi], "test").items():
            lines.append(
                f"| {phi:g} | {lead} | {s['change'] * 100:+.2f} % "
                f"| {s['ci_low']:+.1f} .. {s['ci_high']:+.1f} |"
            )
    lines += [
        "",
        "## Decision (rule of task 3.2, before the hold-out)",
        "",
        "Accepted at leads "
        + (", ".join(f"{lead} min" for lead in accepted) if accepted else "none")
        + ".",
        "",
        "## Hold-out (read after the decision)",
        "",
        "| phi | lead | combination MAE | with state MAE | change | day interval (MW) |",
        "|---|---|---|---|---|---|",
    ]
    for phi in PHIS:
        for lead, s in compare(runs[phi], "holdout").items():
            mark = "" if phi != chosen else " (chosen)"
            lines.append(
                f"| {phi:g}{mark} | {lead} | {s['all']:.1f} | {s['all+state']:.1f} "
                f"| {s['change'] * 100:+.2f} % | {s['ci_low']:+.1f} .. {s['ci_high']:+.1f} |"
            )

    lines += [
        "",
        "## Euros at the criterion spread (5 EUR/MWh), chosen phi, test months",
        "",
        "| lead | combination | with state | persistence | better open | gap of with state |",
        "|---|---|---|---|---|---|",
    ]
    settle_cfg = load_settle_config(Path("config/settle.yaml"))
    blend_cfg = load_blend_config(Path("config/blend.yaml"))
    store_euro = evaluation_euro(STORE[0], blend_cfg, settle_cfg)
    for r in euro_rows(runs[chosen], store_euro, "test"):
        lines.append(
            f"| {r['lead']} | {r['all'] * 100:+.1f} % | {r['all+state'] * 100:+.1f} % "
            f"| {r['persistence'] * 100:+.1f} % | {r['open'] * 100:+.1f} % "
            f"| {(r['all+state'] - r['open']) * 100:+.1f} pts |"
        )
    lines += [
        "",
        "## Euros, hold-out (read after the decision)",
        "",
        "| phi | lead | combination | with state | persistence | better open | gap of with state |",
        "|---|---|---|---|---|---|---|",
    ]
    for phi in PHIS:
        for r in euro_rows(runs[phi], store_euro, "holdout"):
            lines.append(
                f"| {phi:g} | {r['lead']} | {r['all'] * 100:+.1f} % "
                f"| {r['all+state'] * 100:+.1f} % | {r['persistence'] * 100:+.1f} % "
                f"| {r['open'] * 100:+.1f} % | {(r['all+state'] - r['open']) * 100:+.1f} pts |"
            )
    lines += [
        "",
        "## Lag check: state against the last measured value, same lag (15 min, from 2025-08)",
        "",
        "| observation lag (min) | last measured MAE | state MAE | change |",
        "|---|---|---|---|",
    ]
    base_lag = v20.LAG_S
    meas_frame = measured(".")
    for lag_min in [22, 37, 52, 67]:
        v20.LAG_S = lag_min * 60
        lagged = add_state(v20.load(".").filter(pl.col("lead_min") == 15), meas_frame)
        lagged = lagged.filter(pl.col("month") >= v20.month_start(FIRST_TEST))
        level = float((lagged["level"] - lagged["actual_mw"]).abs().mean())
        state = float((lagged[f"state_{PHIS[-1]}"] - lagged["actual_mw"]).abs().mean())
        lines.append(
            f"| {lag_min} | {level:.1f} | {state:.1f} | {(state / level - 1) * 100:+.1f} % |"
        )
    v20.LAG_S = base_lag
    text = "\n".join(lines) + "\n"
    print(text)
    out = Path("spikes/output/v22_short_state.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)


if __name__ == "__main__":
    main()
