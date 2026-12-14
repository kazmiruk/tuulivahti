"""Record tiny Fingrid responses used as test fixtures (manual run, live API).

Purpose: tests must not call the network; this script captures a few small, real responses once
so that tests can replay them (DST days, resolution switches, a forecast sample).
Inputs: `FINGRID_API_KEY` from `.env`; the list `RECORDINGS` below. Calls go through the shared
rate limiter (<= 1 request per 2 s, daily budget).
Outputs: `tests/fixtures/fingrid/<name>.json` with the request parameters and the data rows only;
no headers, so the key can never be stored. Fingrid Open Data is CC BY 4.0, see
`tests/fixtures/fingrid/README.md`.
Reference: docs/sources.md (Fingrid), M0 task 3.4.

Run: `python tools/record_fingrid_fixtures.py [name ...]`
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from tuulivahti.config import read_env, resolve_paths
from tuulivahti.sources.fingrid import FingridClient

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "fixtures" / "fingrid"


def t(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


# name: (dataset id, start, end, why)
RECORDINGS: dict[str, tuple[str, datetime, datetime, str]] = {
    "wind_75_dst_spring_2026-03-29": (
        "75", t("2026-03-28T22:00:00"), t("2026-03-29T21:00:00"),
        "Helsinki local day 2026-03-29 (clocks forward): 92 quarter-hours",
    ),
    "wind_75_dst_autumn_2026-10-25": (
        "75", t("2026-10-24T21:00:00"), t("2026-10-25T22:00:00"),
        "Helsinki local day 2026-10-25 (clocks back): 100 quarter-hours",
    ),
    "wind_75_resolution_switch_2023-06": (
        "75", t("2023-06-12T00:00:00"), t("2023-06-14T00:00:00"),
        "dataset 75 changes from hourly to 15-minute values (13.06.2023)",
    ),
    "imbalance_319_resolution_switch_2025-03": (
        "319", t("2025-03-18T12:00:00"), t("2025-03-20T00:00:00"),
        "imbalance price changes from hourly to 15-minute values (19.03.2025)",
    ),
    "wind_181_point_samples_2024-04-16": (
        "181", t("2024-04-16T11:30:00"), t("2024-04-16T12:00:00"),
        "dataset 181 changes from instantaneous samples (start == end) to 3-minute intervals",
    ),
}  # fmt: skip


def main(names: list[str]) -> int:
    root = ROOT
    env = read_env(root)
    paths = resolve_paths(root, env)
    client = FingridClient.from_env(env, paths.data_dir / "state")
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (dataset, start, end, why) in RECORDINGS.items():
        if names and name not in names:
            continue
        rows = client.dataset_rows(dataset, start, end)
        payload = {
            "recorded_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "why": why,
            "request": {
                "dataset": dataset,
                "startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "endTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            "data": rows,
        }
        (OUT / f"{name}.json").write_text(json.dumps(payload, indent=0) + "\n")
        print(f"recorded {name}: {len(rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
