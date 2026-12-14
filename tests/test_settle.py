"""Tests for settlement (spec: openspec/changes/m0-markets-core/specs/settlement/spec.md).

Synthetic fixtures only. The three sample days are calculated by hand in the comments; the
tests assert the results to the cent.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from typer.testing import CliRunner

from conftest import CATALOG_YAML, T0, utc
from tuulivahti.cli import app
from tuulivahti.config import SettleConfig, load_settle_config
from tuulivahti.data.asof import day_ahead_noon_utc
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.settle import (
    PERFECT,
    Portfolio,
    SettleError,
    parse_portfolio,
    render_summary,
    run_settlement,
    settle_intervals,
    to_quarter_hours,
)

DAY = timedelta(days=1)
CONFIG = SettleConfig()
LONG_AGO = utc(2026, 11, 1)


def put(
    store, make_frame, key, *, start, n, value, step_s=900, issued_at=None, shift=None, unit="MW"
):
    """Store `n` intervals of `key`; `shift` makes every row's issue time `start - shift`."""
    frame = make_frame(
        key, start=start, n=n, step_s=step_s, value=value, issued_at=issued_at, unit=unit
    )
    if shift is not None:
        frame = frame.with_columns((pl.col("ts_start_utc") - shift).alias("issued_at_utc"))
    store.upsert(frame)


def load_day(
    store,
    make_frame,
    day: int,
    *,
    actual,
    da_fc,
    p_da,
    p_imb,
    imb_n=96,
    rt=None,
    rt_late=None,
):
    start = T0 + (day - 1) * DAY
    put(store, make_frame, "wind_actual_15m", start=start, n=96, value=actual)
    put(store, make_frame, "wind_fcst_fg_da", start=start, n=96, value=da_fc, issued_at=LONG_AGO)
    put(
        store, make_frame, "da_price_fi", start=start, n=24, step_s=3600, value=p_da, unit="EUR/MWh"
    )
    put(store, make_frame, "imbalance_price", start=start, n=imb_n, value=p_imb)
    put(store, make_frame, "wind_capacity_fcst_basis", start=start, n=24, step_s=3600, value=5000)
    if rt is not None:
        put(
            store,
            make_frame,
            "wind_fcst_fg_rt",
            start=start,
            n=96,
            value=rt,
            shift=timedelta(minutes=90),
        )
    if rt_late is not None:
        put(
            store,
            make_frame,
            "wind_fcst_fg_rt",
            start=start,
            n=96,
            value=rt_late,
            shift=timedelta(minutes=30),
        )


@pytest.fixture
def three_days(store, make_frame):
    # Day 1: actual 800 MW, day-ahead 1000 MW, P_da 50, P_imb 80, no corrections.
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=50, p_imb=80)
    # Day 2: as day 1 but P_da 40, P_imb 100; correction to 850 MW issued 90 min before delivery,
    # and a later "correction" to 700 MW issued 30 min before delivery (must be ignored).
    load_day(store, make_frame, 2, actual=800, da_fc=1000, p_da=40, p_imb=100, rt=850, rt_late=700)
    # Day 3: actual 1100 MW, day-ahead 1000 MW, P_da 60, P_imb 20; the imbalance price is missing
    # for the last 4 intervals.
    load_day(store, make_frame, 3, actual=1100, da_fc=1000, p_da=60, p_imb=20, imb_n=92)
    return store


def settle(store, **kwargs):
    defaults = {
        "start": T0,
        "end": T0 + 3 * DAY,
        "variants": ["fg-da", "fg-da+fg-rt"],
    }
    return run_settlement(store, CONFIG, **{**defaults, **kwargs})


def cost(result, variant):
    return result.summary.filter(pl.col("variant") == variant)["cost_eur"][0]


