"""FastAPI app entry point for the ODB GEBCO bathymetry service.

v0.5.3 hardening pass — see specs/v0.5.3_hardening_checklist_v2.md.

The application contract is unchanged from v0.5.2; this version adds:

  * H1  jsonsrc URL fetch hardened (timeout / SSRF guard / no-redirect /
        streamed size cap). Remote URL fetch is opt-in via
        GEBCO_JSONSRC_ALLOW_REMOTE=true; inline JSON/GeoJSON is unaffected.
  * H2  lon / lat finite + range validation (rejects NaN, ±Inf,
        out-of-range values).
  * H3  `mode=lon360` accepts input in [0, 360] (validated first, then
        normalised to [-180, 180] for grid lookup).
  * H4  `mode` tokens parsed once into a frozenset; substring matches
        retired.
  * H5  dead `df1.drop("distance")` code removed; the invariant is now
        asserted inside `polyhandler()`.
  * H6  bbox cell-count caps for line/point and polygon paths; over-cap
        requests return 413 instead of OOMing.
  * H10 dask pool size made env-controlled (`GEBCO_DASK_POOL_SIZE`).
  * H13 structured logging via QueueHandler; one log line per request.

v0.5.7 S1 (security) — every remote `jsonsrc` failure now returns one
fixed 400 body, `{"Error": "jsonsrc could not be retrieved"}`. The
failure class (DNS, SSRF block, redirect, size cap, bad JSON, ...) moves
to the structured log so the endpoint stops working as an internal
hostname oracle. See specs/security/2026-09-22_jsonsrc_ssrf_error_oracle_evidence.md.
"""
import json
import os
import random
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import dask
import numpy as np
import xarray as xr
import zarr
from fastapi import FastAPI, Query, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, ORJSONResponse
from multiprocessing.pool import Pool

# Resolve data/ paths relative to this file, NOT the current working directory.
# Production launchers (gunicorn / pm2) always cd into the repo root so the
# previous "data/..." relative path worked there, but dev2026 verification
# scripts run from outside the repo root and would FileNotFoundError on the
# old path. Anchoring to __file__ is correct in both cases.
_APP_ROOT = Path(__file__).resolve().parent

import src.config as config
from src import api_docs
from src import logger as gebco_logger
from src.geojson_input import is_geojson, parse_lonlat_arrays
from src.jsonsrc import JsonSrcError, RemoteJsonSrcError, is_inline_json, load_jsonsrc
from src.modes import parse_modes
from src.polyhandler import polyhandler
from src.validation import InvalidInput, numarr_query_validator, validate_lonlat
from src.zprofile import BboxTooLarge, zprofile

# v0.5.3 H10 — dask multiprocessing pool is opt-in via env knob; default
# matches v0.5.2 (size 4) to keep behaviour byte-equal at upgrade time.
if config.DASK_POOL_SIZE > 1:
    dask.config.set(pool=Pool(config.DASK_POOL_SIZE))


def generate_custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=config.api_title,
        version=config.api_version,
        description=api_docs.API_DESCRIPTION,
        routes=app.routes,
    )
    if config.api_servers:
        openapi_schema["servers"] = [{"url": url} for url in config.api_servers]
    else:
        openapi_schema.pop("servers", None)
    app.openapi_schema = openapi_schema
    return app.openapi_schema


@asynccontextmanager
async def lifespan(app: FastAPI):
    # v0.5.3 H13: start the structured logger.
    gebco_logger.configure()

    config.ds = xr.open_zarr(
        # Blosc/LZ4 clevel=5 — matches 2023 compressor for read-speed parity.
        # See dev2026/scripts/benchmark_old_new_api.py for the reasoning.
        # Path is anchored to this file's directory (see _APP_ROOT above) so
        # the app works regardless of caller's cwd.
        str(_APP_ROOT / "data" / "GEBCO_2026_sub_ice_topo.zarr"),
        chunks="auto",
        decode_cf=False,
        decode_times=False,
    )
    config.elev_zarr = zarr.open_group(
        str(_APP_ROOT / "data" / "GEBCO_2026_sub_ice_topo.zarr"),
        mode="r",
    )["elevation"]
    arcsec = 15
    config.arc = int(3600 / arcsec)  # 15 arc-second
    config.basex = 180
    config.basey = 90
    yield
    config.ds.close()
    config.elev_zarr = None
    # v0.5.3 H13: stop the background log listener so reloads don't leak.
    gebco_logger.shutdown()


