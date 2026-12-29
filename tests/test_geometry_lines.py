"""v0.5.8 L1-L4: lines at and across 0° / 180°, against tests/oracle.py."""
from __future__ import annotations

import numpy as np
import pytest

import src.config as config
from src.line_planner import plan_line_cells
from src.xmeridian import crossBoundary, whichSide
from src.zprofile import zprofile
from tests.oracle import ARC, assert_line, lonlat, wrap

ZERO, DATELINE = 0, 180 * ARC
Y = 9 * ARC + 0.48  # latitude 9.002


def run(points, mode="", *, seam_sign=None):
    """Profile through ``points`` (cell units). ``seam_sign`` picks -180 or
    +180 for vertices exactly on the dateline."""
    lon = np.array([p[0] for p in lonlat(points)])
    if seam_sign is not None:
        lon = np.where(np.abs(lon) == 180, seam_sign * 180.0, lon)
    lat = np.array([y / ARC for _, y in points])
    df = zprofile(lon, lat, f"dataframe,{mode}", 1)
    return {c: df[c].to_numpy() for c in df.columns}


@pytest.mark.parametrize("seam", [ZERO, DATELINE])
@pytest.mark.parametrize("mode", ["", "zonly"])
@pytest.mark.parametrize("seam_sign", [1, -1])
@pytest.mark.parametrize(
    "xs",
    [
        (0, 12), (12, 0), (-12, 0), (0, -12),           # touches at one end
        (-12, 0, 12), (12, 0, -12),                     # crosses at a vertex
        (-12, 0, -12), (12, 0, 12),                     # touches and returns
        (0, 0, 12), (-12, 0, 0, 12),                    # repeated seam vertex
        (0.24, -12), (-0.24, 12), (-12, 0.24, -12),     # within half a cell
        (-0.2, 0.2), (0.2, -0.2, 0.2),
        (-12, 12, -12, 12),
    ],
)
@pytest.mark.parametrize("slope", [0, 0.3, -4])
def test_seam_vertices(global_grid, seam, mode, seam_sign, xs, slope):
    points = [(seam + x, Y + slope * k * 6) for k, x in enumerate(xs)]
    assert_line(points, run(points, mode, seam_sign=seam_sign))


def test_l1_short_line_from_zero_stays_local():
    for lon in ([0.0, 0.05], [0.05, 0.0]):
        plan = plan_line_cells(np.array(lon), np.array([9.002, 9.002]), 240, 180, 90)
        assert len(plan.loc) < 20
        assert plan.loc[:, 0].min() >= -1 / ARC and plan.loc[:, 0].max() <= 0.05 + 1 / ARC


@pytest.mark.parametrize("a, b, side", [
    (0, 0.05, None), (0.05, 0, None), (-0.05, 0, None), (0, 180, None), (-180, 0, None),
    (180, 179, None), (-0.05, 0.05, "cross-zero"), (180, -179.95, "away-zero"),
    (-180, 180, "away-zero"), (-90, 90, "away-zero"), (-89, 90, "cross-zero"),
])
def test_which_side(a, b, side):
    assert whichSide([a], [b]) == side


@pytest.mark.parametrize("dlat", [0, 0.05])
def test_meridional_edge_along_the_dateline(global_grid, dlat):
    """-180 -> 180 has no longitude extent; it used to divide by zero."""
    df = zprofile(np.array([-180.0, 180.0]), np.array([9.002, 9.002 + dlat]), "dataframe", 1)
    points = [(DATELINE, Y), (DATELINE, Y + dlat * ARC)]
    assert_line(points, {c: df[c].to_numpy() for c in df.columns})
    assert df["distance"].sum() == pytest.approx(dlat * 110.6, abs=0.6)


# --- L2 -------------------------------------------------------------------

@pytest.mark.parametrize("seam", [ZERO, DATELINE])
@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("tail", [(24, 21.6), (24, -300), (-12, 40), (12, 90)])
def test_l2_later_vertices_do_not_move_an_earlier_crossing(seam, direction, tail):
    def cut(points):
        lon, lat = (np.array(v) for v in zip(*lonlat(points)))
        x, y, brk, _ = crossBoundary(lon, lat)
        return x[brk[0]:brk[0] + 2], y[brk[0]:brk[0] + 2]

    head = [(seam - 12 * direction, Y), (seam + 12 * direction, Y)]
    more = (seam + tail[0] * direction, Y + tail[1])
    alone, extended = cut(head), cut(head + [more])
    np.testing.assert_array_equal(alone, extended)
    np.testing.assert_allclose(extended[1], Y / ARC, atol=1e-12)


@pytest.mark.parametrize("mode", ["", "zonly"])
def test_l2_steep_then_shallow_crossing(global_grid, mode):
    """The seam offset of a steep crossing must not leak into the next one."""
    points = [(-3, Y), (3, Y + 200), (-40, Y + 210), (30, Y + 212)]
    for seam in (ZERO, DATELINE):
        shifted = [(x + seam, y) for x, y in points]
        assert_line(shifted, run(shifted, mode))


