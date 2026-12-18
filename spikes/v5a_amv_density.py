#!/usr/bin/env python3
"""V5a: seven days of Meteosat-12 FCI AMVs — density in Finland vs control box.

Purpose: measure vector counts per 30-minute slot, box and layer for the go/no-go gate (M2).
Inputs: EUMETSAT_KEY and EUMETSAT_SECRET in``.env``; ``config/amv.yaml``.
Outputs: ``spikes/output/v5a_amv_density.json`` and a one-line summary on stdout.
Reference: docs/verification.md (V5a); openspec/changes/m2-satellite-inputs/design.md (D4).
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tuulivahti.config import load_amv_config, read_env, resolve_paths  # noqa: E402
from tuulivahti.sources.eumetsat import (  # noqa: E402
    EumdacClient,
    count_vectors,
    decode_bufr,
)

CACHE = ROOT / "cache" / "spike_v5a"
OUT = ROOT / "spikes" / "output" / "v5a_amv_density.json"
DAYS = 7


def _slot_key(slot: datetime, slot_minutes: int) -> datetime:
    minute = (slot.minute // slot_minutes) * slot_minutes
    return slot.replace(minute=minute, second=0, microsecond=0)


def main() -> None:
    paths = resolve_paths(ROOT)
    env = read_env(ROOT)
    cfg = load_amv_config(paths.config_dir / "amv.yaml")
    client = EumdacClient.from_env(env, cfg)
    end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=DAYS)
    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)

    refs = client.list_products(start, end)
    print(f"products listed: {len(refs)} ({start.date()} .. {end.date()})")

    per_slot: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    decoded_products = 0
    for ref in refs:
        path = CACHE / f"{ref.product_id}.bin"
        if not path.is_file() or path.stat().st_size == 0:
            client.download(ref, path)
        frame = decode_bufr(
            path,
            cfg,
            product_id=ref.product_id,
            slot=ref.slot,
            ingested=ref.ingested,
        )
        if frame.is_empty():
            continue
        decoded_products += 1
        slot = _slot_key(ref.slot, cfg.slot_minutes).isoformat()
        low = count_vectors(frame, "low", cfg)
        mid = count_vectors(frame, "mid", cfg)
        per_slot[slot] = {"low": low, "mid": mid, "vectors_in_window": frame.height}

    slots = sorted(per_slot.keys())
    finland_low = [per_slot[s]["low"].get("finland", 0) for s in slots]
    control_low = [per_slot[s]["low"].get("control", 0) for s in slots]
    ratio = sum(finland_low) / sum(control_low) if sum(control_low) > 0 else None
    summary = {
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "products_listed": len(refs),
        "products_decoded": decoded_products,
        "slots": len(slots),
        "finland_low_total": sum(finland_low),
        "control_low_total": sum(control_low),
        "finland_to_control_low_ratio": ratio,
        "per_slot": per_slot,
    }
    OUT.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    msg = f"wrote {OUT}: decoded={decoded_products} slots={len(slots)}"
    if ratio is not None:
        msg += f" FI/control low ratio={ratio:.3f}"
    print(msg)


if __name__ == "__main__":
    main()
