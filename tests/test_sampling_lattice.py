"""v0.5.8 round 3: which cells ``sample`` > 1 picks from a polygon.

Policy: on each side of 180 the first sampled column (row) is the westernmost
(southernmost) one whose centre is not more than a quarter cell before the
bounding box; after that every ``sample``-th. The oracle below applies it with
exact rationals and integer indices. Coordinates are written in units of 1/960
degree, a quarter cell: centres are ``4k + 2``, grid lines ``4k`` and the
critical edges, a centre plus a quarter cell, ``4k + 3``.
"""
from __future__ import annotations

import math
from fractions import Fraction as F

import numpy as np
import pytest

from src.polyhandler import polyhandler
from tests.oracle import N_LAT, N_LON, z_at

U = 960
Y = 9 * U
TINY = F(U, 10**9)  # 1e-9 degrees, a 0.1 mm step: far above rounding noise


# --- oracle ----------------------------------------------------------------

def inside(rings, x, y):
    """Strictly inside, exactly; on an edge is outside."""
    odd = False
    for ring in rings:
        for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
            cross = (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0)
            if cross == 0 and min(x0, x1) <= x <= max(x0, x1) and min(y0, y1) <= y <= max(y0, y1):
                return False
            if (y0 > y) != (y1 > y):
                odd ^= (cross < 0) == (y1 < y0)
    return odd


def first(edge):
    """Index of the first centre (4k + 2) at or after a quarter cell (1) before."""
    return math.ceil(F(edge - 1 - 2) / 4)


