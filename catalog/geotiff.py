"""Read where a GeoTIFF sits on Earth, straight from the tags inside the file.

A GeoTIFF is a scanned map that already carries its own georeference (USGS
historical topo maps are sold this way). If we can read it, the map can be placed
automatically with no clicking. Supported:
- plain latitude/longitude files
- UTM zones on WGS84, NAD83, or NAD27 (EPSG 326xx, 269xx, 267xx)
- custom Polyconic (what USGS used for its historical quads) or Transverse Mercator
- Web Mercator (EPSG 3857)
Anything else returns None and the map falls back to the manual tool.

ponytail: NAD27 and NAD83 coordinates are used as if they were WGS84. The datum
shift in Virginia is tens of meters, below the accuracy of the old surveys themselves.
"""

import math

from PIL import Image

# TIFF tags that hold the georeference
MODEL_PIXEL_SCALE = 33550
MODEL_TIEPOINT = 33922
MODEL_TRANSFORMATION = 34264
GEO_KEY_DIRECTORY = 34735
GEO_DOUBLE_PARAMS = 34736
GEO_ASCII_PARAMS = 34737

# Geo keys we understand (numbers from the GeoTIFF spec)
MODEL_TYPE = 1024  # 1 = projected, 2 = latitude/longitude
RASTER_TYPE = 1025  # 1 = tie points name pixel corners, 2 = pixel centers
GEOGRAPHIC_TYPE = 2048
ELLIPSOID = 2056
SEMI_MAJOR_AXIS = 2057
SEMI_MINOR_AXIS = 2058
INV_FLATTENING = 2059
PROJECTED_CS_TYPE = 3072
PROJ_COORD_TRANS = 3075  # 1 = Transverse Mercator, 22 = Polyconic
PROJ_LINEAR_UNITS = 3076
NAT_ORIGIN_LONG = (3080, 3088)  # (natural origin, center) either may be used
NAT_ORIGIN_LAT = (3081, 3089)
FALSE_EASTING = (3082, 3090)
FALSE_NORTHING = (3083, 3091)
SCALE_AT_NAT_ORIGIN = (3092, 3093)
USER_DEFINED = 32767

# Earth shapes as (semi-major axis in meters, inverse flattening)
WGS84 = (6378137.0, 298.257223563)
GRS80 = (6378137.0, 298.257222101)
CLARKE_1866 = (6378206.4, 294.9786982)
ELLIPSOIDS_BY_CODE = {7030: WGS84, 7019: GRS80, 7008: CLARKE_1866}
# Which earth shape each latitude/longitude system uses
DATUM_ELLIPSOID = {4326: WGS84, 4269: GRS80, 4267: CLARKE_1866}

# Meters per unit for the linear units codes
UNITS = {9001: 1.0, 9002: 0.3048, 9003: 1200 / 3937}


# === READING THE TAGS ===
# Returns {key: value} for every geo key. A value is a number, a tuple of
# numbers, or text, depending on where the spec says it is stored.
def _geo_keys(tags):
    directory = tags.get(GEO_KEY_DIRECTORY)
    if not directory or len(directory) < 4:
        return {}
    doubles = tuple(tags.get(GEO_DOUBLE_PARAMS) or ())
    text = tags.get(GEO_ASCII_PARAMS) or ""
    keys = {}
    count = directory[3]
    for i in range(count):
        key, location, n, value = directory[4 + 4 * i : 8 + 4 * i]
        if location == 0:
            keys[key] = value
        elif location == GEO_DOUBLE_PARAMS:
            keys[key] = doubles[value] if n == 1 else doubles[value : value + n]
        elif location == GEO_ASCII_PARAMS:
            keys[key] = text[value : value + n]
    return keys


# The first of several equivalent keys that the file actually has
def _first(keys, options, default=None):
    for key in options:
        if key in keys:
            return keys[key]
    return default


# Builds pixel (x, y) -> projected (X, Y) from the tiepoint + pixel size or the
# full transformation matrix. Returns None if the file has neither.
def _pixel_to_model(tags, keys):
    # Tie points named for pixel centers are half a pixel off from our corner-based pixels
    shift = 0.5 if keys.get(RASTER_TYPE) == 2 else 0.0

    matrix = tags.get(MODEL_TRANSFORMATION)
    if matrix and len(matrix) >= 8:
        m = matrix

        def via_matrix(x, y):
            i, j = x - shift, y - shift
            return (m[0] * i + m[1] * j + m[3], m[4] * i + m[5] * j + m[7])

        return via_matrix

    scale, tie = tags.get(MODEL_PIXEL_SCALE), tags.get(MODEL_TIEPOINT)
    if scale and tie and len(scale) >= 2 and len(tie) >= 6:
        sx, sy = scale[0], scale[1]
        i0, j0, x0, y0 = tie[0], tie[1], tie[3], tie[4]

        def via_tiepoint(x, y):
            return (x0 + (x - shift - i0) * sx, y0 - (y - shift - j0) * sy)

        return via_tiepoint
    return None


