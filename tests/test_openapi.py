"""The published OpenAPI document (imported by Ocean APIverse) and R4."""
from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

import gebco_app
import src.config as config


@pytest.fixture(scope="module")
def spec():
    return TestClient(gebco_app.app).get("/gebco/openapi.json").json()


@pytest.fixture(scope="module")
def operation(spec):
    return spec["paths"]["/gebco"]["get"]


def test_public_identity_is_stable(spec, operation):
    assert list(spec["paths"]) == ["/gebco"] and list(spec["paths"]["/gebco"]) == ["get"]
    assert operation["operationId"] == "gebco_gebco_get"
    assert config.api_version == "1.1.0" == spec["info"]["version"]
    assert [p["name"] for p in operation["parameters"]] == ["lon", "lat", "mode", "sample", "jsonsrc"]
    assert not any(p["required"] for p in operation["parameters"])
    text = json.dumps(spec)
    assert "localhost" not in text and "127.0.0.1" not in text


def test_info_identifies_the_dataset_only(spec):
    text = spec["info"]["description"]
    for needed in ("GEBCO_2026", "15 arc-second", "bathymetry", "terrain", "doi:10.5285/4f68d5c7-45eb-f999-e063-7086abc036fa"):
        assert needed in text
    for elsewhere in ("GeoJSON", "sample", "lon360", "413", "0.5.", "cap"):
        assert elsewhere not in text


def test_parameters_stay_short(operation):
    texts = {p["name"]: p["description"] for p in operation["parameters"]}
    for name, text in texts.items():
        assert len(text) < (280 if name == "mode" else 130), name
        assert not re.search(r"\b4\d\d\b|\"coordinates\"|180", text), name
    for token in ("point", "row", "zonly", "truncate", "lon360", "lineid"):
        assert f"`{token}`" in texts["mode"]


def test_operation_explains_the_conventions(operation):
    assert len(operation["summary"]) < 80
    text = operation["description"].lower()
    for topic in ("shorter way", "intermediate vertices", "holes", "self-intersecting", "disabled by default",
                  "lon360", "multipolygon", "kilometres", "polygons only", "featurecollection"):
        assert topic in text


def test_responses_match_the_service(global_grid, api, monkeypatch, operation):
    monkeypatch.setattr(config, "MAX_POLYGON_CELLS", 100)
    polygon = {"type": "Polygon", "coordinates": [[[121, 9], [121.1, 9], [121.1, 9.1]]]}
    actual = {
        200: api(lon="122.36,122.47", lat="25.02,24.82", mode="point"),
        400: api(jsonsrc={"type": "Polygon", "coordinates": [[[1, 1], [2, 2]]]}),
        413: api(jsonsrc=polygon),
        422: api(lon="1", lat="2", sample="x"),
    }
    assert set(operation["responses"]) == {str(code) for code in actual}
    for code, response in actual.items():
        assert response.status_code == code
        content = operation["responses"][str(code)]["content"]["application/json"]
        if code != 422:
            assert set(content["example"]) == set(response.json())
    assert actual[400].json() == operation["responses"]["400"]["content"]["application/json"]["example"]
    assert "HTTPValidationError" in json.dumps(operation["responses"]["422"])


def test_servers_come_from_the_environment(monkeypatch):
    monkeypatch.setattr(gebco_app.app, "openapi_schema", None)
    monkeypatch.setattr(config, "api_servers", ["https://example.org"])
    assert gebco_app.generate_custom_openapi()["servers"] == [{"url": "https://example.org"}]
    monkeypatch.setattr(gebco_app.app, "openapi_schema", None)
    monkeypatch.setattr(config, "api_servers", [])
    assert "servers" not in gebco_app.generate_custom_openapi()


@pytest.mark.parametrize("sample", [1, 5, 1000])
def test_r4_413_does_not_suggest_sample(global_grid, api, monkeypatch, sample):
    monkeypatch.setattr(config, "MAX_POLYGON_CELLS", 100)
    monkeypatch.setattr(config, "MAX_BBOX_CELLS_LINE", 100)
    polygon = {"type": "Polygon", "coordinates": [[[121, 9], [121.1, 9], [121.1, 9.1]]]}
    bodies = [api(jsonsrc=polygon, sample=sample), api(lon="121,122", lat="9,10", sample=sample)]
    assert [b.status_code for b in bodies] == [413, 413]
    assert [b.json()["kind"] for b in bodies] == ["polygon_cells", "bbox_cells"]
    for body in bodies:
        text = body.json()["Error"]
        assert "sample" not in text and "cap 100;" in text
        assert text.endswith("reduce the requested area or split it into smaller requests.")
    assert bodies[0].json()["Error"].startswith("polygon polygon_cells too large: 6")