app = FastAPI(docs_url=None, lifespan=lifespan, default_response_class=ORJSONResponse)


@app.get("/gebco/openapi.json", include_in_schema=False)
async def custom_openapi():
    return JSONResponse(generate_custom_openapi())


@app.get("/gebco/swagger", include_in_schema=False)
async def custom_swagger_ui_html():
    return get_swagger_ui_html(
        openapi_url="/gebco/openapi.json",
        title=app.title,
    )


def _error_response(status_code: int, message: str, *, request: Request,
                    t0: float, modes: frozenset, polyMode: bool,
                    npoints: Optional[int], error_kind: Optional[str] = None,
                    log_extra: Optional[dict] = None) -> JSONResponse:
    """Build a 4xx/5xx JSONResponse and emit a single WARNING log line.

    `message` is the PUBLIC text and is the only thing echoed to the
    client. `log_extra` carries internal diagnostics (v0.5.7 S1: the
    jsonsrc failure reason and normalised host) that must stay
    server-side. Everything is serialised through `json.dumps`, so
    attacker-controlled values are escaped and cannot forge a log line.
    """
    elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
    payload = {
        "event": "gebco_request_error",
        "status": status_code,
        "error": message,
        "client": getattr(request.client, "host", None) if request.client else None,
        "ua": (request.headers.get("user-agent", "") or "")[:120],
        "mode": sorted(modes) if modes else [],
        "polyMode": polyMode,
        "npoints": npoints,
        "elapsed_ms": elapsed_ms,
        "error_kind": error_kind,
    }
    if log_extra:
        payload.update(log_extra)
    gebco_logger.logger.warning(json.dumps(payload))
    content = {"Error": message}
    if error_kind is not None:
        content["kind"] = error_kind
    return JSONResponse(status_code=status_code, content=content)


