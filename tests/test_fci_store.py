"""M2 FCI crop store retention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from tuulivahti.config import FciConfig
from tuulivahti.data.fci_store import FciCropStore
from tuulivahti.sources.fci_tailor import TailorCropResult


def test_fci_store__prune_drops_old_index_rows(tmp_path: Path) -> None:
    cfg = FciConfig(retention_days=1)
    store = FciCropStore(tmp_path, cfg)
    old = tmp_path / "fci" / "crops" / "old.nc"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"x")
    result = TailorCropResult(
        path=old,
        collection_id="EO:EUM:DAT:0662",
        product_id="old",
        sensing_start_utc=datetime(2020, 1, 1, tzinfo=UTC),
        download_bytes=1,
        filter_id="fcil1fdhsi_2km",
    )
    store.register(result, ingested_at=datetime.now(UTC) - timedelta(days=3))
    removed = store.prune()
    assert removed == 1
    assert not old.is_file()
    assert store._read_index().is_empty()
