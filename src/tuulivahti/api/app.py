"""FastAPI application: read-only `/api/v1` over the store and nowcast files, plus the static UI.

Purpose: serve the demo locally (loopback only, no authentication) with the data that exist,
the wind chain, forecasts against actuals, savings and satellite vectors.
Inputs: project paths (data directory); the current time can be injected for tests.
Outputs: JSON responses in column form (epoch-millisecond times) with the attribution of every
source used; errors are generic and carry a request identifier, never environment values.
Explained in: openspec/changes/m6-demo-prototype/specs/demo-api/spec.md.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from tuulivahti import __version__
from tuulivahti.api.access import MAX_POINTS, Access, ApiError, attribution_for
from tuulivahti.config import ProjectPaths
from tuulivahti.sources.registry import LICENCES

log = logging.getLogger("tuulivahti.api")

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

Moment = Annotated[
    datetime | None, Query(description="ISO 8601 with a UTC offset, e.g. 2026-11-01T00:00:00Z")
]


def aware(value: datetime | None) -> datetime | None:
    """Reject naive datetimes (a naive time is a bug) and normalise to UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        raise ApiError("times need a UTC offset (for example ...Z)")
    return value.astimezone(UTC)


def web_dir() -> Path:
    return Path(str(resources.files("tuulivahti") / "web"))


