"""Per-lead evaluation of the open forecasts and the horizon combination (M7, rolling origin).

Purpose: decide, for each lead, whether the combination beats the better open forecast
(persistence or FG-DA) on the test months and on the hold-out, and measure what each input adds
(leave one out). Every number is on the same intervals for every column.
Inputs: the joined table of `engine/blend.join_inputs` (forecast columns, `actual_mw`,
`fg_da_mw`, `capacity_mw`) and `BlendConfig`.
Outputs: one row per (lead, period) with the MAE of each column, the gain of the combination
over the better open forecast, months won, the 95 % interval of the daily difference (resampling
whole days, as the spec requires) and a 7-day block interval as a sensitivity check; one row per
(lead, variant) for the ablation; and the recommendation per lead.
Explained in: openspec/changes/m7-horizon-models/specs/source-evaluation/spec.md and explainer.md
(How we know it works, Results).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl

from tuulivahti.config import BlendConfig
from tuulivahti.engine import blend

OPEN_COLUMNS = {"persistence": "persistence_mw", "fg-da": "fg_da_mw"}
BASELINE_COLUMNS = {"tv-kf": "p50_mw", "bg-curve": "bg_curve_mw"}
DRAWS = 2000
BLOCK_DAYS = 7
SEED = 7


@dataclass(frozen=True)
class Interval:
    low: float
    high: float


def variants(inputs: list[str]) -> dict[str, list[str]]:
    """The full combination, each input left out in turn, and persistence plus FG-DA alone."""
    out: dict[str, list[str]] = {"all": list(inputs)}
    for name in inputs:
        rest = [other for other in inputs if other != name]
        if rest:
            out[f"without {name}"] = rest
    if "fg-da" in inputs:
        out["persistence + fg-da"] = ["fg-da"]
    return out


def _bootstrap(daily: np.ndarray, block: int | None) -> Interval:
    """95 % interval of the mean of `daily`; `block` None resamples single days, else blocks."""
    rng = np.random.default_rng(SEED)
    n = daily.size
    means = np.empty(DRAWS)
    if block is None:
        draws = rng.integers(0, n, (DRAWS, n))
        means[:] = daily[draws].mean(axis=1)
    else:
        for i in range(DRAWS):
            starts = rng.integers(0, n - block + 1, -(-n // block))
            means[i] = np.concatenate([daily[s : s + block] for s in starts])[:n].mean()
    return Interval(float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)))


def _scored(frame: pl.DataFrame, cfg: BlendConfig, inputs: list[str]) -> pl.DataFrame:
    """Blend of one variant, rolling origin, as the replay job computes it."""
    variant_cfg = cfg.model_copy(update={"inputs": inputs})
    scored, _fits = blend.replay(frame, variant_cfg)
    return scored.select("issued_at_utc", "lead_min", "target_start_utc", "blend_mw")


def compare(frame: pl.DataFrame, cfg: BlendConfig) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Per-lead table and ablation table on the intervals every variant scores.

    `frame` is the joined table (`blend.join_inputs`) with `actual_mw` and the forecast columns.
    """
    names = list(cfg.inputs)
    table = variants(names)
    base = frame.drop_nulls(
        ["actual_mw", *OPEN_COLUMNS.values(), *BASELINE_COLUMNS.values(), "capacity_mw"]
    )
    joined = base
    for label, inputs in table.items():
        scored = _scored(base, cfg, inputs).rename({"blend_mw": f"blend::{label}"})
        joined = joined.join(scored, on=["issued_at_utc", "lead_min", "target_start_utc"])
    joined = joined.drop_nulls([f"blend::{label}" for label in table])
    if joined.is_empty():
        raise blend.BlendError("no interval is scored by every variant")

    # test months start when the training window is complete (earlier months fit on less)
    first_data = base["issued_at_utc"].dt.truncate("1mo").min()
    first_test = blend.shift_months(first_data, cfg.train_months)
    joined = joined.filter(pl.col("issued_at_utc") >= first_test)
    if joined.is_empty():
        raise blend.BlendError("no test month after the first full training window")
    months = joined["issued_at_utc"].dt.truncate("1mo").unique().sort()
    holdout_from = (
        months[-cfg.holdout_months]
        if cfg.holdout_months and len(months) > cfg.holdout_months
        else None
    )
    joined = joined.with_columns(
        pl.col("issued_at_utc").dt.truncate("1d").alias("day"),
        (
            pl.col("issued_at_utc").dt.truncate("1mo") >= holdout_from
            if holdout_from is not None
            else pl.lit(False)
        ).alias("holdout"),
    )
    rows = []
    ablation = []
    for lead in sorted(joined["lead_min"].unique().to_list()):
        for period in ("test", "holdout"):
            sub = joined.filter(pl.col("lead_min") == lead)
            sub = sub.filter(pl.col("holdout") if period == "holdout" else ~pl.col("holdout"))
            if sub.is_empty():
                continue
            rows.append(_lead_row(sub, lead, period, cfg))
        ablation.append(_ablation_row(joined.filter(pl.col("lead_min") == lead), lead, table))
    return pl.DataFrame(rows), pl.DataFrame(ablation)


