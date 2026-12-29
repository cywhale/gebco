"""Texts of the published OpenAPI document (documentation only).

The document is imported into Ocean APIverse, whose search covers titles and
descriptions. Keep each layer to its own job:

* info: what the dataset is, its resolution and attribution;
* operation summary: one short line;
* operation description: the conventions a caller needs;
* parameters: purpose, format, default. No rules, errors or long examples;
* responses: status codes and error bodies.

Full rules are in README.md.
"""
import src.config as config

API_DESCRIPTION = (
    "Open API for global ocean bathymetry and land terrain from the "
    f"{config.api_dataset_label}, at 15 arc-second resolution.\n\n"
    f"* Data source: {config.api_dataset_attribution}\n"
)

SUMMARY = f"Bathymetry profiles and terrain queries ({config.api_dataset_label})"

DESCRIPTION = """\
Elevation `z` in metres (negative below sea level) from the grid cells at, along or inside the given geometry.

### Query types

* **Points**: `lon` and `lat` with `mode=point`, or one position.
* **Lines**: two or more positions. Follows each segment and returns one grid cell per column, or per row if the segment is steeper than 45°.
* **Polygons**: GeoJSON in `jsonsrc`. Returns the grid cells whose centre is inside.

Give positions either as `lon` and `lat`, or as inline JSON in `jsonsrc`. Retrieval of remote URLs is disabled by default.

### Coordinate conventions

* `lon`/`lat` and coordinate arrays use longitudes from -180 to 180, or from 0 to 360 with `mode=lon360`. GeoJSON accepts both.
* Every edge takes the shorter way around the globe, across 0° or 180° if needed. For an edge of 180° or more, add intermediate vertices to fix the direction.

### GeoJSON and polygons

* Geometries, `Feature` and `FeatureCollection` are supported.
* Polygons may be concave and may have holes. Self-intersecting rings and holes outside the polygon are rejected.
* Each part of a `MultiPolygon` and each feature is processed separately; overlapping parts may return the same cell more than once.

### Sampling and output

* `sample` applies to polygons only. Points and lines are never down-sampled.
* `distance` is the geodesic distance (WGS84) from the previous row, in kilometres; the first row is 0. It is not calculated for polygons, or with `mode=zonly`.

### Examples

* Line: `/gebco?lon=122.36,122.47&lat=25.02,24.82`
* Polygon: `/gebco?mode=zonly&jsonsrc={"type":"Polygon","coordinates":[[[121,22.5],[122,22.5],[122,23.5],[121,23.5],[121,22.5]]]}`
"""

PARAMETERS = {
    "lon": "Longitude or comma-separated longitudes.",
    "lat": "Latitude or comma-separated latitudes, as many as `lon`.",
    "mode": (
        "Comma-separated options: `point` (given positions only), `row` (one object per row), "
        "`zonly` (no distance), `truncate` (coordinates to 5 decimals), `lon360` (longitudes 0-360), "
        "`lineid` (number each line or polygon)."
    ),
    "sample": "Polygon sampling stride in grid cells. Default: 5.",
    "jsonsrc": (
        "Inline JSON with `longitude` and `latitude` arrays, or a GeoJSON geometry, "
        "Feature or FeatureCollection."
    ),
}


def _error(description, example, **extra):
    schema = {
        "type": "object",
        "required": ["Error", *extra],
        "properties": {"Error": {"type": "string"}, **extra},
    }
    return {
        "description": description,
        "content": {"application/json": {"schema": schema, "example": example}},
    }


_FIELDS = {
    "longitude": "Degrees.",
    "latitude": "Degrees.",
    "z": "Elevation in metres, negative below sea level.",
    "distance": "Kilometres from the previous row. Absent with `zonly`; null for polygons.",
    "lineid": "Number of the line or polygon. Present for GeoJSON lines, or with `lineid`.",
}


def _field(name, description):
    kinds = {"distance": ["number", "null"], "lineid": "integer"}
    return {"type": kinds.get(name, "number"), "description": description}


RESPONSES = {
    200: {
        "description": "One array per field, or an array of rows with `mode=row`.",
        "content": {
            "application/json": {
                "schema": {
                    "anyOf": [
                        {
                            "type": "object",
                            "required": ["longitude", "latitude", "z"],
                            "properties": {
                                k: {"type": "array", "items": _field(k, v)}
                                for k, v in _FIELDS.items()
                            },
                        },
                        {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["longitude", "latitude", "z"],
                                "properties": {k: _field(k, v) for k, v in _FIELDS.items()},
                            },
                        },
                    ]
                },
                "example": {
                    "longitude": [122.36, 122.47],
                    "latitude": [25.02, 24.82],
                    "z": [-1173, -1276],
                    "distance": [0.0, 24.784757046762994],
                },
            }
        },
    },
    400: _error(
        "Invalid input or unsupported geometry. Correct the request before sending it again.",
        {"Error": "geometry.coordinates[0]: a polygon ring needs at least 3 distinct positions"},
    ),
    413: _error(
        "The request exceeds a configured processing limit. Reduce the area or split the "
        "request; a larger `sample` does not help.",
        {
            "Error": "polygon polygon_cells too large: 57,050,463 > cap 50,000,000; "
            "reduce the requested area or split it into smaller requests.",
            "kind": "polygon_cells",
        },
        kind={"type": "string", "description": "The limit that was exceeded."},
    ),
}
