"""Plugin registry: which sources can run with the credentials at hand.

Purpose: `vahti update` and `vahti backfill` ask for the plugin of each catalogue source; a source
without credentials or without an implementation is reported, not fatal, so other sources keep
running ("Ask, don't guess": missing keys are surfaced to the user).
Inputs: the catalogue, environment values (from `.env`), the data directory.
Outputs: `Plugins` with the usable plugins and a reason per unavailable source.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tuulivahti.data.catalog import Catalog
from tuulivahti.sources.base import LicenceInfo, SourcePlugin
from tuulivahti.sources.entsoe import ENTSOE_LICENCE, EntsoeClient, EntsoePlugin
from tuulivahti.sources.fingrid import FINGRID_LICENCE, FingridClient, FingridPlugin


@dataclass
class Plugins:
    available: dict[str, SourcePlugin] = field(default_factory=dict)
    unavailable: dict[str, str] = field(default_factory=dict)  # source -> reason


def _fingrid(catalog: Catalog, env: Mapping[str, str], state_dir: Path) -> SourcePlugin:
    if not env.get("FINGRID_API_KEY", "").strip():
        raise LookupError("FINGRID_API_KEY is not set (add it to .env)")
    return FingridPlugin(catalog, FingridClient.from_env(env, state_dir))


def _entsoe(catalog: Catalog, env: Mapping[str, str], state_dir: Path) -> SourcePlugin:
    if not env.get("ENTSOE_TOKEN", "").strip():
        raise LookupError("ENTSOE_TOKEN is not set (add it to .env)")
    return EntsoePlugin(catalog, EntsoeClient.from_env(env, state_dir))


FACTORIES: dict[str, Callable[[Catalog, Mapping[str, str], Path], SourcePlugin]] = {
    "fingrid": _fingrid,
    "entsoe": _entsoe,
}


#: Licence terms per source, available without credentials (used by `vahti attribution`).
LICENCES: dict[str, LicenceInfo] = {"fingrid": FINGRID_LICENCE, "entsoe": ENTSOE_LICENCE}


def build_plugins(catalog: Catalog, env: Mapping[str, str], state_dir: Path) -> Plugins:
    """Create the plugin of every source used by the catalogue, or record why it is missing."""
    result = Plugins()
    for source in sorted({entry.source for entry in catalog}):
        factory = FACTORIES.get(source)
        if factory is None:
            result.unavailable[source] = f"no plugin implemented for source '{source}' yet"
            continue
        try:
            result.available[source] = factory(catalog, env, state_dir)
        except LookupError as exc:
            result.unavailable[source] = str(exc)
    return result
