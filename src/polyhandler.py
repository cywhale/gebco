"""GeoJSON geometry -> elevation rows.

v0.5.8: input is validated and put into a consistent longitude frame first
(``src.geojson_input`` / ``src.lonframe``). Polygons are no longer split at
180°. The whole polygon, holes included, stays in one continuous frame and the
*grid* is shifted by 360° for the part beyond 180°. Seams therefore cannot
change its topology or drop pieces of it.
"""
import gc
import json

import numpy as np
import polars as pl
import shapely
from shapely.geometry import LineString, mapping
from shapely.geometry.base import BaseGeometry

import src.config as config
from src.geojson_input import parse_geojson, parse_geometry
from src.lonframe import centres_on_rings
from src.lonmath import TOL_DEG
from src.modes import parse_modes
from src.zprofile import zdata_bbox, zprofile


def coords_zprof(coords, line_id, mode, sample, *, stats_out=None):
    # locx, locy = coords[:, 0], coords[:, 1]
    zout = zprofile(
        loni=coords[:, 0],  # ",".join(str(x) for x in locx),
        lati=coords[:, 1],  # ",".join(str(y) for y in locy),
        mode=mode,
        sample=sample,
        stats_out=stats_out,
    )
    # Add line_id column to the DataFrame
    zout = zout.with_columns(pl.lit(line_id).alias("lineid"))
    return zout


def process_linestring(line, line_id, mode, sample, *, stats_list=None):
    coordx = shapely.get_coordinates(line)
    part_stats = {} if stats_list is not None else None
    df = coords_zprof(coordx, line_id, mode, sample, stats_out=part_stats)
    if stats_list is not None:
        stats_list.append(part_stats)
    return df


