"""v0.5.8 G1 / G2: inline input through the real endpoint.

The TestClient re-raises server exceptions, so an unhandled error fails the
test instead of appearing as a 500.
"""
from __future__ import annotations

import copy
import json
import random

import pytest

import src.config as config

RING = [[121, 9], [121.05, 9], [121.05, 9.05], [121, 9.05], [121, 9]]
HOLE = [[121.01, 9.01], [121.02, 9.01], [121.02, 9.02], [121.01, 9.02], [121.01, 9.01]]
LINE = [[121, 9], [121.05, 9.01]]
POLYGON = {"type": "Polygon", "coordinates": [RING]}


def feature(geometry):
    return {"type": "Feature", "properties": {}, "geometry": geometry}


def collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


def polygon(*rings):
    return {"type": "Polygon", "coordinates": list(rings)}


def line(*positions):
    return {"type": "LineString", "coordinates": list(positions)}


def nested(depth):
    g = line(*LINE)
    for _ in range(depth):
        g = {"type": "GeometryCollection", "geometries": [g]}
    return g


BAD = {
    # neither GeoJSON nor lon/lat arrays
    "top-level list": ([1, 2], "jsonsrc must be"),
    "empty object": ({}, "jsonsrc must be"),
    "latitude missing": ({"longitude": [121]}, "jsonsrc must be"),
    "unknown type": ({"type": "Circle", "coordinates": [121, 9]}, "jsonsrc must be"),
    "lower-case type": ({"type": "polygon", "coordinates": [RING]}, "jsonsrc must be"),
    "type not a string": ({"type": ["Polygon"], "coordinates": [RING]}, "jsonsrc must be"),
    # arrays
    "scalar": ({"longitude": 121, "latitude": 9}, "longitude: expected an array"),
    "null array": ({"longitude": [121], "latitude": None}, "latitude: expected an array"),
    "empty arrays": ({"longitude": [], "latitude": []}, "longitude: must not be empty"),
    "2-D": ({"longitude": [[121]], "latitude": [[9]]}, "longitude[0]: expected a number"),
    "null value": ({"longitude": [121, None], "latitude": [9, 9]}, "longitude[1]"),
    "boolean": ({"longitude": [True, 1], "latitude": [9, 9]}, "longitude[0]"),
    "text": ({"longitude": ["x"], "latitude": [9]}, "longitude[0]"),
    "huge integer": ({"longitude": [10**400], "latitude": [9]}, "longitude[0]"),
    "NaN": ('{"longitude":[NaN],"latitude":[9]}', "longitude[0]"),
    "infinite": ('{"longitude":[121],"latitude":[1e999]}', "latitude[0]"),
    "length mismatch": ({"longitude": [121, 122], "latitude": [9]}, ""),
    "longitude range": ({"longitude": [181], "latitude": [9]}, ""),
    "latitude range": ({"longitude": [121], "latitude": [91]}, ""),
    # positions
    "1 number": (line([121], [122]), "coordinates[0]"),
    "4 numbers": (line([121, 9, 0, 0], [122, 9]), "coordinates[0]"),
    "position is text": (line("ab", [122, 9]), "coordinates[0]"),
    "text number": (line(["121", 9], [122, 9]), "coordinates[0]"),
    "null altitude": (line([121, 9, None], [122, 9]), "coordinates[0]"),
    "GeoJSON longitude range": (line([360.1, 9], [122, 9]), "longitude 360.1 out of"),
    "GeoJSON latitude range": (line([121, 9], [122, -90.1]), "coordinates[1]: latitude -90.1"),
    "GeoJSON NaN": ('{"type":"Point","coordinates":[NaN,9]}', "coordinates"),
    # nesting
    "no coordinates": ({"type": "Polygon"}, "geometry: missing coordinates"),
    "null coordinates": ({"type": "LineString", "coordinates": None}, "expected an array"),
    "one-point line": (line([121, 9]), "at least 2 positions"),
    "empty line": (line(), "must not be empty"),
    "ring instead of rings": ({"type": "Polygon", "coordinates": RING}, "coordinates[0][0]"),
    "polygon as multi": ({"type": "MultiPolygon", "coordinates": [RING]}, "coordinates[0][0][0]"),
    "empty polygon": (polygon(), "must not be empty"),
    "empty multipolygon": ({"type": "MultiPolygon", "coordinates": []}, "must not be empty"),
    "bad member of multiline": (
        {"type": "MultiLineString", "coordinates": [LINE, [[121, 9]]]}, "coordinates[1]"),
    # rings
    "two-point ring": (polygon(RING[:2]), "coordinates[0]: a polygon ring needs"),
    "bow tie": (polygon([[121, 9], [121.05, 9.05], [121.05, 9], [121, 9.05]]), "coordinates[0]"),
    "zero area": (polygon([[121, 9], [121.05, 9], [121.1, 9]]), "coordinates[0]"),
    "zero width": (polygon([[121, 9], [121, 9.1], [121, 9.2]]), "coordinates[0]"),
    "around a pole": (polygon([[0, 80], [120, 80], [-120, 80]]), "encloses a pole"),
    "hole too short": (polygon(RING, HOLE[:2]), "coordinates[1]"),
    "hole outside": (polygon(RING, [[x + 1, y] for x, y in HOLE]), "coordinates[1]: hole"),
    "hole across the shell": (polygon(RING, [[x + 0.035, y] for x, y in HOLE]), "coordinates[1]: hole"),
    "hole bow tie": (
        polygon(RING, [[121.01, 9.01], [121.02, 9.02], [121.02, 9.01], [121.01, 9.02]]),
        "coordinates[1]: hole"),
    "same hole twice": (polygon(RING, HOLE, HOLE), "holes overlap"),
    "bow tie on the dateline": (
        polygon([[179.9, 9], [-179.9, 9.1], [-179.9, 9], [179.9, 9.1]]), "coordinates[0]"),
    # features
    "no geometry": ({"type": "Feature", "properties": {}}, "feature.geometry"),
    "null geometry": (feature(None), "feature.geometry"),
    "geometry is a feature": (feature(feature(POLYGON)), "feature.geometry"),
    "geometry is a list": (feature([1]), "feature.geometry"),
    "no features": ({"type": "FeatureCollection"}, "features: expected an array"),
    "features is an object": ({"type": "FeatureCollection", "features": {}}, "features"),
    "null feature": (collection(feature(POLYGON), None), "features[1]"),
    "bare geometry as feature": (collection(POLYGON), "features[0]"),
    "bad third feature": (
        collection(*[feature(POLYGON)] * 2, feature(line([121, 9]))),
        "features[2].geometry.coordinates"),
    "no geometries": ({"type": "GeometryCollection"}, "geometry.geometries"),
    "bad collection member": (
        {"type": "GeometryCollection", "geometries": [POLYGON, {"type": "Circle"}]},
        "geometries[1]"),
    "deep collections": (nested(40), "nested too deeply"),
    # parser
    "truncated": ('{"longitude":[1,2],', "inline jsonsrc is not valid JSON"),
    "deep arrays": ("[" * 20000, "inline jsonsrc"),
    "5000-digit integer": ('{"longitude":[' + "9" * 5000 + '],"latitude":[9]}', "inline jsonsrc"),
}
LIBRARY_TEXT = (
    "numpy", "shapely", "GEOS", "Traceback", "NoneType", "KeyError", "not iterable",
    "list indices", "inhomogeneous", "zero-size", "recursion", "float()", "int string",
    "Self-intersection", "LinearRing", "array must",
)


