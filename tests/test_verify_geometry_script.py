"""The judge of dev2026/scripts/verify_geometry_v058.py must reject bad data.

Small hand-made tables; no Zarr store and no older revision is needed.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

from tests.oracle import FormulaArray, z_at

SCRIPT = Path(__file__).resolve().parents[1] / "dev2026" / "scripts" / "verify_geometry_v058.py"
spec = importlib.util.spec_from_file_location("verify_geometry_v058", SCRIPT)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

ELEV = FormulaArray()  # elevation from cell indices, read by index


def cells_table(cells, lineid=None):
    """Table of [(column, row)], with the store's elevations."""
    col, row = np.array(cells, dtype=np.int64).reshape(-1, 2).T
    out = {
        "longitude": -180 + (col + 0.5) / 240,
        "latitude": -90 + (row + 0.5) / 240,
        "z": z_at(col, row),
    }
    if lineid is not None:
        out["lineid"] = np.asarray(lineid, dtype=np.int16)
    return out


def edit(table, **columns):
    return {**{k: a.copy() for k, a in table.items()}, **columns}


def take(table, rows):
    return {k: a[rows] for k, a in table.items()}


def verdict(req, old, new, twins=None):
    return v.judge(req, old, new, ELEV, twins)[0]


# --- a polygon that must not change ----------------------------------------

C, R = (121 + 180) * 240, (9 + 90) * 240
RING = [[121.0, 9.0], [121.0125, 9.0], [121.0125, 9.0125], [121.0, 9.0125]]  # 3 x 3 cells
PLAIN = ("polygon", RING, 1, "zonly")
GOOD = cells_table([(C + i, R + j) for i in range(3) for j in (2, 1, 0)])
SWAP = [1, 0, *range(2, 9)]


def test_identical_passes():
    assert verdict(PLAIN, GOOD, edit(GOOD)) == "identical"


@pytest.mark.parametrize("name, bad", {
    "one z": edit(GOOD, z=np.r_[GOOD["z"][:-1], GOOD["z"][-1:] + 1]),
    "missing column": {k: GOOD[k] for k in ("longitude", "latitude")},
    "extra column": edit(GOOD, extra=GOOD["z"]),
    "column order": {k: GOOD[k] for k in ("latitude", "longitude", "z")},
    "dtype": edit(GOOD, z=GOOD["z"].astype(np.int32)),
    "column length": edit(GOOD, z=GOOD["z"][:-1]),
    "repeated row": take(GOOD, [0, *range(9)]),
    "missing row": take(GOOD, range(8)),
    "row order": take(GOOD, SWAP),
    "moved off the centre": edit(GOOD, longitude=GOOD["longitude"] + 1e-6),
}.items())
def test_changed_polygon_fails(name, bad):
    assert verdict(PLAIN, GOOD, bad) == "FAIL", name


def test_missing_in_both_and_wrong_in_both_fail():
    """Agreement with the old answer is not enough."""
    no_z = {k: GOOD[k] for k in ("longitude", "latitude")}
    assert verdict(PLAIN, no_z, no_z) == "FAIL"
    twice = take(GOOD, [0, *range(9)])
    assert verdict(PLAIN, twice, twice) == "FAIL"
    wrong = edit(GOOD, z=GOOD["z"][::-1].copy())
    assert verdict(PLAIN, wrong, wrong) == "FAIL"


def test_reported_false_positive():
    """Same coordinates, z = [1, 2] against [1, 999]: used to pass."""
    req = ("polygon", [[0, 0], [1, 0], [1, 1], [0, 1]], 1, "zonly")
    old = {"longitude": np.array([0.1, 0.2]), "latitude": np.array([0.2, 0.3]), "z": np.array([1, 2])}
    assert verdict(req, old, edit(old, z=np.array([1, 999]))) == "FAIL"
    assert not v.check_same({"x-0": old}, {"x-0": edit(old, z=np.array([1, 999]))}, ELEV, {"x-0": req})


# --- a slanted edge across 180: cells may be corrected -------------------------

SEAM = 0  # first column east of 180
# South edge from (179.98, 9.0) down to (-179.98, 8.99): line y = 8.995 at 180.
SLANTED = ("polygon", [[179.98, 9.0], [-179.98, 8.99], [-179.98, 9.02], [179.98, 9.02]], 1, "zonly")


