#!/usr/bin/env python3
"""V18 spike: does the satellite departure carry information about the fleet's wind correction?

Purpose: before the satellite wind is fed into the filter (M6 task 2b.5), measure how well the
mean AMV departure from ECMWF in a box and layer (observation minus model, from `vahti departures`)
agrees with the correction the production implies (effective wind minus background wind), hour by
hour, and at which delay.
Inputs: the local store (departure series `amv_dep_bias_*`, production, replay forecasts and fits)
and the period `--from/--to` (UTC dates, at most the satellite period).
Outputs: a table on stdout: for each box and layer the correlation of the departure with the
correction at delays 0..36 h (departure earlier than the correction), the number of hours at the
best delay, the slope (correction per m/s of departure) there, and the hold-out skill: a line
fitted on the first 60 % of the hours (chronological) predicts the correction in the last 40 %;
skill = 1 - MSE(line) / MSE(zero), positive only if the departure helps. Nothing is written.
Reference: docs/verification.md (V18), openspec/changes/m6-demo-prototype/design.md (D10).

Run: .venv/bin/python spikes/v18_amv_signal.py --from 2026-09-01 --to 2026-11-01
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tuulivahti.api.access import Access
from tuulivahti.config import resolve_paths

DELAYS_H = [0, 1, 2, 3, 6, 9, 12, 18, 24, 36]


def correction_hourly(access: Access, start: datetime, end: datetime) -> pl.DataFrame:
    """Hourly mean of (effective wind - background wind) where production can be inverted."""
    parts = []
    cursor = start
    while cursor < end:
        stop = min(cursor + timedelta(days=60), end)
        chain = access.wind_chain(cursor, stop)
        columns = chain.get("columns", {})
        if columns:
            frame = pl.DataFrame(
                {
                    "t": pl.Series(columns["target_start_utc"]).cast(pl.Int64),
                    "w_bg": columns["w_bg"],
                    "w_eff": columns["w_eff"],
                }
            )
            parts.append(frame)
        cursor = stop
    if not parts:
        return pl.DataFrame(schema={"hour": pl.Datetime("us", "UTC"), "z": pl.Float64})
    joined = pl.concat(parts).drop_nulls()
    return (
        joined.with_columns(
            pl.from_epoch("t", time_unit="ms").dt.replace_time_zone("UTC").alias("time"),
            (pl.col("w_eff") - pl.col("w_bg")).alias("z"),
        )
        .group_by(pl.col("time").dt.truncate("1h").alias("hour"))
        .agg(pl.col("z").mean(), pl.len().alias("n"))
        .filter(pl.col("n") >= 3)
        .select("hour", "z")
    )


def departures_hourly(access: Access, start: datetime, end: datetime) -> pl.DataFrame:
    con = access.connect()
    arrow = con.sql(
        "SELECT key, entity_id, ts_start_utc, value FROM series WHERE key LIKE 'amv_dep_bias_%' "
        "AND ts_start_utc >= ? AND ts_start_utc < ?",
        params=[start, end],
    ).to_arrow_table()
    con.close()
    frame = pl.from_arrow(arrow)
    return (
        frame.with_columns(
            (pl.col("key").str.replace("amv_dep_bias_", "") + ":" + pl.col("entity_id")).alias(
                "name"
            )
        )
        .group_by("name", pl.col("ts_start_utc").dt.truncate("1h").alias("hour"))
        .agg(pl.col("value").mean())
    )


def production_errors(access: Access, start: datetime, end: datetime) -> pl.DataFrame:
    """TV-KF error (`actual - p50`, MW) per target interval at leads 60 and 180 min."""
    con = access.connect()
    forecasts = pl.from_arrow(
        con.sql(
            "SELECT lead_min, target_start_utc, p50_mw FROM fc WHERE lead_min IN (60, 180) "
            "AND target_start_utc >= ? AND target_start_utc < ?",
            params=[start, end],
        ).to_arrow_table()
    )
    actual = pl.from_arrow(
        con.sql(
            "SELECT ts_start_utc, value FROM series WHERE key = 'wind_actual_3m' "
            "AND ts_start_utc >= ? AND ts_start_utc < ?",
            params=[start, end],
        ).to_arrow_table()
    )
    con.close()
    actual = (
        actual.group_by(pl.col("ts_start_utc").dt.truncate("15m").alias("target_start_utc"))
        .agg(pl.col("value").mean().alias("actual_mw"), pl.len().alias("n"))
        .filter(pl.col("n") >= 3)
    )
    return (
        forecasts.join(actual, on="target_start_utc")
        .with_columns(
            (pl.col("actual_mw") - pl.col("p50_mw")).alias("err"),
            pl.col("target_start_utc").dt.truncate("1h").alias("hour"),
        )
        .group_by("lead_min", "hour")
        .agg(pl.col("err").mean())
    )


def production_test(rows: pl.DataFrame, dep: pl.DataFrame) -> None:
    """With/without: does a departure from `delay` hours earlier reduce the TV-KF error in MW?

    For leads 60 and 180 min the hourly error `actual - p50` is regressed on one departure
    series (a line fitted on the first 60 % of the hours); the mean absolute error is compared on
    the last 40 %, which the line never saw, for: no correction, the intercept alone (a bias
    correction, no satellite) and intercept plus departure. Only the last two differ by the
    satellite: "change" is relative to the intercept alone.
    """
    print("\nwith/without on the TV-KF error (MW), line fitted on the first 60 % of the hours")
    print("series          lead  delay   hours   MAE plain  MAE bias-only  MAE bias+dep   change")
    for name in sorted(dep["name"].unique().to_list()):
        series = dep.filter(pl.col("name") == name).select("hour", pl.col("value").alias("d"))
        for lead in (60, 180):
            part = rows.filter(pl.col("lead_min") == lead)
            for delay in (6, 12, 24):
                shifted = series.with_columns(
                    (pl.col("hour") + timedelta(hours=delay)).alias("hour")
                )
                both = part.join(shifted, on="hour").drop_nulls().sort("hour")
                if both.height < 100:
                    continue
                x, e = both["d"].to_numpy(), both["err"].to_numpy()
                cut = int(0.6 * x.size)
                slope, intercept = np.polyfit(x[:cut], e[:cut], 1)
                plain = float(np.mean(np.abs(e[cut:])))
                bias_only = float(np.mean(np.abs(e[cut:] - float(np.mean(e[:cut])))))
                with_ = float(np.mean(np.abs(e[cut:] - (slope * x[cut:] + intercept))))
                print(
                    f"{name:<15} {lead:>4} {delay:>5}h {both.height:>7} {plain:>10.1f} "
                    f"{bias_only:>14.1f} {with_:>13.1f} {100 * (with_ / bias_only - 1):>+8.1f} %"
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start", required=True)
    parser.add_argument("--to", dest="end", required=True)
    parser.add_argument("--path", default=".")
    args = parser.parse_args()
    start = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=UTC)
    end = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=UTC)
    access = Access(resolve_paths(Path(args.path)))
    z = correction_hourly(access, start, end)
    dep = departures_hourly(access, start, end)
    print(f"hours with a correction: {z.height}; departure series: {dep['name'].n_unique()}")
    header = (
        "series".ljust(16)
        + "".join(f"{d:>7}h" for d in DELAYS_H)
        + "   best delay   hours   slope   hold-out skill"
    )
    print(header)
    for name in sorted(dep["name"].unique().to_list()):
        series = dep.filter(pl.col("name") == name).select("hour", pl.col("value").alias("d"))
        cells: list[str] = []
        best = (0.0, 0, float("nan"), 0, float("nan"))
        for delay in DELAYS_H:
            shifted = series.with_columns((pl.col("hour") + timedelta(hours=delay)).alias("hour"))
            both = z.join(shifted, on="hour").drop_nulls()
            if both.height < 50:
                cells.append(f"{'-':>8}")
                continue
            x, y = both["d"].to_numpy(), both["z"].to_numpy()
            corr = float(np.corrcoef(x, y)[0, 1])
            cells.append(f"{corr:>8.2f}")
            if abs(corr) > abs(best[0]):
                ordered = both.sort("hour")
                x, y = ordered["d"].to_numpy(), ordered["z"].to_numpy()
                cut = int(0.6 * x.size)
                slope, intercept = np.polyfit(x[:cut], y[:cut], 1)
                mse_line = float(np.mean((y[cut:] - (slope * x[cut:] + intercept)) ** 2))
                mse_zero = float(np.mean(y[cut:] ** 2))
                best = (corr, delay, float(slope), both.height, 1.0 - mse_line / mse_zero)
        print(
            name.ljust(16)
            + "".join(cells)
            + f"   {best[1]:>5} h {best[3]:>7} {best[2]:>7.2f} {best[4]:>10.3f}"
        )
    production_test(production_errors(access, start, end), dep)


if __name__ == "__main__":
    main()