def _mae(sub: pl.DataFrame, column: str) -> float:
    return float((sub[column] - sub["actual_mw"]).abs().mean())


def _lead_row(sub: pl.DataFrame, lead: int, period: str, cfg: BlendConfig) -> dict[str, object]:
    maes = {
        "persistence": _mae(sub, OPEN_COLUMNS["persistence"]),
        "fg-da": _mae(sub, OPEN_COLUMNS["fg-da"]),
        "tv-kf": _mae(sub, BASELINE_COLUMNS["tv-kf"]),
        "bg-curve": _mae(sub, BASELINE_COLUMNS["bg-curve"]),
        "blend": _mae(sub, "blend::all"),
    }
    best = min(OPEN_COLUMNS, key=lambda name: maes[name])
    open_col = OPEN_COLUMNS[best]
    diff = sub.with_columns(
        (
            (pl.col("blend::all") - pl.col("actual_mw")).abs()
            - (pl.col(open_col) - pl.col("actual_mw")).abs()
        ).alias("diff")
    )
    daily = diff.group_by("day").agg(pl.col("diff").mean()).sort("day")["diff"].to_numpy()
    monthly = diff.group_by(pl.col("issued_at_utc").dt.truncate("1mo")).agg(pl.col("diff").mean())
    daily_ci = _bootstrap(daily, None)
    block_ci = _bootstrap(daily, BLOCK_DAYS)
    gain = 1.0 - maes["blend"] / maes[best] if maes[best] > 0 else 0.0
    return {
        "lead_min": lead,
        "period": period,
        "n": sub.height,
        "days": int(daily.size),
        "blend_mae": maes["blend"],
        "persistence_mae": maes["persistence"],
        "fg_da_mae": maes["fg-da"],
        "tv_kf_mae": maes["tv-kf"],
        "bg_curve_mae": maes["bg-curve"],
        "best_open": best,
        "best_open_mae": maes[best],
        "gain": gain,
        "months_won": int((monthly["diff"] < 0).sum()),
        "months": monthly.height,
        "ci_day_low": daily_ci.low,
        "ci_day_high": daily_ci.high,
        "ci_block_low": block_ci.low,
        "ci_block_high": block_ci.high,
    }


def _ablation_row(sub: pl.DataFrame, lead: int, table: dict[str, list[str]]) -> dict[str, object]:
    best = min(OPEN_COLUMNS, key=lambda name: _mae(sub, OPEN_COLUMNS[name]))
    best_mae = _mae(sub, OPEN_COLUMNS[best])
    row: dict[str, object] = {"lead_min": lead, "best_open": best, "best_open_mae": best_mae}
    for label in table:
        mae = _mae(sub, f"blend::{label}")
        row[f"gain::{label}"] = 1.0 - mae / best_mae if best_mae > 0 else 0.0
    return row


