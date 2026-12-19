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
from datetime import UTC, date, datetime
from pathlib import Path

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    base_url: str = "https://storage.googleapis.com/ecmwf-open-data"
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
    backoff_max_s: float = Field(default=60.0, gt=0)
    points: list[EcmwfPoint] = []


def load_ecmwf_config(path: Path) -> EcmwfConfig:
    if not Path(path).is_file():
        return EcmwfConfig()
    return EcmwfConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class AmvBox(BaseModel):
    """A latitude/longitude rectangle in decimal degrees (longitude east positive)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lat: tuple[float, float]
    lon: tuple[float, float]

    @model_validator(mode="after")
    def _ordered(self) -> AmvBox:
        if self.lat[0] >= self.lat[1] or self.lon[0] >= self.lon[1]:
            raise ValueError("box limits must be ascending (south < north, west < east)")
        return self

    def contains(self, other: AmvBox) -> bool:
        return (
            self.lat[0] <= other.lat[0]
            and other.lat[1] <= self.lat[1]
            and self.lon[0] <= other.lon[0]
            and other.lon[1] <= self.lon[1]
        )


class EcmwfGridConfig(BaseModel):
    """Settings from `config/ecmwf_grid.yaml` (cropped regional ECMWF snapshots, M1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    box: AmvBox = AmvBox(lat=(57.0, 71.0), lon=(10.0, 35.0))
    stride: int = Field(default=2, ge=1, le=8)
    poll_hours: int = Field(default=72, ge=6, le=168)
    surface_params: list[str] = ["10u", "10v", "100u", "100v", "2t", "tcc"]
    levels_hpa: list[int] = [1000, 925, 850, 700, 500]
    cache_max_gb: float = Field(default=30.0, gt=0)


def load_ecmwf_grid_config(path: Path) -> EcmwfGridConfig:
    if not Path(path).is_file():
        return EcmwfGridConfig()
    raw = yaml.safe_load(Path(path).read_text("utf-8")) or {}
    return EcmwfGridConfig.model_validate(raw)


class FmiStation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    fmisid: int = Field(ge=1)
    cluster: str = ""


class FmiConfig(BaseModel):
    """Settings from `config/fmi.yaml` (FMI WFS collectors)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    observation_parameters: str = "ws_10min,wd_10min,wg_10min,t2m"
    sounding_max_hours: int = Field(default=48, ge=12, le=72)
    meps_bbox: str = "19,59,32,70"
    stations: list[FmiStation] = []


def load_fmi_config(path: Path) -> FmiConfig:
    if not Path(path).is_file():
        return FmiConfig()
    return FmiConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class EsettConfig(BaseModel):
    """Settings from ``config/esett.yaml`` (Finnish MBA and fee codes)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    mba: str = "10YFI_1________U"
    entity_id: str = "FI"
    min_interval_s: float = Field(default=0.5, gt=0)
    fees: dict[str, str] = Field(
        default_factory=lambda: {
            "imbalance": "IMBALANCE_FEE",
            "regulation": "REGULATION_IMBALANCE_FEE",
        }
    )


def load_esett_config(path: Path) -> EsettConfig:
    if not Path(path).is_file():
        return EsettConfig()
    return EsettConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class Era5Config(BaseModel):
    """Settings from ``config/era5.yaml`` (CDS area and retrieve chunk size)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    area: list[float] = Field(default=[71, 10, 57, 35], min_length=4, max_length=4)
    chunk_days: int = Field(default=31, ge=1, le=62)


def load_era5_config(path: Path) -> Era5Config:
    if not Path(path).is_file():
        return Era5Config()
    return Era5Config.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class AmvGate(BaseModel):
    """Coverage gate for using satellite winds as a second observation (design D10)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_vectors: int = Field(default=5, ge=1)
    min_share: float = Field(default=0.5, gt=0, le=1)
    day_hours_utc: tuple[int, int] = (8, 14)
    decision_boxes: list[str] = ["finland", "upwind"]

    @model_validator(mode="after")
    def _hours(self) -> AmvGate:
        if not 0 <= self.day_hours_utc[0] < self.day_hours_utc[1] <= 24:
            raise ValueError("day_hours_utc must be ascending hours inside 0..24")
        return self


class AmvConfig(BaseModel):
    """Settings from `config/amv.yaml` (what the eumetsat plugin keeps and counts)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    collection: str = "EO:EUM:DAT:0998"
    window: AmvBox = AmvBox(lat=(49.0, 73.0), lon=(-12.0, 42.0))
    boxes: dict[str, AmvBox] = {
        "finland": AmvBox(lat=(59.0, 71.0), lon=(19.0, 32.0)),
        "upwind": AmvBox(lat=(55.0, 72.0), lon=(-10.0, 19.0)),
        "control": AmvBox(lat=(50.0, 55.0), lon=(10.0, 25.0)),
    }
    qi_min: float = Field(default=60.0, ge=0, le=100)
    layers_hpa: tuple[float, float] = (850.0, 600.0)
    slot_minutes: int = Field(default=30, gt=0)
    min_pause_s: float = Field(default=1.0, ge=0)
    parallel_downloads: int = Field(default=3, ge=1, le=6)
    max_attempts: int = Field(default=4, ge=1)
    backoff_s: float = Field(default=10.0, ge=0)
    gate: AmvGate = AmvGate()

    @model_validator(mode="after")
    def _boxes_inside_window(self) -> AmvConfig:
        for name, box in self.boxes.items():
            if not self.window.contains(box):
                raise ValueError(f"box '{name}' lies outside the window")
        for name in self.gate.decision_boxes:
            if name not in self.boxes:
                raise ValueError(f"gate box '{name}' is not a configured box")
        if self.layers_hpa[0] <= self.layers_hpa[1]:
            raise ValueError("layers_hpa must list the lower limit (higher pressure) first")
        return self


def load_amv_config(path: Path) -> AmvConfig:
    if not Path(path).is_file():
        return AmvConfig()
    return AmvConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class FciConfig(BaseModel):
    """Settings from `config/fci.yaml` (Data Tailor ROI crops, M2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    collection_id: str = "EO:EUM:DAT:0662"
    tailor_product: str = "FCIL1FDHSI"
    tailor_filter_id: str = "fcil1fdhsi_2km"
    roi_nswe: tuple[float, float, float, float] = (71.0, 57.0, 10.0, 35.0)
    retention_days: int = Field(default=3, ge=1)
    tailor_timeout_s: float = Field(default=600.0, ge=60)
    search_hours: int = Field(default=6, ge=1)

    @model_validator(mode="after")
    def _roi(self) -> FciConfig:
        north, south, west, east = self.roi_nswe
        if south >= north or west >= east:
            raise ValueError("roi_nswe must be north,south,west,east with south<north west<east")
        return self


def load_fci_config(path: Path) -> FciConfig:
    if not Path(path).is_file():
        return FciConfig()
    return FciConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class LevelsConfig(BaseModel):
    """Settings from `config/levels.yaml` (ECMWF pressure-level winds for the AMV departures)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    levels_hpa: list[int] = [925, 850, 700, 600, 500]
    run_hours: list[int] = [0, 12]
    steps_h: list[int] = [6, 9, 12, 15, 18, 21, 24]
    box: AmvBox = AmvBox(lat=(49.0, 73.0), lon=(-12.0, 42.0))
    stride: int = Field(default=4, ge=1)
    min_vectors: int = Field(default=20, ge=1)
    max_speed_ms: float = Field(default=100.0, gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> LevelsConfig:
        if self.levels_hpa != sorted(self.levels_hpa, reverse=True) or len(self.levels_hpa) < 2:
            raise ValueError("levels_hpa must list at least two levels, highest pressure first")
        if sorted(self.steps_h) != self.steps_h or len(self.steps_h) < 2:
            raise ValueError("steps_h must be ascending with at least two steps")
        return self


def load_levels_config(path: Path) -> LevelsConfig:
    if not Path(path).is_file():
        return LevelsConfig()
    return LevelsConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class NowcastConfig(BaseModel):
    """Settings from `config/nowcast.yaml` (see the comments in that file)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    observation_key: str = "wind_actual_3m"
    min_rows_per_interval: int = Field(default=3, ge=1)
    capacity_key: str = "wind_capacity_fcst_basis"
    observation_lag_s: int = Field(default=360, ge=0)
    cycle_minutes: int = Field(default=15, gt=0)
    lead_max_min: int = Field(default=360, gt=0)
    lead_step_min: int = Field(default=15, gt=0)
    store_leads_min: list[int] = [30, 60, 120, 180, 240, 360]
    replay_start: date = date(2025, 1, 1)
    train_months: int = Field(default=1, ge=1)
    min_train_days: int = Field(default=25, ge=1)
    holdout_months: int = Field(default=2, ge=0)
    bin_width: float = Field(default=0.5, gt=0)
    min_per_bin: int = Field(default=20, ge=1)
    min_samples: int = Field(default=2000, ge=1)
    invertible_low: float = Field(default=0.10, ge=0, le=1)
    invertible_high: float = Field(default=0.85, ge=0, le=1)
    tail_months: int = Field(default=12, ge=0)
    censor_high: bool = True
    censor_low: bool = True
    tau_grid_min: list[float] = [45, 90, 180, 360, 720]
    sigma_y_grid: list[float] = [0.01, 0.02, 0.04]
    sigma_obs_floor: float = Field(default=0.3, gt=0)
    tune_leads_min: list[int] = [60, 180]
    tune_stride_cycles: int = Field(default=4, ge=1)
    quantile_z: float = Field(default=1.2816, gt=0)
    max_obs_sigma_factor: float = Field(default=3.0, gt=0)

    @model_validator(mode="after")
    def _consistent(self) -> NowcastConfig:
        leads = self.leads_min
        for name, chosen in (
            ("store_leads_min", self.store_leads_min),
            ("tune_leads_min", self.tune_leads_min),
        ):
            if not set(chosen) <= set(leads):
                raise ValueError(f"{name} must be among the forecast leads")
        if self.invertible_low >= self.invertible_high:
            raise ValueError("invertible_low must be below invertible_high")
        return self

    @property
    def leads_min(self) -> list[int]:
        return list(range(self.lead_step_min, self.lead_max_min + 1, self.lead_step_min))


def load_nowcast_config(path: Path) -> NowcastConfig:
    if not Path(path).is_file():
        return NowcastConfig()
    return NowcastConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class BlendConfig(BaseModel):
    """Settings from `config/blend.yaml` (the horizon combination; comments in that file)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    leads_min: list[int] = [15, 30, 60, 90, 120, 180, 240, 300, 360]
    inputs: list[str] = ["tv-kf", "bg-curve", "fg-da"]
    train_months: int = Field(default=6, ge=1)
    min_rows: int = Field(default=2000, ge=1)
    ridge: float = Field(default=0.001, ge=0)
    observation_lag_min: int = Field(default=22, ge=0)
    interval_min: int = Field(default=15, gt=0)
    holdout_months: int = Field(default=2, ge=0)
    criterion_spread_eur_per_mwh: float = Field(default=5.0, ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> BlendConfig:
        if not self.leads_min or any(lead <= 0 for lead in self.leads_min):
            raise ValueError("leads_min must be a non-empty list of positive leads")
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("inputs must not repeat")
        return self


def load_blend_config(path: Path) -> BlendConfig:
    if not Path(path).is_file():
        return BlendConfig()
    return BlendConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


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
            "fg-da+tv-kf": VariantDef(day_ahead="wind_fcst_fg_da", correction="nowcast_tvkf"),
            "fg-da+bg-curve": VariantDef(day_ahead="wind_fcst_fg_da", correction="nowcast_bgcurve"),
            "fg-da+persistence": VariantDef(
                day_ahead="wind_fcst_fg_da", correction="nowcast_persist"
            ),
            "fg-da+tv-blend": VariantDef(day_ahead="wind_fcst_fg_da", correction="nowcast_blend"),
        }
    )


def load_settle_config(path: Path) -> SettleConfig:
    if not Path(path).is_file():
        return SettleConfig()
    return SettleConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class BatteryVariant(BaseModel):
    """Named storage size variant for the virtual battery backtest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    energy_mwh: float = Field(gt=0)


class BatteryConfig(BaseModel):
    """Virtual battery defaults (`config/imbalance.yaml`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    power_mw: float = Field(default=1.0, gt=0)
    energy_mwh: float = Field(default=1.0, gt=0)
    efficiency: float = Field(default=0.88, gt=0, le=1)
    soc_min_frac: float = Field(default=0.10, ge=0, lt=1)
    soc_max_frac: float = Field(default=0.90, gt=0, le=1)
    degradation_eur_per_mwh: float = Field(default=10.0, ge=0)
    variants: list[BatteryVariant] = Field(default_factory=lambda: [BatteryVariant(energy_mwh=2.0)])


class LagConfig(BaseModel):
    """Publication lags in seconds after interval end (V27)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fingrid_15m: int = Field(default=21_600, ge=0)
    calculated_imbalance_1m: int = Field(default=21_600, ge=0)
    wind_actual_15m: int = Field(default=1320, ge=0)
    wind_actual_3m: int = Field(default=360, ge=0)
    da_auction: int = Field(default=0, ge=0)
    esett_15m: int = Field(default=2700, ge=0)


class EvaluationRegime(BaseModel):
    """Optional row filter for extra report slices (`config/imbalance.yaml`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    label: str = ""
    target_start_utc_from: datetime | None = None
    require_fg_rt_snapshot: bool = False
    require_nonzero_calc_imb: bool = False


class ImbalanceConfig(BaseModel):
    """Settings from `config/imbalance.yaml` (M8 research)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    leads_min: list[int] = Field(default_factory=lambda: [15, 30, 60, 120])
    interval_min: int = Field(default=15, gt=0)
    train_months: int = Field(default=6, ge=1)
    holdout_months: int = Field(default=2, ge=0)
    min_rows: int = Field(default=500, ge=1)
    lags_s: LagConfig = LagConfig()
    criterion_min_gain_eur_per_mw_year: float = Field(default=1500.0)
    battery: BatteryConfig = BatteryConfig()
    spread_bucket_eur_per_mwh: list[float] = Field(default_factory=lambda: [10.0, 40.0])
    policy_threshold_grid: list[float] = Field(default_factory=lambda: [0.45, 0.5, 0.55, 0.6, 0.65])
    replay_filter_quality: str = "replay"
    sensitivity_fee_multipliers: list[float] = Field(default_factory=lambda: [0.5, 1.0, 1.5])
    sensitivity_degradation_eur_per_mwh: list[float] = Field(
        default_factory=lambda: [0.0, 10.0, 20.0]
    )
    evaluation_regimes: list[EvaluationRegime] = Field(
        default_factory=lambda: [
            EvaluationRegime(key="full", label="Full history"),
            EvaluationRegime(
                key="calc_imbalance_era",
                label="Calculated imbalance (from 2025-06-25 UTC)",
                target_start_utc_from=datetime(2025, 6, 25, tzinfo=UTC),
                require_nonzero_calc_imb=True,
            ),
            EvaluationRegime(
                key="fg_rt_snapshot_era",
                label="FG-RT snapshots (from 2026-12-02 UTC)",
                target_start_utc_from=datetime(2026, 12, 2, tzinfo=UTC),
                require_fg_rt_snapshot=True,
            ),
        ]
    )

    @model_validator(mode="after")
    def _consistent(self) -> ImbalanceConfig:
        if not self.leads_min or any(lead <= 0 for lead in self.leads_min):
            raise ValueError("leads_min must be positive")
        if len(self.spread_bucket_eur_per_mwh) != 2:
            raise ValueError("spread_bucket_eur_per_mwh needs exactly two edges")
        return self


def load_imbalance_config(path: Path) -> ImbalanceConfig:
    if not Path(path).is_file():
        return ImbalanceConfig()
    return ImbalanceConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class BenchmarkConfig(BaseModel):
    """Settings from `config/benchmark.yaml` (M5 Fingrid benchmark)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    horizons_min: list[int] = Field(default_factory=lambda: [15, 30, 60, 120, 240])
    ramp_window_min: int = Field(default=60, ge=15)
    ramp_fraction_capacity: float = Field(default=0.10, gt=0, le=1)
    detect_fraction: float = Field(default=0.50, gt=0, le=1)
    observation_lag_min: int = Field(default=22, ge=0)
    holdout_months: int = Field(default=2, ge=0)
    min_live_months: int = Field(default=3, ge=0)
    min_ramp_events: int = Field(default=30, ge=1)
    bootstrap_draws: int = Field(default=1000, ge=100)

    @model_validator(mode="after")
    def _horizons(self) -> BenchmarkConfig:
        if not self.horizons_min or any(lead <= 0 for lead in self.horizons_min):
            raise ValueError("horizons_min must be positive")
        return self


def load_benchmark_config(path: Path) -> BenchmarkConfig:
    if not Path(path).is_file():
        return BenchmarkConfig()
    return BenchmarkConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


class RegistryConfig(BaseModel):
    """URLs for `vahti registry build` (M1 wind fleet registry)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    energiavirasto_discover_page: str = "https://energiavirasto.fi/sv/leveranssakerhet"
    suomen_uusiutuvat_operating_url: str = (
        "https://suomenuusiutuvat.fi/media/tuotannossa-olevat-tuulivoimalat-30.6.2026.xlsx"
    )
    match_capacity_rel_tol: float = Field(default=0.15, gt=0, le=1)
    match_capacity_abs_tol_mw: float = Field(default=3.0, ge=0)
    match_min_score: float = Field(default=0.45, ge=0, le=1)


def load_registry_config(path: Path) -> RegistryConfig:
    if not Path(path).is_file():
        return RegistryConfig()
    return RegistryConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})


def load_clusters_config(path: Path):
    """Load `config/clusters.yaml` (see `tuulivahti.registry.clusters.ClustersConfig`)."""
    from tuulivahti.registry.clusters import ClustersConfig

    if not Path(path).is_file():
        return ClustersConfig()
    return ClustersConfig.model_validate(yaml.safe_load(Path(path).read_text("utf-8")) or {})