def create_app(paths: ProjectPaths, *, now: Callable[[], datetime] | None = None) -> FastAPI:
    access = Access(paths, now=now or (lambda: datetime.now(UTC)))
    app = FastAPI(
        title="Tuulivahti demo API",
        version=__version__,
        description="Read-only API of the Tuulivahti prototype: wind data, nowcast, savings. "
        "Local use only; no authentication; every response lists the attribution of its sources.",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    api = APIRouter(prefix="/api/v1")

    # ------------------------------------------------------------------ plumbing

    @app.middleware("http")
    async def request_id(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rid = uuid.uuid4().hex[:12]
        request.state.request_id = rid
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001 - last resort, the response must stay generic
            log.exception("request failed", extra={"request_id": rid, "path": request.url.path})
            return JSONResponse(
                {"error": "internal error", "request_id": rid},
                status_code=500,
                headers={"X-Request-ID": rid},
            )
        response.headers["X-Request-ID"] = rid
        return response

    @app.exception_handler(ApiError)
    async def _bad_request(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            {"error": str(exc), "request_id": request.state.request_id}, status_code=400
        )

    @app.exception_handler(LookupError)
    async def _not_found(request: Request, exc: LookupError) -> JSONResponse:
        return JSONResponse(
            {"error": str(exc).strip("'\""), "request_id": request.state.request_id},
            status_code=404,
        )

    # ------------------------------------------------------------------ routes

    @api.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "time_utc": access.now().isoformat(),
            "store_present": access.store.series_dir.is_dir(),
            "nowcast_present": access.has_forecasts(),
        }

    @api.get("/attribution")
    def attribution() -> dict[str, Any]:
        return {"attribution": attribution_for(set(LICENCES))}

    @api.get("/sources")
    def sources() -> dict[str, Any]:
        """Every series with source, licence, covered period, freshness and gaps."""
        return access.sources()

    @api.get("/budget")
    def budget() -> dict[str, Any]:
        """Requests used in the last 24 hours per rate-limited source."""
        return access.request_budget()

    @api.get("/series/{key}")
    def series(
        key: str,
        start: Moment = None,
        end: Moment = None,
        entity: str | None = None,
        as_of: Moment = None,
        max_points: Annotated[int, Query(ge=10, le=MAX_POINTS)] = 2000,
    ) -> dict[str, Any]:
        """Stored rows of one series; `as_of` hides rows that were not yet available then."""
        lo, hi = access.window(aware(start), aware(end), default_days=3)
        return access.series(key, lo, hi, entity=entity, as_of=aware(as_of), max_points=max_points)

    @api.get("/forecast")
    def forecast(
        start: Moment = None,
        end: Moment = None,
        as_of: Moment = None,
        min_lead: Annotated[int, Query(ge=0)] = 0,
        max_lead: Annotated[int, Query(ge=0)] = 360,
    ) -> dict[str, Any]:
        """TV-KF forecasts as of a time: newest issue per target interval, with the replay flag."""
        lo, hi = access.window(aware(start), aware(end), default_days=1)
        if min_lead > max_lead:
            raise ApiError("min_lead must not exceed max_lead")
        return access.forecast(
            lo, hi, as_of=aware(as_of) or access.now(), min_lead=min_lead, max_lead=max_lead
        )

    @api.get("/nowcast/range")
    def nowcast_range() -> dict[str, Any]:
        """Period covered by the stored nowcast."""
        return access.nowcast_range()

    @api.get("/nowcast/latest")
    def nowcast_latest() -> dict[str, Any]:
        """The newest cycle with all leads, the day-ahead forecast and recent production."""
        return access.latest_nowcast()

    @api.get("/nowcast/compare")
    def nowcast_compare(
        start: Moment = None,
        end: Moment = None,
        lead_min: Annotated[int, Query(ge=15, le=360)] = 60,
        as_of: Moment = None,
    ) -> dict[str, Any]:
        """Forecast at one lead against actual production, FG-DA and baselines."""
        lo, hi = access.window(aware(start), aware(end), default_days=7)
        return access.compare(lo, hi, lead_min=lead_min, as_of=aware(as_of) or access.now())

    @api.get("/nowcast/metrics")
    def nowcast_metrics() -> dict[str, Any]:
        """Error by lead against the baselines, from the replay scoring."""
        return access.metrics()

    @api.get("/horizon")
    def horizon(as_of: Moment = None) -> dict[str, Any]:
        """Horizon combination per lead: replay evaluation, weights known at `as_of`, live rows."""
        return access.horizon(aware(as_of) or access.now())

    @api.get("/wind/chain")
    def wind_chain(start: Moment = None, end: Moment = None) -> dict[str, Any]:
        """ECMWF background, effective wind implied by production, corrected wind, production."""
        lo, hi = access.window(aware(start), aware(end), default_days=3)
        return access.wind_chain(lo, hi)

    @api.get("/wind/curve")
    def wind_curve() -> dict[str, Any]:
        """The newest fitted fleet power curve."""
        return access.power_curve()

    @api.get("/savings")
    def savings(
        start: Moment = None,
        end: Moment = None,
        spread: Annotated[list[float] | None, Query()] = None,
        lead_minutes: Annotated[int, Query(ge=0, le=1440)] = 60,
        portfolio: str = "national",
        regime_threshold: Annotated[float, Query(ge=0)] = 10.0,
    ) -> dict[str, Any]:
        """Settlement summary per variant and spread; missing inputs are named, never zeroed."""
        hi = aware(end) or access.now()
        lo = aware(start) or hi - timedelta(days=90)
        if lo >= hi:
            raise ApiError("start must be before end")
        return access.savings(
            lo,
            hi,
            spreads=spread or [0.0, 5.0, 10.0],
            lead_minutes=lead_minutes,
            portfolio=portfolio,
        )

    @api.get("/satellite/coverage")
    def satellite_coverage(start: Moment = None, end: Moment = None) -> dict[str, Any]:
        """Mean accepted vectors per 30-minute slot by hour, per box and layer."""
        lo, hi = access.window(aware(start), aware(end), default_days=7)
        return access.satellite_coverage(lo, hi)

    @api.get("/satellite/gate")
    def satellite_gate() -> dict[str, Any]:
        """Coverage gate: share of slots with enough vectors, and the go / no-go verdict."""
        return access.satellite_gate()

    @api.get("/satellite/departures")
    def satellite_departures(start: Moment = None, end: Moment = None) -> dict[str, Any]:
        """AMV minus ECMWF at the vector's position and pressure, by box and layer."""
        lo, hi = access.window(aware(start), aware(end), default_days=7)
        return access.satellite_departures(lo, hi)

    @api.get("/satellite/slots")
    def satellite_slots(start: Moment = None, end: Moment = None) -> dict[str, Any]:
        lo, hi = access.window(aware(start), aware(end), default_days=3)
        return {"slots_ms": access.satellite_slots(lo, hi)}

    @api.get("/satellite/vectors")
    def satellite_vectors(
        slot: datetime, min_qi: Annotated[float, Query(ge=0, le=100)] = 60.0
    ) -> dict[str, Any]:
        """Accepted vectors of one slot, with counts of rejected ones by reason."""
        moment = aware(slot)
        assert moment is not None
        return access.satellite_vectors(moment, min_qi=min_qi)

    app.include_router(api)
    directory = web_dir()
    if directory.is_dir():
        app.mount("/", StaticFiles(directory=directory, html=True), name="ui")
    return app
