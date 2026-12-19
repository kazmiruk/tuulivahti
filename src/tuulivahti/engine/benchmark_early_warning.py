"""M5 early-warning slice: Fingrid-only vs nowcast-augmented classifiers (replay).

Purpose: compare ROC AUC and Brier for spread-sign and mFRR direction at 15–120 min leads.
Inputs: store, blend/nowcast parquet, `ImbalanceConfig`.
Outputs: metric rows for the Fingrid benchmark report.
Explained in: docs/benchmark.md and openspec/changes/m5-fingrid-benchmark/specs/.
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import polars as pl
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.preprocessing import StandardScaler

from tuulivahti.config import BenchmarkConfig, ImbalanceConfig
from tuulivahti.data.store import Store
from tuulivahti.engine.fingrid_benchmark import build_evaluation_rows
from tuulivahti.engine.imbalance_direction import (
    FEATURES_WIND,
    _read_blend_forecasts,
    build_issue_table,
    split_periods,
)

log = logging.getLogger(__name__)

FEATURES_NOWCAST = FEATURES_WIND + ["tvkf_minus_fg_da"]
RECALL_TARGET = 0.70
SEED = 11
BOOTSTRAP_DRAWS = 200


def _attach_nowcast(
    issues: pl.DataFrame,
    store: Store,
    data_dir: Path,
    bench_cfg: BenchmarkConfig,
    lead_min: int,
) -> pl.DataFrame:
    eval_rows = build_evaluation_rows(
        store, data_dir, bench_cfg, lead_min, replay_only=True, nowcast_replay_only=True
    )
    if eval_rows.is_empty():
        return issues.with_columns(pl.lit(0.0).alias("tvkf_minus_fg_da"))
    nc = eval_rows.select(
        pl.col("target_start_utc"),
        (pl.col("tvkf_mw") - pl.col("fg_rt_mw")).alias("tvkf_minus_fg_da"),
    )
    return issues.join(nc, on="target_start_utc", how="left").with_columns(
        pl.col("tvkf_minus_fg_da").fill_null(0.0)
    )


def _precision_at_recall(y_true: np.ndarray, proba: np.ndarray, recall: float) -> float:
    if y_true.size == 0 or proba.size == 0:
        return 0.0
    order = np.argsort(-proba)
    y_sorted = y_true[order]
    positives = max(1, int(y_true.sum()))
    k = max(1, int(np.ceil(recall * positives)))
    top = y_sorted[:k]
    return float(top.mean()) if top.size else 0.0


def _bootstrap_auc(y_true: np.ndarray, proba: np.ndarray, draws: int) -> tuple[float, float]:
    rng = np.random.default_rng(SEED)
    n = y_true.size
    if n < 10 or len(np.unique(y_true)) < 2:
        auc = float(roc_auc_score(y_true, proba))
        return auc, auc
    scores: list[float] = []
    for _ in range(draws):
        idx = rng.integers(0, n, n)
        if len(np.unique(y_true[idx])) < 2:
            continue
        scores.append(float(roc_auc_score(y_true[idx], proba[idx])))
    if not scores:
        auc = float(roc_auc_score(y_true, proba))
        return auc, auc
    return float(np.percentile(scores, 2.5)), float(np.percentile(scores, 97.5))


def _fit_binary(
    train: pl.DataFrame,
    test: pl.DataFrame,
    features: list[str],
    target_col: str,
) -> dict | None:
    y_train = (train[target_col] > 0).to_numpy().astype(int)
    y_test = (test[target_col] > 0).to_numpy().astype(int)
    if y_train.sum() < 5 or y_test.sum() < 2:
        return None
    x_train = train.select(features).fill_null(0).to_numpy()
    x_test = test.select(features).fill_null(0).to_numpy()
    scaler = StandardScaler()
    model = LogisticRegression(max_iter=500, class_weight="balanced")
    model.fit(scaler.fit_transform(x_train), y_train)
    proba = model.predict_proba(scaler.transform(x_test))[:, 1]
    auc = float(roc_auc_score(y_test, proba))
    auc_lo, auc_hi = _bootstrap_auc(y_test, proba, BOOTSTRAP_DRAWS)
    return {
        "n_train": train.height,
        "n_test": test.height,
        "auc": auc,
        "auc_ci_low": auc_lo,
        "auc_ci_high": auc_hi,
        "brier": float(brier_score_loss(y_test, proba)),
        "precision_at_recall": _precision_at_recall(y_test, proba, RECALL_TARGET),
    }


def early_warning_rows(
    store: Store,
    data_dir: Path,
    bench_cfg: BenchmarkConfig,
    imb_cfg: ImbalanceConfig,
    *,
    leads_min: tuple[int, ...] = (15, 60, 120),
) -> list[dict]:
    blend_dir = _read_blend_forecasts(None, data_dir)
    rows: list[dict] = []
    for lead in leads_min:
        issues = build_issue_table(store, blend_dir, imb_cfg, lead)
        if issues.height < 100:
            log.warning("early warning lead %s: too few rows (%s)", lead, issues.height)
            continue
        issues = _attach_nowcast(issues, store, data_dir, bench_cfg, lead)
        months = issues["month_key"].unique().to_list()
        train_months, holdout_months = split_periods(months, imb_cfg.holdout_months)
        if not train_months or not holdout_months:
            train = issues
            test = issues
        else:
            train = issues.filter(pl.col("month_key").is_in(train_months))
            test = issues.filter(pl.col("month_key").is_in(holdout_months))
        for target, label in (("spread_sign", "price_spike"), ("direction", "imbalance_direction")):
            for model_name, feats in (
                ("fingrid-only", FEATURES_WIND),
                ("fingrid+nowcast", FEATURES_NOWCAST),
            ):
                stats = _fit_binary(train, test, feats, target)
                if stats is None:
                    continue
                rows.append(
                    {
                        "lead_min": lead,
                        "target": label,
                        "model": model_name,
                        **stats,
                    }
                )
    return rows