def slanted_answer():
    out = []
    for col in [*range(4, -1, -1), *range(86399, 86394, -1)]:
        for row in range(R + 4, R - 4, -1):
            lon, lat = -180 + (col + 0.5) / 240, -90 + (row + 0.5) / 240
            if v.inside_exact(SLANTED[1], lon, lat)[0]:
                out.append((col, row))
    return out


def nearest_to_edge(cells):
    return min(cells, key=lambda c: v.inside_exact(
        SLANTED[1], -180 + (c[0] + 0.5) / 240, -90 + (c[1] + 0.5) / 240)[1])


@pytest.fixture
def correction(monkeypatch):
    """(old, new, changed): old lacks the cell nearest to the edge."""
    cells = slanted_answer()
    changed = nearest_to_edge(cells)
    near = v.inside_exact(SLANTED[1], -180 + (changed[0] + 0.5) / 240, -90 + (changed[1] + 0.5) / 240)[1]
    assert near < 0.6
    monkeypatch.setattr(v, "MAX_EDGE_CELLS", 0.6)  # these cells are coarse next to the edge
    old = cells_table([c for c in cells if c != changed])
    return old, cells_table(cells), cells.index(changed)


def test_correct_edge_cell_passes(correction):
    old, new, _ = correction
    assert verdict(SLANTED, old, new) == "cells"


def test_wrong_edge_cell_fails(correction):
    old, new, _ = correction
    assert verdict(SLANTED, new, old) == "FAIL"  # a right cell was dropped


def test_new_cell_with_wrong_elevation_fails(correction):
    old, new, k = correction
    z = new["z"].copy()
    z[k] += 1
    assert verdict(SLANTED, old, edit(new, z=z)) == "FAIL"


def test_correction_does_not_excuse_other_changes(correction):
    old, new, k = correction
    n = len(new["z"])
    other = [i for i in range(n) if i != k]
    order = list(range(n))
    order[other[0]], order[other[1]] = other[1], other[0]
    assert verdict(SLANTED, old, take(new, order)) == "FAIL"
    assert verdict(SLANTED, old, take(new, [0, *range(n)])) == "FAIL"
    assert verdict(SLANTED, edit(old, z=old["z"] + 1), new) == "FAIL"


def test_far_from_the_edge_or_without_slanted_edge_fails(correction, monkeypatch):
    old, new, _ = correction
    monkeypatch.setattr(v, "MAX_EDGE_CELLS", 1e-9)
    assert verdict(SLANTED, old, new) == "FAIL"
    assert verdict(PLAIN, take(GOOD, range(8)), GOOD) == "FAIL"  # right, but not expected to change


# --- parts of a MultiPolygon ---------------------------------------------------

def test_multipolygon_owners():
    part = [[*RING, RING[0]]]
    req = ("multi", [part, part], 1, "zonly,lineid", "MultiPolygon")
    cells = [(C + i, R + j) for i in range(3) for j in (2, 1, 0)]
    good = cells_table(cells * 2, [0] * 9 + [1] * 9)
    assert verdict(req, good, edit(good)) == "identical"  # the same cells in two parts
    swapped = edit(good, lineid=good["lineid"][::-1].copy())
    assert verdict(req, good, swapped) == "FAIL"
    one = edit(good, lineid=np.zeros(18, dtype=np.int16))
    assert verdict(req, one, one) == "FAIL"  # repeated within a part
    ghost = edit(good, lineid=good["lineid"] + np.int16(1))
    assert verdict(req, ghost, ghost) == "FAIL"  # no such part
    bare = ("multi", [part, part], 1, "zonly", "MultiPolygon")
    assert verdict(bare, cells_table(cells * 2), cells_table(cells * 2)) == "identical"


# --- distances -----------------------------------------------------------------

def line_table(lon, lat=9.0):
    from pyproj import Geod

    lon = np.asarray(lon, dtype=float)
    lat = np.full(lon.size, lat)
    km = np.r_[0, np.array(Geod(ellps="WGS84").line_lengths(lon, lat)) / 1000]
    return {"longitude": lon, "latitude": lat, "z": np.arange(lon.size, dtype=np.int16), "distance": km}


