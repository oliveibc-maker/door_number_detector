"""Planar geometry for placing Street View readings in the world.

All functions work in a local east/north frame in metres around one origin, which is
accurate to centimetres over the few hundred metres a street search covers. Bearings
are compass degrees (0 = north, 90 = east), as the Street View API uses them.
"""

import math
from dataclasses import dataclass

METRES_PER_DEGREE_LATITUDE = 111_320.0
# A ray closer than this to the facade direction meets the facade line far away and
# at a shallow angle, where a one-degree error moves the point by metres.
MIN_FACADE_ANGLE_DEGREES = 15.0
# Two rays crossing at less than this angle give an unreliable intersection.
MIN_TRIANGULATION_ANGLE_DEGREES = 10.0

Point = tuple[float, float]


@dataclass(frozen=True)
class LocalFrame:
    """East/north metres around an origin latitude and longitude."""

    latitude: float
    longitude: float

    def to_xy(self, latitude: float, longitude: float) -> Point:
        scale = max(abs(math.cos(math.radians(self.latitude))), 1e-6)
        return (
            (longitude - self.longitude) * METRES_PER_DEGREE_LATITUDE * scale,
            (latitude - self.latitude) * METRES_PER_DEGREE_LATITUDE,
        )

    def to_latitude_longitude(self, point: Point) -> tuple[float, float]:
        scale = max(abs(math.cos(math.radians(self.latitude))), 1e-6)
        return (
            self.latitude + point[1] / METRES_PER_DEGREE_LATITUDE,
            self.longitude + point[0] / (METRES_PER_DEGREE_LATITUDE * scale),
        )


def unit_vector(bearing_degrees: float) -> Point:
    angle = math.radians(bearing_degrees)
    return (math.sin(angle), math.cos(angle))


def bearing_of(vector: Point) -> float:
    return math.degrees(math.atan2(vector[0], vector[1])) % 360


def angle_difference(first: float, second: float) -> float:
    """Smallest absolute difference between two bearings, in [0, 180]."""
    return abs((first - second + 180) % 360 - 180)


def bearing_from_pixel(heading: float, fov: float, cx: float) -> float:
    """Compass bearing of the pixel column `cx` (0 left, 1 right) in a rectilinear view."""
    if not 0 <= cx <= 1:
        raise ValueError("cx must be in [0, 1]")
    if not 0 < fov < 180:
        raise ValueError("fov must be in (0, 180)")
    offset = math.degrees(math.atan((2 * cx - 1) * math.tan(math.radians(fov / 2))))
    return (heading + offset) % 360


def elevation_from_pixel(pitch: float, fov: float, cy: float) -> float:
    """Elevation angle of the pixel row `cy` (0 top, 1 bottom); positive is up."""
    if not 0 <= cy <= 1:
        raise ValueError("cy must be in [0, 1]")
    if not 0 < fov < 180:
        raise ValueError("fov must be in (0, 180)")
    return pitch + math.degrees(math.atan((1 - 2 * cy) * math.tan(math.radians(fov / 2))))


def ray_line_intersection(
    origin: Point,
    bearing: float,
    line_point: Point,
    line_bearing: float,
    *,
    min_angle_degrees: float = MIN_FACADE_ANGLE_DEGREES,
) -> Point | None:
    """Where the ray from `origin` along `bearing` meets the line through `line_point`.

    Returns None when the ray runs within `min_angle_degrees` of the line, or when the
    line lies behind the camera.
    """
    angle = angle_difference(bearing, line_bearing)
    if min(angle, 180 - angle) < min_angle_degrees:
        return None
    direction = unit_vector(bearing)
    line_direction = unit_vector(line_bearing)
    # Solve origin + t * direction = line_point + s * line_direction.
    determinant = direction[0] * (-line_direction[1]) - direction[1] * (-line_direction[0])
    if abs(determinant) < 1e-9:
        return None
    dx = line_point[0] - origin[0]
    dy = line_point[1] - origin[1]
    t = (dx * (-line_direction[1]) - dy * (-line_direction[0])) / determinant
    if t <= 0:
        return None
    return (origin[0] + t * direction[0], origin[1] + t * direction[1])


def intersect_rays(
    rays: list[tuple[Point, float]],
    *,
    min_angle_degrees: float = MIN_TRIANGULATION_ANGLE_DEGREES,
) -> Point | None:
    """Least-squares point nearest to two or more rays; None when they are near-parallel
    or the point lies behind any camera."""
    if len(rays) < 2:
        return None
    bearings = [bearing for _, bearing in rays]
    widest = max(
        min(angle_difference(a, b), 180 - angle_difference(a, b))
        for index, a in enumerate(bearings)
        for b in bearings[index + 1 :]
    )
    if widest < min_angle_degrees:
        return None
    # Minimise the sum of squared perpendicular distances to each ray's line.
    sum_xx = sum_xy = sum_yy = sum_bx = sum_by = 0.0
    for (ox, oy), bearing in rays:
        dx, dy = unit_vector(bearing)
        # Projection onto the normal of the ray: (I - d d^T).
        axx, axy, ayy = 1 - dx * dx, -dx * dy, 1 - dy * dy
        sum_xx += axx
        sum_xy += axy
        sum_yy += ayy
        sum_bx += axx * ox + axy * oy
        sum_by += axy * ox + ayy * oy
    determinant = sum_xx * sum_yy - sum_xy * sum_xy
    if abs(determinant) < 1e-9:
        return None
    x = (sum_bx * sum_yy - sum_by * sum_xy) / determinant
    y = (sum_xx * sum_by - sum_xy * sum_bx) / determinant
    for (ox, oy), bearing in rays:
        dx, dy = unit_vector(bearing)
        if (x - ox) * dx + (y - oy) * dy <= 0:
            return None
    return (x, y)


def along_axis(point: Point, axis_point: Point, axis_bearing: float) -> float:
    """Signed distance of `point` along the axis direction, measured from `axis_point`."""
    dx, dy = unit_vector(axis_bearing)
    return (point[0] - axis_point[0]) * dx + (point[1] - axis_point[1]) * dy


def across_axis(point: Point, axis_point: Point, axis_bearing: float) -> float:
    """Signed perpendicular distance from the axis; positive to the right of the bearing."""
    dx, dy = unit_vector(axis_bearing)
    return (point[0] - axis_point[0]) * dy - (point[1] - axis_point[1]) * dx


def distance(first: Point, second: Point) -> float:
    return math.hypot(first[0] - second[0], first[1] - second[1])