def test_settlement__imbalance_cost_calculation__hand_calculated_days(three_days):
    result = settle(three_days)

    # Day 1, per interval: delta = (800 - 1000) * 0.25 = -50 MWh
    #   C = -50 * (50 - 80) + 1.15 * 50 = 1500 + 57.5 = 1557.5   -> 96 intervals: 149 520.00
    # Day 2, fg-da only: delta = -50 MWh; C = -50 * (40 - 100) + 57.5 = 3057.5 -> 293 520.00
    # Day 2, with correction: Q_id = (850 - 1000) * 0.25 = -37.5 MWh; delta = 200 - 250 + 37.5
    #   = -12.5 MWh; C = -12.5 * (40 - 100) + 1.15 * 12.5 + 5 * 37.5 = 750 + 14.375 + 187.5
    #   = 951.875 -> 91 380.00
    # Day 3, 92 priced intervals: delta = +25 MWh; C = 25 * (60 - 20) + 1.15 * 25 = 1028.75
    #   -> 94 645.00
    assert cost(result, "fg-da") == pytest.approx(149_520.00 + 293_520.00 + 94_645.00, abs=0.005)
    assert cost(result, "fg-da+fg-rt") == pytest.approx(
        149_520.00 + 91_380.00 + 94_645.00, abs=0.005
    )
    assert cost(result, "fg-da") == pytest.approx(537_685.00, abs=0.005)
    assert cost(result, "fg-da+fg-rt") == pytest.approx(335_545.00, abs=0.005)
    assert cost(result, PERFECT) == pytest.approx(0.0, abs=1e-9)


def test_settlement__variant_comparison__same_intervals_and_columns(three_days):
    result = settle(three_days)
    summary = result.summary
    assert summary["variant"].to_list() == ["fg-da", "fg-da+fg-rt", PERFECT]
    assert summary["intervals"].to_list() == [284, 284, 284]  # 3 * 96 - 4 excluded
    by = {row["variant"]: row for row in summary.iter_rows(named=True)}
    # volume: day 1 and 2 (fg-da) 50 MWh * 96, day 3 25 MWh * 92
    assert by["fg-da"]["imbalance_mwh"] == pytest.approx(50 * 192 + 25 * 92)
    # corrected variant: day 2 volume is 12.5 MWh * 96
    assert by["fg-da+fg-rt"]["imbalance_mwh"] == pytest.approx(50 * 96 + 12.5 * 96 + 25 * 92)
    assert by[PERFECT]["imbalance_mwh"] == pytest.approx(0.0)
    produced = (800 * 192 + 1100 * 92) * 0.25
    assert by["fg-da"]["produced_mwh"] == pytest.approx(produced)
    assert by["fg-da"]["cost_per_produced_mwh"] == pytest.approx(537_685.00 / produced)
    # share of the saving against the first variant: (537 685 - 335 545) / 537 685
    assert by["fg-da"]["share_of_saving_pct"] == pytest.approx(0.0)
    assert by["fg-da+fg-rt"]["share_of_saving_pct"] == pytest.approx(202_140 / 537_685 * 100)
    assert by[PERFECT]["share_of_saving_pct"] == pytest.approx(100.0)
    # cost per MW per year: national fleet of 5000 MW, 284 intervals = 71 h
    assert by["fg-da"]["cost_per_mw_year"] == pytest.approx(537_685.00 / 5000 * 8766 / 71)


def test_settlement__missing_prices__excluded_for_every_variant_and_counted(three_days):
    result = settle(three_days)
    assert result.excluded == {"missing_imbalance_price": 4}
    assert result.excluded_total == 4
    assert result.intervals_total == 288
    assert "excluded for all variants: 4" in render_summary(result)
    intervals = result.intervals
    counts = intervals.group_by("variant").agg(pl.len().alias("n"))
    assert counts["n"].to_list() == [284] * 3
    gap_start = T0 + 2 * DAY + timedelta(minutes=15 * 92)
    assert intervals.filter(pl.col("ts_start_utc") >= gap_start).is_empty()


def test_settlement__missing_da_price_counted_first(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=50, p_imb=80)
    store.drop_key("da_price_fi")
    put(store, make_frame, "da_price_fi", start=T0, n=12, step_s=3600, value=50)
    result = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da"])
    assert result.excluded == {"missing_da_price": 48}
    assert result.summary["intervals"][0] == 48


