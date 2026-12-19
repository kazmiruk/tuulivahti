"""Project initialisation: the directory layout and default files that `vahti init` creates.

Purpose: make a fresh checkout or install ready to run: `config/`, `data/`, `cache/`,
`reports/` and a `.env.example` to copy to `.env`.
Inputs: project root; `VAHTI_DATA_DIR` / `VAHTI_CACHE_DIR` (via `tuulivahti.config`); the
default files packaged in `tuulivahti/defaults/`.
Outputs: `InitResult` listing what was created and what already existed. Existing files are
never overwritten, so running it twice is safe.
Explained in: docs/architecture.md (Storage, CLI) and
openspec/changes/m0-markets-core/tasks.md (task 1.2).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

from tuulivahti.config import ProjectPaths, resolve_paths

# default file packaged in tuulivahti/defaults/  ->  path relative to the project root
DEFAULT_FILES: dict[str, str] = {
    "env.example": ".env.example",
    "catalog.yaml": "config/catalog.yaml",
    "ingest.yaml": "config/ingest.yaml",
    "settle.yaml": "config/settle.yaml",
    "ecmwf.yaml": "config/ecmwf.yaml",
    "ecmwf_grid.yaml": "config/ecmwf_grid.yaml",
    "fmi.yaml": "config/fmi.yaml",
    "era5.yaml": "config/era5.yaml",
    "amv.yaml": "config/amv.yaml",
    "fci.yaml": "config/fci.yaml",
    "nowcast.yaml": "config/nowcast.yaml",
    "levels.yaml": "config/levels.yaml",
    "blend.yaml": "config/blend.yaml",
    "imbalance.yaml": "config/imbalance.yaml",
    "benchmark.yaml": "config/benchmark.yaml",
}


@dataclass
class InitResult:
    created: list[Path] = field(default_factory=list)
    existing: list[Path] = field(default_factory=list)


def _directories(paths: ProjectPaths) -> list[Path]:
    return [paths.config_dir, paths.data_dir, paths.cache_dir, paths.reports_dir]


def init_project(root: Path) -> InitResult:
    """Create the directory layout and default files under `root`; never overwrite."""
    paths = resolve_paths(root)
    result = InitResult()
    for directory in _directories(paths):
        (result.existing if directory.exists() else result.created).append(directory)
        directory.mkdir(parents=True, exist_ok=True)
    defaults = files("tuulivahti") / "defaults"
    for packaged, relative in DEFAULT_FILES.items():
        target = paths.root / relative
        if target.exists():
            result.existing.append(target)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((defaults / packaged).read_text(encoding="utf-8"), encoding="utf-8")
        result.created.append(target)
    return result
