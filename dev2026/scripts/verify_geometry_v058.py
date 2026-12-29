"""Compare two code revisions on the real GEBCO_2026 Zarr (v0.5.8 geometry).

Fixed seeds, summary output only. Correctness checks, all must pass:

  same      Requests that v0.5.7 handled correctly give the same table: column
            names and order, dtypes, row count, row order, every value. Two
            differences are accepted, and only where the request explains them:
            `distance` on the step across a seam of a horizontal or vertical
            line edge, and cells next to a slanted polygon edge that crosses
            180. See `judge`. Independently of v0.5.7, distances are checked
            against WGS84 and polygon elevations against the store. All
            longitudes are sent signed, as written.
  unsigned  The `lon360` lines among them, sent to `/gebco` as 0-360. The new
            answer must equal the new signed one. Where the old one differs,
            both must be right on their own (rows, cells, z from the store,
            WGS84 distances) and the cause must be known; it is counted, not
            passed as "same".
  parity    `/gebco`, through the real routing, gives what this script gets
            from the functions it calls directly.
  alias     Signed and 0-360 longitudes give the same answer.
  lattice   `sample` picks the cells an integer-index oracle picks, in both
            spellings, also when an edge is a quarter cell from a centre.
  distance  `distance` matches the rows returned, per step and summed.

Printed for information, never part of the result:

  policy    What a uniform rule for positions on grid lines would change (the
            option the owner did not take).
  perf      Median wall time and peak RSS, one revision after the other.

Run from the repository root with the root environment. The baseline is any
checkout or export of the older revision:

  mkdir -p /tmp/gebco_v057 && git archive de5abd5 | tar -x -C /tmp/gebco_v057
  uv run python dev2026/scripts/verify_geometry_v058.py --baseline /tmp/gebco_v057

Exit code 0 when all correctness checks pass. About a minute; reads the store
only. The judge has its own tests: tests/test_verify_geometry_script.py.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import resource
import subprocess
import sys
import tempfile
import time
import warnings
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import numpy as np

warnings.simplefilter("ignore")
ROOT = Path(__file__).resolve().parents[2]
ARC = 240


# --- request sets ----------------------------------------------------------

def wrap(x):
    return (np.asarray(x, float) + 180) % 360 - 180


def requests_same():
    """name -> request, all signed and all handled correctly by v0.5.7: no
    vertex on 0 / 180, at most one crossing per line, no hole, not concave."""
    rng = np.random.default_rng(5)
    modes = ["", "zonly", "truncate", "lon360"]
    out = {}
    for i in range(400):
        kind, n = i % 4, int(rng.integers(2, 7))
        if kind < 2:
            lon = rng.uniform(5, 170) + np.cumsum(rng.uniform(-1, 1, n))
            lon = np.clip(lon, 0.01, 179.99) * (1 if kind == 0 else -1)
        else:
            lon = np.array([-rng.uniform(0.01, 2), rng.uniform(0.01, 2)])
            lon = wrap(lon + 180) if kind == 3 else lon
            lon = lon[:: int(rng.choice([-1, 1]))]
        lat = rng.uniform(-70, 70) + np.cumsum(rng.uniform(-1, 1, len(lon)))
        out[f"line-random-{i}"] = ("line", lon.tolist(), lat.tolist(), modes[i // 4 % 4])
    # Vertices at coordinates people type; most multiples of 0.05 are grid lines.
    for step, dec in ((1, 0), (0.5, 1), (0.1, 1), (0.05, 2), (0.01, 2)):
        span = max(3, round(1 / step))
        for i in range(80):
            base = round(rng.uniform(-170, 170) / step)
            k = base + rng.integers(-span, span + 1, 2)
            if i % 4 == 3:  # across 0 or 180
                k = np.array([-rng.integers(1, span + 1), rng.integers(1, span + 1)])
            j = round(rng.uniform(-70, 70) / step) + rng.integers(-span, span + 1, 2)
            lon = [round(float(v), dec) for v in k * step]
            if i % 8 == 7:
                lon = [round(float(v), dec) for v in wrap(np.array(lon) + 180)]
            if 0 in lon or 180 in map(abs, lon) or lon[0] == lon[1]:
                continue
            lat = [round(float(v), dec) for v in j * step]
            out[f"line-{step}-{i}"] = ("line", lon, lat, modes[i % 4])
        for cx, cy in ((0, 0), (121, 23), (-60, -50)):  # 20 x 20 degree regions
            lon, lat = (np.round((round(c / step) + rng.integers(-round(10 / step), round(10 / step) + 1, 2000))
                                 * step, dec) for c in (cx, cy))
            out[f"points-{step}-{cx}"] = ("points", lon.tolist(), lat.tolist(), "zonly")
    for i in range(240):
        sample = [1, 5, 9][i % 3]
        kind = i // 3 % 5
        w = rng.uniform(0.05, 0.4) if sample == 1 else rng.uniform(0.3, 2.5)
        cy = rng.uniform(-70, 70)
        if kind < 2:  # convex, ordinary longitudes
            t = np.sort(rng.uniform(0, 2 * np.pi, int(rng.integers(3, 9))))
            cx = rng.uniform(5, 170) * (1 if kind == 0 else -1)
            ring = np.c_[cx + w * np.cos(t), cy + w * np.sin(t)]
        elif kind < 4:  # rectangle across a seam
            ring = np.array([[-w, -w], [w * 0.7, -w], [w * 0.7, w], [-w, w]])
            ring += [0 if kind == 2 else 180, cy]
        else:  # rectangle at multiples of 0.1
            x, y = rng.integers(20, 1700), rng.integers(-600, 600)
            a, b = rng.integers(1, 5 if sample == 1 else 20, 2)
            ring = np.array([[x, y], [x + a, y], [x + a, y + b], [x, y + b]]) / 10
        ring[:, 0] = wrap(ring[:, 0])
        mode = ["", "zonly", "lineid", "lon360"][i // 15 % 4]
        out[f"polygon-{i}"] = ("polygon", ring.tolist(), sample, mode)
    for i in range(240):  # slanted edges across a seam
        sample = [1, 5, 9][i % 3]
        w = 0.2 if sample == 1 else 1.5
        t = np.sort(rng.uniform(0, 2 * np.pi, int(rng.integers(4, 9))))
        if np.diff(np.r_[t, t[0] + 2 * np.pi]).max() > 2.9:
            continue
        cx = [180.0, 0.0][i % 2]
        ring = np.c_[wrap(cx + w * np.cos(t)), rng.uniform(-60, 60) + w * np.sin(t)]
        out[f"slanted-{i}"] = ("polygon", ring.tolist(), sample, "zonly")
    rng = np.random.default_rng(58)
    for i in range(48):  # overlapping parts: repeated cells, order, lineid
        x, y = [121, -61, 10][i % 3] + rng.uniform(-1, 1), rng.uniform(-60, 60)
        parts = []
        for dx in (0, 0.05, 0.3):
            w, h = rng.uniform(0.08, 0.2, 2)
            ring = [[x + dx, y], [x + dx + w, y], [x + dx + w, y + h], [x + dx, y + h]]
            parts.append([ring + ring[:1]])
        out[f"multi-{i}"] = ("multi", parts, [1, 5, 9][i // 3 % 3], ["lineid", "zonly,lineid", "zonly", ""][i // 9 % 4],
                             ["MultiPolygon", "FeatureCollection"][i % 2])
    for i, k in enumerate(rng.integers(-17_999_999, 17_999_999, 200).tolist()):
        x = (k * 10 + 5) / 1e6  # one point, sixth decimal 5
        out[f"point-truncate-{i}"] = ("points", [x], [x / 2], "zonly,truncate")
    return out


REPORTED = {  # Codex review, round 2
    "-0.05,0.05": [-0.05, 0.05],
    "0.05,-0.05": [0.05, -0.05],
    "[-0.001,0.05]*5": [-0.001, 0.05] * 5,
    "179.95,-179.95": [179.95, -179.95],
}


def requests_alias():
    rng = np.random.default_rng(60)
    out = []
    for i in range(240):
        kind = ["Point", "LineString", "MultiLineString", "Polygon"][i % 4]
        centre = [0, 180, -121][i // 4 % 3]
        dec = [1, 2, 4, 9][i // 12 % 4]
        unit = {1: 24, 2: 12, 4: 3, 9: 1}[dec]  # cells; the first three hit grid lines
        x = rng.integers(-8, 9, 4) * unit + (rng.uniform(-1, 1, 4) if dec == 9 else 0)
        lon = [round(float(v), dec) for v in wrap(centre + x / ARC)]
        lat = [round(9 + float(v) / ARC, dec) for v in rng.integers(-8, 9, 4) * unit]
        if kind == "Point":
            coords = [lon[0], lat[0]]
        elif kind == "Polygon":
            a, b = sorted(set((np.array(x[:2]) / ARC).tolist() + [0.3]))[:2]
            a, b = (round(float(wrap(centre + v)), dec) for v in (a, b))
            if a == b:
                continue
            coords = [[[a, 9], [b, 9], [b, 9.1], [a, 9.1]]]
        else:
            line = [[p, q] for p, q in zip(lon[:3], lat)]
            coords = line if kind == "LineString" else [line, line[::-1]]
        out.append({"type": kind, "coordinates": coords})
    return out


def spell(coords):
    if isinstance(coords[0], (int, float)):
        x = coords[0]
        # -180 stays: its sign selects the column (documented exception).
        return [round(x + 360, 9) if -180 < x < 0 else x, coords[1]]
    return [spell(c) for c in coords]


# --- sampling lattice ------------------------------------------------------

def lattice_cases():
    """(west, east, south, north, sample) in 1/960 degree, a quarter cell.
    Centres are 4k + 2; an edge at 4k + 3 is a quarter cell past a centre."""
    rng = np.random.default_rng(3)
    for i in range(360):
        centre = [0, 180, -61, 121][i % 4] * 960
        west = centre - 4 * int(rng.integers(2, 24)) + i // 4 % 4
        south = 9 * 960 + 4 * int(rng.integers(0, 24)) + i // 16 % 4
        yield west, west + int(rng.integers(100, 260)), south, south + int(rng.integers(60, 200)), [1, 5, 9][i % 3]


def lattice_cells(west, east, south, north, sample):
    """The policy in integers: on each side of 180, start at the first centre
    not more than a quarter cell before the edge, then every sample-th."""
    def axis(lo, hi, start):
        return [k for k in range(start, hi // 4 + 1, sample) if lo < 4 * k + 2 < hi]

    seam, rows = 180 * 960, axis(south, north, math.ceil((south - 3) / 4))
    if west < seam < east:
        cols = axis(west, seam, math.ceil((west - 3) / 4)) + axis(seam, east, seam // 4)
    else:
        cols = axis(west, east, math.ceil((west - 3) / 4))
    return {((c + 180 * ARC) % (360 * ARC), r + 90 * ARC) for c in cols for r in rows}


def lattice_answers():
    """Per case: does each spelling match the oracle, and which cells."""
    from src.polyhandler import polyhandler

    out = []
    for w, e, s, n, sample in lattice_cases():
        cells = []
        for unsigned in (False, True):
            a, b = (x / 960 - (360 if x >= 180 * 960 else 0) for x in (w, e))
            if unsigned:
                a, b = (x + 360 if x < 0 else x for x in (a, b))
            ring = [[a, s / 960], [b, s / 960], [b, n / 960], [a, n / 960], [a, s / 960]]
            df = polyhandler({"type": "Polygon", "coordinates": [ring]}, 0, "zonly", 1, sample)[0]
            col, row, _ = cell_of(df["longitude"].to_numpy(), df["latitude"].to_numpy())
            cells.append(list(zip(col.tolist(), row.tolist())))
        want = lattice_cells(w, e, s, n, sample)
        out.append({
            "kind": "at or across 180" if w <= 180 * 960 <= e
            else "edge a quarter cell past a centre" if w % 4 == 3 or s % 4 == 3
            else "edge through centres" if 2 in (w % 4, e % 4, s % 4, n % 4) else "ordinary",
            "alias": cells[0] == cells[1],
            "signed": len(cells[0]) == len(want) and set(cells[0]) == want,
            "unsigned": len(cells[1]) == len(want) and set(cells[1]) == want,
            "cells": hash(tuple(cells[0])),
        })
    return out


# --- worker: one revision --------------------------------------------------

def open_store(path):
    import xarray as xr
    import zarr

    import src.config as config

    config.ds = xr.open_zarr(path, chunks="auto", decode_cf=False, decode_times=False)
    config.elev_zarr = zarr.open(path, mode="r")["elevation"]
    config.arc, config.basex, config.basey = ARC, 180, 90


def columns_of(req):
    """The answer as {column: array}. A single point is taken from the JSON
    body: v0.5.7 built that one from Python lists, so the dtypes of its
    internal table say nothing about what a client receives."""
    if req[0] == "points" and len(req[1]) == 1:
        from src.zprofile import zprofile

        body = zprofile(np.array(req[1]), np.array(req[2]), req[3], 1).body
        return {k: np.array(v) for k, v in json.loads(body).items()}
    df = answer(req)
    return {c: df[c].to_numpy() for c in df.columns}


def answer(req):
    from src.polyhandler import polyhandler
    from src.zprofile import zprofile

    if req[0] == "polygon":
        _, ring, sample, mode = req
        shape = {"type": "Polygon", "coordinates": [ring + ring[:1]]}
        return polyhandler(shape, 0, mode, 1, sample)[0]
    if req[0] == "multi":
        _, parts, sample, mode, kind = req
        shape = {"type": "MultiPolygon", "coordinates": parts}
        if kind == "FeatureCollection":
            shape = {"type": kind, "features": [
                {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": c}} for c in parts]}
        return polyhandler(shape, 0, mode, 1, sample)[0]
    _, lon, lat, mode = req
    mode = "dataframe," + mode + (",point" if req[0] == "points" else "")
    # Never prepare the longitudes here: how a revision treats them is part of
    # what is being tested. The old endpoint wrapped them itself; `ask` shows
    # what each endpoint really does.
    return zprofile(np.array(lon, float), np.array(lat, float), mode, 1)


# --- the real endpoint -----------------------------------------------------

def client():
    """``ask(**params)`` -> columns of the answer of this revision's /gebco.

    Answers to lon / lat queries carry the planned cells as `cell_lon` and
    `cell_lat`, planned from the longitudes the endpoint handed on."""
    import gebco_app
    from fastapi.testclient import TestClient

    from src.line_planner import plan_line_cells

    web, handed = TestClient(gebco_app.app), {}  # no lifespan: open_store did it
    zprofile = gebco_app.zprofile

    def spy(lon, lat, *args, **kwargs):
        handed["line"] = np.array(lon, float), np.array(lat, float)
        return zprofile(lon, lat, *args, **kwargs)

    gebco_app.zprofile = spy

    def ask(cells=False, **params):
        for key, value in params.items():
            if isinstance(value, (list, tuple)):
                params[key] = ",".join(map(repr, value))
            elif isinstance(value, dict):
                params[key] = json.dumps(value)
        reply = web.get("/gebco", params=params)
        if reply.status_code != 200:
            return {"status": np.array([reply.status_code])}
        body = reply.json()
        if isinstance(body, list):
            body = {k: [row[k] for row in body] for k in body[0]}
        out = {k: np.array([np.nan if x is None else x for x in col]) for k, col in body.items()}
        if cells:
            plan = plan_line_cells(*handed["line"], ARC, 180, 90)
            idx = np.asarray(plan.idx, dtype=np.int64) + [plan.mlatbase, plan.mlonbase]
            out["cell_lat"], out["cell_lon"] = idx.T
        return out

    return ask


def unsigned(lon):
    """The 0-360 spelling: the exact decimal sum, rounded once."""
    return [float(Decimal(repr(x)) + 360) if x < 0 else x for x in lon]


def lon360_lines():
    """name -> (signed longitudes, latitudes) of the `lon360` lines."""
    return {k: (q[1], q[2]) for k, q in requests_same().items() if q[0] == "line" and "lon360" in q[3]}


def unsigned_answers(ask):
    """Answers of /gebco to the same lines in both spellings."""
    out = {}
    for name, (lon, lat) in lon360_lines().items():
        out[name + "@signed"] = ask(cells=True, lon=lon, lat=lat)
        out[name + "@unsigned"] = ask(cells=True, lon=unsigned(lon), lat=lat, mode="lon360")
    return out


def parity(ask):
    """Compare /gebco with the functions this script calls: exactly equal."""
    out = {}

    def check(group, name, web, req):
        if req[0] == "geojson":
            from src.polyhandler import polyhandler

            df = polyhandler(req[1], 0, req[2], 1, 5)[0]
            direct = {c: df[c].to_numpy() for c in df.columns}
        else:
            direct = columns_of(req)
        same = list(web) == list(direct) and all(
            np.array_equal(web[c].astype(float), direct[c].astype(float), equal_nan=True) for c in web)
        entry = out.setdefault(group, {"compared": 0, "different": []})
        entry["compared"] += 1
        if not same:
            entry["different"].append(name)

    for i, (name, req) in enumerate(requests_same().items()):
        if req[0] == "line" and "lon360" not in req[3]:
            check("signed lines", name, ask(lon=req[1], lat=req[2], mode=req[3]), req)
        elif req[0] == "line":
            lon, lat = unsigned(req[1]), req[2]
            for mode in ("lon360", "lon360,zonly", "lon360,truncate", "lon360,row"):
                check(f"0-360 lines, {mode}", name, ask(lon=lon, lat=lat, mode=mode), ("line", lon, lat, mode))
            check("0-360 lines, inline arrays", name,
                  ask(jsonsrc={"longitude": lon, "latitude": lat}, mode="lon360"), ("line", lon, lat, "lon360"))
            for label, x in (("0-360", lon), ("signed", req[1])):
                shape = {"type": "LineString", "coordinates": [list(p) for p in zip(x, lat)]}
                check(f"GeoJSON lines, {label}", name, ask(jsonsrc=shape, mode="lon360"), ("geojson", shape, "lon360"))
        elif req[0] == "points" and len(req[1]) == 1:
            check("single points", name, ask(lon=req[1], lat=req[2], mode=req[3]), req)
        elif req[0] == "polygon" and req[2] > 1 and i % 4 == 0:
            shape = {"type": "Polygon", "coordinates": [req[1] + req[1][:1]]}
            check("polygons", name, ask(jsonsrc=shape, mode=req[3], sample=req[2]), req)
    return out


def worker_parity(out):
    """New revision only: v0.5.7 wrapped longitudes in the endpoint, so its
    functions do not accept what a client sends."""
    Path(out + ".json").write_text(json.dumps(parity(client())))


def worker_rows(out):
    from pyproj import Geod

    from src.polyhandler import polyhandler

    arrays, info = {}, {}
    for name, req in requests_same().items():
        variants = {name: req}
        if has_distance(req) and "truncate" in req[3]:
            variants[name + FULL] = (*req[:3], untruncated(req[3]))
        for key, variant in variants.items():
            for col, values in columns_of(variant).items():
                arrays[f"{key}/{col}"] = values

    same = bad = failed = 0
    for g in requests_alias():
        try:
            a, b = (polyhandler(h, 0, "", 1, 1)[0] for h in (g, {**g, "coordinates": spell(g["coordinates"])}))
        except Exception:  # v0.5.7 does not support this spelling
            failed += 1
            continue
        equal = a.columns == b.columns and all(
            np.array_equal(a[c].to_numpy(), b[c].to_numpy(), equal_nan=True) for c in a.columns)
        same, bad = same + equal, bad + (not equal)
    info["alias"] = {"identical": same, "different": bad, "error": failed}

    info["lattice"] = lattice_answers()
    ask = client()
    for name, table in unsigned_answers(ask).items():
        arrays.update({f"{name}/{col}": values for col, values in table.items()})

    inv = Geod(ellps="WGS84").inv
    info["distance"] = {}
    for name, lon in REPORTED.items():
        try:
            df = answer(("line", lon, [9.002] * len(lon), ""))
        except Exception as exc:  # v0.5.7: HTTP 500 for a one-row run
            info["distance"][name] = {"error": type(exc).__name__}
            continue
        x, y, d = (df[c].to_numpy() for c in ("longitude", "latitude", "distance"))
        km = np.array([inv(*p)[2] / 1000 for p in zip(x[:-1], y[:-1], x[1:], y[1:])])
        info["distance"][name] = {
            "rows": len(d), "sum_km": round(float(d.sum()), 8),
            "sum_error_km": round(float(d.sum() - km.sum()), 8),
            "max_step_error_km": round(float(np.abs(d[1:] - km).max()), 9),
        }
    np.savez(out, **arrays)
    Path(out + ".json").write_text(json.dumps(info))


def worker_perf(out):
    from src.polyhandler import polyhandler
    from src.zprofile import zprofile

    def rect(a, b, s, n):
        return {"type": "Polygon", "coordinates": [[[a, s], [b, s], [b, n], [a, n], [a, s]]]}

    t = np.linspace(0, 2 * np.pi, 2000)
    circle = {"type": "Polygon", "coordinates": [np.c_[125 + np.cos(t), 20 + np.sin(t)].tolist()]}
    many = np.linspace(100, 120, 2000), 10 + np.sin(np.linspace(0, 30, 2000))
    pacific = np.array([-155, -143, -131, -118, -105, -92.0]), np.array([-30, -18, -6, 6, 18, 28.0])

    def poly(g, s):
        return lambda: polyhandler(g, 0, "zonly", 1, s)[0].height

    def line(lon, lat, mode=""):
        return lambda: zprofile(np.asarray(lon, float), np.asarray(lat, float), "dataframe," + mode, 1).height

    cases = {
        "polygon 0.05x0.05 s=5": (poly(rect(121, 121.05, 9, 9.05), 5), 20),
        "polygon 1x1 s=1": (poly(rect(121, 122, 22, 23), 1), 10),
        "polygon ribbon 60x0.02 s=1": (poly(rect(100, 160, 10, 10.02), 1), 10),
        "polygon 2000 vertices s=1": (poly(circle, 1), 7),
        "polygon 20x5 across 180 s=1": (poly(rect(170, -170, 10, 15), 1), 3),
        "line 0.1 deg": (line([121, 121.1], [22, 22.05]), 50),
        "line 0.1 deg zonly": (line([121, 121.1], [22, 22.05], "zonly"), 50),
        "line 20 deg across 180": (line([170, -170], [10, 15]), 15),
        "line 20 deg across 180 zonly": (line([170, -170], [10, 15], "zonly"), 15),
        "line 2000 vertices": (line(*many), 10),
        "line 2000 vertices zonly": (line(*many, "zonly"), 10),
        "line Pacific transect": (line(*pacific), 5),
        "line Pacific transect zonly": (line(*pacific, "zonly"), 5),
    }
    result = {}
    for name, (call, repeat) in cases.items():
        rows, walls = call(), []
        for _ in range(repeat):
            t0 = time.perf_counter()
            call()
            walls.append(time.perf_counter() - t0)
        result[name] = {"rows": rows, "ms": round(float(np.median(walls)) * 1000, 2)}
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
    result["peak RSS MB"] = round(rss)
    Path(out + ".json").write_text(json.dumps(result))


# --- judges ----------------------------------------------------------------

FULL = "~full"  # suffix of the untruncated twin of a truncated request
MAX_EDGE_CELLS = 0.02  # how far from an edge a corrected cell may be
MAX_SEAM_KM = 0.47  # one cell: the v0.5.7 distance error across a seam is below


def has_distance(req):
    return req[0] in ("line", "points") and "zonly" not in req[3]


def untruncated(mode):
    return ",".join(t for t in mode.split(",") if t != "truncate")


def inside_exact(ring, lon, lat):
    """Point in polygon with exact rationals, on the side the ring is on."""
    def x_of(v):
        return Fraction(v) + (360 if v < 0 and max(p for p, _ in ring) > 90 else 0)

    x, y, odd, near = x_of(lon), Fraction(lat), False, math.inf
    pts = [(x_of(p), Fraction(q)) for p, q in ring]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
        if (y0 > y) != (y1 > y):
            cross = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            odd ^= x < cross
            near = min(near, abs(float(cross - x)) * ARC)
    return odd, near


def cell_of(lon, lat):
    """(column, row, largest offset from the cell centre in degrees)."""
    x, y = (wrap(lon) + 180) * ARC - 0.5, (np.asarray(lat) + 90) * ARC - 0.5
    col, row = np.rint(x).astype(int), np.rint(y).astype(int)
    off = max(np.abs(x - col).max(initial=0), np.abs(y - row).max(initial=0)) / ARC
    return col, row, off


def allowed_change(req):
    """What v0.5.8 may change in this request: "distance", "cells" or None."""
    if req[0] == "line" and has_distance(req):
        steps = list(zip(req[1], req[1][1:], req[2], req[2][1:]))
        if any(a * b < 0 and (p == q or a == b) for a, b, p, q in steps):
            return "distance"
    if req[0] == "polygon":
        ring = req[1]
        if any(a * b < 0 and abs(a - b) > 180 and p != q for (a, p), (b, q) in zip(ring, ring[1:] + ring[:1])):
            return "cells"
    return None


def distance_steps(table):
    """WGS84 length in km from each row to the one before; the first is 0."""
    from pyproj import Geod

    x, y = table["longitude"], table["latitude"]
    return np.r_[0, np.array(Geod(ellps="WGS84").line_lengths(x, y)) / 1000] if len(x) > 1 else np.zeros(1)


def distance_problems(table):
    """`distance` against the WGS84 lengths of the rows returned."""
    d = table["distance"]
    if d.shape != table["longitude"].shape or not np.isfinite(d).all():
        return ["distance: wrong length or not finite"], math.inf
    if len(d) == 0 or d[0] != 0:
        return ["distance: does not start at 0"], math.inf
    km = distance_steps(table)
    worst = float(np.abs(d - km).max())
    bad = worst > 1e-8 or abs(float(d.sum() - km.sum())) > 1e-7
    return (["distance: differs from WGS84"] if bad else []), worst


def store_z(elev, col, row):
    """Elevations read from the store by cell index, a block for each side of 0."""
    out = np.zeros(len(col), dtype=np.int64)
    for side in (col < 180 * ARC, col >= 180 * ARC):
        if side.any():
            c, r = col[side], row[side]
            block = np.asarray(elev[int(r.min()):int(r.max()) + 1, int(c.min()):int(c.max()) + 1])
            out[side] = block[r - r.min(), c - c.min()]
    return out


def polygon_problems(req, table, elev):
    """Repeated cells, positions, elevations and owners of one answer."""
    out = []
    col, row, off = cell_of(table["longitude"], table["latitude"])
    if off > 1e-9:
        out.append("position is not a cell centre")
    owner = table["lineid"] if "lineid" in table else np.zeros(len(col), dtype=int)
    if req[0] == "polygon" or "lineid" in table:
        if len(set(zip(owner.tolist(), col.tolist(), row.tolist()))) != len(col):
            out.append("repeated cells")
    if req[0] == "multi" and "lineid" in table:
        rings = [part[0][:-1] for part in req[1]]
        if not all(0 <= k < len(rings) and inside_exact(rings[k], x, y)[0] for k, x, y in zip(
                owner.tolist(), wrap(table["longitude"]).tolist(), table["latitude"].tolist())):
            out.append("cell outside the part its lineid names")
    if not np.array_equal(store_z(elev, col, row), table["z"]):
        out.append("z differs from the store")
    if "distance" in table and not np.isnan(table["distance"].astype(float)).all():
        out.append("polygon distance is not null")
    return out


def judge(req, old, new, elev, twins=None):
    """Compare two answers to one request: ``(verdict, problems, facts)``.

    ``old`` and ``new`` map column names, in order, to arrays. The verdict is
    "identical", "distance" or "cells" (an accepted change) or "FAIL".
    Comparing coordinate sets is not enough: it misses wrong elevations,
    repeated rows, order and lineid. ``twins`` are the untruncated answers.
    """
    facts = {"old km": 0.0, "new km": 0.0, "steps": 0, "cells": 0, "near": 0.0}

    def fail(*problems):
        return "FAIL", list(problems), facts

    # 1. schema
    if list(old) != list(new):
        return fail(f"columns {list(old)} -> {list(new)}")
    need = {"longitude", "latitude", "z"} | ({"distance"} if "zonly" not in req[3] else set())
    need |= {"lineid"} if "lineid" in req[3] else set()
    if not need <= set(new):
        return fail(f"missing columns {sorted(need - set(new))}")
    for c in new:
        if old[c].dtype != new[c].dtype:
            return fail(f"{c}: dtype {old[c].dtype} -> {new[c].dtype}")
        if new[c].shape != new["z"].shape or old[c].shape != old["z"].shape:
            return fail(f"{c}: length differs from z")

    def equal(c, a, b):
        return np.array_equal(a[c], b[c], equal_nan=a[c].dtype.kind == "f")

    # 2. the new answer on its own
    polygonal = req[0] in ("polygon", "multi")
    problems = polygon_problems(req, new, elev) if polygonal else []
    if has_distance(req) and "truncate" not in req[3]:
        problems, facts["new km"] = distance_problems(new)
        facts["old km"] = distance_problems(old)[1]
    elif has_distance(req):
        # Rounded coordinates cannot be measured; the twin can.
        if twins is None:
            return fail("no untruncated twin")
        verdict, problems, facts = judge((*req[:3], untruncated(req[3])), *twins, elev)
        full = twins[1]
        if not equal("distance", new, full) or not equal("z", new, full):
            problems = problems + ["truncate changed distance or z"]
        if not all(np.array_equal(new[c], np.round(full[c], 5)) for c in ("longitude", "latitude")):
            problems = problems + ["truncate: coordinates are not the rounded ones"]
    if problems:
        return fail(*problems)

    # 3. against the old answer
    same_shape = old["z"].shape == new["z"].shape
    changed = [c for c in new if not same_shape or not equal(c, old, new)]
    if not changed:
        return "identical", [], facts
    allowed = allowed_change(req)
    if changed == ["distance"] and allowed == "distance":
        side = np.sign(wrap(new["longitude"]))
        step = np.flatnonzero(np.abs(old["distance"] - new["distance"]) > 1e-9)
        facts["steps"] = len(step)
        if (step == 0).any() or (side[step] == side[step - 1]).any():
            return fail("distance changed away from a seam")
        if facts["old km"] > MAX_SEAM_KM:
            return fail("the old distance is off by more than one cell")
        return "distance", [], facts
    if allowed != "cells":
        return fail(f"changed: {', '.join(changed)}")

    keys = [list(zip(*(t[c].tolist() for c in new if c in ("lineid", "longitude", "latitude")))) for t in (old, new)]
    if len(set(keys[0])) != len(keys[0]):
        return fail("repeated cells in the old answer")
    common = set(keys[0]) & set(keys[1])
    a, b = ({c: t[c][[k in common for k in ks]] for c in t} for t, ks in zip((old, new), keys))
    for c in new:  # same cells, same order, same values
        if not equal(c, a, b):
            return fail(f"{c}: common cells differ in value or order")
    at = [c for c in new if c in ("lineid", "longitude", "latitude")].index("longitude")
    for key in set(keys[0]) ^ set(keys[1]):
        truth, near = inside_exact(req[1], float(wrap(key[at])), key[at + 1])
        facts["cells"] += 1
        facts["near"] = max(facts["near"], near)
        if truth != (key in set(keys[1]) - common):
            return fail("a changed cell is on the wrong side of the edge")
        if near > MAX_EDGE_CELLS:
            return fail("a changed cell is not next to an edge")
    return "cells", [], facts


def tables(npz):
    """{request name: {column: array}}, columns in the order they were saved."""
    out = {}
    for key in npz.files:
        name, col = key.rsplit("/", 1)
        out.setdefault(name, {})[col] = npz[key]
    return out


def check_same(old, new, elev, reqs=None):
    """Judge every request. ``old`` and ``new`` come from ``tables``."""
    reqs = requests_same() if reqs is None else reqs
    groups, failures, rows = {}, [], 0
    total = {"steps": 0, "cells": 0, "near": 0.0, "old km": 0.0, "new km": 0.0}
    for name, req in reqs.items():
        group = groups.setdefault("-".join(name.split("-")[:-1]).rstrip("-"), {})
        if name not in old or name not in new:
            verdict, problems, facts = "FAIL", ["no answer"], total
        else:
            twins = (old.get(name + FULL), new.get(name + FULL))
            verdict, problems, facts = judge(req, old[name], new[name], elev, None if None in twins else twins)
            rows += len(new[name].get("z", ()))
        group[verdict] = group.get(verdict, 0) + 1
        if problems:
            failures.append((name, problems))
        for k in ("steps", "cells"):
            total[k] += facts[k] if facts is not total else 0
        for k in ("near", "old km", "new km"):
            total[k] = max(total[k], facts[k])
    print(f"same: {len(reqs)} requests, {rows:,} rows")
    for name, group in groups.items():
        print(f"  {name:15s} {group}")
    print(f"  accepted: {total['cells']} cells, all right by exact arithmetic, at most {total['near']:.4f} cell from "
          f"an edge; {total['steps']} distance steps")
    print(f"  largest distance error in km: old {total['old km']:.3g}, new {total['new km']:.3g}")
    for name, problems in failures[:20]:
        print("  FAIL", name, "; ".join(problems))
    return not failures


def row_differences(a, b):
    """What differs between two answers of /gebco, row by row, with all
    longitudes in 0-360. The tolerances (1e-9 degrees, 1e-9 km) cover the last
    digits of 0-360 numbers, nothing else; cells and z must be equal."""
    if "status" in a or "status" in b or list(a) != list(b):
        return ["schema"]
    if len(a["z"]) != len(b["z"]):
        return ["length"]
    x, y = (np.where(t["longitude"] < 0, t["longitude"] + 360, t["longitude"]) for t in (a, b))
    pairs = {
        "cells": np.array_equal(a["cell_lon"], b["cell_lon"]) and np.array_equal(a["cell_lat"], b["cell_lat"]),
        "z": np.array_equal(a["z"], b["z"]),
        "position": np.abs(x - y).max() <= 1e-9 and np.abs(a["latitude"] - b["latitude"]).max() <= 1e-9,
        "distance": np.abs(a["distance"] - b["distance"]).max() <= 1e-9,
    }
    return [k for k, equal in pairs.items() if not equal]


def on_grid_line(x):
    """Exactly on a line between two columns, as the decimal the caller wrote."""
    return (Fraction(repr(x)) * ARC).denominator == 1


def exact_positions(req, x, y):
    """Exact positions the row (x, y) may stand for: a vertex, or the point of
    an edge at a multiple of 1/960 degree, where the walk takes its samples."""
    lon, lat = ([Fraction(repr(v)) for v in values] for values in req)
    out = []
    for a, b, p, q in zip(lon, lon[1:], lat, lat[1:]):
        b -= 360 * round((b - a) / 360)
        turn = 360 * round((float(a + b) / 2 - x) / 360)
        out += [(a, p), (b, q)]
        u, w = Fraction(round((x + turn) * 960), 960), Fraction(round(y * 960), 960)
        if a != b:
            out.append((u, p + (q - p) * (u - a) / (b - a)))
        if p != q:
            out.append((a + (b - a) * (w - p) / (q - p), w))
    return [(u, w) for u, w in out if abs(float(w) - y) < 1e-9 and abs((float(u) - x + 180) % 360 - 180) < 1e-9]


def spans(req):
    """Exact (d lon, d lat) of a line of two vertices, the shorter way."""
    (a, b), (p, q) = ([Fraction(repr(v)) for v in values] for values in req)
    return b - a - 360 * round((b - a) / 360), q - p


def sampling_problems(req, t, elev, old_seam=False):
    """Check one answer for a line of two vertices on its own, row by row.

    It must start and end at the vertices; every row must lie on the edge and
    in its cell; the rows on both sides of 0 / 180 must be half a cell from
    it (0.499 for steep edges). Between these anchors the rows must be all samples of the walk, three
    quarters into each cell along the longer axis, none missing and none
    added, except in the cell the first anchor already stands for. An edge
    along a parallel or meridian starts, also after a seam, with the sample of
    its first cell instead of the anchor. z must be the store's; distances
    must match WGS84. ``old_seam`` allows the known error of v0.5.7 on the
    step across a seam. This compares numbers with the store and with geometry
    to 1e-9 degrees; it is not a proof in exact arithmetic."""
    if "status" in t or len(req[0]) != 2:
        return ["cannot be checked"]
    dx, dy = map(float, spans(req))
    lon, lat = wrap(t["longitude"]), t["latitude"]
    along = wrap(lon - req[0][0])
    out = []
    straight = dx == 0 or dy == 0
    start, first_cell = [along[0], lat[0] - req[1][0]], [t["cell_lon"][0], t["cell_lat"][0]]
    if straight:  # the first cell must contain the vertex, or touch it
        vertex = np.array([req[0][0] + 180, req[1][0] + 90]) * ARC - first_cell
        start = [0 if -1e-6 <= v <= 1 + 1e-6 else 1 for v in vertex]
    if np.abs([*start, wrap(along[-1] - dx), lat[-1] - req[1][1]]).max() > 1e-9:
        out.append("does not run from vertex to vertex")
    off = lat - req[1][0] - along * dy / dx if abs(dx) >= abs(dy) else along - (lat - req[1][0]) * dx / dy
    if np.abs(off).max() > 1e-9:
        out.append("a row is off the line")
    for value, base, cell in ((lon, 180, "cell_lon"), (lat, 90, "cell_lat")):
        into = (value + base) * ARC - t[cell]
        if into.min() < -1e-6 or into.max() > 1 + 1e-6:
            return out + ["a position is outside its cell"]  # nor is it safe to read there

    crossing = (np.flatnonzero(np.sign(lon[1:]) != np.sign(lon[:-1])) + 1).tolist()
    if len(crossing) != (1 if req[0][0] * req[0][1] < 0 else 0):
        return out + ["wrong number of seam crossings"]
    for k in crossing:
        gap = np.minimum(np.abs(lon[k - 1:k + 1]), 180 - np.abs(lon[k - 1:k + 1])) * ARC
        gap *= max(1, abs(dy / dx))  # cells along the longer axis
        placed = np.abs(gap - 0.4995) < 0.000501  # 0.5, or 0.499 if steep
        if not placed[0] or not (gap[1] < 1 if straight else placed[1]):
            out.append("a row next to the seam is missing or misplaced")
    axes = [(lon, 180, "cell_lon")] * (abs(dx) >= abs(dy)) + [(lat, 90, "cell_lat")] * (abs(dy) >= abs(dx))
    for i, j in zip([0, *crossing], [*(k - 1 for k in crossing), len(lon) - 1]):
        def complete(value, base, cell):
            x = (value + base) * 960  # samples are at 4k + 3
            lo, hi = sorted((x[i], x[j]))
            want = np.arange(math.floor(lo / 4) * 4 + 3, hi, 4)
            want = want[(want > lo + 1e-6) & (want < hi - 1e-6) & (want // 4 != t[cell][i])]
            inner = x[i + 1:j] if x[j] >= x[i] else x[i + 1:j][::-1]
            return inner.shape == want.shape and np.abs(inner - want).max(initial=0) < 1e-6

        if not any(complete(*axis) for axis in axes):
            out.append("rows are missing, added or out of order")

    if not np.array_equal(store_z(elev, t["cell_lon"], t["cell_lat"]), t["z"]):
        out.append("z differs from the store")
    if old_seam:
        km = distance_steps(t)
        if np.abs(t["distance"] - km)[crossing].max(initial=0) <= MAX_SEAM_KM:
            t = {**t, "distance": np.where(np.isin(np.arange(len(km)), crossing), km, t["distance"])}
    return out + distance_problems(t)[0]


def grid_line_cause(req, old, new):
    """Where two answers for a line differ in cells, prove with exact rationals
    that the position is on a grid line, equally near to both cells, which lie
    side by side. Returns the kind of place, or None.

    A row in one answer only is allowed only if the cell of the first vertex
    changed and the row is within a cell of that vertex; `sampling_problems`
    shows that each answer has the rows that follow from its first cell."""
    def by_place(t):
        x = np.where(t["longitude"] < 0, t["longitude"] + 360, t["longitude"])
        rows = zip(x.tolist(), t["latitude"].tolist(), t["cell_lon"].tolist(), t["cell_lat"].tolist())
        return {(round(a, 8), round(b, 8)): (a, b, c, d) for a, b, c, d in rows}

    a, b = by_place(old), by_place(new)
    if len(a) != len(old["z"]) or len(b) != len(new["z"]):
        return None  # repeated positions cannot be paired
    changed = [k for k in b if k in a and a[k][2:] != b[k][2:]]
    for key in changed:
        x, y, col, row = b[key]
        if abs(col - a[key][2]) + abs(row - a[key][3]) != 1:
            return None
        axis = 0 if col != a[key][2] else 1
        if not any((where[axis] * ARC).denominator == 1 for where in exact_positions(req, x, y)):
            return None
    first = next(iter(b))
    single = a.keys() ^ b.keys()
    if single and first not in changed:
        return None
    for x, y in single:
        if max(abs((x - first[0] + 180) % 360 - 180), abs(y - first[1])) * ARC > 1 + 1e-6:
            return None
    if first in changed or next(reversed(b)) in changed:
        return "a vertex"
    return "a sampled position" if changed else None


def judge_unsigned(req, old_signed, old_unsigned, new_signed, new_unsigned, elev):
    """``(verdict, problems)`` for one line in both spellings and revisions.

    None of the requests has a vertex on 0 / 180 or an edge of 180 degrees, so
    no documented exception to signed / 0-360 equality applies here. Where the
    revisions differ, both answers must first be right on their own; only then
    is the difference attributed to a cause."""
    problems = []
    if diff := row_differences(new_signed, new_unsigned):
        problems.append(f"new: 0-360 differs from signed in {diff}")
    seam = allowed_change(("line", *req, "")) == "distance"
    diff = row_differences(old_signed, new_signed)
    if diff and not (seam and diff == ["distance"] and not sampling_problems(req, old_signed, elev, old_seam=True)):
        problems.append(f"signed: new differs from old in {diff}")
    diff = row_differences(old_unsigned, new_unsigned)
    if not diff:
        return ("FAIL" if problems else "same as old"), problems

    verdict = None
    wrong = [f"{tag} 0-360: {text}" for tag, t in (("old", old_unsigned), ("new", new_unsigned))
             for text in sampling_problems(req, t, elev, old_seam=seam and tag == "old")]
    if wrong:
        problems += wrong
    elif diff == ["distance"]:
        verdict = "changed: distance across a seam (R2)"
    elif kind := grid_line_cause(req, old_unsigned, new_unsigned):
        verdict = f"changed: {kind} on a grid line (R1)"
    elif abs(spans(req)[0]) == abs(spans(req)[1]):  # either axis may lead
        verdict = "changed: an edge of exactly 45 degrees (R1)"
    if verdict is None:
        problems.append(f"0-360: unexplained difference from old in {diff}")
    return ("FAIL" if problems else verdict), problems


def check_unsigned(old, new, elev, lines=None):
    lines = lon360_lines() if lines is None else lines
    counts, failures = {}, []
    facts = {"old: 0-360 differs from signed": 0, "new: 0-360 differs from signed": 0,
             "old and new 0-360 differ in cells": 0, "old and new 0-360 differ in z": 0}
    for name, req in lines.items():
        four = [t.get(f"{name}@{k}") for t in (old, new) for k in ("signed", "unsigned")]
        if any(t is None for t in four):
            verdict, problems = "FAIL", ["no answer"]
        else:
            verdict, problems = judge_unsigned(req, *four, elev)
            os_, ou, ns, nu = four
            facts["old: 0-360 differs from signed"] += bool({"length", "cells", "z"} & set(row_differences(os_, ou)))
            facts["new: 0-360 differs from signed"] += bool(row_differences(ns, nu))
            facts["old and new 0-360 differ in cells"] += not all(
                np.array_equal(ou.get(c), nu.get(c)) for c in ("cell_lon", "cell_lat"))
            facts["old and new 0-360 differ in z"] += not np.array_equal(ou.get("z"), nu.get("z"))
        counts[verdict] = counts.get(verdict, 0) + 1
        if problems:
            failures.append((name, problems))
    print(f"unsigned: {len(lines)} lines sent to /gebco as 0-360 with mode=lon360, and signed")
    for part in (facts, counts):
        for label, n in sorted(part.items()):
            print(f"  {label:42s} {n}")
    for name, problems in failures[:20]:
        print("  FAIL", name, "; ".join(problems))
    return not failures


def check_parity(groups):
    print("parity: /gebco against the functions called by this script, new revision")
    for group, entry in groups.items():
        print(f"  {group:32s} {entry['compared']:4d} compared, {len(entry['different'])} different"
              + "".join(f" {n}" for n in entry["different"][:12]))
    return all(e["compared"] and not e["different"] for e in groups.values())


def check_lattice(old, new):
    print(f"lattice: {len(new)} rectangles against the integer oracle, sample 1/5/9")
    for kind in sorted({c["kind"] for c in new}):
        a, b = ([c for c in cases if c["kind"] == kind] for cases in (old, new))
        print(f"  {kind:34s} {len(b):3d} cases; signed answer differs from old: "
              f"{sum(p['cells'] != q['cells'] for p, q in zip(a, b))}")
        for tag, cases in (("old", a), ("new", b)):
            print(f"  {'':34s} {tag}: right {sum(c['signed'] for c in cases)} signed, "
                  f"{sum(c['unsigned'] for c in cases)} 0-360; spellings equal {sum(c['alias'] for c in cases)}")
    return all(c["signed"] and c["unsigned"] and c["alias"] for c in new)


def policy(path):
    """Cells and elevations if grid-line positions followed one rule."""
    import zarr

    from src.line_planner import gridded_arcsec

    def uniform(value, dec, base):
        return max(math.ceil((Fraction(f"{value:.{dec}f}") + base) * ARC) - 1, 0)

    print("policy (information only): current cell rule against a uniform west/south rule")
    for step, dec in ((1, 0), (0.5, 1), (0.1, 1), (0.05, 2), (0.01, 2)):
        n = round(180 / step)
        lon = [round(k * step, dec) for k in range(-n, n + 1)]
        moved = np.mean([gridded_arcsec(v, 180, ARC) != uniform(v, dec, 180) for v in lon])
        print(f"  longitudes at {step:<4}: {len(lon):6d} values, {moved:6.1%} would move one cell")
    for axis, base, name in (("west", 180, "lon"), ("south", 90, "lat")):
        centre = zarr.open(path, mode="r")[name][:]
        k = np.arange(len(centre))
        edge = (4 * k + 3 - 960 * base) / 960  # the double nearest to the exact value
        kept = np.mean(np.searchsorted(centre, edge - 0.25 / ARC) == k)
        print(f"  sampling, {axis} edges a quarter cell past a centre: v0.5.7 included that centre in {kept:.1%} "
              "of them, now always")
    elev = zarr.open(path, mode="r")["elevation"]
    row0, col0 = (20 + 90) * ARC - 2, (118 + 180) * ARC - 2
    box = elev[row0:row0 + 10 * ARC + 4, col0:col0 + 10 * ARC + 4].astype(int)
    for step, dec in ((0.1, 1), (0.05, 2), (0.01, 2)):
        lon = [round(118 + k * step, dec) for k in range(round(10 / step) + 1)]
        lat = [round(20 + k * step, dec) for k in range(round(10 / step) + 1)]
        now, then = (
            box[np.ix_([f(v, 90) - row0 for v in lat], [f(v, 180) - col0 for v in lon])]
            for f in (lambda v, b: gridded_arcsec(v, b, ARC), lambda v, b, d=dec: uniform(v, d, b)))
        dz = np.abs(now - then)
        hit = dz[dz > 0]
        p50, p95 = np.percentile(hit, [50, 95])
        print(f"  118-128E 20-30N at {step:<4}: {dz.size:8,d} points, {len(hit) / dz.size:5.1%} change z; "
              f"|dz| median {p50:.0f} m, p95 {p95:.0f} m, max {hit.max()} m")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--repo-root", type=Path, default=ROOT)
    ap.add_argument("--zarr", type=Path, default=ROOT / "data" / "GEBCO_2026_sub_ice_topo.zarr")
    ap.add_argument("--worker", choices=["rows", "parity", "perf"], help=argparse.SUPPRESS)
    ap.add_argument("--out", help=argparse.SUPPRESS)
    args = ap.parse_args()
    root, store = args.repo_root.resolve(), str(args.zarr.resolve())
    sys.path.insert(0, str(root))
    if args.worker:
        os.chdir(root)
        os.environ.update(GEBCO_DASK_POOL_SIZE="0", GEBCO_LOG_SAMPLE_RATE="0")
        open_store(store)
        {"rows": worker_rows, "parity": worker_parity, "perf": worker_perf}[args.worker](args.out)
        return 0

    base = args.baseline.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        def start(kind, tag, where):
            return subprocess.Popen(
                [sys.executable, __file__, "--worker", kind, "--out", f"{tmp}/{tag}-{kind}.npz",
                 "--baseline", str(base), "--repo-root", str(where), "--zarr", store])

        jobs = [start("rows", "old", base), start("rows", "new", root), start("parity", "new", root)]
        if any([j.wait() for j in jobs]):
            return 2
        for tag, where in (("old", base), ("new", root)):  # one at a time
            if start("perf", tag, where).wait():
                return 2
        info = {(t, k): json.loads(Path(f"{tmp}/{t}-{k}.npz.json").read_text())
                for t, k in (("old", "rows"), ("new", "rows"), ("new", "parity"), ("old", "perf"), ("new", "perf"))}
        import zarr

        elev = zarr.open(store, mode="r")["elevation"]
        with np.load(f"{tmp}/old-rows.npz") as a, np.load(f"{tmp}/new-rows.npz") as b:
            old, new = tables(a), tables(b)
        ok = check_same(old, new, elev)
        ok &= check_unsigned(old, new, elev)
    ok &= check_parity(info["new", "parity"])

    print("alias: signed against 0-360 GeoJSON")
    for tag in ("old", "new"):
        print(f"  {tag}: {info[tag, 'rows']['alias']}")
    alias = info["new", "rows"]["alias"]
    ok &= alias["different"] == alias["error"] == 0
    ok &= check_lattice(info["old", "rows"]["lattice"], info["new", "rows"]["lattice"])
    print("distance: latitude 9.002, against WGS84 lengths of the rows returned")
    for name in REPORTED:
        for tag in ("old", "new"):
            print(f"  {name:16s} {tag}: {info[tag, 'rows']['distance'][name]}")
        ok &= info["new", "rows"]["distance"][name].get("max_step_error_km", 1) < 1e-8
    policy(store)
    print("perf: median ms, old -> new (information only, no limit is applied)")
    for name, new in info["new", "perf"].items():
        old = info["old", "perf"][name]
        if isinstance(new, dict):
            print(f"  {name:30s} rows {old['rows']:>8,} -> {new['rows']:>8,}   {old['ms']:8.2f} -> {new['ms']:8.2f}")
        else:
            print(f"  {name}: {old} -> {new}")
    print("CORRECTNESS:", "PASS" if ok else "FAIL", "(same, unsigned, parity, alias, lattice, distance; not performance)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
