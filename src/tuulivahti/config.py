"""Project paths and environment handling.

Purpose: resolve where data, cache, reports and config live, reading `VAHTI_DATA_DIR` and
`VAHTI_CACHE_DIR` from the real environment first and from the project's `.env` second.
Inputs: project root directory; environment variables; optional `<root>/.env`.
Outputs: `ProjectPaths` (absolute paths) and `read_env()` (a plain dict; nothing is written to
`os.environ`, and credentials are never logged).
Explained in: docs/architecture.md (Storage) and docs/sources.md (credentials come from `.env`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel

DEFAULT_DATA_DIR = "data"
DEFAULT_CACHE_DIR = "cache"
DEFAULT_REPORTS_DIR = "reports"
DEFAULT_CONFIG_DIR = "config"


class ProjectPaths(BaseModel):
    """Absolute directories used by the project."""

    root: Path
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    reports_dir: Path


def read_env(root: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Merge `<root>/.env` with the environment; real environment variables win."""
    values: dict[str, str] = {k: v for k, v in dotenv_values(root / ".env").items() if v}
    values.update(os.environ if environ is None else environ)
    return values


def _resolve(root: Path, value: str | None, default: str) -> Path:
    path = Path(value.strip() if value and value.strip() else default).expanduser()
    return path if path.is_absolute() else (root / path).resolve()


def resolve_paths(root: Path, env: Mapping[str, str] | None = None) -> ProjectPaths:
    """Resolve project directories; relative values are relative to `root`."""
    root = root.resolve()
    env = read_env(root) if env is None else env
    return ProjectPaths(
        root=root,
        config_dir=root / DEFAULT_CONFIG_DIR,
        data_dir=_resolve(root, env.get("VAHTI_DATA_DIR"), DEFAULT_DATA_DIR),
        cache_dir=_resolve(root, env.get("VAHTI_CACHE_DIR"), DEFAULT_CACHE_DIR),
        reports_dir=root / DEFAULT_REPORTS_DIR,
    )
