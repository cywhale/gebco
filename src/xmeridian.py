"""Cross-meridian breakpoint insertion for polylines.

Longitudes are signed ([-180, 180]). Every edge follows the *shorter* way
around the globe. An edge that strictly crosses 0° or 180° is cut there: one
point is inserted on each side of the seam and the line walk treats the two
sides as separate runs.

v0.5.4 H9 — output is accumulated in Python lists, so long polylines are O(n).

v0.5.8 — two geometry fixes (specs/v0.5.8_geometry_correctness_plan.md):

* L1: a vertex exactly on 0° *touches* the seam, it does not cross it.
  Crossing now requires strictly opposite signs. Previously ``0 -> 0.05`` was
  classified as a 180° crossing and walked around the world.
* L2: the crossing latitude is interpolated on the crossing edge itself.
  Previously the slope came from the next crossing (or the last vertex), so a
  later vertex moved an earlier crossing. The slope-dependent seam offset is
  also per edge now instead of leaking into later crossings.

For a single crossing edge with no vertex on the seam the result is
float-identical to v0.5.7.
"""
import numpy as np
import src.config as config
from src.lonmath import lon_step


def whichSide(l1a, l2a):
    """Classify the seam an edge crosses: 'cross-zero' (0°), 'away-zero'
    (180°), or None when it crosses neither.

    The direction comes from ``lon_step``, which polygons use as well.
    """
    a, b = l1a[0], l2a[0]
    if not (a < 0 < b or b < 0 < a):
        return None
    direct = abs(lon_step(a, b) - (b - a)) < 180  # else a whole turn apart
    return "cross-zero" if direct else "away-zero"


def _seam_points(x0, y0, x1, y1, side, basex, arc):
    """Cut the edge (x0,y0)->(x1,y1) at a seam.

    Returns ``(before, after)``: the points to insert on the near side and on
    the far side of the seam (each a list of zero or one ``(x, y)``). The
    break always falls between them.
    """
    sgn0 = 1.0 if x0 > 0 else -1.0
    half_cell = 0.5 / arc

    # `rel(x)` is the signed offset from the seam; it is continuous across it.
    if side == "cross-zero":
        def rel(x):
            return x

        def at(dist, sgn):
            return sgn * dist

        def within(x, dist):
            return abs(x) <= dist

        def shrink(x, sgn):
            return x * 0.1
    else:
        def rel(x):
            return x - basex if x > 0 else x + basex

        def at(dist, sgn):
            return sgn * (basex - dist)

        def within(x, dist):
            return abs(x) >= basex - dist

        def shrink(x, sgn):
            return 0.5 * (sgn * basex + x)

    u0, u1 = rel(x0), rel(x1)
    if u0 == u1:
        # Both ends are the 180° meridian (-180 <-> 180): there is no slope.
        # Any latitude difference is walked on the +180 side, in either
        # direction, so that the reversed line reads the same cells.
        if y0 == y1:
            return [], []
        return ([(x0, y1)], []) if x0 > 0 else ([], [(x1, y0)])

    m = (y1 - y0) / (u1 - u0)
    b = y0 - m * u0

    def point(x):
        return (x, m * rel(x) + b)

    if abs(m) <= 1:
        # Shallow: stop at the centre of the cell on each side, unless the
        # vertex is already at least that close.
        before = [] if within(x0, half_cell) else [point(at(half_cell, sgn0))]
        after = [] if within(x1, half_cell) else [point(at(half_cell, -sgn0))]
        return before, after

    # Steep: move closer so that the jump stays within one latitude row.
    dist = abs((0.499 / arc) / m)

    def steep(x, u, sgn):
        if u == 0:  # the vertex is on the seam: nothing left to cut
            return []
        return [point(shrink(x, sgn) if within(x, dist) else at(dist, sgn))]

    return steep(x0, u0, sgn0), steep(x1, u1, -sgn0)


def crossBoundary(lon, lat):
    """Insert break-points where the polyline crosses 0° or 180°.

    Returns ``(newx, newy, newidx, autoFly)`` where ``newx`` / ``newy``
    are the rewritten polyline coordinates, ``newidx`` indexes the last point
    before each break inside the rewritten arrays (terminated with -1), and
    ``autoFly`` is the per-crossing classification.
    """
    no_break = np.asarray([-1], dtype=int)
    if len(lon) < 2:
        return (lon, lat, no_break, [])

    sgn = np.sign(lon)
    crossing = np.flatnonzero(sgn[:-1] * sgn[1:] < 0)
    if crossing.size == 0:
        return (lon, lat, no_break, [])

    newx: list[float] = []
    newy: list[float] = []
    newidx: list[int] = []
    autoFly: list[str] = []
    preidx = 0

    for i in crossing.tolist():
        # Unmodified vertices up to and including the start of this edge.
        newx.extend(float(v) for v in lon[preidx : i + 1])
        newy.extend(float(v) for v in lat[preidx : i + 1])
        side = whichSide([lon[i]], [lon[i + 1]])
        autoFly.append(side)
        before, after = _seam_points(
            float(lon[i]), float(lat[i]), float(lon[i + 1]), float(lat[i + 1]),
            side, config.basex, config.arc,
        )
        for x, y in before:
            newx.append(x)
            newy.append(y)
        newidx.append(len(newx) - 1)
        for x, y in after:
            newx.append(x)
            newy.append(y)
        preidx = i + 1

    newx.extend(float(v) for v in lon[preidx:])
    newy.extend(float(v) for v in lat[preidx:])
    newidx.append(-1)

    return (
        np.asarray(newx, dtype=float),
        np.asarray(newy, dtype=float),
        np.asarray(newidx, dtype=int),
        autoFly,
    )
