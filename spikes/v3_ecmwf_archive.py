"""Spike V3: ECMWF open data on the AWS mirror: archive depth, parameters, object times.

Purpose: decide whether a retrospective (as-of correct) backtest of hub-height wind is possible
from the open-data mirror, and how to date each model run (`issued_at_utc`).
Inputs: public bucket https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com (no key). One request
per second, sequential (the bucket answers HTTP 503 SlowDown to bursts).
Outputs: spikes/output/v3_ecmwf_archive.json with, per probe date: available runs, whether the
0.25 degree `oper` stream holds 10u/10v/100u/100v/2t at step 3 h, the object `LastModified` time
(upload time, used as a conservative availability time) and the size of the GRIB messages.
Reference: docs/verification.md (V3) and docs/sources.md (ECMWF Open Data).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx

BASE = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
OUTPUT = Path(__file__).resolve().parent / "output"
PARAMS = ("10u", "10v", "100u", "100v", "2t")
DATES = [
    "20230601",
    "20231201",
    "20240101",
    "20240301",
    "20240601",
    "20250101",
    "20260101",
    "20261125",
]
DELAY_S = 2.0
STREAMS = ("ifs/0p25/oper", "ifs/0p4-beta/oper")


def get(client: httpx.Client, url: str, **params: str) -> httpx.Response:
    for attempt in range(5):
        response = client.get(url, params=params or None, timeout=30)
        time.sleep(DELAY_S)
        if response.status_code != 503:
            return response
        time.sleep(5 * (attempt + 1))
    return response


def probe(client: httpx.Client, date: str) -> list[dict]:
    results = []
    for stream in STREAMS:
        prefix = f"{date}/00z/{stream}/{date}000000-3h"
        listing = get(client, f"{BASE}/", prefix=prefix, delimiter="/")
        objects = re.findall(
            r"<Key>([^<]+)</Key><LastModified>([^<]+)</LastModified><ETag>[^<]*</ETag>"
            r"<Size>(\d+)</Size>",
            listing.text,
        )
        result: dict = {
            "date": date,
            "stream": stream,
            "listing_status": listing.status_code,
            "objects": objects,
        }
        index_keys = [k for k, _, _ in objects if k.endswith(".index")]
        if index_keys:
            index = get(client, f"{BASE}/{index_keys[0]}")
            result["index_status"] = index.status_code
            entries = []
            for line in index.text.splitlines():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # an error page or a blank line: the status above tells which
            result["messages"] = {
                e["param"]: {"offset": e["_offset"], "length": e["_length"]}
                for e in entries
                if e.get("levtype") == "sfc" and e.get("param") in PARAMS
            }
            result["index_entries"] = len(entries)
        results.append(result)
    return results


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client() as client:
        results = [item for date in DATES for item in probe(client, date)]
    (OUTPUT / "v3_ecmwf_archive.json").write_text(json.dumps(results, indent=2))
    for item in results:
        messages = item.get("messages", {})
        upload = item["objects"][0][1] if item["objects"] else "-"
        print(
            item["date"],
            item["stream"],
            f"status={item['listing_status']}",
            f"objects={len(item['objects'])}",
            "params=" + (",".join(sorted(messages)) or "none"),
            f"uploaded={upload}",
        )


if __name__ == "__main__":
    main()
