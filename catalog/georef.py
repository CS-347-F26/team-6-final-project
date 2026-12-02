"""Georeferencing: turn control points into a real-world position for a map image.

Every way of aligning a map (clicking points by hand now; importing a GeoTIFF or a
published georeference later) ends by saving ControlPoint rows and calling
apply_georeference(). That way there is only one piece of math to trust and test.
"""

import math

# Roughly how many meters one degree of latitude covers (close enough for error reports)
METERS_PER_DEGREE = 111_320


# === FIT ===
# Finds the best affine transform (shift + scale + rotation + skew) that takes
# image pixels (x, y) to (lat, lng), using least squares over all the points.
# points: a list of (x, y, lat, lng) tuples. Needs 3+ points that are not in a line.
# Returns a function to_latlng(x, y) -> (lat, lng).
# ponytail: an affine fit in lat/lng degrees is accurate at city scale; a large
# sheet (a whole state) would need a projected or polynomial fit instead.
def fit_affine(points):
    if len(points) < 3:
        raise ValueError("At least 3 control points are needed.")

    # Center the pixel coordinates so the math stays numerically stable
    n = len(points)
    mean_x = sum(p[0] for p in points) / n
    mean_y = sum(p[1] for p in points) / n
    mean_lat = sum(p[2] for p in points) / n
    mean_lng = sum(p[3] for p in points) / n
    dx = [p[0] - mean_x for p in points]
    dy = [p[1] - mean_y for p in points]

    # Spread of the points on the image; det near zero means they sit in a line
    sxx = sum(a * a for a in dx)
    syy = sum(b * b for b in dy)
    sxy = sum(a * b for a, b in zip(dx, dy))
    det = sxx * syy - sxy * sxy
    if det <= 1e-9 * (sxx + syy) ** 2:
        raise ValueError(
            "Control points are in a straight line; spread them across the map."
        )

    # Solve the 2x2 least-squares system for one output (lat or lng):
    # value = cx * x + cy * y + offset
    def solve(values, mean_value):
        dv = [v - mean_value for v in values]
        sxv = sum(a * v for a, v in zip(dx, dv))
        syv = sum(b * v for b, v in zip(dy, dv))
        cx = (syy * sxv - sxy * syv) / det
        cy = (sxx * syv - sxy * sxv) / det
        offset = mean_value - cx * mean_x - cy * mean_y
        return cx, cy, offset

    lat_cx, lat_cy, lat_0 = solve([p[2] for p in points], mean_lat)
    lng_cx, lng_cy, lng_0 = solve([p[3] for p in points], mean_lng)

    # The fitted transform: pixel in, [lat, lng] out
    def to_latlng(x, y):
        return (lat_cx * x + lat_cy * y + lat_0, lng_cx * x + lng_cy * y + lng_0)

    return to_latlng


# === FIT (2+ points) ===
# Finds the best Helmert transform (shift + rotation + uniform scale, no skew) from
# image pixels to (lat, lng). Unlike the affine fit this works with just 2 points,
# which is what most mapsnap Sanborn sheets come with.
# The fit happens in meters around the points' center, because a degree of
# longitude is shorter than a degree of latitude (a "uniform scale" in raw degrees
# would squash the map). Image y counts down while north counts up, so y is
# flipped first; otherwise the only transform that fits would be a mirror image.
def fit_helmert(points):
    if len(points) < 2:
        raise ValueError("At least 2 control points are needed.")

    n = len(points)
    lat0 = sum(p[2] for p in points) / n
    lng0 = sum(p[3] for p in points) / n
    m_per_lng = METERS_PER_DEGREE * math.cos(math.radians(lat0))

    # Image coords (u right, v up) and world coords (east, north meters), centered
    us = [p[0] for p in points]
    vs = [-p[1] for p in points]
    mean_u, mean_v = sum(us) / n, sum(vs) / n
    du = [u - mean_u for u in us]
    dv = [v - mean_v for v in vs]
    de = [(p[3] - lng0) * m_per_lng for p in points]
    dn = [(p[2] - lat0) * METERS_PER_DEGREE for p in points]

    spread = sum(a * a + b * b for a, b in zip(du, dv))
    if spread <= 1e-9:
        raise ValueError("Control points are on top of each other; spread them out.")

    # east = a*u - b*v, north = b*u + a*v (a, b hold the scale and rotation)
    a = sum(u * e + v * nn for u, v, e, nn in zip(du, dv, de, dn)) / spread
    b = sum(u * nn - v * e for u, v, e, nn in zip(du, dv, de, dn)) / spread

    def to_latlng(x, y):
        u, v = x - mean_u, -y - mean_v
        east, north = a * u - b * v, b * u + a * v
        return (lat0 + north / METERS_PER_DEGREE, lng0 + east / m_per_lng)

    return to_latlng


# === ERROR ===
# Root-mean-square distance (meters) between each clicked real-world spot and
# where the fitted transform puts its pixel. Tells staff how good the alignment is.
def rms_error_meters(points, to_latlng):
    total = 0.0
    for x, y, lat, lng in points:
        fit_lat, fit_lng = to_latlng(x, y)
        # Longitude degrees shrink toward the poles, so scale by cos(latitude)
        north_m = (fit_lat - lat) * METERS_PER_DEGREE
        east_m = (fit_lng - lng) * METERS_PER_DEGREE * math.cos(math.radians(lat))
        total += north_m**2 + east_m**2
    return math.sqrt(total / len(points))


# === APPLY ===
# Fits a map from its saved control points and stores the result on the map:
# the three overlay corners, the N/S/E/W box used by search, and the error.
# Exactly 2 points get the Helmert fit; 3 or more get the affine fit (which can
# also skew, so it matches scans that were stretched unevenly).
# Raises ValueError if the points can't be fitted.
def apply_georeference(hmap):
    points = list(hmap.control_points.values_list("x", "y", "lat", "lng"))
    if len(points) == 2:
        to_latlng, exact_fit = fit_helmert(points), 2
    else:
        to_latlng, exact_fit = fit_affine(points), 3

    # Image size in pixels (Pillow reads it from the file)
    width, height = hmap.image.width, hmap.image.height

    # Where each corner of the image lands on the real map
    top_left = to_latlng(0, 0)
    top_right = to_latlng(width, 0)
    bottom_left = to_latlng(0, height)
    bottom_right = to_latlng(width, height)
    hmap.corners = {
        "topleft": list(top_left),
        "topright": list(top_right),
        "bottomleft": list(bottom_left),
    }

    # A rotated image's bounding box comes from all four corners
    all_corners = [top_left, top_right, bottom_left, bottom_right]
    hmap.north = max(c[0] for c in all_corners)
    hmap.south = min(c[0] for c in all_corners)
    hmap.east = max(c[1] for c in all_corners)
    hmap.west = min(c[1] for c in all_corners)

    # The minimum number of points always fits exactly (error 0 no matter how
    # sloppy), so accuracy can only be measured past it; None means "unknown"
    hmap.rms_error = (
        rms_error_meters(points, to_latlng) if len(points) > exact_fit else None
    )
    hmap.is_georeferenced = True
    hmap.save()
    return hmap
