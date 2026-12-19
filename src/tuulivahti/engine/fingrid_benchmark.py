"""Fingrid benchmark: accuracy, ramps and lead-time gain from stored snapshots (M5).

Purpose: compare FG-DA, FG-RT, persistence and the TV-KF nowcast (replay proxy until TV-NS/TV-FULL
exist) on identical cutoffs using only rows with `issued_at_utc` at or before each issue time.
Inputs: the series store, optional `data/nowcast/forecasts/*.parquet` for per-lead TV-KF, and
`BenchmarkConfig`.
Outputs: metric tables and a Markdown report (preliminary when live FG-RT history is short).
Explained in: openspec/changes/m5-fingrid-benchmark/explainer.md and docs/benchmark.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from tuulivahti.config import BenchmarkConfig, ImbalanceConfig, SettleConfig
from tuulivahti.data.store import Store
from tuulivahti.settle import Portfolio, run_settlement

ACTUAL_KEY = "wind_actual_15m"
CAPACITY_KEY = "wind_capacity_fcst_basis"
FG_DA = "wind_fcst_fg_da"
FG_RT = "wind_fcst_fg_rt"
NOWCAST_PARQUET_COL = "p50_mw"
SEED = 11


@dataclass(frozen=True)
class RampEvent:
    start_utc: datetime
    end_utc: datetime
    delta_mw: float
    capacity_mw: float


def _snapshot_asof(
    targets: pl.DataFrame,
    snap: pl.DataFrame,
    value_name: str,
) -> pl.DataFrame:
    if targets.is_empty():
        return targets.with_columns(pl.lit(None, dtype=pl.Float64).alias(value_name))
    keyed = targets.with_row_index("__row")
    hist = snap.select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("issued_at_utc"),
        pl.col("value").alias(value_name),
    )
    joined = keyed.join(hist, on="target_start_utc", how="left").filter(
        pl.col("issued_at_utc").is_null() | (pl.col("issued_at_utc") <= pl.col("issue_time"))
    )
    picked = joined.sort("issued_at_utc").group_by("__row").agg(pl.col(value_name).last())
    return keyed.join(picked, on="__row", how="left").drop("__row")


def _persistence_asof(targets: pl.DataFrame, actual: pl.DataFrame, lag_s: int) -> pl.DataFrame:
    hist = actual.with_columns(
        (pl.col("ts_end_utc") + pl.duration(seconds=lag_s)).alias("available_at"),
        pl.col("value").alias("persist_mw"),
    ).select("available_at", "persist_mw")
    keyed = targets.with_row_index("__row")
    joined = keyed.sort("issue_time").join_asof(
        hist.sort("available_at"), left_on="issue_time", right_on="available_at"
    )
    return keyed.join(joined.select("__row", "persist_mw"), on="__row", how="left").drop("__row")


def _capacity_asof(targets: pl.DataFrame, capacity: pl.DataFrame) -> pl.DataFrame:
    hist = capacity.select(
        pl.col("ts_start_utc").alias("cap_start"),
        pl.col("value").alias("capacity_mw"),
    )
    keyed = targets.with_row_index("__row")
    joined = keyed.sort("issue_time").join_asof(
        hist.sort("cap_start"), left_on="issue_time", right_on="cap_start"
    )
    return keyed.join(joined.select("__row", "capacity_mw"), on="__row", how="left").drop("__row")


def load_nowcast_leads(data_dir: Path, lead_min: int) -> pl.DataFrame | None:
    """Per-target nowcast rows at one lead from monthly replay parquet."""
    folder = data_dir / "nowcast" / "forecasts"
    if not folder.is_dir():
        return None
    parts = [pl.read_parquet(path) for path in sorted(folder.glob("*.parquet")) if path.is_file()]
    if not parts:
        return None
    frame = pl.concat(parts, how="diagonal_relaxed")
    if "lead_min" not in frame.columns:
        return None
    sub = frame.filter(pl.col("lead_min") == lead_min)
    if sub.is_empty():
        return None
    base = sub.select(
        pl.col("target_start_utc"),
        pl.col("issued_at_utc"),
        pl.col(NOWCAST_PARQUET_COL).alias("tvkf_mw"),
    )
    if "replay" in sub.columns:
        return base.with_columns(sub["replay"])
    return base


def build_evaluation_rows(
    store: Store,
    data_dir: Path,
    cfg: BenchmarkConfig,
    lead_min: int,
    *,
    replay_only: bool = False,
    nowcast_replay_only: bool = True,
    nowcast_cache: dict[int, pl.DataFrame | None] | None = None,
) -> pl.DataFrame:
    """One row per target with forecasts known at `issue_time = target − lead`."""
    actual = store.read(ACTUAL_KEY)
    if replay_only and "quality_flag" in actual.columns:
        actual = actual.filter(pl.col("quality_flag") == "replay")
    actual = actual.select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("ts_end_utc"),
        pl.col("value").alias("actual_mw"),
    )
    targets = actual.with_columns(
        (pl.col("target_start_utc") - pl.duration(minutes=lead_min)).alias("issue_time"),
    )
    lag_s = cfg.observation_lag_min * 60
    targets = _capacity_asof(targets, store.read(CAPACITY_KEY))
    targets = _persistence_asof(targets, store.read(ACTUAL_KEY), lag_s)
    targets = _snapshot_asof(targets, store.read(FG_DA), "fg_da_mw")
    fg_rt = store.read(FG_RT)
    if replay_only and "quality_flag" in fg_rt.columns:
        fg_rt = fg_rt.filter(pl.col("quality_flag") == "replay")
    targets = _snapshot_asof(targets, fg_rt, "fg_rt_mw")

    if nowcast_cache is not None and lead_min in nowcast_cache:
        nc = nowcast_cache[lead_min]
    else:
        nc = load_nowcast_leads(data_dir, lead_min)
        if nowcast_cache is not None:
            nowcast_cache[lead_min] = nc
    if nc is not None:
        if nowcast_replay_only and "replay" in nc.columns:
            nc = nc.filter(pl.col("replay"))
        elif nowcast_replay_only and "quality_flag" in nc.columns:
            nc = nc.filter(pl.col("quality_flag") == "replay")
        nc_snap = nc.rename({"target_start_utc": "ts_start_utc", "tvkf_mw": "value"})
        targets = _snapshot_asof(targets, nc_snap, "tvkf_mw")
    else:
        snap = store.read("nowcast_tvkf")
        if replay_only and "quality_flag" in snap.columns:
            snap = snap.filter(pl.col("quality_flag") == "replay")
        targets = _snapshot_asof(targets, snap, "tvkf_mw")

    required = ["actual_mw", "capacity_mw", "fg_da_mw", "fg_rt_mw", "persist_mw"]
    return targets.drop_nulls(subset=[c for c in required if c in targets.columns])


def mae_rmse_skill(frame: pl.DataFrame, forecast_col: str, ref_col: str = "fg_rt_mw") -> dict:
    err = (frame[forecast_col] - frame["actual_mw"]).abs()
    ref = (frame[ref_col] - frame["actual_mw"]).abs()
    mae = float(err.mean())
    rmse = float((err**2).mean() ** 0.5)
    ref_mae = float(ref.mean())
    skill = 1.0 - mae / ref_mae if ref_mae > 0 else 0.0
    cap = float(frame["capacity_mw"].mean())
    return {
        "n": frame.height,
        "mae_mw": mae,
        "rmse_mw": rmse,
        "mae_pct_capacity": 100.0 * mae / cap if cap > 0 else 0.0,
        "skill_vs_fg_rt": skill,
    }


def _daily_bootstrap(daily: np.ndarray, draws: int) -> tuple[float, float]:
    rng = np.random.default_rng(SEED)
    n = daily.size
    if n == 0:
        return 0.0, 0.0
    means = rng.integers(0, n, (draws, n))
    samples = daily[means].mean(axis=1)
    return float(np.percentile(samples, 2.5)), float(np.percentile(samples, 97.5))


def merge_overlapping(events: list[RampEvent]) -> list[RampEvent]:
    if not events:
        return []
    events = sorted(events, key=lambda event: event.start_utc)
    out = [events[0]]
    for event in events[1:]:
        last = out[-1]
        if event.start_utc <= last.end_utc:
            if abs(event.delta_mw) > abs(last.delta_mw):
                out[-1] = event
        else:
            out.append(event)
    return out


def detect_ramps_from_store(store: Store, cfg: BenchmarkConfig) -> list[RampEvent]:
    actual = store.read(ACTUAL_KEY).sort("ts_start_utc")
    cap = store.read(CAPACITY_KEY).sort("ts_start_utc")
    joined = actual.join_asof(
        cap.rename({"value": "capacity_mw", "ts_start_utc": "cap_ts"}),
        left_on="ts_start_utc",
        right_on="cap_ts",
    ).select(
        pl.col("ts_start_utc"),
        pl.col("value").alias("actual_mw"),
        pl.col("capacity_mw"),
    )
    window_steps = max(1, cfg.ramp_window_min // 15)
    events: list[RampEvent] = []
    frame = joined
    for index in range(frame.height - window_steps):
        start = frame["ts_start_utc"][index]
        end = frame["ts_start_utc"][index + window_steps]
        delta = float(frame["actual_mw"][index + window_steps] - frame["actual_mw"][index])
        capacity = float(frame["capacity_mw"][index])
        if capacity <= 0 or np.isnan(capacity):
            continue
        if abs(delta) >= cfg.ramp_fraction_capacity * capacity:
            events.append(RampEvent(start, end, delta, capacity))
    return merge_overlapping(events)


def _window_delta(
    snap: pl.DataFrame,
    issue_time: datetime,
    event: RampEvent,
) -> float | None:
    """Forecast change across the ramp window using one snapshot (latest issued ≤ issue_time)."""
    hist = snap.filter(
        (pl.col("issued_at_utc") <= issue_time)
        & (pl.col("ts_start_utc") >= event.start_utc)
        & (pl.col("ts_start_utc") <= event.end_utc)
    )
    if hist.is_empty():
        return None
    issued = hist["issued_at_utc"].max()
    if issued is None:
        return None
    at_issue = hist.filter(pl.col("issued_at_utc") == issued).sort("ts_start_utc")
    if at_issue.height < 2:
        return None
    return float(at_issue["value"][-1] - at_issue["value"][0])


def first_detection_time(
    snap: pl.DataFrame,
    event: RampEvent,
    cfg: BenchmarkConfig,
    *,
    before: datetime | None = None,
) -> datetime | None:
    """Earliest issue time where forecast ramp in the window meets detect_fraction."""
    issues = (
        snap.filter(pl.col("issued_at_utc") < event.end_utc)
        .select(pl.col("issued_at_utc").unique().sort())
        .to_series()
        .to_list()[-200:]
    )
    threshold = cfg.detect_fraction * abs(event.delta_mw)
    for issued in issues:
        if before is not None and issued > before:
            break
        delta = _window_delta(snap, issued, event)
        if delta is None:
            continue
        if np.sign(delta) == np.sign(event.delta_mw) and abs(delta) >= threshold:
            return issued
    return None


def lead_time_gains_nowcast(
    store: Store,
    data_dir: Path,
    events: list[RampEvent],
    cfg: BenchmarkConfig,
    lead_min: int,
) -> pl.DataFrame:
    fg_rt = store.read(FG_RT)
    nc = load_nowcast_leads(data_dir, lead_min)
    if nc is None:
        raw = store.read("nowcast_tvkf")
        nc = raw.select(
            pl.col("ts_start_utc"),
            pl.col("issued_at_utc"),
            pl.col("value"),
        )
    elif "tvkf_mw" in nc.columns:
        nc = nc.rename({"target_start_utc": "ts_start_utc", "tvkf_mw": "value"}).select(
            "ts_start_utc", "issued_at_utc", "value"
        )
    else:
        nc = nc.rename({"target_start_utc": "ts_start_utc", NOWCAST_PARQUET_COL: "value"}).select(
            "ts_start_utc", "issued_at_utc", "value"
        )
    rows = []
    for event in events:
        fg_t = first_detection_time(fg_rt, event, cfg)
        tv_t = first_detection_time(nc, event, cfg)
        gain = None
        if fg_t and tv_t:
            gain = (fg_t - tv_t).total_seconds() / 60.0
        rows.append(
            {
                "start_utc": event.start_utc,
                "delta_mw": event.delta_mw,
                "fg_rt_detect_utc": fg_t,
                "tvkf_detect_utc": tv_t,
                "gain_min": gain,
            }
        )
    return pl.DataFrame(rows)


def settlement_window(store: Store) -> tuple[datetime, datetime] | None:
    fg = store.read(FG_RT)
    if fg.is_empty():
        return None
    start = fg["ts_start_utc"].min()
    end = fg["ts_end_utc"].max()
    if start is None or end is None:
        return None
    return start, end + timedelta(minutes=15)


def euro_ramp_table(
    store: Store,
    settle_cfg: SettleConfig,
    ramps: list[RampEvent],
    *,
    spread: float = 5.0,
) -> list[dict]:
    """National settlement on ramp windows only (start .. end + 1 h)."""
    if not ramps:
        return []
    variants = ["fg-da", "fg-da+fg-rt", "fg-da+tv-kf", "fg-da+persistence"]
    rows: list[dict] = []
    for event in ramps[:40]:
        start = event.start_utc
        end = event.end_utc + timedelta(hours=1)
        result = run_settlement(
            store,
            settle_cfg,
            start=start,
            end=end,
            variants=variants,
            portfolio=Portfolio(),
            spread=spread,
            require_corrections=True,
        )
        tv = result.summary.filter(pl.col("variant") == "fg-da+tv-kf")
        base = result.summary.filter(pl.col("variant") == "fg-da")
        if tv.is_empty() or base.is_empty():
            continue
        rows.append(
            {
                "start_utc": start,
                "delta_mw": event.delta_mw,
                "intervals": int(tv["intervals"][0]),
                "tvkf_cost_py": float(tv["cost_per_mw_year"][0] or 0),
                "fgda_cost_py": float(base["cost_per_mw_year"][0] or 0),
                "saved_py": float(base["cost_per_mw_year"][0] or 0)
                - float(tv["cost_per_mw_year"][0] or 0),
            }
        )
    return rows


def euro_table(
    store: Store,
    settle_cfg: SettleConfig,
    *,
    spreads: tuple[float, ...] = (0.0, 5.0, 10.0),
) -> tuple[list[dict], datetime | None, datetime | None]:
    """National settlement on the FG-RT snapshot overlap (M5 task 2.1 slice)."""
    window = settlement_window(store)
    if window is None:
        return [], None, None
    start, end = window
    variants = ["fg-da", "fg-da+fg-rt", "fg-da+tv-kf", "fg-da+persistence"]
    rows: list[dict] = []
    for spread in spreads:
        result = run_settlement(
            store,
            settle_cfg,
            start=start,
            end=end,
            variants=variants,
            portfolio=Portfolio(),
            spread=spread,
            require_corrections=True,
        )
        for record in result.summary.iter_rows(named=True):
            cost_py = record.get("cost_per_mw_year")
            share = record.get("share_of_saving_pct")
            rows.append(
                {
                    "spread": spread,
                    "variant": record["variant"],
                    "intervals": record["intervals"],
                    "cost_per_mw_year": float(cost_py) if cost_py is not None else 0.0,
                    "share_saved_pct": float(share) if share is not None else 0.0,
                }
            )
    return rows, start, end


def revision_anticipation_metrics(
    store: Store,
    data_dir: Path,
    cfg: BenchmarkConfig,
    *,
    lead_min: int = 60,
) -> dict:
    """Correlation and sign agreement: TV-KF − FG-RT vs next FG-RT snapshot on same target."""
    frame = build_evaluation_rows(store, data_dir, cfg, lead_min, replay_only=False)
    if frame.is_empty() or "tvkf_mw" not in frame.columns:
        return {"lead_min": lead_min, "n": 0}
    fg = store.read(FG_RT).select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("issued_at_utc"),
        pl.col("value").alias("fg_rt_mw"),
    )
    devs: list[float] = []
    deltas: list[float] = []
    for row in frame.drop_nulls(subset=["tvkf_mw", "fg_rt_mw"]).iter_rows(named=True):
        target = row["target_start_utc"]
        issue = row["issue_time"]
        dev = float(row["tvkf_mw"]) - float(row["fg_rt_mw"])
        nxt = (
            fg.filter(
                (pl.col("target_start_utc") == target)
                & (pl.col("issued_at_utc") > issue)
                & (pl.col("issued_at_utc") < target)
            )
            .sort("issued_at_utc")
            .head(1)
        )
        if nxt.is_empty():
            continue
        delta = float(nxt["fg_rt_mw"][0]) - float(row["fg_rt_mw"])
        if delta == 0.0:
            continue
        devs.append(dev)
        deltas.append(delta)
    n = len(devs)
    if n < 2:
        return {"lead_min": lead_min, "n": n}
    dev_arr = np.asarray(devs)
    delta_arr = np.asarray(deltas)
    corr = float(np.corrcoef(dev_arr, delta_arr)[0, 1])
    sign_agree = float(np.mean(np.sign(dev_arr) == np.sign(delta_arr)))
    low, high = _pair_bootstrap_corr(dev_arr, delta_arr, cfg.bootstrap_draws)
    return {
        "lead_min": lead_min,
        "n": n,
        "pearson_r": corr,
        "pearson_r_ci_low": low,
        "pearson_r_ci_high": high,
        "sign_agreement_pct": 100.0 * sign_agree,
    }


def _pair_bootstrap_corr(dev: np.ndarray, delta: np.ndarray, draws: int) -> tuple[float, float]:
    rng = np.random.default_rng(SEED)
    n = dev.size
    point = float(np.corrcoef(dev, delta)[0, 1]) if n >= 2 else 0.0
    if n < 3:
        return point, point
    samples: list[float] = []
    for _ in range(draws):
        idx = rng.integers(0, n, n)
        if np.std(dev[idx]) < 1e-9 or np.std(delta[idx]) < 1e-9:
            continue
        samples.append(float(np.corrcoef(dev[idx], delta[idx])[0, 1]))
    if not samples:
        return point, point
    return float(np.percentile(samples, 2.5)), float(np.percentile(samples, 97.5))


def _nowcast_snapshots(store: Store, data_dir: Path) -> pl.DataFrame:
    nc = load_nowcast_leads(data_dir, 60)
    if nc is not None and "tvkf_mw" in nc.columns:
        return nc.rename({"target_start_utc": "ts_start_utc", "tvkf_mw": "value"}).select(
            "ts_start_utc", "issued_at_utc", "value"
        )
    snap = store.read("nowcast_tvkf")
    return snap.select("ts_start_utc", "issued_at_utc", "value")


def _false_alarms(
    snap: pl.DataFrame,
    negatives: list[RampEvent],
    cfg: BenchmarkConfig,
) -> int:
    """Detections on sub-threshold actual windows (proxy for FAR numerator)."""
    count = 0
    for event in negatives[:120]:
        if first_detection_time(snap, event, cfg, before=event.end_utc) is not None:
            count += 1
    return count


def _negative_ramp_windows(
    store: Store,
    cfg: BenchmarkConfig,
    positives: list[RampEvent],
    *,
    max_count: int = 120,
) -> list[RampEvent]:
    """Windows with actual change below ramp threshold (non-events)."""
    actual = store.read(ACTUAL_KEY).sort("ts_start_utc")
    cap = store.read(CAPACITY_KEY).sort("ts_start_utc")
    joined = actual.join_asof(
        cap.rename({"value": "capacity_mw", "ts_start_utc": "cap_ts"}),
        left_on="ts_start_utc",
        right_on="cap_ts",
    )
    window_steps = max(1, cfg.ramp_window_min // 15)
    positive_starts = {event.start_utc for event in positives}
    negatives: list[RampEvent] = []
    frame = joined
    for index in range(frame.height - window_steps):
        start = frame["ts_start_utc"][index]
        if start in positive_starts:
            continue
        end = frame["ts_start_utc"][index + window_steps]
        delta = float(frame["value"][index + window_steps] - frame["value"][index])
        capacity = float(frame["capacity_mw"][index])
        if capacity <= 0 or abs(delta) >= cfg.ramp_fraction_capacity * capacity:
            continue
        negatives.append(RampEvent(start, end, delta, capacity))
        if len(negatives) >= max_count:
            break
    return negatives


def ramp_detection_metrics(
    store: Store,
    data_dir: Path,
    events: list[RampEvent],
    cfg: BenchmarkConfig,
) -> list[dict]:
    """POD, FAR and CSI on ramp events plus a non-event sample."""
    if not events:
        return []
    fg_rt = store.read(FG_RT)
    tvkf = _nowcast_snapshots(store, data_dir)
    negatives = _negative_ramp_windows(store, cfg, events)
    rows = []
    for label, snap in (("FG-RT", fg_rt), ("TV-KF", tvkf)):
        tp = sum(
            1
            for event in events
            if first_detection_time(snap, event, cfg, before=event.end_utc) is not None
        )
        fn = len(events) - tp
        fp = _false_alarms(snap, negatives, cfg)
        far = fp / (fp + tp) if (fp + tp) > 0 else 0.0
        csi = tp / (tp + fp + fn) if (tp + fp + fn) > 0 else 0.0
        rows.append(
            {
                "competitor": label,
                "events": len(events),
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "pod": tp / len(events),
                "far": far,
                "csi": csi,
                "negatives_sampled": len(negatives),
            }
        )
    return rows


def live_months(store: Store) -> int:
    fg = store.read(FG_RT)
    live = fg.filter(pl.col("quality_flag").is_null() | (pl.col("quality_flag") != "replay"))
    if live.is_empty():
        return 0
    months = live.select(pl.col("issued_at_utc").dt.truncate("1mo")).unique().height
    return months


def run_evaluate(
    store: Store,
    data_dir: Path,
    cfg: BenchmarkConfig,
    settle_cfg: SettleConfig | None = None,
    imbalance_cfg: ImbalanceConfig | None = None,
) -> tuple[dict, str]:
    """Compute tables and render the Markdown report."""
    nowcast_cache: dict[int, pl.DataFrame | None] = {}
    accuracy_rows = []
    skill_ci_rows = []
    for lead in cfg.horizons_min:
        frame = build_evaluation_rows(
            store,
            data_dir,
            cfg,
            lead,
            replay_only=False,
            nowcast_replay_only=True,
            nowcast_cache=nowcast_cache,
        )
        if frame.is_empty():
            continue
        for label, col in (
            ("FG-DA", "fg_da_mw"),
            ("FG-RT", "fg_rt_mw"),
            ("PERS", "persist_mw"),
            ("TV-KF", "tvkf_mw"),
        ):
            if col not in frame.columns or frame[col].null_count() == frame.height:
                continue
            scored = frame.drop_nulls(subset=[col])
            stats = mae_rmse_skill(scored, col)
            accuracy_rows.append({"lead_min": lead, "competitor": label, **stats})
            daily = scored.with_columns(pl.col("target_start_utc").dt.truncate("1d").alias("day"))
            daily_err = daily.group_by("day").agg(
                (pl.col(col) - pl.col("actual_mw")).abs().mean().alias("mae")
            )
            fg_err = daily.group_by("day").agg(
                (pl.col("fg_rt_mw") - pl.col("actual_mw")).abs().mean().alias("mae_fg")
            )
            merged = daily_err.join(fg_err, on="day", how="inner")
            if label == "TV-KF" and merged.height > 0:
                diff = (merged["mae_fg"] - merged["mae"]).to_numpy()
                low, high = _daily_bootstrap(diff, cfg.bootstrap_draws)
                skill_ci_rows.append(
                    {
                        "lead_min": lead,
                        "skill_mae_diff_mw_low": low,
                        "skill_mae_diff_mw_high": high,
                    }
                )

    ramps = detect_ramps_from_store(store, cfg)
    max_ramps_lead = 25
    ramps_for_gain = ramps[-max_ramps_lead:] if len(ramps) > max_ramps_lead else ramps
    gain_lead = 60
    for lead in cfg.horizons_min:
        if lead >= 60:
            gain_lead = lead
            break
    ramp_table = lead_time_gains_nowcast(
        store,
        data_dir,
        ramps_for_gain,
        cfg,
        lead_min=gain_lead,
    )
    revision = revision_anticipation_metrics(store, data_dir, cfg, lead_min=gain_lead)
    ramp_pod = ramp_detection_metrics(store, data_dir, ramps, cfg)
    early_rows: list[dict] = []
    if imbalance_cfg is not None:
        from tuulivahti.engine.benchmark_early_warning import early_warning_rows

        early_rows = early_warning_rows(store, data_dir, cfg, imbalance_cfg)
    euro_ramp_rows: list[dict] = []
    if settle_cfg is not None and ramps:
        euro_ramp_rows = euro_ramp_table(store, settle_cfg, ramps)
    months_live = live_months(store)
    preliminary = months_live < cfg.min_live_months or len(ramps) < cfg.min_ramp_events
    title = "preliminary" if preliminary else "replay"
    euro_rows: list[dict] = []
    euro_start: datetime | None = None
    euro_end: datetime | None = None
    if settle_cfg is not None:
        euro_rows, euro_start, euro_end = euro_table(store, settle_cfg)
    report = render_report(
        accuracy_rows,
        skill_ci_rows,
        ramp_table,
        len(ramps),
        months_live,
        cfg,
        euro_rows=euro_rows,
        euro_start=euro_start,
        euro_end=euro_end,
        revision=revision,
        ramp_pod=ramp_pod,
        early_rows=early_rows,
        euro_ramp_rows=euro_ramp_rows,
        preliminary=preliminary,
        title=title,
    )
    meta = {
        "preliminary": preliminary,
        "ramp_events": len(ramps),
        "live_months": months_live,
        "accuracy_rows": accuracy_rows,
        "skill_ci_rows": skill_ci_rows,
        "euro_rows": euro_rows,
        "revision": revision,
        "ramp_pod": ramp_pod,
        "early_rows": early_rows,
        "euro_ramp_rows": euro_ramp_rows,
    }
    return meta, report


def render_report(
    accuracy_rows: list[dict],
    skill_ci_rows: list[dict],
    ramp_table: pl.DataFrame,
    ramp_count: int,
    live_months_count: int,
    cfg: BenchmarkConfig,
    *,
    euro_rows: list[dict],
    euro_start: datetime | None,
    euro_end: datetime | None,
    revision: dict,
    ramp_pod: list[dict],
    early_rows: list[dict],
    euro_ramp_rows: list[dict],
    preliminary: bool,
    title: str,
) -> str:
    lines = [
        f"# Fingrid benchmark ({title})",
        "",
        "Compares stored FG-DA, FG-RT, persistence and **TV-KF** (nowcast replay proxy; "
        "TV-NS/TV-AMV/TV-FULL arrive with M4). Headline numbers are **replay** until "
        f"≥{cfg.min_live_months} live months and ≥{cfg.min_ramp_events} ramp events.",
        "",
        f"**Status:** {'PRELIMINARY' if preliminary else 'replay complete'} "
        f"(live FG-RT months={live_months_count}, ramps={ramp_count}).",
        "",
        "## Accuracy by horizon (replay, % of mean capacity)",
        "",
        "| lead (min) | competitor | n | MAE % cap | skill vs FG-RT |",
        "|---:|---|---:|---:|---:|",
    ]
    for row in accuracy_rows:
        lines.append(
            f"| {row['lead_min']} | {row['competitor']} | {row['n']} | "
            f"{row['mae_pct_capacity']:.2f} | {row['skill_vs_fg_rt']:.3f} |"
        )
    if euro_rows and euro_start and euro_end:
        lines.extend(
            [
                "",
                "## Euros (national, FG-RT overlap window)",
                "",
                f"Window: **{euro_start}** .. **{euro_end}** "
                "(corrections required on all variants).",
                "",
                "| spread €/MWh | variant | intervals | €/MW·year | share saved vs fg-da |",
                "|---:|---|---:|---:|---:|",
            ]
        )
        for row in euro_rows:
            lines.append(
                f"| {row['spread']:.0f} | {row['variant']} | {row['intervals']} | "
                f"{row['cost_per_mw_year']:.0f} | {row['share_saved_pct']:.1f} |"
            )
    if revision.get("n", 0):
        lines.extend(
            [
                "",
                "## Revision anticipation (TV-KF − FG-RT vs next FG-RT change)",
                "",
                f"Lead **{revision['lead_min']}** min; pairs **n={revision['n']}**. "
                f"Pearson **r={revision['pearson_r']:.3f}** "
                f"[{revision.get('pearson_r_ci_low', revision['pearson_r']):.3f}, "
                f"{revision.get('pearson_r_ci_high', revision['pearson_r']):.3f}] "
                f"(bootstrap); sign agreement **{revision['sign_agreement_pct']:.1f} %**.",
            ]
        )
    if early_rows:
        lines.extend(
            [
                "",
                "## Early warning (hold-out, logistic)",
                "",
                "| lead | target | model | n_test | AUC [95%] | Brier | prec@70%rec |",
                "|---:|---|---|---:|---:|---:|---:|",
            ]
        )
        for row in early_rows:
            lines.append(
                f"| {row['lead_min']} | {row['target']} | {row['model']} | {row['n_test']} | "
                f"{row['auc']:.3f} [{row.get('auc_ci_low', row['auc']):.3f},"
                f"{row.get('auc_ci_high', row['auc']):.3f}] | "
                f"{row['brier']:.3f} | {row['precision_at_recall']:.2f} |"
            )
    if euro_ramp_rows:
        lines.extend(
            [
                "",
                "## Euros on ramp windows (spread 5 €/MWh, tv-kf vs fg-da)",
                "",
                "| start (UTC) | Δ MW | intervals | tv-kf €/MW·y | fg-da €/MW·y | saved |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for row in euro_ramp_rows[:20]:
            lines.append(
                f"| {row['start_utc']} | {row['delta_mw']:.0f} | {row['intervals']} | "
                f"{row['tvkf_cost_py']:.0f} | {row['fgda_cost_py']:.0f} | {row['saved_py']:.0f} |"
            )
    if ramp_pod:
        lines.extend(
            [
                "",
                "## Ramp detection (events + non-event sample)",
                "",
                "| competitor | TP | FP | FN | POD | FAR | CSI |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in ramp_pod:
            lines.append(
                f"| {row['competitor']} | {row['tp']} | {row['fp']} | {row['fn']} | "
                f"{row['pod']:.2f} | {row['far']:.2f} | {row['csi']:.2f} |"
            )
    if skill_ci_rows:
        lines.extend(["", "## TV-KF − FG-RT daily MAE (bootstrap 95 %, MW)", ""])
        for row in skill_ci_rows:
            lines.append(
                f"- {row['lead_min']} min: [{row['skill_mae_diff_mw_low']:.1f}, "
                f"{row['skill_mae_diff_mw_high']:.1f}]"
            )
    if ramp_table.height:
        gains = ramp_table.filter(pl.col("gain_min").is_not_null())
        median_gain = float(gains["gain_min"].median()) if gains.height else 0.0
        share_pos = float((gains["gain_min"] > 0).mean()) if gains.height else 0.0
        lines.extend(
            [
                "",
                "## Ramps and lead-time gain (TV-KF vs FG-RT, 60 min horizon)",
                "",
                f"Events (≥{cfg.ramp_fraction_capacity:.0%} capacity / "
                f"{cfg.ramp_window_min} min): **{ramp_count}**. "
                f"Median gain (FG-RT detect − TV-KF detect): **{median_gain:.1f} min** "
                f"(positive ⇒ TV-KF earlier). Share TV-KF earlier: **{share_pos:.1%}**.",
                "",
                "| start (UTC) | Δ MW | gain (min) |",
                "|---|---:|---:|",
            ]
        )
        for row in ramp_table.head(30).iter_rows(named=True):
            gain = row["gain_min"]
            gain_s = f"{gain:.1f}" if gain is not None else "—"
            lines.append(f"| {row['start_utc']} | {row['delta_mw']:.0f} | {gain_s} |")
        if ramp_table.height > 30:
            lines.append(f"| … | ({ramp_table.height - 30} more) | |")
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            "- Early-warning table is a logistic replay slice; bootstrap CIs not shown yet.",
            "- Ramp FAR/CSI and euro ramp breakdown not in this slice yet.",
            "- FG-RT history in the live store is still short; headline claims stay preliminary.",
            "- National errors smooth park-level imbalance; intraday spread is assumed for euros.",
            "- Replay nowcast uses ECMWF 00/12 UTC archive only (conservative vs live).",
            "",
        ]
    )
    return "\n".join(lines)