def bump(table, k, by=0.1):
    d = table["distance"].copy()
    d[k] += by
    return edit(table, distance=d)


ACROSS = ("line", [-0.01, 0.01], [9.0, 9.0], "")
LINE = line_table([-0.01, -0.005, 0.003, 0.008])


def test_distance():
    assert verdict(ACROSS, LINE, edit(LINE)) == "identical"
    assert verdict(ACROSS, bump(LINE, 2), LINE) == "distance"  # v0.5.7 seam error, corrected
    assert verdict(ACROSS, LINE, bump(LINE, 2)) == "FAIL"
    assert verdict(ACROSS, bump(LINE, 2), bump(LINE, 2)) == "FAIL"  # wrong in both
    assert verdict(ACROSS, bump(LINE, 1), LINE) == "FAIL"  # not the step across the seam
    assert verdict(ACROSS, LINE, bump(LINE, 0)) == "FAIL"  # must start at 0
    assert verdict(ACROSS, LINE, bump(LINE, 3, np.nan)) == "FAIL"
    assert verdict(ACROSS, LINE, edit(LINE, distance=LINE["distance"][:-1])) == "FAIL"
    elsewhere = ("line", [10, 11], [9.0, 9.0], "")
    away = line_table([10, 10.5, 11])
    assert verdict(elsewhere, bump(away, 1), away) == "FAIL"  # nothing to correct here


def test_truncated_distance():
    req = (*ACROSS[:3], "truncate")
    full = line_table([-0.010000004, -0.005000001, 0.003000002, 0.008])
    short = edit(full, longitude=np.round(full["longitude"], 5))
    assert verdict(req, short, short, (full, full)) == "identical"
    assert verdict(req, bump(short, 2), short, (bump(full, 2), full)) == "distance"
    assert verdict(req, short, bump(short, 2), (full, full)) == "FAIL"
    assert verdict(req, short, bump(short, 2), (full, bump(full, 2))) == "FAIL"
    assert verdict(req, short, edit(short, longitude=full["longitude"]), (full, full)) == "FAIL"
    assert verdict(req, short, short) == "FAIL"  # cannot be judged


def test_check_same_counts_missing_answers():
    reqs = {"a-0": PLAIN, "a-1": PLAIN}
    assert v.check_same({"a-0": GOOD, "a-1": GOOD}, {"a-0": GOOD, "a-1": GOOD}, ELEV, reqs)
    assert not v.check_same({"a-0": GOOD, "a-1": GOOD}, {"a-0": GOOD}, ELEV, reqs)


# --- the script must test what the endpoint does (round 3.1) -------------------

# lon360 lines whose 0-360 spelling v0.5.7 read differently. The script used to
# wrap the longitudes itself, and so never showed the new revision's answer.
UNSIGNED = [
    *(f"line-0.1-{i}" for i in (27, 35, 59)),
    *(f"line-0.05-{i}" for i in (3, 19, 35, 51, 67)),
    *(f"line-0.01-{i}" for i in (11, 43, 59)),
]


def plus360(lon):
    return [round(x + 360, 2) if x < 0 else x for x in lon]


@pytest.mark.parametrize("name", UNSIGNED)
def test_script_and_endpoint_agree(global_grid, api, name):
    _, signed, lat, mode = v.requests_same()[name]
    assert mode == "lon360"
    lon = plus360(signed)
    query = {"lat": ",".join(map(repr, lat))}
    web = api(lon=",".join(map(repr, lon)), mode="lon360", **query).json()
    script = v.answer(("line", lon, lat, "lon360"))
    for column in ("longitude", "latitude", "z", "distance"):
        np.testing.assert_array_equal(script[column].to_numpy(), web[column], err_msg=column)

    # and the same as the signed spelling, which is not normalised at all
    plain = api(lon=",".join(map(repr, signed)), **query).json()
    assert plain["z"] == web["z"]
    x = np.array(plain["longitude"])
    np.testing.assert_allclose(np.where(x < 0, x + 360, x), web["longitude"], rtol=0, atol=1e-9)
    np.testing.assert_allclose(plain["latitude"], web["latitude"], rtol=0, atol=1e-9)
    np.testing.assert_allclose(plain["distance"], web["distance"], rtol=0, atol=1e-9)


