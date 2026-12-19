"""M2 FCI L1c reader scenarios from openspec/changes/m2-satellite-inputs/."""

from __future__ import annotations

import numpy as np
from netCDF4 import Dataset

from tuulivahti.sources.fci_l1c import (
    brightness_temperature_k,
    list_radiance_variables,
    lonlat_from_xy,
    read_crop,
)


def _write_mini_crop(path) -> None:
    ny, nx = 4, 5
    x = np.linspace(3.5e5, 4.0e5, nx)
    y = np.linspace(4.9e6, 5.0e6, ny)
    with Dataset(path, "w") as dataset:
        dataset.createDimension("x", nx)
        dataset.createDimension("y", ny)
        dataset.createDimension("string1", 1)
        dataset.setncattr("time_coverage_start", "20260101120000")
        geo = dataset.createVariable("geostationary", "f8", ("string1",))
        geo.setncattr("grid_mapping_name", "geostationary")
        geo.setncattr("longitude_of_projection_origin", 0.0)
        geo.setncattr("perspective_point_height", 3.57864e7)
        geo.setncattr("sweep_angle_axis", "y")
        xvar = dataset.createVariable("x", "f8", ("x",))
        xvar[:] = x
        yvar = dataset.createVariable("y", "f8", ("y",))
        yvar[:] = y
        rad = dataset.createVariable(
            "vis_06_effective_radiance",
            "f4",
            ("y", "x"),
            fill_value=-2_147_483_648.0,
        )
        rad[:] = np.arange(ny * nx, dtype=np.float32).reshape(ny, nx)
        rad.setncattr("unit", "mW.m-2.sr-1.(cm-1)-1")
        ir = dataset.createVariable(
            "ir_105_effective_radiance",
            "f4",
            ("y", "x"),
            fill_value=-2_147_483_648.0,
        )
        ir[:] = 50.0
        ir.setncattr("planck_fk1", 1.0e10)
        ir.setncattr("planck_fk2", 1000.0)
        ir.setncattr("planck_bc1", 0.0)
        ir.setncattr("planck_bc2", 0.0)


def test_fci_l1c__read_crop_synthetic(tmp_path):
    """Scenario: tailor-like netCDF exposes geostationary grid and radiance channels."""
    path = tmp_path / "crop.nc"
    _write_mini_crop(path)
    with Dataset(path, "r") as dataset:
        names = list_radiance_variables(dataset)
    assert names == ["ir_105_effective_radiance", "vis_06_effective_radiance"]
    crop = read_crop(path)
    assert crop.sensing_start_utc is not None
    assert crop.radiance["vis_06"].shape == (4, 5)
    assert crop.lon.shape == crop.lat.shape == (4, 5)
    assert np.nanmin(crop.lon) > 0
    assert np.nanmax(crop.lat) > 50
    assert "ir_105" in crop.brightness_temperature_k
    assert crop.brightness_temperature_k["ir_105"].shape == (4, 5)


def test_fci_l1c__brightness_temperature_planck():
    """IR radiance with Planck metadata converts to Kelvin."""
    rad = np.array([[10.0, 20.0], [30.0, 40.0]])
    bt = brightness_temperature_k(rad, fk1=1.0e10, fk2=1000.0, bc1=0.0, bc2=0.0)
    assert np.all(np.isfinite(bt))
    assert bt[1, 1] > bt[0, 0]


def test_fci_l1c__lonlat_increasing_with_east_north():
    """Geolocation moves east/north with projection coordinates."""
    class Geo:
        longitude_of_projection_origin = 0.0
        perspective_point_height = 3.57864e7
        sweep_angle_axis = "y"

    x = np.array([4.0e5, 5.0e5])
    y = np.array([4.95e6, 5.05e6])
    lon, lat = lonlat_from_xy(x, y, Geo())
    assert lon[0, 1] > lon[0, 0]
    assert lat[1, 0] > lat[0, 0]
