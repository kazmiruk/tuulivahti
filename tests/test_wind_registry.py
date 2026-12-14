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
    loaded = pl.read_parquet(result.output_path)
    assert loaded.height == 2
    assert set(loaded["source"].unique().to_list()) == {"energiavirasto", "suomen_uusiutuvat"}
