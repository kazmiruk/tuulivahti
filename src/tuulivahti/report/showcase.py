"""M0 showcase report: FG-DA error and imbalance cost in euros (report v0).

Purpose: turn stored prices, actual production and the day-ahead wind forecast into a static
HTML summary for the first public story (monthly error and cost, market regime markers, the five
costliest days, limitations).
Inputs: the store, `SettleConfig`, period bounds, intraday spread.
Outputs: `ShowcaseResult` (monthly table, top days, paths) and HTML; optional JSON for figures.
Explained in: openspec/changes/m0-markets-core/explainer.md and docs/benchmark.md (limitations).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from tuulivahti.config import SettleConfig
from tuulivahti.data.store import Store
from tuulivahti.settle import HOURS_PER_STEP, Portfolio, run_settlement

HELSINKI = ZoneInfo("Europe/Helsinki")
AFRR_START = datetime(2024, 6, 12, tzinfo=UTC)
MFRR_START = datetime(2025, 3, 4, tzinfo=UTC)
SHOWCASE_VARIANT = "fg-da"


@dataclass(frozen=True)
class ShowcaseResult:
    monthly: pl.DataFrame
    top_days: pl.DataFrame
    spread_eur_per_mwh: float
    excluded_total: int
    intervals_kept: int
    empty_inputs: tuple[str, ...]


def _month_start_helsinki(ts: pl.Series) -> pl.Series:
    local = ts.dt.convert_time_zone(str(HELSINKI))
    return pl.concat_str(
        [local.dt.year().cast(pl.String), local.dt.month().cast(pl.String).str.zfill(2)],
        separator="-",
    ).alias("month")


def _regime_label(month: str) -> str:
    year, month_num = (int(part) for part in month.split("-", maxsplit=1))
    mid = datetime(year, month_num, 15, tzinfo=HELSINKI).astimezone(UTC)
    if mid < MFRR_START:
        return "before mFRR energy (to 4 Mar 2025)"
    return "from 4 Mar 2025"


def build_showcase(
    store: Store,
    config: SettleConfig,
    *,
    start: datetime,
    end: datetime,
    spread: float | None = None,
) -> ShowcaseResult:
    """Monthly FG-DA MAE (MW) and imbalance cost; top five Helsinki days by cost."""
    if SHOWCASE_VARIANT not in config.variants:
        raise ValueError(f"variant {SHOWCASE_VARIANT!r} is not in settle config")
    spread_value = config.spread_eur_per_mwh if spread is None else spread
    settlement = run_settlement(
        store,
        config,
        start=start,
        end=end,
        variants=[SHOWCASE_VARIANT],
        portfolio=Portfolio(),
        spread=spread_value,
    )
    part = settlement.intervals.filter(pl.col("variant") == SHOWCASE_VARIANT)
    if part.is_empty():
        monthly = pl.DataFrame(
            schema={
                "month": pl.String,
                "mae_mw": pl.Float64,
                "cost_eur": pl.Float64,
                "intervals": pl.UInt32,
                "regime": pl.String,
            }
        )
        top = pl.DataFrame(
            schema={
                "day_helsinki": pl.String,
                "cost_eur": pl.Float64,
                "mae_mw": pl.Float64,
                "intervals": pl.UInt32,
            }
        )
        return ShowcaseResult(
            monthly=monthly,
            top_days=top,
            spread_eur_per_mwh=spread_value,
            excluded_total=settlement.excluded_total,
            intervals_kept=0,
            empty_inputs=tuple(settlement.empty_inputs),
        )
    err_mw = (pl.col("q_actual_mwh") - pl.col("q_da_mwh")).abs() / HOURS_PER_STEP
    enriched = part.with_columns(
        err_mw.alias("abs_err_mw"),
        pl.col("ts_start_utc").dt.convert_time_zone(str(HELSINKI)).dt.date().alias("day_helsinki"),
        _month_start_helsinki(pl.col("ts_start_utc")),
    )
    monthly = (
        enriched.group_by("month")
        .agg(
            pl.col("abs_err_mw").mean().alias("mae_mw"),
            pl.col("cost_eur").sum().alias("cost_eur"),
            pl.len().alias("intervals"),
        )
        .sort("month")
    )
    monthly = monthly.with_columns(
        pl.col("month").map_elements(_regime_label, return_dtype=pl.String).alias("regime")
    )
    top_days = (
        enriched.group_by("day_helsinki")
        .agg(
            pl.col("cost_eur").sum().alias("cost_eur"),
            pl.col("abs_err_mw").mean().alias("mae_mw"),
            pl.len().alias("intervals"),
        )
        .sort("cost_eur", descending=True)
        .head(5)
    )
    return ShowcaseResult(
        monthly=monthly,
        top_days=top_days,
        spread_eur_per_mwh=spread_value,
        excluded_total=settlement.excluded_total,
        intervals_kept=part.height,
        empty_inputs=tuple(settlement.empty_inputs),
    )


def write_figure_metrics(result: ShowcaseResult, path: Path) -> None:
    """JSON consumed by `docs/images/src/make_figures.py` (optional when data exist)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "spread_eur_per_mwh": result.spread_eur_per_mwh,
        "monthly": result.monthly.to_dicts(),
        "top_days": [
            {**row, "day_helsinki": str(row["day_helsinki"])} for row in result.top_days.to_dicts()
        ],
        "markers": {
            "afrr_energy": AFRR_START.date().isoformat(),
            "mfrr_energy": MFRR_START.date().isoformat(),
        },
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def render_html(result: ShowcaseResult, *, title: str = "Tuulivahti showcase: FG-DA") -> str:
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        f"<title>{title}</title>",
        '<meta charset="utf-8"/>',
        "<style>",
        "body{font-family:system-ui,sans-serif;max-width:52rem;margin:2rem auto;padding:0 1rem;}",
        "table{border-collapse:collapse;width:100%;margin:1rem 0;}",
        "th,td{border:1px solid #ccc;padding:0.35rem 0.5rem;text-align:right;}",
        "th:first-child,td:first-child{text-align:left;}",
        "h2{margin-top:2rem;}",
        ".note{color:#444;font-size:0.95rem;}",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{title}</h1>",
        f'<p class="note">National fleet, intraday spread {result.spread_eur_per_mwh:g} €/MWh, '
        f"{result.intervals_kept} quarter-hours valued, "
        f"{result.excluded_total} excluded for missing inputs or prices. "
        "Costs are hypothetical (docs/benchmark.md).</p>",
    ]
    if result.empty_inputs:
        lines.append(
            "<p><strong>Missing store series:</strong> "
            + ", ".join(f"<code>{k}</code>" for k in result.empty_inputs)
            + ".</p>"
        )
    lines += [
        "<h2>Monthly FG-DA error and imbalance cost</h2>",
        "<p>Mean absolute error uses the day-ahead position only (no intraday correction). "
        "Vertical markers: aFRR energy market from 12 June 2024; mFRR energy activation from "
        "4 March 2025 (Helsinki regulation dates).</p>",
        "<table><thead><tr><th>Month (Helsinki)</th><th>MAE (MW)</th><th>Cost (€)</th>"
        "<th>Intervals</th><th>Regime</th></tr></thead><tbody>",
    ]
    for row in result.monthly.iter_rows(named=True):
        lines.append(
            f"<tr><td>{row['month']}</td><td>{row['mae_mw']:.0f}</td>"
            f"<td>{row['cost_eur']:,.0f}</td><td>{row['intervals']}</td>"
            f"<td>{row['regime']}</td></tr>"
        )
    lines.append("</tbody></table>")
    lines += [
        "<h2>Five most expensive days</h2>",
        "<p>Sum of settlement cost on Helsinki calendar days (FG-DA only).</p>",
        '<figure><img src="/docs/images/showcase-top-days.svg" alt="Top five days by cost"/>'
        "<figcaption>From stored prices and production; regenerate with "
        "<code>vahti report --showcase fg-da</code> and "
        "<code>python docs/images/src/make_figures.py</code>.</figcaption></figure>",
        "<table><thead><tr><th>Day</th><th>Cost (€)</th><th>MAE (MW)</th>"
        "<th>Intervals</th></tr></thead><tbody>",
    ]
    for row in result.top_days.iter_rows(named=True):
        day = row["day_helsinki"]
        lines.append(
            f"<tr><td>{day}</td><td>{row['cost_eur']:,.0f}</td>"
            f"<td>{row['mae_mw']:.0f}</td><td>{row['intervals']}</td></tr>"
        )
    lines.append("</tbody></table>")
    lines += [
        "<h2>Limitations</h2>",
        "<ul>",
        "<li>Hypothetical portfolio on open prices; real BRPs trade their own forecasts.</li>",
        "<li>National errors smooth park-level mistakes (lower bound on a single park).</li>",
        "<li>Intraday trades use day-ahead ± spread, not continuous intraday prices.</li>",
        "<li>FG-RT exists only from the first snapshot; FG-DA revisions checked in V2.</li>",
        "</ul>",
        "</body></html>",
    ]
    return "\n".join(lines) + "\n"