@pytest.mark.parametrize("name", BAD)
def test_bad_inline_input_is_a_stable_400(global_grid, api, name):
    payload, expected = BAD[name]
    response = api(jsonsrc=payload)
    assert response.status_code == 400, response.text[:300]
    body = response.json()
    assert list(body) == ["Error"] and body["Error"] and expected in body["Error"]
    assert len(body["Error"]) < 300
    assert not [t for t in LIBRARY_TEXT if t in body["Error"]]
    assert global_grid.cells_read == 0  # rejected before any data is read


@pytest.mark.parametrize("name, payload, rows", [
    ("unclosed ring", polygon(RING[:-1]), 144),
    ("closed ring", polygon(RING), 144),
    ("clockwise", polygon(RING[::-1]), 144),
    ("altitude", polygon([[*p, 5] for p in RING]), 144),
    ("no properties", {"type": "Feature", "geometry": POLYGON}, 144),
    ("null properties", {"type": "Feature", "properties": None, "id": 7, "geometry": POLYGON}, 144),
    ("foreign members", {**POLYGON, "crs": {"type": "name"}, "bbox": [1, 2]}, 144),
    ("empty collection", collection(), 0),
    ("numeric strings", {"longitude": ["121", "121.05"], "latitude": ["9", "9.01"]}, 14),
    ("other members", {"type": "track", "longitude": [121], "latitude": [9]}, 1),
    ("repeated vertex", polygon([RING[0], *RING]), 144),
    ("nested collections", nested(5), 14),
])
def test_accepted_input_stays_accepted(global_grid, api, name, payload, rows):
    response = api(jsonsrc=payload, sample=1, mode="zonly")
    assert response.status_code == 200, response.text
    assert len(response.json()["z"]) == rows


def test_leading_whitespace_is_still_inline(global_grid, api):
    assert api(jsonsrc=" \n" + json.dumps(POLYGON)).status_code == 200


@pytest.mark.parametrize("params", [
    {}, {"lon": "121"}, {"lon": "121", "lat": "x"}, {"lon": "121,122", "lat": "9"},
    {"lon": "nan", "lat": "9"}, {"lon": "121", "lat": "inf"},
])
def test_bad_query_parameters_are_400(global_grid, api, params):
    response = api(**params)
    assert response.status_code == 400 and list(response.json()) == ["Error"]


