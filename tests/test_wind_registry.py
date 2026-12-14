"""Wind registry parsers (M1 task 5.1)."""

from __future__ import annotations

import io
from pathlib import Path

import polars as pl
import pytest

from tuulivahti.registry.energiavirasto import parse_energiavirasto_wind
from tuulivahti.registry.uusiutuvat import parse_uusiutuvat_operating

pytest.importorskip("openpyxl")
from openpyxl import Workbook


def _ev_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "suomi"
    ws.append(["", ""])  # row 1 padding
    ws.append(
        [
            "Voimalaitoksen nimi",
            "Yritys",
            "Y-tunnus",
            "Lähiosoite",
            "Postitoimipaikka",
            "Postinumero",
            "Laitospaikka",
            "Laitoksen tyyppi",
            "Erillistuotanto, Maksimi, Yhteensä, MW",
            "Erillistuotanto, Tunti,  yhteensä, MW",
            "Erillistuotanto, Käyttövalm. poistettu, yhteensä, MW",
            "Yhteistuotanto teollisuus, Maksimi, Yhteensä, MW",
            "Yhteistuotanto teollisuus, Tunti,  yhteensä, MW",
            "Yhteistuotanto teollisuus, Käyttövalm. poistettu, yhteensä, MW",
            "Yhteistuotanto kaukolämpö, Maksimi, Yhteensä, MW",
            "Yhteistuotanto kaukolämpö, Tunti,  yhteensä, MW",
            "Yhteistuotanto kaulolämpö, Käyttövalm. poistettu,yhteensä, MW",
            "Maksimi, yhteensä, MW",
            "Tunti, yhteensä, MW",
            "Käyttövalm. poistettu, yhteensä, MW",
            "Pääpolttoaine",
            "Varapolttoaine 1",
            "Varapolttoaine 2",
        ]
    )
    ws.append(
        [
            "Testituulivoima",
            "Oy",
            "123",
            "Addr",
            "Kunta",
            "00100",
            "Paikka",
            "Tuulivoima",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            50,
            45.5,
            0,
            "Tuuli",
            "",
            "",
        ]
    )
    ws.append(
        [
            "Lauhdevoima",
            "Oy",
            "123",
            "Addr",
            "Kunta",
            "00100",
            "Paikka",
            "Lauhdevoimalaitos",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            100,
            90,
            0,
            "Maakaasu",
            "",
            "",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _uu_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Tuulipuistot"
    ws.append(["List of constructed wind farms 1999 - 30.6.2026"])
    ws.append(
        [
            "Tuulipuisto / Wind Farm",
            "Valmistunut / Online in",
            "Voimaloita WTG",
            "Teho / Capacity (MW)",
            "Omistaja / Wind Farm Owner",
        ]
    )
    ws.append(["Valmistuneet / came online 2025:", None, "13", "80.6", None])
    ws.append(["Eurajoki, Luvia", "2025", "13", "80.6", "Gigawatti", "Vestas"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_registry__energiavirasto_wind_filter() -> None:
    frame = parse_energiavirasto_wind(_ev_xlsx_bytes())
    assert frame.height == 1
    assert frame["source_name"][0] == "Testituulivoima"
    assert frame["capacity_mw"][0] == pytest.approx(45.5)


def test_registry__uusiutuvat_parses_farm_rows() -> None:
    frame = parse_uusiutuvat_operating(_uu_xlsx_bytes())
    assert frame.height == 1
    assert frame["source_name"][0] == "Eurajoki, Luvia"
    assert frame["capacity_mw"][0] == pytest.approx(80.6)
    assert frame["online_year"][0] == 2025


def test_registry__merge_pairs_name_capacity_and_municipality() -> None:
    from tuulivahti.config import RegistryConfig
    from tuulivahti.registry.match import merge_registry_sources

    ev = pl.DataFrame(
        {
            "source": ["energiavirasto"],
            "source_name": ["Luvia"],
            "company": ["Oy"],
            "municipality": ["Eurajoki"],
            "location_text": ["Luvia"],
            "capacity_mw": [80.6],
            "plant_type": ["Tuulivoima"],
            "main_fuel": ["Tuuli"],
            "online_year": [None],
            "wtg_count": [None],
            "owner": [None],
            "turbine_manufacturer": [None],
        }
    )
    uu = pl.DataFrame(
        {
            "source": ["suomen_uusiutuvat"],
            "source_name": ["Eurajoki, Luvia"],
            "company": [None],
            "municipality": [None],
            "location_text": ["Eurajoki, Luvia"],
            "capacity_mw": [80.6],
            "plant_type": ["wind"],
            "main_fuel": ["wind"],
            "online_year": [2025],
            "wtg_count": [13],
            "owner": ["Gigawatti"],
            "turbine_manufacturer": ["Vestas"],
        }
    )
    parks, report = merge_registry_sources(ev, uu, RegistryConfig())
    assert report.matched == 1
    assert report.uu_only == 0
    assert report.ev_only == 0
    row = parks.row(0, named=True)
    assert row["match_status"] == "matched"
    assert row["park_id"]
    assert row["owner"] == "Gigawatti"


def test_registry__build_snapshot_writes_parquet(tmp_path: Path) -> None:
    from tuulivahti.config import RegistryConfig
    from tuulivahti.registry.build import build_registry_snapshot

    result = build_registry_snapshot(
        tmp_path,
        RegistryConfig(),
        ev_bytes=_ev_xlsx_bytes(),
        uu_bytes=_uu_xlsx_bytes(),
        energiavirasto_url="file://test",
    )
    assert result.output_path.is_file()
    assert result.report_path.is_file()
    loaded = pl.read_parquet(result.output_path)
    assert loaded.height == 2
    assert "park_id" in loaded.columns
    assert result.ev_only == 1
    assert result.uu_only == 1
