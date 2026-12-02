"""Find the Street View panoramas around a point using free metadata requests.

The metadata endpoint returns the panorama nearest to a requested location. Probing
along the road from the nearest panorama finds the neighbouring ones; the API has no
adjacency list. Positions are kept, never printed.
"""

import logging
from dataclasses import dataclass

from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)

logger = logging.getLogger(__name__)

PROBE_DISTANCES_M = (10, 20, 30, 40)
MAX_PANORAMAS = 5
MAX_DISTANCE_M = 45.0


@dataclass(frozen=True)
class Panorama:
    camera: CameraPosition
    distance_m: float  # from the target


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
