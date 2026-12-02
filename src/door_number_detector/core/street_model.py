"""Place read door numbers in the world and decide the number at a target.

Readings come from frames whose camera, heading, pitch and field of view are known.
Each reading's pixel column gives a compass bearing from its camera. Numbers seen from
two or more cameras are triangulated; numbers seen from one camera are placed where the
ray meets the facade line, the line through the target parallel to the road. Readings
of the same number within a few metres merge into one plate. The decision answers with
the plate nearest the target when nothing else is nearly as close, or, optionally,
infers the number between two read neighbours in the same numbering sequence.

Nothing here reads the registry label; the evaluation compares afterwards.
"""

import math
from collections import defaultdict
from dataclasses import dataclass

from door_number_detector.core.geometry import (
    LocalFrame,
    Point,
    across_axis,
    along_axis,
    bearing_from_pixel,
    bearing_of,
    distance,
    intersect_rays,
    ray_line_intersection,
    unit_vector,
)
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
from door_number_detector.core.guided import GuidedSearch, GuidedView
from door_number_detector.core.replay import _camera, _readings

PLATE_MERGE_M = 4.0
CONFLICT_M = 1.5
RAY_CONSISTENCY_M = 3.0
INFER_MAX_ACROSS_M = 5.0
INFER_MAX_GAP_M = 30.0


@dataclass(frozen=True)
class Reading:
    number: str
    confidence: int
    camera: CameraPosition
    view: GuidedView
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class Plate:
    number: str
    position: Point
    distance_m: float
    along_m: float
    across_m: float
    cameras: int
    tiles: int
    confidence: int
    triangulated: bool


