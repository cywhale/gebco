import numpy as np
import polars as pl
from geopy.distance import geodesic
import pyproj
from fastapi import status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, ORJSONResponse
import src.config as config
from src.line_planner import plan_line_cells, plan_points
from src.lonmath import TOL_DEG
from src.modes import parse_modes

# v0.5.4 W1 H9 round-3 — pyproj.Geod.inv is byte-equal to
# geopy.distance.geodesic (both use WGS84 / Karney geographiclib internally,
# verified to ≤3.64e-12 km / 3.6 picometres max delta over a sweep of
# 0.1 km → ~20000 km test pairs), but the scalar pyproj call is ~74x
# faster than geopy.geodesic because pyproj wraps PROJ's optimised C
# implementation while geopy's geodesic is a pure-Python class+method
# stack on top of geographiclib. Geopy stays imported for `curDist`
# back-compat with the historical dev/ notebook only.
_GEOD_WGS84 = pyproj.Geod(ellps="WGS84")


def _seg_km(lat1, lon1, lat2, lon2) -> float:
    """Single-segment WGS84 geodesic distance, in km.

    Byte-equal drop-in for ``geopy.distance.geodesic((lat1,lon1),(lat2,lon2)).km``
    but ~74x faster per call. Returns ``s12 / 1000`` of pyproj.Geod.inv.
    """
    _, _, s_m = _GEOD_WGS84.inv(lon1, lat1, lon2, lat2)
    return s_m / 1000.0


class BboxTooLarge(Exception):
    """Raised by zprofile / zdata_bbox when the requested bbox would
    materialise more cells than the configured cap. Translates to HTTP
    413 in `gebco_app.py` (v0.5.3 H6)."""

    def __init__(
        self,
        requested: int,
        cap: int,
        *,
        path: str = "line",
        kind: str = "bbox_cells",
    ):
        self.requested = int(requested)
        self.cap = int(cap)
        self.path = path
        self.kind = kind
        super().__init__(
            f"{self.path} {self.kind} too large: "
            f"{self.requested:,} > cap {self.cap:,}; "
            # The caps count raw cells, before `sample`: do not suggest it.
            f"reduce the requested area or split it into smaller requests."
        )


def curDist(loc, dis=np.empty(shape=[0, 1], dtype=float)):
    """Legacy helper kept for back-compat with the dev/ historical notebook.

    ``zprofile()`` uses ``_pairwise_km``.
    """
    if len(loc) < 2:
        return 0  # None
    lk = len(loc) - 1
    return np.append(
        dis, geodesic((loc[lk - 1, 1], loc[lk - 1, 0]), (loc[lk, 1], loc[lk, 0])).km
    )


def _pairwise_km(loc: np.ndarray) -> np.ndarray:
    """WGS84 geodesic km from the previous row of ``loc`` (lon, lat); 0 first.

    v0.5.8: computed once from the finished coordinates, so ``distance`` always
    describes the rows returned, also across 0° / 180°.
    """
    out = np.zeros(len(loc))
    if len(loc) > 1:
        out[1:] = np.asarray(_GEOD_WGS84.line_lengths(loc[:, 0], loc[:, 1])) / 1000.0
    return out


def _push_dist_buf(loc_buf, dis_buf):
    """v0.5.4 H9 (round 3): list-based replacement for ``curDist``. Not used in
    production since v0.5.8; kept for dev2026/scripts/profile_sparse_polyline.

    Reads the last two (lon, lat) tuples from ``loc_buf`` and appends the
    WGS84 geodesic km distance into ``dis_buf`` via ``_seg_km`` (pyproj
    scalar — byte-equal to geopy.distance.geodesic but ~74x faster per
    call). No-op when there are fewer than two points.
    """
    if len(loc_buf) < 2:
        return
    last = loc_buf[-1]
    prev = loc_buf[-2]
    dis_buf.append(_seg_km(prev[1], prev[0], last[1], last[0]))


