"""EUMETSAT Data Tailor fetch for MTG FCI L1c crops (M2).

Purpose: download the latest FDHSI product cropped to the Finland ROI via Tailor.
Inputs: `FciConfig`, EUMETSAT credentials.
Outputs: path to a netCDF file under the configured data directory.
Reference: spikes/v5d_fci_crop_probe.py and docs/verification.md (V5d).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import eumdac
from eumdac.tailor_models import Chain

from tuulivahti.config import FciConfig

log = logging.getLogger("tuulivahti.fci")


@dataclass(frozen=True)
class TailorCropResult:
    path: Path
    collection_id: str
    product_id: str
    sensing_start_utc: datetime | None
    download_bytes: int
    filter_id: str


def _wait_job(job: eumdac.customisation.Customisation, timeout_s: float) -> None:
    deadline = time.time() + timeout_s
    while job.status not in ("DONE", "FAILED", "KILLED") and time.time() < deadline:
        time.sleep(5)
    if job.status != "DONE":
        tail = job.logfile[-1500:] if job.status == "FAILED" else ""
        msg = f"tailor job {job} ended {job.status}: {tail}"
        raise RuntimeError(msg)


def download_tailor_crop(
    *,
    token: eumdac.AccessToken,
    cfg: FciConfig,
    dest: Path,
    timeout_s: float | None = None,
) -> TailorCropResult:
    """Run Tailor on the newest product in the search window and write netCDF to `dest`."""
    timeout = timeout_s if timeout_s is not None else cfg.tailor_timeout_s
    store = eumdac.DataStore(token)
    tailor = eumdac.DataTailor(token)
    end = datetime.now(UTC)
    since = end - timedelta(hours=cfg.search_hours)
    coll = store.get_collection(cfg.collection_id)
    product = next(iter(coll.search(dtstart=since, dtend=end)), None)
    if product is None:
        msg = f"no FCI product in {cfg.collection_id} for last {cfg.search_hours}h"
        raise RuntimeError(msg)
    roi = {
        "name": "tuulivahti_fi",
        "NSWE": list(cfg.roi_nswe),
    }
    filt = tailor.filters.read(cfg.tailor_filter_id)
    chain = Chain(
        product=cfg.tailor_product,
        format="netcdf4",
        name="tuulivahti_fci_crop",
        roi=roi,
        filter=filt,
    )
    job = tailor.new_customisation(product, chain)
    try:
        _wait_job(job, timeout)
        output_name = next(iter(job.outputs))
        total = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with job.stream_output_iter_content(output_name) as chunks, dest.open("wb") as handle:
            for chunk in chunks:
                handle.write(chunk)
                total += len(chunk)
    finally:
        job.delete()
    sensing = getattr(product, "sensing_start", None)
    if sensing is not None and sensing.tzinfo is None:
        sensing = sensing.replace(tzinfo=UTC)
    return TailorCropResult(
        path=dest,
        collection_id=cfg.collection_id,
        product_id=str(product),
        sensing_start_utc=sensing,
        download_bytes=total,
        filter_id=cfg.tailor_filter_id,
    )
