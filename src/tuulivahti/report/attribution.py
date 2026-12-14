"""Attribution file: every source and licence present in the local store.

Purpose: data providers require attribution (Fingrid: CC BY 4.0); the file is generated from what
is actually stored, so it cannot drift from reality, and a source without recorded licence terms
is called out instead of being silently omitted.
Inputs: the store (sources, series, first and last ingestion time) and licence terms per source
(`tuulivahti.sources.registry.LICENCES`).
Outputs: Markdown for `ATTRIBUTION.md`: per source the licence, link, attribution sentence, the
series used and the access dates (first and last ingestion).
Explained in: openspec/changes/m0-markets-core/specs/data-ingestion/spec.md ("Attribution") and
docs/sources.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from tuulivahti.data.store import Store
from tuulivahti.sources.base import LicenceInfo


@dataclass(frozen=True)
class SourceUse:
    source: str
    keys: tuple[str, ...]
    rows: int
    first_access: datetime
    last_access: datetime


def sources_in_store(store: Store) -> list[SourceUse]:
    """Sources with at least one stored row, with their series and access dates."""
    with store.connect() as con:
        rows = con.execute(
            """
            SELECT source, list_sort(list(DISTINCT key)), count(*), min(ingested_at_utc),
                   max(ingested_at_utc)
            FROM series GROUP BY source ORDER BY source
            """
        ).fetchall()
    return [SourceUse(s, tuple(k), n, a, b) for s, k, n, a, b in rows]


def render_attribution(
    uses: list[SourceUse],
    licences: Mapping[str, LicenceInfo],
    *,
    generated_at: datetime | None = None,
) -> str:
    stamp = (generated_at or datetime.now(UTC)).strftime("%Y-%m-%d")
    out = [
        "# Attribution",
        "",
        f"Generated {stamp} from the local data store. The source code is licensed separately "
        "(see `LICENSE`); the data below stays under its providers' terms.",
    ]
    if not uses:
        out += ["", "The store is empty: no sources to attribute yet."]
    for use in uses:
        info = licences.get(use.source)
        out += ["", f"## {use.source}", ""]
        if info is None:
            out.append(
                f"- **Licence terms not recorded for `{use.source}`**: check docs/sources.md and "
                "add them before publishing anything derived from this data."
            )
        else:
            out.append(f"- Licence: [{info.licence}]({info.url})")
            out.append(f"- Attribution: {info.attribution}")
            if info.notes:
                out.append(f"- Notes: {info.notes}")
        out.append(f"- Series used ({len(use.keys)}): " + ", ".join(f"`{k}`" for k in use.keys))
        out.append(
            f"- Accessed: {use.first_access:%Y-%m-%d} to {use.last_access:%Y-%m-%d} "
            f"({use.rows} rows stored)"
        )
    return "\n".join(out) + "\n"
