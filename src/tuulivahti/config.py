"""Project paths and environment handling.

Purpose: resolve where data, cache, reports and config live, reading `VAHTI_DATA_DIR` and
`VAHTI_CACHE_DIR` from the real environment first and from the project's `.env` second.
Inputs: project root directory; environment variables; optional `<root>/.env`.
Outputs: `ProjectPaths` (absolute paths), `read_env()` (a plain dict; nothing is written to
`os.environ`, and credentials are never logged) and `IngestConfig` from `config/ingest.yaml`
(update cadence, backfill and quality-report thresholds) and `SettleConfig` from
`config/settle.yaml` (fee, spread, lead time, series keys and variant definitions).
Explained in: docs/architecture.md (Storage) and docs/sources.md (credentials come from `.env`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_DATA_DIR = "data"
DEFAULT_CACHE_DIR = "cache"
DEFAULT_REPORTS_DIR = "reports"
DEFAULT_CONFIG_DIR = "config"


class ProjectPaths(BaseModel):
    """Absolute directories used by the project."""

    root: Path
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    reports_dir: Path


def read_env(root: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Merge `<root>/.env` with the environment; real environment variables win."""
    values: dict[str, str] = {k: v for k, v in dotenv_values(root / ".env").items() if v}
    values.update(os.environ if environ is None else environ)
    return values


def _resolve(root: Path, value: str | None, default: str) -> Path:
    path = Path(value.strip() if value and value.strip() else default).expanduser()
    return path if path.is_absolute() else (root / path).resolve()


def resolve_paths(root: Path, env: Mapping[str, str] | None = None) -> ProjectPaths:
    """Resolve project directories; relative values are relative to `root`."""
    root = root.resolve()
    env = read_env(root) if env is None else env
    return ProjectPaths(
        root=root,
        config_dir=root / DEFAULT_CONFIG_DIR,
        data_dir=_resolve(root, env.get("VAHTI_DATA_DIR"), DEFAULT_DATA_DIR),
        cache_dir=_resolve(root, env.get("VAHTI_CACHE_DIR"), DEFAULT_CACHE_DIR),
        reports_dir=root / DEFAULT_REPORTS_DIR,
    )


class IngestConfig(BaseModel):
    """Settings from `config/ingest.yaml`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    update_overlap_hours: int = Field(default=24, ge=0)
    future_hours: int = Field(default=36, ge=0)
    min_interval_s: int = Field(default=300, ge=0)
    cadence_tolerance_s: int = Field(default=90, ge=0)
    gap_intervals: int = Field(default=2, ge=0)
    snapshot_gap_s: int = Field(default=1800, gt=0)
    retired_factor: int = Field(default=10, gt=0)
    max_listed_gaps: int = Field(default=20, gt=0)


def load_ingest_config(path: Path) -> IngestConfig:
    if not Path(path).is_file():
        return IngestConfig()
    return IngestConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class EcmwfPoint(BaseModel):
    """A sampling point of the ECMWF fields (assumed capacity share: V14)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=360)
    share: float = Field(default=0.0, ge=0)


class EcmwfConfig(BaseModel):
    """Settings from `config/ecmwf.yaml` (what and how the ecmwf plugin collects)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    base_url: str = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
    stream: str = "ifs/0p25/oper"
    run_hours: list[int] = [0, 6, 12, 18]
    backfill_run_hours: list[int] = [0, 12]
    recent_hours: int = Field(default=48, ge=0)
    steps_h: list[int] = [0, 3, 6, 9, 12, 15, 18, 21, 24, 27]
    params: list[str] = ["100u", "100v", "10u", "10v", "2t"]
    backfill_params: list[str] = ["100u", "100v"]
    step_interval_s: int = Field(default=10800, gt=0)
    min_interval_s: float = Field(default=1.0, ge=0)
    max_attempts: int = Field(default=5, ge=1)
    backoff_s: float = Field(default=5.0, ge=0)
    points: list[EcmwfPoint] = []


def load_ecmwf_config(path: Path) -> EcmwfConfig:
    if not Path(path).is_file():
        return EcmwfConfig()
    return EcmwfConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class SettleKeys(BaseModel):
    """Catalogue keys that settlement reads."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    actual: str = "wind_actual_15m"
    capacity: str = "wind_capacity_fcst_basis"
    da_price: str = "da_price_fi"
    imbalance_price: str = "imbalance_price"


class VariantDef(BaseModel):
    """A settlement variant: a day-ahead position forecast and an optional correction forecast."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    day_ahead: str
    correction: str | None = None


class SettleConfig(BaseModel):
    """Settings from `config/settle.yaml`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    fee_eur_per_mwh: float = Field(default=1.15, ge=0)
    spread_eur_per_mwh: float = Field(default=5.0, ge=0)
    lead_time_minutes: int = Field(default=60, ge=0)
    keys: SettleKeys = SettleKeys()
    variants: dict[str, VariantDef] = Field(
        default_factory=lambda: {
            "fg-da": VariantDef(day_ahead="wind_fcst_fg_da"),
            "fg-da+fg-rt": VariantDef(day_ahead="wind_fcst_fg_da", correction="wind_fcst_fg_rt"),
        }
    )


def load_settle_config(path: Path) -> SettleConfig:
    if not Path(path).is_file():
        return SettleConfig()
    return SettleConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})
