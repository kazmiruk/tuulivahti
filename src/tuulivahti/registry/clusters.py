"""Wind cluster assignment (capacity-weighted k-means, fixed centroids in config).

Reference: openspec/changes/m1-weather-and-fleet/explainer.md (registry and clusters).
"""

from __future__ import annotations

import numpy as np
import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from tuulivahti.registry.geocode import geocode_parks


class ClusterDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    label: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=360)


class ClustersConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    n_clusters: int = Field(default=12, ge=1, le=30)
    clusters: list[ClusterDef] = []


def _haversine_km(lat1: float, lon1: float, lat2: np.ndarray, lon2: np.ndarray) -> np.ndarray:
    r = 6371.0
    phi1, phi2 = np.radians(lat1), np.radians(lat2)
    dphi = np.radians(lat2 - lat1)
    dlam = np.radians(lon2 - lon1)
    a = np.sin(dphi / 2) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlam / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def weighted_kmeans(
    points: np.ndarray,
    weights: np.ndarray,
    init_centroids: np.ndarray,
    *,
    max_iter: int = 50,
) -> np.ndarray:
    """Capacity-weighted k-means; returns refined centroids (lat/lon)."""
    centroids = init_centroids.astype(float).copy()
    w = np.maximum(weights, 1e-6)
    for _ in range(max_iter):
        labels = assign_nearest_centroids(points[:, 0], points[:, 1], centroids)
        new_centroids = centroids.copy()
        for j in range(centroids.shape[0]):
            mask = labels == j
            if not np.any(mask):
                continue
            wj = w[mask]
            new_centroids[j, 0] = np.average(points[mask, 0], weights=wj)
            new_centroids[j, 1] = np.average(points[mask, 1], weights=wj)
        if np.allclose(new_centroids, centroids):
            break
        centroids = new_centroids
    return centroids


def assign_nearest_centroids(
    lat: np.ndarray | float,
    lon: np.ndarray | float,
    centroids: np.ndarray,
) -> np.ndarray:
    lat_a = np.atleast_1d(lat).astype(float)
    lon_a = np.atleast_1d(lon).astype(float)
    labels = np.zeros(len(lat_a), dtype=int)
    for j, (clat, clon) in enumerate(centroids):
        dist = _haversine_km(clat, clon, lat_a, lon_a)
        if j == 0:
            best = dist
            labels[:] = 0
        else:
            better = dist < best
            labels = np.where(better, j, labels)
            best = np.minimum(best, dist)
    return labels


def refine_cluster_centroids(parks: pl.DataFrame, cfg: ClustersConfig) -> ClustersConfig:
    """One-shot weighted k-means from geocoded parks; keeps cluster ids, updates lat/lon."""
    coded = geocode_parks(parks)
    usable = coded.filter(pl.col("geocode_quality") != "missing")
    if usable.is_empty() or not cfg.clusters:
        return cfg
    init = np.array([[c.lat, c.lon] for c in cfg.clusters])
    pts = usable.select("lat", "lon").to_numpy()
    weights = usable["capacity_mw"].fill_null(1.0).to_numpy()
    refined = weighted_kmeans(pts, weights, init)
    updated = [
        cluster.model_copy(update={"lat": float(refined[i, 0]), "lon": float(refined[i, 1])})
        for i, cluster in enumerate(cfg.clusters)
    ]
    return cfg.model_copy(update={"clusters": updated})


def assign_clusters(parks: pl.DataFrame, cfg: ClustersConfig) -> pl.DataFrame:
    coded = geocode_parks(parks)
    if not cfg.clusters:
        return coded.with_columns(
            pl.lit(None).cast(pl.String).alias("cluster_id"),
            pl.lit(None).cast(pl.String).alias("cluster_label"),
        )
    centroids = np.array([[c.lat, c.lon] for c in cfg.clusters])
    ids = [c.id for c in cfg.clusters]
    labels = [c.label for c in cfg.clusters]
    cluster_ids: list[str | None] = []
    cluster_names: list[str | None] = []
    for row in coded.iter_rows(named=True):
        lat, lon = row.get("lat"), row.get("lon")
        if lat is None or lon is None:
            cluster_ids.append(None)
            cluster_names.append(None)
            continue
        idx = int(assign_nearest_centroids(lat, lon, centroids)[0])
        cluster_ids.append(ids[idx])
        cluster_names.append(labels[idx])
    return coded.with_columns(
        pl.Series("cluster_id", cluster_ids),
        pl.Series("cluster_label", cluster_names),
    )


def cluster_capacity_table(parks: pl.DataFrame) -> pl.DataFrame:
    frame = parks.filter(pl.col("cluster_id").is_not_null())
    if frame.is_empty():
        return pl.DataFrame(
            schema={
                "cluster_id": pl.String,
                "cluster_label": pl.String,
                "capacity_mw": pl.Float64,
                "park_count": pl.UInt32,
            }
        )
    if "cluster_label" not in frame.columns:
        frame = frame.with_columns(pl.col("cluster_id").alias("cluster_label"))
    return (
        frame.group_by("cluster_id", "cluster_label")
        .agg(
            pl.col("capacity_mw").sum().alias("capacity_mw"),
            pl.len().alias("park_count"),
        )
        .sort("capacity_mw", descending=True)
    )
