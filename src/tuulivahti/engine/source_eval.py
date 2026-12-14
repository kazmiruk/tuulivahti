"""Per-lead evaluation of the open forecasts and the horizon combination (M7, rolling origin).

Purpose: decide, for each lead, whether the combination beats the better open forecast
(persistence or FG-DA) on the test months and on the hold-out, both in megawatts and in euros at
the criterion spread, and measure what each input adds (leave one out). Every number is on the
same intervals for every column.
Inputs: the joined table of `engine/blend.join_inputs` (forecast columns, `actual_mw`,
`fg_da_mw`, `capacity_mw`), the quarter-hour day-ahead and imbalance prices (`Euro`), and
`BlendConfig`.
Outputs: one row per (lead, period) with the MAE of each column, the gain of the combination
over the better open forecast, months won, the 95 % interval of the daily difference (resampling
whole days, as the spec requires) and a 7-day block interval as a sensitivity check, and the
euro saving of the combination and of persistence with the euro gap; one row per (lead, variant)
for the ablation; and the recommendation per lead.
Explained in: openspec/changes/m7-horizon-models/specs/source-evaluation/spec.md and explainer.md
(How we know it works, Results).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl

from tuulivahti.config import BlendConfig
from tuulivahti.engine import blend
from tuulivahti.settle import HOURS_PER_STEP, settle_intervals

OPEN_COLUMNS = {"persistence": "persistence_mw", "fg-da": "fg_da_mw"}
BASELINE_COLUMNS = {"tv-kf": "p50_mw", "bg-curve": "bg_curve_mw"}
DRAWS = 2000
BLOCK_DAYS = 7
SEED = 7


@dataclass(frozen=True)
class Interval:
    low: float
    high: float


@dataclass(frozen=True)
class Euro:
    """Prices and fee for the euro part of the criterion (`settle.yaml`, `blend.yaml`).

    `prices` has one row per quarter hour with `target_start_utc`, `p_da` and `p_imb` (EUR/MWh).
    The spread is the criterion spread of `BlendConfig`.
    """

    prices: pl.DataFrame
    fee_eur_per_mwh: float
    spread_eur_per_mwh: float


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


def compare(frame: pl.DataFrame, cfg: BlendConfig, euro: Euro) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Per-lead table and ablation table on the intervals every variant scores.

    `frame` is the joined table (`blend.join_inputs`) with `actual_mw` and the forecast columns.
    Intervals without a day-ahead or imbalance price are dropped for every column, so the euro
    and megawatt numbers of a lead come from the same rows.
    """
    names = list(cfg.inputs)
    table = variants(names)
    base = frame.join(euro.prices, on="target_start_utc", how="left").drop_nulls(
        [
            "actual_mw",
            *OPEN_COLUMNS.values(),
            *BASELINE_COLUMNS.values(),
            "capacity_mw",
            "p_da",
            "p_imb",
        ]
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
            rows.append(_lead_row(sub, lead, period, cfg, euro))
        ablation.append(_ablation_row(joined.filter(pl.col("lead_min") == lead), lead, table))
    return pl.DataFrame(rows), pl.DataFrame(ablation)


def _mae(sub: pl.DataFrame, column: str) -> float:
    return float((sub[column] - sub["actual_mw"]).abs().mean())


def _cost(sub: pl.DataFrame, correction: str | None, euro: Euro) -> float:
    """Settlement cost in euros of the day-ahead position (FG-DA) plus an optional correction.

    The correction is the forecast in `correction` minus FG-DA, as in `vahti settle`: the
    intraday trade that moves the position to that forecast. `None` is FG-DA alone.
    """
    day_ahead = pl.col("fg_da_mw")
    q_id = pl.lit(0.0) if correction is None else (pl.col(correction) - day_ahead) * HOURS_PER_STEP
    positions = sub.select(
        (pl.col("actual_mw") * HOURS_PER_STEP).alias("q_actual_mwh"),
        (day_ahead * HOURS_PER_STEP).alias("q_da_mwh"),
        q_id.alias("q_id_mwh"),
        "p_da",
        "p_imb",
    )
    priced = settle_intervals(positions, fee=euro.fee_eur_per_mwh, spread=euro.spread_eur_per_mwh)
    return float(priced["cost_eur"].sum())


def euro_saving(sub: pl.DataFrame, correction: str, euro: Euro) -> float:
    """Share of the FG-DA settlement cost saved by the correction at the criterion spread."""
    base = _cost(sub, None, euro)
    if base == 0:
        return 0.0
    return 1.0 - _cost(sub, correction, euro) / base


def _daily_costs(sub: pl.DataFrame, correction: str | None, euro: Euro) -> pl.DataFrame:
    """Settlement cost per day (the evaluation's day) of FG-DA alone or with a correction."""
    day_ahead = pl.col("fg_da_mw")
    q_id = pl.lit(0.0) if correction is None else (pl.col(correction) - day_ahead) * HOURS_PER_STEP
    positions = sub.select(
        "day",
        (pl.col("actual_mw") * HOURS_PER_STEP).alias("q_actual_mwh"),
        (day_ahead * HOURS_PER_STEP).alias("q_da_mwh"),
        q_id.alias("q_id_mwh"),
        "p_da",
        "p_imb",
    )
    priced = settle_intervals(positions, fee=euro.fee_eur_per_mwh, spread=euro.spread_eur_per_mwh)
    return priced.group_by("day").agg(pl.col("cost_eur").sum()).sort("day")


def euro_interval(sub: pl.DataFrame, euro: Euro) -> Interval:
    """95 % day-bootstrap interval of the euro gap: combination minus the better open forecast.

    The better open forecast in euros is the larger of zero (FG-DA alone) and the persistence
    correction, as in `_lead_row`. The same days are drawn for every variant.
    """
    fg = _daily_costs(sub, None, euro)["cost_eur"].to_numpy()
    pers = _daily_costs(sub, OPEN_COLUMNS["persistence"], euro)["cost_eur"].to_numpy()
    comb = _daily_costs(sub, "blend::all", euro)["cost_eur"].to_numpy()
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, fg.size, (DRAWS, fg.size))
    base = fg[draws].sum(axis=1)
    saving_comb = 1.0 - comb[draws].sum(axis=1) / base
    saving_pers = 1.0 - pers[draws].sum(axis=1) / base
    gaps = saving_comb - np.maximum(0.0, saving_pers)
    return Interval(float(np.percentile(gaps, 2.5)), float(np.percentile(gaps, 97.5)))