def test_settlement__intraday_adjustments__late_correction_ignored(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=40, p_imb=100)
    # only a correction issued 30 minutes before delivery exists; lead time is 60 minutes
    put(
        store,
        make_frame,
        "wind_fcst_fg_rt",
        start=T0,
        n=96,
        value=850,
        shift=timedelta(minutes=30),
    )
    result = run_settlement(
        store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da", "fg-da+fg-rt"]
    )
    assert cost(result, "fg-da+fg-rt") == pytest.approx(cost(result, "fg-da"))
    # with a 20-minute lead time the same correction is valid and changes the result
    relaxed = run_settlement(
        store,
        CONFIG,
        start=T0,
        end=T0 + DAY,
        variants=["fg-da", "fg-da+fg-rt"],
        lead_minutes=20,
    )
    assert cost(relaxed, "fg-da+fg-rt") == pytest.approx(951.875 * 96, abs=0.005)


def test_settlement__intraday_adjustments__issued_exactly_at_lead_time_is_used(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=40, p_imb=100)
    put(
        store, make_frame, "wind_fcst_fg_rt", start=T0, n=96, value=850, shift=timedelta(minutes=60)
    )
    result = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da+fg-rt"])
    assert cost(result, "fg-da+fg-rt") == pytest.approx(951.875 * 96, abs=0.005)


def test_settlement__intraday_adjustments__newest_eligible_issue_wins(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=40, p_imb=100)
    put(store, make_frame, "wind_fcst_fg_rt", start=T0, n=96, value=950, shift=timedelta(hours=5))
    put(store, make_frame, "wind_fcst_fg_rt", start=T0, n=96, value=850, shift=timedelta(hours=2))
    put(
        store, make_frame, "wind_fcst_fg_rt", start=T0, n=96, value=700, shift=timedelta(minutes=10)
    )
    result = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da+fg-rt"])
    assert cost(result, "fg-da+fg-rt") == pytest.approx(951.875 * 96, abs=0.005)


def test_settlement__intraday_adjustments__spread_sensitivity(three_days):
    # day 2 corrected cost per interval: 764.375 at spread 0, 951.875 at 5, 1139.375 at 10
    for spread, per_interval in ((0, 764.375), (5, 951.875), (10, 1139.375)):
        result = settle(three_days, spread=float(spread))
        assert result.spread_eur_per_mwh == spread
        assert cost(result, "fg-da+fg-rt") == pytest.approx(
            149_520.00 + per_interval * 96 + 94_645.00, abs=0.005
        )


def test_settlement__portfolio_definition__virtual_park(three_days):
    national = settle(three_days)
    park = settle(three_days, portfolio=parse_portfolio("park:100"))
    # constant capacity 5000 MW: positions scale by 100 / 5000 = 0.02, so does the cost
    assert park.portfolio == "park:100"
    assert cost(park, "fg-da") == pytest.approx(cost(national, "fg-da") * 0.02, abs=0.005)
    assert cost(park, "fg-da") == pytest.approx(537_685.00 * 0.02, abs=0.005)
    # cost per MW and year is independent of the park size when the capacity is constant
    assert park.summary["cost_per_mw_year"][0] == pytest.approx(
        national.summary["cost_per_mw_year"][0]
    )


def test_settlement__portfolio_definition__park_needs_capacity(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=50, p_imb=80)
    store.drop_key("wind_capacity_fcst_basis")
    result = run_settlement(
        store,
        CONFIG,
        start=T0,
        end=T0 + DAY,
        variants=["fg-da"],
        portfolio=Portfolio(park_mw=100),
    )
    assert result.excluded == {"missing_capacity": 96}
    national = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da"])
    assert national.excluded == {}
    assert national.summary["cost_per_mw_year"][0] is None


def test_settlement__day_ahead_forecast_issued_after_the_gate_is_not_used(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=50, p_imb=80)
    store.drop_key("wind_fcst_fg_da")
    # published after 12:00 Helsinki on D-1 for the first 8 intervals of the delivery day
    gate = day_ahead_noon_utc(datetime(2026, 12, 1, tzinfo=UTC).date())
    put(
        store,
        make_frame,
        "wind_fcst_fg_da",
        start=T0,
        n=8,
        value=1000,
        issued_at=gate + timedelta(minutes=1),
    )
    put(
        store,
        make_frame,
        "wind_fcst_fg_da",
        start=T0 + timedelta(hours=2),
        n=88,
        value=1000,
        issued_at=LONG_AGO,
    )
    result = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da"])
    assert result.excluded == {"missing_day_ahead_forecast": 8}