# === PROJECTIONS ===
# Inverse Transverse Mercator (Snyder, "Map Projections: A Working Manual", 1987,
# eqs. 8-18 to 8-25): projected meters -> (lat, lng) in degrees. Accurate to well
# under a meter within a few degrees of the central meridian.
def _inverse_transverse_mercator(x, y, *, lat0, lng0, k0, false_e, false_n, ellipsoid):
    a, inv_f = ellipsoid
    f = 1 / inv_f
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)

    def meridian_distance(phi):
        return a * (
            (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256) * phi
            - (3 * e2 / 8 + 3 * e2**2 / 32 + 45 * e2**3 / 1024) * math.sin(2 * phi)
            + (15 * e2**2 / 256 + 45 * e2**3 / 1024) * math.sin(4 * phi)
            - (35 * e2**3 / 3072) * math.sin(6 * phi)
        )

    m = meridian_distance(math.radians(lat0)) + (y - false_n) / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
        + (1097 * e1**4 / 512) * math.sin(8 * mu)
    )

    sin1, cos1, tan1 = math.sin(phi1), math.cos(phi1), math.tan(phi1)
    c1 = ep2 * cos1**2
    t1 = tan1**2
    n1 = a / math.sqrt(1 - e2 * sin1**2)
    r1 = a * (1 - e2) / (1 - e2 * sin1**2) ** 1.5
    d = (x - false_e) / (n1 * k0)

    lat = phi1 - (n1 * tan1 / r1) * (
        d**2 / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ep2 - 3 * c1**2) * d**6 / 720
    )
    lng = (
        d
        - (1 + 2 * t1 + c1) * d**3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ep2 + 24 * t1**2) * d**5 / 120
    ) / cos1
    return math.degrees(lat), lng0 + math.degrees(lng)


# Meridian distance from the equator (meters) and its derivative / a, for the
# ellipsoid with squared eccentricity e2 (Snyder eq. 3-21)
def _meridian(phi, a, e2):
    c0 = 1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256
    c2 = 3 * e2 / 8 + 3 * e2**2 / 32 + 45 * e2**3 / 1024
    c4 = 15 * e2**2 / 256 + 45 * e2**3 / 1024
    c6 = 35 * e2**3 / 3072
    m = a * (
        c0 * phi
        - c2 * math.sin(2 * phi)
        + c4 * math.sin(4 * phi)
        - c6 * math.sin(6 * phi)
    )
    dm = (
        c0
        - 2 * c2 * math.cos(2 * phi)
        + 4 * c4 * math.cos(4 * phi)
        - 6 * c6 * math.cos(6 * phi)
    )
    return m, dm


# Forward Polyconic (Snyder eqs. 18-2, 18-3): (lat, lng) -> projected meters.
# Only used by the tests, to check the inverse below.
def _polyconic(lat, lng, *, lat0, lng0, false_e, false_n, ellipsoid):
    a, inv_f = ellipsoid
    f = 1 / inv_f
    e2 = f * (2 - f)
    phi, lam = math.radians(lat), math.radians(lng - lng0)
    m0, _ = _meridian(math.radians(lat0), a, e2)
    m, _ = _meridian(phi, a, e2)
    if abs(phi) < 1e-12:
        return false_e + a * lam, false_n - m0
    n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    e = lam * math.sin(phi)
    x = n / math.tan(phi) * math.sin(e)
    y = m - m0 + n / math.tan(phi) * (1 - math.cos(e))
    return false_e + x, false_n + y


# Inverse Polyconic (Snyder eqs. 18-17 to 18-21, solved by Newton's method):
# projected meters -> (lat, lng). USGS drew its old quadrangles in this projection.
def _inverse_polyconic(x, y, *, lat0, lng0, false_e, false_n, ellipsoid):
    a, inv_f = ellipsoid
    f = 1 / inv_f
    e2 = f * (2 - f)
    x, y = x - false_e, y - false_n
    m0, _ = _meridian(math.radians(lat0), a, e2)

    big_a = (m0 + y) / a
    if abs(big_a) < 1e-12:
        return 0.0, lng0 + math.degrees(x / a)
    big_b = x**2 / a**2 + big_a**2

    phi = big_a
    for _ in range(20):
        sin2 = math.sin(2 * phi)
        c = math.sqrt(1 - e2 * math.sin(phi) ** 2) * math.tan(phi)
        mn, dmn = _meridian(phi, a, e2)
        mn /= a
        step = (big_a * (c * mn + 1) - mn - 0.5 * (mn**2 + big_b) * c) / (
            e2 * sin2 * (mn**2 + big_b - 2 * big_a * mn) / (4 * c)
            + (big_a - mn) * (c * dmn - 2 / sin2)
            - dmn
        )
        phi -= step
        if abs(step) < 1e-12:
            break

    c = math.sqrt(1 - e2 * math.sin(phi) ** 2) * math.tan(phi)
    lam = math.asin(max(-1.0, min(1.0, x * c / a))) / math.sin(phi)
    return math.degrees(phi), lng0 + math.degrees(lam)


