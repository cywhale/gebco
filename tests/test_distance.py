"""v0.5.8 round 2 (R2): ``distance`` is the length between the rows returned.

``tests.oracle.assert_distance`` recomputes every step, and the sum.
"""
from __future__ import annotations

import numpy as np
import pytest

import src.zprofile as zp
from src.polyhandler import polyhandler
from src.zprofile import zprofile
from tests.oracle import assert_distance

LAT = 9.002


def run(lon, lat=None, mode=""):
    lat = [LAT] * len(lon) if lat is None else lat
    df = zprofile(np.array(lon, float), np.array(lat, float), f"dataframe,{mode}", 1)
    return {c: df[c].to_numpy() for c in df.columns}


@pytest.mark.parametrize("lon, total", [
    ([-0.05, 0.05], 11.11027556),
    ([0.05, -0.05], 10.88119771),
    ([-0.001, 0.05] * 5, 49.55411975),
    ([179.999, -179.95] * 5, 53.21936530),
])
def test_reported_cases(global_grid, lon, total):
    out = run(lon)
    assert_distance(out)
    assert out["distance"].sum() == pytest.approx(total, abs=1e-8)


@pytest.mark.parametrize("seam", [0, 180, 121])
@pytest.mark.parametrize("dlon, dlat", [
    ([-0.05, 0.05], [0, 0]), ([0, 0], [0, 0.05]), ([0, 0], [0.05, 0]),     # horizontal, vertical
    ([-0.001, 0.001], [0, 0.5]), ([-0.01, 0.01], [0.3, 0]),               # steep
    ([-0.001, 0.05], [0, 0]), ([-0.05, 0.001], [0, 0]), ([-0.001, 0.001], [0, 0]),  # one-row runs
    ([-0.05, 0.05, -0.05, 0.05], [0, 0.01, 0.02, -0.03]),                 # repeated
    ([0, 0], [0, 0]), ([0.02, 0.02, 0.02], [0, 0, 0]),                     # same position
    ([-0.05, 0, 0.05], [0, 0, 0]), ([-0.05, 0, 0], [0, 0, 0.05]),
])
def test_shapes(global_grid, seam, dlon, dlat):
    lon = (np.array(dlon) + seam + 180) % 360 - 180
    for sign in (1, -1):
        x = np.where(np.abs(lon) == 180, sign * 180.0, lon)
        out = run(x, LAT + np.array(dlat))
        assert_distance(out)
        z = run(x, LAT + np.array(dlat), "zonly")
        for key in z:
            np.testing.assert_array_equal(out[key], z[key])


def test_output_modes_do_not_change_distance(global_grid):
    lon, lat = [-0.05, 0.013, -0.02], [9, 9.01, 9.2]
    want = run(lon, lat)["distance"]
    for mode in ("truncate", "lon360", "truncate,lon360"):
        np.testing.assert_array_equal(run(lon, lat, mode)["distance"], want)
    assert_distance(run(lon, lat, "lon360"))


def test_point_mode_is_pairwise_between_the_inputs(global_grid):
    lon, lat = [-0.05, 0.05, 179.9, -179.9], [9, 9.1, -20, -20]
    out = run(lon, lat, "point")
    np.testing.assert_array_equal(out["longitude"], lon)
    assert_distance(out)
    assert out["distance"][3] < 25  # across 180, not around the world


def test_single_point_is_zero(global_grid):
    assert run([0.05])["distance"].tolist() == [0]


def test_components_are_not_connected(global_grid):
    parts = [[[-0.05, 9], [0.05, 9]], [[150, 9], [150.05, 9.02]], [[179.99, 0], [-179.99, 0]]]
    df, _ = polyhandler({"type": "MultiLineString", "coordinates": parts}, 0, "", 1, 5)
    for i in range(3):
        part = df.filter(df["lineid"] == i)
        assert part["distance"][0] == 0
        assert_distance({c: part[c].to_numpy() for c in part.columns})
    assert df["distance"].max() < 1


def test_zonly_never_computes_distance(global_grid, monkeypatch):
    class NoGeod:
        def __getattr__(self, name):
            raise AssertionError("distance computed")

    monkeypatch.setattr(zp, "_GEOD_WGS84", NoGeod())
    for lon in ([0.05], [-0.05, 0.05], [179.99, -179.99, 179.9]):
        run(lon, mode="zonly")
        run(lon, mode="zonly,point")
    with pytest.raises(AssertionError, match="distance computed"):
        run([-0.05, 0.05])
