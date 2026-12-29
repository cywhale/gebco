"""v0.5.8 round 2: one position, one cell (R1); one edge, one way (R3).

R1 compares the answers for equivalent spellings with each other. The path
oracle cannot do that: it accepts either neighbour of a grid line.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

import src.config as config
from src.line_planner import gridded_arcsec, plan_line_cells
from src.lonframe import continuous_polygon
from src.lonmath import TOL_DEG, lon_step, wrap_lon
from src.polyhandler import polyhandler
from src.zprofile import zprofile
from tests.oracle import ARC, N_LON, assert_line, z_at

LAT = 9.002


def unsigned(lon):
    """The 0-360 spelling a client would send."""
    return lon + 360 if lon < 0 else lon


def decimal(value):
    return float(f"{value:.9f}")


def run(geojson, mode="zonly", sample=1):
    df, _ = polyhandler(geojson, 0, mode, 1, sample)
    return {c: df[c].to_numpy() for c in df.columns}


def assert_same(a, b, tol=1e-11):
    assert list(a) == list(b)
    assert len(a["z"]) == len(b["z"])
    np.testing.assert_array_equal(a["z"], b["z"])
    for key in a:
        np.testing.assert_allclose(a[key], b[key], rtol=0, atol=tol)


def v057_index(x, base):
    """The v0.5.7 cell rule, copied. Signed queries must keep these results,
    including the float noise on grid lines (owner decision, spec D5)."""
    idx = int((int(x) + base) * ARC + np.ceil((x - int(x)) * ARC))
    return idx - 1 if idx > 0 else 0


def line_cell(lon, lat):
    return v057_index(lon, 180), v057_index(lat, 90)


def geometry(kind, points):
    return {
        "Point": {"type": "Point", "coordinates": points[0]},
        "MultiPoint": {"type": "MultiPoint", "coordinates": points},
        "LineString": {"type": "LineString", "coordinates": points},
        "MultiLineString": {"type": "MultiLineString", "coordinates": [points, points[::-1]]},
    }[kind]


# --- R1: points and lines -------------------------------------------------

@pytest.mark.parametrize("mode", ["zonly", "", "lon360,zonly", "truncate"])
def test_r1_reported_point_and_line(global_grid, api, mode):
    pairs = [
        ([[-0.025, LAT]], [[359.975, LAT]], "Point"),
        ([[-0.025, LAT], [0.025, LAT]], [[359.975, LAT], [0.025, LAT]], "LineString"),
    ]
    for a, b, kind in pairs:
        a, b = (api(jsonsrc=geometry(kind, p), mode=mode).json() for p in (a, b))
        assert a == b
        assert a["z"][0] == int(z_at(*line_cell(-0.025, LAT)))


@pytest.mark.parametrize("per_degree, decimals", [(1, 0), (2, 1), (10, 1), (20, 2), (80, 4), (100, 2)])
@pytest.mark.parametrize("nudge", [0, 1e-9, -1e-9, 1e-6, -1e-6])
def test_r1_cells_of_common_coordinates(per_degree, decimals, nudge):
    """Every multiple of 1, 0.5, 0.1, 0.05, 0.0125 and 0.01 degrees: signed
    input keeps its v0.5.7 cell, and 0-360 input selects the same cell."""
    k = np.arange(-180 * per_degree + (nudge < 0), 180 * per_degree + (nudge <= 0))
    signed = [float(f"{v / per_degree:.{decimals}f}") + nudge for v in k.tolist()]
    signed = [float(f"{v:.10f}") for v in signed]
    alias = [float(f"{v + 360:.10f}") if v < 0 else v for v in signed]
    np.testing.assert_array_equal(wrap_lon(signed), signed)
    np.testing.assert_array_equal(wrap_lon(alias), np.where(np.array(signed) == -180, 180, signed))
    want = [v057_index(v, 180) for v in signed]
    assert [gridded_arcsec(v, 180, ARC) for v in signed] == want
    got = [gridded_arcsec(v, 180, ARC) for v in wrap_lon(alias).tolist()]
    assert got[1:] == want[1:]  # -180 / +180 is the documented exception
    lat = [v / 2 for v in signed]
    assert [gridded_arcsec(v, 90, ARC) for v in lat] == [v057_index(v, 90) for v in lat]


@pytest.mark.parametrize("kind", ["Point", "MultiPoint", "LineString", "MultiLineString"])
@pytest.mark.parametrize("mode", ["zonly", "", "truncate", "lon360"])
@pytest.mark.parametrize("sparse", [False, True])
def test_r1_aliases_agree(global_grid, monkeypatch, kind, mode, sparse):
    monkeypatch.setattr(config, "LINE_SPARSE_MIN_CELLS", 1 if sparse else 10**18)
    rng = np.random.default_rng(21)
    for k in range(12 if sparse else 60):
        centre = [0, 0, 180, -121][k % 4]
        n = int(rng.integers(2, 5))
        cells = rng.integers(-12, 13, n) + rng.choice([0, 0.5, 0.75, 1e-7, -1e-7], n)
        rows = 9 * ARC + rng.integers(-12, 13, n) + rng.choice([0, 0.48], n)
        lon = [decimal(centre + c / ARC) for c in cells]
        signed = [v - 360 if v > 180 else v for v in lon]
        signed = [v for v in map(decimal, signed)]
        pts = [[x, decimal(y / ARC)] for x, y in zip(signed, rows)]
        alias = [[unsigned(x), y] for x, y in pts]
        some = [p if rng.random() < 0.5 else q for p, q in zip(pts, alias)]
        want = run(geometry(kind, pts), mode)
        for other in (alias, some):
            assert_same(want, run(geometry(kind, other), mode))


def test_r1_full_precision_longitudes(global_grid):
    """17 significant digits: 360 - x is no longer exact, the cells still are.
    Not covered: a repeating decimal exactly on a grid line (see the spec)."""
    rng = np.random.default_rng(22)
    for k in range(200):
        c = rng.integers(-15, 0, 2) + rng.uniform(0.01, 0.74, 2)
        lon = [float(c[0]) / ARC, float(-c[1]) / ARC]
        pts = [[lon[0], LAT], [lon[1], LAT + float(rng.uniform(-0.02, 0.02))]]
        alias = [[x % 360, y] for x, y in pts]
        assert_same(run(geometry("LineString", pts)), run(geometry("LineString", alias)))


# --- R1: polygons ---------------------------------------------------------

def rectangle(a, b, south=9.0, north=9.05):
    return {"type": "Polygon", "coordinates": [[[a, south], [b, south], [b, north], [a, north], [a, south]]]}


def test_r1_reported_polygon(global_grid):
    lon = config.ds["lon"].values
    left, right = float(lon[43200 - 2]), float(lon[43200 + 6])
    a, b = run(rectangle(left, right)), run(rectangle(left % 360, right % 360))
    assert len(a["z"]) == 7 * 12  # both edges run through centres: excluded
    assert_same(a, b)


@pytest.mark.parametrize("centre", [43200, 86400, 72240, 14000])
@pytest.mark.parametrize("sample", [1, 5, 9])
@pytest.mark.parametrize("width", [8, 40])
def test_r1_edges_through_centres(global_grid, centre, sample, width):
    """Shell and hole along grid centres, at 0, 180, 121 and -121.7 degrees.
    No spelling may let a boundary centre in."""
    lon, lat = config.ds["lon"].values, config.ds["lat"].values
    x = lambda c: float(lon[c % N_LON])
    y0, y1 = float(lat[23760]), float(lat[23780])
    h0, h1 = float(lat[23765]), float(lat[23775])
    a, b = centre - width // 2, centre + width // 2
    ha, hb = centre - width // 4, centre + width // 4
    ring = lambda f, p, q, r, s: [[f(p), r], [f(q), r], [f(q), s], [f(p), s]]
    spell = [float, lambda v: v % 360]
    answers = [
        run({"type": "Polygon", "coordinates": [
            ring(lambda c: f(x(c)), a, b, y0, y1), ring(lambda c: g(x(c)), ha, hb, h0, h1)]},
            sample=sample)
        for f in spell for g in spell
    ]
    for other in answers[1:]:
        assert_same(answers[0], other)
    if sample == 1:
        assert len(answers[0]["z"]) == (width - 1) * 19 - (width // 4 * 2 + 1) * 11


@pytest.mark.parametrize("centre", [121, 0, 180, -121.7])
def test_r1_slanted_edges_through_centres(global_grid, centre):
    """A diamond whose edges pass exactly through centres."""
    lon, lat = config.ds["lon"].values, config.ds["lat"].values
    c, r, n = round((centre + 180) * ARC), 23770, 9
    x = lambda i: float(lon[(c + i) % N_LON])
    ring = [[x(-n), float(lat[r])], [x(0), float(lat[r - n])], [x(n), float(lat[r])], [x(0), float(lat[r + n])]]
    strict = 2 * n * n - 2 * n + 1  # |i| + |j| < n
    for f in (float, lambda v: v % 360):
        out = run({"type": "Polygon", "coordinates": [[[f(p), q] for p, q in ring]]})
        assert len(out["z"]) == strict


@pytest.mark.parametrize("nudge", [1e-9, -1e-9, 1e-11, -1e-11])
def test_r1_tolerance_does_not_move_real_edges(global_grid, nudge):
    """0.1 mm, or 1 micrometre, inside or outside a centre still counts."""
    lon = config.ds["lon"].values
    a, b = float(lon[72240]), float(lon[72250])
    out = run(rectangle(a - nudge, b + nudge))
    assert len(out["z"]) == (11 if nudge > 0 else 9) * 12
    assert abs(nudge) > 4 * TOL_DEG


def test_r1_random_polygons(global_grid):
    rng = np.random.default_rng(23)
    for k in range(120):
        centre = [0, 180, -121][k % 3]
        n = int(rng.integers(3, 9))
        t = np.sort(rng.uniform(0, 2 * np.pi, n))
        if np.diff(np.r_[t, t[0] + 2 * np.pi]).max() > 3:
            continue
        grid = rng.choice([1, 2, 480])  # vertices on lines / centres / anywhere
        x = np.round(20 * np.cos(t) * grid) / grid
        y = np.round(20 * np.sin(t) * grid) / grid
        xy = np.c_[(centre + x / ARC + 180) % 360 - 180, 9 + y / ARC]
        polygon = lambda f: {"type": "Polygon", "coordinates": [[[f(p), q] for p, q in xy.tolist()]]}
        sample = int(rng.choice([1, 5]))
        try:
            want = run(polygon(float), sample=sample)
        except ValueError:  # rounding collapsed the ring
            continue
        assert_same(want, run(polygon(lambda v: v % 360), sample=sample))


def test_r1_multipolygon_components_stay_separate(global_grid):
    """Policy: no de-duplication across polygons or features."""
    a, b = rectangle(-0.05, 0.05), rectangle(359.95, 0.025)
    multi = {"type": "MultiPolygon", "coordinates": [a["coordinates"], b["coordinates"]]}
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {}, "geometry": g} for g in (a, b)]}
    for collection in (multi, fc):
        out = run(collection, "zonly,lineid")
        assert (out["lineid"] == 0).sum() == 288 and (out["lineid"] == 1).sum() == 216
        cells = [set(zip(out["longitude"][out["lineid"] == i], out["latitude"][out["lineid"] == i])) for i in (0, 1)]
        assert cells[1] < cells[0]


# --- R3: edges of exactly 180 degrees -------------------------------------

E, W, DATE = "through 90 E", "through 90 W", "through 180"
TIES = [
    # written, hemisphere                       (reverse is derived)
    (-90, 90, DATE), (90, 270, DATE), (-90, -270, DATE), (270, 90, DATE),
    (-45, 135, DATE), (0.5, 180.5, DATE), (-0.025, 179.975, DATE),
    (0, 180, E), (0, -180, W), (180, 360, W), (-180, -360, E), (360, 180, W),
    (-360, -180, E), (-180, 360, W), (180, -360, E),
]


def way(a, b):
    middle = float(wrap_lon(a + lon_step(a, b) / 2))
    if TOL_DEG < abs(float(wrap_lon(a))) < 180 - TOL_DEG:
        # through 180 or through 0: which of them lies between a and b?
        step = lon_step(a, b)
        first = min(a, a + step)
        return DATE if (first - 180) % 360 > 180 else "through 0"
    return E if middle > 0 else W


@pytest.mark.parametrize("a, b, expected", TIES + [(b, a, w) for a, b, w in TIES])
def test_r3_decision_table(a, b, expected):
    assert way(a, b) == expected

    # the line walk
    plan = plan_line_cells(np.array([a, b]), np.array([LAT, LAT]), ARC, 180, 90)
    lon = plan.loc[:, 0]
    assert 43199 <= len(lon) <= 43204
    inner = lon[(np.abs(lon) > 1) & (np.abs(lon) < 179)]
    if expected == DATE:
        assert np.abs(lon).max() > 179.99 and np.abs(lon).min() >= min(abs(wrap_lon(a)), abs(wrap_lon(b))) - 0.01
    else:
        assert (np.sign(inner) == (1 if expected == E else -1)).all()

    # the polygon frame
    ring = np.array([[a, 9], [b, 9], [b, 9.1], [a, 9.1]], dtype=float)
    west, _, east, _ = continuous_polygon([ring]).bounds
    assert east - west == pytest.approx(180, abs=1e-9)
    middle = float(wrap_lon((west + east) / 2))
    if expected == DATE:
        assert west < 180 < east
    else:
        assert middle == (90 if expected == E else -90)


@pytest.mark.parametrize("a, b", [
    (180, 360), (-180, -360), (0, 180), (0, -180), (-90, 90), (90, 270), (180, -360),
])
def test_r3_forward_and_reverse_read_the_same_cells(global_grid, a, b):
    """The same slanted line from either end. Row order and a repeated end
    cell may differ; the cells, their elevations and the length may not."""
    from pyproj import Geod

    line = [(a, LAT), (b, LAT + 3)]
    cells, length = [], []
    for points in (line, line[::-1]):
        lon, lat = np.array(points, dtype=float).T
        plan = plan_line_cells(lon, lat, ARC, 180, 90)
        rows, cols = (plan.idx + [plan.mlatbase, plan.mlonbase]).T
        out = zprofile(lon, lat, "dataframe")
        assert out.height == len(rows)
        np.testing.assert_array_equal(out["z"].to_numpy(), z_at(cols, rows))
        x, y, km = (out[c].to_numpy() for c in ("longitude", "latitude", "distance"))
        _, _, metres = Geod(ellps="WGS84").inv(x[:-1], y[:-1], x[1:], y[1:])
        assert km[0] == 0
        np.testing.assert_allclose(km[1:], metres / 1000, rtol=0, atol=1e-9)
        cells.append(set(zip(cols.tolist(), rows.tolist())))
        length.append(km.sum())
    assert len(cells[0]) > 43000
    assert cells[0] == cells[1]
    assert length[0] == pytest.approx(length[1], abs=0.5)  # about one cell


def test_r3_every_entry_point_agrees(global_grid, api):
    """Query, arrays, GeoJSON and connect_pt, and lon360 output, on the case
    that used to differ between lines and polygons."""
    points = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [x, LAT]}} for x in (180, 360)]
    answers = [
        api(lon="180,360", lat=f"{LAT},{LAT}", mode="lon360,zonly"),
        api(jsonsrc={"longitude": [180, 360], "latitude": [LAT, LAT]}, mode="lon360,zonly"),
        api(jsonsrc=geometry("LineString", [[180, LAT], [360, LAT]]), mode="lon360,zonly"),
        api(jsonsrc=geometry("MultiPoint", [[180, LAT], [360, LAT]]), mode="lon360,zonly"),
        api(jsonsrc={"type": "FeatureCollection", "features": points}, mode="connect_pt,lon360,zonly"),
    ]
    first = answers[0].json()
    lon = np.array(first["longitude"])
    assert lon[0] == 180 and (lon[:-1] >= 180).all() and lon[-2] > 359.9
    assert first["z"][:2] == [int(z_at(86399, 23760)), int(z_at(0, 23760))]
    for answer in answers[1:]:
        body = answer.json()
        assert body["longitude"] == first["longitude"] and body["z"] == first["z"]
    signed = api(jsonsrc=geometry("LineString", [[180, LAT], [360, LAT]]), mode="zonly").json()
    assert signed["z"] == first["z"]  # lon360 changes the output, not the path


@pytest.mark.parametrize("written", [(0, 180, 360), (-360, -180, 0), (0, 180, 0), (0, -180, 0)])
def test_r3_two_ties_in_a_row(global_grid, written):
    lon = plan_line_cells(np.array(written, float), np.full(3, LAT), ARC, 180, 90).loc[:, 0]
    inner = lon[(np.abs(lon) > 1) & (np.abs(lon) < 179)]
    sides = {int(s) for s in np.sign(inner)}
    assert sides == ({1} if written == (0, 180, 0) else {-1} if written == (0, -180, 0) else {1, -1})
    assert np.abs(np.diff(np.unwrap(np.radians(lon)))).max() < math.radians(2 / ARC)


@pytest.mark.parametrize("a, b", [(-180, 180), (180, -180), (0, 360), (360, 0), (-180, -180), (180, 180)])
def test_r3_same_meridian_is_not_an_edge_around_the_world(global_grid, a, b):
    assert lon_step(a, b) == 0
    assert len(run(geometry("LineString", [[a, LAT], [b, LAT]]))["z"]) == 2


@pytest.mark.parametrize("a, b", [(-180, 180), (180, -180), (0, 360), (360, 0), (-360, 0)])
def test_r3_global_band(global_grid, a, b):
    out = run(rectangle(a, b, 9, 9 + 1 / ARC))
    assert len(out["z"]) == N_LON and len(np.unique(out["longitude"])) == N_LON


# --- the 180 meridian itself ----------------------------------------------

def test_sign_of_180_selects_the_column(global_grid):
    """Documented exception to R1: +180 is the last column, -180 the first."""
    for lon, col in ((180, 86399), (-180, 0)):
        for mode in ("dataframe,zonly", "dataframe,point"):
            df = zprofile(np.array([lon]), np.array([LAT]), mode, 1)
            assert df["z"].to_list() == [int(z_at(col, 23760))]


@pytest.mark.parametrize("a, b, columns", [
    (180, 180, {86399}), (-180, -180, {0}), (180, -180, {86399, 0}), (-180, 180, {86399, 0}),
])
@pytest.mark.parametrize("dlat", [0, 0.05, -0.05])
@pytest.mark.parametrize("mode", ["zonly", ""])
def test_lines_along_180(global_grid, monkeypatch, a, b, columns, dlat, mode):
    monkeypatch.setattr(config, "MAX_BBOX_CELLS_LINE", 86400 * 60)
    out = run(geometry("LineString", [[a, LAT], [b, LAT + dlat]]), mode)
    back = run(geometry("LineString", [[b, LAT + dlat], [a, LAT]]), mode)
    points = [(180 * ARC, LAT * ARC), (180 * ARC, (LAT + dlat) * ARC)]
    cells = []
    for answer, path in ((out, points), (back, points[::-1])):
        assert_line(path, answer)
        assert len(answer["z"]) <= 15
        cells.append({line_cell(x, y) for x, y in zip(answer["longitude"], answer["latitude"])})
        # one change of side at most
        assert np.count_nonzero(np.diff(np.sign(answer["longitude"]))) == (a != b)
    assert cells[0] == cells[1]
    assert {c for c, _ in cells[0]} == columns


def test_crossing_180_still_reads_both_sides(global_grid):
    out = run(geometry("LineString", [[179.99, LAT], [-179.99, LAT]]))
    cols = [line_cell(x, LAT)[0] for x in out["longitude"]]
    assert cols[:3] == [86397, 86398, 86399] and cols[3:5] == [0, 1]