def test_settlement__vectorised_gate_matches_asof_rule_in_winter_and_summer(store, make_frame):
    from tuulivahti.settle import _forecast

    for start in (utc(2026, 1, 15), utc(2026, 7, 15), utc(2026, 3, 29), utc(2026, 10, 25)):
        local_day = (start + timedelta(hours=3)).date()
        gate = day_ahead_noon_utc(local_day)
        put(store, make_frame, "wind_fcst_fg_da", start=start, n=1, value=1.0, issued_at=gate)
        late = start + timedelta(minutes=15)
        put(
            store,
            make_frame,
            "wind_fcst_fg_da",
            start=late,
            n=1,
            value=2.0,
            issued_at=gate + timedelta(seconds=1),
        )
        got = _forecast(store, "wind_fcst_fg_da", start, start + timedelta(minutes=30), lead=None)
        assert got["ts_start_utc"].to_list() == [start]


def test_settlement__perfect_forecast_reference__zero_cost_same_intervals(three_days):
    result = settle(three_days, variants=["fg-da"])
    perfect = result.intervals.filter(pl.col("variant") == PERFECT)
    assert perfect.height == result.intervals.filter(pl.col("variant") == "fg-da").height
    assert perfect["delta_mwh"].abs().max() == pytest.approx(0.0)
    assert perfect["cost_eur"].abs().max() == pytest.approx(0.0)


def test_settlement__worked_example_from_the_explainer():
    frame = pl.DataFrame(
        {
            "q_actual_mwh": [225.0, 225.0],
            "q_da_mwh": [250.0, 250.0],
            "q_id_mwh": [0.0, 0.0],
            "p_da": [60.0, 60.0],
            "p_imb": [150.0, 20.0],
        }
    )
    out = settle_intervals(frame, fee=0.0, spread=0.0)
    assert out["cost_eur"].to_list() == pytest.approx([2250.0, -1000.0])
    with_fee = settle_intervals(frame, fee=1.15, spread=0.0)
    assert with_fee["cost_eur"][0] == pytest.approx(2250.0 + 28.75)


def test_settlement__cost_equals_revenue_shortfall_against_perfect_forecast():
    # revenue = Q_da*P_da + Q_id*(P_da -/+ spread) + delta*P_imb; perfect = Q_actual*P_da
    frame = pl.DataFrame(
        {
            "q_actual_mwh": [200.0, 150.0],
            "q_da_mwh": [250.0, 100.0],
            "q_id_mwh": [-37.5, 30.0],
            "p_da": [40.0, 55.0],
            "p_imb": [100.0, 30.0],
        }
    )
    spread = 5.0
    out = settle_intervals(frame, fee=0.0, spread=spread)
    for row in out.iter_rows(named=True):
        sold_id = row["q_id_mwh"] * row["p_da"] - spread * abs(row["q_id_mwh"])
        revenue = row["q_da_mwh"] * row["p_da"] + sold_id + row["delta_mwh"] * row["p_imb"]
        perfect = row["q_actual_mwh"] * row["p_da"]
        assert perfect - revenue == pytest.approx(row["cost_eur"])


def test_settlement__to_quarter_hours__hourly_repeats_and_fine_data_average(make_frame):
    hourly = make_frame(
        "da_price_fi", n=2, step_s=3600, value=lambda i: 10.0 * (i + 1), unit="EUR/MWh"
    )
    quarters = to_quarter_hours(hourly)
    assert quarters["value"].to_list() == [10.0] * 4 + [20.0] * 4
    assert quarters["ts_start_utc"][1] - quarters["ts_start_utc"][0] == timedelta(minutes=15)
    # five 3-minute rows: one complete quarter hour (averaged), one incomplete (dropped)
    fine = make_frame("wind_actual_15m", n=7, step_s=180, value=lambda i: float(i))
    fine = fine.with_columns(pl.lit(180).cast(pl.Int64).alias("resolution_s"))
    out = to_quarter_hours(fine)
    assert out["value"].to_list() == [2.0]


def test_settlement__portfolio_parsing():
    assert parse_portfolio("national") == Portfolio()
    assert parse_portfolio("park:100") == Portfolio(park_mw=100.0)
    assert parse_portfolio(" Park:12.5 ").label == "park:12.5"
    for bad in ("park", "park:0", "park:-3", "fleet", "park:10MW"):
        with pytest.raises(SettleError):
            parse_portfolio(bad)


