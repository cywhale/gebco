"""Continuous longitude frame for polygons (v0.5.8).

GeoJSON longitudes may be signed or unsigned (anything in [-360, 360]). A
polygon is put into one *continuous* frame before any planar operation, so a
ring that crosses 0° or 180° is an ordinary ring and its topology can be
checked and tested as is. The frame starts in [-180, 180) and may extend up to
360° further east, e.g. 179.95 .. 180.05.

Each edge follows ``src.lonmath.lon_step``, like the line path. The exception
is a ring whose coordinates span exactly 360° and make no sense that way (a
global band such as -180 .. 180): it is taken literally.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

import numpy as np
import shapely
from shapely.geometry import Polygon

from src.lonmath import TOL_DEG, lon_step, shift_lon
from src.validation import InvalidInput


def _turns(a: float, b: float) -> int:
    """Whole turns to add to ``b`` so that a -> b has length ``lon_step``."""
    return round((lon_step(a, b) - (b - a)) / 360.0)


def _unwrap(lon: Sequence[float]) -> Optional[np.ndarray]:
    """Turns per vertex of an open ring, or None if it winds around a pole."""
    turns = [0]
    for a, b in zip(lon[:-1], lon[1:]):
        turns.append(turns[-1] + _turns(a, b))
    if turns[-1] + _turns(lon[-1], lon[0]) != 0:
        return None
    return np.asarray(turns)


def _ring_turns(ring: np.ndarray, where: str) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(open_ring, turns)`` for one ring; closes nothing yet."""
    first, last = ring[0], ring[-1]
    is_closed = (
        len(ring) > 1 and first[1] == last[1] and abs(lon_step(first[0], last[0])) <= TOL_DEG
    )
    open_ring = ring[:-1] if is_closed else ring
    if len(open_ring) < 3:
        raise InvalidInput(f"{where}: a polygon ring needs at least 3 distinct positions")

    turns = _unwrap(open_ring[:, 0].tolist())
    if turns is not None and np.ptp(open_ring[:, 0] + 360.0 * turns) > 0:
        return open_ring, turns
    if np.ptp(ring[:, 0]) == 360.0:
        literal = ring[:-1] if np.array_equal(first, last) else ring
        return literal, np.zeros(len(literal), dtype=int)
    if turns is None:
        raise InvalidInput(
            f"{where}: ring encloses a pole; add explicit edges along -180/180 and the pole"
        )
    raise InvalidInput(f"{where}: polygon ring has zero area")


def _shifted(ring: np.ndarray, turns: np.ndarray) -> np.ndarray:
    return np.column_stack([shift_lon(ring[:, 0], turns), ring[:, 1]])


def continuous_polygon(rings: Sequence[np.ndarray], where: str = "polygon") -> Polygon:
    """Build a topologically valid polygon, holes included, in one frame.

    ``rings`` are (N, 2) lon/lat arrays: the exterior, then the holes. Rings
    may be unclosed. Raises ``InvalidInput`` if they do not form a polygon.
    """
    shell, turns = _ring_turns(rings[0], f"{where}[0]")
    lon = shift_lon(shell[:, 0], turns)
    if np.ptp(lon) > 360.0 + TOL_DEG:
        raise InvalidInput(f"{where}[0]: polygon is wider than 360 degrees")
    turns = turns - math.floor((lon.min() + 180.0 + TOL_DEG) / 360.0)
    shell = _shifted(shell, turns)
    if not shapely.is_valid(Polygon(shell)):
        raise InvalidInput(f"{where}[0]: polygon ring is self-intersecting or has zero area")
    if len(rings) == 1:
        return Polygon(shell)

    lo, hi = shell[:, 0].min(), shell[:, 0].max()
    holes = []
    for i, ring in enumerate(rings[1:], start=1):
        hole, turns = _ring_turns(ring, f"{where}[{i}]")
        lon = shift_lon(hole[:, 0], turns)
        mid = (lon.min() + lon.max()) / 2.0
        # The only copy of the hole that can lie inside the exterior ring.
        turns = turns + math.ceil((lo - mid) / 360.0)
        hole = _shifted(hole, turns)
        if (hole[:, 0].min() + hole[:, 0].max()) / 2.0 > hi or not shapely.is_valid(
            Polygon(shell, [hole])
        ):
            raise InvalidInput(
                f"{where}[{i}]: hole is self-intersecting or not inside the exterior ring"
            )
        holes.append(hole)
    polygon = Polygon(shell, holes)
    if not shapely.is_valid(polygon):
        raise InvalidInput(f"{where}: polygon holes overlap each other")
    return polygon


_MAX_STEPS = 500_000  # edge/lattice-line pairs held at once, about 50 MB


def centres_on_rings(polygon: Polygon, xs: np.ndarray, ys: np.ndarray):
    """``(rows, cols)`` of the points of the lattice ``ys`` x ``xs`` that lie
    on any ring of ``polygon``, within ``TOL_DEG``.

    ``contains_xy`` alone would let the last bit of a coordinate decide these.
    Each edge is walked along its longer axis, one lattice line at a time, in
    groups of about ``_MAX_STEPS`` steps: many long edges would otherwise need
    (edges x lattice lines) temporaries.
    """
    xy, ring = shapely.get_coordinates(shapely.get_rings(polygon), return_index=True)
    same = ring[:-1] == ring[1:]
    p, q = xy[:-1][same], xy[1:][same]
    steep = np.abs(q[:, 1] - p[:, 1]) > np.abs(q[:, 0] - p[:, 0])

    def walk(p, q, major, minor):
        # p, q: (major, minor) end points; major, minor: ascending lattices
        first = np.searchsorted(major, np.minimum(p[:, 0], q[:, 0]) - TOL_DEG, "left")
        stop = np.searchsorted(major, np.maximum(p[:, 0], q[:, 0]) + TOL_DEG, "right")
        n = np.where(p[:, 0] == q[:, 0], 0, stop - first)
        group = np.cumsum(n) // _MAX_STEPS
        cuts = np.flatnonzero(np.diff(group)) + 1
        parts = [
            step(p[k], q[k], first[k], n[k], major, minor)
            for k in np.split(np.arange(len(p)), cuts)
        ]
        return tuple(np.concatenate(side) for side in zip(*parts))

    def step(p, q, first, n, major, minor):
        edge = np.repeat(np.arange(len(p)), n)
        i = np.arange(edge.size) - np.repeat(np.cumsum(n) - n, n) + first[edge]
        a, b = p[edge], q[edge]
        t = np.clip((major[i] - a[:, 0]) / (b[:, 0] - a[:, 0]), 0.0, 1.0)
        value = a[:, 1] + t * (b[:, 1] - a[:, 1])
        j = np.searchsorted(minor, value - TOL_DEG)
        hit = minor[np.minimum(j, len(minor) - 1)] <= value + TOL_DEG
        hit &= j < len(minor)
        return i[hit], j[hit]

    if not len(xs) or not len(ys):
        return np.empty(0, dtype=int), np.empty(0, dtype=int)
    rows1, cols1 = walk(p[steep][:, ::-1], q[steep][:, ::-1], ys, xs)
    cols2, rows2 = walk(p[~steep], q[~steep], xs, ys)
    return np.concatenate([rows1, rows2]), np.concatenate([cols1, cols2])
