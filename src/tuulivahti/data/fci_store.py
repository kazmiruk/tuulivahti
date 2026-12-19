"""On-disk index and retention for FCI L1c tailor crops (M2).

Purpose: track downloaded netCDF crops under `data/fci/crops/` and prune old files.
Inputs: `FciConfig`, crop paths from `sources.fci_tailor`.
Outputs: parquet index; files on disk (ignored by git).
Explained in: openspec/changes/m2-satellite-inputs/tasks.md (2.1–2.2).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from tuulivahti.config import FciConfig
from tuulivahti.sources.fci_tailor import TailorCropResult

INDEX_SCHEMA = {
    "sensing_start_utc": pl.Datetime("us", "UTC"),
    "ingested_at_utc": pl.Datetime("us", "UTC"),
    "collection_id": pl.Utf8,
    "product_id": pl.Utf8,
    "filter_id": pl.Utf8,
    "path": pl.Utf8,
    "download_bytes": pl.Int64,
}


@dataclass
class FciCropStore:
    root: Path
    cfg: FciConfig

    @property
    def crops_dir(self) -> Path:
        return self.root / "fci" / "crops"

    @property
    def index_path(self) -> Path:
        return self.root / "fci" / "index.parquet"

    def _read_index(self) -> pl.DataFrame:
        if not self.index_path.is_file():
            return pl.DataFrame(schema=INDEX_SCHEMA)
        return pl.read_parquet(self.index_path)

    def register(self, result: TailorCropResult, *, ingested_at: datetime | None = None) -> None:
        now = ingested_at or datetime.now(UTC)
        row = pl.DataFrame(
            [
                {
                    "sensing_start_utc": result.sensing_start_utc,
                    "ingested_at_utc": now,
                    "collection_id": result.collection_id,
                    "product_id": result.product_id,
                    "filter_id": result.filter_id,
                    "path": str(result.path),
                    "download_bytes": result.download_bytes,
                }
            ],
            schema=INDEX_SCHEMA,
        )
        prior = self._read_index()
        combined = row if prior.is_empty() else pl.concat([prior, row], how="diagonal_relaxed")
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        combined.write_parquet(self.index_path)

    def prune(self) -> int:
        """Delete crop files and index rows older than `retention_days`. Returns files removed."""
        cutoff = datetime.now(UTC) - timedelta(days=self.cfg.retention_days)
        frame = self._read_index()
        if frame.is_empty():
            return 0
        keep = frame.filter(pl.col("ingested_at_utc") >= cutoff)
        drop = frame.filter(pl.col("ingested_at_utc") < cutoff)
        removed = 0
        for path_str in drop["path"].to_list():
            path = Path(path_str)
            if path.is_file():
                path.unlink()
                removed += 1
        keep.write_parquet(self.index_path)
        return removed

    def latest_sensing(self) -> datetime | None:
        frame = self._read_index()
        if frame.is_empty():
            return None
        return frame["sensing_start_utc"].max()