@pytest.mark.parametrize("sparse", [True, False])
@pytest.mark.parametrize("mode", ["", "zonly"])
def test_random_polylines(global_grid, monkeypatch, sparse, mode):
    monkeypatch.setattr(config, "LINE_SPARSE_MIN_CELLS", 1 if sparse else 10**18)
    rng = np.random.default_rng(58)
    for _ in range(150):
        seam = int(rng.choice([ZERO, DATELINE]))
        n = int(rng.integers(2, 7))
        xs = rng.uniform(-30, 30, n) * rng.choice([1, 0.02, 0], n, p=[0.7, 0.2, 0.1])
        ys = Y + np.cumsum(rng.uniform(-40, 40, n) * rng.choice([0, 0.05, 1], n))
        points = [(seam + float(x), float(y)) for x, y in zip(xs, ys)]
        assert_line(points, run(points, mode, seam_sign=int(rng.choice([-1, 1]))))


def test_planner_and_distance_path_agree(global_grid):
    rng = np.random.default_rng(1)
    for _ in range(100):
        lon = wrap(rng.choice([0, 180]) + rng.uniform(-0.1, 0.1, 5) * rng.choice([0, 1], 5, p=[0.2, 0.8]))
        lat = 9.002 + rng.uniform(-0.1, 0.1, 5)
        plan = plan_line_cells(lon, lat, 240, 180, 90)
        df = zprofile(lon, lat, "dataframe", 1)
        np.testing.assert_array_equal(plan.loc, df.select("longitude", "latitude").to_numpy())


def test_cross_180_line_still_reads_only_touched_chunks(global_grid):
    points = [(DATELINE - 1200, Y), (DATELINE + 1200, Y + 1200)]
    assert_line(points, run(points, ""))
    assert global_grid.cells_read <= 4 * 675 * 2700


# --- L3: the same line through every input form ---------------------------

PATHS = {
    "dateline": [(DATELINE - 12, Y), (DATELINE + 12, Y)],
    "greenwich": [(-12, Y), (12, Y)],
    "ends-on-dateline": [(DATELINE - 12, Y), (DATELINE, Y)],
    "west": [(200 * ARC, Y), (200 * ARC + 9, Y + 5)],
}


@pytest.mark.parametrize("name", PATHS)
@pytest.mark.parametrize("unsigned", [False, True])
@pytest.mark.parametrize("extra", ["zonly", "truncate", "lineid"])
@pytest.mark.parametrize("lon360", [False, True])
def test_l3_input_forms_agree(global_grid, api, name, unsigned, extra, lon360):
    points = PATHS[name]
    xy = lonlat(points, unsigned)
    mode = extra + (",lon360" if lon360 else "")
    feature = {"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": xy}}
    forms = {
        "line": {"type": "LineString", "coordinates": xy},
        "multiline": {"type": "MultiLineString", "coordinates": [xy]},
        "multipoint": {"type": "MultiPoint", "coordinates": xy},
        "feature": feature,
        "collection": {"type": "FeatureCollection", "features": [feature]},
        "geometrycollection": {"type": "GeometryCollection", "geometries": [feature["geometry"]]},
    }
    answers = {k: api(jsonsrc=v, mode=mode) for k, v in forms.items()}
    if unsigned == lon360:  # the lon/lat array contract is unchanged
        lon, lat = (list(v) for v in zip(*xy))
        answers["arrays"] = api(jsonsrc={"longitude": lon, "latitude": lat}, mode=mode)
        answers["query"] = api(lon=",".join(map(repr, lon)), lat=",".join(map(repr, lat)), mode=mode)
    reference = answers["line"].json()
    assert_line(points, reference, lon360=lon360, truncated=extra == "truncate")
    for form, response in answers.items():
        assert response.status_code == 200, (form, response.text)
        body = response.json()
        for key in ("longitude", "latitude", "z") + (("distance",) if extra != "zonly" else ()):
            assert body[key] == reference[key], (form, key)


@pytest.mark.parametrize("lon, expected", [(180.05, -179.95), (-180.05, 179.95), (359.9, -0.1), (180, 180), (-180, -180)])
def test_l3_single_points(global_grid, api, lon, expected):
    for mode, want in (("zonly", expected), ("zonly,lon360", expected % 360)):
        body = api(jsonsrc={"type": "Point", "coordinates": [lon, 9.002]}, mode=mode).json()
        assert body["longitude"] == [pytest.approx(want)]


def test_connect_pt_normalises_too(global_grid, api):
    points = PATHS["dateline"]
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": p}}
        for p in lonlat(points, unsigned=True)
    ]}
    body = api(jsonsrc=fc, mode="connect_pt,zonly").json()
    assert_line(points, body)
    assert set(body["lineid"]) == {0}


def test_lonlat_array_contract_is_unchanged(global_grid, api):
    lat = "9,9"
    assert api(lon="179.95,180.05", lat=lat).status_code == 400
    assert api(lon="-0.05,0.05", lat=lat, mode="lon360").status_code == 400
    assert api(lon="359.95,360", lat=lat, mode="lon360,zonly").json()["longitude"][-1] == 0