def test_413_stays_distinct_from_400(global_grid, api, monkeypatch):
    monkeypatch.setattr(config, "MAX_POLYGON_CELLS", 100)
    monkeypatch.setattr(config, "MAX_LINE_CHUNKS", 1)
    monkeypatch.setattr(config, "LINE_SPARSE_MIN_CELLS", 1)
    assert api(jsonsrc=POLYGON).status_code == 413
    assert api(jsonsrc=line([0, 0], [60, 60]), mode="zonly").status_code == 413


def test_internal_value_errors_are_not_reported_as_bad_input(global_grid, api, mocker):
    """A bug must not look like the caller's mistake."""
    mocker.patch("gebco_app.polyhandler", side_effect=ValueError("internal detail"))
    with pytest.raises(ValueError, match="internal detail"):
        api(jsonsrc=POLYGON)


def test_mutated_geojson_never_crashes(global_grid, api):
    """Random damage gives 200 / 400 / 413, never an unhandled exception."""
    rng = random.Random(58)
    seeds = [
        collection(feature(polygon(RING, HOLE)), feature(line(*LINE))),
        {"type": "MultiPolygon", "coordinates": [[RING, HOLE]]},
        {"type": "GeometryCollection", "geometries": [{"type": "MultiPoint", "coordinates": LINE}]},
        {"longitude": [121, 121.05], "latitude": [9, 9.01]},
    ]
    junk = [None, True, "", "x", [], {}, [[]], -1, 1e308, 10**400, 180, -180, 360, 90, -90, [1, 2]]

    def paths(node, at=()):
        items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for key, value in items:
            yield at + (key,)
            yield from paths(value, at + (key,))

    seen = set()
    for _ in range(1500):
        obj = copy.deepcopy(rng.choice(seeds))
        for _ in range(rng.choice([1, 1, 2, 3])):
            options = list(paths(obj))
            if not options:
                break
            *parents, key = rng.choice(options)
            node = obj
            for p in parents:
                node = node[p]
            if rng.random() < 0.3:
                del node[key]
            else:
                node[key] = copy.deepcopy(rng.choice(junk))
        mode = rng.choice(["", "zonly", "lineid", "lon360", "row", "connect_pts", "point"])
        response = api(jsonsrc=obj, mode=mode, sample=50)
        assert response.status_code in (200, 400, 413), obj
        seen.add(response.status_code)
        if response.status_code != 200:
            assert list(response.json()) == ["Error"]
    assert {200, 400} <= seen


# --- G1: the remote switch ------------------------------------------------

@pytest.fixture
def no_network(mocker):
    return [
        mocker.patch(f"src.jsonsrc.{name}", side_effect=AssertionError("network used"))
        for name in ("socket.getaddrinfo", "requests.get")
    ]


def test_remote_is_off_by_default(monkeypatch):
    monkeypatch.delenv("GEBCO_JSONSRC_ALLOW_REMOTE", raising=False)
    assert config._explicit_true_env("GEBCO_JSONSRC_ALLOW_REMOTE") is False


@pytest.mark.parametrize("url", [
    "http://example.com/a.json", "https://127.0.0.1/", "ftp://example.com/", "http://[::1", "not a url",
])
def test_remote_disabled_uses_no_network(api, no_network, monkeypatch, url):
    monkeypatch.setattr(config, "JSONSRC_ALLOW_REMOTE", False)
    response = api(jsonsrc=url)
    assert response.status_code == 400
    assert response.json() == {
        "Error": "remote jsonsrc is disabled (GEBCO_JSONSRC_ALLOW_REMOTE=false)"
    }
    for mocked in no_network:
        mocked.assert_not_called()


@pytest.mark.parametrize("payload", [
    POLYGON, line(*LINE), {"longitude": [121, 121.05], "latitude": [9, 9.01]},
])
def test_inline_ignores_the_remote_switch(global_grid, api, no_network, monkeypatch, payload):
    answers = []
    for allowed in (False, True):
        monkeypatch.setattr(config, "JSONSRC_ALLOW_REMOTE", allowed)
        answers.append(api(jsonsrc=payload))
    assert [a.status_code for a in answers] == [200, 200]
    assert answers[0].content == answers[1].content
    for mocked in no_network:
        mocked.assert_not_called()


@pytest.mark.parametrize("payload", [
    [1], {"longitude": [999], "latitude": [9]}, {"type": "Polygon", "coordinates": []},
])
def test_remote_structure_errors_use_the_fixed_body(api, mocker, monkeypatch, payload):
    """Describing what an internal host returned would reopen the oracle."""
    monkeypatch.setattr(config, "JSONSRC_ALLOW_REMOTE", True)
    mocker.patch("gebco_app.load_jsonsrc", return_value=payload)
    response = api(jsonsrc="http://example.org/a.json")
    assert response.status_code == 400
    assert response.json() == {"Error": "jsonsrc could not be retrieved"}