# Web Mercator meters -> (lat, lng)
def _inverse_web_mercator(x, y):
    r = 6378137.0
    return math.degrees(math.atan(math.sinh(y / r))), math.degrees(x / r)


# Works out the earth shape a user-defined projection uses
def _ellipsoid(keys):
    if SEMI_MAJOR_AXIS in keys:
        a = keys[SEMI_MAJOR_AXIS]
        if keys.get(INV_FLATTENING):
            return (a, keys[INV_FLATTENING])
        if SEMI_MINOR_AXIS in keys:
            return (a, a / (a - keys[SEMI_MINOR_AXIS]))
    if keys.get(ELLIPSOID) in ELLIPSOIDS_BY_CODE:
        return ELLIPSOIDS_BY_CODE[keys[ELLIPSOID]]
    return DATUM_ELLIPSOID.get(keys.get(GEOGRAPHIC_TYPE), WGS84)


# Returns a function (X, Y) -> (lat, lng) for the file's coordinate system, or
# None if it's one we don't handle
def _model_to_latlng(keys):
    model_type = keys.get(MODEL_TYPE)

    # Already latitude/longitude: X is longitude, Y is latitude
    if model_type == 2:
        return lambda x, y: (y, x)
    if model_type != 1:
        return None

    code = keys.get(PROJECTED_CS_TYPE)
    if code in (3857, 3785, 900913):
        return _inverse_web_mercator

    # UTM: one EPSG code per zone, by datum
    utm = {32600: WGS84, 26900: GRS80, 26700: CLARKE_1866}
    for base, ellipsoid in utm.items():
        if isinstance(code, int) and base + 1 <= code <= base + 60:
            zone = code - base
            settings = {
                "lat0": 0.0,
                "lng0": -183.0 + 6 * zone,
                "k0": 0.9996,
                "false_e": 500000.0,
                "false_n": 0.0,
                "ellipsoid": ellipsoid,
            }
            return lambda x, y: _inverse_transverse_mercator(x, y, **settings)

    # User-defined Transverse Mercator or Polyconic (USGS historical quads)
    method = keys.get(PROJ_COORD_TRANS)
    if code != USER_DEFINED or method not in (1, 22):
        return None
    unit = UNITS.get(keys.get(PROJ_LINEAR_UNITS, 9001))
    if unit is None:
        return None
    settings = {
        "lat0": _first(keys, NAT_ORIGIN_LAT, 0.0),
        "lng0": _first(keys, NAT_ORIGIN_LONG, 0.0),
        "false_e": _first(keys, FALSE_EASTING, 0.0) * unit,
        "false_n": _first(keys, FALSE_NORTHING, 0.0) * unit,
        "ellipsoid": _ellipsoid(keys),
    }
    if method == 22:
        return lambda x, y: _inverse_polyconic(x * unit, y * unit, **settings)
    k0 = _first(keys, SCALE_AT_NAT_ORIGIN, 1.0)
    return lambda x, y: _inverse_transverse_mercator(
        x * unit, y * unit, k0=k0, **settings
    )


# === PUBLIC ===
# Reads an open Pillow image. Returns control points [(x, y, lat, lng)] for the
# image's four corners, or None if it isn't a GeoTIFF we can read.
def corner_points(image):
    tags = getattr(image, "tag_v2", None)
    if tags is None:
        return None
    keys = _geo_keys(tags)
    to_model = _pixel_to_model(tags, keys)
    to_latlng = _model_to_latlng(keys)
    if to_model is None or to_latlng is None:
        return None

    width, height = image.size
    points = []
    for x, y in [(0, 0), (width, 0), (0, height), (width, height)]:
        lat, lng = to_latlng(*to_model(x, y))
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return None
        points.append((x, y, lat, lng))
    return points


# Opens a file and reads its corner points (None if it has no usable georeference)
def corner_points_from_file(path_or_file):
    with Image.open(path_or_file) as image:
        return corner_points(image)