def expected(rings, sample, lon360=False):
    """[(column, row)] in the order of the response."""
    shell, seam = rings[0], 180 * U
    xs = [x for x, _ in shell]
    crosses = min(xs) < seam < max(xs)
    sides = []
    for west, east in ((min(xs), seam), (seam, max(xs))) if crosses else ((min(xs), max(xs)),):
        ys = [y for x, y in shell if west <= x <= east]
        for (x0, y0), (x1, y1) in zip(shell, shell[1:] + shell[:1]):
            if crosses and (x0 < seam) != (x1 < seam):
                ys.append(y0 + F(y1 - y0) * (seam - x0) / (x1 - x0))
        col0 = max(first(west), seam // 4 if crosses and west == seam else -(10**9))
        cols = [c for c in range(col0, math.ceil(east / 4) + 1, sample) if west <= 4 * c + 2 <= east]
        rows = [r for r in range(first(min(ys)), math.ceil(max(ys) / 4) + 1, sample)]
        sides.append([(c, r) for c in cols for r in rows[::-1] if inside(rings, 4 * c + 2, 4 * r + 2)])
    cells = [cell for side in sides for cell in side]
    if crosses and not lon360:
        cells.sort(key=lambda cr: (-cr[0], -cr[1]))
        # signed output lists -180.. before ..180
    return [((c + N_LON // 2) % N_LON, r + N_LAT // 2) for c, r in cells]


def spellings(rings):
    """The same rings as signed, 0-360 and continuous longitudes, the last two
    both rounded from the exact value and computed from the signed double."""
    signed = [[[float(F(x, U) - (360 if x >= 180 * U else 0)), float(F(y, U))] for x, y in r] for r in rings]
    yield "signed", signed
    yield "exact 0-360", [[[float(F(x, U) % 360), float(F(y, U))] for x, y in r] for r in rings]
    yield "computed 0-360", [[[x + 360 if x < 0 else x, y] for x, y in r] for r in signed]
    yield "continuous", [[[float(F(x, U)), float(F(y, U))] for x, y in r] for r in rings]


def check(rings, samples=(1, 5, 9)):
    for sample in samples:
        for mode in ("zonly", "zonly,lon360"):
            want = expected(rings, sample, "lon360" in mode)
            col, row = (np.array([c[k] for c in want], dtype=np.int64) for k in (0, 1))
            lon = -180 + (col + 0.5) / 240
            if "lon360" in mode:
                lon = np.where(lon < 0, lon + 360, lon)
            for name, coords in spellings(rings):
                df = polyhandler({"type": "Polygon", "coordinates": coords}, 0, mode, 1, sample)[0]
                label = f"{name}, sample={sample}, {mode}"
                assert df.height == len(want), label
                np.testing.assert_allclose(df["longitude"].to_numpy(), lon, rtol=0, atol=1e-9, err_msg=label)
                np.testing.assert_allclose(df["latitude"].to_numpy(), -90 + (row + 0.5) / 240, rtol=0, atol=1e-9, err_msg=label)
                np.testing.assert_array_equal(df["z"].to_numpy(), z_at(col, row), err_msg=label)


def rect(west, south, width=60, height=50):
    return [(west, south), (west + width, south), (west + width, south + height), (west, south + height)]


# --- cases -----------------------------------------------------------------

def test_reported_case(global_grid):
    """[-5/960, 0.05] x [9, 9.05]: 6 rows signed, 9 rows unsigned."""
    check([[(-5, Y), (48, Y), (48, Y + 48), (-5, Y + 48)]])


@pytest.mark.parametrize("j", range(1, 24))
def test_rectangles_across_zero(global_grid, j):
    """West edge a quarter cell east of the j-th centre west of 0."""
    check([[(-4 * j + 3, Y), (48, Y), (48, Y + 48), (-4 * j + 3, Y + 48)]], samples=(5, 9))


@pytest.mark.parametrize("nudge", [0, TINY, -TINY])
@pytest.mark.parametrize("offset", [0, 1, 2, 3])  # grid line, centre - 1/4, centre, centre + 1/4
@pytest.mark.parametrize("centre", [121, -61, 0, 180, 270])
def test_west_edge(global_grid, centre, offset, nudge):
    for k in (-5, -8, -10):
        check([rect(centre * U + 4 * k + offset + nudge, Y + 1)], samples=(1, 5))


@pytest.mark.parametrize("nudge", [0, TINY, -TINY])
@pytest.mark.parametrize("offset", [0, 1, 2, 3])
@pytest.mark.parametrize("south", [-61, 0, 23])
def test_south_edge(global_grid, south, offset, nudge):
    for k in (-5, -8, -10):
        check([rect(121 * U + 1, south * U + 4 * k + offset + nudge)], samples=(1, 5))


@pytest.mark.parametrize("centre", [121, 0, 180])
def test_holes_and_concave(global_grid, centre):
    x, y = centre * U, Y
    for off in (-37, -21, -13):  # all 4k + 3
        shell = [(x + off, y + 3), (x + 71, y + 3), (x + 71, y + 90), (x + 20, y + 31), (x + off, y + 90)]
        hole = [(x + off + 11, y + 10), (x + off + 11, y + 26), (x + off + 43, y + 26), (x + off + 43, y + 10)]
        check([shell])
        check([shell, hole])


@pytest.mark.parametrize("half", [47, 50, 71])
@pytest.mark.parametrize("south", [3, 31, 59, 87, 115])
def test_south_edge_of_a_side_is_a_crossing(global_grid, half, south):
    """A slanted south edge: the west side's lowest latitude is where the edge
    meets 180, computed and not given."""
    x, y = 180 * U, Y + south
    check([[(x - half, y + 29), (x + half, y - 29), (x + half, y + 150), (x - half, y + 150)]], samples=(1, 5))


def test_five_decimals_can_reach_the_critical_latitude(global_grid):
    """All inputs have five decimals or fewer, but the south edge meets 180 at
    9.003125, a quarter cell past a centre. v0.5.7 returned 59 cells."""
    ring = [[179.95, 9.00625], [-179.95, 9], [-179.95, 9.2], [179.95, 9.2], [179.95, 9.00625]]
    df = polyhandler({"type": "Polygon", "coordinates": [ring]}, 0, "zonly", 1, 5)[0]
    assert df.height == 56
    check([[(F(17995 * U, 100), F(900625 * U, 10**5)), (F(18005 * U, 100), Y),
            (F(18005 * U, 100), F(92 * U, 10)), (F(17995 * U, 100), F(92 * U, 10))]])


def steep_seam_cells(decimals, sample):
    """Cells of both spellings of a polygon whose steep south edge (slope 16)
    meets 180 at 9.003125."""
    west = round(179.9750000000004, decimals)
    out = []
    for east in (-west, round(360 - west, decimals)):
        ring = [[west, 9.403125], [east, 8.603125], [east, 9.5], [west, 9.5], [west, 9.403125]]
        df = polyhandler({"type": "Polygon", "coordinates": [ring]}, 0, "zonly", 1, sample)[0]
        out.append(list(df.select("longitude", "latitude", "z").iter_rows()))
    return out


@pytest.mark.parametrize("sample", [1, 5, 9])
@pytest.mark.parametrize("decimals", [12, 11, 9, 6, 3])
def test_steep_seam_edge_with_up_to_12_decimals(global_grid, decimals, sample):
    signed, unsigned = steep_seam_cells(decimals, sample)
    assert signed and signed == unsigned


@pytest.mark.xfail(strict=False, reason=(
    "Known limit, accepted for v0.5.8: longitudes with more than 12 decimals differ by up to 5e-13 "
    "degrees between spellings; a steep edge across 180 multiplies that beyond TOL_DEG, and the "
    "crossing lies exactly on a critical latitude. See the spec, round 3.1. An XPASS means it is fixed."))
@pytest.mark.parametrize("sample", [5, 9])
def test_steep_seam_edge_with_13_decimals(global_grid, sample):
    signed, unsigned = steep_seam_cells(13, sample)
    assert signed == unsigned


def test_ring_walk_memory_is_bounded(monkeypatch):
    """Many edges that all span the lattice: temporaries must not grow with
    their product, and the grouping must not change the result."""
    import tracemalloc

    from shapely.geometry import Polygon

    import src.lonframe as lonframe

    def comb(teeth):  # vertical and slanted edges, 4 x 4 degrees
        x = np.linspace(0, 4, 2 * teeth + 1)
        y = np.where(np.arange(x.size) % 2, 4.0, 0.01)
        return Polygon(np.r_[np.c_[x, y], [[4, -0.1], [0, -0.1]]])

    lattice = (np.arange(960) + 0.5) / 240
    big = comb(1500)
    assert big.is_valid
    tracemalloc.start()
    lonframe.centres_on_rings(big, lattice, lattice)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 80e6  # 260 MB without groups

    square = Polygon([(lattice[3], lattice[5]), (lattice[90], lattice[5]), (lattice[90], lattice[60])])
    for polygon in (square, comb(40)):
        whole = lonframe.centres_on_rings(polygon, lattice, lattice)
        with monkeypatch.context() as m:
            m.setattr(lonframe, "_MAX_STEPS", 7)
            split = lonframe.centres_on_rings(polygon, lattice, lattice)
        for a, b in zip(whole, split):
            np.testing.assert_array_equal(a, b)
    assert len(lonframe.centres_on_rings(square, lattice, lattice)[0]) >= 88 + 55
