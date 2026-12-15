"""Wind fleet registry: parsers and snapshot writers (M1 section 5).

Purpose: turn public register spreadsheets into normalized wind-park tables stored under
`data/registry/`. Matching, `park_id`, and clusters are handled in later tasks.
Reference: openspec/changes/m1-weather-and-fleet/explainer.md and docs/sources.md.
"""

from tuulivahti.registry.build import RegistryBuildResult, build_registry_snapshot
from tuulivahti.registry.energiavirasto import parse_energiavirasto_wind
from tuulivahti.registry.match import RegistryMatchReport, merge_registry_sources
from tuulivahti.registry.parks import RegistrySnapshotMissing, geocoded_parks, latest_wind_parks
from tuulivahti.registry.uusiutuvat import parse_uusiutuvat_operating

__all__ = [
    "RegistryBuildResult",
    "RegistryMatchReport",
    "build_registry_snapshot",
    "merge_registry_sources",
    "parse_energiavirasto_wind",
    "parse_uusiutuvat_operating",
    "RegistrySnapshotMissing",
    "geocoded_parks",
    "latest_wind_parks",
]
