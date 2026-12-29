"""Independent geometry oracle for the v0.5.8 regression tests.

Nothing here uses production transforms, the line planner or shapely.

* ``z_at`` gives every cell of a full-size synthetic grid (43200 x 86400) its
  own value from its integer indices; nothing is materialised.
* Test shapes are written in *cell units* in a continuous frame: a point
  ``(i, j)`` is longitude ``i / 240`` (it may run past 180°) and latitude
  ``j / 240``. The expected cells follow from that frame alone.
"""
from __future__ import annotations

import math

import numpy as np

ARC = 240
N_LON, N_LAT = 360 * ARC, 180 * ARC


def z_at(col, row):
    """Synthetic elevation of global cell (col, row), as int16."""
    col, row = np.asarray(col, dtype=np.int64), np.asarray(row, dtype=np.int64)
    return ((row * 7919 + col * 104729) % 65521 - 32760).astype(np.int16)


class FormulaArray:
    """Raw-Zarr stand-in: ``arr[lat_slice, lon_slice]``. Records read sizes."""

    shape = (N_LAT, N_LON)
    dtype = np.dtype("int16")

    def __init__(self):
        self.cells_read = 0

    def __getitem__(self, key):
        rows, cols = (
            np.arange(n)[k] if isinstance(k, slice) else np.asarray(k)
            for k, n in zip(key, self.shape)
        )
        self.cells_read += int(np.size(rows)) * int(np.size(cols))
        return z_at(cols, np.asarray(rows)[..., None]) if np.ndim(rows) else z_at(cols, rows)


def wrap(lon, unsigned=False):
    """Continuous longitude -> [-180, 180) or [0, 360)."""
    return lon % 360.0 if unsigned else (lon + 180.0) % 360.0 - 180.0


def lonlat(points, unsigned=False):
    return [[wrap(i / ARC, unsigned), j / ARC] for i, j in points]


# --- cells of an API response ---------------------------------------------

def output_cells(lon, lat, near):
    """(col, row) of each row, with col in the continuous frame near ``near``
    (cell units). Cells are (west, east], the API's convention; -180 belongs
    to the first cell east of the seam."""
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    x = lon * ARC
    col = np.ceil(x - 1e-6) - 1
    col = np.where(np.isclose(lon, -180.0, atol=1e-9), -180 * ARC, col)
    col = col + N_LON * np.round((near - col) / N_LON)
    row = np.ceil(lat * ARC - 1e-6) - 1
    return col.astype(int), row.astype(int)


def global_index(col, row):
    return (np.asarray(col) + 180 * ARC) % N_LON, np.asarray(row) + 90 * ARC


# --- lines ----------------------------------------------------------------

def _touched(p, q, eps=1e-6):
    """Every cell whose closed box touches the segment p-q (cell units)."""
    (x0, y0), (x1, y1) = p, q
    cells = set()
    lo, hi = min(x0, x1), max(x0, x1)
    for c in range(math.floor(lo - eps), math.floor(hi + eps) + 1):
        a, b = max(lo, c), min(hi, c + 1)
        if a > b + eps:
            continue
        if x0 == x1:
            ya, yb = y0, y1
        else:
            ya, yb = (y0 + (y1 - y0) * (x - x0) / (x1 - x0) for x in (a, b))
        for r in range(math.floor(min(ya, yb) - eps), math.floor(max(ya, yb) + eps) + 1):
            cells.add((c, r))
    return cells


def _km(lon, lat):
    """WGS84 length of each step, one scalar call at a time."""
    from pyproj import Geod

    inv = Geod(ellps="WGS84").inv
    lon, lat = np.asarray(lon, float).tolist(), np.asarray(lat, float).tolist()
    return np.array(
        [inv(a, b, c, d)[2] / 1000 for a, b, c, d in zip(lon[:-1], lat[:-1], lon[1:], lat[1:])]
    )


def assert_distance(out, tol_km=1e-9):
    """``distance`` is the length between the returned rows: each step within
    a micrometre, so that the sum over a line is right as well. ``truncate``
    needs 1.5e-3: the rows are rounded after the distances are taken."""
    d = np.asarray(out["distance"], dtype=float)
    assert len(d) == len(out["longitude"]) and d[0] == 0 and np.isfinite(d).all()
    km = _km(out["longitude"], out["latitude"])
    assert np.abs(d[1:] - km).max(initial=0) <= tol_km
    assert abs(d.sum() - km.sum()) <= tol_km * max(1, len(d)) ** 0.5


