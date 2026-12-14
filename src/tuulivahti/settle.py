"""Settlement: what a wind forecast costs in euros on real Finnish prices.

Purpose: turn any wind forecast, with optional intraday corrections, into imbalance volume and
cost for a defined portfolio, so forecasts can be compared in euros on identical intervals,
prices and portfolio.
Inputs: the store (actual production, forecasts, day-ahead and imbalance prices, wind capacity),
a `SettleConfig` (fee, spread, lead time, keys, variants), a period and a portfolio.
Outputs: `SettlementResult` with a per-interval table and a summary per variant (imbalance volume,
cost, cost per produced MWh, cost per MW per year, share of the saving captured) plus counts of
excluded intervals by reason.

Per 15-minute interval, in MWh (power in MW times 0.25 h):
    Q_id  = (correction forecast issued >= lead time before delivery - Q_da forecast) * 0.25
    delta = Q_actual - Q_da - Q_id
    C     = delta * (P_da - P_imb) + fee * |delta| + spread * |Q_id|
The last term is the cost of trading the correction at P_da -/+ spread instead of at P_da. It
follows from comparing revenue with the perfect forecast (Q_actual sold at P_da); without
corrections it vanishes and C is the formula of the settlement spec.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 6) and
docs/benchmark.md ("Settlement").
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import polars as pl

from tuulivahti.config import SettleConfig, VariantDef
from tuulivahti.data.store import Store

log = logging.getLogger("tuulivahti.settle")

STEP = timedelta(minutes=15)
STEP_S = int(STEP.total_seconds())
HOURS_PER_STEP = 0.25
HOURS_PER_YEAR = 8766.0  # 365.25 days
PERFECT = "perfect"

EXCLUSION_REASONS = (
    "missing_da_price",
    "missing_imbalance_price",
    "missing_actual",
    "missing_day_ahead_forecast",
    "missing_capacity",
    "missing_correction",
)


class SettleError(ValueError):
    """Invalid settlement request (unknown variant, bad portfolio, naive datetime, ...)."""


@dataclass(frozen=True)
class Portfolio:
    """The national fleet (`park_mw` is None) or a virtual park of `park_mw` MW."""

    park_mw: float | None = None

    @property
    def label(self) -> str:
        return "national" if self.park_mw is None else f"park:{self.park_mw:g}"


def parse_portfolio(text: str) -> Portfolio:
    """`national` or `park:<MW>`."""
    value = text.strip().lower()
    if value == "national":
        return Portfolio()
    match = re.fullmatch(r"park:(\d+(?:\.\d+)?)", value)
    if match and float(match.group(1)) > 0:
        return Portfolio(park_mw=float(match.group(1)))
    raise SettleError(f"portfolio must be 'national' or 'park:<MW>' (MW > 0), got {text!r}")


@dataclass
class SettlementResult:
    """Output of `run_settlement`."""

    summary: pl.DataFrame
    intervals: pl.DataFrame
    excluded: dict[str, int] = field(default_factory=dict)
    intervals_total: int = 0
    portfolio: str = "national"
    spread_eur_per_mwh: float = 0.0
    empty_inputs: list[str] = field(default_factory=list)

    @property
    def excluded_total(self) -> int:
        return sum(self.excluded.values())


def to_quarter_hours(frame: pl.DataFrame) -> pl.DataFrame:
    """Bring a one-key frame to a 15-minute grid, keeping `issued_at_utc` if present.

    Intervals longer than 15 minutes (hourly prices, hourly capacity) repeat their value in every
    quarter hour they cover; intervals shorter than 15 minutes are averaged, and only when the
    quarter hour is completely covered. Derived tables only: raw data stay at native resolution.
    """
    if frame.is_empty():
        return frame.select(
            pl.col("ts_start_utc"), pl.col("value"), pl.col("issued_at_utc")
        ).clear()
    resolutions = frame["resolution_s"].unique().to_list()
    for res in resolutions:
        if res % STEP_S and STEP_S % res:
            raise SettleError(f"resolution {res} s does not align with 15-minute intervals")
    coarse = frame.filter(pl.col("resolution_s") >= STEP_S)
    fine = frame.filter(pl.col("resolution_s") < STEP_S)
    parts: list[pl.DataFrame] = []
    if not coarse.is_empty():
        parts.append(
            coarse.with_columns((pl.col("resolution_s") // STEP_S).alias("_n"))
            .with_columns(pl.int_ranges(0, pl.col("_n")).alias("_k"))
            .explode("_k")
            .select(
                (pl.col("ts_start_utc") + pl.col("_k") * pl.lit(STEP)).alias("ts_start_utc"),
                "value",
                "issued_at_utc",
            )
        )
    if not fine.is_empty():
        parts.append(
            fine.with_columns(pl.col("ts_start_utc").dt.truncate("15m").alias("_q"))
            .group_by("_q", "issued_at_utc")
            .agg(
                pl.col("value").mean().alias("value"),
                pl.len().alias("_rows"),
                pl.col("resolution_s").first().alias("_res"),
            )
            .filter(pl.col("_rows") * pl.col("_res") == STEP_S)
            .select(pl.col("_q").alias("ts_start_utc"), "value", "issued_at_utc")
        )
    return pl.concat(parts).sort("ts_start_utc", "issued_at_utc")


def settle_intervals(frame: pl.DataFrame, *, fee: float, spread: float) -> pl.DataFrame:
    """Apply the settlement formulas to a table of positions and prices.

    Required columns: `q_actual_mwh`, `q_da_mwh`, `q_id_mwh`, `p_da`, `p_imb` (EUR/MWh). Adds
    `delta_mwh`, `cost_imbalance_eur`, `cost_fee_eur`, `cost_intraday_eur` and `cost_eur`.
    """
    delta = pl.col("q_actual_mwh") - pl.col("q_da_mwh") - pl.col("q_id_mwh")
    return (
        frame.with_columns(delta.alias("delta_mwh"))
        .with_columns(
            (pl.col("delta_mwh") * (pl.col("p_da") - pl.col("p_imb"))).alias("cost_imbalance_eur"),
            (fee * pl.col("delta_mwh").abs()).alias("cost_fee_eur"),
            (spread * pl.col("q_id_mwh").abs()).alias("cost_intraday_eur"),
        )
        .with_columns(
            (
                pl.col("cost_imbalance_eur") + pl.col("cost_fee_eur") + pl.col("cost_intraday_eur")
            ).alias("cost_eur")
        )
    )


def _grid(start: datetime, end: datetime) -> pl.DataFrame:
    grid = pl.datetime_range(start, end, STEP, closed="left", time_unit="us", eager=True)
    return pl.DataFrame({"ts_start_utc": grid.dt.convert_time_zone("UTC")})


def _series(store: Store, key: str, start: datetime, end: datetime) -> pl.DataFrame:
    """One observation key on the quarter-hour grid, one value per interval (newest ingest)."""
    frame = store.read(key).filter(
        (pl.col("ts_start_utc") >= start - timedelta(days=14)) & (pl.col("ts_start_utc") < end)
    )
    quarters = to_quarter_hours(frame).unique("ts_start_utc", keep="last", maintain_order=True)
    return quarters.select("ts_start_utc", "value")


def _forecast(
    store: Store, key: str, start: datetime, end: datetime, *, lead: timedelta | None
) -> pl.DataFrame:
    """Latest issue per target interval that was available at the cutoff.

    `lead` None: the day-ahead rule, cutoff = 12:00 Helsinki on the day before the Helsinki
    delivery day. Otherwise the cutoff is `lead` before the start of the delivery interval.
    """
    frame = store.read(key).filter(
        (pl.col("ts_start_utc") >= start) & (pl.col("ts_start_utc") < end)
    )
    quarters = to_quarter_hours(frame).filter(pl.col("issued_at_utc").is_not_null())
    if lead is None:
        local_day = pl.col("ts_start_utc").dt.convert_time_zone("Europe/Helsinki").dt.date()
        cutoff = (
            (local_day.cast(pl.Datetime("us")) - pl.duration(hours=12))
            .dt.replace_time_zone("Europe/Helsinki")
            .dt.convert_time_zone("UTC")
        )  # 12:00 Helsinki on the day before (asof.day_ahead_noon_utc, vectorised)
    else:
        cutoff = pl.col("ts_start_utc") - pl.lit(lead)
    return (
        quarters.filter(pl.col("issued_at_utc") <= cutoff)
        .sort("issued_at_utc")
        .unique("ts_start_utc", keep="last", maintain_order=True)
        .select("ts_start_utc", "value")
    )


def _require_aware(name: str, value: datetime) -> None:
    if value.tzinfo is None:
        raise SettleError(f"{name} must be timezone-aware")


def run_settlement(
    store: Store,
    config: SettleConfig,
    *,
    start: datetime,
    end: datetime,
    variants: list[str],
    portfolio: Portfolio = Portfolio(),
    spread: float | None = None,
    lead_minutes: int | None = None,
    require_corrections: bool = False,
) -> SettlementResult:
    """Settle `variants` over `[start, end)` for `portfolio` on identical intervals.

    Intervals without a day-ahead or imbalance price, without actual production, without the
    day-ahead forecast of any requested variant (or, for a park, without capacity) are excluded
    for all variants and counted by the first reason that applies. A missing correction means no
    trade (`Q_id` = 0) unless `require_corrections` is set: then an interval in which any listed
    variant has no correction forecast is excluded for all variants (`missing_correction`), so a
    period with gaps in a replayed nowcast is not diluted by intervals where nothing was traded.
    The first listed variant is the baseline of `share_of_saving_pct`.
    """
    _require_aware("start", start)
    _require_aware("end", end)
    if end <= start:
        raise SettleError("end must be after start")
    if not variants:
        raise SettleError("at least one variant is required")
    unknown = [v for v in variants if v not in config.variants]
    if unknown:
        raise SettleError(f"unknown variant(s) {unknown}; known: {sorted(config.variants)}")
    spread_value = config.spread_eur_per_mwh if spread is None else spread
    lead = timedelta(minutes=config.lead_time_minutes if lead_minutes is None else lead_minutes)
    start, end = start.astimezone(UTC), end.astimezone(UTC)

    keys = config.keys
    base = _grid(start, end)
    for name, key in (
        ("actual_mw", keys.actual),
        ("p_da", keys.da_price),
        ("p_imb", keys.imbalance_price),
    ):
        base = base.join(
            _series(store, key, start, end).rename({"value": name}), on="ts_start_utc", how="left"
        )
    capacity = _series(store, keys.capacity, start, end).rename({"value": "capacity_mw"})
    base = base.sort("ts_start_utc").join_asof(
        capacity.sort("ts_start_utc"), on="ts_start_utc", strategy="backward"
    )

    forecasts: dict[str, pl.DataFrame] = {}
    for name in variants:
        definition: VariantDef = config.variants[name]
        for role, key, lead_arg in (
            ("da", definition.day_ahead, None),
            ("id", definition.correction, lead),
        ):
            if key is not None and (role, key) not in forecasts:
                forecasts[(role, key)] = _forecast(store, key, start, end, lead=lead_arg)
    day_ahead_columns: dict[str, str] = {}
    for name in variants:
        definition = config.variants[name]
        da_col = f"da_mw__{definition.day_ahead}"
        if da_col not in base.columns:
            base = base.join(
                forecasts[("da", definition.day_ahead)].rename({"value": da_col}),
                on="ts_start_utc",
                how="left",
            )
        day_ahead_columns[name] = da_col
        if definition.correction is not None:
            id_col = f"rt_mw__{definition.correction}"
            if id_col not in base.columns:
                base = base.join(
                    forecasts[("id", definition.correction)].rename({"value": id_col}),
                    on="ts_start_utc",
                    how="left",
                )

    park = portfolio.park_mw
    reasons = [
        ("missing_da_price", pl.col("p_da").is_null()),
        ("missing_imbalance_price", pl.col("p_imb").is_null()),
        ("missing_actual", pl.col("actual_mw").is_null()),
        (
            "missing_day_ahead_forecast",
            pl.any_horizontal(*(pl.col(c).is_null() for c in set(day_ahead_columns.values()))),
        ),
    ]
    if park is not None:
        reasons.append(("missing_capacity", pl.col("capacity_mw").is_null()))
    if require_corrections:
        id_columns = sorted(
            {
                f"rt_mw__{config.variants[name].correction}"
                for name in variants
                if config.variants[name].correction is not None
            }
        )
        if id_columns:
            reasons.append(
                (
                    "missing_correction",
                    pl.any_horizontal(*(pl.col(c).is_null() for c in id_columns)),
                )
            )
    reason_expr = pl.coalesce(*(pl.when(cond).then(pl.lit(name)) for name, cond in reasons))
    base = base.with_columns(reason_expr.alias("excluded_reason"))
    excluded = {name: int((base["excluded_reason"] == name).sum()) for name in EXCLUSION_REASONS}
    excluded = {name: count for name, count in excluded.items() if count}
    kept = base.filter(pl.col("excluded_reason").is_null())
    scale = pl.lit(1.0) if park is None else park / pl.col("capacity_mw")
    kept = kept.with_columns(scale.alias("scale"))

    tables: list[pl.DataFrame] = []
    for name in [*variants, PERFECT]:
        if name == PERFECT:
            q_da = pl.col("actual_mw")
            q_id = pl.lit(0.0)
        else:
            definition = config.variants[name]
            q_da = pl.col(day_ahead_columns[name])
            if definition.correction is None:
                q_id = pl.lit(0.0)
            else:
                rt = pl.col(f"rt_mw__{definition.correction}")
                q_id = pl.when(rt.is_null()).then(0.0).otherwise(rt - q_da)
        positions = kept.select(
            pl.lit(name).alias("variant"),
            "ts_start_utc",
            "capacity_mw",
            (pl.col("actual_mw") * pl.col("scale") * HOURS_PER_STEP).alias("q_actual_mwh"),
            (q_da * pl.col("scale") * HOURS_PER_STEP).alias("q_da_mwh"),
            (q_id * pl.col("scale") * HOURS_PER_STEP).alias("q_id_mwh"),
            "p_da",
            "p_imb",
        )
        tables.append(settle_intervals(positions, fee=config.fee_eur_per_mwh, spread=spread_value))
    intervals = pl.concat(tables) if tables else pl.DataFrame()
    summary = _summarise(intervals, variants, park)
    needed = [keys.actual, keys.da_price, keys.imbalance_price]
    needed += [config.variants[name].day_ahead for name in variants]
    if park is not None:
        needed.append(keys.capacity)
    empty = [key for key in dict.fromkeys(needed) if store.row_count(key) == 0]
    return SettlementResult(
        empty_inputs=empty,
        summary=summary,
        intervals=intervals,
        excluded=excluded,
        intervals_total=base.height,
        portfolio=portfolio.label,
        spread_eur_per_mwh=spread_value,
    )


def _summarise(intervals: pl.DataFrame, variants: list[str], park: float | None) -> pl.DataFrame:
    names = [*variants, PERFECT]
    schema = {
        "variant": pl.String,
        "intervals": pl.Int64,
        "imbalance_mwh": pl.Float64,
        "cost_eur": pl.Float64,
        "produced_mwh": pl.Float64,
        "cost_per_produced_mwh": pl.Float64,
        "cost_per_mw_year": pl.Float64,
        "share_of_saving_pct": pl.Float64,
    }
    if intervals.is_empty():
        return pl.DataFrame(
            {
                "variant": names,
                **{c: [None] * len(names) for c in schema if c != "variant"},
                "intervals": [0] * len(names),
            },
            schema=schema,
        )
    mean_capacity = intervals["capacity_mw"].mean()
    portfolio_mw = park if park is not None else mean_capacity
    rows = []
    for name in names:
        part = intervals.filter(pl.col("variant") == name)
        n = part.height
        cost = float(part["cost_eur"].sum())
        produced = float(part["q_actual_mwh"].sum())
        hours = n * HOURS_PER_STEP
        rows.append(
            {
                "variant": name,
                "intervals": n,
                "imbalance_mwh": float(part["delta_mwh"].abs().sum()),
                "cost_eur": cost,
                "produced_mwh": produced,
                "cost_per_produced_mwh": cost / produced if produced > 0 else None,
                "cost_per_mw_year": (
                    cost / portfolio_mw * HOURS_PER_YEAR / hours
                    if portfolio_mw and hours > 0
                    else None
                ),
                "share_of_saving_pct": None,
            }
        )
    # share of the saving: (baseline cost - cost) / baseline cost, baseline = first variant;
    # the perfect forecast costs nothing, so it captures 100 %
    summary = pl.DataFrame(rows, schema=schema)
    baseline_cost = float(summary["cost_eur"][0])
    if baseline_cost > 0:
        summary = summary.with_columns(
            ((baseline_cost - pl.col("cost_eur")) / baseline_cost * 100).alias(
                "share_of_saving_pct"
            )
        )
    return summary


def render_summary(result: SettlementResult) -> str:
    """Plain-text table of the summary plus the exclusion counts."""
    lines = [
        f"portfolio {result.portfolio}, intraday spread {result.spread_eur_per_mwh:g} EUR/MWh, "
        f"{result.intervals_total} intervals in the period",
        f"{'variant':<14}{'intervals':>10}{'imbalance MWh':>16}{'cost EUR':>14}"
        f"{'EUR/prod MWh':>14}{'EUR/MW/year':>13}{'saving %':>10}",
    ]

    def fmt(value: float | None, spec: str) -> str:
        return "-" if value is None else format(value, spec)

    for row in result.summary.iter_rows(named=True):
        lines.append(
            f"{row['variant']:<14}{row['intervals']:>10}"
            f"{fmt(row['imbalance_mwh'], ',.1f'):>16}{fmt(row['cost_eur'], ',.2f'):>14}"
            f"{fmt(row['cost_per_produced_mwh'], '.3f'):>14}"
            f"{fmt(row['cost_per_mw_year'], ',.0f'):>13}"
            f"{fmt(row['share_of_saving_pct'], '.1f'):>10}"
        )
    if result.empty_inputs:
        lines.append(f"no data stored for: {', '.join(result.empty_inputs)}")
    if result.excluded:
        detail = ", ".join(f"{name} {count}" for name, count in result.excluded.items())
        lines.append(f"excluded for all variants: {result.excluded_total} ({detail})")
    else:
        lines.append("excluded for all variants: 0")
    return "\n".join(lines)
