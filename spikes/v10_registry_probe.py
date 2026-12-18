#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx", "openpyxl"]
# ///
"""V10 spike: Energy Authority register and Suomen Uusiutuvat wind list (columns, licence, counts).

Purpose: decide registry primary source, matching fields, and hub-height availability (M1 §5).
Inputs: public HTTPS downloads (no credentials). Register URL is discovered from the Swedish
Toimitusvarmuus page when possible; Suomen Uusiutuvat operating-turbines Excel is public.
Outputs: `spikes/output/v10_registry_probe.json` (git-ignored); no XLSX committed.
Reference: docs/verification.md (V10), docs/sources.md (Wind fleet registry).
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import httpx
from openpyxl import load_workbook

OUTPUT = Path(__file__).resolve().parent / "output"
EV_PAGE = "https://energiavirasto.fi/sv/leveranssakerhet"
UU_OPERATING = "https://suomenuusiutuvat.fi/media/tuotannossa-olevat-tuulivoimalat-30.6.2026.xlsx"


def discover_register_url(client: httpx.Client) -> str:
    html = client.get(EV_PAGE, timeout=60).text
    match = re.search(
        r'href="(/documents/[^"]+voimalaitosrekisteri[^"]+\.xlsx/[^"?]+)',
        html,
        re.IGNORECASE,
    )
    if not match:
        raise SystemExit("Could not find voimalaitosrekisteri .xlsx link on Energiavirasto page")
    return "https://energiavirasto.fi" + match.group(1).split("?")[0]


def find_header_row(ws, scan: int = 40) -> tuple[int, list[str]]:
    """First row with several non-empty cells that look like column titles."""
    for idx, row in enumerate(ws.iter_rows(values_only=True, max_row=scan), start=1):
        cells = [str(c).strip() if c is not None else "" for c in row]
        non_empty = [c for c in cells if c]
        joined = " ".join(non_empty).lower()
        if len(non_empty) < 6:
            continue
        keys = ("mw", "teho", "capacity", "plant", "voimalait", "kunta", "municip")
        if any(k in joined for k in keys):
            return idx, cells
    return 0, []


def sheet_summary(path: Path, sheet_name: str | None = None) -> dict:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb[sheet_name] if sheet_name else wb[wb.sheetnames[0]]
    header_row, columns = find_header_row(ws)
    count = 0
    if header_row:
        for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if idx <= header_row:
                continue
            if any(c is not None and str(c).strip() for c in row):
                count += 1
    wb.close()
    return {
        "sheet": ws.title,
        "header_row": header_row,
        "columns": [c for c in columns if c],
        "data_rows": count,
    }


def classify_energy_authority(summary: dict) -> dict:
    cols_lower = [c.lower() for c in summary["columns"]]
    wind_hints = ("tuuli", "wind", "tuulivoima")
    wind_col = next(
        (c for c in summary["columns"] if any(h in c.lower() for h in wind_hints)),
        None,
    )
    return {
        "likely_wind_type_column": wind_col,
        "has_municipality": any("kunta" in c or "municip" in c for c in cols_lower),
        "has_capacity_mw": any("teho" in c or "mw" in c for c in cols_lower),
        "has_coords": any(
            k in c for c in cols_lower for k in ("lat", "lon", "koord", "sijainti", "aste")
        ),
        "licence_note": (
            "Energiavirasto publishes the register on energiavirasto.fi for public information; "
            "no separate API licence page found (V10). Data from statutory operator notifications; "
            "not separately validated by the authority."
        ),
    }


def classify_uu(summary: dict) -> dict:
    cols_lower = [c.lower() for c in summary["columns"]]
    return {
        "has_hub_height": any("napa" in c or "hub" in c or "korkeus" in c for c in cols_lower),
        "has_coords": any(
            k in c for c in cols_lower for k in ("lat", "lon", "koord", "sijainti", "x", "y")
        ),
        "licence_note": (
            "Free public Excel for operating/dismantled turbines (suomenuusiutuvat.fi); paid list "
            "for planning-stage projects. Coordinate columns expected in the operating list (V10)."
        ),
    }


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    result: dict = {}
    with httpx.Client(follow_redirects=True) as client:
        reg_url = discover_register_url(client)
        result["energiavirasto_register_url"] = reg_url
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            reg_path = Path(tmp.name)
        reg = client.get(reg_url, timeout=120)
        reg.raise_for_status()
        reg_path.write_bytes(reg.content)
        result["energiavirasto_bytes"] = len(reg.content)
        wb = load_workbook(reg_path, read_only=True, data_only=True)
        sheet_summaries = []
        wind_rows = 0
        for name in wb.sheetnames:
            ws = wb[name]
            header_row, columns = find_header_row(ws)
            if not header_row:
                continue
            cols_lower = [c.lower() for c in columns if c]
            type_idxs = [
                i
                for i, c in enumerate(cols_lower)
                if c in {"type", "tyyppi", "laitoksen tyyppi"} or c.endswith("typ")
            ]
            fuel_idxs = [
                i
                for i, c in enumerate(cols_lower)
                if "fuel" in c or "poltto" in c or "bränsle" in c
            ]
            count = 0
            wind_count = 0
            for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if idx <= header_row:
                    continue
                if not any(c is not None and str(c).strip() for c in row):
                    continue
                count += 1
                texts = []
                for i in type_idxs + fuel_idxs:
                    if i < len(row) and row[i] is not None:
                        texts.append(str(row[i]).lower())
                joined = " ".join(texts)
                if "wind" in joined or "tuuli" in joined or "vind" in joined:
                    wind_count += 1
            sheet_summaries.append(
                {
                    "sheet": name,
                    "header_row": header_row,
                    "columns": columns,
                    "data_rows": count,
                    "wind_rows": wind_count,
                }
            )
            wind_rows += wind_count
        wb.close()
        primary = max(sheet_summaries, key=lambda s: s["data_rows"], default={})
        result["energiavirasto_sheets"] = sheet_summaries
        result["energiavirasto_wind_rows_total"] = wind_rows
        result["energiavirasto"] = {**primary, **classify_energy_authority(primary)}
        reg_path.unlink(missing_ok=True)

        result["suomen_uusiutuvat_operating_url"] = UU_OPERATING
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            uu_path = Path(tmp.name)
        uu = client.get(UU_OPERATING, timeout=120)
        uu.raise_for_status()
        uu_path.write_bytes(uu.content)
        result["suomen_uusiutuvat_bytes"] = len(uu.content)
        uu_summary = sheet_summary(uu_path)
        result["suomen_uusiutuvat_operating"] = {**uu_summary, **classify_uu(uu_summary)}
        uu_path.unlink(missing_ok=True)

    out_path = OUTPUT / "v10_registry_probe.json"
    out_path.write_text(json.dumps(result, indent=2))
    ev = result["energiavirasto"]
    uu = result["suomen_uusiutuvat_operating"]
    print(
        f"EV rows={ev['data_rows']} cols={len(ev['columns'])} | "
        f"UU rows={uu['data_rows']} hub={uu['has_hub_height']} coords={uu['has_coords']}"
    )


if __name__ == "__main__":
    main()
