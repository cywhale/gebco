"""Longitude arithmetic shared by lines and polygons (v0.5.8).

Numerical policy
----------------
``359.975 - 360`` is ``-0.02499999999997726``, not ``-0.025``: a double near
360 only resolves 5.7e-14 degrees, and subtracting 360 exposes that error.

* A longitude moved by a whole turn is rounded to ``LON_DECIMALS`` decimals.
  That restores the double nearest to the decimal the caller wrote, i.e. the
  very bits the signed spelling has, so everything downstream is identical. A
  longitude that needs no move is never touched.
* ``TOL_DEG`` decides when a cell centre is *on* a polygon edge, and when an
  edge spans *exactly* 180 degrees. It covers half a rounding unit (5e-13) plus
  six roundings below 540 degrees (3.4e-13), doubled and rounded up: 2e-12
  degrees, 0.2 micrometres or 5e-10 of a cell. It never moves a coordinate, and
  the cell of a point or line position does not depend on it.

Path policy
-----------
``lon_step`` decides which way an edge goes, for lines and polygons alike:

* the shorter way around the globe;
* exactly 180 degrees, ends strictly on opposite sides of 0: through 180;
* exactly 180 degrees otherwise, i.e. between the 0 and 180 meridians: the way
  the numbers are written, so 180 -> 360 passes 270 but 180 -> 0 passes 90.

The last rule needs the caller's own numbers: never wrap before deciding.
"""
from __future__ import annotations

import numpy as np

LON_DECIMALS = 12
TOL_DEG = 2e-12


def shift_lon(lon: np.ndarray, turns: np.ndarray) -> np.ndarray:
    """Add whole turns. Entries with 0 turns are returned bit-identical."""
    moved = np.round(lon + 360.0 * turns, LON_DECIMALS) + 0.0  # + 0.0: no -0.0
    return np.where(turns == 0, lon, moved)


def wrap_lon(lon) -> np.ndarray:
    """Wrap [-540, 540] to [-180, 180]. Both +180 and -180 are kept: they
    select the last and the first grid column."""
    lon = np.asarray(lon, dtype=float)
    return shift_lon(lon, np.where(lon > 180.0, -1, np.where(lon < -180.0, 1, 0)))


def lon_step(a: float, b: float) -> float:
    """Signed longitudinal length of the edge a -> b, in [-180, 180]."""
    a, b = float(a), float(b)
    d = b - a
    step = d - 360.0 * round(d / 360.0)
    if abs(abs(step) - 180.0) > TOL_DEG:
        return step
    west = float(wrap_lon(a))
    if TOL_DEG < abs(west) < 180.0 - TOL_DEG:
        return 180.0 if west > 0 else -180.0
    return 180.0 if d > 0 else -180.0


def signed_line(lon, lat, half_cell: float) -> tuple[np.ndarray, np.ndarray]:
    """Vertices of a line in [-180, 180], as the line walk expects them.

    Signed longitudes cannot say that an edge written 180 -> 360 leaves +180
    eastwards. For such an edge a vertex is added half a cell beyond the 180
    meridian; the walk then crosses there like any other line.
    """
    raw, lat = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float)
    out = wrap_lon(raw)
    if raw.size < 2 or np.array_equal(out, raw):
        return out, lat

    at, extra_lon, extra_lat = [], [], []
    ends = np.abs(out)
    on_180 = np.abs(ends - 180.0) <= TOL_DEG
    on_0 = ends <= TOL_DEG
    for i in np.flatnonzero((on_180[:-1] & on_0[1:]) | (on_0[:-1] & on_180[1:])).tolist():
        side = np.sign(wrap_lon(raw[i] + lon_step(raw[i], raw[i + 1]) / 2))
        k = i if on_180[i] else i + 1
        if side != np.sign(out[k]):
            other = i + 1 if k == i else i
            at.append(i + 1)
            extra_lon.append(side * (180.0 - half_cell))
            extra_lat.append(lat[k] + (lat[other] - lat[k]) * half_cell / 180.0)
    return np.insert(out, at, extra_lon), np.insert(lat, at, extra_lat)
