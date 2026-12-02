"""Find the Street View panoramas around a point using free metadata requests.

The metadata endpoint returns the panorama nearest to a requested location. Probing
along the road from the nearest panorama finds the neighbouring ones; the API has no
adjacency list. Positions are kept, never printed.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from door_number_detector.core.geometry import (
    LocalFrame,
    Point,
    across_axis,
    bearing_of,
    principal_bearing,
)
from door_number_detector.core.geometry import (
    distance as point_distance,
)
from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)

logger = logging.getLogger(__name__)

PROBE_DISTANCES_M = (10, 20, 30, 40)
MAX_PANORAMAS = 5
MAX_DISTANCE_M = 45.0
# Panoramas of one road lie within this distance of a line along it; two closer than the
# spread say nothing about its direction.
ROAD_HALF_WIDTH_M = 8.0
ROAD_SPREAD_M = 5.0


@dataclass(frozen=True)
class Panorama:
    camera: CameraPosition
    distance_m: float  # from the target


def road_axis(cameras: Sequence[CameraPosition]) -> tuple[float, str] | None:
    """(compass bearing of the road, its source) for panoramas of one road.

    The first reported road heading, else the line through the panorama positions. The
    Static API metadata documents no heading, so on live captures it is the line. None
    when neither exists; a target coordinate is never used.
    """
    for camera in cameras:
        if camera.road_heading is not None:
            return camera.road_heading % 360, "heading"
    if not cameras:
        return None
    frame = LocalFrame(cameras[0].latitude, cameras[0].longitude)
    points = [frame.to_xy(camera.latitude, camera.longitude) for camera in cameras]
    bearing = principal_bearing(_largest_line(points))
    return None if bearing is None else (bearing, "cameras")


def _largest_line(points: list[Point]) -> list[Point]:
    """The most points lying along one line through two of them, so that a panorama on a
    side street does not turn the road. The nearest line wins a tie, then the first."""
    best = points
    best_score = (0, 0.0)
    for index, first in enumerate(points):
        for second in points[index + 1 :]:
            if point_distance(first, second) < ROAD_SPREAD_M:
                continue
            bearing = bearing_of((second[0] - first[0], second[1] - first[1]))
            offsets = [abs(across_axis(point, first, bearing)) for point in points]
            inliers = [
                point for point, offset in zip(points, offsets) if offset <= ROAD_HALF_WIDTH_M
            ]
            score = (len(inliers), -sum(min(offset, ROAD_HALF_WIDTH_M) for offset in offsets))
            if score > best_score:
                best, best_score = inliers, score
    return best


def discover_panoramas(
    street_view,
    latitude: float,
    longitude: float,
    *,
    probe_distances_m=PROBE_DISTANCES_M,
    max_panoramas: int = MAX_PANORAMAS,
    max_distance_m: float = MAX_DISTANCE_M,
    cancel_event=None,
) -> list[Panorama]:
    """Distinct panoramas within `max_distance_m` of the target, nearest first.

    Makes 1 + 2 * len(probe_distances_m) metadata requests at most. Returns an empty
    list when the target has no Street View coverage.
    """
    if isinstance(max_panoramas, bool) or not isinstance(max_panoramas, int) or max_panoramas < 1:
        raise ValueError("max_panoramas must be a positive integer")
    if not max_distance_m > 0:
        raise ValueError("max_distance_m must be positive")
    target = CameraPosition(latitude, longitude, None, False)
    found: dict[str, Panorama] = {}

    def consider(probe_latitude: float, probe_longitude: float) -> CameraPosition | None:
        try:
            camera = street_view.resolve_camera(probe_latitude, probe_longitude)
        except NoImageryAvailable:
            return None
        if camera.fallback or camera.pano_id is None:
            return None
        distance = StreetViewFetcher.distance_m(camera, target)
        if distance <= max_distance_m and camera.pano_id not in found:
            found[camera.pano_id] = Panorama(camera, distance)
        return camera

    first = consider(latitude, longitude)
    if first is None:
        return []
    axis = first.road_heading
    if axis is None:
        # Without a road heading, assume the road runs across the camera-target line.
        axis = (StreetViewFetcher.heading_to_target(first, latitude, longitude) + 90) % 360
    for distance in probe_distances_m:
        for direction in (axis, (axis + 180) % 360):
            if cancel_event is not None and cancel_event.is_set():
                break
            probe = StreetViewFetcher._offset_coordinate(
                first.latitude, first.longitude, direction, distance
            )
            consider(*probe)
    ordered = sorted(found.values(), key=lambda item: (item.distance_m, item.camera.pano_id))
    logger.info("Panorama discovery: found=%s kept=%s", len(found), min(len(found), max_panoramas))
    return ordered[:max_panoramas]
