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

from tuulivahti.config import (
    ProjectPaths,
    load_amv_config,
    load_ecmwf_config,
    load_era5_config,
    load_esett_config,
    load_fmi_config,
)
from tuulivahti.data.catalog import Catalog
from tuulivahti.data.vectors import VectorStore
from tuulivahti.registry.parks import RegistrySnapshotMissing, latest_wind_parks
from tuulivahti.sources.base import LicenceInfo, SourcePlugin
from tuulivahti.sources.ecmwf import ECMWF_LICENCE, EcmwfClient, EcmwfPlugin, ecmwf_limiter
from tuulivahti.sources.entsoe import ENTSOE_LICENCE, EntsoeClient, EntsoePlugin
from tuulivahti.sources.era5 import CDS_LICENCE, Era5Plugin, cds_client_from_env
from tuulivahti.sources.esett import (
    ESETT_LICENCE,
    EsettClient,
    EsettPlugin,
    esett_limiter,
)
from tuulivahti.sources.eumetsat import EUMETSAT_LICENCE, EumdacClient, EumetsatPlugin
from tuulivahti.sources.fingrid import FINGRID_LICENCE, FingridClient, FingridPlugin
from tuulivahti.sources.fmi import FMI_LICENCE, FmiClient, FmiPlugin, fmi_limiter


@dataclass
class Plugins:
    available: dict[str, SourcePlugin] = field(default_factory=dict)
    unavailable: dict[str, str] = field(default_factory=dict)  # source -> reason


def _fingrid(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if not env.get("FINGRID_API_KEY", "").strip():
        raise LookupError("FINGRID_API_KEY is not set (add it to .env)")
    return FingridPlugin(catalog, FingridClient.from_env(env, state_dir))


def _entsoe(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if not env.get("ENTSOE_TOKEN", "").strip():
        raise LookupError("ENTSOE_TOKEN is not set (add it to .env)")
    return EntsoePlugin(catalog, EntsoeClient.from_env(env, state_dir))


def _ecmwf(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if paths is None:
        raise LookupError("project paths are unknown (ecmwf needs config/ and the cache directory)")
    cfg = load_ecmwf_config(paths.config_dir / "ecmwf.yaml")
    if not cfg.points:
        raise LookupError("config/ecmwf.yaml lists no sampling points")
    return EcmwfPlugin(
        catalog, EcmwfClient(cfg, ecmwf_limiter(state_dir, cfg)), cfg, paths.cache_dir
    )


def _fmi(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if paths is None:
        raise LookupError("project paths are unknown (fmi needs config/)")
    cfg = load_fmi_config(paths.config_dir / "fmi.yaml")
    if not cfg.stations:
        raise LookupError("config/fmi.yaml lists no stations")
    surface = load_ecmwf_config(paths.config_dir / "ecmwf.yaml")
    return FmiPlugin(
        catalog,
        FmiClient(fmi_limiter(state_dir)),
        cfg,
        points=surface.points,
        meps_cache=paths.cache_dir / "fmi_meps",
    )


def _cds(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if paths is None:
        raise LookupError("project paths are unknown (cds needs config/ and the cache directory)")
    try:
        parks = latest_wind_parks(paths.data_dir / "registry")
    except RegistrySnapshotMissing as exc:
        raise LookupError(f"{exc}; run `vahti registry build`") from exc
    cfg = load_era5_config(paths.config_dir / "era5.yaml")
    client = cds_client_from_env(env, paths.cache_dir)
    return Era5Plugin(catalog, client, cfg, parks)


def _esett(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if paths is None:
        raise LookupError("project paths are unknown (esett needs config/)")
    cfg = load_esett_config(paths.config_dir / "esett.yaml")
    return EsettPlugin(
        catalog,
        EsettClient(cfg, esett_limiter(state_dir, min_interval_s=cfg.min_interval_s)),
    )


def _eumetsat(
    catalog: Catalog, env: Mapping[str, str], state_dir: Path, paths: ProjectPaths | None
) -> SourcePlugin:
    if not env.get("EUMETSAT_KEY", "").strip() or not env.get("EUMETSAT_SECRET", "").strip():
        raise LookupError("EUMETSAT_KEY and EUMETSAT_SECRET are not set (add them to .env)")
    if paths is None:
        raise LookupError(
            "project paths are unknown (eumetsat needs config/ and the data directory)"
        )
    cfg = load_amv_config(paths.config_dir / "amv.yaml")
    return EumetsatPlugin(
        catalog,
        EumdacClient.from_env(env, cfg),
        cfg,
        VectorStore(paths.data_dir / "amv"),
        paths.cache_dir / "amv_raw",
    )


FACTORIES: dict[
    str, Callable[[Catalog, Mapping[str, str], Path, ProjectPaths | None], SourcePlugin]
] = {
    "fingrid": _fingrid,
    "entsoe": _entsoe,
    "ecmwf": _ecmwf,
    "fmi": _fmi,
    "cds": _cds,
    "esett": _esett,
    "eumetsat": _eumetsat,
}


#: Licence terms per source, available without credentials (used by `vahti attribution`).
LICENCES: dict[str, LicenceInfo] = {
    "fingrid": FINGRID_LICENCE,
    "entsoe": ENTSOE_LICENCE,
    "ecmwf": ECMWF_LICENCE,
    "fmi": FMI_LICENCE,
    "cds": CDS_LICENCE,
    "esett": ESETT_LICENCE,
    "eumetsat": EUMETSAT_LICENCE,
}


def build_plugins(
    catalog: Catalog,
    env: Mapping[str, str],
    state_dir: Path,
    paths: ProjectPaths | None = None,
) -> Plugins:
    """Create the plugin of every source used by the catalogue, or record why it is missing."""
    result = Plugins()
    for source in sorted({entry.source for entry in catalog if not entry.derived}):
        factory = FACTORIES.get(source)
        if factory is None:
            result.unavailable[source] = f"no plugin implemented for source '{source}' yet"
            continue
        try:
            result.available[source] = factory(catalog, env, state_dir, paths)
        except LookupError as exc:
            result.unavailable[source] = str(exc)
    return result
