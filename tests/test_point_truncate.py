"""v0.5.8 round 3: ``truncate`` of a single point keeps the v0.5.7 rounding.

v0.5.7 used Python's round() for one point and np.round() for two or more. They
differ when the sixth decimal is a 5; only the echoed coordinate is concerned.
"""
from __future__ import annotations

import numpy as np
import pytest

from src.polyhandler import polyhandler
from src.zprofile import zprofile

# input, v0.5.7 output
HALVES = [(121.123475, 121.12347), (120.000005, 120.00001), (-0.000005, -0.00001)]


@pytest.mark.parametrize("value, want", HALVES)
@pytest.mark.parametrize("mode", ["truncate", "truncate,point", "truncate,zonly", "truncate,row"])
def test_single_point_keeps_its_rounding(global_grid, api, value, want, mode):
    lat = value / 2 if abs(value) > 90 else value
    want_lat = round(lat, 5)
    body = api(lon=repr(value), lat=repr(lat), mode=mode).json()
    row = body[0] if "row" in mode else {k: v[0] for k, v in body.items()}
    assert (row["longitude"], row["latitude"]) == (want, want_lat)

    point = {"type": "Point", "coordinates": [value, lat]}
    df = polyhandler(point, 0, mode.replace(",row", ""), 1, 1)[0]
    assert (df["longitude"][0], df["latitude"][0]) == (want, want_lat)


def test_single_point_lon360(global_grid, api):
    for value, want in (("301.123475", 301.12347), ("121.123475", 121.12347), ("359.999995", 359.99999)):
        body = api(lon=value, lat="9", mode="truncate,lon360").json()
        assert body["longitude"] == [pytest.approx(want, abs=1e-12)]


def test_against_python_round(global_grid):
    rng = np.random.default_rng(3)
    lon = (rng.integers(-17_999_999, 17_999_999, 400) * 10 + 5) / 1e6
    for x in lon.tolist():
        out = zprofile(np.array([x]), np.array([x / 2]), "dataframe,truncate")
        assert out["longitude"][0] == round(x, 5) and out["latitude"][0] == round(x / 2, 5)


def test_truncate_changes_nothing_else(global_grid):
    for x in (121.123475, 120.000005, -0.000005, -179.95):
        full, short = (zprofile(np.array([x]), np.array([9.05]), "dataframe" + m) for m in ("", ",truncate"))
        assert full["z"][0] == short["z"][0] and full["distance"][0] == short["distance"][0] == 0


def test_two_points_keep_numpy_rounding(global_grid):
    lon = np.array([121.123475, 120.000005])
    out = zprofile(lon, np.array([9.0, 9.1]), "dataframe,truncate,point")
    np.testing.assert_array_equal(out["longitude"].to_numpy(), np.round(lon, 5))
