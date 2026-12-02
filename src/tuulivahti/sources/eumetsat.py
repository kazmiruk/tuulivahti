"""EUMETSAT Meteosat-12 FCI atmospheric motion vectors (AMV): client, decoder and source plugin.

Purpose: collect satellite winds over Finland and the upwind area, live and from the archive, with
the time each product became available, so they can be compared with the weather model and, if
they carry signal, used as a second observation in the nowcast (design D10).
Inputs: `config/amv.yaml` (collection, window, boxes, quality limit), `EUMETSAT_KEY` and
`EUMETSAT_SECRET`, the catalogue entries of source `eumetsat` (`source_id` = layer, `low` or `mid`).
Outputs: (1) every decoded vector inside the window at native resolution, one parquet file per
slot in the vector store (`tuulivahti.data.vectors`), written as a side effect of `fetch`;
(2) canonical series rows from `EumetsatPlugin.fetch`: per slot, box and layer the number of
vectors with QI1 at or above the limit (unit `count`). The counts are observations (no issue
time); the availability time of every vector is `ingested_utc` in the vector store.
How: a product is one BUFR file of about 24 MB (whole disc, about 90 messages of 5 000 vectors)
every 30 minutes, available about 29 minutes after the slot. Products are downloaded one at a
time, decoded with ecCodes, cut to the window and deleted; a slot that is already stored is not
downloaded again, so interrupted backfills resume and repeated updates cost one search request.
Explained in: openspec/changes/m6-demo-prototype/design.md (D10) and specs/satellite-winds/spec.md;
facts in docs/sources.md (EUMETSAT) and docs/verification.md (V5a, V5b, V5c).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import polars as pl

from tuulivahti.config import AmvBox, AmvConfig
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.data.vectors import VECTOR_SCHEMA, VectorStore
from tuulivahti.sources.base import (
    AuthenticationError,
    LicenceInfo,
    SnapshotOnly,
    SourceError,
    SourceUnavailable,
)

log = logging.getLogger("tuulivahti.eumetsat")

BUFR_SUFFIX = ".bin"
LAYERS = ("low", "mid")
MISSING_ABOVE = 1.0e9  # BUFR "missing" integers are 2 147 483 647


@dataclass(frozen=True)
class ProductRef:
    """One AMV product as listed by the Data Store."""

    product_id: str
    sensing_start: datetime
    sensing_end: datetime
    ingested: datetime  # time the product was published in the Data Store

    @property
    def slot(self) -> datetime:
        """Nominal time of the product: the centre of its 20-minute sensing period."""
        return self.sensing_start + (self.sensing_end - self.sensing_start) / 2


class AmvClient(Protocol):
    def list_products(self, start: datetime, end: datetime) -> list[ProductRef]:
        """Products whose sensing period intersects `[start, end)`, newest or oldest first."""
        ...

    def download(self, ref: ProductRef, target: Path) -> None:
        """Write the BUFR file of `ref` to `target`."""
        ...


# ---------------------------------------------------------------------------- decoding


def _clean(values: np.ndarray) -> np.ndarray:
    out = values.astype(float)
    out[np.abs(out) >= MISSING_ABOVE] = np.nan
    return out


def decode_bufr(
    path: Path, cfg: AmvConfig, *, product_id: str, slot: datetime, ingested: datetime
) -> pl.DataFrame:
    """Vectors of one product inside the configured window, as a frame in `VECTOR_SCHEMA`.

    Messages that do not carry the required keys are skipped; optional keys (QI2, channel) become
    missing values. Pressure is converted from Pa to hPa. A message that ecCodes cannot unpack
    (some degraded products contain messages with zero subsets) is skipped with a warning; the
    other messages of the product are still used.
    """
    import eccodes as ec

    window = cfg.window
    frames: list[pl.DataFrame] = []
    with Path(path).open("rb") as handle:
        while True:
            message = ec.codes_bufr_new_from_file(handle)
            if message is None:
                break
            try:
                try:
                    ec.codes_set(message, "unpack", 1)
                except Exception as exc:  # ecCodes raises several error types for broken messages
                    log.warning(
                        "skipping an unreadable BUFR message in product %s: %s",
                        product_id,
                        type(exc).__name__,
                    )
                    continue
                frame = _decode_message(ec, message, window, product_id, slot, ingested)
            finally:
                ec.codes_release(message)
            if frame is not None and frame.height:
                frames.append(frame)
    if not frames:
        return pl.DataFrame(schema=VECTOR_SCHEMA)
    return pl.concat(frames)


def _decode_message(
    ec: Any, message: int, window: AmvBox, product_id: str, slot: datetime, ingested: datetime
) -> pl.DataFrame | None:
    def array(key: str) -> np.ndarray | None:
        try:
            return _clean(np.asarray(ec.codes_get_array(message, key)))
        except Exception:  # key absent in this message: eccodes raises several error types
            return None

    lat, lon = array("#1#latitude"), array("#1#longitude")
    if lat is None or lon is None or lat.shape != lon.shape or lat.ndim != 1:
        return None
    n = lat.shape[0]
    keep = (
        (lat >= window.lat[0])
        & (lat <= window.lat[1])
        & (lon >= window.lon[0])
        & (lon <= window.lon[1])
    )
    count = int(keep.sum())
    if count == 0:
        return None

    def column(key: str) -> np.ndarray:
        values = array(key)
        if values is None or values.shape != (n,):
            return np.full(count, np.nan)
        return values[keep]

    channel_values = array("#1#channelNumber")
    channel = (
        int(channel_values[0])
        if channel_values is not None and channel_values.size and np.isfinite(channel_values[0])
        else None
    )
    return pl.DataFrame(
        {
            "slot_utc": [slot] * count,
            "ingested_utc": [ingested] * count,
            "product_id": [product_id] * count,
            "channel": [channel] * count,
            "lat": lat[keep],
            "lon": lon[keep],
            "pressure_hpa": column("#1#pressure") / 100.0,
            "speed": column("#1#windSpeed"),
            "direction": column("#1#windDirection"),
            "u": column("#1#u"),
            "v": column("#1#v"),
            "qi1": column("#1#percentConfidence"),
            "qi2": column("#2#percentConfidence"),
        },
        schema=VECTOR_SCHEMA,
    )


# ---------------------------------------------------------------------------- counting


def layer_filter(layer: str, cfg: AmvConfig) -> pl.Expr:
    """Rows in a layer: `low` is above the first pressure limit, `mid` between the two limits."""
    upper, lower = cfg.layers_hpa
    pressure = pl.col("pressure_hpa")
    if layer == "low":
        return pressure > upper
    if layer == "mid":
        return (pressure > lower) & (pressure <= upper)
    raise ValueError(f"unknown layer '{layer}' (expected one of {LAYERS})")


def box_filter(box: AmvBox) -> pl.Expr:
    return pl.col("lat").is_between(box.lat[0], box.lat[1]) & pl.col("lon").is_between(
        box.lon[0], box.lon[1]
    )


def count_vectors(vectors: pl.DataFrame, layer: str, cfg: AmvConfig) -> dict[str, int]:
    """Vectors per box in a layer with QI1 at or above the limit (NaN quality is not counted)."""
    usable = vectors.filter(layer_filter(layer, cfg) & (pl.col("qi1") >= cfg.qi_min))
    return {name: int(usable.filter(box_filter(box)).height) for name, box in cfg.boxes.items()}


# ---------------------------------------------------------------------------- client


class EumdacClient:
    """Data Store access through `eumdac`, with retries and a pause between downloads."""

    def __init__(
        self,
        key: str,
        secret: str,
        cfg: AmvConfig,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._credentials = (key, secret)
        self._cfg = cfg
        self._sleep = sleep
        self._collection: Any = None
        self._products: dict[str, Any] = {}

    @classmethod
    def from_env(cls, env: Mapping[str, str], cfg: AmvConfig) -> EumdacClient:
        key, secret = env.get("EUMETSAT_KEY", "").strip(), env.get("EUMETSAT_SECRET", "").strip()
        if not key or not secret:
            raise AuthenticationError("EUMETSAT_KEY and EUMETSAT_SECRET are not set")
        return cls(key, secret, cfg)

    def _get_collection(self) -> Any:
        if self._collection is None:
            import eumdac

            token = eumdac.AccessToken(self._credentials)
            self._collection = eumdac.DataStore(token).get_collection(self._cfg.collection)
        return self._collection

    def _retry(self, what: str, action: Callable[[], Any]) -> Any:
        pause = self._cfg.backoff_s
        for attempt in range(1, self._cfg.max_attempts + 1):
            try:
                return action()
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403):
                    raise AuthenticationError(
                        f"EUMETSAT rejected the credentials ({status})"
                    ) from None
                if (
                    not isinstance(exc, OSError | RuntimeError)
                    and "eumdac" not in type(exc).__module__
                ):
                    raise
                if attempt == self._cfg.max_attempts:
                    raise SourceUnavailable(
                        f"{what} failed after {attempt} attempts: {type(exc).__name__}"
                    ) from None
                log.warning("%s failed (%s), retry in %.0f s", what, type(exc).__name__, pause)
                self._sleep(pause)
                pause *= 2
        raise AssertionError("unreachable")  # pragma: no cover

    def list_products(self, start: datetime, end: datetime) -> list[ProductRef]:
        def search() -> list[Any]:
            return list(
                self._get_collection().search(
                    dtstart=start.astimezone(UTC).replace(tzinfo=None),
                    dtend=end.astimezone(UTC).replace(tzinfo=None),
                )
            )

        found = self._retry("product search", search)
        refs: list[ProductRef] = []
        for product in found:
            ref = ProductRef(
                product_id=str(product),
                sensing_start=product.sensing_start.replace(tzinfo=UTC),
                sensing_end=product.sensing_end.replace(tzinfo=UTC),
                ingested=product.ingested.replace(tzinfo=UTC),
            )
            self._products[ref.product_id] = product
            refs.append(ref)
        return sorted(refs, key=lambda ref: ref.sensing_start)

    def download(self, ref: ProductRef, target: Path) -> None:
        product = self._products.get(ref.product_id)
        if product is None:
            raise SourceError(f"product {ref.product_id} was not listed in this session")

        def fetch() -> None:
            entry = next(name for name in product.entries if name.endswith(BUFR_SUFFIX))
            tmp = target.with_name(target.name + ".part")
            with product.open(entry=entry) as source, tmp.open("wb") as sink:
                while chunk := source.read(1 << 20):
                    sink.write(chunk)
            tmp.replace(target)

        self._retry(f"download of {ref.sensing_start:%Y-%m-%d %H:%M}", fetch)
        self._sleep(self._cfg.min_pause_s)


# ---------------------------------------------------------------------------- plugin

EUMETSAT_LICENCE = LicenceInfo(
    source="eumetsat",
    licence='EUMETSAT data policy: "free and unrestricted"; Creative Commons Attribution 4.0',
    url="https://data.eumetsat.int/",
    attribution=(
        "Contains modified EUMETSAT Meteosat-12 FCI AMV data (EO:EUM:DAT:0998), "
        "© EUMETSAT, CC BY 4.0."
    ),
    notes="Vectors are cut to the analysis window; counts per box and layer are derived.",
)


class EumetsatPlugin:
    """Source plugin for the AMV product (catalogue source `eumetsat`)."""

    name = "eumetsat"

    def __init__(
        self,
        catalog: Catalog,
        client: AmvClient,
        cfg: AmvConfig,
        vectors: VectorStore,
        raw_dir: Path,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._entries = {e.key: e for e in catalog if e.source == self.name}
        self._client = client
        self._cfg = cfg
        self._vectors = vectors
        self._raw_dir = Path(raw_dir)
        self._clock = clock

    def licence(self) -> LicenceInfo:
        return EUMETSAT_LICENCE

    def snapshot(self, key: str) -> pl.DataFrame:
        raise SnapshotOnly(f"{key}: AMV products are published once; use fetch")

    def _layer(self, entry: CatalogEntry) -> str:
        if entry.source_id not in LAYERS:
            raise SourceError(f"{entry.key}: source_id must be one of {LAYERS}")
        return entry.source_id

    def ensure_slots(self, start: datetime, end: datetime) -> list[datetime]:
        """Download and store every listed product with its slot in `[start, end)`.

        Returns the stored slots of the window, one product per slot (the earliest published if a
        slot was published twice); the availability time is `ingested_utc` in the vector store.
        """
        listed = self._client.list_products(start - timedelta(minutes=30), end)
        per_slot: dict[datetime, ProductRef] = {}
        for ref in listed:
            if start <= ref.slot < end and (
                ref.slot not in per_slot or ref.ingested < per_slot[ref.slot].ingested
            ):
                per_slot[ref.slot] = ref
        missing = [per_slot[slot] for slot in sorted(per_slot) if not self._vectors.has(slot)]
        self._store_products(missing)
        return sorted(per_slot)

    def _raw_path(self, ref: ProductRef) -> Path:
        return self._raw_dir / f"{ref.slot:%Y%m%dT%H%M}.bin"

    def _store_products(self, refs: list[ProductRef]) -> None:
        """Download in small parallel batches, decode and store one by one in time order.

        If a download fails, the slots before it in the batch are stored first, so a re-run
        resumes at the first product that is not stored.
        """
        if not refs:
            return
        self._raw_dir.mkdir(parents=True, exist_ok=True)
        workers = self._cfg.parallel_downloads
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for begin in range(0, len(refs), workers):
                batch = refs[begin : begin + workers]
                futures = [
                    pool.submit(self._client.download, ref, self._raw_path(ref)) for ref in batch
                ]
                try:
                    for ref, future in zip(batch, futures, strict=True):
                        future.result()
                        self._decode_and_store(ref)
                finally:
                    for ref, future in zip(batch, futures, strict=True):
                        future.cancel()
                        if not future.cancelled():
                            future.exception()  # wait for the download to end, then clean up
                        self._raw_path(ref).unlink(missing_ok=True)

    def _decode_and_store(self, ref: ProductRef) -> None:
        frame = decode_bufr(
            self._raw_path(ref),
            self._cfg,
            product_id=ref.product_id,
            slot=ref.slot,
            ingested=ref.ingested,
        )
        self._vectors.write(ref.slot, frame)
        log.info("stored slot %s vectors=%d", f"{ref.slot:%Y-%m-%d %H:%M}", frame.height)

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        entry = self._entries.get(key)
        if entry is None:
            raise SourceError(f"{key}: not a catalogue series of source {self.name}")
        layer = self._layer(entry)
        ingested_at = self._clock()
        rows: list[dict[str, Any]] = []
        for slot in self.ensure_slots(start, end):
            stored = self._vectors.read_slot(
                slot, columns=["pressure_hpa", "lat", "lon", "qi1", "ingested_utc"]
            )
            for box, count in count_vectors(stored, layer, self._cfg).items():
                rows.append(
                    {
                        "key": entry.key,
                        "entity_id": box,
                        "ts_start_utc": slot,
                        "ts_end_utc": slot + timedelta(minutes=self._cfg.slot_minutes),
                        "value": float(count),
                        "unit": entry.unit,
                        "resolution_s": self._cfg.slot_minutes * 60,
                        "issued_at_utc": None,  # observation; availability is `ingested_utc`
                        "source": self.name,
                        "source_id": entry.source_id,
                        "quality_flag": None,
                        "ingested_at_utc": ingested_at,
                    }
                )
        if not rows:
            return pl.DataFrame(schema=SERIES_SCHEMA)
        return normalize_frame(pl.DataFrame(rows, schema=SERIES_SCHEMA))
