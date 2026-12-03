"""Settlement of the nowcast variants (M6 tasks 5.1-5.2): hand-calculated check on four intervals.

Synthetic data only. The nowcast rows go through `series_rows` and the store exactly as the job
writes them. Spec: openspec/changes/m6-demo-prototype/specs/settlement/spec.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from conftest import T0
from tuulivahti.config import NowcastConfig, load_settle_config
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.engine.job import series_rows
from tuulivahti.settle import run_settlement

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 2, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data", load_catalog(ROOT / "config" / "catalog.yaml"))


def forecasts(replay: bool) -> pl.DataFrame:
    """Nowcast rows for four target intervals at leads 30 and 60 minutes."""
    rows = []
    for k in range(4):
        target = T0 + timedelta(minutes=15 * k)
        for lead, p50 in ((60, 850.0), (30, 790.0)):  # only the 60-minute row may be used
            rows.append(
                {
                    "issued_at_utc": target - timedelta(minutes=lead),
                    "target_start_utc": target,
                    "lead_min": lead,
                    "p50_mw": p50,
                    "bg_curve_mw": 900.0,
                    "persistence_mw": 700.0,
                    "replay": replay,
                }
            )
    return pl.DataFrame(rows).with_columns(pl.col("lead_min").cast(pl.Int32))


def load(store, make_frame, *, replay: bool = True) -> None:
    store.upsert(make_frame("wind_actual_15m", start=T0, n=4, value=800.0))
    store.upsert(make_frame("wind_fcst_fg_da", start=T0, n=4, value=1000.0, issued_at=LONG_AGO))
    store.upsert(make_frame("da_price_fi", start=T0, n=1, step_s=3600, value=50.0, unit="EUR/MWh"))
    store.upsert(make_frame("imbalance_price", start=T0, n=4, value=80.0, unit="EUR/MWh"))
    store.upsert(make_frame("wind_capacity_fcst_basis", start=T0, n=1, step_s=3600, value=5000.0))
    for frame in series_rows(forecasts(replay), NowcastConfig(), NOW).values():
        store.upsert(frame)


def test_settlement__nowcast_variant_matches_the_hand_calculation(store, make_frame):
    load(store, make_frame)
    cfg = load_settle_config(ROOT / "config" / "settle.yaml")
    result = run_settlement(
        store,
        cfg,
        start=T0,
        end=T0 + timedelta(hours=1),
        variants=["fg-da", "fg-da+tv-kf", "fg-da+bg-curve", "fg-da+persistence"],
    )
    cost = {row["variant"]: row["cost_eur"] for row in result.summary.iter_rows(named=True)}
    # fg-da: delta = (800 - 1000) * 0.25 = -50 MWh; C = -50 * (50 - 80) + 1.15 * 50 = 1 557.50
    assert cost["fg-da"] == pytest.approx(4 * 1557.5, abs=0.005)
    # tv-kf (P50 = 850 MW issued 60 min ahead): Q_id = (850 - 1000) * 0.25 = -37.5 MWh;
    # delta = -50 + 37.5 = -12.5; C = 12.5 * 30 + 1.15 * 12.5 + 5 * 37.5
    #   = 375 + 14.375 + 187.5 = 576.875
    assert cost["fg-da+tv-kf"] == pytest.approx(4 * 576.875, abs=0.005)
    # bg-curve (900 MW): Q_id = -25 MWh; delta = -25; C = 25 * 30 + 1.15 * 25 + 5 * 25 = 903.75
    assert cost["fg-da+bg-curve"] == pytest.approx(4 * 903.75, abs=0.005)
    # persistence (700 MW): Q_id = (700 - 1000) * 0.25 = -75 MWh; delta = -50 + 75 = 25;
    # C = 25 * (50 - 80) + 1.15 * 25 + 5 * 75 = -750 + 28.75 + 375 = -346.25
    assert cost["fg-da+persistence"] == pytest.approx(4 * -346.25, abs=0.005)


def test_settlement__replay_and_live_nowcast_rows_are_marked(store, make_frame):
    load(store, make_frame, replay=True)
    stored = store.read("nowcast_tvkf")
    assert stored["quality_flag"].unique().to_list() == ["replay"]
    assert set(stored["resolution_s"]) == {900} and set(stored["entity_id"]) == {"FI"}
    live = series_rows(forecasts(False), NowcastConfig(), NOW)["nowcast_tvkf"]
    assert live["quality_flag"].null_count() == live.height


def test_settlement__only_configured_store_leads_are_written():
    config = NowcastConfig(store_leads_min=[60])
    rows = series_rows(forecasts(True), config, NOW)["nowcast_tvkf"]
    assert rows.height == 4 and set(rows["value"]) == {850.0}


def test_settlement__require_corrections_excludes_intervals_without_a_correction(store, make_frame):
    # eight intervals of actuals and prices, nowcast rows for the first four only
    store.upsert(make_frame("wind_actual_15m", start=T0, n=8, value=800.0))
    store.upsert(make_frame("wind_fcst_fg_da", start=T0, n=8, value=1000.0, issued_at=LONG_AGO))
    store.upsert(make_frame("da_price_fi", start=T0, n=2, step_s=3600, value=50.0, unit="EUR/MWh"))
    store.upsert(make_frame("imbalance_price", start=T0, n=8, value=80.0, unit="EUR/MWh"))
    store.upsert(make_frame("wind_capacity_fcst_basis", start=T0, n=2, step_s=3600, value=5000.0))
    for frame in series_rows(forecasts(True), NowcastConfig(), NOW).values():
        store.upsert(frame)
    cfg = load_settle_config(ROOT / "config" / "settle.yaml")
    window = {"start": T0, "end": T0 + timedelta(hours=2), "variants": ["fg-da", "fg-da+tv-kf"]}

    default = run_settlement(store, cfg, **window)
    assert default.excluded == {}
    assert default.summary["intervals"].to_list() == [8, 8, 8]  # two variants and perfect
    cost = {row["variant"]: row["cost_eur"] for row in default.summary.iter_rows(named=True)}
    # without a correction the last four intervals trade nothing: they cost the same as FG-DA
    assert cost["fg-da+tv-kf"] == pytest.approx(4 * 576.875 + 4 * 1557.5, abs=0.01)

    strict = run_settlement(store, cfg, **window, require_corrections=True)
    assert strict.excluded == {"missing_correction": 4}
    assert strict.summary["intervals"].to_list() == [4, 4, 4]
    cost = {row["variant"]: row["cost_eur"] for row in strict.summary.iter_rows(named=True)}
    assert cost["fg-da+tv-kf"] == pytest.approx(4 * 576.875, abs=0.01)
    assert cost["fg-da"] == pytest.approx(4 * 1557.5, abs=0.01)


def test_settlement__horizon_blend_variant_matches_the_hand_calculation(store, make_frame):
    """M7 task 2.2: `fg-da+tv-blend` uses the combination issued 60 minutes ahead, as TV-KF does."""
    from tuulivahti.engine.blend_job import series_frame

    load(store, make_frame)
    blend_rows = pl.DataFrame(
        [
            {
                "issued_at_utc": row["issued_at_utc"],
                "target_start_utc": row["target_start_utc"],
                "lead_min": row["lead_min"],
                "blend_mw": 850.0 if row["lead_min"] == 60 else 790.0,
                "replay": True,
            }
            for row in forecasts(True).iter_rows(named=True)
        ]
    )
    store.upsert(series_frame(blend_rows, NOW))
    cfg = load_settle_config(ROOT / "config" / "settle.yaml")
    result = run_settlement(
        store, cfg, start=T0, end=T0 + timedelta(hours=1), variants=["fg-da", "fg-da+tv-blend"]
    )
    cost = {row["variant"]: row["cost_eur"] for row in result.summary.iter_rows(named=True)}
    # the same as the TV-KF variant with P50 = 850 MW issued 60 minutes ahead (see above)
    assert cost["fg-da+tv-blend"] == pytest.approx(4 * 576.875, abs=0.005)
