"""v0.5.8 P1-P3: polygons at 0° / 180°, concave shapes and holes.

Shapes are integer cell units in a continuous frame, so every edge lies
between cell centres and the expected cells are exact (tests/oracle.py).
"""
from __future__ import annotations

import numpy as np
import pytest

import src.config as config
from src.polyhandler import polyhandler
from src.validation import InvalidInput
from src.zprofile import BboxTooLarge
from tests.oracle import ARC, expected_cells, geojson_polygon, polygon_cells

D, Y = 180 * ARC, 9 * ARC
CENTRES = [121 * ARC, 0, D, -D, 200 * ARC]


def rect(a, b, u, v, reverse=False):
    ring = [(a, u), (b, u), (b, v), (a, v)]
    return ring[::-1] if reverse else ring


def move(rings, dx, dy=Y):
    return [[(x + dx, y + dy) for x, y in ring] for ring in rings]


def query(geojson, mode="zonly", sample=1):
    df, _ = polyhandler(geojson, 0, mode, 1, sample)
    return {c: df[c].to_numpy() for c in df.columns}


def assert_polygons(polygons, out):
    """Exact multiset of cells: nothing missing, extra or repeated."""
    got, want = sorted(polygon_cells(polygons, out)), expected_cells(polygons)
    missing, extra = set(want) - set(got), set(got) - set(want)
    assert not missing and not extra, f"{len(missing)} missing, {len(extra)} extra"
    assert len(got) == len(want), "repeated cells"


# --- P1: rectangles -------------------------------------------------------

@pytest.mark.parametrize("unsigned", [False, True])
@pytest.mark.parametrize("lon360", [False, True])
@pytest.mark.parametrize("a, b", [
    (D - 12, D + 12), (-12, 12),                    # across
    (D - 12, D), (D, D + 12), (-12, 0), (0, 12),    # merely touching
    (120 * ARC, 120 * ARC + 24), (200 * ARC, 200 * ARC + 24),
    (175 * ARC, 190 * ARC), (175 * ARC, 185 * ARC),
])
def test_p1_rectangles(global_grid, unsigned, lon360, a, b):
    height = 2 if b - a > 100 else 12
    shape = [rect(a, b, Y, Y + height)]
    out = query(geojson_polygon(shape, unsigned), "zonly" + (",lon360" if lon360 else ""))
    assert_polygons([shape], out)
    lon = out["longitude"]
    assert lon.min() >= (0 if lon360 else -180) and lon.max() <= (360 if lon360 else 180)


def _rectangle(a, b, h=0.05):
    return {"type": "Polygon", "coordinates": [[[a, 9], [b, 9], [b, 9 + h], [a, 9 + h], [a, 9]]]}


@pytest.mark.parametrize("aliases", [
    [(179.95, -179.95), (179.95, 180.05), (-180.05, -179.95), (-180.05, 179.95 + 0.1)],
    [(-0.05, 0.05), (359.95, 0.05), (359.95, 360.05 - 360)],
    [(179.95, 180), (179.95, -180), (-180.05, -180)],
    [(-180, -179.95), (180, 180.05), (180, -179.95)],
])
def test_p1_aliases_are_identical(global_grid, aliases):
    for mode in ("zonly", "zonly,lon360"):
        first, *others = [query(_rectangle(a, b), mode) for a, b in aliases]
        assert len(first["z"]) in (144, 288)
        for other in others:
            for key in first:
                np.testing.assert_array_equal(first[key], other[key])


@pytest.mark.parametrize("a, b, west, east", [
    (-170, 170, 170, 190),      # short edges: 20 degrees across the dateline
    (10, 350, -10, 10),         # ... and across Greenwich
    (-180, 0, -180, 0), (0, 180, 0, 180), (180, 360, 180, 360),
    (-90, 90, 90, 270),         # exactly 180 degrees: through the dateline
    (-180, 180, -180, 180), (0, 360, 0, 360),   # global band, taken literally
])
def test_wide_rectangles_follow_the_documented_convention(global_grid, a, b, west, east):
    shape = [rect(west * ARC, east * ARC, Y, Y + 1)]
    assert_polygons([shape], query(_rectangle(a, b, 1 / ARC)))


def test_wide_polygon_with_intermediate_vertices_is_literal(global_grid):
    lon = [-100, 0, 100]
    ring = [[x, 9] for x in lon] + [[x, 9 + 1 / ARC] for x in reversed(lon)]
    out = query({"type": "Polygon", "coordinates": [ring]})
    assert_polygons([[rect(-100 * ARC, 100 * ARC, Y, Y + 1)]], out)


