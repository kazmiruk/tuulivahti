"""Spike V16: publication lag of Fingrid actual production (datasets 75 and 181).

Purpose: measure how long after the end of an interval its value is available through the API,
so the as-of guard can use a realistic `observation_lag`.
Inputs: FINGRID_API_KEY from `.env`; goes through the shared rate limiter (1 request / 2 s).
Outputs: spikes/output/v16_actual_lag.jsonl, one line per sample and dataset with the fetch time,
the newest interval end seen and the lag in seconds; a summary is printed at the end.
Usage: python spikes/v16_actual_lag.py [samples] [seconds-between-samples]
Reference: docs/verification.md (V16).
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tuulivahti.config import read_env, resolve_paths
from tuulivahti.sources.fingrid import FingridClient

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "spikes" / "output" / "v16_actual_lag.jsonl"
DATASETS = {"wind_actual_15m": "75", "wind_actual_3m": "181"}


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def main() -> None:
    samples = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    pause = float(sys.argv[2]) if len(sys.argv) > 2 else 90.0
    paths = resolve_paths(ROOT)
    client = FingridClient.from_env(read_env(ROOT), paths.data_dir / "state")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    lags: dict[str, list[float]] = {key: [] for key in DATASETS}
    for number in range(samples):
        for key, dataset in DATASETS.items():
            fetched = datetime.now(UTC)
            rows = client.dataset_rows(dataset, fetched - timedelta(hours=2), fetched)
            if not rows:
                continue
            newest_end = max(parse(row["endTime"]) for row in rows)
            lag = (fetched - newest_end).total_seconds()
            lags[key].append(lag)
            with OUTPUT.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "key": key,
                            "fetched_at": fetched.isoformat(),
                            "newest_end": newest_end.isoformat(),
                            "lag_s": lag,
                        }
                    )
                    + "\n"
                )
        if number + 1 < samples:
            time.sleep(pause)
    for key, values in lags.items():
        if values:
            print(
                key,
                f"samples={len(values)}",
                f"median={statistics.median(values):.0f}s",
                f"max={max(values):.0f}s",
                f"min={min(values):.0f}s",
            )


if __name__ == "__main__":
    main()
