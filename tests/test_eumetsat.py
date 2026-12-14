"""Tests for the EUMETSAT AMV plugin and the vector store (M6 tasks 2b.1), without network access.

BUFR products are synthetic: built with ecCodes with the same element names, shapes and units as
the real product (compressed multi-subset messages, pressure in Pa, constant time elements); the
Data Store is replaced by a fake client. No real satellite data is stored in the repository.
Spec: openspec/changes/m6-demo-prototype/specs/satellite-winds/spec.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import eccodes
import polars as pl
import pytest

from tuulivahti.config import AmvBox, AmvConfig, load_amv_config
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.data.vectors import VECTOR_SCHEMA, VectorStore
from tuulivahti.sources.base import (
    AuthenticationError,
    SourceUnavailable,
    chunk_windows,
)
from tuulivahti.sources.eumetsat import (
    EUMETSAT_LICENCE,
    EumdacClient,
    EumetsatPlugin,
    ProductRef,
    count_vectors,
    decode_bufr,
)
from tuulivahti.sources.registry import LICENCES, build_plugins

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "config" / "catalog.yaml"
SLOT = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
CFG = AmvConfig(parallel_downloads=1)

# lat, lon, pressure (hPa), speed, direction, u, v, qi1, qi2
FINLAND_LOW = (62.0, 25.0, 900.0, 10.0, 270, 10.0, 0.0, 90, 80)
FINLAND_LOW_WEAK = (63.0, 26.0, 880.0, 11.0, 260, 10.8, 1.9, 40, 80)
FINLAND_MID = (64.0, 27.0, 700.0, 14.0, 250, 13.2, 4.8, 95, 90)
FINLAND_HIGH = (65.0, 24.0, 300.0, 30.0, 270, 30.0, 0.0, 99, 99)
UPWIND_LOW = (60.0, 5.0, 950.0, 8.0, 240, 6.9, 4.0, 85, 85)
CONTROL_MID = (52.0, 15.0, 800.0, 9.0, 300, 7.8, -4.5, 70, 70)
OUTSIDE_WINDOW = (20.0, 80.0, 900.0, 5.0, 90, -5.0, 0.0, 99, 99)


def bufr_message(rows: list[tuple[Any, ...]], *, when: datetime = SLOT) -> bytes:
    """One compressed BUFR message with one subset per row (vector)."""
    handle = eccodes.codes_bufr_new_from_samples("BUFR4")
    try:
        eccodes.codes_set(handle, "masterTablesVersionNumber", 31)
        eccodes.codes_set(handle, "bufrHeaderCentre", 254)
        eccodes.codes_set(handle, "numberOfSubsets", len(rows))
        eccodes.codes_set(handle, "compressedData", 1)
        eccodes.codes_set_array(
            handle,
            "unexpandedDescriptors",
            [
                4001,
                4002,
                4003,
                4004,
                4005,
                5001,
                6001,
                7004,
                11001,
                11002,
                11003,
                11004,
                33007,
                33007,
            ],
        )
        columns = list(zip(*rows, strict=True))
        values = {
            "#1#latitude": columns[0],
            "#1#longitude": columns[1],
            "#1#pressure": [p * 100.0 for p in columns[2]],
            "#1#windSpeed": columns[3],
            "#1#windDirection": columns[4],
            "#1#u": columns[5],
            "#1#v": columns[6],
            "#1#percentConfidence": columns[7],
            "#2#percentConfidence": columns[8],
        }
        for key, series in values.items():
            eccodes.codes_set_array(handle, key, list(series))
        for key, value in {
            "#1#year": when.year,
            "#1#month": when.month,
            "#1#day": when.day,
            "#1#hour": when.hour,
            "#1#minute": when.minute,
        }.items():
            eccodes.codes_set(handle, key, value)
        eccodes.codes_set(handle, "pack", 1)
        return bytes(eccodes.codes_get_message(handle))
    finally:
        eccodes.codes_release(handle)


def product_bytes(*messages: list[tuple[Any, ...]]) -> bytes:
    return b"".join(bufr_message(rows) for rows in messages)


def ref(slot: datetime, *, lag_min: int = 29) -> ProductRef:
    return ProductRef(
        product_id=f"AMV-{slot:%Y%m%dT%H%M}",
        sensing_start=slot - timedelta(minutes=10),
        sensing_end=slot + timedelta(minutes=10),
        ingested=slot + timedelta(minutes=lag_min),
    )


class FakeClient:
    """Lists the given products and writes their BUFR bytes on download."""

    def __init__(self, products: dict[ProductRef, bytes]) -> None:
        self.products = products
        self.downloads: list[str] = []
        self.searches = 0
        self.fail_on: set[str] = set()

    def list_products(self, start: datetime, end: datetime) -> list[ProductRef]:
        self.searches += 1
        return sorted(
            (r for r in self.products if r.sensing_end > start and r.sensing_start < end),
            key=lambda r: r.sensing_start,
        )

    def download(self, product: ProductRef, target: Path) -> None:
        if product.product_id in self.fail_on:
            raise SourceUnavailable("network down")
        self.downloads.append(product.product_id)
        target.write_bytes(self.products[product])


@pytest.fixture
def catalog():
    return load_catalog(CATALOG)


def make_plugin(catalog, tmp_path: Path, client: FakeClient) -> EumetsatPlugin:
    return EumetsatPlugin(
        catalog,
        client,
        CFG,
        VectorStore(tmp_path / "amv"),
        tmp_path / "raw",
        clock=lambda: datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
    )


# ------------------------------------------------------------------ decoding


def test_amv_ingestion__decode_keeps_window_and_converts_pressure(tmp_path):
    path = tmp_path / "p.bin"
    path.write_bytes(
        product_bytes(
            [FINLAND_LOW, OUTSIDE_WINDOW, UPWIND_LOW],
            [FINLAND_MID],
        )
    )
    frame = decode_bufr(
        path, CFG, product_id="P1", slot=SLOT, ingested=SLOT + timedelta(minutes=29)
    )
    assert frame.schema == VECTOR_SCHEMA
    assert frame.height == 3  # the vector at 20 N, 80 E is outside the window
    row = frame.filter(pl.col("lat").round(1) == 62.0).row(0, named=True)
    assert row["pressure_hpa"] == pytest.approx(900.0)
    assert (row["u"], row["v"], row["qi1"], row["qi2"]) == (10.0, 0.0, 90.0, 80.0)
    assert row["direction"] == 270.0
    assert row["channel"] is None  # absent in the synthetic message: missing, not zero
    assert frame["ingested_utc"][0] == SLOT + timedelta(minutes=29)


def test_amv_ingestion__product_without_vectors_in_window_is_empty(tmp_path):
    path = tmp_path / "p.bin"
    path.write_bytes(product_bytes([OUTSIDE_WINDOW]))
    frame = decode_bufr(path, CFG, product_id="P1", slot=SLOT, ingested=SLOT)
    assert frame.height == 0 and frame.schema == VECTOR_SCHEMA


def test_amv_ingestion__unreadable_message_is_skipped_and_the_rest_is_used(tmp_path, monkeypatch):
    path = tmp_path / "p.bin"
    path.write_bytes(product_bytes([FINLAND_LOW], [FINLAND_MID], [UPWIND_LOW]))
    real_set = eccodes.codes_set
    unpacked = {"n": 0}

    def flaky_set(message, key, value):
        if key == "unpack":
            unpacked["n"] += 1
            if unpacked["n"] == 2:  # the second message cannot be unpacked
                raise eccodes.FunctionNotImplementedError("Function not yet implemented")
        return real_set(message, key, value)

    monkeypatch.setattr(eccodes, "codes_set", flaky_set)
    frame = decode_bufr(path, CFG, product_id="P1", slot=SLOT, ingested=SLOT)
    assert unpacked["n"] == 3
    assert frame.height == 2  # messages 1 and 3 are used, message 2 is skipped


# ------------------------------------------------------------------ counting


def test_coverage__counts_per_box_layer_and_quality(tmp_path):
    path = tmp_path / "p.bin"
    path.write_bytes(
        product_bytes(
            [FINLAND_LOW, FINLAND_LOW_WEAK, FINLAND_MID, FINLAND_HIGH],
            [UPWIND_LOW, CONTROL_MID],
        )
    )
    frame = decode_bufr(path, CFG, product_id="P1", slot=SLOT, ingested=SLOT)
    assert count_vectors(frame, "low", CFG) == {"finland": 1, "upwind": 1, "control": 0}
    assert count_vectors(frame, "mid", CFG) == {"finland": 1, "upwind": 0, "control": 1}
    relaxed = CFG.model_copy(update={"qi_min": 30.0})
    assert count_vectors(frame, "low", relaxed)["finland"] == 2  # the QI1 = 40 vector counts now


# ------------------------------------------------------------------ plugin


def test_amv_ingestion__rows_per_box_dated_by_slot_and_vectors_by_availability(catalog, tmp_path):
    client = FakeClient({ref(SLOT): product_bytes([FINLAND_LOW, FINLAND_MID, UPWIND_LOW])})
    plugin = make_plugin(catalog, tmp_path, client)
    frame = plugin.fetch("amv_count_low", SLOT - timedelta(hours=1), SLOT + timedelta(hours=1))
    assert frame.height == 3
    by_box = {row["entity_id"]: row for row in frame.iter_rows(named=True)}
    assert {name: row["value"] for name, row in by_box.items()} == {
        "finland": 1.0,
        "upwind": 1.0,
        "control": 0.0,
    }
    row = by_box["finland"]
    assert row["ts_start_utc"] == SLOT and row["ts_end_utc"] == SLOT + timedelta(minutes=30)
    assert (row["unit"], row["resolution_s"], row["source"]) == ("count", 1800, "eumetsat")
    stored = VectorStore(tmp_path / "amv").read(SLOT, SLOT + timedelta(minutes=30))
    assert set(stored["ingested_utc"]) == {SLOT + timedelta(minutes=29)}


def test_amv_ingestion__as_of_for_archived_vectors(catalog, tmp_path):
    products = {
        ref(SLOT): product_bytes([FINLAND_LOW]),
        ref(SLOT + timedelta(minutes=30)): product_bytes([FINLAND_LOW, FINLAND_MID]),
    }
    plugin = make_plugin(catalog, tmp_path, FakeClient(products))
    plugin.fetch("amv_count_low", SLOT, SLOT + timedelta(hours=1))
    store = VectorStore(tmp_path / "amv")
    cutoff = SLOT + timedelta(minutes=40)  # first product published at 08:29, second at 08:59
    visible = store.read(SLOT, SLOT + timedelta(hours=1), issued_by=cutoff)
    assert set(visible["slot_utc"]) == {SLOT}
    everything = store.read(SLOT, SLOT + timedelta(hours=1))
    assert everything["slot_utc"].n_unique() == 2


def test_amv_ingestion__resumable_archive_continues_without_duplicates(catalog, tmp_path):
    slots = [SLOT + timedelta(minutes=30 * i) for i in range(4)]
    client = FakeClient({ref(s): product_bytes([FINLAND_LOW]) for s in slots})
    client.fail_on = {ref(slots[2]).product_id}
    plugin = make_plugin(catalog, tmp_path, client)
    with pytest.raises(SourceUnavailable):
        plugin.fetch("amv_count_low", slots[0], slots[-1] + timedelta(minutes=30))
    assert client.downloads == [ref(slots[0]).product_id, ref(slots[1]).product_id]

    client.fail_on = set()
    frame = plugin.fetch("amv_count_low", slots[0], slots[-1] + timedelta(minutes=30))
    assert client.downloads[2:] == [ref(slots[2]).product_id, ref(slots[3]).product_id]
    assert frame.filter(pl.col("entity_id") == "finland").height == 4
    assert frame.select("ts_start_utc", "entity_id").is_duplicated().sum() == 0


def test_amv_ingestion__parallel_downloads_store_in_order_and_keep_the_finished_ones(
    catalog, tmp_path
):
    slots = [SLOT + timedelta(minutes=30 * i) for i in range(5)]
    client = FakeClient({ref(s): product_bytes([FINLAND_LOW]) for s in slots})
    client.fail_on = {ref(slots[2]).product_id}
    cfg = AmvConfig(parallel_downloads=3)
    plugin = EumetsatPlugin(catalog, client, cfg, VectorStore(tmp_path / "amv"), tmp_path / "raw")
    with pytest.raises(SourceUnavailable):
        plugin.fetch("amv_count_low", slots[0], slots[-1] + timedelta(minutes=30))
    store = VectorStore(tmp_path / "amv")
    assert [store.has(s) for s in slots] == [True, True, False, False, False]
    assert not list((tmp_path / "raw").glob("*"))  # no raw file is left behind

    client.fail_on = set()
    frame = plugin.fetch("amv_count_low", slots[0], slots[-1] + timedelta(minutes=30))
    assert frame.filter(pl.col("entity_id") == "finland").height == 5
    assert sorted(client.downloads).count(ref(slots[0]).product_id) == 1  # not fetched again


def test_amv_ingestion__second_key_reuses_stored_vectors(catalog, tmp_path):
    client = FakeClient({ref(SLOT): product_bytes([FINLAND_LOW, FINLAND_MID])})
    plugin = make_plugin(catalog, tmp_path, client)
    low = plugin.fetch("amv_count_low", SLOT, SLOT + timedelta(minutes=30))
    mid = plugin.fetch("amv_count_mid", SLOT, SLOT + timedelta(minutes=30))
    assert len(client.downloads) == 1
    assert low.filter(pl.col("entity_id") == "finland")["value"][0] == 1.0
    assert mid.filter(pl.col("entity_id") == "finland")["value"][0] == 1.0


def test_amv_ingestion__slot_published_twice_uses_the_earliest(catalog, tmp_path):
    early, late = ref(SLOT, lag_min=29), ref(SLOT, lag_min=90)
    late = ProductRef("AMV-REPROCESSED", late.sensing_start, late.sensing_end, late.ingested)
    client = FakeClient({early: product_bytes([FINLAND_LOW]), late: product_bytes([FINLAND_MID])})
    plugin = make_plugin(catalog, tmp_path, client)
    frame = plugin.fetch("amv_count_low", SLOT, SLOT + timedelta(minutes=30))
    assert client.downloads == [early.product_id]
    assert frame.filter(pl.col("entity_id") == "finland")["value"][0] == 1.0


def test_coverage__product_without_vectors_counts_zero_and_unpublished_slot_has_no_row(
    catalog, tmp_path
):
    client = FakeClient({ref(SLOT): product_bytes([OUTSIDE_WINDOW])})
    plugin = make_plugin(catalog, tmp_path, client)
    frame = plugin.fetch("amv_count_low", SLOT - timedelta(hours=1), SLOT + timedelta(hours=1))
    assert set(frame["ts_start_utc"]) == {SLOT}  # only the published slot has rows
    assert frame["value"].to_list() == [0.0, 0.0, 0.0]  # a real zero, not a gap


def test_amv_ingestion__rows_pass_the_store_and_are_idempotent(catalog, tmp_path):
    client = FakeClient({ref(SLOT): product_bytes([FINLAND_LOW])})
    plugin = make_plugin(catalog, tmp_path, client)
    store = Store(tmp_path / "store", catalog)
    frame = plugin.fetch("amv_count_low", SLOT, SLOT + timedelta(minutes=30))
    first = store.upsert(frame)
    again = store.upsert(frame)
    assert first.inserted == 3 and first.rejected_total == 0
    assert again.inserted == 0


def test_amv_ingestion__unknown_key_and_snapshot_are_refused(catalog, tmp_path):
    plugin = make_plugin(catalog, tmp_path, FakeClient({}))
    with pytest.raises(Exception, match="not a catalogue series"):
        plugin.fetch("wind_actual_15m", SLOT, SLOT + timedelta(hours=1))
    with pytest.raises(Exception, match="published once"):
        plugin.snapshot("amv_count_low")


# ------------------------------------------------------------------ vector store


def test_amv_ingestion__vector_store_replaces_a_slot_atomically(tmp_path):
    store = VectorStore(tmp_path)
    path = tmp_path / "p.bin"
    path.write_bytes(product_bytes([FINLAND_LOW, FINLAND_MID]))
    frame = decode_bufr(path, CFG, product_id="P1", slot=SLOT, ingested=SLOT)
    store.write(SLOT, frame)
    store.write(SLOT, frame.head(1))
    assert store.read_slot(SLOT).height == 1
    assert not list(tmp_path.rglob("*.tmp*"))
    with pytest.raises(ValueError, match="naive"):
        store.read(datetime(2026, 12, 2), SLOT)


# ------------------------------------------------------------------ client


class _Boom(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.response = type("R", (), {"status_code": status})()


class _FailingCollection:
    def __init__(self, error: Exception) -> None:
        self.error, self.calls = error, 0

    def search(self, **_: Any) -> list[Any]:
        self.calls += 1
        raise self.error


def test_amv_ingestion__client_maps_rejected_credentials(tmp_path):
    client = EumdacClient("key", "secret", CFG, sleep=lambda _: None)
    client._collection = _FailingCollection(_Boom(401))
    with pytest.raises(AuthenticationError):
        client.list_products(SLOT, SLOT + timedelta(hours=1))
    assert client._collection.calls == 1


def test_amv_ingestion__client_retries_then_reports_unavailable():
    pauses: list[float] = []
    client = EumdacClient("key", "secret", CFG, sleep=pauses.append)
    client._collection = _FailingCollection(ConnectionError("reset"))
    with pytest.raises(SourceUnavailable):
        client.list_products(SLOT, SLOT + timedelta(hours=1))
    assert client._collection.calls == CFG.max_attempts
    assert pauses == [10.0, 20.0, 40.0]


def test_amv_ingestion__client_needs_both_secrets():
    with pytest.raises(AuthenticationError):
        EumdacClient.from_env({"EUMETSAT_KEY": "k"}, CFG)


# ------------------------------------------------------------------ configuration and registry


def test_amv_ingestion__product_slot_is_the_centre_of_the_sensing_period():
    product = ProductRef(
        "P",
        datetime(2026, 12, 2, 7, 50, tzinfo=UTC),
        datetime(2026, 12, 2, 8, 10, tzinfo=UTC),
        SLOT,
    )
    assert product.slot == SLOT


def test_amv_ingestion__config_rejects_a_box_outside_the_window():
    with pytest.raises(ValueError, match="outside the window"):
        AmvConfig(boxes={"far": AmvBox(lat=(10.0, 20.0), lon=(0.0, 10.0))})
    with pytest.raises(ValueError, match="lower limit"):
        AmvConfig(layers_hpa=(600.0, 850.0))


def test_amv_ingestion__packaged_default_equals_shipped_config():
    shipped = ROOT / "config" / "amv.yaml"
    packaged = ROOT / "src" / "tuulivahti" / "defaults" / "amv.yaml"
    assert shipped.read_text() == packaged.read_text()
    assert load_amv_config(shipped) == AmvConfig()


def test_amv_ingestion__archive_is_fetched_in_small_chunks(catalog):
    entry = catalog.get("amv_count_low")
    windows = list(
        chunk_windows(entry, datetime(2026, 9, 1, tzinfo=UTC), datetime(2026, 9, 4, tzinfo=UTC))
    )
    assert len(windows) == 3 and windows[0][1] - windows[0][0] == timedelta(days=1)


def test_licence__eumetsat_is_listed_for_attribution(tmp_path):
    assert LICENCES["eumetsat"] is EUMETSAT_LICENCE
    assert (
        "CC BY 4.0" in EUMETSAT_LICENCE.attribution and "EUMETSAT" in EUMETSAT_LICENCE.attribution
    )


def test_registry__eumetsat_needs_keys_and_paths(catalog, tmp_path):
    from tuulivahti.config import resolve_paths

    paths = resolve_paths(ROOT, {})
    assert "eumetsat" in build_plugins(catalog, {}, tmp_path, paths).unavailable
    env = {"EUMETSAT_KEY": "k", "EUMETSAT_SECRET": "s"}
    assert "eumetsat" in build_plugins(catalog, env, tmp_path).unavailable  # no paths
    assert "eumetsat" in build_plugins(catalog, env, tmp_path, paths).available
