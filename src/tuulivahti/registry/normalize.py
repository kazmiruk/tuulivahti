"""Normalise plant names and municipalities for registry matching (M1 design D3).

Reference: openspec/changes/m1-weather-and-fleet/explainer.md (registry and clusters).
"""

from __future__ import annotations

import re
import unicodedata

_STRIP_SUFFIXES = (
    " oy",
    " ab",
    " oyj",
    " ltd",
    " tuulipuisto",
    " wind farm",
    " tuulivoimayhtiö",
    " tuulivoima",
)


def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", text).casefold().strip()
    for suffix in _STRIP_SUFFIXES:
        if folded.endswith(suffix):
            folded = folded[: -len(suffix)].strip()
    folded = re.sub(r"[^\w\säöå-]+", " ", folded, flags=re.UNICODE)
    return re.sub(r"\s+", " ", folded).strip()


def name_tokens(text: str | None) -> set[str]:
    return {tok for tok in normalize_text(text).split() if len(tok) > 1}


def slugify(text: str, *, max_len: int = 40) -> str:
    base = normalize_text(text).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", base)
    base = base.strip("_")
    return (base or "park")[:max_len]


def split_uu_farm_label(label: str) -> tuple[str, str]:
    """Suomen Uusiutuvat rows often look like ``Municipality, Farm name``."""
    if "," not in label:
        return "", label.strip()
    left, right = label.split(",", 1)
    return left.strip(), right.strip()


def uu_compare_label(label: str) -> str:
    municipality, farm = split_uu_farm_label(label)
    if municipality and farm:
        return f"{farm} {municipality}"
    return label.strip()
