"""TV-KF nowcast: replay and live cycles of the hub-wind correction filter.

Purpose: forecast Finnish wind production 15 minutes to 6 hours ahead by correcting the weather
model's fleet wind with what the measured production says the wind really is, and measure that
against simple baselines on the same cycles.
Inputs (arrays, as made by `engine.background` and `build_observations`): fleet background wind
for every cycle and lead as known at the cycle, background at every observation as known when the
observation became available, and measured production shares with their availability times.
Outputs: forecast frames (P10, P50, P90 in MW; the plain background curve and persistence as
baselines), and the parameters chosen for every monthly refit (power curve knots, tau, noise).
How: every month the power curve is fitted on the preceding months, the climatological spread of
the correction is measured, and tau and the production noise are chosen from a small grid by the
error of one- and three-hour forecasts on that same training window; all of it uses only
observations that were available before the month began. The filter then runs through the month
cycle by cycle: it takes every observation that has become available, converts production to
effective wind through the inverse curve where the curve is steep, and updates the correction.
Explained in: openspec/changes/m6-demo-prototype/design.md (D3-D5) and docs/engine.md (sections
4, 7 and 8); the explainer's "How it works" has the walk-through.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np
import polars as pl

from tuulivahti.config import NowcastConfig
from tuulivahti.engine.curve import CurveError, PowerCurve

log = logging.getLogger("tuulivahti.nowcast")

INTERVAL_S = 900
MID_S = INTERVAL_S // 2  # production over an interval belongs to the wind at its middle


# ---------------------------------------------------------------------- observations


@dataclass(frozen=True)
class Observations:
    """Measured production per 15-minute interval, sorted by start."""

    start_s: np.ndarray  # epoch seconds of the interval start
    mw: np.ndarray
    capacity_mw: np.ndarray
    share: np.ndarray  # mw / capacity_mw

    def available_s(self, lag_s: int) -> np.ndarray:
        return self.start_s + INTERVAL_S + lag_s


def build_observations(
    actual: pl.DataFrame, capacity: pl.DataFrame, *, min_rows: int = 3, source_step_s: int = 180
) -> Observations:
    """Average production rows to 15-minute intervals and divide by the capacity in force.

    `actual` rows finer than 15 minutes are averaged when at least `min_rows` of them exist in the
    interval; 15-minute rows pass through. Capacity is the newest value at or before the interval
    start (the series is hourly), intervals without a capacity are dropped.
    """
    if actual.is_empty():
        return Observations(*(np.array([]) for _ in range(4)))
    fine = actual.filter(pl.col("resolution_s") < INTERVAL_S)
    coarse = actual.filter(pl.col("resolution_s") == INTERVAL_S)
    parts = []
    if not fine.is_empty():
        parts.append(
            fine.group_by(pl.col("ts_start_utc").dt.truncate("15m").alias("start"))
            .agg(pl.col("value").mean().alias("mw"), pl.len().alias("rows"))
            .filter(pl.col("rows") >= min_rows)
            .select("start", "mw")
        )
    if not coarse.is_empty():
        parts.append(
            coarse.select(pl.col("ts_start_utc").alias("start"), pl.col("value").alias("mw"))
        )
    merged = pl.concat(parts).unique("start", keep="first").sort("start")
    joined = merged.join_asof(
        capacity.sort("ts_start_utc").select(
            pl.col("ts_start_utc").alias("start"), pl.col("value").alias("capacity_mw")
        ),
        on="start",
        strategy="backward",
        tolerance=timedelta(hours=6),
    ).drop_nulls()
    joined = joined.filter(pl.col("capacity_mw") > 0)
    start_s = joined["start"].dt.epoch("s").to_numpy().astype(np.int64)
    mw = joined["mw"].to_numpy().astype(float)
    cap = joined["capacity_mw"].to_numpy().astype(float)
    return Observations(start_s, mw, cap, mw / cap)


def capacity_at(capacity: pl.DataFrame, cycles_s: np.ndarray) -> np.ndarray:
    """Capacity in force at each cycle (newest value at or before it; NaN before the first)."""
    ordered = capacity.sort("ts_start_utc")
    times = ordered["ts_start_utc"].dt.epoch("s").to_numpy().astype(np.int64)
    values = ordered["value"].to_numpy().astype(float)
    index = np.searchsorted(times, cycles_s, side="right") - 1
    return np.where(index >= 0, values[np.clip(index, 0, None)], np.nan)


# ---------------------------------------------------------------------- filter pass


@dataclass(frozen=True)
class Candidates:
    """Parameter sets run side by side (tuning) or a single one (forecast)."""

    tau_s: np.ndarray
    sigma_y: np.ndarray
    sigma_clim: float
    sigma_floor: float
    max_var: float


@dataclass
class PassPoint:
    """State of the filters at one cycle."""

    index: int
    r: np.ndarray  # (K, L) predicted correction at the targets
    var: np.ndarray  # (K, L)
    last_share: float  # newest measured share (for persistence)


def filter_pass(
    *,
    curve: PowerCurve,
    cands: Candidates,
    cfg: NowcastConfig,
    cycles_s: np.ndarray,
    lo: int,
    hi: int,
    lead_s: np.ndarray,
    bg_obs: np.ndarray,
    obs: Observations,
    first_obs: int = 0,
) -> Iterator[PassPoint]:
    """Run the filters over cycles `lo..hi-1`, yielding the predicted correction per cycle.

    Observations are consumed as soon as `start + 900 s + lag <= cycle`; `first_obs` is the first
    observation index to consider (earlier ones belong to the history before the pass).
    """
    k = cands.tau_s.size
    avail = obs.available_s(cfg.observation_lag_s)
    r = np.zeros(k)
    var = np.full(k, cands.sigma_clim**2)
    t_last: float | None = None
    last_share = float("nan")
    pointer = first_obs
    w_eff = np.full(obs.share.size, np.nan)
    ok = curve.invertible(
        obs.share, low=cfg.invertible_low, high=cfg.invertible_high
    ) & np.isfinite(bg_obs)
    w_eff[ok] = curve.invert(obs.share[ok])
    slope = np.full(obs.share.size, np.nan)
    slope[ok] = np.maximum(curve.slope(w_eff[ok]), 1e-3)
    # Outside the steep part production still bounds the wind: on the plateau the wind is at least
    # that of the upper edge, near zero at most that of the lower edge (one-sided observations).
    finite = np.isfinite(bg_obs) & np.isfinite(obs.share)
    above = finite & ~ok & (obs.share > cfg.invertible_high * curve.plateau) & cfg.censor_high
    below = finite & ~ok & (obs.share < cfg.invertible_low * curve.plateau) & cfg.censor_low
    w_high = float(curve.invert(cfg.invertible_high * curve.plateau))
    w_low = float(curve.invert(cfg.invertible_low * curve.plateau))
    for i in range(lo, hi):
        cycle = cycles_s[i]
        while pointer < avail.size and avail[pointer] <= cycle:
            last_share = float(obs.share[pointer])
            if above[pointer] or below[pointer]:
                time = float(obs.start_s[pointer] + MID_S)
                if t_last is None:
                    prior_r, prior_var = np.zeros(k), np.full(k, cands.sigma_clim**2)
                else:
                    factor = np.exp(-max(time - t_last, 0.0) / cands.tau_s)
                    prior_r = factor * r
                    prior_var = factor**2 * var + (1 - factor**2) * cands.sigma_clim**2
                edge = (w_high if above[pointer] else w_low) - bg_obs[pointer]
                # the bound only acts when the current estimate lies on the wrong side of it
                active = prior_r < edge if above[pointer] else prior_r > edge
                gain = prior_var / (prior_var + cands.sigma_floor**2)
                r = np.where(active, prior_r + gain * (edge - prior_r), prior_r)
                var = np.where(active, (1 - gain) * prior_var, prior_var)
                t_last = time
            elif ok[pointer]:
                time = float(obs.start_s[pointer] + MID_S)
                if t_last is None:
                    prior_r, prior_var = np.zeros(k), np.full(k, cands.sigma_clim**2)
                else:
                    factor = np.exp(-max(time - t_last, 0.0) / cands.tau_s)
                    prior_r = factor * r
                    prior_var = factor**2 * var + (1 - factor**2) * cands.sigma_clim**2
                noise = cands.sigma_floor**2 + (cands.sigma_y / slope[pointer]) ** 2
                usable = noise <= cands.max_var
                gain = prior_var / (prior_var + noise)
                z = w_eff[pointer] - bg_obs[pointer]
                r = np.where(usable, prior_r + gain * (z - prior_r), prior_r)
                var = np.where(usable, (1 - gain) * prior_var, prior_var)
                t_last = time
            pointer += 1
        targets = cycle + lead_s + MID_S
        if t_last is None:
            rr = np.zeros((k, lead_s.size))
            vv = np.full((k, lead_s.size), cands.sigma_clim**2)
        else:
            factor = np.exp(-np.maximum(targets[None, :] - t_last, 0.0) / cands.tau_s[:, None])
            rr = factor * r[:, None]
            vv = factor**2 * var[:, None] + (1 - factor**2) * cands.sigma_clim**2
        yield PassPoint(i, rr, vv, last_share)


# ---------------------------------------------------------------------- monthly fit


@dataclass(frozen=True)
class MonthFit:
    """Everything fitted for one month, before the month starts."""

    month: date
    curve: PowerCurve
    tau_s: float
    sigma_y: float
    sigma_clim: float
    train_pairs: int
    tune_mae: dict[str, float]  # "tau/sigma_y" -> mean absolute share error at the tune leads
    tune_mae_background: float  # the same without any correction


def month_starts(first: date, last: date) -> list[date]:
    months, current = [], date(first.year, first.month, 1)
    while current <= last:
        months.append(current)
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    return months


def add_months(day: date, n: int) -> date:
    index = day.year * 12 + day.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def fit_month(
    month: date,
    *,
    cfg: NowcastConfig,
    cycles_s: np.ndarray,
    lead_s: np.ndarray,
    bg_future: np.ndarray,
    bg_obs: np.ndarray,
    obs: Observations,
) -> MonthFit | None:
    """Fit the curve and choose tau and the production noise using only data before `month`."""
    start_s = epoch(month)
    window_s = epoch(add_months(month, -cfg.train_months))
    avail = obs.available_s(cfg.observation_lag_s)
    train = (avail < start_s) & (avail >= window_s) & np.isfinite(bg_obs)
    if train.sum() < cfg.min_train_days * 96 * 0.5:
        return None
    try:
        curve = PowerCurve.fit(
            bg_obs[train],
            obs.share[train],
            bin_width=cfg.bin_width,
            min_per_bin=cfg.min_per_bin,
            min_samples=cfg.min_samples,
        )
    except CurveError as exc:
        log.warning("month %s: no curve (%s)", month, exc)
        return None
    if cfg.tail_months > cfg.train_months:
        long_train = (
            (avail < start_s)
            & (avail >= epoch(add_months(month, -cfg.tail_months)))
            & np.isfinite(bg_obs)
        )
        try:
            curve = curve.with_tail(
                PowerCurve.fit(
                    bg_obs[long_train],
                    obs.share[long_train],
                    bin_width=cfg.bin_width,
                    min_per_bin=cfg.min_per_bin,
                    min_samples=cfg.min_samples,
                )
            )
        except CurveError as exc:
            log.warning("month %s: no tail curve (%s)", month, exc)
    inside = train & curve.invertible(obs.share, low=cfg.invertible_low, high=cfg.invertible_high)
    if inside.sum() < 200:
        return None
    z = curve.invert(obs.share[inside]) - bg_obs[inside]
    sigma_clim = float(np.std(z))
    grid = [(tau, sy) for tau in cfg.tau_grid_min for sy in cfg.sigma_y_grid]
    cands = Candidates(
        tau_s=np.array([tau * 60.0 for tau, _ in grid]),
        sigma_y=np.array([sy for _, sy in grid]),
        sigma_clim=sigma_clim,
        sigma_floor=cfg.sigma_obs_floor,
        max_var=cfg.max_obs_sigma_factor * sigma_clim**2,
    )
    lo = int(np.searchsorted(cycles_s, window_s, side="left"))
    longest = max(cfg.tune_leads_min) * 60
    # The targets used to score a cycle must have been available before the month starts.
    hi = int(
        np.searchsorted(
            cycles_s, start_s - longest - INTERVAL_S - cfg.observation_lag_s, side="right"
        )
    )
    lead_index = [int(np.where(lead_s == m * 60)[0][0]) for m in cfg.tune_leads_min]
    share_at = {int(s): float(v) for s, v in zip(obs.start_s, obs.share, strict=True)}
    errors = np.zeros(len(grid))
    errors_bg = 0.0
    count = 0
    for point in filter_pass(
        curve=curve,
        cands=cands,
        cfg=cfg,
        cycles_s=cycles_s,
        lo=lo,
        hi=hi,
        lead_s=lead_s[lead_index],
        bg_obs=bg_obs,
        obs=obs,
        first_obs=int(np.searchsorted(avail, window_s, side="left")),
    ):
        if (point.index - lo) % cfg.tune_stride_cycles:
            continue
        for j, idx in enumerate(lead_index):
            background = bg_future[point.index, idx]
            actual = share_at.get(int(cycles_s[point.index] + lead_s[idx]))
            if not np.isfinite(background) or actual is None:
                continue
            predicted = curve.power(background + point.r[:, j])
            errors += np.abs(predicted - actual)
            errors_bg += abs(float(curve.power(background)) - actual)
            count += 1
    if count < 200:
        return None
    mae = errors / count
    best = int(np.argmin(mae))
    return MonthFit(
        month=month,
        curve=curve,
        tau_s=float(cands.tau_s[best]),
        sigma_y=float(cands.sigma_y[best]),
        sigma_clim=sigma_clim,
        train_pairs=int(inside.sum()),
        tune_mae={f"{grid[n][0]:g}/{grid[n][1]:g}": float(mae[n]) for n in range(len(grid))},
        tune_mae_background=errors_bg / count,
    )


# ---------------------------------------------------------------------- replay


def forecast_cycles(
    fit: MonthFit,
    *,
    cfg: NowcastConfig,
    cycles_s: np.ndarray,
    lo: int,
    hi: int,
    lead_s: np.ndarray,
    bg_future: np.ndarray,
    bg_obs: np.ndarray,
    obs: Observations,
    capacity_cycle: np.ndarray,
    warm_from: int | None = None,
    replay: bool = True,
) -> pl.DataFrame:
    """Forecast rows for cycles `lo..hi-1` using `fit`; `warm_from` is the first cycle whose
    observations are consumed (earlier history so the state is not empty at the start)."""
    cands = Candidates(
        tau_s=np.array([fit.tau_s]),
        sigma_y=np.array([fit.sigma_y]),
        sigma_clim=fit.sigma_clim,
        sigma_floor=cfg.sigma_obs_floor,
        max_var=cfg.max_obs_sigma_factor * fit.sigma_clim**2,
    )
    avail = obs.available_s(cfg.observation_lag_s)
    start = lo if warm_from is None else warm_from
    first_obs = int(np.searchsorted(avail, cycles_s[start], side="left"))
    leads_min = (lead_s // 60).astype(int)
    columns: dict[str, list[np.ndarray]] = {
        name: []
        for name in (
            "issued",
            "target",
            "lead",
            "w_bg",
            "r",
            "sigma_w",
            "p10",
            "p50",
            "p90",
            "bg_curve",
            "persistence",
            "capacity",
        )
    }
    for point in filter_pass(
        curve=fit.curve,
        cands=cands,
        cfg=cfg,
        cycles_s=cycles_s,
        lo=start,
        hi=hi,
        lead_s=lead_s,
        bg_obs=bg_obs,
        obs=obs,
        first_obs=first_obs,
    ):
        i = point.index
        if i < lo:
            continue
        background = bg_future[i]
        capacity = capacity_cycle[i]
        good = np.isfinite(background) & np.isfinite(capacity)
        if not good.any():
            continue
        r, sigma = point.r[0], np.sqrt(point.var[0])
        w_hat = background + r
        n = int(good.sum())
        columns["issued"].append(np.full(n, cycles_s[i]))
        columns["target"].append((cycles_s[i] + lead_s)[good])
        columns["lead"].append(leads_min[good])
        columns["w_bg"].append(background[good])
        columns["r"].append(r[good])
        columns["sigma_w"].append(sigma[good])
        columns["p50"].append(fit.curve.power(w_hat[good]) * capacity)
        columns["p10"].append(
            fit.curve.power(w_hat[good] - cfg.quantile_z * sigma[good]) * capacity
        )
        columns["p90"].append(
            fit.curve.power(w_hat[good] + cfg.quantile_z * sigma[good]) * capacity
        )
        columns["bg_curve"].append(fit.curve.power(background[good]) * capacity)
        columns["persistence"].append(np.full(n, point.last_share * capacity))
        columns["capacity"].append(np.full(n, capacity))
    if not columns["issued"]:
        return empty_forecasts()
    data = {name: np.concatenate(parts) for name, parts in columns.items()}
    return pl.DataFrame(
        {
            "issued_at_utc": utc_series(data["issued"]),
            "target_start_utc": utc_series(data["target"]),
            "lead_min": data["lead"].astype(np.int32),
            "w_bg": data["w_bg"],
            "r": data["r"],
            "sigma_w": data["sigma_w"],
            "p10_mw": data["p10"],
            "p50_mw": data["p50"],
            "p90_mw": data["p90"],
            "bg_curve_mw": data["bg_curve"],
            "persistence_mw": data["persistence"],
            "capacity_mw": data["capacity"],
            "replay": np.full(data["lead"].size, replay),
        }
    )


def utc_series(epoch_s: np.ndarray) -> pl.Series:
    return pl.Series(epoch_s.astype("datetime64[s]").astype("datetime64[us]")).dt.replace_time_zone(
        "UTC"
    )


def empty_forecasts() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "issued_at_utc": pl.Datetime("us", "UTC"),
            "target_start_utc": pl.Datetime("us", "UTC"),
            "lead_min": pl.Int32,
            "w_bg": pl.Float64,
            "r": pl.Float64,
            "sigma_w": pl.Float64,
            "p10_mw": pl.Float64,
            "p50_mw": pl.Float64,
            "p90_mw": pl.Float64,
            "bg_curve_mw": pl.Float64,
            "persistence_mw": pl.Float64,
            "capacity_mw": pl.Float64,
            "replay": pl.Boolean,
        }
    )


@dataclass
class ReplayResult:
    forecasts: pl.DataFrame
    fits: list[MonthFit]


def run_replay(
    *,
    cfg: NowcastConfig,
    cycles_s: np.ndarray,
    bg_future: np.ndarray,
    bg_obs: np.ndarray,
    obs: Observations,
    capacity_cycle: np.ndarray,
    first_month: date | None = None,
    last_cycle_s: int | None = None,
) -> ReplayResult:
    """Replay month by month: fit before the month, then forecast every cycle in it."""
    lead_s = np.array([m * 60 for m in cfg.leads_min], dtype=np.int64)
    start = first_month or cfg.replay_start
    end = datetime.fromtimestamp(int(cycles_s[-1]), UTC).date()
    frames, fits = [], []
    for month in month_starts(start, end):
        lo = int(np.searchsorted(cycles_s, epoch(month), side="left"))
        hi = int(np.searchsorted(cycles_s, epoch(add_months(month, 1)), side="left"))
        if last_cycle_s is not None:
            hi = min(hi, int(np.searchsorted(cycles_s, last_cycle_s, side="right")))
        if hi <= lo:
            continue
        fit = fit_month(
            month,
            cfg=cfg,
            cycles_s=cycles_s,
            lead_s=lead_s,
            bg_future=bg_future,
            bg_obs=bg_obs,
            obs=obs,
        )
        if fit is None:
            log.info("replay %s skipped: not enough training data", month)
            continue
        warm = max(0, lo - 2 * 96)  # two days of history so the state starts informed
        frame = forecast_cycles(
            fit,
            cfg=cfg,
            cycles_s=cycles_s,
            lo=lo,
            hi=hi,
            lead_s=lead_s,
            bg_future=bg_future,
            bg_obs=bg_obs,
            obs=obs,
            capacity_cycle=capacity_cycle,
            warm_from=warm,
        )
        log.info(
            "replay %s tau=%.0f min sigma_y=%.2f sigma_clim=%.2f rows=%d",
            month,
            fit.tau_s / 60,
            fit.sigma_y,
            fit.sigma_clim,
            frame.height,
        )
        frames.append(frame)
        fits.append(fit)
    forecasts = pl.concat(frames) if frames else empty_forecasts()
    return ReplayResult(forecasts, fits)