def assert_line(points, out, *, lon360=False, truncated=False):
    """Check a line response against the true path through ``points``."""
    lon, lat = np.asarray(out["longitude"]), np.asarray(out["latitude"])
    assert np.isfinite(lon).all() and np.isfinite(lat).all()
    assert (lon >= (0 if lon360 else -180)).all() and (lon <= (360 if lon360 else 180)).all()
    x = lon * ARC
    x = x + N_LON * np.round((points[0][0] - x) / N_LON)
    # The cells a reported point may belong to: one, or two when it lies on a
    # grid line (floating point decides which; either is right).
    owners = [_touched(p, p) for p in zip(x.tolist(), (lat * ARC).tolist())]

    # 1. nothing off the path
    allowed = set().union(*(_touched(p, q) for p, q in zip(points[:-1], points[1:])))
    extra = [o for o in owners if not o & allowed]
    assert not extra, f"{len(extra)} of {len(owners)} cells off the path, e.g. {extra[:3]}"

    # 2. no gap and no jump: with 3. this also means nothing is missing
    for a, b in zip(owners[:-1], owners[1:]):
        # Cells are sampled at 3/4 of the major-axis cell, so next to a vertex
        # a near-diagonal edge may move 2 cells sideways (as before).
        minor, major = min(
            (sorted((abs(c - e), abs(r - f))) for c, r in a for e, f in b), key=max
        )
        assert major <= 1 or (major == 2 and minor == 1), f"gap between {a} and {b}"

    # 3. passes the vertices in order, and ends at the last one
    pos = 0
    for p in points:
        near = _touched(p, p)
        while pos < len(owners) and not owners[pos] & near:
            pos += 1
        assert pos < len(owners), f"vertex {p} not visited in order"
    assert owners[-1] & near

    # 4. elevation belongs to the reported position; on a grid line either
    #    neighbour is right (tests/test_longitude_policy.py pins which)
    for z, cells in zip(out["z"], owners):
        assert int(z) in {int(z_at(*global_index(c, r))) for c, r in cells}, cells

    # 5. no repeated rows, except that a horizontal or vertical edge repeats
    #    its last cell at an interior vertex (anywhere on the globe; as before)
    rows = list(zip(lon.tolist(), lat.tolist()))
    same = sum(p == q for p, q in zip(points[:-1], points[1:]))
    assert sum(a == b for a, b in zip(rows[:-1], rows[1:])) <= len(points) - 2 + same

    if "distance" in out:
        assert_distance(out, 1.5e-3 if truncated else 1e-9)


# --- polygons -------------------------------------------------------------

def inside(rings, col, row):
    """Even-odd ray casting at cell centres. Vertices must not lie on centre
    rows; with integer cell units they never do."""
    x, y = np.asarray(col) + 0.5, np.asarray(row) + 0.5
    odd = np.zeros(np.broadcast(x, y).shape, dtype=bool)
    for ring in rings:
        for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
            if y0 == y1:
                continue
            hit = (y0 > y) != (y1 > y)
            odd ^= hit & (x < x0 + (y - y0) * (x1 - x0) / (y1 - y0))
    return odd


def expected_cells(polygons):
    """Multiset (sorted list) of cells for a list of polygons."""
    cells = []
    for rings in polygons:
        xs, ys = zip(*rings[0])
        col, row = np.meshgrid(
            np.arange(math.floor(min(xs)), math.ceil(max(xs))),
            np.arange(math.floor(min(ys)), math.ceil(max(ys))),
        )
        keep = inside(rings, col, row)
        cells += zip(col[keep].tolist(), row[keep].tolist())
    return sorted(cells)


def polygon_cells(polygons, out):
    """Cells of a polygon response, after checking z and exact centres."""
    near = np.mean([x for rings in polygons for x, _ in rings[0]])
    col, row = output_cells(out["longitude"], out["latitude"], near)
    x = np.asarray(out["longitude"]) * ARC
    assert np.allclose(x % 1, 0.5, atol=1e-6)
    gcol, grow = global_index(col, row)
    assert np.array_equal(np.asarray(out["z"], dtype=int), z_at(gcol, grow).astype(int))
    return list(zip(col.tolist(), row.tolist()))


def geojson_polygon(rings, unsigned=False, close=True):
    out = []
    for ring in rings:
        xy = lonlat(ring, unsigned)
        out.append(xy + xy[:1] if close else xy)
    return {"type": "Polygon", "coordinates": out}
