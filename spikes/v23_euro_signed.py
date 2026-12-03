#!/usr/bin/env python3
"""V23 spike: why does the combination lose in euros while it wins in megawatts, and how sure is it?

Purpose: follow-up of V21 (addendum 2026-12-03). The euro saving depends on the sign of the
imbalance and on the price spread, not on the size of the error. This spike splits the settlement
cost of FG-DA alone, FG-DA with the persistence correction and FG-DA with the combination into the
short side (produced less than the position) and the long side (produced more), reports the signed
bias of each forecast, and bootstraps the euro gap of the combination against the better open
forecast per lead by resampling whole days (same days for every variant).
Inputs: the joined table as the evaluation builds it (`engine/blend_job._inputs`, the replay of
`engine/blend.replay` with all inputs), the quarter-hour prices of `blend_job.evaluation_euro`,
`config/settle.yaml` (fee) and `config/blend.yaml` (criterion spread, 5 EUR/MWh). No live calls.
Outputs: `spikes/output/v23_euro_signed.md`, printed to stdout.
Conventions: a correction is the forecast minus FG-DA, as in `vahti settle`; the position error is
actual minus the position (positive = long). Costs are in EUR, positive = expense; the day of an
interval is its target day (UTC). The hold-out is read in the same run; it does not choose anything.
Reference: openspec/changes/m7-horizon-models/explainer.md (Results, euro part);
docs/verification.md (V21 addendum).

Run: .venv/bin/python spikes/v23_euro_signed.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tuulivahti.cli import _open_project  # noqa: E402
from tuulivahti.config import load_blend_config, load_settle_config  # noqa: E402
from tuulivahti.engine import blend  # noqa: E402
from tuulivahti.engine import source_eval as se
from tuulivahti.engine.blend_job import _inputs, evaluation_euro  # noqa: E402
from tuulivahti.settle import HOURS_PER_STEP, settle_intervals  # noqa: E402

DRAWS = 2000
SEED = 7
OUTPUT = Path("spikes/output/v23_euro_signed.md")


def joined_rows() -> tuple[pl.DataFrame, se.Euro, object, object, object]:
    paths, _catalog, store, _ = _open_project(Path("."))
    cfg = load_blend_config(paths.config_dir / "blend.yaml")
    settle_cfg = load_settle_config(paths.config_dir / "settle.yaml")
    euro = evaluation_euro(store, cfg, settle_cfg)
    frame = _inputs(store, paths.data_dir / "nowcast", cfg)
    base = frame.join(euro.prices, on="target_start_utc", how="left").drop_nulls(
        [
            "actual_mw",
            "persistence_mw",
            "p50_mw",
            "bg_curve_mw",
            "fg_da_mw",
            "capacity_mw",
            "p_da",
            "p_imb",
        ]
    )
    scored, _fits = blend.replay(base, cfg)
    joined = base.join(
        scored.select("issued_at_utc", "lead_min", "target_start_utc", "blend_mw"),
        on=["issued_at_utc", "lead_min", "target_start_utc"],
    ).drop_nulls("blend_mw")
    first_data = base["issued_at_utc"].dt.truncate("1mo").min()
    first_test = blend.shift_months(first_data, cfg.train_months)
    joined = joined.filter(pl.col("issued_at_utc") >= first_test)
    months = joined["issued_at_utc"].dt.truncate("1mo").unique().sort()
    holdout_from = months[-cfg.holdout_months]
    joined = joined.with_columns(
        (pl.col("issued_at_utc").dt.truncate("1mo") >= holdout_from).alias("holdout"),
        pl.col("target_start_utc").dt.truncate("1d").alias("day"),
    )
    return joined, euro, cfg, first_test, holdout_from


VARIANTS = {"fg-da": None, "persistence": "persistence_mw", "combination": "blend_mw"}


def positions(sub: pl.DataFrame, correction: str | None, euro: se.Euro) -> pl.DataFrame:
    """Settlement table of one variant on the rows of `sub`, with cost parts per interval."""
    da = pl.col("fg_da_mw")
    q_id = pl.lit(0.0) if correction is None else (pl.col(correction) - da) * HOURS_PER_STEP
    frame = sub.select(
        "lead_min",
        "holdout",
        "day",
        (pl.col("actual_mw") * HOURS_PER_STEP).alias("q_actual_mwh"),
        (da * HOURS_PER_STEP).alias("q_da_mwh"),
        q_id.alias("q_id_mwh"),
        "p_da",
        "p_imb",
        (pl.col("actual_mw") - da).alias("err_fg"),
        (pl.col("actual_mw") - (pl.col(correction) if correction else da)).alias("err_pos"),
    )
    return settle_intervals(frame, fee=euro.fee_eur_per_mwh, spread=euro.spread_eur_per_mwh)


def side_cost(priced: pl.DataFrame) -> dict[str, float]:
    """Imbalance cost split into the short side (delta < 0) and the long side (delta > 0)."""
    short = priced.filter(pl.col("delta_mwh") < 0)
    long_ = priced.filter(pl.col("delta_mwh") > 0)
    return {
        "imb_short_meur": float(short["cost_imbalance_eur"].sum()) / 1e6,
        "imb_long_meur": float(long_["cost_imbalance_eur"].sum()) / 1e6,
        "fee_meur": float(priced["cost_fee_eur"].sum()) / 1e6,
        "intraday_meur": float(priced["cost_intraday_eur"].sum()) / 1e6,
        "total_meur": float(priced["cost_eur"].sum()) / 1e6,
        "abs_imb_gwh": float(priced["delta_mwh"].abs().sum()) / 1e3,
        "abs_id_gwh": float(priced["q_id_mwh"].abs().sum()) / 1e3,
    }


def daily_costs(sub: pl.DataFrame, correction: str | None, euro: se.Euro) -> np.ndarray:
    priced = positions(sub, correction, euro)
    return priced.group_by("day").agg(pl.col("cost_eur").sum()).sort("day")["cost_eur"].to_numpy()


def euro_gap_interval(sub: pl.DataFrame, euro: se.Euro) -> tuple[float, float, float]:
    """Point gap and 95 % day-bootstrap interval of the combination against the better open."""
    fg = daily_costs(sub, None, euro)
    pers = daily_costs(sub, "persistence_mw", euro)
    comb = daily_costs(sub, "blend_mw", euro)

    def gap(idx: np.ndarray) -> float:
        base = fg[idx].sum()
        saving_comb = 1.0 - comb[idx].sum() / base
        saving_pers = 1.0 - pers[idx].sum() / base
        return saving_comb - max(0.0, saving_pers)

    days = np.arange(fg.size)
    point = gap(days)
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, fg.size, (DRAWS, fg.size))
    base = fg[draws].sum(axis=1)
    saving_comb = 1.0 - comb[draws].sum(axis=1) / base
    saving_pers = 1.0 - pers[draws].sum(axis=1) / base
    means = saving_comb - np.maximum(0.0, saving_pers)
    return point, float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def main() -> None:
    joined, euro, cfg, first_test, holdout_from = joined_rows()
    lines = [
        "# V23: euro cost of the combination, split by side, and the euro gap with an interval",
        "",
        f"Spread {euro.spread_eur_per_mwh:g} EUR/MWh, fee {euro.fee_eur_per_mwh:g} EUR/MWh; "
        f"test months from "
        f"{first_test.date().isoformat()}, hold-out from {holdout_from.date().isoformat()}.",
        "",
        "## Cost by side (M EUR; GWh of position error; positive cost = expense)",
        "",
        "| lead | period | variant | short side | long side | fee | intraday | total "
        "| GWh error | GWh intraday |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    bias_lines = [
        "",
        "## Signed bias of the position error (MW, actual minus position; mean over the period)",
        "",
        "| lead | period | FG-DA | persistence | combination | mean spread (EUR/MWh) |",
        "|---|---|---|---|---|---|",
    ]
    gap_lines = [
        "",
        "## Euro gap of the combination against the better open forecast (spread 5 EUR/MWh)",
        "",
        "| lead | period | gap (points) | 95 % day interval (points) | days |",
        "|---|---|---|---|---|",
    ]
    for lead in sorted(joined["lead_min"].unique().to_list()):
        for hold in (False, True):
            sub = joined.filter((pl.col("lead_min") == lead) & (pl.col("holdout") == hold))
            if sub.is_empty():
                continue
            period = "hold-out" if hold else "test"
            for name, correction in VARIANTS.items():
                parts = side_cost(positions(sub, correction, euro))
                lines.append(
                    f"| {lead} | {period} | {name} | {parts['imb_short_meur']:.2f} "
                    f"| {parts['imb_long_meur']:.2f} | {parts['fee_meur']:.2f} "
                    f"| {parts['intraday_meur']:.2f} | {parts['total_meur']:.2f} "
                    f"| {parts['abs_imb_gwh']:.0f} | {parts['abs_id_gwh']:.0f} |"
                )
            bias = {
                name: float((sub["actual_mw"] - (sub[col] if col else sub["fg_da_mw"])).mean())
                for name, col in VARIANTS.items()
            }
            spread = float((sub["p_da"] - sub["p_imb"]).mean())
            bias_lines.append(
                f"| {lead} | {period} | {bias['fg-da']:+.1f} | {bias['persistence']:+.1f} "
                f"| {bias['combination']:+.1f} | {spread:+.1f} |"
            )
            point, low, high = euro_gap_interval(sub, euro)
            gap_lines.append(
                f"| {lead} | {period} | {point * 100:+.1f} | {low * 100:+.1f} .. {high * 100:+.1f} "
                f"| {sub['day'].n_unique()} |"
            )
    text = "\n".join(lines + bias_lines + gap_lines) + "\n"
    print(text)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(text)


if __name__ == "__main__":
    main()
