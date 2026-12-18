"""Tests for the eSett Open Data plugin (M1 task 3.1), with recorded JSON fixtures."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from tuulivahti.config import EsettConfig, load_esett_config
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.sources.esett import (
    API_BASE,
    EsettClient,
    EsettPlugin,
    apply_esett_versions,
    esett_limiter,
    expand_fee_steps,
    parse_imbalance_rows,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CATALOG = Path(__file__).resolve().parent.parent / "config" / "catalog.yaml"
MBA = "10YFI_1________U"


def test_esett__imbalance_parse_and_fetch():
    payload = json.loads((FIXTURES / "esett_imbalance_day.json").read_text())
    entry = load_catalog(CATALOG).get("esett_imbalance_mwh")
    ingested = datetime(2024, 12, 2, 12, 0, tzinfo=UTC)
    rows = parse_imbalance_rows(
        payload, entry=entry, field="imbalance", entity_id="FI", ingested_at=ingested
    )
    assert len(rows) == 2
    assert rows[0]["value"] == pytest.approx(53.382002)
    assert rows[0]["resolution_s"] == 900


@respx.mock
def test_esett__fetch_imbalance_integration(tmp_path):
    start = datetime(2024, 12, 1, tzinfo=UTC)
    end = datetime(2024, 12, 2, tzinfo=UTC)
    imbalance_json = json.loads((FIXTURES / "esett_imbalance_day.json").read_text())
    respx.get(f"{API_BASE}/EXP13/ImbalancePowerVolume").mock(
        return_value=httpx.Response(200, json=imbalance_json)
    )
    cfg = EsettConfig()
    client = EsettClient(cfg, esett_limiter(tmp_path))

    def clock() -> datetime:
        return datetime(2024, 12, 2, tzinfo=UTC)

    plugin = EsettPlugin(load_catalog(CATALOG), client, clock=clock)
    frame = plugin.fetch("esett_imbalance_mwh", start, end)
    assert frame.height == 2
    assert frame["issued_at_utc"].null_count() == 2


def test_esett__apply_versions_preliminary_then_final(tmp_path):
    catalog = load_catalog(CATALOG)
    store = Store(tmp_path / "data", catalog)
    entry = catalog.get("esett_imbalance_mwh")
    ingested = datetime(2024, 12, 2, 12, 0, tzinfo=UTC)
    payload = json.loads((FIXTURES / "esett_imbalance_day.json").read_text())
    raw = parse_imbalance_rows(
        payload[:1], entry=entry, field="imbalance", entity_id="FI", ingested_at=ingested
    )
    import polars as pl

    from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame

    v1 = apply_esett_versions(
        store, normalize_frame(pl.DataFrame(raw, schema=SERIES_SCHEMA)), ingested
    )
    store.upsert(v1)
    assert store.row_count("esett_imbalance_mwh") == 1
    assert store.read("esett_imbalance_mwh")["quality_flag"][0] == "preliminary"

    revised = dict(raw[0])
    revised["value"] = 99.0
    v2 = apply_esett_versions(
        store,
        normalize_frame(pl.DataFrame([revised], schema=SERIES_SCHEMA)),
        datetime(2024, 12, 3, 12, 0, tzinfo=UTC),
    )
    store.upsert(v2)
    assert store.row_count("esett_imbalance_mwh") == 2
    flags = set(store.read("esett_imbalance_mwh")["quality_flag"].to_list())
    assert flags == {"preliminary", "final"}


def test_esett__fee_expansion():
    entry = load_catalog(CATALOG).get("esett_fee_imbalance")
    periods = json.loads((FIXTURES / "esett_fee_history.json").read_text())
    start = datetime(2024, 12, 1, 0, 0, tzinfo=UTC)
    end = datetime(2024, 12, 1, 1, 0, tzinfo=UTC)
    rows = expand_fee_steps(
        periods, entry=entry, entity_id="FI", start=start, end=end, ingested_at=start
    )
    assert len(rows) == 4
    assert all(r["value"] == 1.15 for r in rows)


def test_esett__config_loads():
    cfg_path = Path(__file__).resolve().parent.parent / "config" / "esett.yaml"
    cfg = load_esett_config(cfg_path)
    assert cfg.mba == MBA


def test_esett__backfill_chunk_under_api_cap():
    """EXP13/EXP16 responses cap near 20k rows; catalogue uses 31-day windows."""
    from datetime import UTC, datetime, timedelta

    from tuulivahti.sources.base import chunk_windows

    entry = load_catalog(CATALOG).get("esett_imbalance_mwh")
    assert entry.backfill_chunk_days == 31
    start = datetime(2024, 1, 1, tzinfo=UTC)
    windows = list(chunk_windows(entry, start, start + timedelta(days=90)))
    assert all((end - s).days <= 31 for s, end in windows)
    assert sum(1 for _ in windows) >= 3
