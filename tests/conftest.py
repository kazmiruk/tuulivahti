"""Shared fixtures: a small test catalogue and a synthetic canonical-frame builder.

No real data and no network: every frame is generated in memory.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from tuulivahti.data.catalog import Catalog, load_catalog
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.data.store import Store

CATALOG_YAML = """
version: 1
series:
  - {key: wind_actual_15m, source: fingrid, source_id: 75, unit: MW, resolution_s: 900,
     backfill_start: 2024-01-01}
  - {key: wind_fcst_fg_da, source: fingrid, source_id: 246, unit: MW, resolution_s: 900,
     backfill_start: 2024-01-01, forecast: true, issue_rule: day_ahead_noon_helsinki}
  - {key: wind_fcst_fg_rt, source: fingrid, source_id: 245, unit: MW, resolution_s: 900,
     backfill_start: 2024-01-01, forecast: true, snapshot: true, issue_rule: fetch_time,
     snapshot_horizon_s: 259200}
  - {key: da_price_fi, source: entsoe, source_id: A44, unit: EUR/MWh, resolution_s: 3600,
     backfill_start: 2024-01-01}
  - {key: imbalance_price, source: fingrid, source_id: 319, unit: EUR/MWh, resolution_s: 900,
     backfill_start: 2024-01-01}
  - {key: wind_capacity_fcst_basis, source: fingrid, source_id: 268, unit: MW,
     resolution_s: 3600, backfill_start: 2024-01-01}
  - {key: era5_wind100, source: cds, source_id: era5, unit: m/s, resolution_s: 3600,
     backfill_start: 2024-01-01, not_as_of: true}
"""

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)

SOURCES = {
    "wind_actual_15m": "fingrid",
    "wind_actual_3m": "fingrid",
    "wind_fcst_fg_da": "fingrid",
    "wind_fcst_fg_rt": "fingrid",
    "da_price_fi": "entsoe",
    "imbalance_price": "fingrid",
    "wind_capacity_fcst_basis": "fingrid",
    "era5_wind100": "cds",
    "amv_count_low": "eumetsat",
    "amv_count_mid": "eumetsat",
}


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.fixture
def catalog(tmp_path: Path) -> Catalog:
    path = tmp_path / "catalog.yaml"
    path.write_text(CATALOG_YAML)
    return load_catalog(path)


@pytest.fixture
def store(tmp_path: Path, catalog: Catalog) -> Store:
    return Store(tmp_path / "data", catalog)


MakeFrame = Callable[..., pl.DataFrame]


@pytest.fixture
def make_frame() -> MakeFrame:
    """Build `n` consecutive intervals of one key, already in the canonical schema."""

    def build(
        key: str = "wind_actual_15m",
        *,
        start: datetime = T0,
        n: int = 4,
        step_s: int = 900,
        value: float | Callable[[int], float] = 100.0,
        issued_at: datetime | None = None,
        ingested_at: datetime = T0 + timedelta(days=1),
        entity_id: str = "FI",
        unit: str = "MW",
    ) -> pl.DataFrame:
        values = [value(i) if callable(value) else value for i in range(n)]
        rows = {
            "key": [key] * n,
            "entity_id": [entity_id] * n,
            "ts_start_utc": [start + timedelta(seconds=step_s * i) for i in range(n)],
            "ts_end_utc": [start + timedelta(seconds=step_s * (i + 1)) for i in range(n)],
            "value": values,
            "unit": [unit] * n,
            "resolution_s": [step_s] * n,
            "issued_at_utc": [issued_at] * n,
            "source": [SOURCES[key]] * n,
            "source_id": ["x"] * n,
            "quality_flag": [None] * n,
            "ingested_at_utc": [ingested_at] * n,
        }
        schema = {c: t for c, t in SERIES_SCHEMA.items()}
        return normalize_frame(pl.DataFrame(rows, schema=schema))

    return build


def fingrid_row(dataset_id: int, start: datetime, minutes: int, value: float) -> dict:
    """A row shaped like Fingrid's JSON (times in UTC with milliseconds)."""
    stamp = "%Y-%m-%dT%H:%M:%S.000Z"
    end = start + timedelta(minutes=minutes)
    return {
        "datasetId": dataset_id,
        "startTime": start.strftime(stamp),
        "endTime": end.strftime(stamp),
        "value": value,
    }


class FakeClock:
    """Deterministic time source: `sleep` advances `now` instead of waiting."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
