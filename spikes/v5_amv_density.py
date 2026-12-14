"""Spike V5a/V5b: density, archive depth and publication time of Meteosat-12 FCI AMVs.

Purpose: decide the go/no-go for satellite winds over Finland
(m2-satellite-inputs design).
Inputs: EUMETSAT_KEY and EUMETSAT_SECRET from `.env`; collection EO:EUM:DAT:0998
(BUFR, ~24 MB per product, one product every 30 min, whole disc).
Outputs: `cache/amv/v5a_<sensing>.parquet` (vectors inside the working window,
ignored by git) and `spikes/output/v5_amv_summary.json` (counts, archive probes,
publication lags).
Usage:
    python spikes/v5_amv_density.py fetch [days] [step]  # every `step`-th product of `days`
    python spikes/v5_amv_density.py probe                # archive depth probes
    python spikes/v5_amv_density.py report               # statistics over the fetched sample
Reference: docs/verification.md (V5a, V5b); docs/sources.md (EUMETSAT).
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import eccodes as ec
import eumdac
import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache" / "amv"
OUT = ROOT / "spikes" / "output" / "v5_amv_summary.json"
COLLECTION = "EO:EUM:DAT:0998"
# Working window kept from every product (wider than the analysis boxes).
WINDOW = {"lat": (45.0, 75.0), "lon": (-15.0, 50.0)}
BOXES = {
    "finland": {"lat": (59.0, 71.0), "lon": (19.0, 32.0)},
    "upwind": {"lat": (55.0, 72.0), "lon": (-10.0, 19.0)},
    "control": {"lat": (50.0, 55.0), "lon": (10.0, 25.0)},
}
MISSING = 2147483647


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"')
    return env


def collection() -> eumdac.collection.Collection:
    env = read_env()
    token = eumdac.AccessToken((env["EUMETSAT_KEY"], env["EUMETSAT_SECRET"]))
    return eumdac.DataStore(token).get_collection(COLLECTION)


def decode(path: Path, ingested: dt.datetime) -> pl.DataFrame:
    frames: list[pl.DataFrame] = []
    with path.open("rb") as handle:
        while True:
            message = ec.codes_bufr_new_from_file(handle)
            if message is None:
                break
            ec.codes_set(message, "unpack", 1)
            lat = ec.codes_get_array(message, "#1#latitude")
            lon = ec.codes_get_array(message, "#1#longitude")
            keep = (
                (lat >= WINDOW["lat"][0])
                & (lat <= WINDOW["lat"][1])
                & (lon >= WINDOW["lon"][0])
                & (lon <= WINDOW["lon"][1])
            )
            if keep.any():
                channel = int(ec.codes_get_array(message, "#1#channelNumber")[0])
                stamp = dt.datetime(
                    int(ec.codes_get(message, "#1#year")),
                    int(ec.codes_get(message, "#1#month")),
                    int(ec.codes_get(message, "#1#day")),
                    int(ec.codes_get(message, "#1#hour")),
                    int(ec.codes_get(message, "#1#minute")),
                    tzinfo=dt.UTC,
                )

                def get(key: str, mask: np.ndarray = keep, message: int = message) -> np.ndarray:
                    values = ec.codes_get_array(message, key)
                    if values.shape != mask.shape:
                        return np.full(int(mask.sum()), np.nan)
                    return values[mask].astype(float)

                frames.append(
                    pl.DataFrame(
                        {
                            "slot_utc": [stamp] * int(keep.sum()),
                            "ingested_utc": [ingested.replace(tzinfo=dt.UTC)] * int(keep.sum()),
                            "channel": [channel] * int(keep.sum()),
                            "lat": lat[keep],
                            "lon": lon[keep],
                            "pressure_hpa": get("#1#pressure") / 100.0,
                            "speed": get("#1#windSpeed"),
                            "direction": get("windDirection"),
                            "u": get("#1#u"),
                            "v": get("#1#v"),
                            "qi1": get("#1#percentConfidence"),
                            "qi2": get("#2#percentConfidence"),
                            "dark": get("dayOrNightQualifier"),
                            "cloud_top_m": get("#1#heightOfTopOfCloud"),
                        }
                    )
                )
            ec.codes_release(message)
    return pl.concat(frames) if frames else pl.DataFrame()


def fetch(days: int, step: int) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    coll = collection()
    end = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    products = sorted(
        coll.search(dtstart=end - dt.timedelta(days=days), dtend=end),
        key=lambda item: item.sensing_start,
    )
    print(f"products in range: {len(products)}; sampling every {step}th", flush=True)
    for product in products[::step]:
        target = CACHE / f"v5a_{product.sensing_start:%Y%m%dT%H%M}.parquet"
        if target.exists():
            continue
        entry = next(name for name in product.entries if name.endswith(".bin"))
        raw = CACHE / "raw.bin"
        with product.open(entry=entry) as source, raw.open("wb") as sink:
            while chunk := source.read(1 << 20):
                sink.write(chunk)
        frame = decode(raw, product.ingested)
        raw.unlink()
        frame.write_parquet(target)
        print(target.name, frame.height, flush=True)


def probe() -> None:
    coll = collection()
    result: dict[str, object] = {}
    for label, start in [
        ("2023-01", "2023-01-10"),
        ("2024-01", "2024-01-10"),
        ("2025-01", "2025-01-10"),
        ("2025-06", "2025-06-10"),
        ("2025-09", "2025-09-10"),
        ("2025-12", "2025-12-10"),
        ("2026-06", "2026-06-10"),
    ]:
        begin = dt.datetime.fromisoformat(start)
        found = list(coll.search(dtstart=begin, dtend=begin + dt.timedelta(days=1)))
        result[label] = len(found)
        print(label, len(found), flush=True)
    summary = json.loads(OUT.read_text()) if OUT.exists() else {}
    summary["archive_probe_products_per_day"] = result
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, indent=2))


def inside(frame: pl.DataFrame, box: dict[str, tuple[float, float]]) -> pl.DataFrame:
    return frame.filter(
        pl.col("lat").is_between(*box["lat"]) & pl.col("lon").is_between(*box["lon"])
    )


def report() -> None:
    files = sorted(CACHE.glob("v5a_*.parquet"))
    frames = [pl.read_parquet(path) for path in files]
    frames = [frame for frame in frames if frame.height]
    data = pl.concat(frames)
    slots = data["slot_utc"].n_unique()
    day_slots = data.filter(pl.col("slot_utc").dt.hour().is_between(8, 14))["slot_utc"].n_unique()
    data = data.with_columns(
        pl.col("pressure_hpa")
        .cut([600, 700, 850], labels=["<600", "600-700", "700-850", ">850"])
        .alias("layer"),
        (pl.col("ingested_utc") - pl.col("slot_utc")).dt.total_minutes().alias("lag_min"),
    )
    summary: dict[str, object] = {"slots_sampled": slots}
    for name, box in BOXES.items():
        part = inside(data, box)
        rows = []  # dark=0 means 08-14 UTC, dark=1 the other hours
        for dark in (0, 1):
            for threshold in (0, 60, 80):
                n_slots = day_slots if dark == 0 else slots - day_slots
                daytime = pl.col("slot_utc").dt.hour().is_between(8, 14)
                selected = part.filter(
                    (daytime if dark == 0 else ~daytime) & (pl.col("qi1") >= threshold)
                )
                per_layer = (
                    selected.group_by("layer").len().sort("layer").to_dicts()
                    if selected.height
                    else []
                )
                rows.append(
                    {
                        "dark": dark,
                        "qi1_min": threshold,
                        "per_slot": round(selected.height / max(n_slots, 1), 1),
                        "per_layer_per_slot": {
                            str(item["layer"]): round(item["len"] / max(n_slots, 1), 1)
                            for item in per_layer
                        },
                    }
                )
        summary[name] = {"total_per_slot": round(part.height / max(slots, 1), 1), "rows": rows}
    # Proxy of the M2 gate: slots with at least 5 vectors (QI >= 60) in layers L (> 850 hPa)
    # or M (600-850 hPa); vectors stand in for 10 km cells. "Day" = 08-14 UTC (early December at
    # 60-70 N); the AMV day/night flag is missing in part of the messages and is not used.
    all_slots = data.select("slot_utc").unique()
    gate: dict[str, object] = {"slots": all_slots.height}
    for label, boxes in {
        "finland": ["finland"],
        "finland_plus_upwind": ["finland", "upwind"],
    }.items():
        near = pl.concat([inside(data, BOXES[name]) for name in boxes])
        usable = near.filter((pl.col("qi1") >= 60) & (pl.col("pressure_hpa") > 600))
        counts = all_slots.join(
            usable.group_by("slot_utc").len(), on="slot_utc", how="left"
        ).with_columns(pl.col("len").fill_null(0), pl.col("slot_utc").dt.hour().alias("hour"))
        day = counts.filter(pl.col("hour").is_between(8, 14))
        night = counts.filter(~pl.col("hour").is_between(8, 14))
        gate[label] = {
            "share_5plus_all": round(float((counts["len"] >= 5).mean()), 3),
            "share_5plus_day": round(float((day["len"] >= 5).mean()), 3),
            "share_5plus_night": round(float((night["len"] >= 5).mean()), 3),
            "median_all": float(counts["len"].median()),
            "median_day": float(day["len"].median()),
            "median_night": float(night["len"].median()),
        }
    summary["gate_proxy"] = gate
    lag = data.select("slot_utc", "ingested_utc", "lag_min").unique()
    summary["publication_lag_min"] = {
        "median": float(lag["lag_min"].median()),
        "max": float(lag["lag_min"].max()),
        "min": float(lag["lag_min"].min()),
    }
    summary["channels"] = {
        str(item["channel"]): item["len"] for item in data.group_by("channel").len().to_dicts()
    }
    previous = json.loads(OUT.read_text()) if OUT.exists() else {}
    previous.update(summary)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(previous, indent=2, default=str))
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "report"
    if command == "fetch":
        fetch(
            int(sys.argv[2]) if len(sys.argv) > 2 else 7,
            int(sys.argv[3]) if len(sys.argv) > 3 else 7,
        )
    elif command == "probe":
        probe()
    else:
        report()
