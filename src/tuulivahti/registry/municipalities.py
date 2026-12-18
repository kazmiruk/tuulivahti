"""Approximate WGS84 centres for Finnish municipalities (registry geocoding).

Purpose: Energiavirasto rows have no coordinates; map `Postitoimipaikka` to a point for clustering.
Sources: municipal centre coordinates rounded from public map data (not surveyed). Wrong for
border cases; parks without a match keep `geocode_quality=missing`.
Reference: openspec/changes/m1-weather-and-fleet/design.md (D4).
"""

from __future__ import annotations

from tuulivahti.registry.normalize import normalize_text

# lat, lon (approximate administrative centres, one entry per normalised key)
FI_CENTROIDS: dict[str, tuple[float, float]] = {
    "helsinki": (60.17, 24.94),
    "espoo": (60.21, 24.65),
    "kristiinankaupunki": (62.24, 21.58),
    "vaasa": (63.10, 21.62),
    "pori": (61.48, 21.80),
    "raahe": (64.68, 24.48),
    "kalajoki": (64.26, 23.95),
    "oulu": (65.01, 25.47),
    "kemi": (65.74, 24.56),
    "tornio": (65.85, 24.15),
    "simo": (65.67, 24.90),
    "keminmaa": (65.80, 24.55),
    "eurajoki": (61.20, 21.73),
    "luvia": (61.36, 21.63),
    "ulvila": (61.43, 21.88),
    "harjavalta": (61.31, 22.15),
    "nakkila": (61.37, 22.01),
    "kankaanpää": (61.80, 22.39),
    "jämijärvi": (61.82, 22.70),
    "kauhajoki": (62.43, 22.18),
    "seinäjoki": (62.79, 22.84),
    "kurikka": (62.61, 22.41),
    "ilmajoki": (62.73, 22.58),
    "lapua": (62.97, 23.01),
    "ähtäri": (62.55, 24.07),
    "alajärvi": (63.00, 23.82),
    "lappajärvi": (63.20, 23.63),
    "haapajärvi": (63.75, 25.32),
    "ylivieska": (64.07, 24.54),
    "nivala": (63.92, 24.98),
    "haapavesi": (63.75, 25.32),
    "pyhäjärvi": (63.67, 25.90),
    "kajaani": (64.23, 27.73),
    "pieksämäki": (62.30, 27.13),
    "mikkeli": (61.69, 27.27),
    "savonlinna": (61.87, 28.88),
    "parikkala": (61.55, 29.51),
    "imatra": (61.17, 28.77),
    "kotka": (60.47, 26.95),
    "hamina": (60.57, 27.20),
    "kokkola": (63.84, 23.13),
    "luoto": (63.75, 22.88),
    "pedersöre": (63.65, 22.69),
    "mustasaari": (63.20, 21.60),
    "maalahti": (63.04, 21.57),
    "närpiö": (62.47, 21.34),
    "teuva": (62.48, 21.74),
    "isojoki": (62.11, 21.96),
    "karijoki": (62.31, 21.66),
    "merikarvia": (61.86, 21.50),
    "pomarkku": (61.69, 21.87),
    "siikainen": (61.88, 21.82),
    "honkajoki": (61.99, 22.12),
    "huittinen": (61.18, 22.70),
    "säkylä": (61.03, 22.33),
    "eura": (61.13, 22.15),
    "rauma": (61.13, 21.51),
    "kustavi": (60.55, 21.36),
    "taivassalo": (60.56, 21.62),
    "masku": (60.57, 22.10),
    "rusko": (60.54, 22.22),
    "nousiainen": (60.60, 22.08),
    "mynämäki": (60.68, 21.99),
    "vehmaa": (60.69, 21.67),
    "uusikaupunki": (60.80, 21.41),
    "kemiönsaari": (60.16, 22.73),
    "salo": (60.38, 23.13),
    "raisio": (60.48, 22.17),
    "turku": (60.45, 22.27),
    "naantali": (60.47, 22.03),
    "somero": (60.63, 23.53),
    "vihti": (60.42, 24.32),
    "hyvinkää": (60.63, 24.86),
    "jämsä": (61.86, 25.19),
    "vaala": (64.56, 26.84),
    "puolanka": (64.87, 27.67),
    "helene": (60.17, 24.94),  # company field used as municipality in some rows
    "helen": (60.17, 24.94),
}


def municipality_centroid(name: str | None) -> tuple[float, float] | None:
    key = normalize_text(name)
    if not key:
        return None
    if key in FI_CENTROIDS:
        return FI_CENTROIDS[key]
    for token in key.split():
        if token in FI_CENTROIDS:
            return FI_CENTROIDS[token]
    return None