def test_settlement__rejects_bad_requests(three_days):
    with pytest.raises(SettleError, match="unknown variant"):
        settle(three_days, variants=["nope"])
    with pytest.raises(SettleError, match="at least one"):
        settle(three_days, variants=[])
    with pytest.raises(SettleError, match="after start"):
        settle(three_days, end=T0)
    with pytest.raises(SettleError, match="timezone-aware"):
        settle(three_days, start=datetime(2026, 12, 1))


def test_settlement__empty_period_gives_empty_summary(store):
    result = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da"])
    assert result.summary["intervals"].to_list() == [0, 0]
    assert result.excluded == {"missing_da_price": 96}


def test_settlement__config_defaults_and_file(tmp_path):
    cfg = SettleConfig()
    assert (cfg.fee_eur_per_mwh, cfg.spread_eur_per_mwh, cfg.lead_time_minutes) == (1.15, 5.0, 60)
    from pathlib import Path

    shipped = load_settle_config(Path(__file__).resolve().parent.parent / "config" / "settle.yaml")
    assert shipped == cfg
    assert load_settle_config(tmp_path / "missing.yaml") == cfg


def test_settlement__inputs_without_stored_data_are_named(store, make_frame):
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=50, p_imb=80)
    store.drop_key("da_price_fi")
    result = run_settlement(store, CONFIG, start=T0, end=T0 + DAY, variants=["fg-da"])
    assert result.empty_inputs == ["da_price_fi"]
    assert "no data stored for: da_price_fi" in render_summary(result)


def project_with_days(tmp_path, make_frame):
    """A `vahti init` project whose catalogue and store hold the three synthetic days."""
    runner = CliRunner()
    assert runner.invoke(app, ["init", "--path", str(tmp_path)]).exit_code == 0
    (tmp_path / "config" / "catalog.yaml").write_text(CATALOG_YAML)
    store = Store(tmp_path / "data", load_catalog(tmp_path / "config" / "catalog.yaml"))
    load_day(store, make_frame, 1, actual=800, da_fc=1000, p_da=50, p_imb=80)
    load_day(store, make_frame, 2, actual=800, da_fc=1000, p_da=40, p_imb=100, rt=850, rt_late=700)
    return runner, app


def test_settlement__cli_prints_variant_table_and_writes_csv(tmp_path, make_frame, monkeypatch):
    monkeypatch.delenv("VAHTI_DATA_DIR", raising=False)
    runner, app = project_with_days(tmp_path, make_frame)
    csv = tmp_path / "out" / "summary.csv"
    result = runner.invoke(
        app,
        [
            "settle", "--path", str(tmp_path), "--from", "2026-12-01", "--to", "2026-12-03",
            "--variants", "fg-da,fg-da+fg-rt", "--spread", "5", "--output", str(csv),
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    # day 1 + day 2 hand-calculated: 149 520.00 + 293 520.00 and 149 520.00 + 91 380.00
    assert "443,040.00" in result.output and "240,900.00" in result.output
    assert "excluded for all variants: 0" in result.output
    table = pl.read_csv(csv)
    assert table["variant"].to_list() == ["fg-da", "fg-da+fg-rt", PERFECT]
    assert table["cost_eur"].to_list() == pytest.approx([443_040.0, 240_900.0, 0.0])


def test_settlement__cli_rejects_bad_input_with_exit_code_2(tmp_path, make_frame, monkeypatch):
    monkeypatch.delenv("VAHTI_DATA_DIR", raising=False)
    runner, app = project_with_days(tmp_path, make_frame)
    base = ["settle", "--path", str(tmp_path), "--from", "2026-12-01", "--to", "2026-12-02"]
    for extra, message in (
        (["--variants", "nope"], "unknown variant"),
        (["--portfolio", "park:abc"], "portfolio must be"),
    ):
        result = runner.invoke(app, [*base, *extra])
        assert result.exit_code == 2 and message in result.output
    bad_date = runner.invoke(app, ["settle", "--path", str(tmp_path), "--from", "x", "--to", "y"])
    assert bad_date.exit_code == 2 and "dates must look like" in bad_date.output