@dataclass(frozen=True)
class Rule:
    max_distance_m: float = 6.0
    margin_m: float = 2.0
    min_tiles: int = 1
    min_cameras: int = 1
    infer: bool = False

    def __post_init__(self) -> None:
        if not math.isfinite(self.max_distance_m) or self.max_distance_m <= 0:
            raise ValueError("max_distance_m must be positive")
        if not math.isfinite(self.margin_m) or self.margin_m < 0:
            raise ValueError("margin_m must be zero or positive")
        for name in ("min_tiles", "min_cameras"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class Decision:
    number: str | None
    kind: str  # direct, inferred or abstain
    reason: str
    plate: Plate | None = None


@dataclass(frozen=True)
class Scene:
    frame: LocalFrame
    target: Point
    axis_bearing: float


def case_readings(case) -> list[Reading]:
    """Number readings with a box from every frame of a captured case."""
    default_camera = _camera(case["camera"])
    readings = []
    for frame in case["frames"]:
        camera = _camera(frame["camera"]) if "camera" in frame else default_camera
        view = GuidedView(frame["heading"], frame.get("pitch", 0), frame.get("fov", 90))
        observations = GuidedSearch._observations_from_readings(0, _readings(frame.get("ocr", [])))
        for observation in observations:
            if observation.candidate is None or observation.box is None:
                continue
            readings.append(
                Reading(
                    observation.candidate.number,
                    observation.candidate.confidence,
                    camera,
                    view,
                    observation.box,
                )
            )
    return readings


def case_scene(case) -> Scene:
    """Local frame at the target, with the road axis through it.

    The axis is the road heading of the nearest camera that reports one; otherwise it
    is perpendicular to the line from the nearest camera to the target.
    """
    latitude, longitude = case["target_latitude"], case["target_longitude"]
    frame = LocalFrame(latitude, longitude)
    cameras = [_camera(case["camera"])] + [_camera(record) for record in case.get("neighbors", [])]
    target = CameraPosition(latitude, longitude, None, False)
    cameras.sort(key=lambda camera: StreetViewFetcher.distance_m(camera, target))
    axis = next(
        (camera.road_heading for camera in cameras if camera.road_heading is not None), None
    )
    if axis is None:
        axis = (StreetViewFetcher.heading_to_target(cameras[0], latitude, longitude) + 90) % 360
    return Scene(frame, (0.0, 0.0), axis)


def _circular_mean(bearings: list[float]) -> float:
    vectors = [unit_vector(bearing) for bearing in bearings]
    return bearing_of((sum(x for x, _ in vectors), sum(y for _, y in vectors)))


def _ray_distance(origin: Point, bearing: float, point: Point) -> float:
    dx, dy = unit_vector(bearing)
    return abs((point[0] - origin[0]) * dy - (point[1] - origin[1]) * dx)


def _camera_key(camera: CameraPosition) -> object:
    if camera.pano_id is not None:
        return ("panorama", camera.pano_id)
    return ("location", round(camera.latitude, 6), round(camera.longitude, 6))


def _plate(number, position, scene, *, cameras, tiles, confidence, triangulated) -> Plate:
    return Plate(
        number,
        position,
        distance(position, scene.target),
        along_axis(position, scene.target, scene.axis_bearing),
        across_axis(position, scene.target, scene.axis_bearing),
        cameras,
        tiles,
        confidence,
        triangulated,
    )


def localise(readings: list[Reading], scene: Scene) -> tuple[list[Plate], dict[str, int]]:
    """Plates with world positions, and counts of rays that could not be placed."""
    counts = {"rays": 0, "unlocalised_rays": 0, "conflicts_dropped": 0}
    plates: list[Plate] = []
    by_number: dict[str, list[Reading]] = defaultdict(list)
    for reading in readings:
        by_number[reading.number].append(reading)
    for number, group in sorted(by_number.items()):
        per_camera: dict[object, dict] = {}
        for reading in group:
            entry = per_camera.setdefault(
                _camera_key(reading.camera),
                {
                    "origin": scene.frame.to_xy(reading.camera.latitude, reading.camera.longitude),
                    "bearings": [],
                    "confidence": 0,
                },
            )
            entry["bearings"].append(
                bearing_from_pixel(
                    reading.view.heading, reading.view.fov, reading.box[0] + reading.box[2] / 2
                )
            )
            entry["confidence"] = max(entry["confidence"], reading.confidence)
        rays = [
            (entry["origin"], _circular_mean(entry["bearings"]), len(entry["bearings"]), entry)
            for entry in per_camera.values()
        ]
        counts["rays"] += len(rays)
        if len(rays) >= 2:
            point = intersect_rays([(origin, bearing) for origin, bearing, _, _ in rays])
            if point is not None and all(
                _ray_distance(origin, bearing, point) <= RAY_CONSISTENCY_M
                for origin, bearing, _, _ in rays
            ):
                plates.append(
                    _plate(
                        number,
                        point,
                        scene,
                        cameras=len(rays),
                        tiles=sum(tiles for _, _, tiles, _ in rays),
                        confidence=max(entry["confidence"] for _, _, _, entry in rays),
                        triangulated=True,
                    )
                )
                continue
        clusters: list[dict] = []
        for origin, bearing, tiles, entry in rays:
            point = ray_line_intersection(origin, bearing, scene.target, scene.axis_bearing)
            if point is None:
                counts["unlocalised_rays"] += 1
                continue
            for cluster in clusters:
                if distance(cluster["position"], point) <= PLATE_MERGE_M:
                    weight = cluster["tiles"]
                    cluster["position"] = (
                        (cluster["position"][0] * weight + point[0] * tiles) / (weight + tiles),
                        (cluster["position"][1] * weight + point[1] * tiles) / (weight + tiles),
                    )
                    cluster["tiles"] += tiles
                    cluster["cameras"] += 1
                    cluster["confidence"] = max(cluster["confidence"], entry["confidence"])
                    break
            else:
                clusters.append(
                    {
                        "position": point,
                        "tiles": tiles,
                        "cameras": 1,
                        "confidence": entry["confidence"],
                    }
                )
        for cluster in clusters:
            plates.append(
                _plate(
                    number,
                    cluster["position"],
                    scene,
                    cameras=cluster["cameras"],
                    tiles=cluster["tiles"],
                    confidence=cluster["confidence"],
                    triangulated=False,
                )
            )
    # A weaker, differently numbered plate on top of a much better-supported one is a
    # misreading of that plate, not another door.
    plates.sort(key=lambda plate: (-plate.cameras, -plate.tiles, -plate.confidence, plate.number))
    kept: list[Plate] = []
    for plate in plates:
        if any(
            other.number != plate.number
            and distance(other.position, plate.position) <= CONFLICT_M
            and other.tiles >= 2 * plate.tiles
            for other in kept
        ):
            counts["conflicts_dropped"] += 1
            continue
        kept.append(plate)
    kept.sort(key=lambda plate: (plate.distance_m, plate.number))
    return kept, counts


def infer_between(
    plates: list[Plate],
    *,
    target_along_m: float = 0.0,
    max_across_m: float = INFER_MAX_ACROSS_M,
    max_gap_m: float = INFER_MAX_GAP_M,
) -> str | None:
    """The number between the two read plates that bracket the target on its facade.

    Odd and even numbers on one facade mean consecutive numbering (10, 11, 12); otherwise
    the facade follows the odd/even scheme (10, 12, 14). Exactly one missing step is
    inferred; anything else is left alone.
    """
    ordered = sorted(
        (plate.along_m, int(plate.number))
        for plate in plates
        if plate.number.isdigit() and abs(plate.across_m) <= max_across_m
    )
    step = 1 if len({number % 2 for _, number in ordered}) > 1 else 2
    for (first_along, first), (second_along, second) in zip(ordered, ordered[1:]):
        if not first_along < target_along_m < second_along:
            continue
        if second_along - first_along > max_gap_m:
            return None
        low, high = sorted((first, second))
        return str(low + step) if high - low == 2 * step else None
    return None


def decide(plates: list[Plate], rule: Rule) -> Decision:
    near = [plate for plate in plates if plate.distance_m <= rule.max_distance_m]
    if near:
        best = min(near, key=lambda plate: (plate.distance_m, -plate.tiles, plate.number))
        rivals = [
            plate
            for plate in plates
            if plate.number != best.number and plate.distance_m <= best.distance_m + rule.margin_m
        ]
        if rivals:
            return Decision(None, "abstain", "ambiguous", best)
        if best.tiles < rule.min_tiles or best.cameras < rule.min_cameras:
            return Decision(None, "abstain", "weak", best)
        return Decision(best.number, "direct", "nearest", best)
    if rule.infer:
        number = infer_between(plates)
        if number is not None:
            return Decision(number, "inferred", "between")
    return Decision(None, "abstain", "none_near" if plates else "no_plates")