def _lead_row(
    sub: pl.DataFrame, lead: int, period: str, cfg: BlendConfig, euro: Euro
) -> dict[str, object]:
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
    euro_blend = euro_saving(sub, "blend::all", euro)
    euro_persistence = euro_saving(sub, OPEN_COLUMNS["persistence"], euro)
    # the better open forecast in euros: persistence correction, or FG-DA alone (saving zero)
    euro_open = max(0.0, euro_persistence)
    euro_ci = euro_interval(sub, euro)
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
        "euro_spread": euro.spread_eur_per_mwh,
        "euro_blend": euro_blend,
        "euro_persistence": euro_persistence,
        "euro_gap": euro_blend - euro_open,
        "euro_ci_low": euro_ci.low,
        "euro_ci_high": euro_ci.high,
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

    Criterion (spec source-evaluation): on the test months and on the hold-out, lower MAE than
    the best open forecast and a saving in euros at the criterion spread larger than the best open
    forecast's; on the test months the 95 % interval of the daily MAE difference below zero and
    the 95 % interval of the daily euro gap above zero.
    """
    out = []
    for lead in sorted(table["lead_min"].unique().to_list()):
        test = table.filter((pl.col("lead_min") == lead) & (pl.col("period") == "test"))
        hold = table.filter((pl.col("lead_min") == lead) & (pl.col("period") == "holdout"))
        if test.is_empty():
            continue
        t = test.row(0, named=True)
        met = t["gain"] > 0 and t["ci_day_high"] < 0 and t["euro_gap"] > 0 and t["euro_ci_low"] > 0
        h = hold.row(0, named=True) if not hold.is_empty() else None
        if h is not None:
            met = met and h["gain"] > 0 and h["euro_gap"] > 0
        out.append(
            {
                "lead_min": lead,
                "recommended": "combination" if met else t["best_open"],
                "criterion_met": bool(met),
                "test_gain": t["gain"],
                "holdout_gain": h["gain"] if h is not None else None,
                "test_euro_gap": t["euro_gap"],
                "test_euro_ci_low": t["euro_ci_low"],
                "test_euro_ci_high": t["euro_ci_high"],
                "holdout_euro_gap": h["euro_gap"] if h is not None else None,
            }
        )
    return pl.DataFrame(out)


def render(table: pl.DataFrame, ablation: pl.DataFrame, rec: pl.DataFrame) -> str:
    """Markdown report: per lead and period, the ablation, the euros and the recommendation."""
    spread = table["euro_spread"][0] if not table.is_empty() else 0.0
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
        f"## Euros at {spread:g} EUR/MWh spread (share of the FG-DA settlement cost saved)",
        "",
        "| lead | period | combination | persistence | better open in euros | euro gap "
        "| 95 % interval of the gap (test) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in table.sort("lead_min", "period").iter_rows(named=True):
        open_euro = max(0.0, r["euro_persistence"])
        lines.append(
            f"| {r['lead_min']} | {r['period']} | {r['euro_blend'] * 100:+.1f} % "
            f"| {r['euro_persistence'] * 100:+.1f} % | {open_euro * 100:+.1f} % "
            f"| {r['euro_gap'] * 100:+.1f} pts "
            f"| {r['euro_ci_low'] * 100:+.1f} .. {r['euro_ci_high'] * 100:+.1f} pts |"
        )
    lines += [
        "",
        "## Recommendation per lead (success criterion of the spec)",
        "",
        "| lead | recommended | criterion met | test gain | hold-out gain | test euro gap "
        "| hold-out euro gap |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rec.sort("lead_min").iter_rows(named=True):
        hold = "-" if r["holdout_gain"] is None else f"{r['holdout_gain'] * 100:+.1f} %"
        hold_euro = (
            "-" if r["holdout_euro_gap"] is None else f"{r['holdout_euro_gap'] * 100:+.1f} pts"
        )
        lines.append(
            f"| {r['lead_min']} | {r['recommended']} | {'yes' if r['criterion_met'] else 'no'} "
            f"| {r['test_gain'] * 100:+.1f} % | {hold} "
            f"| {r['test_euro_gap'] * 100:+.1f} pts | {hold_euro} |"
        )
    return "\n".join(lines) + "\n"


LIVE_MAE_COLUMNS = (
    "blend_mw",
    "persistence_mw",
    "fg_da_mw",
    "p50_mw",
    "bg_curve_mw",
)


def live_table(live: pl.DataFrame) -> pl.DataFrame:
    """Mean absolute error per lead on live combination rows only (`replay = false`).

    Uses the forecasts stored in `data/nowcast/blend/forecasts.parquet`, not the rolling
    replay evaluation. Intervals without `actual_mw` or `blend_mw` are dropped per lead.
    """
    part = live.filter(~pl.col("replay"))
    if part.is_empty():
        return pl.DataFrame(
            schema={
                "lead_min": pl.Int32,
                "n": pl.UInt32,
                "cycles": pl.UInt32,
                "first_issued_utc": pl.Datetime("us", "UTC"),
                "last_issued_utc": pl.Datetime("us", "UTC"),
                "blend_mae": pl.Float64,
                "persistence_mae": pl.Float64,
                "fg_da_mae": pl.Float64,
                "tv_kf_mae": pl.Float64,
                "bg_curve_mae": pl.Float64,
                "best_open": pl.String,
                "best_open_mae": pl.Float64,
                "gain": pl.Float64,
            }
        )
    rows: list[dict[str, object]] = []

    def _mae(sub: pl.DataFrame, col: str) -> float:
        scored = sub.filter(pl.col("actual_mw").is_not_null(), pl.col(col).is_not_null())
        if scored.is_empty():
            return float("nan")
        return float((scored["actual_mw"] - scored[col]).abs().mean())

    for lead in sorted(part["lead_min"].unique().to_list()):
        sub = part.filter(pl.col("lead_min") == lead)
        scored = sub.filter(pl.col("actual_mw").is_not_null(), pl.col("blend_mw").is_not_null())
        if scored.is_empty():
            continue
        errors = {
            name: _mae(sub, col)
            for name, col in zip(
                ("blend", "persistence", "fg_da", "tv_kf", "bg_curve"),
                LIVE_MAE_COLUMNS,
                strict=True,
            )
        }
        pers = float(errors["persistence"])
        fg = float(errors["fg_da"])
        best_open = "persistence" if pers <= fg else "fg-da"
        best_mae = min(pers, fg)
        rows.append(
            {
                "lead_min": int(lead),
                "n": scored.height,
                "cycles": scored["issued_at_utc"].n_unique(),
                "first_issued_utc": sub["issued_at_utc"].min(),
                "last_issued_utc": sub["issued_at_utc"].max(),
                "blend_mae": float(errors["blend"]),
                "persistence_mae": pers,
                "fg_da_mae": fg,
                "tv_kf_mae": float(errors["tv_kf"]),
                "bg_curve_mae": float(errors["bg_curve"]),
                "best_open": best_open,
                "best_open_mae": best_mae,
                "gain": 1.0 - float(errors["blend"]) / best_mae if best_mae else 0.0,
            }
        )
    return pl.from_dicts(rows, infer_schema_length=None)


def render_live(table: pl.DataFrame, *, live_label: str) -> str:
    """Markdown report of the live MAE table (task 4.3)."""
    lines = [
        "# Horizon combination: live MAE (replay = false)",
        "",
        f"Label: {live_label}. These rows are not used in `vahti blend --evaluate`.",
        "",
        "| lead | intervals | cycles | combination | persistence | FG-DA | TV-KF | background "
        "| best open | gain | first issued (UTC) | last issued (UTC) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    if table.is_empty():
        lines.append("| — | 0 | 0 | — | — | — | — | — | — | — | — | — |")
        return "\n".join(lines) + "\n"
    for r in table.sort("lead_min").iter_rows(named=True):
        lines.append(
            f"| {r['lead_min']} | {r['n']} | {r['cycles']} | {r['blend_mae']:.0f} "
            f"| {r['persistence_mae']:.0f} | {r['fg_da_mae']:.0f} | {r['tv_kf_mae']:.0f} "
            f"| {r['bg_curve_mae']:.0f} | {r['best_open']} {r['best_open_mae']:.0f} "
            f"| {r['gain'] * 100:+.1f} % | {r['first_issued_utc']} | {r['last_issued_utc']} |"
        )
    return "\n".join(lines) + "\n"
