"""Tests for M0 showcase report (settlement spec: Report v0)."""

from __future__ import annotations

from datetime import timedelta

from conftest import CATALOG_YAML
from test_settle import load_day
from tuulivahti.config import SettleConfig
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.report.showcase import build_showcase, render_html

DAY = timedelta(days=1)
CONFIG = SettleConfig()


def test_report__showcase_fg_da_marks_regimes_and_top_days(tmp_path, make_frame) -> None:
    """Spec settlement: Report v0 regimes marked and five expensive days."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    cfg_dir.joinpath("catalog.yaml").write_text(CATALOG_YAML, encoding="utf-8")
    store = Store(tmp_path / "data", load_catalog(cfg_dir / "catalog.yaml"))
    load_day(store, make_frame, day=1, actual=1000, da_fc=800, p_da=50, p_imb=80)
    load_day(store, make_frame, day=2, actual=1000, da_fc=1200, p_da=50, p_imb=20)
    start = store.read("wind_actual_15m")["ts_start_utc"].min()
    end = start + 2 * DAY
    result = build_showcase(store, CONFIG, start=start, end=end)
    assert result.monthly.height >= 1
    assert result.top_days.height >= 1
    html = render_html(result)
    assert "12 June 2024" in html
    assert "4 March 2025" in html
    assert "Five most expensive days" in html
