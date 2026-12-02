"""Checkpoints for long backfills: remember the last completed chunk per series.

Purpose: a backfill that stops (daily budget, error, reboot) must resume from the last completed
chunk instead of starting over or leaving silent gaps.
Inputs: a directory (inside the data directory's `state/`), a series key, a UTC time.
Outputs: one small JSON file per key holding `completed_until_utc`, the exclusive end of the
last chunk that was fetched and stored. Written atomically.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path


class Checkpoints:
    """Per-key resume points for backfills."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> datetime | None:
        try:
            raw = json.loads(self._path(key).read_text())
            return datetime.fromisoformat(raw["completed_until_utc"]).astimezone(UTC)
        except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError):
            return None

    def set(self, key: str, completed_until: datetime) -> None:
        if completed_until.tzinfo is None:
            raise ValueError("checkpoint time must be timezone-aware")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        payload = {
            "key": key,
            "completed_until_utc": completed_until.astimezone(UTC).isoformat(),
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }
        tmp.write_text(json.dumps(payload))
        os.replace(tmp, path)

    def clear(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
