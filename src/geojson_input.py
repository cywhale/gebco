"""Structure and value checks for inline JSON / GeoJSON input (v0.5.8 G2).

Everything reaching the grid lookup from ``jsonsrc`` passes through here.
Malformed input raises ``InvalidInput`` with a stable message that names the
offending member, e.g. ``features[2].geometry.coordinates[0]``. Member values
other than numbers are never echoed.

Accepted beyond RFC 7946, because clients rely on it: unclosed polygon rings,
unsigned longitudes, and extra or missing ``properties``.
"""
from __future__ import annotations

import math
from typing import Any, NamedTuple

import numpy as np
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPoint,
    MultiPolygon,
    Point,
)
from shapely.geometry.base import BaseGeometry

from src.lonframe import continuous_polygon
from src.validation import InvalidInput

GEOMETRY_TYPES = frozenset(
    {
        "Point", "MultiPoint", "LineString", "MultiLineString",
        "Polygon", "MultiPolygon", "GeometryCollection",
    }
)
GEOJSON_TYPES = GEOMETRY_TYPES | {"Feature", "FeatureCollection"}
_MAX_COLLECTION_DEPTH = 16


class ParsedGeoJSON(NamedTuple):
    geometries: list[BaseGeometry]
    is_feature: bool  # Feature / FeatureCollection (enables connect_pt[s])


# --- values ---------------------------------------------------------------

def _finite(value: Any, where: str, *, allow_str: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str) if allow_str else (int, float)):
        raise InvalidInput(f"{where}: expected a number")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise InvalidInput(f"{where}: expected a finite number") from None
    if not math.isfinite(number):
        raise InvalidInput(f"{where}: expected a finite number")
    return number


def _array(value: Any, where: str) -> list:
    if not isinstance(value, (list, tuple)):
        raise InvalidInput(f"{where}: expected an array")
    if not value:
        raise InvalidInput(f"{where}: must not be empty")
    return value


def _position(value: Any, where: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) not in (2, 3):
        raise InvalidInput(f"{where}: expected [longitude, latitude]")
    lon, lat = (_finite(v, where) for v in value[:2])
    if len(value) == 3:
        _finite(value[2], where)  # altitude: validated, then ignored
    if not -360.0 <= lon <= 360.0:
        raise InvalidInput(f"{where}: longitude {lon:g} out of [-360, 360]")
    if not -90.0 <= lat <= 90.0:
        raise InvalidInput(f"{where}: latitude {lat:g} out of [-90, 90]")
    return lon, lat


def _positions(value: Any, where: str) -> np.ndarray:
    items = _array(value, where)
    return np.array([_position(v, f"{where}[{i}]") for i, v in enumerate(items)], dtype=float)


# --- geometries -----------------------------------------------------------

def _line_coords(value: Any, where: str) -> np.ndarray:
    xy = _positions(value, where)
    if len(xy) < 2:
        raise InvalidInput(f"{where}: a line needs at least 2 positions")
    return xy


def _polygon(value: Any, where: str) -> BaseGeometry:
    rings = [_positions(r, f"{where}[{i}]") for i, r in enumerate(_array(value, where))]
    return continuous_polygon(rings, where)


def parse_geometry(obj: Any, where: str = "geometry", depth: int = 0) -> BaseGeometry:
    """Validate one GeoJSON geometry.

    Lines and points keep the longitudes as written (``plan_line_cells`` needs
    them to choose a direction); polygons come back in a continuous frame.
    """
    if not isinstance(obj, dict):
        raise InvalidInput(f"{where}: expected a GeoJSON geometry object")
    kind = obj.get("type")
    if not isinstance(kind, str) or kind not in GEOMETRY_TYPES:
        raise InvalidInput(f"{where}: missing or unsupported geometry type")

    if kind == "GeometryCollection":
        if depth >= _MAX_COLLECTION_DEPTH:
            raise InvalidInput(f"{where}: GeometryCollection is nested too deeply")
        members = obj.get("geometries")
        if not isinstance(members, (list, tuple)):
            raise InvalidInput(f"{where}.geometries: expected an array")
        return GeometryCollection(
            [parse_geometry(g, f"{where}.geometries[{i}]", depth + 1) for i, g in enumerate(members)]
        )

    if "coordinates" not in obj:
        raise InvalidInput(f"{where}: missing coordinates")
    coords, at = obj["coordinates"], f"{where}.coordinates"
    if kind == "Point":
        return Point(_position(coords, at))
    if kind == "MultiPoint":
        return MultiPoint(_positions(coords, at))
    if kind == "LineString":
        return LineString(_line_coords(coords, at))
    if kind == "MultiLineString":
        return MultiLineString(
            [_line_coords(c, f"{at}[{i}]") for i, c in enumerate(_array(coords, at))]
        )
    if kind == "Polygon":
        return _polygon(coords, at)
    return MultiPolygon([_polygon(c, f"{at}[{i}]") for i, c in enumerate(_array(coords, at))])


def _feature(obj: Any, where: str) -> BaseGeometry:
    if not isinstance(obj, dict) or obj.get("type") != "Feature":
        raise InvalidInput(f"{where}: expected a GeoJSON Feature")
    if obj.get("geometry") is None:
        raise InvalidInput(f"{where}.geometry: missing or null geometry")
    return parse_geometry(obj["geometry"], f"{where}.geometry")


def parse_geojson(obj: Any) -> ParsedGeoJSON:
    """Validate a whole GeoJSON object before any data is read."""
    kind = obj.get("type") if isinstance(obj, dict) else None
    if kind == "Feature":
        return ParsedGeoJSON([_feature(obj, "feature")], True)
    if kind == "FeatureCollection":
        features = obj.get("features")
        if not isinstance(features, (list, tuple)):
            raise InvalidInput("features: expected an array")
        return ParsedGeoJSON([_feature(f, f"features[{i}]") for i, f in enumerate(features)], True)
    return ParsedGeoJSON([parse_geometry(obj)], False)


# --- {"longitude": [...], "latitude": [...]} ------------------------------

def is_geojson(obj: Any) -> bool:
    """Dispatch rule for ``jsonsrc``: GeoJSON, or longitude/latitude arrays.

    Raises ``InvalidInput`` if the payload is neither.
    """
    if isinstance(obj, dict):
        kind = obj.get("type")
        if isinstance(kind, str) and kind in GEOJSON_TYPES:
            return True
        if "longitude" in obj and "latitude" in obj:
            return False
    raise InvalidInput(
        "jsonsrc must be a GeoJSON object or an object with "
        '"longitude" and "latitude" arrays'
    )


def parse_lonlat_arrays(obj: dict) -> tuple[np.ndarray, np.ndarray]:
    """Read the two arrays. Range checks stay in ``validate_lonlat``.

    Numeric strings are accepted: numpy converted them before v0.5.8.
    """
    out = []
    for key in ("longitude", "latitude"):
        values = _array(obj[key], key)
        out.append(
            np.array(
                [_finite(v, f"{key}[{i}]", allow_str=True) for i, v in enumerate(values)],
                dtype=np.float64,
            )
        )
    return out[0], out[1]
