"""Planar geometry for placing Street View readings in the world.

All functions work in a local east/north frame in metres around one origin, which is
accurate to centimetres over the few hundred metres a street search covers. Bearings
are compass degrees (0 = north, 90 = east), as the Street View API uses them.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

METRES_PER_DEGREE_LATITUDE = 111_320.0
# A ray closer than this to the facade direction meets the facade line far away and
# at a shallow angle, where a one-degree error moves the point by metres.
MIN_FACADE_ANGLE_DEGREES = 15.0
# Two rays crossing at less than this angle give an unreliable intersection.
MIN_TRIANGULATION_ANGLE_DEGREES = 10.0

Point = tuple[float, float]
Left = TypeVar("Left")
Right = TypeVar("Right")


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


def principal_bearing(points: Sequence[Point], *, min_spread_m: float = 5.0) -> float | None:
    """Compass bearing, in [0, 180), of the line that best fits the points.

    Total least squares: the direction of largest spread. None unless two points are at
    least `min_spread_m` apart, as the direction of a tight cluster is noise.
    """
    widest = max(
        (
            distance(first, second)
            for index, first in enumerate(points)
            for second in points[index:]
        ),
        default=0.0,
    )
    if widest < min_spread_m:
        return None
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    syy = sum((y - mean_y) ** 2 for _, y in points)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    return (90 - math.degrees(math.atan2(2 * sxy, sxx - syy) / 2)) % 180


def implied_width_m(angular_width: float, distance_m: float) -> float:
    """Width of something facing the camera that spans `angular_width` degrees at
    `distance_m` metres."""
    if not 0 <= angular_width < 180:
        raise ValueError("angular_width must be in [0, 180)")
    if not (math.isfinite(distance_m) and distance_m >= 0):
        raise ValueError("distance_m must be zero or positive")
    return 2 * distance_m * math.tan(math.radians(angular_width) / 2)


def robust_median(values: Sequence[float], weights: Sequence[float] | None = None) -> float | None:
    """Median of the finite values, optionally weighted; None when nothing is left.

    When exactly half of the weight lies on each side of a gap, the two values around it
    are averaged, so equal weights give the ordinary median.
    """
    if weights is None:
        weights = [1.0] * len(values)
    if len(weights) != len(values):
        raise ValueError("weights must match values")
    if any(not (math.isfinite(weight) and weight >= 0) for weight in weights):
        raise ValueError("weights must be finite and zero or positive")
    pairs = sorted(
        (value, weight)
        for value, weight in zip(values, weights)
        if math.isfinite(value) and weight > 0
    )
    if not pairs:
        return None
    half = sum(weight for _, weight in pairs) / 2
    cumulative = 0.0
    for index, (value, weight) in enumerate(pairs):
        cumulative += weight
        if math.isclose(cumulative, half):
            return (value + pairs[index + 1][0]) / 2
        if cumulative > half:
            return value
    return pairs[-1][0]


def theil_sen(
    points: Sequence[Point], weights: Sequence[float] | None = None
) -> tuple[float, float] | None:
    """Slope and offset of a robust line y = slope * x + offset through (x, y) points.

    The slope is the median slope over all pairs of points with different x, and the
    offset the median of y - slope * x, so a minority of wild points does not move the
    line. With weights, a pair counts with the product of its two weights. None when no
    two points differ in x.
    """
    if weights is None:
        weights = [1.0] * len(points)
    if len(weights) != len(points):
        raise ValueError("weights must match points")
    slopes: list[float] = []
    pair_weights: list[float] = []
    for index, (x, y) in enumerate(points):
        for other in range(index + 1, len(points)):
            other_x, other_y = points[other]
            if other_x != x:
                slopes.append((other_y - y) / (other_x - x))
                pair_weights.append(weights[index] * weights[other])
    slope = robust_median(slopes, pair_weights)
    if slope is None:
        return None
    offset = robust_median([y - slope * x for x, y in points], weights)
    return None if offset is None else (slope, offset)


def align_ordered(
    left: Sequence[Left],
    right: Sequence[Right],
    cost: Callable[[Left, Right], float],
    skip_cost: float,
) -> list[tuple[int, int]]:
    """Order-preserving matching of two sequences with the lowest total cost.

    This is the Needleman-Wunsch recursion: each item is either matched to one item of
    the other sequence or skipped for `skip_cost`, and matches never cross. `cost` gives
    the cost of matching two items, zero or positive, or `math.inf` when they cannot be
    matched. Returns (left index, right index) pairs in order. Where matching a pair
    costs the same as skipping it, the pair is matched.
    """
    if not (math.isfinite(skip_cost) and skip_cost >= 0):
        raise ValueError("skip_cost must be finite and zero or positive")
    match, skip_left, skip_right = 0, 1, 2
    total = [[column * skip_cost for column in range(len(right) + 1)]]
    steps: list[list[int]] = [[skip_right] * (len(right) + 1)]
    for row, left_item in enumerate(left, start=1):
        total.append([row * skip_cost] + [0.0] * len(right))
        steps.append([skip_left] * (len(right) + 1))
        for column, right_item in enumerate(right, start=1):
            pair_cost = cost(left_item, right_item)
            if not pair_cost >= 0:
                raise ValueError("cost must be zero, positive or infinite")
            total[row][column], steps[row][column] = min(
                (total[row - 1][column - 1] + pair_cost, match),
                (total[row - 1][column] + skip_cost, skip_left),
                (total[row][column - 1] + skip_cost, skip_right),
            )
    pairs: list[tuple[int, int]] = []
    row, column = len(left), len(right)
    while row and column:
        step = steps[row][column]
        if step == match:
            pairs.append((row - 1, column - 1))
        if step != skip_right:
            row -= 1
        if step != skip_left:
            column -= 1
    return pairs[::-1]
