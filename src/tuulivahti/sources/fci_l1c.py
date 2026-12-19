"""MTG FCI L1c netCDF crop reader (Data Tailor ROI output, M2).

Purpose: load geolocated radiance fields from a cropped FCI L1c file without satpy.
Inputs: path to a netCDF4 file (typically from Data Tailor, filter `fcil1fdhsi_*`).
Outputs: `FciCrop` with sensing time, lon/lat grids and radiance arrays per channel.
Explained in: openspec/changes/m2-satellite-inputs/design.md (D5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from netCDF4 import Dataset
from pyproj import Transformer

_RADIANCE_SUFFIX = "_effective_radiance"
_FILL = -2_147_483_648


@dataclass(frozen=True)
class FciCrop:
    """One cropped FCI L1c scene."""

    path: Path
    sensing_start_utc: datetime | None
    lon: np.ndarray
    lat: np.ndarray
    radiance: dict[str, np.ndarray] = field(default_factory=dict)
    units: dict[str, str] = field(default_factory=dict)
    brightness_temperature_k: dict[str, np.ndarray] = field(default_factory=dict)
    reflectance: dict[str, np.ndarray] = field(default_factory=dict)


def _parse_sensing_time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    for fmt in ("%Y%m%d%H%M%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _geostationary_transformer(geo_var) -> Transformer:
    lon_0 = float(getattr(geo_var, "longitude_of_projection_origin", 0.0))
    h = float(getattr(geo_var, "perspective_point_height", 3.57864e7))
    sweep = getattr(geo_var, "sweep_angle_axis", "y")
    proj = (
        f"+proj=geos +lon_0={lon_0} +h={h} +x_0=0 +y_0=0 "
        f"+ellps=GRS80 +sweep={sweep} +no_defs"
    )
    return Transformer.from_crs(proj, "EPSG:4326", always_xy=True)


def lonlat_from_xy(x: np.ndarray, y: np.ndarray, geo_var) -> tuple[np.ndarray, np.ndarray]:
    """Return 2-D lon/lat (degrees) for projection coordinates `x` (E) and `y` (N)."""
    transformer = _geostationary_transformer(geo_var)
    xx, yy = np.meshgrid(x.astype(np.float64), y.astype(np.float64))
    lon, lat = transformer.transform(xx, yy)
    return np.asarray(lon, dtype=np.float64), np.asarray(lat, dtype=np.float64)


def _mask_fill(values: np.ndarray, fill_value: float | None) -> np.ndarray:
    out = np.ma.masked_invalid(values.astype(np.float64))
    if fill_value is not None and not np.isnan(fill_value):
        out = np.ma.masked_where(values == fill_value, out)
    return np.ma.filled(out, np.nan)


def planck_from_variable(var) -> tuple[float, float, float, float] | None:
    """GOES-R style Planck coefficients on an IR radiance variable, if present."""
    keys = ("planck_fk1", "planck_fk2", "planck_bc1", "planck_bc2")
    if not all(hasattr(var, key) for key in keys):
        return None
    return tuple(float(getattr(var, key)) for key in keys)


def brightness_temperature_k(
    radiance: np.ndarray,
    fk1: float,
    fk2: float,
    bc1: float,
    bc2: float,
) -> np.ndarray:
    """Convert spectral radiance to brightness temperature (Kelvin)."""
    safe = np.where(radiance > 0, radiance, np.nan)
    return fk2 / np.log(fk1 / safe + 1.0) - bc1 - bc2


def reflectance_from_vis(radiance: np.ndarray, kappa0: float) -> np.ndarray:
    """Approximate reflectance factor for a VIS channel (`kappa0` from L1c metadata)."""
    return radiance * float(kappa0) / np.pi


def list_radiance_variables(dataset: Dataset) -> list[str]:
    """Channel variable names (…_effective_radiance) with (y, x) dimensions."""
    names: list[str] = []
    for name, var in dataset.variables.items():
        if not name.endswith(_RADIANCE_SUFFIX):
            continue
        dims = var.dimensions
        if len(dims) == 2 and dims[0] in dataset.dimensions and dims[1] in dataset.dimensions:
            names.append(name)
    return sorted(names)


def read_crop(path: Path) -> FciCrop:
    """Load radiance channels and geolocation from a tailor or native L1c netCDF."""
    with Dataset(path, "r") as dataset:
        if "geostationary" not in dataset.variables:
            msg = f"missing geostationary grid_mapping in {path}"
            raise ValueError(msg)
        geo = dataset.variables["geostationary"]
        x = np.asarray(dataset.variables["x"][:], dtype=np.float64)
        y = np.asarray(dataset.variables["y"][:], dtype=np.float64)
        lon, lat = lonlat_from_xy(x, y, geo)
        sensing = _parse_sensing_time(
            getattr(dataset, "time_coverage_start", None)
            or getattr(dataset, "EPCT_sensing_start", None)
        )
        radiance: dict[str, np.ndarray] = {}
        units: dict[str, str] = {}
        brightness: dict[str, np.ndarray] = {}
        refl: dict[str, np.ndarray] = {}
        for name in list_radiance_variables(dataset):
            var = dataset.variables[name]
            channel = re.sub(r"_effective_radiance$", "", name)
            fill = float(getattr(var, "_FillValue", _FILL))
            array = _mask_fill(np.asarray(var[:]), fill)
            radiance[channel] = array
            units[channel] = str(getattr(var, "unit", "radiance"))
            planck = planck_from_variable(var)
            if planck is not None:
                brightness[channel] = brightness_temperature_k(array, *planck)
            kappa0 = getattr(var, "kappa0", None)
            if kappa0 is not None and channel.startswith("vis_"):
                refl[channel] = reflectance_from_vis(array, float(kappa0))
    return FciCrop(
        path=path,
        sensing_start_utc=sensing,
        lon=lon,
        lat=lat,
        radiance=radiance,
        units=units,
        brightness_temperature_k=brightness,
        reflectance=refl,
    )