def _line_chunk_budget(plan, ds) -> tuple[int, int]:
    """Return (touched_chunks, projected_materialized_cells) for a line plan."""
    elev = ds["elevation"]
    lat_chunk, lon_chunk = elev.encoding.get("chunks", (0, 0))
    if not lat_chunk or not lon_chunk or plan.unique_idx.size == 0:
        return 0, 0
    global_lat = plan.unique_idx[:, 0] + plan.mlatbase
    global_lon = plan.unique_idx[:, 1] + plan.mlonbase
    chunk_ids = np.stack((global_lat // lat_chunk, global_lon // lon_chunk), axis=1)
    touched_chunks = np.unique(chunk_ids, axis=0).shape[0]
    projected_cells = int(touched_chunks * lat_chunk * lon_chunk)
    return int(touched_chunks), projected_cells


def _read_sparse_line_values(ds, plan) -> np.ndarray | None:
    """Read only the touched chunks for a planned line and reconstruct order.

    Returns ``None`` when chunk metadata is unavailable so callers can
    fall back to the legacy bbox-materialise path instead of surfacing a
    500 to clients.
    """
    elev = ds["elevation"]
    lat_chunk, lon_chunk = elev.encoding.get("chunks", (0, 0))
    if not lat_chunk or not lon_chunk:
        return None
    if plan.unique_idx.size == 0:
        return np.empty((0,), dtype=elev.dtype)

    global_lat = plan.unique_idx[:, 0] + plan.mlatbase
    global_lon = plan.unique_idx[:, 1] + plan.mlonbase
    chunk_row = global_lat // lat_chunk
    chunk_col = global_lon // lon_chunk
    chunk_ids = np.stack((chunk_row, chunk_col), axis=1)

    by_chunk: dict[tuple[int, int], list[int]] = {}
    for pos, cid in enumerate(map(tuple, chunk_ids)):
        by_chunk.setdefault(cid, []).append(pos)

    uniq_values = np.empty((plan.unique_idx.shape[0],), dtype=elev.dtype)
    raw_elev = getattr(config, "elev_zarr", None)
    for (cr, cc), positions in by_chunk.items():
        lat0 = int(cr * lat_chunk)
        lat1 = min(lat0 + lat_chunk, elev.shape[0])
        lon0 = int(cc * lon_chunk)
        lon1 = min(lon0 + lon_chunk, elev.shape[1])
        if raw_elev is not None:
            chunk = raw_elev[lat0:lat1, lon0:lon1]
        else:
            chunk = elev.isel(lat=slice(lat0, lat1), lon=slice(lon0, lon1)).values
        pos_arr = np.asarray(positions, dtype=np.int32)
        local_lat = global_lat[pos_arr] - lat0
        local_lon = global_lon[pos_arr] - lon0
        uniq_values[pos_arr] = chunk[local_lat, local_lon]
    return uniq_values[plan.inverse]


def _record_line_stats(
    stats_out: dict | None,
    *,
    use_sparse: bool,
    plan,
    touched_chunks: int,
    projected_cells: int,
    output_rows: int,
) -> None:
    if stats_out is None:
        return
    stats_out.update(
        {
            "use_sparse": bool(use_sparse),
            "bbox_subset_cells": int(plan.bbox_subset_cells),
            "touched_chunks": int(touched_chunks),
            "projected_cells": int(projected_cells),
            "projected_bytes": int(projected_cells * 2),
            "unique_cells": int(plan.unique_idx.shape[0]),
            "output_rows": int(output_rows),
        }
    )


def zdata_bbox(bbox, crosses_180=False, isRight=False, sample=5):
    ds = config.ds  # config.ds is the global variable of zarr dataset
    arc = config.arc
    minx, miny, maxx, maxy = bbox
    # if crosses_180, left polygon's longitude is like maxx = -179.5, minx = -179.999
    # if crosses_180, right polygon's longitude is like maxx= 179.99, minx = 179.5
    lftx = (
        minx - 0.25 / arc
        if not crosses_180 or (crosses_180 and isRight)
        else max(minx - 0.25 / arc, -180 + 0.01 / arc)
    )
    rgtx = (
        min(maxx + 1.5 / arc, 180 - 0.01 / arc)
        if not crosses_180 or (crosses_180 and isRight)
        else maxx + 1.5 / arc
    )
    # v0.5.3 H6: polygon-path bbox guard. Counted on RAW cells (before the
    # sample stride) because that bounds the worst-case allocation: meshgrid
    # + shapely points + boolean mask allocate against the strided subset,
    # but the read path still touches raw_cells / sample² cells. The cap is
    # tuned (see specs/v0.5.3) to leave large headroom for thin polygons
    # at the frontend's 1M-row ceiling.
    raw_cells = (
        (rgtx - lftx) * ((maxy + 1.5 / arc) - (miny - 0.25 / arc)) * arc * arc
    )
    if raw_cells > config.MAX_POLYGON_CELLS:
        raise BboxTooLarge(
            raw_cells,
            config.MAX_POLYGON_CELLS,
            path="polygon",
            kind="polygon_cells",
        )
    # print("Debug left, right to slice: ", lftx, rgtx, " and bbox: ", bbox, " and condition: ", crosses_180, isRight)
    # The first cell fixes the sampling lattice of the whole side: it is the
    # first one whose centre is at most a quarter cell before the bbox. When
    # an edge is exactly a quarter cell past a centre, the last bit of the
    # coordinate must not decide: TOL_DEG includes that centre, always.
    subset_data = ds.sel(
        lon=slice(lftx - TOL_DEG, rgtx, sample),
        lat=slice(miny - 0.25 / arc - TOL_DEG, maxy + 1.5 / arc, sample),
    )
    return subset_data


def empty_data():
    _columns = {"longitude": pl.Float64, "latitude": pl.Float64, "z": pl.Float64}
    return pl.DataFrame(schema=_columns)


def zprofile(loni, lati, mode, sample=1, *, stats_out: dict | None = None):
    # global ds #move to config.py
    # global arcsec #15
    # global arc
    # global basex
    # global basey
    # global subsetFlag
    """Elevation at points, or along the lines between them.

    Longitudes may be signed or unsigned, as the caller wrote them. The cell
    walk, for every mode, is ``plan_line_cells``.
    """
    ds = config.ds
    arc, basex, basey = config.arc, config.basex, config.basey
    # v0.5.3 H4: parse_modes() tolerates unknown tokens (warning only).
    modes = parse_modes(mode)
    zonly = "zonly" in modes  # no distance is computed at all

    if len(loni) != len(lati):
        if "dataframe" in modes:
            return empty_data()
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content=jsonable_encoder(
                {"Error": "Check your input of lon/lat should be in equal length"}
            ),
        )

    is_line = "point" not in modes and len(loni) > 1
    plan = (plan_line_cells if is_line else plan_points)(loni, lati, arc, basex, basey)

    # Read only the touched chunks when the bbox is large (v0.5.5 / O-3): the
    # bbox of a line crossing 180° spans the whole grid width even when the
    # line is short. Small requests keep the cheaper dense read.
    xt1 = None
    touched_chunks = projected_cells = 0
    use_sparse = plan.guard_cells >= config.LINE_SPARSE_MIN_CELLS
    if use_sparse or stats_out is not None:
        touched_chunks, projected_cells = _line_chunk_budget(plan, ds)
    if use_sparse:
        if config.MAX_LINE_CHUNKS > 0 and touched_chunks > config.MAX_LINE_CHUNKS:
            lat_chunk, lon_chunk = ds["elevation"].encoding["chunks"]
            raise BboxTooLarge(
                projected_cells,
                config.MAX_LINE_CHUNKS * lat_chunk * lon_chunk,
                path="line",
                kind="line_chunks",
            )
        xt1 = _read_sparse_line_values(ds, plan)  # None without chunk metadata
    use_sparse = xt1 is not None
    if xt1 is None:
        if plan.guard_cells > config.MAX_BBOX_CELLS_LINE:
            raise BboxTooLarge(
                plan.guard_cells,
                config.MAX_BBOX_CELLS_LINE,
                path="line",
                kind="bbox_cells",
            )
        # Slices end at the last planned cell or beyond; idx is relative to
        # (mlatbase, mlonbase).
        subset = ds["elevation"].isel(
            lat=slice(plan.mlatbase, plan.mlatbase + int(plan.idx[:, 0].max()) + 1),
            lon=slice(plan.mlonbase, plan.mlonbase + int(plan.idx[:, 1].max()) + 1),
        )
        xt1 = subset.values[plan.idx[:, 0], plan.idx[:, 1]]
    _record_line_stats(
        stats_out,
        use_sparse=use_sparse,
        plan=plan,
        touched_chunks=touched_chunks,
        projected_cells=projected_cells,
        output_rows=plan.loc.shape[0],
    )

    # Distances first: truncate and lon360 change the output format only.
    distance = None if zonly else _pairwise_km(plan.loc)
    lon, lat = plan.loc[:, 0], plan.loc[:, 1]
    if "truncate" in modes:
        if len(loni) == 1:
            # Python's round() is exact, np.round() is not: 121.123475 gives
            # .12347 and .12348. Single points have always used the former.
            lon, lat = (np.array([round(float(v[0]), 5)]) for v in (lon, lat))
        else:
            lon, lat = np.round(lon, 5), np.round(lat, 5)
    if "lon360" in modes:
        lon = np.where(lon < 0, lon + 360, lon)

    columns = {"longitude": lon, "latitude": lat, "z": xt1}
    if not zonly:
        columns["distance"] = distance
    if "dataframe" in modes or "row" in modes:
        df1 = pl.DataFrame(columns)
        return df1 if "dataframe" in modes else ORJSONResponse(content=df1.to_dicts())
    return ORJSONResponse(content={k: v.tolist() for k, v in columns.items()})