def test_script_hands_on_the_longitudes_as_written(monkeypatch):
    import src.zprofile

    seen = []
    monkeypatch.setattr(src.zprofile, "zprofile", lambda lon, lat, mode, sample: seen.append(lon.tolist()))
    for lon in ([359.8, 0.9], [-0.2, 0.9], [180.0, 360.0]):
        v.answer(("line", lon, [32.1, 31.0], "lon360"))
    assert seen == [[359.8, 0.9], [-0.2, 0.9], [180.0, 360.0]]


GRID = FormulaArray()


def walk(lon, lat, shift=360):
    """The rows of a line, as `/gebco` returns them, with a z for every cell."""
    from src.line_planner import plan_line_cells

    plan = plan_line_cells(np.array(lon, float), np.array(lat, float), 240, 180, 90)
    x = np.where(plan.loc[:, 0] < 0, plan.loc[:, 0] + shift, plan.loc[:, 0])
    row, col = plan.idx[:, 0].astype(int) + plan.mlatbase, plan.idx[:, 1].astype(int) + plan.mlonbase
    t = {"longitude": x, "latitude": plan.loc[:, 1], "z": z_at(col, row), "cell_lat": row, "cell_lon": col}
    return {**t, "distance": v.distance_steps(t)}


def answers(name):
    """(request, old signed, old 0-360, new signed, new 0-360). The old 0-360
    answer is built as v0.5.7 did: the walk of the noisy `lon - 360`."""
    req = v.lon360_lines()[name]
    signed, new = walk(*req, shift=0), walk(*req)
    noisy = [x - 360 if x > 180 else x for x in v.unsigned(req[0])]
    return req, signed, walk(noisy, req[1]), signed, new


def judge(four, old=None):
    req, os_, ou, ns, nu = four
    return v.judge_unsigned(req, os_, ou if old is None else old, ns, nu, GRID)


R1 = {"line-0.1-27": "an edge of exactly 45 degrees", "line-0.1-35": "an edge of exactly 45 degrees",
      "line-0.01-43": "a sampled position on a grid line", "line-0.05-51": "a sampled position on a grid line",
      "line-0.05-3": "a vertex on a grid line", "line-0.05-19": "a vertex on a grid line"}


@pytest.mark.parametrize("name, cause", R1.items())
def test_known_changes_are_accepted_with_their_cause(name, cause):
    assert judge(answers(name)) == (f"changed: {cause} (R1)", [])


def corruptions(t, i):
    yield "drop", {k: np.delete(a, i) for k, a in t.items()}
    yield "repeat", {k: np.insert(a, i, a[i]) for k, a in t.items()}
    for column, by in (("distance", 99), ("distance", 1e-6), ("z", 99), ("latitude", 1e-6), ("longitude", 1e-6)):
        bad = t[column].copy()
        bad[i] += by
        yield f"{column} + {by}", {**t, column: bad}
    yield "swap", {k: np.r_[a[:i], a[i + 1:i + 2], a[i:i + 1], a[i + 2:]] for k, a in t.items()}


