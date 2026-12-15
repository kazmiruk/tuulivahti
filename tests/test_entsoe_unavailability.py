"""ENTSO-E unavailability ingestion (M1 task 3.3), synthetic fixture only."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.events import EventStore
from tuulivahti.sources.entsoe import (
    API_BASE,
    EntsoeClient,
    EntsoePlugin,
    entsoe_limiter,
    parse_unavailability_document,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "entsoe_unavailability_a80.xml"
CATALOG = Path(__file__).resolve().parent.parent / "config" / "catalog.yaml"
NOW = datetime(2025, 11, 15, 12, 0, tzinfo=UTC)


def test_entsoe_unavailability__parse_fixture():
    entry = load_catalog(CATALOG).get("entsoe_unavail_a80")
    frame = parse_unavailability_document(FIXTURE.read_bytes(), entry, ingested_at=NOW)
    assert frame.height == 1
    row = frame.row(0, named=True)
    assert row["message_id"] == "test-message-001"
    assert row["document_version"] == 2
    assert row["entity_id"] == "44W-T-YV-TEST001"
    assert row["psr_type"] == "B19"
    assert row["value"] == pytest.approx(40.0)


def test_entsoe_unavailability__version_rows_kept(tmp_path):
    catalog = load_catalog(CATALOG)
    store = EventStore(tmp_path / "data", catalog)
    entry = catalog.get("entsoe_unavail_a80")
    v1 = parse_unavailability_document(FIXTURE.read_bytes(), entry, ingested_at=NOW)
    store.upsert(v1)
    xml = FIXTURE.read_text().replace("<revisionNumber>2", "<revisionNumber>3")
    v2 = parse_unavailability_document(xml.encode(), entry, ingested_at=NOW)
    store.upsert(v2)
    paths = list((store.events_dir / "key=entsoe_unavail_a80").glob("month=*/part.parquet"))
    assert paths
    import polars as pl

    all_rows = pl.read_parquet(paths[0])
    assert all_rows.height == 2


@respx.mock
def test_entsoe_unavailability__fetch_events_zip(tmp_path):
    entry = load_catalog(CATALOG).get("entsoe_unavail_a80")
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("001-test.xml", FIXTURE.read_bytes())
    respx.get(API_BASE).mock(return_value=httpx.Response(200, content=zbuf.getvalue()))
    client = EntsoeClient("TOK", entsoe_limiter(tmp_path))
    plugin = EntsoePlugin(load_catalog(CATALOG), client, clock=lambda: NOW)
    start = datetime(2025, 11, 1, tzinfo=UTC)
    end = datetime(2025, 11, 3, tzinfo=UTC)
    frame = plugin.fetch_events("entsoe_unavail_a80", start, end)
    assert frame.height == 1