def recommendation(table: pl.DataFrame) -> pl.DataFrame:
    """Per lead: the combination when the success criterion holds, else the better open forecast.

    Criterion (spec source-evaluation): lower MAE than the best open forecast on the test months
    and on the hold-out, and the 95 % interval of the daily difference on the test months below
    zero.
    """
    out = []
    for lead in sorted(table["lead_min"].unique().to_list()):
        test = table.filter((pl.col("lead_min") == lead) & (pl.col("period") == "test"))
        hold = table.filter((pl.col("lead_min") == lead) & (pl.col("period") == "holdout"))
        if test.is_empty():
            continue
        t = test.row(0, named=True)
        met = t["gain"] > 0 and t["ci_day_high"] < 0
        if not hold.is_empty():
            met = met and hold.row(0, named=True)["gain"] > 0
        out.append(
            {
                "lead_min": lead,
                "recommended": "combination" if met else t["best_open"],
                "criterion_met": bool(met),
                "test_gain": t["gain"],
                "holdout_gain": hold.row(0, named=True)["gain"] if not hold.is_empty() else None,
            }
        )
    return pl.DataFrame(out)


def render(table: pl.DataFrame, ablation: pl.DataFrame, rec: pl.DataFrame) -> str:
    """Markdown report: per lead and period, the ablation and the recommendation."""
    lines = [
        "# Horizon combination: evaluation per lead",
        "",
        "Mean absolute error in MW on the intervals every variant scores; gain against the "
        "better open forecast (persistence or FG-DA); 95 % interval of the mean daily difference "
        "(resampling days) and of the 7-day block mean, in MW (below zero favours the "
        "combination).",
        "",
        "| lead | period | days | combination | persistence | FG-DA | TV-KF | background "
        "| best open | gain | months won | day interval | block interval |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in table.sort("lead_min", "period").iter_rows(named=True):
        lines.append(
            f"| {r['lead_min']} | {r['period']} | {r['days']} | {r['blend_mae']:.0f} "
            f"| {r['persistence_mae']:.0f} | {r['fg_da_mae']:.0f} | {r['tv_kf_mae']:.0f} "
            f"| {r['bg_curve_mae']:.0f} | {r['best_open']} {r['best_open_mae']:.0f} "
            f"| {r['gain'] * 100:+.1f} % | {r['months_won']}/{r['months']} "
            f"| {r['ci_day_low']:+.0f} .. {r['ci_day_high']:+.0f} "
            f"| {r['ci_block_low']:+.0f} .. {r['ci_block_high']:+.0f} |"
        )
    gain_cols = [c for c in ablation.columns if c.startswith("gain::")]
    lines += [
        "",
        "## Contribution of each input (gain against the better open forecast)",
        "",
        "| lead | best open | " + " | ".join(c.removeprefix("gain::") for c in gain_cols) + " |",
        "|---|---|" + "---|" * len(gain_cols),
    ]
    for r in ablation.sort("lead_min").iter_rows(named=True):
        cells = " | ".join(f"{r[c] * 100:+.1f} %" for c in gain_cols)
        lines.append(f"| {r['lead_min']} | {r['best_open']} | {cells} |")
    lines += [
        "",
        "## Recommendation per lead (success criterion of the spec)",
        "",
        "| lead | recommended | criterion met | test gain | hold-out gain |",
        "|---|---|---|---|---|",
    ]
    for r in rec.sort("lead_min").iter_rows(named=True):
        hold = "-" if r["holdout_gain"] is None else f"{r['holdout_gain'] * 100:+.1f} %"
        lines.append(
            f"| {r['lead_min']} | {r['recommended']} | {'yes' if r['criterion_met'] else 'no'} "
            f"| {r['test_gain'] * 100:+.1f} % | {hold} |"
        )
    return "\n".join(lines) + "\n"