def test_polar_cap_needs_explicit_edges(global_grid):
    edge = 90 - 3 / ARC
    cap = [[x, edge] for x in range(-150, 180, 60)]
    with pytest.raises(InvalidInput, match="encloses a pole"):
        polyhandler({"type": "Polygon", "coordinates": [cap]}, 0, "zonly", 1, 1)
    explicit = [[-180, 90], [-180, edge]] + cap + [[180, edge], [180, 90]]
    out = query({"type": "Polygon", "coordinates": [explicit]}, sample=5)
    assert len(out["z"]) == 17280


# --- P2: concave ----------------------------------------------------------

C_SHAPE = [(-12, 0), (12, 0), (12, 6), (-6, 6), (-6, 18), (12, 18), (12, 24), (-12, 24)]
COMB = [(-9, 0), (9, 0), (9, 3), (-3, 3), (-3, 6), (9, 6), (9, 9), (-3, 9), (-3, 12), (9, 12), (9, 15), (-9, 15)]


@pytest.mark.parametrize("centre", CENTRES)
@pytest.mark.parametrize("ring", [C_SHAPE, COMB])
@pytest.mark.parametrize("mirror", [1, -1])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode", ["zonly", "lon360", "truncate,zonly"])
def test_p2_concave(global_grid, centre, ring, mirror, reverse, mode):
    ring = [(x * mirror, y) for x, y in ring]
    shape = move([ring[::-1] if reverse else ring], centre)
    if "truncate" in mode:
        assert len(query(geojson_polygon(shape), mode)["z"]) == len(expected_cells([shape]))
    else:
        assert_polygons([shape], query(geojson_polygon(shape), mode))


# --- P3: holes ------------------------------------------------------------

SHELL, C, W, E = rect(-12, 12, 0, 24), rect(-6, 6, 6, 18), rect(-10, -4, 6, 18), rect(4, 10, 6, 18)


@pytest.mark.parametrize("centre", CENTRES)
@pytest.mark.parametrize("unsigned", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("holes, count", [([], 576), ([C], 432), ([W], 504), ([E], 504), ([W, E], 432)])
def test_p3_holes(global_grid, centre, unsigned, reverse, holes, count):
    shape = move([SHELL] + [h[::-1] if reverse else h for h in holes], centre)
    out = query(geojson_polygon(shape, unsigned))
    assert len(out["z"]) == count
    assert_polygons([shape], out)


def test_p3_hole_given_in_the_other_frame(global_grid):
    shape = move([SHELL, W, E], D)
    signed, unsigned = (geojson_polygon(shape, u)["coordinates"] for u in (False, True))
    for rings in ([signed[0], *unsigned[1:]], [unsigned[0], *signed[1:]]):
        assert_polygons([shape], query({"type": "Polygon", "coordinates": rings}))


def test_p3_cells_on_the_boundary_are_excluded(global_grid):
    """Strict containment for the shell and for holes."""
    def through_centres(c0, c1, r0, r1):
        # exactly the grid's own coordinate values: cells c0..c1, r0..r1
        lon, lat = config.ds["lon"].values, config.ds["lat"].values
        x0, x1 = (float(lon[180 * ARC + c]) for c in (c0, c1))
        y0, y1 = (float(lat[90 * ARC + r]) for r in (r0, r1))
        return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]

    for centre in (121 * ARC, 0):
        rings = [
            through_centres(centre - 8, centre + 8, Y, Y + 16),
            through_centres(centre - 3, centre + 3, Y + 5, Y + 11),
        ]
        out = query({"type": "Polygon", "coordinates": rings})
        got = polygon_cells([[[(centre, Y)]]], out)
        assert {(c - centre, r - Y) for c, r in got} == {
            (i, j) for i in range(-7, 8) for j in range(1, 16)
            if not (-3 <= i <= 3 and 5 <= j <= 11)
        }


@pytest.mark.parametrize("centre", CENTRES)
def test_collections_keep_lineid_and_holes(global_grid, centre):
    shapes = [move([SHELL, C], centre), move([C_SHAPE], centre, Y + 40), move([W, rect(-8, -6, 8, 10)], centre, Y + 80)]
    polygons = [geojson_polygon(s) for s in shapes]
    multi = {"type": "MultiPolygon", "coordinates": [p["coordinates"] for p in polygons]}
    collection = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": g} for g in polygons
    ]}
    a, b = (query(g, "zonly,lineid") for g in (multi, collection))
    for key in a:
        np.testing.assert_array_equal(a[key], b[key])
    assert_polygons(shapes, a)
    for i, shape in enumerate(shapes):
        assert (a["lineid"] == i).sum() == len(expected_cells([shape]))


