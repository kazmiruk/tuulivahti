"""Suomen Uusiutuvat operating wind farms list.

Purpose: parse the free public Excel (repeating header blocks per commissioning year).
Inputs: raw XLSX bytes.
Outputs: one row per wind farm with capacity; coordinates are not in the 30.6.2026 file (V10).
Reference: docs/sources.md (Wind fleet registry).
"""

from __future__ import annotations

import io
import re

import polars as pl

UU_SHEET = "Tuulipuistot"
HEADER_MARKER = "Tuulipuisto / Wind Farm"
YEAR_HEADER = re.compile(r"^Valmistuneet|came online", re.I)


def parse_uusiutuvat_operating(xlsx: bytes) -> pl.DataFrame:
    """Return operating wind farms from the Suomen Uusiutuvat spreadsheet."""
    raw = pl.read_excel(
        io.BytesIO(xlsx),
        sheet_name=UU_SHEET,
        engine="calamine",
        read_options={"header_row": None},
    )
    rows: list[dict[str, object]] = []
    for row in raw.iter_rows():
        cells = [str(c).strip() if c is not None else "" for c in row]
        if not cells or cells[0] == HEADER_MARKER:
            continue
        if YEAR_HEADER.match(cells[0]):
            continue
        if cells[0].startswith("List of constructed"):
            continue
        year_s = cells[1] if len(cells) > 1 else ""
        cap_s = cells[3] if len(cells) > 3 else ""
        if not year_s.isdigit() or len(year_s) != 4:
            continue
        try:
            capacity_mw = float(cap_s.replace(",", "."))
        except ValueError:
            continue
        wtg_s = cells[2] if len(cells) > 2 else ""
        try:
            wtg_count = int(wtg_s) if wtg_s.isdigit() else None
        except ValueError:
            wtg_count = None
        rows.append(
            {
                "source": "suomen_uusiutuvat",
                "source_name": cells[0],
                "online_year": int(year_s),
                "wtg_count": wtg_count,
                "capacity_mw": capacity_mw,
                "owner": cells[4] if len(cells) > 4 else None,
                "turbine_manufacturer": cells[5] if len(cells) > 5 else None,
                "company": None,
                "municipality": None,
                "location_text": cells[0],
                "plant_type": "wind",
                "main_fuel": "wind",
            }
        )
    if not rows:
        return _empty_uu_frame()
    return pl.DataFrame(rows).with_columns(
        pl.col("owner").cast(pl.String),
        pl.col("turbine_manufacturer").cast(pl.String),
        pl.col("wtg_count").cast(pl.Int32),
    )


def _empty_uu_frame() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "source": pl.String(),
            "source_name": pl.String(),
            "online_year": pl.Int32(),
            "wtg_count": pl.Int32(),
            "capacity_mw": pl.Float64(),
            "owner": pl.String(),
            "turbine_manufacturer": pl.String(),
            "company": pl.String(),
            "municipality": pl.String(),
            "location_text": pl.String(),
            "plant_type": pl.String(),
            "main_fuel": pl.String(),
        }
    )