@pytest.mark.parametrize("name", R1)
def test_a_known_change_does_not_excuse_corrupt_rows(name):
    """Codex, final review: a dropped row, a distance off by 99 km and an
    elevation off by 99 m passed as known changes in Round 3.1."""
    four = answers(name)
    n = len(four[2]["z"])
    seam = int(np.argmax(np.abs(np.diff(four[2]["longitude"])))) + 1
    for i in {1, 2, n // 3, seam - 1, seam, n - 2}:
        for kind, bad in corruptions(four[2], i):
            assert judge(four, bad)[0] == "FAIL", (kind, i, n)


@pytest.mark.parametrize("name", ["line-0.05-3", "line-0.01-43"])
def test_dropped_row_with_matching_distances_fails(name):
    four = answers(name)
    for i in range(1, len(four[2]["z"]) - 1):
        bad = {k: np.delete(a, i) for k, a in four[2].items()}
        assert judge(four, {**bad, "distance": v.distance_steps(bad)})[0] == "FAIL", i


def test_seam_distance_is_excused_on_the_seam_step_only():
    four = answers("line-0.5-3")  # along a parallel, -1 to 1
    req, signed, old, _, new = four
    seam = int(np.argmax(np.abs(np.diff(old["longitude"])))) + 1

    def off(t, i, by):
        d = t["distance"].copy()
        d[i] += by
        return {**t, "distance": d}

    was = off(signed, seam, 0.1)
    assert v.judge_unsigned(req, was, off(old, seam, 0.1), signed, new, GRID) == (
        "changed: distance across a seam (R2)", [])
    for i, by in ((seam - 1, 0.1), (seam + 1, 0.1), (5, 1e-6), (seam, 99)):
        assert v.judge_unsigned(req, was, off(old, i, by), signed, new, GRID)[0] == "FAIL"
        assert v.judge_unsigned(req, off(signed, i, by), off(old, seam, 0.1), signed, new, GRID)[0] == "FAIL"
    outside = {**old, "cell_lon": old["cell_lon"] + 86400}
    assert v.judge_unsigned(req, was, outside, signed, new, GRID)[0] == "FAIL"
    z = {**off(old, seam, 0.1), "z": old["z"] + (np.arange(len(old["z"])) == 9)}
    assert v.judge_unsigned(req, was, z, signed, new, GRID)[0] == "FAIL"


def test_judge_unsigned_new_answers():
    req, os_, ou, ns, nu = answers("line-0.05-3")
    for _, bad in corruptions(nu, 40):
        assert v.judge_unsigned(req, os_, ou, ns, bad, GRID)[0] == "FAIL"  # spellings differ
        assert v.judge_unsigned(req, os_, bad, ns, bad, GRID)[0] == "FAIL"  # also when old agrees
    assert v.judge_unsigned(req, os_, ou, ns, {"status": np.array([400])}, GRID)[0] == "FAIL"
    assert v.judge_unsigned(req, os_, {"status": np.array([500])}, ns, nu, GRID)[0] == "FAIL"
    signed = {**os_, "z": os_["z"] + 1}
    assert v.judge_unsigned(req, signed, ou, ns, nu, GRID)[0] == "FAIL"  # signed must not change
    assert v.judge_unsigned(req, os_, nu, ns, nu, GRID) == ("same as old", [])


def test_check_unsigned_and_parity_report_failures():
    s, u = walk([-0.05, 0.008], [9.0, 9.1], 0), walk([-0.05, 0.008], [9.0, 9.1])
    good = {"a@signed": s, "a@unsigned": u}
    lines = {"a": ([-0.05, 0.008], [9.0, 9.1])}
    assert v.check_unsigned(good, good, GRID, lines)
    assert not v.check_unsigned(good, {"a@signed": s}, GRID, lines)
    assert not v.check_unsigned(good, {**good, "a@unsigned": {**u, "z": u["z"] + 1}}, GRID, lines)
    assert v.check_parity({"x": {"compared": 2, "different": []}})
    assert not v.check_parity({"x": {"compared": 2, "different": ["a"]}})
    assert not v.check_parity({"x": {"compared": 0, "different": []}})


def test_unsigned_spelling_and_grid_lines_are_exact():
    assert v.unsigned([-0.2, 0.9, -179.95]) == [359.8, 0.9, 180.05]
    assert v.on_grid_line(-0.025) and v.on_grid_line(359.9875) and v.on_grid_line(-0.05)
    assert not v.on_grid_line(-0.01) and not v.on_grid_line(-5 / 240)  # not finite: never exact


def test_only_exact_grid_line_positions_are_excused():
    """`line-0.01-43`: the sample at -79/320 has latitude 57.175 exactly."""
    req, _, _, _, new = answers("line-0.01-43")
    at = int(np.argmin(np.abs(new["latitude"] - 57.175)))

    def changed(k, column="cell_lat", by=-1):
        t = {**new, column: new[column].copy()}
        t[column][k] += by
        return t

    assert v.grid_line_cause(req, changed(at), new) == "a sampled position"
    assert v.grid_line_cause(req, changed(at + 1), new) is None  # not on a grid line
    assert v.grid_line_cause(req, changed(at, by=-2), new) is None  # not side by side
    assert v.grid_line_cause(req, changed(at, "cell_lon"), new) is None  # wrong direction
    short = {k: np.delete(a, 1) for k, a in new.items()}
    assert v.grid_line_cause(req, short, new) is None  # -0.32 is not on a grid line