@app.get(
    "/gebco",
    tags=["Bathymetry"],
    summary=api_docs.SUMMARY,
    description=api_docs.DESCRIPTION,
    responses=api_docs.RESPONSES,
)
def gebco(
    request: Request,
    lon: Optional[str] = Query(
        None, description=api_docs.PARAMETERS["lon"], example="122.36,122.47"
    ),
    lat: Optional[str] = Query(
        None, description=api_docs.PARAMETERS["lat"], example="25.02,24.82"
    ),
    mode: Optional[str] = Query(None, description=api_docs.PARAMETERS["mode"]),
    sample: Optional[int] = Query(5, description=api_docs.PARAMETERS["sample"]),
    jsonsrc: Optional[str] = Query(None, description=api_docs.PARAMETERS["jsonsrc"]),
):
    t0 = time.monotonic()
    polyMode = False
    modes = parse_modes(mode)  # v0.5.3 H4

    if sample is None or sample < 1:
        poly_sample = 5
    else:
        poly_sample = sample

    loni: Optional[np.ndarray] = None
    lati: Optional[np.ndarray] = None
    rows: Optional[int] = None
    response: Optional[JSONResponse] = None
    line_stats: dict | None = (
        {} if random.random() < config.LOG_SAMPLE_RATE else None
    )

    try:
        if jsonsrc:
            # v0.5.3 H1: hardened jsonsrc loader (inline-first, SSRF guard,
            # streamed size cap). Raises JsonSrcError (subclass of ValueError).
            json_obj = load_jsonsrc(jsonsrc)

            polyMode = is_geojson(json_obj)
            if polyMode:
                df1, _ = polyhandler(
                    json_obj, 0, mode if mode else "", 1, poly_sample, stats_out=line_stats
                )
                # v0.5.3 H5: dead `df1.drop("distance")` block removed.
                # polyhandler() guarantees no distance column in zonly mode.
                if "row" in modes:
                    out = df1.to_dicts()
                else:
                    out = {column: df1[column].to_list() for column in df1.columns}
                rows = df1.height
                response = ORJSONResponse(content=out)
            else:
                loni, lati = parse_lonlat_arrays(json_obj)
        else:
            if lon and lat:
                loni = numarr_query_validator(lon)
                lati = numarr_query_validator(lat)
            else:
                raise InvalidInput(
                    "Both 'lon' and 'lat' parameters must be provided, otherwise use 'jsonsrc' as input"
                )

        if response is None:
            # Range check only: zprofile wraps the longitudes itself, because
            # an edge of exactly 180° needs them as written.
            err = validate_lonlat(loni, lati, allow_lon360="lon360" in modes)
            if err is not None:
                raise InvalidInput(err)
            # v0.5.4 H13 follow-up: ask zprofile for a polars DataFrame
            # directly so the handler owns the row count without a JSON
            # round-trip. Format the response from the DataFrame here.
            # sample is always 1 for line/point queries.
            mode_for_zp = mode or ""
            if "dataframe" not in modes:
                mode_for_zp = (mode_for_zp + ",dataframe") if mode_for_zp else "dataframe"
            df = zprofile(loni, lati, mode_for_zp, 1, stats_out=line_stats)
            rows = int(df.height)
            if "row" in modes:
                out = df.to_dicts()
            else:
                out = {col: df[col].to_list() for col in df.columns}
            response = ORJSONResponse(content=out)
    except JsonSrcError as exc:
        # v0.5.7 S1: return the loader's fixed public message, never
        # `str(exc)` of a wrapped DNS / socket / parser exception. The
        # failure class stays in the structured log only, so remote
        # failures are indistinguishable from outside.
        return _error_response(
            status.HTTP_400_BAD_REQUEST, exc.public_message,
            request=request, t0=t0, modes=modes, polyMode=polyMode, npoints=None,
            log_extra=exc.log_fields(),
        )
    except BboxTooLarge as exc:
        return _error_response(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, str(exc),
            request=request, t0=t0, modes=modes, polyMode=polyMode,
            npoints=int(loni.size) if loni is not None else None,
            error_kind=exc.kind,
        )
    except InvalidInput as exc:
        # v0.5.8 G2: only input errors we raised ourselves are the caller's
        # fault. Any other ValueError is a bug here and must stay a 500.
        if jsonsrc and not is_inline_json(jsonsrc):
            # Describing what a remote host returned would reopen the v0.5.7
            # oracle, so it looks like every other remote failure.
            remote = RemoteJsonSrcError("invalid_structure", detail=str(exc))
            return _error_response(
                status.HTTP_400_BAD_REQUEST, remote.public_message,
                request=request, t0=t0, modes=modes, polyMode=polyMode, npoints=None,
                log_extra=remote.log_fields(),
            )
        return _error_response(
            status.HTTP_400_BAD_REQUEST, str(exc),
            request=request, t0=t0, modes=modes, polyMode=polyMode,
            npoints=int(loni.size) if loni is not None else None,
        )

    # v0.5.3 H13: one structured INFO line per successful request.
    elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
    log_payload = {
        "event": "gebco_request",
        "client": getattr(request.client, "host", None) if request.client else None,
        "ua": (request.headers.get("user-agent", "") or "")[:120],
        "mode": sorted(modes),
        "polyMode": polyMode,
        "npoints": int(loni.size) if loni is not None else None,
        "rows": rows,
        "elapsed_ms": elapsed_ms,
    }
    if elapsed_ms > config.SLOW_REQUEST_MS:
        if line_stats:
            log_payload["line_stats"] = line_stats
        # Slow requests escalate to WARNING even when INFO is off.
        gebco_logger.logger.warning(json.dumps({**log_payload, "slow": True}))
    else:
        if line_stats:
            log_payload["line_stats"] = line_stats
        gebco_logger.logger.info(json.dumps(log_payload))
    return response
