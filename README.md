# FastAPI of GEBCO bathymetry

[![DOI](https://zenodo.org/badge/doi/10.5281/zenodo.7502986.svg)](https://doi.org/10.5281/zenodo.7502986)

#### Swagger API doc

<a href="https://api.odb.ntu.edu.tw/hub/swagger?node=odb_gebco_v1" target="_blank">GEBCO API manual/online try-out</a>

#### Usage

1. Records-output (in JSON) of z-profile (and distances) between longitude/latitude points with 15-arcsec resolutions

    e.g: https://api.odb.ntu.edu.tw/gebco?lon=120,120.1,120.1&lat=25.0,25.1,24.9&mode=row
    
2. Output only endpoints: &mode=row,point

3. **Polygon** mode by `jsonsrc` parameter (default down-sampling every 5 points, see `sample` parameter in manual) e.g

```
   https://api.odb.ntu.edu.tw/gebco?mode=zonly&jsonsrc={"type": "Polygon", "coordinates": [[[121, 22.5], [121, 23.5], [122, 23.5], [122, 22.5], [121, 22.5]]]}
```

   * Parmeter `mode=zonly` means pairwise distance evaluation/output is disabled, only evaluates z data. Multiple values separated by comma in `mode` is allowed.
   * Multiple features are allowed:

```
   https://api.odb.ntu.edu.tw/gebco?mode=zonly&jsonsrc={"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": { "type": "Polygon", "coordinates": [[[121, 22.5], [121, 23.5], [122, 23.5], [122, 22.5], [121, 22.5]]]}}]}
```

4. Input rules of `jsonsrc`

   * Inline JSON (`longitude`/`latitude` arrays) and inline GeoJSON are supported: `Point`, `MultiPoint`, `LineString`, `MultiLineString`, `Polygon`, `MultiPolygon`, `GeometryCollection`, `Feature`, `FeatureCollection`. Fetching a remote URL is **disabled by default**; send the content inline.
   * Longitude: `lon`/`lat` and the arrays use [-180, 180], or [0, 360] with `mode=lon360`. GeoJSON accepts both forms in any mode. Output is in [-180, 180], or [0, 360] with `mode=lon360`.
   * Lines and polygons may cross 0° or 180°. Each edge takes the **shorter way** around the globe, so `[[170, 0], [-170, 0]]` and `[[170, 0], [190, 0]]` are the same line, and a rectangle from -170 to 170 is 20° wide. For the other 340°, add intermediate vertices: -170, 0, 170.
   * An edge of **exactly 180°** has two equally long ways. Add an intermediate vertex to choose one. Without it:

     | Edge | Passes |
     |---|---|
     | ends on opposite sides of 0°, e.g. -90 to 90, or 90 to 270 | 180° |
     | 0 to 180, 180 to 0 | 90° E |
     | 0 to -180, -180 to 0, 180 to 360, 360 to 180 | 90° W |

     A polygon from -180 to 180, or from 0 to 360, is a global band.
   * ±180° are equally distant from the two adjacent grid-cell centres; the sign determines which boundary cell is selected (180: the last column, -180: the first).
   * Polygons may be concave and may have holes, given as further rings after the exterior; cells inside holes are not returned. A grid cell is returned when its centre is strictly inside the polygon. Unclosed rings are closed automatically. Self-intersecting rings, holes outside the polygon or overlapping each other, and rings around a pole without explicit edges along the pole are rejected.

```
   {"type": "Polygon", "coordinates": [[[179, 10], [-179, 10], [-179, 12], [179, 12], [179, 10]], [[179.5, 10.5], [-179.5, 10.5], [-179.5, 11.5], [179.5, 11.5], [179.5, 10.5]]]}
```

   * The parts of a `MultiPolygon`, and the features of a collection, are processed separately, in order. With `mode=lineid`, `lineid` numbers them from 0. Where parts overlap, a cell is returned once for each part.
   * `sample` (default 5) applies to polygons only: every 5th cell in each direction, counted from the south-west corner of the bounding box (separately on each side of 180°).
   * A position exactly on a grid-cell boundary (every 1/240°, including common coordinates such as multiples of 0.05°) is equally near to both cells, and the API returns one of them. Signed and 0–360 longitudes select the same one if they are written with at most 12 decimals.
   * `distance` is the geodesic distance (WGS84) from the previous row in kilometres, starting at 0 for each line; add them up for the distance along the line. `mode=zonly` omits it, and it is `null` for polygons.

5. Errors are returned as `{"Error": "message"}`

   | HTTP status | Meaning | What a client should do |
   |---|---|---|
   | 400 | Invalid input. The message names the member, e.g. `features[2].geometry.coordinates[0]` | Show the message and correct the request; do not retry it unchanged |
   | 413 | The polygon's bounding box or the line is too large | Reduce the area, or split it into several requests. The limit applies before sampling, so a larger `sample` does not help |

#### Demo polygon-mode data by plotly on <a href="https://api.odb.ntu.edu.tw/hub" target="_blank">Ocean APIverse</a>

<p align="center"><img src="https://github.com/cywhale/ODB/blob/master/img/gebco_terrain3D_202401.png" width=540 alt="Polygon-mode data by GEBCO API" /></p>

*Given the polygon in GeoJSON, the 15 arc-seconds gridded GEBCO data can be obtained to present the 3D terrain of this area.*


#### Attribution

* Data source

    GEBCO Bathymetric Compilation Group 2026(2026). The GEBCO_2026 Grid - a continuous terrain model for oceans and land at 15 arc-second intervals. NERC EDS British Oceanographic Data Centre NOC. doi:10.5285/4f68d5c7-45eb-f999-e063-7086abc036fa
    
    https://www.gebco.net/data-products-gridded-bathymetry-data/gebco2026-grid

#### Citation

* This API is compiled by [Ocean Data Bank](https://www.odb.ntu.edu.tw) (ODB), and can be cited as:

    Ocean Data Bank, National Science and Technology Council, Taiwan. https://doi.org/10.5281/zenodo.7512112. Accessed DAY/MONTH/YEAR from api.odb.ntu.edu.tw/gebco. v1.1.0.



    