def process_polygon_part(
    polygon, bounds, line_id, mode, crosses_180=False, isRight=False, poly_sample=5
):
    """Build the per-cell DataFrame for the part of ``polygon`` on one side
    of the 180° meridian.

    ``polygon`` is the complete, prepared polygon in its continuous frame.
    ``bounds`` is the bbox of this side in grid coordinates ([-180, 180]). For
    the side east of the meridian (``crosses_180 and not isRight``) the
    polygon frame is grid longitude + 360.

    A cell is selected when its centre lies strictly inside the polygon:
    centres on the exterior ring or on a hole's ring, within
    ``src.lonmath.TOL_DEG``, are excluded.

    v0.5.4 W2-B — the bbox is tested in latitude-row batches of about
    ``GEBCO_POLYGON_BATCH_CELLS`` cells, which bounds peak RSS. Sorting and
    the ``lineid`` / ``distance`` columns are applied after concatenation.
    """
    # v0.5.3 H4: cache parsed mode tokens once per call.
    _modes = parse_modes(mode)
    minx, miny, maxx, maxy = bounds
    lon_shift = 360.0 if crosses_180 and not isRight else 0.0
    subset_data = zdata_bbox(
        (minx, miny, maxx, maxy), crosses_180, isRight, poly_sample
    )

    # v0.5.4 W2-B: read coords + elevation values once; the elevation
    # array is the bbox slice from the Zarr (already strided by
    # poly_sample), so this materialises only the bbox once instead of
    # once per batch.
    lon_vals = subset_data.lon.values
    lat_vals = subset_data.lat.values
    elev_vals = subset_data.elevation.values
    n_lats = lat_vals.size
    n_lons = lon_vals.size
    on_ring_rows, on_ring_cols = centres_on_rings(polygon, lon_vals + lon_shift, lat_vals)

    # Output buffers — each entry contains the matched cells from one
    # row-batch. We use lists of ndarrays + np.concatenate at the end so
    # peak RSS during accumulation is bounded by the buffers, not the
    # whole bbox.
    lon_chunks: list = []
    lat_chunks: list = []
    z_chunks: list = []

    # v0.5.4 W2-B — cell-budget batching. ``POLYGON_BATCH_CELLS`` caps
    # the per-batch cell count regardless of the bbox aspect ratio, so
    # thin polygons (e.g. D2 cross180_thin's 14.2°×28.4° half-bbox)
    # actually get fragmented instead of fitting in one giant batch.
    # ``GEBCO_POLYGON_BATCH_CELLS == 0`` disables batching entirely
    # (matches the v0.5.3 single-meshgrid behaviour for A/B comparison).
    batch_cells = config.POLYGON_BATCH_CELLS
    if batch_cells <= 0 or n_lons == 0:
        batch_lats = n_lats if n_lats else 1
    else:
        batch_lats = max(1, batch_cells // n_lons)

    # v0.5.4 round 4 — guard gc.collect() to the multi-batch case ONLY.
    # The live A/B test against the deployed v0.5.2 endpoint
    # (ecodata.odb.ntu.edu.tw) showed a ~3-4× polygon regression for
    # small polygons that fit in a single batch (e.g. 0.5° Taiwan EEZ
    # polygon at sample=1: 117 ms v0.5.4 vs 41 ms v0.5.2). Root cause:
    # an unconditional `gc.collect()` at the end of each row-batch
    # iteration walks the entire gunicorn worker heap (xarray + dask +
    # polars + zarr) which dominates wall time when there is only one
    # batch to process. The gc was added to bound peak RSS during the
    # cross180_thin worst case (24+ batches); single-batch polygons
    # don't need it. We now compute the batch count once and gate gc on
    # `multi_batch` so the cross-180 RSS protection stays in place
    # without taxing the common small-polygon path.
    n_batches = (n_lats + batch_lats - 1) // batch_lats if batch_lats > 0 else 1
    multi_batch = n_batches > 1

    for row_start in range(0, n_lats, batch_lats):
        row_end = min(row_start + batch_lats, n_lats)
        chunk_lats = lat_vals[row_start:row_end]
        # Cheap bbox prefilter on latitude — if the polygon's lat extent
        # doesn't intersect this row batch, skip it entirely without
        # building any shapely objects.
        if chunk_lats.max() < miny or chunk_lats.min() > maxy:
            continue
        chunk_lon_mesh, chunk_lat_mesh = np.meshgrid(lon_vals, chunk_lats)
        # v0.5.4 W2-B round 3 — `shapely.contains_xy(geom, x_array, y_array)`
        # vectorises into GEOS directly from numpy arrays without
        # constructing one ``shapely.Point`` per cell. For a 1M-cell
        # batch this is ~12x faster than `shapely.points + shapely.contains`
        # AND drops the per-batch RSS spike from ~80 MB of Point PyObjects
        # to ~8 MB of mask + meshgrid scratch. Output is byte-equal to
        # the pre-round-3 mask (verified on a 1M-point uniform sample).
        flat_lon = chunk_lon_mesh.ravel()
        flat_lat = chunk_lat_mesh.ravel()
        mask = shapely.contains_xy(
            polygon, flat_lon + lon_shift if lon_shift else flat_lon, flat_lat
        )
        here = (on_ring_rows >= row_start) & (on_ring_rows < row_end)
        mask[(on_ring_rows[here] - row_start) * n_lons + on_ring_cols[here]] = False
        if not mask.any():
            del chunk_lon_mesh, chunk_lat_mesh, flat_lon, flat_lat, mask
            if multi_batch:
                gc.collect()
            continue
        mask_2d = mask.reshape(chunk_lon_mesh.shape)
        # Harvest matched cells. elev_vals[row_start:row_end] is itself a
        # view into the bbox-resolved numpy array, so no extra copy here.
        z_chunks.append(elev_vals[row_start:row_end][mask_2d])
        lon_chunks.append(chunk_lon_mesh[mask_2d])
        lat_chunks.append(chunk_lat_mesh[mask_2d])
        # explicit del + (conditional) gc.collect — `del` removes refs;
        # gc.collect forces immediate cycle reclaim of GEOS / numpy
        # internals to bound RSS across multi-batch runs. For
        # single-batch polygons (small / medium inputs at sample=5),
        # gc.collect costs more than it saves on a busy gunicorn worker
        # heap (see live A/B comment in the multi_batch computation
        # above); skipping it there preserves the v0.5.2 latency.
        del chunk_lon_mesh, chunk_lat_mesh, mask, mask_2d, flat_lon, flat_lat
        if multi_batch:
            gc.collect()

    if lon_chunks:
        masked_lons = np.concatenate(lon_chunks)
        masked_lats = np.concatenate(lat_chunks)
        elevation_data = np.concatenate(z_chunks)
    else:
        # Match the legacy empty-bbox dtype / shape exactly so the
        # downstream pl.DataFrame builds an empty frame with the same
        # column schema rather than raising.
        masked_lons = np.empty((0,), dtype=lon_vals.dtype)
        masked_lats = np.empty((0,), dtype=lat_vals.dtype)
        elevation_data = np.empty((0,), dtype=elev_vals.dtype)

    # Transform longitude to 0-360 range if 'lon360' is in mode
    if crosses_180 and "lon360" in _modes:
        masked_lons = np.where(masked_lons < 0, masked_lons + 360, masked_lons)

    # Adjust sorting order
    sort_descending = [crosses_180 and "lon360" not in _modes, True]

    df = pl.DataFrame(
        {
            "longitude": masked_lons.ravel(),
            "latitude": masked_lats.ravel(),
            "z": elevation_data.ravel(),
        }
    ).sort(["longitude", "latitude"], descending=sort_descending)

    # Conditionally include "lineid" only if "lineid" mode is enabled
    append_cols = []
    if "lineid" in _modes:
        append_cols.append(pl.lit(line_id).cast(pl.Int16).alias("lineid"))

    # Add distance column if not in "zonly" mode
    if "zonly" not in _modes:
        append_cols.append(pl.lit(None).cast(pl.Float64).alias("distance"))

    if append_cols:
        df = df.with_columns(append_cols)

    return df


def _side_bounds(polygon, west, east):
    """bbox of the part of ``polygon`` between two longitudes, or None."""
    part = shapely.intersection(polygon, shapely.box(west, -90, east, 90))
    return None if part.is_empty else shapely.bounds(part)


def process_polygon(polygon, line_id, mode, poly_sample):
    """``polygon`` must come from ``src.geojson_input`` (continuous frame,
    starting in [-180, 180) and at most 360° wide)."""
    minx, _, maxx, _ = shapely.bounds(polygon)
    shapely.prepare(polygon)
    if maxx <= 180 + TOL_DEG:
        return process_polygon_part(
            polygon, shapely.bounds(polygon), line_id, mode, False, False, poly_sample
        )

    # Crosses 180°: one pass per side, each with its own sampling lattice.
    # `right` is the side west of the meridian (lon < 180).
    right = _side_bounds(polygon, minx, 180.0)
    left = _side_bounds(polygon, 180.0, maxx)
    if left is not None:
        left = (left[0] - 360, left[1], left[2] - 360, left[3])
    sides = [(right, True), (left, False)]
    if "lon360" not in parse_modes(mode):
        sides.reverse()
    return pl.concat(
        [
            process_polygon_part(polygon, bounds, line_id, mode, True, is_right, poly_sample)
            for bounds, is_right in sides
            if bounds is not None
        ]
    )


def _finalize_line_stats(stats_out: dict, line_stats: list[dict]) -> None:
    if not line_stats:
        return
    stats_out["multi_parts"] = len(line_stats)
    stats_out["touched_chunks_sum"] = int(sum(s.get("touched_chunks", 0) for s in line_stats))
    stats_out["touched_chunks_max"] = int(max(s.get("touched_chunks", 0) for s in line_stats))
    stats_out["bbox_subset_cells_sum"] = int(sum(s.get("bbox_subset_cells", 0) for s in line_stats))
    stats_out["projected_bytes_sum"] = int(sum(s.get("projected_bytes", 0) for s in line_stats))
    stats_out["projected_bytes_max"] = int(max(s.get("projected_bytes", 0) for s in line_stats))
    stats_out["output_rows_sum"] = int(sum(s.get("output_rows", 0) for s in line_stats))
    stats_out["output_rows_max"] = int(max(s.get("output_rows", 0) for s in line_stats))
    stats_out["any_sparse"] = any(s.get("use_sparse", False) for s in line_stats)


def _leaves(geometry):
    """Yield the parts that get their own ``lineid``, in document order."""
    if geometry.geom_type in {"MultiLineString", "MultiPolygon", "GeometryCollection"}:
        for part in geometry.geoms:
            yield from _leaves(part)
    else:
        yield geometry


def _parse(geojson_input):
    if isinstance(geojson_input, BaseGeometry):
        if geojson_input.geom_type == "LinearRing":
            geojson_input = LineString(geojson_input.coords)
        return [parse_geometry(mapping(geojson_input))], False
    if isinstance(geojson_input, str):
        geojson_input = json.loads(geojson_input)
    return parse_geojson(geojson_input)


def polyhandler(
    geojson_input,
    line_id=0,
    mode="",
    sample=1,
    poly_sample=5,
    *,
    stats_out=None,
):
    """Return ``(DataFrame, next_line_id)`` for a GeoJSON object or a Shapely
    geometry. Raises ``InvalidInput`` before reading any data if it is
    malformed."""
    dataframes = []
    line_stats = [] if stats_out is not None else None
    # v0.5.3 H4: ensure "dataframe" is in the mode string using set membership;
    # `mode` stays a string because internal calls parse_modes() again.
    _modes = parse_modes(mode)
    if "dataframe" not in _modes:
        mode = "dataframe" if not mode else mode + ",dataframe"
        _modes = parse_modes(mode)

    # Define schema dynamically based on "lineid" mode
    consistent_schema = {
        "longitude": pl.Float64,
        "latitude": pl.Float64,
        "z": pl.Float64,
    }

    if "zonly" not in _modes:
        consistent_schema["distance"] = pl.Float64

    if "lineid" in _modes:
        consistent_schema["lineid"] = pl.Int16

    geometries, is_feature = _parse(geojson_input)

    # connect_pt / connect_pts: consecutive point features form one line.
    pts_coords = []

    def flush_points():
        nonlocal line_id
        if pts_coords:
            part_stats = {} if line_stats is not None else None
            dataframes.append(
                (
                    coords_zprof(
                        np.array(pts_coords), line_id, mode, sample, stats_out=part_stats
                    ),
                    line_id,
                )
            )
            if line_stats is not None:
                line_stats.append(part_stats)
            line_id += 1
            pts_coords.clear()

    for geometry in geometries:
        if is_feature and (
            (geometry.geom_type == "Point" and "connect_pt" in _modes)
            or (geometry.geom_type == "MultiPoint" and "connect_pts" in _modes)
        ):
            pts_coords.extend(shapely.get_coordinates(geometry).tolist())
            continue
        flush_points()
        for part in _leaves(geometry):
            if part.geom_type == "Polygon":
                df = process_polygon(part, line_id, mode, poly_sample)
            else:
                df = process_linestring(part, line_id, mode, sample, stats_list=line_stats)
            dataframes.append((df, line_id))
            line_id += 1
    flush_points()

    if stats_out is not None:
        _finalize_line_stats(stats_out, line_stats)

    if not dataframes:
        return pl.DataFrame([], schema=consistent_schema), line_id

    frames = [df.cast(consistent_schema) for df, _ in dataframes]
    if len({tuple(df.columns) for df in frames}) > 1:
        # Lines always carry `lineid`; polygons only in lineid mode, and in a
        # different position. A mixed collection needs one common layout.
        columns = [c for c in ("longitude", "latitude", "z", "distance") if c in consistent_schema]
        lineid_type = consistent_schema.get("lineid", pl.Int32)
        frames = [
            df.select(*columns, pl.lit(part_id).cast(lineid_type).alias("lineid"))
            for df, (_, part_id) in zip(frames, dataframes)
        ]
    df = pl.concat(frames)
    # 202502 add truncated mode: Apply truncation if "truncate" mode is enabled
    if "truncate" in _modes:
        df = df.with_columns(
            [
                pl.col("longitude").round(5),
                pl.col("latitude").round(5),
            ]
        )

    # Ensure ALL longitudes are in 0-360 range if "lon360" mode is set
    if "lon360" in _modes:
        df = df.with_columns(
            pl.when(pl.col("longitude") < 0)
            .then(pl.col("longitude") + 360)
            .otherwise(pl.col("longitude"))
            .alias("longitude")
        )

    # v0.5.3 H5: invariant — zonly mode must not emit `distance` column.
    if "zonly" in _modes:
        assert "distance" not in df.columns, (
            "polyhandler invariant violated: zonly mode produced distance column"
        )
    return df, line_id
