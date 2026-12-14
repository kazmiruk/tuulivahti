"""Energy Authority (Energiavirasto) power plant register — wind rows only.

Purpose: parse the public XLSX (Finnish `suomi` sheet) into a normalized polars frame.
Inputs: raw XLSX bytes (not stored in git).
Outputs: wind parks with capacity in MW and location text fields (no coordinates in register).
Reference: docs/verification.md (V10), openspec/changes/m1-weather-and-fleet/design.md (D3).
"""

from __future__ import annotations

import io

import polars as pl

EV_SHEET = "suomi"
EV_HEADER_ROW = 1  # 0-based; Excel row 2 holds column titles (V10)
CAPACITY_COL = "Tunti, yhteensä, MW"
NAME_COL = "Voimalaitoksen nimi"
TYPE_COL = "Laitoksen tyyppi"
FUEL_COL = "Pääpolttoaine"


def _is_wind_expr() -> pl.Expr:
    type_l = pl.col(TYPE_COL).cast(pl.String).str.to_lowercase()
    fuel_l = pl.col(FUEL_COL).cast(pl.String).str.to_lowercase()
    return type_l.str.contains("tuuli") | fuel_l.str.contains("tuuli") | fuel_l.str.contains("wind")


def parse_energiavirasto_wind(xlsx: bytes) -> pl.DataFrame:
    """Return wind plants from the Energiavirasto register file."""
    raw = pl.read_excel(
        io.BytesIO(xlsx),
        sheet_name=EV_SHEET,
        engine="calamine",
        read_options={"header_row": EV_HEADER_ROW},
    )
    wind = raw.filter(_is_wind_expr())
    return wind.select(
        pl.lit("energiavirasto").alias("source"),
        pl.col(NAME_COL).cast(pl.String).str.strip_chars().alias("source_name"),
        pl.col("Yritys").cast(pl.String).str.strip_chars().alias("company"),
        pl.col("Postitoimipaikka").cast(pl.String).str.strip_chars().alias("municipality"),
        pl.col("Laitospaikka").cast(pl.String).str.strip_chars().alias("location_text"),
        pl.col(CAPACITY_COL).cast(pl.Float64, strict=False).alias("capacity_mw"),
        pl.col(TYPE_COL).cast(pl.String).str.strip_chars().alias("plant_type"),
        pl.col(FUEL_COL).cast(pl.String).str.strip_chars().alias("main_fuel"),
    ).filter(pl.col("source_name").is_not_null() & (pl.col("source_name") != ""))
