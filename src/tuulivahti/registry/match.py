"""Match Energiavirasto wind rows to Suomen Uusiutuvat farms and assign stable park_id.

Purpose: produce canonical `registry_wind_parks` rows (EV-primary, UU enrichment).
Inputs: aligned parser frames and tolerance settings from `RegistryConfig`.
Outputs: merged polars frame plus a structured unmatched report.
Reference: openspec/changes/m1-weather-and-fleet/design.md (D3).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from tuulivahti.config import RegistryConfig
from tuulivahti.registry.normalize import (
    name_tokens,
    normalize_text,
    slugify,
    split_uu_farm_label,
    uu_compare_label,
)


def token_jaccard(left: str | None, right: str | None) -> float:
    a, b = name_tokens(left), name_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def capacity_close(
    left: float | None,
    right: float | None,
    *,
    rel_tol: float,
    abs_tol_mw: float,
) -> bool:
    if left is None or right is None:
        return False
    diff = abs(left - right)
    return diff <= abs_tol_mw or diff <= rel_tol * max(left, right, 1.0)


def _match_score(
    ev_row: dict[str, object],
    uu_row: dict[str, object],
    cfg: RegistryConfig,
) -> float:
    ev_name = str(ev_row.get("source_name") or "")
    uu_label = str(uu_row.get("source_name") or "")
    uu_mun, _ = split_uu_farm_label(uu_label)
    ev_mun = str(ev_row.get("municipality") or "")
    name_sim = max(
        token_jaccard(ev_name, uu_compare_label(uu_label)),
        token_jaccard(ev_name, uu_label),
    )
    ev_mun_n = normalize_text(ev_mun)
    uu_mun_n = normalize_text(uu_mun)
    mun_sim = 1.0 if ev_mun_n and ev_mun_n == uu_mun_n else 0.0
    cap = capacity_close(
        ev_row.get("capacity_mw"),
        uu_row.get("capacity_mw"),
        rel_tol=cfg.match_capacity_rel_tol,
        abs_tol_mw=cfg.match_capacity_abs_tol_mw,
    )
    cap_sim = 1.0 if cap else 0.0
    return 0.55 * name_sim + 0.25 * mun_sim + 0.20 * cap_sim


def _stable_park_ids(rows: list[dict[str, object]]) -> None:
    rows.sort(
        key=lambda r: (
            str(r.get("source_name") or ""),
            str(r.get("municipality") or ""),
            float(r.get("capacity_mw") or 0.0),
        )
    )
    seen: dict[str, int] = {}
    for row in rows:
        base = slugify(
            f"{normalize_text(str(row.get('source_name') or ''))}"
            f"__{normalize_text(str(row.get('municipality') or ''))}"
        )
        count = seen.get(base, 0) + 1
        seen[base] = count
        row["park_id"] = base if count == 1 else f"{base}_{count}"


@dataclass
class RegistryMatchReport:
    matched: int = 0
    ev_only: int = 0
    uu_only: int = 0
    ev_only_rows: list[dict[str, object]] = field(default_factory=list)
    uu_only_rows: list[dict[str, object]] = field(default_factory=list)
    low_score_pairs: list[dict[str, object]] = field(default_factory=list)


def merge_registry_sources(
    ev: pl.DataFrame,
    uu: pl.DataFrame,
    cfg: RegistryConfig,
) -> tuple[pl.DataFrame, RegistryMatchReport]:
    """Merge EV and UU tables into one row per park with `park_id` and `match_status`."""
    report = RegistryMatchReport()
    ev_rows = ev.to_dicts()
    uu_rows = uu.to_dicts()
    available = list(range(len(uu_rows)))
    merged: list[dict[str, object]] = []

    ev_sorted = sorted(
        ev_rows,
        key=lambda r: float(r.get("capacity_mw") or 0.0),
        reverse=True,
    )
    for ev_row in ev_sorted:
        best_idx: int | None = None
        best_score = -1.0
        for idx in available:
            score = _match_score(ev_row, uu_rows[idx], cfg)
            if score > best_score:
                best_score = score
                best_idx = idx
        park: dict[str, object] = dict(ev_row)
        park["primary_source"] = "energiavirasto"
        paired = False
        if best_idx is not None and best_score >= cfg.match_min_score:
            uu_row = uu_rows[best_idx]
            if capacity_close(
                ev_row.get("capacity_mw"),
                uu_row.get("capacity_mw"),
                rel_tol=cfg.match_capacity_rel_tol,
                abs_tol_mw=cfg.match_capacity_abs_tol_mw,
            ):
                available.remove(best_idx)
                paired = True
                park["match_status"] = "matched"
                park["match_score"] = best_score
                park["uu_source_name"] = uu_row.get("source_name")
                for key in ("online_year", "wtg_count", "owner", "turbine_manufacturer"):
                    if park.get(key) is None and uu_row.get(key) is not None:
                        park[key] = uu_row[key]
                report.matched += 1
        if not paired:
            park["match_status"] = "ev_only"
            park["match_score"] = best_score if best_score >= 0 else None
            park["uu_source_name"] = None
            report.ev_only += 1
            report.ev_only_rows.append(
                {"source_name": ev_row.get("source_name"), "capacity_mw": ev_row.get("capacity_mw")}
            )
        merged.append(park)

    for idx in available:
        uu_row = uu_rows[idx]
        park = dict(uu_row)
        park["primary_source"] = "suomen_uusiutuvat"
        park["match_status"] = "uu_only"
        park["match_score"] = None
        park["uu_source_name"] = uu_row.get("source_name")
        municipality, farm = split_uu_farm_label(str(uu_row.get("source_name") or ""))
        if not park.get("municipality"):
            park["municipality"] = municipality or None
        if farm and not normalize_text(str(park.get("location_text") or "")):
            park["location_text"] = farm
        merged.append(park)
        report.uu_only += 1
        report.uu_only_rows.append(
            {"source_name": uu_row.get("source_name"), "capacity_mw": uu_row.get("capacity_mw")}
        )

    _stable_park_ids(merged)
    columns = [
        "park_id",
        "match_status",
        "match_score",
        "primary_source",
        "source",
        "source_name",
        "uu_source_name",
        "company",
        "municipality",
        "location_text",
        "capacity_mw",
        "plant_type",
        "main_fuel",
        "online_year",
        "wtg_count",
        "owner",
        "turbine_manufacturer",
    ]
    frame = pl.DataFrame(merged)
    for col in columns:
        if col not in frame.columns:
            frame = frame.with_columns(pl.lit(None).alias(col))
    return frame.select(columns), report
