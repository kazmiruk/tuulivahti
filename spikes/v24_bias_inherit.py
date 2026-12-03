#!/usr/bin/env python3
"""V24 spike: does the combination inherit FG-DA's signed bias, and would a trailing bias term help?

Purpose: step 2 after V23 (addendum 2026-12-03). V23 found that the euro gap follows the signed
position error times the spread, which MAE does not see, and that the combination's monthly bias
has the sign of FG-DA's. This spike tests two things, without changing the combination:
  (a) inheritance: per lead, the monthly mean error of the combination against the monthly mean
      error of FG-DA (slope, correlation, sign agreement), with the mean FG-DA weight from the fits;
  (b) correction: the combination plus a bias term that is the mean signed error of the combination
      over the trailing 7 or 30 days, using only targets known at issue time (interval end plus the
      22-minute observation lag, i.e. target start + 37 min <= issue). The corrected forecast is
      clipped to 0..capacity as the combination is. An oracle variant (the realised monthly mean of
      the combination's error) is shown only as a diagnostic: it uses the future and is not usable.
Inputs: the joined replay table of `spikes/v23_euro_signed.joined_rows()`, the fits in
`data/nowcast/blend/fits.parquet`. No live calls.
Outputs: `spikes/output/v24_bias_inherit.md`, printed to stdout.
Conventions: error = actual minus forecast (positive = production above the forecast); the euro
gap is the share of FG-DA settlement cost saved by the variant minus the better open forecast
(`euro_gap_interval`, 2000 day draws, same days for all variants). The hold-out is reported in the
same run; it does not choose a window or a variant.
Reference: spikes/v23_euro_signed.py; openspec/changes/m7-horizon-models/design.md (D2: no
intercept); docs/verification.md (V23 row).

Run: .venv/bin/python spikes/v24_bias_inherit.py
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v23_euro_signed import euro_gap_interval, joined_rows  # noqa: E402

OUTPUT = Path("spikes/output/v24_bias_inherit.md")
FITS = Path("data/nowcast/blend/fits.parquet")
LAG = timedelta(minutes=37)  # 15-minute interval end plus 22-minute observation lag
WINDOWS_DAYS = (7, 30)
MIN_COVER = 0.8  # share of the window that must hold known targets, else no correction
STEP_S = 900


def trailing_bias(rows: pl.DataFrame, window_days: int) -> np.ndarray:
    """Mean signed combination error over the trailing window of targets known at issue time.

    `rows` is one lead, sorted by target. A target counts only when target + LAG <= issue, so the
    current row and every later target are excluded. Zero where the window is too thin.
    """
    target = rows["target_start_utc"].dt.epoch("s").to_numpy().astype(float)
    issue = rows["issued_at_utc"].dt.epoch("s").to_numpy().astype(float)
    error = (rows["actual_mw"] - rows["blend_mw"]).to_numpy()
    cumulative = np.concatenate([[0.0], np.cumsum(error)])
    lag_s = LAG.total_seconds()
    window_s = window_days * 86400.0
    known_until = np.searchsorted(target, issue - lag_s, side="right")
    known_from = np.searchsorted(target, issue - lag_s - window_s, side="right")
    count = known_until - known_from
    total = cumulative[known_until] - cumulative[known_from]
    needed = MIN_COVER * window_s / STEP_S
    return np.where(count >= needed, total / np.maximum(count, 1), 0.0)


def add_variants(joined: pl.DataFrame) -> pl.DataFrame:
    """Per lead: the corrected forecasts next to the combination."""
    frames = []
    for lead in sorted(joined["lead_min"].unique().to_list()):
        rows = joined.filter(pl.col("lead_min") == lead).sort("target_start_utc")
        rows = rows.with_columns(
            pl.Series("bias_7", trailing_bias(rows, WINDOWS_DAYS[0])),
            pl.Series("bias_30", trailing_bias(rows, WINDOWS_DAYS[1])),
            (pl.col("actual_mw") - pl.col("blend_mw")).alias("err_blend"),
        )
        monthly = (
            rows.with_columns(month=pl.col("issued_at_utc").dt.truncate("1mo"))
            .group_by("month")
            .agg(pl.col("err_blend").mean().alias("oracle_bias"))
        )
        rows = rows.with_columns(month=pl.col("issued_at_utc").dt.truncate("1mo")).join(
            monthly, on="month", how="left"
        )
        frames.append(
            rows.with_columns(
                (pl.col("blend_mw") + pl.col("bias_7"))
                .clip(0.0, pl.col("capacity_mw"))
                .alias("adj_7"),
                (pl.col("blend_mw") + pl.col("bias_30"))
                .clip(0.0, pl.col("capacity_mw"))
                .alias("adj_30"),
                (pl.col("blend_mw") + pl.col("oracle_bias"))
                .clip(0.0, pl.col("capacity_mw"))
                .alias("adj_oracle"),
            )
        )
    return pl.concat(frames)


def inheritance(joined: pl.DataFrame) -> list[str]:
    """Monthly mean error of the combination against monthly mean error of FG-DA, per lead."""
    fits = pl.read_parquet(FITS).filter(pl.col("available"))
    monthly = (
        joined.with_columns(
            month=pl.col("issued_at_utc").dt.truncate("1mo"),
            e_comb=pl.col("actual_mw") - pl.col("blend_mw"),
            e_fg=pl.col("actual_mw") - pl.col("fg_da_mw"),
        )
        .group_by("lead_min", "month")
        .agg(pl.col("e_comb").mean(), pl.col("e_fg").mean())
        .sort("lead_min", "month")
    )
    lines = [
        "## (a) Inheritance: monthly mean error of the combination against FG-DA's",
        "",
        "Slope of the combination's monthly bias on FG-DA's monthly bias (a slope equal to the "
        "FG-DA weight would mean full pass-through of the offset). Sign agreement: share of months "
        "where both have the same sign.",
        "",
        "| lead | months | slope | correlation | mean w FG-DA (fits) | sign agreement |",
        "|---|---|---|---|---|---|",
    ]
    for lead in sorted(monthly["lead_min"].unique().to_list()):
        part = monthly.filter(pl.col("lead_min") == lead)
        x = part["e_fg"].to_numpy()
        y = part["e_comb"].to_numpy()
        slope = float(np.polyfit(x, y, 1)[0])
        corr = float(np.corrcoef(x, y)[0, 1])
        agree = float(np.mean(np.sign(x) == np.sign(y)))
        w_fg = float(fits.filter(pl.col("lead_min") == lead)["w_fg-da"].mean())
        lines.append(
            f"| {lead} | {part.height} | {slope:+.2f} | {corr:+.2f} | {w_fg:+.2f} | {agree:.0%} |"
        )
    return lines


def variants_table(joined: pl.DataFrame, euro) -> list[str]:
    columns = {
        "combination": "blend_mw",
        "bias 7 d": "adj_7",
        "bias 30 d": "adj_30",
        "oracle month (not usable)": "adj_oracle",
    }
    lines = [
        "## (b) Correction: MAE gain against the better open forecast, mean bias and euro gap",
        "",
        "Gain: 1 minus the variant's MAE over the better open forecast's MAE on the same "
        "intervals. Mean bias: actual minus forecast, MW. Euro gap: points of the FG-DA cost "
        "saved, variant minus the better open, with the 95 % day interval (2000 draws, same "
        "days). Hold-out is reported and not used for any choice.",
        "",
        "| lead | period | variant | MAE (MW) | gain | mean bias (MW) | euro gap (points) "
        "| 95 % interval (points) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for lead in sorted(joined["lead_min"].unique().to_list()):
        for hold in (False, True):
            sub = joined.filter((pl.col("lead_min") == lead) & (pl.col("holdout") == hold))
            if sub.is_empty():
                continue
            period = "hold-out" if hold else "test"
            best_open = min(
                float((sub["actual_mw"] - sub["persistence_mw"]).abs().mean()),
                float((sub["actual_mw"] - sub["fg_da_mw"]).abs().mean()),
            )
            for name, column in columns.items():
                mae = float((sub["actual_mw"] - sub[column]).abs().mean())
                bias = float((sub["actual_mw"] - sub[column]).mean())
                as_blend = sub.with_columns(pl.col(column).alias("blend_mw"))
                point, low, high = euro_gap_interval(as_blend, euro)
                lines.append(
                    f"| {lead} | {period} | {name} | {mae:.0f} "
                    f"| {(1 - mae / best_open) * 100:+.1f} % "
                    f"| {bias:+.1f} | {point * 100:+.1f} | {low * 100:+.1f} .. {high * 100:+.1f} |"
                )
    return lines


def main() -> None:
    joined, euro, cfg, first_test, holdout_from = joined_rows()
    joined = add_variants(joined)
    lines = [
        "# V24: does the combination inherit FG-DA's bias, and does a trailing bias term help?",
        "",
        f"Spread {euro.spread_eur_per_mwh:g} EUR/MWh, fee {euro.fee_eur_per_mwh:g} EUR/MWh; "
        f"test months "
        f"from {first_test.date().isoformat()}, hold-out from {holdout_from.date().isoformat()}. "
        f"Trailing windows {WINDOWS_DAYS} days, known targets only (target + 37 min <= issue).",
        "",
    ]
    lines += inheritance(joined) + [""] + variants_table(joined, euro)
    text = "\n".join(lines) + "\n"
    print(text)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(text)


if __name__ == "__main__":
    main()
