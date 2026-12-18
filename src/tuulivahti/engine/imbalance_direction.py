"""M8: imbalance direction / spread-sign models and virtual-battery backtest (replay only).

Purpose: measure whether open-data features predict mFRR dominating direction and the sign of
(P_imb − P_da) at 15–120 min leads, and whether that beats naive policies in €/MW/year.
Inputs: the store, `nowcast` blend replay forecasts, `ImbalanceConfig`, `SettleConfig`.
Outputs: markdown report tables and metrics structs for `vahti imbalance --evaluate`.
Explained in: openspec/changes/m8-imbalance-direction/explainer.md and design.md.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
import polars as pl
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, log_loss
from sklearn.preprocessing import StandardScaler

from tuulivahti.config import EvaluationRegime, ImbalanceConfig, SettleConfig
from tuulivahti.data.store import Store
from tuulivahti.engine.blend_job import euro_prices
from tuulivahti.settle import HOURS_PER_STEP

log = logging.getLogger(__name__)

STEP = timedelta(minutes=15)
DRAWS = 2000
SEED = 11
FEATURES_MARKET = [
    "last_direction",
    "last_calc_imb",
    "calc_imb_mean_4",
    "p_da",
    "hour_sin",
    "hour_cos",
    "month",
]
FEATURES_WIND = FEATURES_MARKET + [
    "wind_actual_mw",
    "fg_da_mw",
    "fg_rt_mw",
    "fg_rt_minus_fg_da",
    "actual_minus_fg_da",
]
FEATURES = FEATURES_WIND + ["blend_minus_fg_da"]


@dataclass(frozen=True)
class BootstrapInterval:
    low: float
    high: float


def _month_key(ts: datetime) -> str:
    return f"{ts.year:04d}-{ts.month:02d}"


def _bootstrap_mean(daily: np.ndarray) -> BootstrapInterval:
    rng = np.random.default_rng(SEED)
    n = daily.size
    if n == 0:
        return BootstrapInterval(0.0, 0.0)
    idx = rng.integers(0, n, (DRAWS, n))
    means = daily[idx].mean(axis=1)
    return BootstrapInterval(float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)))


def _obs_available(frame: pl.DataFrame, lag_s: int) -> pl.DataFrame:
    return frame.with_columns(
        (pl.col("ts_end_utc") + pl.duration(seconds=lag_s)).alias("available_at")
    ).sort("available_at")


def _asof_last(
    issues: pl.DataFrame,
    obs: pl.DataFrame,
    value_col: str,
    out_col: str,
    lag_s: int,
) -> pl.DataFrame:
    hist = _obs_available(obs, lag_s).select("available_at", pl.col("value").alias(out_col))
    joined = issues.sort("issue_time").join_asof(
        hist, left_on="issue_time", right_on="available_at"
    )
    extra = [c for c in joined.columns if c == "available_at" or c.startswith("available_at_")]
    return joined.drop(extra) if extra else joined


def _snapshot_asof(
    issues: pl.DataFrame,
    snap: pl.DataFrame,
    value_name: str,
) -> pl.DataFrame:
    """Last forecast snapshot per target with issued_at_utc <= issue_time."""
    if issues.is_empty():
        return issues.with_columns(pl.lit(None, dtype=pl.Float64).alias(value_name))
    keyed = issues.with_row_index("__row")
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


def _fg_da_asof(issues: pl.DataFrame, store: Store) -> pl.DataFrame:
    snap = store.read("wind_fcst_fg_da")
    return _snapshot_asof(issues, snap, "fg_da_mw")


def _fg_rt_asof(issues: pl.DataFrame, store: Store) -> pl.DataFrame:
    snap = store.read("wind_fcst_fg_rt")
    return _snapshot_asof(issues, snap, "fg_rt_mw")


def _blend_asof(
    issues: pl.DataFrame, directory: pl.DataFrame, lead_min: int, quality: str
) -> pl.DataFrame:
    sub = directory.filter(pl.col("lead_min") == lead_min)
    if "replay" in sub.columns:
        sub = sub.filter(pl.col("replay"))
    if quality == "replay" and "quality_flag" in sub.columns:
        sub = sub.filter(pl.col("quality_flag") == quality)
    snap = sub.select(
        pl.col("target_start_utc").alias("ts_start_utc"),
        pl.col("issued_at_utc"),
        pl.col("blend_mw").alias("value"),
    )
    return _snapshot_asof(issues, snap, "blend_mw")


def build_issue_table(
    store: Store,
    blend_dir: pl.DataFrame,
    cfg: ImbalanceConfig,
    lead_min: int,
) -> pl.DataFrame:
    """One row per delivery quarter with features at issue time and targets at delivery."""
    lag15 = cfg.lags_s.fingrid_15m
    lag1 = cfg.lags_s.calculated_imbalance_1m
    lag_w = cfg.lags_s.wind_actual_15m

    direction = store.read("mfrr_dominating_direction").select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("ts_end_utc"),
        pl.col("value").alias("direction"),
    )
    calc = store.read("calculated_imbalance")
    prices = euro_prices(store)
    quarters = (
        direction.join(prices, on="target_start_utc", how="inner")
        .with_columns((pl.col("p_imb") - pl.col("p_da")).alias("spread"))
        .with_columns(
            pl.when(pl.col("spread") > 0)
            .then(1)
            .when(pl.col("spread") < 0)
            .then(-1)
            .otherwise(0)
            .alias("spread_sign"),
            pl.col("target_start_utc").dt.convert_time_zone("Europe/Helsinki").alias("ts_h"),
        )
        .with_columns(
            pl.col("ts_h").dt.month().alias("month"),
            pl.col("ts_h").dt.hour().alias("hour"),
            (pl.col("target_start_utc") - pl.duration(minutes=lead_min)).alias("issue_time"),
        )
    )

    issues = quarters.select(
        "target_start_utc",
        "ts_end_utc",
        "issue_time",
        "direction",
        "spread",
        "spread_sign",
        "p_da",
        "p_imb",
        "month",
        "hour",
    )
    spread_hist = quarters.select(
        (pl.col("ts_end_utc") + pl.duration(seconds=lag15)).alias("available_at"),
        pl.col("spread_sign").alias("last_spread_sign"),
    ).sort("available_at")
    issues = issues.sort("issue_time").join_asof(
        spread_hist, left_on="issue_time", right_on="available_at"
    )
    extra = [c for c in issues.columns if c == "available_at" or c.startswith("available_at_")]
    if extra:
        issues = issues.drop(extra)
    dir_obs = store.read("mfrr_dominating_direction")
    issues = _asof_last(issues, dir_obs, "value", "last_direction", lag15)
    issues = _asof_last(
        issues,
        calc,
        "value",
        "last_calc_imb",
        lag1,
    )
    # Hourly mean of calc imbalance approximated by the lag-respecting last point (V28 history).
    issues = issues.with_columns(pl.col("last_calc_imb").alias("calc_imb_mean_4"))
    issues = _asof_last(
        issues,
        store.read("wind_actual_15m"),
        "value",
        "wind_actual_mw",
        lag_w,
    )
    issues = _fg_da_asof(issues, store)
    issues = _fg_rt_asof(issues, store)
    issues = issues.with_columns(pl.col("fg_rt_mw").is_not_null().alias("fg_rt_observed"))
    issues = issues.with_columns(pl.col("fg_rt_mw").fill_null(pl.col("fg_da_mw")))
    if not blend_dir.is_empty():
        issues = _blend_asof(issues, blend_dir, lead_min, cfg.replay_filter_quality)
    else:
        issues = issues.with_columns(pl.lit(None).alias("blend_mw"))
    issues = issues.with_columns(
        (pl.col("blend_mw") - pl.col("fg_da_mw")).alias("blend_minus_fg_da"),
        (pl.col("fg_rt_mw") - pl.col("fg_da_mw")).alias("fg_rt_minus_fg_da"),
        (pl.col("wind_actual_mw") - pl.col("fg_da_mw")).alias("actual_minus_fg_da"),
        (2 * np.pi * pl.col("hour") / 24).sin().alias("hour_sin"),
        (2 * np.pi * pl.col("hour") / 24).cos().alias("hour_cos"),
        pl.col("target_start_utc")
        .map_elements(_month_key, return_dtype=pl.Utf8)
        .alias("month_key"),
        pl.lit(lead_min).alias("lead_min"),
    )
    issues = issues.with_columns(
        pl.col("blend_minus_fg_da").fill_null(0),
        pl.col("blend_mw").fill_null(pl.col("fg_da_mw")),
        pl.col("last_calc_imb").fill_null(0),
        pl.col("calc_imb_mean_4").fill_null(0),
        pl.col("last_spread_sign").fill_null(pl.col("last_direction")),
    )
    need = [
        "direction",
        "spread_sign",
        "last_spread_sign",
        "last_direction",
        "p_da",
        "p_imb",
        "fg_da_mw",
        "wind_actual_mw",
    ]
    return issues.drop_nulls(subset=need)


def _read_blend_forecasts(paths: pl.DataFrame | None, data_dir) -> pl.DataFrame:
    from pathlib import Path

    path = Path(data_dir) / "nowcast" / "blend" / "forecasts.parquet"
    if not path.is_file():
        log.warning("no blend forecasts at %s; wind blend feature omitted", path)
        return pl.DataFrame()
    frame = pl.read_parquet(path)
    if "replay" not in frame.columns:
        frame = frame.with_columns(pl.lit(True).alias("replay"))
    return frame


def split_periods(months: list[str], holdout: int) -> tuple[list[str], list[str]]:
    ordered = sorted(months)
    if holdout <= 0 or len(ordered) <= holdout:
        return ordered, []
    return ordered[:-holdout], ordered[-holdout:]


def filter_regime(frame: pl.DataFrame, regime: EvaluationRegime) -> pl.DataFrame:
    """Slice issue rows for an evaluation regime (extra report tables)."""
    out = frame
    if regime.target_start_utc_from is not None:
        out = out.filter(pl.col("target_start_utc") >= regime.target_start_utc_from)
    if regime.require_nonzero_calc_imb:
        out = out.filter(pl.col("last_calc_imb") != 0)
    if regime.require_fg_rt_snapshot:
        out = out.filter(pl.col("fg_rt_observed"))
    return out


def proba_to_sign(proba: np.ndarray, classes: np.ndarray, threshold: float) -> np.ndarray:
    """Map spread-sign probabilities to −1/0/+1; idle when no side clears the threshold."""
    mapping = {float(c): i for i, c in enumerate(classes)}
    out = np.zeros(proba.shape[0])
    for i, row in enumerate(proba):
        best_cls = 0.0
        best_p = 0.0
        for cls in (1.0, -1.0):
            idx = mapping.get(cls)
            if idx is None:
                continue
            p = row[idx]
            if p >= threshold and p > best_p:
                best_p = p
                best_cls = cls
        out[i] = best_cls
    return out


def tune_threshold(
    train: pl.DataFrame,
    classes: np.ndarray,
    proba_train: np.ndarray,
    *,
    cfg: ImbalanceConfig,
    settle: SettleConfig,
    energy_mwh: float,
) -> float:
    """Pick a probability threshold on training rows only (battery €/MW/year)."""
    best_t = cfg.policy_threshold_grid[0]
    best_eur = float("-inf")
    for threshold in cfg.policy_threshold_grid:
        signs = proba_to_sign(proba_train, classes, threshold)
        daily = _daily_profit(
            train,
            signs,
            cfg=cfg,
            settle=settle,
            energy_mwh=energy_mwh,
        )
        eur = annualize_profit(daily, cfg.battery.power_mw)
        if eur > best_eur:
            best_eur = eur
            best_t = threshold
    return best_t


def _rolling_score_plan(
    months: list[str], holdout: int, train_min: int
) -> list[tuple[str, list[str], str]]:
    ordered = sorted(months)
    holdout_set = (
        set(ordered[-holdout:]) if holdout > 0 and len(ordered) > holdout else set()
    )
    plan: list[tuple[str, list[str], str]] = []
    for i, month in enumerate(ordered):
        train = ordered[:i]
        if len(train) < train_min:
            continue
        period = "holdout" if month in holdout_set else "test"
        plan.append((month, train, period))
    return plan


def _daily_profit(
    frame: pl.DataFrame,
    pred: np.ndarray,
    *,
    fee_eur_per_mwh: float | None = None,
    degradation_eur_per_mwh: float | None = None,
    **kw,
) -> pl.DataFrame:
    bat = backtest_policy(
        frame,
        pred,
        fee_eur_per_mwh=fee_eur_per_mwh,
        degradation_eur_per_mwh=degradation_eur_per_mwh,
        **kw,
    )
    return bat.group_by(pl.col("target_start_utc").dt.date().alias("day")).agg(
        pl.col("profit_eur").sum()
    )


def _fit_predict(
    train: pl.DataFrame,
    test: pl.DataFrame,
    target: str,
    features: list[str] | None = None,
) -> dict[str, np.ndarray]:
    feat = features or FEATURES
    y_train = train[target].to_numpy()
    y_test = test[target].to_numpy()
    x_train = train.select(feat).to_numpy()
    x_test = test.select(feat).to_numpy()
    mode = float(train[target].mode().first() or 0)
    persist_col = "last_direction" if target == "direction" else "last_spread_sign"
    out: dict[str, np.ndarray] = {
        "climatology": np.full_like(y_test, mode, dtype=float),
        "persistence": test[persist_col].to_numpy().astype(float),
        "calc_sign": np.sign(test["last_calc_imb"].to_numpy()),
    }
    scaler = StandardScaler()
    xt = scaler.fit_transform(x_train)
    xs = scaler.transform(x_test)
    classes = np.unique(y_train)
    lr = LogisticRegression(max_iter=500)
    lr.fit(xt, y_train)
    out["logistic"] = lr.predict(xs)
    hgb = HistGradientBoostingClassifier(
        max_depth=5, max_iter=80, learning_rate=0.1, random_state=SEED
    )
    hgb.fit(x_train, y_train)
    out["hgb"] = hgb.predict(x_test)
    out["logistic_proba"] = lr.predict_proba(xs)
    out["hgb_proba"] = hgb.predict_proba(xs)
    out["hgb_proba_train"] = hgb.predict_proba(x_train)
    out["classes"] = classes
    return out


def _metrics(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    classes: np.ndarray,
    proba: np.ndarray | None = None,
) -> dict[str, float]:
    mask = ~np.isnan(y_pred)
    if mask.sum() == 0:
        return {"accuracy": 0.0, "log_loss": float("nan"), "base_rate": 0.0}
    yt = y_true[mask]
    yp = y_pred[mask]
    base = max((yt == c).mean() for c in np.unique(yt)) if yt.size else 0.0
    ll = float("nan")
    if proba is not None and proba.shape[0] == yt.size:
        try:
            ll = float(log_loss(yt, proba, labels=classes))
        except ValueError:
            ll = float("nan")
    return {
        "accuracy": float(accuracy_score(yt, yp)),
        "log_loss": ll,
        "base_rate": float(base),
    }


def simulate_battery_quarter(
    *,
    action_sign: int,
    p_imb: float,
    energy_mwh: float,
    fee: float,
    degradation: float,
) -> float:
    """Net euro for one quarter-hour leg (signed energy at imbalance price)."""
    if action_sign == 0 or energy_mwh <= 0:
        return 0.0
    e = action_sign * energy_mwh
    return -e * p_imb - fee * abs(e) - degradation * abs(e)


def backtest_policy(
    frame: pl.DataFrame,
    pred_spread_sign: np.ndarray,
    *,
    cfg: ImbalanceConfig,
    settle: SettleConfig,
    energy_mwh: float,
    fee_eur_per_mwh: float | None = None,
    degradation_eur_per_mwh: float | None = None,
) -> pl.DataFrame:
    fee = settle.fee_eur_per_mwh if fee_eur_per_mwh is None else fee_eur_per_mwh
    deg = (
        cfg.battery.degradation_eur_per_mwh
        if degradation_eur_per_mwh is None
        else degradation_eur_per_mwh
    )
    power_step = cfg.battery.power_mw * HOURS_PER_STEP
    soc = energy_mwh * 0.5
    e_min = cfg.battery.soc_min_frac * energy_mwh
    e_max = cfg.battery.soc_max_frac * energy_mwh
    eff = cfg.battery.efficiency
    rows = []
    for i, row in enumerate(frame.iter_rows(named=True)):
        sign = int(np.sign(pred_spread_sign[i])) if i < len(pred_spread_sign) else 0
        if sign == 0:
            action = 0
            trade_e = 0.0
        elif sign > 0:
            # P_imb > P_da expected: sell/discharge at the higher imbalance price.
            room = max(0.0, soc - e_min)
            trade_e = min(power_step, room)
            action = -1 if trade_e > 0 else 0
            if action:
                soc -= trade_e / eff
        else:
            room = max(0.0, e_max - soc)
            trade_e = min(power_step, room)
            action = 1 if trade_e > 0 else 0
            if action:
                soc += trade_e * eff
        profit = simulate_battery_quarter(
            action_sign=action,
            p_imb=row["p_imb"],
            energy_mwh=trade_e,
            fee=fee,
            degradation=deg,
        )
        rows.append(
            {
                "target_start_utc": row["target_start_utc"],
                "month_key": row["month_key"],
                "profit_eur": profit,
                "action": action,
            }
        )
    return pl.DataFrame(rows)


def annualize_profit(daily: pl.DataFrame, power_mw: float) -> float:
    if daily.is_empty() or power_mw <= 0:
        return 0.0
    total = daily["profit_eur"].sum()
    days = daily["day"].n_unique()
    if days == 0:
        return 0.0
    return float(total / days * 365.25 / power_mw)


def run_evaluate(
    store: Store,
    data_dir,
    cfg: ImbalanceConfig,
    settle: SettleConfig,
) -> tuple[pl.DataFrame, pl.DataFrame, str]:
    """Build metrics and battery tables; render markdown report body."""
    blend = _read_blend_forecasts(None, data_dir)
    metric_rows: list[dict[str, object]] = []
    battery_rows: list[dict[str, object]] = []
    verdict_rows: list[dict[str, object]] = []
    sensitivity_rows: list[dict[str, object]] = []
    threshold_rows: list[dict[str, object]] = []
    energy_variants = list(
        dict.fromkeys(
            [cfg.battery.energy_mwh, *[v.energy_mwh for v in cfg.battery.variants]]
        )
    )

    for lead in cfg.leads_min:
        base = build_issue_table(store, blend, cfg, lead)
        if base.is_empty():
            continue
        for regime in cfg.evaluation_regimes:
            frame = filter_regime(base, regime)
            if frame.is_empty():
                continue
            months = frame["month_key"].unique().to_list()
            plan = _rolling_score_plan(months, cfg.holdout_months, cfg.train_months)
            bat_kw = dict(cfg=cfg, settle=settle)
            pooled_test: list[pl.DataFrame] = []
            pooled_thresh_sign: list[np.ndarray] = []

            for month, train_months, period in plan:
                train = frame.filter(pl.col("month_key").is_in(train_months))
                test = frame.filter(pl.col("month_key") == month)
                if train.height < cfg.min_rows or test.is_empty():
                    continue
                spread_preds = _fit_predict(train, test, "spread_sign")
                dir_preds = _fit_predict(train, test, "direction")
                for target, preds in (("spread_sign", spread_preds), ("direction", dir_preds)):
                    classes = preds["classes"]
                    y = test[target].to_numpy()
                    for name in (
                        "climatology",
                        "persistence",
                        "calc_sign",
                        "logistic",
                        "hgb",
                    ):
                        proba = preds.get(f"{name}_proba") if name in ("logistic", "hgb") else None
                        m = _metrics(y, preds[name], classes, proba)
                        metric_rows.append(
                            {
                                "regime": regime.key,
                                "lead_min": lead,
                                "period": period,
                                "month_key": month,
                                "model": name,
                                "target": target,
                                "feature_set": "full",
                                **m,
                                "n": test.height,
                            }
                        )
                    if period != "holdout":
                        continue
                    for feat_name, feats in (
                        ("market", FEATURES_MARKET),
                        ("wind", FEATURES_WIND),
                    ):
                        ab = _fit_predict(train, test, target, feats)
                        m = _metrics(
                            y,
                            ab["hgb"],
                            ab["classes"],
                            ab.get("hgb_proba"),
                        )
                        metric_rows.append(
                            {
                                "regime": regime.key,
                                "lead_min": lead,
                                "period": period,
                                "month_key": month,
                                "model": "hgb",
                                "target": target,
                                "feature_set": feat_name,
                                **m,
                                "n": test.height,
                            }
                        )

                preds = spread_preds
                y = test["spread_sign"].to_numpy()
                classes = preds["classes"]
                for energy_mwh in energy_variants:
                    threshold = tune_threshold(
                        train,
                        classes,
                        preds["hgb_proba_train"],
                        cfg=cfg,
                        settle=settle,
                        energy_mwh=energy_mwh,
                    )
                    hgb_thresh = proba_to_sign(preds["hgb_proba"], classes, threshold)
                    threshold_rows.append(
                        {
                            "regime": regime.key,
                            "lead_min": lead,
                            "period": period,
                            "month_key": month,
                            "energy_mwh": energy_mwh,
                            "threshold": threshold,
                        }
                    )
                    policies: dict[str, np.ndarray] = {
                        "persistence": preds["persistence"],
                        "heuristic": np.sign(test["last_calc_imb"].to_numpy()),
                        "logistic": preds["logistic"],
                        "hgb": preds["hgb"],
                        "hgb_thresh": hgb_thresh,
                        "oracle": y.copy(),
                    }
                    policy_daily: dict[str, pl.DataFrame] = {}
                    policy_eur: dict[str, float] = {}
                    for pname, pred in policies.items():
                        daily = _daily_profit(
                            test, pred, energy_mwh=energy_mwh, **bat_kw
                        )
                        policy_daily[pname] = daily
                        policy_eur[pname] = annualize_profit(daily, cfg.battery.power_mw)
                        battery_rows.append(
                            {
                                "regime": regime.key,
                                "lead_min": lead,
                                "period": period,
                                "month_key": month,
                                "policy": pname,
                                "energy_mwh": energy_mwh,
                                "eur_per_mw_year": policy_eur[pname],
                                "days": daily.height,
                            }
                        )
                    best_naive_name = max(
                        ("persistence", "heuristic"),
                        key=lambda n: policy_eur[n],
                    )
                    for model_key in ("hgb", "hgb_thresh"):
                        gap_daily = policy_daily[model_key].join(
                            policy_daily[best_naive_name],
                            on="day",
                            suffix="_naive",
                        )
                        ci = _bootstrap_mean(
                            (
                                gap_daily["profit_eur"] - gap_daily["profit_eur_naive"]
                            ).to_numpy()
                        )
                        gap_year = annualize_profit(
                            gap_daily.select(
                                pl.col("day"),
                                (
                                    pl.col("profit_eur") - pl.col("profit_eur_naive")
                                ).alias("profit_eur"),
                            ),
                            cfg.battery.power_mw,
                        )
                        verdict_rows.append(
                            {
                                "regime": regime.key,
                                "lead_min": lead,
                                "period": period,
                                "month_key": month,
                                "energy_mwh": energy_mwh,
                                "policy": model_key,
                                "best_naive": best_naive_name,
                                "model_eur_per_mw_year": policy_eur[model_key],
                                "naive_eur_per_mw_year": policy_eur[best_naive_name],
                                "gap_eur_per_mw_year": gap_year,
                                "bootstrap_low": ci.low,
                                "bootstrap_high": ci.high,
                            }
                        )

                if lead == 15 and period == "test" and regime.key in {
                    "full",
                    "calc_imbalance_era",
                }:
                    energy_mwh = cfg.battery.energy_mwh
                    threshold = tune_threshold(
                        train,
                        classes,
                        preds["hgb_proba_train"],
                        cfg=cfg,
                        settle=settle,
                        energy_mwh=energy_mwh,
                    )
                    pooled_test.append(test)
                    pooled_thresh_sign.append(
                        proba_to_sign(preds["hgb_proba"], classes, threshold)
                    )

            if lead == 15 and pooled_test:
                concat = pl.concat(pooled_test)
                signs = np.concatenate(pooled_thresh_sign)
                for fee_mult in cfg.sensitivity_fee_multipliers:
                    for deg in cfg.sensitivity_degradation_eur_per_mwh:
                        daily = _daily_profit(
                            concat,
                            signs,
                            cfg=cfg,
                            settle=settle,
                            energy_mwh=cfg.battery.energy_mwh,
                            fee_eur_per_mwh=settle.fee_eur_per_mwh * fee_mult,
                            degradation_eur_per_mwh=deg,
                        )
                        sensitivity_rows.append(
                            {
                                "regime": regime.key,
                                "lead_min": lead,
                                "policy": "hgb_thresh",
                                "fee_mult": fee_mult,
                                "degradation_eur_per_mwh": deg,
                                "eur_per_mw_year": annualize_profit(
                                    daily, cfg.battery.power_mw
                                ),
                                "days": daily.height,
                            }
                        )

    metrics = pl.DataFrame(metric_rows)
    battery = pl.DataFrame(battery_rows)
    verdicts = pl.DataFrame(verdict_rows)
    sensitivity = pl.DataFrame(sensitivity_rows)
    thresholds = pl.DataFrame(threshold_rows)
    return metrics, battery, render_report(
        metrics, battery, verdicts, sensitivity, thresholds, cfg
    )


def _weighted_agg(metrics: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    if metrics.is_empty():
        return metrics
    return metrics.group_by(keys).agg(
        pl.col("n").sum().alias("n"),
        (pl.col("accuracy") * pl.col("n")).sum().alias("_acc"),
        pl.col("log_loss").mean().alias("log_loss"),
        pl.col("base_rate").first().alias("base_rate"),
    ).with_columns((pl.col("_acc") / pl.col("n")).alias("accuracy")).drop("_acc")


def render_report(
    metrics: pl.DataFrame,
    battery: pl.DataFrame,
    verdicts: pl.DataFrame,
    sensitivity: pl.DataFrame,
    thresholds: pl.DataFrame,
    cfg: ImbalanceConfig,
) -> str:
    floor = cfg.criterion_min_gain_eur_per_mw_year
    lines = [
        "# Imbalance direction research (M8)",
        "",
        "Rolling monthly origin. Replay-only blend. Price impact ignored. V29 not modelled.",
        "",
        f"Criterion: model policy beats best naive by ≥ {floor:.0f} €/MW/year on test and "
        "hold-out; day-bootstrap 95 % interval of daily € gap > 0 on pooled test months.",
        "",
    ]
    regimes = (
        metrics["regime"].unique().to_list()
        if not metrics.is_empty()
        else [r.key for r in cfg.evaluation_regimes]
    )
    for regime_key in regimes:
        label = next(
            (r.label for r in cfg.evaluation_regimes if r.key == regime_key),
            regime_key,
        )
        lines.append(f"## Regime: {label} (`{regime_key}`)")
        lines.append("")
        full = (
            metrics.filter(
                (pl.col("regime") == regime_key) & (pl.col("feature_set") == "full")
            )
            if not metrics.is_empty()
            else metrics
        )
        for target in ("spread_sign", "direction"):
            sub = full.filter(pl.col("target") == target) if not full.is_empty() else full
            agg = _weighted_agg(sub, ["lead_min", "period", "model"])
            if agg.is_empty():
                continue
            title = "Spread sign" if target == "spread_sign" else "mFRR direction"
            lines.append(f"### {title} classification")
            lines.append("")
            lines.append("| lead | period | model | n | accuracy | log loss | base rate |")
            lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: |")
            for r in agg.sort("lead_min", "period", "model").iter_rows(named=True):
                ll = r["log_loss"]
                ll_s = f"{ll:.3f}" if ll == ll else "—"
                lines.append(
                    f"| {r['lead_min']} | {r['period']} | {r['model']} | {r['n']} | "
                    f"{r['accuracy']:.3f} | {ll_s} | {r['base_rate']:.3f} |"
                )
            lines.append("")

        reg_bat = (
            battery.filter(pl.col("regime") == regime_key)
            if not battery.is_empty()
            else battery
        )
        if not reg_bat.is_empty():
            bat = reg_bat.group_by(["lead_min", "period", "policy", "energy_mwh"]).agg(
                pl.col("eur_per_mw_year").mean().alias("eur_per_mw_year"),
                pl.col("days").sum().alias("days"),
            )
            lines.append("### Virtual battery €/MW/year (mean over scored months)")
            lines.append("")
            lines.append("| lead | period | MWh | policy | quarter-days | €/MW/year |")
            lines.append("| --- | --- | ---: | --- | ---: | ---: |")
            for r in bat.sort("lead_min", "period", "energy_mwh", "policy").iter_rows(named=True):
                lines.append(
                    f"| {r['lead_min']} | {r['period']} | {r['energy_mwh']} | {r['policy']} | "
                    f"{r['days']} | {r['eur_per_mw_year']:.0f} |"
                )
            lines.append("")

        reg_ver = (
            verdicts.filter(pl.col("regime") == regime_key) if not verdicts.is_empty() else verdicts
        )
        if not reg_ver.is_empty():
            pooled = reg_ver.group_by(["lead_min", "period", "energy_mwh", "policy"]).agg(
                pl.col("gap_eur_per_mw_year").mean().alias("mean_gap"),
                pl.col("bootstrap_low").mean().alias("bootstrap_low"),
                pl.col("bootstrap_high").mean().alias("bootstrap_high"),
                pl.col("best_naive").mode().first().alias("best_naive"),
            )
            lines.append("### Model vs best naive (gap €/MW/year)")
            lines.append("")
            lines.append(
                "| lead | period | MWh | policy | best naive | mean gap | boot low | "
                "boot high | verdict |"
            )
            lines.append("| --- | --- | ---: | --- | --- | ---: | ---: | ---: | --- |")
            for r in pooled.sort("lead_min", "period", "energy_mwh", "policy").iter_rows(
                named=True
            ):
                ok_test = r["period"] != "test" or (
                    r["bootstrap_low"] > 0 and r["mean_gap"] >= floor
                )
                ok_hold = r["period"] != "holdout" or r["mean_gap"] >= floor
                if r["period"] == "test":
                    verdict = "pass" if ok_test else "not distinguishable"
                else:
                    verdict = "pass" if ok_hold else "not distinguishable"
                lines.append(
                    f"| {r['lead_min']} | {r['period']} | {r['energy_mwh']} | {r['policy']} | "
                    f"{r['best_naive']} | {r['mean_gap']:.0f} | {r['bootstrap_low']:.0f} | "
                    f"{r['bootstrap_high']:.0f} | {verdict} |"
                )
            lines.append("")

        reg_thr = (
            thresholds.filter(pl.col("regime") == regime_key)
            if not thresholds.is_empty()
            else thresholds
        )
        if not reg_thr.is_empty():
            mean_thr = reg_thr.group_by(["lead_min", "period"]).agg(
                pl.col("threshold").mean().alias("threshold"),
            )
            lines.append("### Tuned HGB probability thresholds (train months, mean)")
            lines.append("")
            lines.append("| lead | period | mean threshold |")
            lines.append("| --- | --- | ---: |")
            for r in mean_thr.sort("lead_min", "period").iter_rows(named=True):
                lines.append(f"| {r['lead_min']} | {r['period']} | {r['threshold']:.2f} |")
            lines.append("")

        reg_sens = (
            sensitivity.filter(pl.col("regime") == regime_key)
            if not sensitivity.is_empty()
            else sensitivity
        )
        if not reg_sens.is_empty():
            lines.append("### Sensitivity (lead 15 min, pooled test, hgb_thresh policy)")
            lines.append("")
            lines.append("| fee × default | deg €/MWh | €/MW/year |")
            lines.append("| ---: | ---: | ---: |")
            for r in reg_sens.sort("fee_mult", "degradation_eur_per_mwh").iter_rows(
                named=True
            ):
                lines.append(
                    f"| {r['fee_mult']:.1f} | {r['degradation_eur_per_mwh']:.0f} | "
                    f"{r['eur_per_mw_year']:.0f} |"
                )
            lines.append("")

    lines.append(
        "_Negative €/MW/year means net cost. Oracle uses realised spread sign (upper bound)._"
    )
    return "\n".join(lines) + "\n"