def test_random_star_polygons(global_grid):
    """Arbitrary slopes, concavity and holes, at every seam."""
    rng = np.random.default_rng(58)
    for _ in range(120):
        centre = int(rng.choice(CENTRES))
        n = int(rng.integers(3, 12))
        angle = np.sort(rng.uniform(0, 2 * np.pi, n))
        if np.diff(np.r_[angle, angle[0] + 2 * np.pi]).max() > 3:
            continue  # the origin must be inside
        shell = np.c_[np.cos(angle), np.sin(angle)] * rng.uniform(8, 40, n)[:, None]
        rings = [shell, shell[::-1] * rng.uniform(0.2, 0.7)][: int(rng.integers(1, 3))]
        shape = move([[tuple(p) for p in ring.tolist()] for ring in rings], centre)
        out = query(geojson_polygon(shape, bool(rng.integers(2)), close=bool(rng.integers(2))))
        assert_polygons([shape], out)


# --- output contract ------------------------------------------------------

@pytest.mark.parametrize("sample", [1, 5, 9])
@pytest.mark.parametrize("centre", CENTRES)
def test_stride_lattice_and_order(global_grid, centre, sample):
    """Each side of the dateline is sampled from its own south-west corner;
    rows are sorted by longitude, then north to south."""
    shape = move([rect(-30, 30, 0, 24), C], centre)
    west_edge = centre - 30
    out = query(geojson_polygon(shape), "zonly,lon360", sample)
    cells = polygon_cells([shape], out)
    sides = [west_edge] if centre not in (D, -D) else [west_edge, centre]
    want = []
    for k, start in enumerate(sides):
        end = sides[k + 1] if k + 1 < len(sides) else centre + 30
        want += [
            (c, r)
            for c in range(start, end, sample)
            for r in reversed(range(Y, Y + 24, sample))
        ]
    allowed = set(expected_cells([shape]))
    assert cells == [c for c in want if c in allowed]


def test_signed_dateline_order_is_unchanged(global_grid):
    lon = query(_rectangle(179.95, -179.95))["longitude"]
    west, east = lon[lon < 0], lon[lon > 0]
    assert (np.sign(lon[:144]) == -1).all() and (np.sign(lon[144:]) == 1).all()
    assert (np.diff(west) <= 0).all() and (np.diff(east) <= 0).all()


@pytest.mark.parametrize("batch", [0, 1, 50, 10**6])
def test_batching_does_not_change_the_result(global_grid, monkeypatch, batch):
    monkeypatch.setattr(config, "POLYGON_BATCH_CELLS", batch)
    shape = move([SHELL, W, E], D)
    assert_polygons([shape], query(geojson_polygon(shape)))


def test_polygon_cap_still_applies_per_side(global_grid, monkeypatch):
    monkeypatch.setattr(config, "MAX_POLYGON_CELLS", 1000)
    query(_rectangle(179.95, 180.05))  # 288 cells; v0.5.7 planned a million
    with pytest.raises(BboxTooLarge) as exc:
        query(_rectangle(170, 171))
    assert exc.value.kind == "polygon_cells"
    assert global_grid.cells_read < 1000


@pytest.mark.parametrize("mode", ["", "zonly", "lineid", "zonly,lineid", "row"])
def test_mixed_line_and_polygon_collection(global_grid, api, mode):
    """Lines always carry lineid and polygons do not: v0.5.7 returned 500."""
    line = {"type": "LineString", "coordinates": [[121, 9.002], [121.05, 9.002]]}
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": g}
        for g in (_rectangle(121, 121.05), line, _rectangle(179.95, 180.05))
    ]}
    response = api(jsonsrc=fc, mode=mode, sample=1)
    assert response.status_code == 200
    body = response.json()
    ids = [r["lineid"] for r in body] if mode == "row" else body["lineid"]
    assert ids.count(0) == 144 and ids.count(1) == 14 and ids.count(2) == 288
    assert ids == sorted(ids)


def test_polygon_only_columns_are_unchanged(global_grid, api):
    for mode, keys in {"": ["longitude", "latitude", "z", "distance"], "zonly": ["longitude", "latitude", "z"]}.items():
        assert list(api(jsonsrc=_rectangle(121, 121.05), mode=mode).json()) == keys


def test_sample_defaults_to_5_for_polygons_only(global_grid, api):
    polygon = api(jsonsrc=_rectangle(121, 121.05), mode="zonly").json()
    assert len(polygon["z"]) == 9
    line = {"type": "LineString", "coordinates": [[121, 9.002], [121.05, 9.002]]}
    assert api(jsonsrc=line, sample=5).json() == api(jsonsrc=line, sample=1).json()
