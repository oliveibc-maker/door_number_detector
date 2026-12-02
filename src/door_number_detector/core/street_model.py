"""Door sequences along a street, and the number at a coordinate-only record.

Captured frames give two kinds of observation: doors, from the wide door tiles, and
number readings, from the narrow number tiles. The doors of panoramas along the road are
aligned in order and triangulated; each side's facade line comes from them (or from INE
or the street's numbered records, never from the target). A number attaches to the door
it sits on, and a reading on no door becomes a wall plate. Each side is then an ordered
list of slots whose numbers are fitted against position together with the INE points and
the numbered records, which also give the database's coordinate bias. A target is
answered from the slot its corrected coordinate falls in, when the margin to the next
slot is large enough, and otherwise not at all.

Positions are in a street frame: (across, along) metres from a point on the road axis,
across positive to the right, with bearings measured from the axis. The plan is
docs/agents/door-sequence-plan.md. Nothing here reads the target's registry label.

The plate-centred model at the end of the file is kept until `core.street_eval` switches.
"""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from door_number_detector.core.geometry import (
    MIN_FACADE_ANGLE_DEGREES,
    LocalFrame,
    Point,
    across_axis,
    align_ordered,
    along_axis,
    angle_difference,
    bearing_from_pixel,
    bearing_of,
    distance,
    elevation_from_pixel,
    implied_width_m,
    intersect_rays,
    ray_line_intersection,
    robust_median,
    theil_sen,
    unit_vector,
)
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
from door_number_detector.core.guided import GuidedSearch, GuidedView, _normalized_box
from door_number_detector.core.panoramas import road_axis
from door_number_detector.core.replay import _camera, _readings

# Constants fixed in the plan before any run on real data.
PAIR_DISTANCE_M = 30.0
DOOR_DISTANCE_M = 25.0
DOOR_WIDTH_M = (0.7, 4.0)
RAY_CONSISTENCY_M = 3.0
SKIP_COST_M = 2.0
FACADE_MIN_TRACKS = 2
SIDE_MIN_ACROSS_M = 2.0
SIDE_NEARBY_M = 15.0
SLOT_CAP_M = 6.0
MARGIN_K = 1.0
RESIDUAL_FLOOR_M = 1.5
BIAS_MIN_MATCHES = 3
POINT_RADIUS_M = 60.0
INE_CHECK_M = 5.0
PRIOR_WEIGHT = 0.3
WALL_MERGE_M = 2.0
ATTACH_BEARING_DEGREES = 1.0
# A number may sit this far up a door, as a multiple of the door's height.
ATTACH_HEIGHT_FACTOR = 1.2
# Choices the plan leaves open, fixed here on synthetic streets only.
DOOR_STEP_FLOOR_M = 3.0
SWEEP_STEP_M = 0.5
# Sharper than the alignment's own skip cost, so that only close agreement counts.
SWEEP_SKIP_M = 1.0
EDGE_TOUCH_DEGREES = 1.5
AXIS_MAX_ACROSS_M = 10.0
AXIS_MAX_HEADING_DEGREES = 30.0
CAMERA_HEIGHT_M = 2.4  # assumed; used by the ground-contact diagnostic only

NUMBER_TASK = "number"
DOOR_TASK = "doors"
DOOR_KINDS = ("door", "gate", "garage", "shop", "other")
PLATE_KIND = "plate"
VISIBILITY = ("yes", "no", "unsure")
SIDES = (1, -1)  # right and left of the road axis
_SIMILAR_KINDS = ({"door", "shop"}, {"gate", "garage"})
_CLIPPED = 0.005  # a box this close to a tile edge was cut by it
_NUMBER = re.compile(r"(\d{1,4})([A-Z]?)")


@dataclass(frozen=True)
class Reading:
    number: str
    confidence: int
    camera: CameraPosition
    view: GuidedView
    box: tuple[float, float, float, float]


def case_readings(case) -> list[Reading]:
    """Number readings with a box from every number tile of a captured case."""
    default_camera = _camera(case["camera"])
    readings = []
    for frame in case["frames"]:
        if frame.get("task", NUMBER_TASK) != NUMBER_TASK:
            continue
        camera = _camera(frame["camera"]) if "camera" in frame else default_camera
        view = _view(frame)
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


@dataclass(frozen=True)
class DoorObservation:
    """One door, gate or wall plate as one panorama sees it; angles in degrees."""

    camera: CameraPosition
    left_bearing: float
    span: float
    bottom: float  # elevation of the lower edge
    top: float
    kind: str
    number_visible: str = "unsure"
    number_text: str = ""
    tiles: int = 1
    clipped_left: bool = False
    clipped_right: bool = False
    clipped_bottom: bool = False
    readings: tuple[Reading, ...] = ()  # the readings that make up a wall plate

    @property
    def bearing(self) -> float:
        return (self.left_bearing + self.span / 2) % 360


@dataclass(frozen=True)
class NumberedPoint:
    """An INE point or a numbered database record, in the street frame."""

    position: Point
    numbers: tuple[str, ...]


@dataclass(frozen=True)
class StreetScene:
    """The street frame of a capture, derived from its panoramas only."""

    frame: LocalFrame
    axis_point: Point  # a point of the road axis, east/north in `frame`
    axis_bearing: float
    axis_source: str  # heading, cameras or none
    cameras: Mapping[object, Point]  # panoramas on this road, in the street frame
    narrow_views: Mapping[object, tuple[GuidedView, ...]]  # number tiles per panorama
    has_imagery: bool
    excluded_cameras: int = 0

    def point(self, latitude: float, longitude: float) -> Point:
        position = self.frame.to_xy(latitude, longitude)
        return (
            across_axis(position, self.axis_point, self.axis_bearing),
            along_axis(position, self.axis_point, self.axis_bearing),
        )

    def relative(self, bearing: float) -> float:
        return (bearing - self.axis_bearing) % 360


@dataclass(frozen=True)
class DoorRay:
    """An observation as a ray in the street frame."""

    observation: DoorObservation
    camera_key: object
    origin: Point
    bearing: float  # from the road axis
    side: int


@dataclass
class DoorTrack:
    """One door across the panoramas that see it."""

    side: int
    rays: list[DoorRay]
    position: Point | None = None
    triangulated: bool = False
    readings: list[Reading] = field(default_factory=list)

    @property
    def on_door(self) -> bool:
        return any(ray.observation.kind != PLATE_KIND for ray in self.rays)


@dataclass(frozen=True)
class Facade:
    across_m: float
    source: str  # doors, ine or registry
    support: int


@dataclass(frozen=True)
class Slot:
    """One place in the ordered list of a street side: a door or a wall plate."""

    side: int
    along_m: float
    across_m: float
    on_door: bool
    kind: str
    triangulated: bool
    cameras: int
    tiles: int
    number: str | None = None
    key: int | None = None  # the digits, used by the sequence fit
    readings: int = 0
    covered_cameras: int = 0  # of its panoramas, those whose number tiles cover it
    number_seen: bool = False  # the door inventory saw a number there
    flags: frozenset[str] = frozenset()  # conflicting, mixed_suffix, out_of_sequence


@dataclass(frozen=True)
class SideModel:
    side: int
    facade: Facade | None
    slots: tuple[Slot, ...]  # in order along the road
    residual_scale_m: float = RESIDUAL_FLOOR_M
    mixed_parity: bool = False
    points_out_of_sequence: int = 0


@dataclass(frozen=True)
class Bias:
    """Median offset of the database's coordinates from the doors they name."""

    across_m: float
    along_m: float
    matches: int


@dataclass(frozen=True)
class StreetModel:
    scene: StreetScene
    sides: Mapping[int, SideModel]
    tracks: tuple[DoorTrack, ...]
    ine_points: tuple[NumberedPoint, ...]
    registry_points: tuple[NumberedPoint, ...]  # corrected by the bias
    bias: Bias | None
    plate_mode: bool  # no door inventory: every reading was treated as a wall plate
    counts: Mapping[str, int]
    ground_contact_gaps_m: tuple[float, ...] = ()


@dataclass(frozen=True)
class Assignment:
    kind: str  # direct, inferred, no_number_seen or abstain
    number: str | None = None
    reason: str | None = None  # why it abstained
    side: int | None = None
    slot: Slot | None = None
    margin_m: float | None = None
    scale_m: float | None = None
    ine_agrees: bool | None = None  # None when INE has no point at the slot
    registry_agrees: bool | None = None


def normalise_number(text: str) -> str:
    return re.sub(r"\s+", "", text).upper()


def number_key(text: str) -> int | None:
    """The digits of a door number with an optional letter suffix, else None."""
    match = _NUMBER.fullmatch(normalise_number(text))
    return int(match.group(1)) if match else None


def compatible_numbers(first: str, second: str) -> bool:
    """The same number, where one reading may have lost its letter suffix."""
    first, second = normalise_number(first), normalise_number(second)
    one, other = _NUMBER.fullmatch(first), _NUMBER.fullmatch(second)
    if one is None or other is None:
        return first == second
    return int(one[1]) == int(other[1]) and (not one[2] or not other[2] or one[2] == other[2])


def slot_number(numbers: Iterable[str]) -> tuple[str | None, frozenset[str]]:
    """The majority number among a slot's readings, with flags.

    Readings are grouped by their digits; a letter suffix wins over its bare form. A tie
    between two numbers, or between two suffixes, gives no number.
    """
    groups: dict[object, Counter[str]] = {}
    for number in numbers:
        text = normalise_number(number)
        key = number_key(text)
        groups.setdefault(text if key is None else key, Counter())[text] += 1
    if not groups:
        return None, frozenset()
    ranked = sorted(groups.values(), key=lambda group: -sum(group.values()))
    if len(ranked) > 1 and sum(ranked[0].values()) == sum(ranked[1].values()):
        return None, frozenset({"conflicting"})
    best = ranked[0]
    suffixed = Counter(
        {
            text: count
            for text, count in best.items()
            if number_key(text) is not None and not text.isdigit()
        }
    )
    if not suffixed:
        return best.most_common(1)[0][0], frozenset()
    top = suffixed.most_common(2)
    if len(top) > 1 and top[0][1] == top[1][1]:
        return None, frozenset({"conflicting"})
    flags = {"mixed_suffix"} if len(suffixed) < len(best) else set()
    return top[0][0], frozenset(flags)


def _view(frame) -> GuidedView:
    return GuidedView(frame["heading"], frame.get("pitch", 0), frame.get("fov", 90))


def _signed(degrees: float) -> float:
    return (degrees + 180) % 360 - 180


def _compatible_kinds(first: str, second: str) -> bool:
    if PLATE_KIND in (first, second):
        return first == second
    return (
        first == second
        or "other" in (first, second)
        or any({first, second} <= group for group in _SIMILAR_KINDS)
    )


def _compatible_plates(first: DoorObservation, second: DoorObservation) -> bool:
    return all(
        compatible_numbers(one.number, other.number)
        for one in first.readings
        for other in second.readings
    )


def _bearing_overlap(first: DoorObservation, second: DoorObservation) -> float:
    offset = _signed(second.left_bearing - first.left_bearing)
    return min(first.span, offset + second.span) - max(0.0, offset)


def _elevation_overlap(first: DoorObservation, second: DoorObservation) -> bool:
    overlap = min(first.top, second.top) - max(first.bottom, second.bottom)
    return overlap > 0.5 * min(first.top - first.bottom, second.top - second.bottom)


def _cut_at_edge(left: DoorObservation, right: DoorObservation) -> bool:
    """Two halves of a door that a shared tile edge cut. The wide tiles abut without
    overlapping, so the halves never overlap either."""
    return (
        left.clipped_right
        and right.clipped_left
        and angle_difference(left.left_bearing + left.span, right.left_bearing)
        <= EDGE_TOUCH_DEGREES
        and _elevation_overlap(left, right)
    )


def _same_door(first: DoorObservation, second: DoorObservation) -> bool:
    if not _compatible_kinds(first.kind, second.kind):
        return False
    overlaps = _bearing_overlap(first, second) > 0.5 * min(first.span, second.span)
    if first.kind == PLATE_KIND:
        return overlaps and _elevation_overlap(first, second) and _compatible_plates(first, second)
    return overlaps or _cut_at_edge(first, second) or _cut_at_edge(second, first)


def _union(first: DoorObservation, second: DoorObservation) -> DoorObservation:
    offset = _signed(second.left_bearing - first.left_bearing)
    start = min(0.0, offset)
    end = max(first.span, offset + second.span)
    leftmost = first if offset >= 0 else second
    rightmost = first if first.span >= offset + second.span else second
    lowest = first if first.bottom <= second.bottom else second
    main = max((first, second), key=lambda item: (item.tiles, item.span))
    seen = {first.number_visible, second.number_visible}
    visible = "yes" if "yes" in seen else "no" if seen == {"no"} else "unsure"
    return DoorObservation(
        first.camera,
        (first.left_bearing + start) % 360,
        end - start,
        lowest.bottom,
        max(first.top, second.top),
        main.kind,
        visible,
        first.number_text or second.number_text,
        first.tiles + second.tiles,
        leftmost.clipped_left,
        rightmost.clipped_right,
        lowest.clipped_bottom,
        first.readings + second.readings,
    )


def _merge_within_panorama(items) -> list[DoorObservation]:
    """Join the observations of one door from different tiles of one panorama; `items`
    are (observation, tiles it came from). Two boxes of one tile are two things."""
    merged: list[tuple[DoorObservation, frozenset]] = list(items)
    joined = True
    while joined:
        joined = False
        for index, (observation, frames) in enumerate(merged):
            for other in range(index + 1, len(merged)):
                if not frames & merged[other][1] and _same_door(observation, merged[other][0]):
                    merged[index] = (
                        _union(observation, merged[other][0]),
                        frames | merged[other][1],
                    )
                    del merged[other]
                    joined = True
                    break
            if joined:
                break
    return sorted((item for item, _ in merged), key=lambda item: item.left_bearing)


def _door_observation(camera: CameraPosition, view: GuidedView, record) -> DoorObservation:
    x, y, width, height = _normalized_box(record["box"])
    right, low = min(1.0, x + width), min(1.0, y + height)
    left_bearing = bearing_from_pixel(view.heading, view.fov, x)
    kind = record.get("kind")
    visible = record.get("number_visible")
    text = record.get("number_text")
    return DoorObservation(
        camera,
        left_bearing,
        (bearing_from_pixel(view.heading, view.fov, right) - left_bearing) % 360,
        elevation_from_pixel(view.pitch, view.fov, low),
        elevation_from_pixel(view.pitch, view.fov, y),
        kind if kind in DOOR_KINDS else "other",
        visible if visible in VISIBILITY else "unsure",
        text if isinstance(text, str) else "",
        clipped_left=x <= _CLIPPED,
        clipped_right=right >= 1 - _CLIPPED,
        clipped_bottom=low >= 1 - _CLIPPED,
    )


def has_door_inventory(case) -> bool:
    return any(frame.get("task") == DOOR_TASK for frame in case["frames"])


def door_observations(case) -> list[DoorObservation]:
    """Doors from the wide tiles of a captured case, merged within each panorama."""
    default_camera = _camera(case["camera"])
    panoramas: dict[object, list] = defaultdict(list)
    for index, frame in enumerate(case["frames"]):
        if frame.get("task", NUMBER_TASK) != DOOR_TASK:
            continue
        camera = _camera(frame["camera"]) if "camera" in frame else default_camera
        view = _view(frame)
        for record in frame.get("doors", []):
            observation = _door_observation(camera, view, record)
            panoramas[_camera_key(camera)].append((observation, frozenset({index})))
    return [item for items in panoramas.values() for item in _merge_within_panorama(items)]


def plate_observations(readings: Sequence[Reading]) -> list[DoorObservation]:
    """Every reading as a wall plate, for a capture without a door inventory."""
    panoramas: dict[object, list] = defaultdict(list)
    for reading in readings:
        x, y, width, height = reading.box
        view = reading.view
        left_bearing = bearing_from_pixel(view.heading, view.fov, x)
        observation = DoorObservation(
            reading.camera,
            left_bearing,
            (bearing_from_pixel(view.heading, view.fov, min(1.0, x + width)) - left_bearing) % 360,
            elevation_from_pixel(view.pitch, view.fov, min(1.0, y + height)),
            elevation_from_pixel(view.pitch, view.fov, y),
            PLATE_KIND,
            "yes",
            reading.number,
            readings=(reading,),
        )
        tile = (view.heading, view.pitch, view.fov)
        panoramas[_camera_key(reading.camera)].append((observation, frozenset({tile})))
    return [item for items in panoramas.values() for item in _merge_within_panorama(items)]


def street_scene(case) -> StreetScene:
    """The street frame of a case. The road axis comes from the panoramas, never from the
    target, and panoramas away from it (a side or parallel street) are left out."""
    default_camera = _camera(case["camera"])
    found: dict[object, CameraPosition] = {}
    for camera in [default_camera, *(_camera(record) for record in case.get("neighbors", []))]:
        found.setdefault(_camera_key(camera), camera)
    narrow: dict[object, list[GuidedView]] = defaultdict(list)
    for item in case["frames"]:
        camera = _camera(item["camera"]) if "camera" in item else default_camera
        found.setdefault(_camera_key(camera), camera)
        # A tile nobody read cannot show that a door carries no number.
        if item.get("task", NUMBER_TASK) == NUMBER_TASK and not item.get("unread"):
            narrow[_camera_key(camera)].append(_view(item))
    frame = LocalFrame(default_camera.latitude, default_camera.longitude)
    views = {key: tuple(value) for key, value in narrow.items()}
    axis = road_axis(list(found.values()))
    if axis is None:
        return StreetScene(frame, (0.0, 0.0), 0.0, "none", {}, views, bool(case["frames"]))
    bearing, source = axis
    positions = {
        key: frame.to_xy(camera.latitude, camera.longitude) for key, camera in found.items()
    }
    offsets = {key: across_axis(value, (0.0, 0.0), bearing) for key, value in positions.items()}
    centre = robust_median(list(offsets.values())) or 0.0
    normal = unit_vector(bearing + 90)
    axis_point = (centre * normal[0], centre * normal[1])
    cameras = {}
    for key, camera in found.items():
        turned = camera.road_heading is not None and (
            abs((camera.road_heading - bearing + 90) % 180 - 90) > AXIS_MAX_HEADING_DEGREES
        )
        if turned or abs(offsets[key] - centre) > AXIS_MAX_ACROSS_M:
            continue
        cameras[key] = (
            across_axis(positions[key], axis_point, bearing),
            along_axis(positions[key], axis_point, bearing),
        )
    return StreetScene(
        frame,
        axis_point,
        bearing,
        source,
        cameras,
        views,
        bool(case["frames"]),
        len(found) - len(cameras),
    )


def _side_of(relative_bearing: float) -> int | None:
    """The road side a bearing looks at; None when it runs nearly along the road."""
    across = math.sin(math.radians(relative_bearing))
    if abs(across) < math.sin(math.radians(MIN_FACADE_ANGLE_DEGREES)):
        return None
    return 1 if across > 0 else -1


def _ray(observation: DoorObservation, scene: StreetScene) -> DoorRay | None:
    key = _camera_key(observation.camera)
    bearing = scene.relative(observation.bearing)
    side = _side_of(bearing)
    if side is None or key not in scene.cameras:
        return None
    return DoorRay(observation, key, scene.cameras[key], bearing, side)


def _consistent(rays: Sequence[DoorRay], tolerance_m: float) -> Point | None:
    """Where the rays of one door meet: in front of every panorama, on the rays' side of
    the road, within the door distance of each, and within `tolerance_m` of each ray."""
    point = intersect_rays([(ray.origin, ray.bearing) for ray in rays])
    if point is None or point[0] * rays[0].side <= 0:
        return None
    for ray in rays:
        if distance(ray.origin, point) > DOOR_DISTANCE_M:
            return None
        if _ray_distance(ray.origin, ray.bearing, point) > tolerance_m:
            return None
    return point


def _pair_geometry(first: DoorRay, second: DoorRay) -> tuple[float, float] | None:
    """(width residual in metres, across position) of taking two observations to be one
    door; None when they cannot be."""
    one, other = first.observation, second.observation
    if not _compatible_kinds(one.kind, other.kind):
        return None
    if one.kind == PLATE_KIND and not _compatible_plates(one, other):
        return None
    point = _consistent((first, second), math.inf)
    if point is None:
        return None
    excess = 0.0
    narrowest, widest = DOOR_WIDTH_M
    for ray in (first, second):
        if ray.observation.kind != PLATE_KIND:
            width = implied_width_m(min(ray.observation.span, 179.0), distance(ray.origin, point))
            excess += max(0.0, narrowest - width, width - widest)
    return excess, point[0]


def _along_order(ray: DoorRay) -> float:
    """Where the ray crosses a line one metre from the road; sorts doors along it."""
    angle = math.radians(ray.bearing)
    return math.cos(angle) / abs(math.sin(angle))


@dataclass(frozen=True)
class _PanoramaPair:
    first: list[int]  # ray indices of one panorama, in order along the road
    second: list[int]
    baseline: float
    geometry: Mapping[tuple[int, int], tuple[float, float] | None]

    def align(
        self, facade_across: float | None, skip_cost: float = SKIP_COST_M
    ) -> list[tuple[float, int, int]]:
        """(cost, ray, ray) of the doors matched in order, given a facade line."""

        def cost(one: int, other: int) -> float:
            found = self.geometry[one, other]
            if found is None:
                return math.inf
            return found[0] + (0.0 if facade_across is None else abs(found[1] - facade_across))

        return [
            (cost(self.first[a], self.second[b]), self.first[a], self.second[b])
            for a, b in align_ordered(self.first, self.second, cost, skip_cost)
        ]


def _panorama_pairs(rays: Sequence[DoorRay]) -> list[_PanoramaPair]:
    """Every pair of panoramas of one side within 30 m of each other."""
    panoramas: dict[object, list[int]] = defaultdict(list)
    for index in sorted(
        range(len(rays)),
        key=lambda item: (
            rays[item].origin[1],
            str(rays[item].camera_key),
            _along_order(rays[item]),
        ),
    ):
        panoramas[rays[index].camera_key].append(index)
    sequences = list(panoramas.values())
    pairs = []
    for position, first in enumerate(sequences):
        for second in sequences[position + 1 :]:
            baseline = distance(rays[first[0]].origin, rays[second[0]].origin)
            if baseline <= PAIR_DISTANCE_M:
                geometry = {
                    (one, other): _pair_geometry(rays[one], rays[other])
                    for one in first
                    for other in second
                }
                pairs.append(_PanoramaPair(first, second, baseline, geometry))
    return pairs


def _sweep_facade(pairs: Sequence[_PanoramaPair], side: int) -> float | None:
    """The across position under which the panoramas' doors align best.

    Two rays nearly always cross somewhere, so without a facade the order alone cannot
    tell a door from its neighbour. Each distance from the road is tried as the facade,
    and the one with the most matched support wins; None when nothing matches.
    """
    best: tuple[float, float] | None = None
    steps = int((DOOR_DISTANCE_M - SIDE_MIN_ACROSS_M) / SWEEP_STEP_M) + 1
    for step in range(steps):
        across = side * (SIDE_MIN_ACROSS_M + step * SWEEP_STEP_M)
        support = sum(
            2 * SWEEP_SKIP_M - cost
            for pair in pairs
            for cost, _, _ in pair.align(across, SWEEP_SKIP_M)
        )
        if support > 0 and (best is None or support > best[0]):
            best = (support, across)
    return None if best is None else best[1]


def _align_side(rays: list[DoorRay], facade: Facade | None, tolerance_m: float) -> list[DoorTrack]:
    pairs = _panorama_pairs(rays)
    across = facade.across_m if facade else _sweep_facade(pairs, rays[0].side) if rays else None
    matches = [
        (cost, pair.baseline, one, other)
        for pair in pairs
        for cost, one, other in pair.align(across)
    ]
    # Chain the matches into tracks, cheapest first, keeping each track to one door per
    # panorama and its rays consistent.
    owner = list(range(len(rays)))
    members: dict[int, list[int]] = {index: [index] for index in range(len(rays))}
    for _, _, one, other in sorted(matches):
        kept, gone = owner[one], owner[other]
        if kept == gone:
            continue
        joined = members[kept] + members[gone]
        if len({rays[index].camera_key for index in joined}) < len(joined):
            continue
        if _consistent([rays[index] for index in joined], tolerance_m) is None:
            continue
        members[kept] = joined
        for index in members.pop(gone):
            owner[index] = kept
    return [
        DoorTrack(
            rays[group[0]].side,
            sorted((rays[index] for index in group), key=lambda ray: ray.origin[1]),
        )
        for group in members.values()
    ]


def align_panoramas(
    observations: Sequence[DoorObservation],
    scene: StreetScene,
    *,
    facades: Mapping[int, Facade | None] | None = None,
    tolerance_m: float = RAY_CONSISTENCY_M,
) -> list[DoorTrack]:
    """Door tracks: on each side, the doors of every pair of panoramas within 30 m are
    matched in order along the road, and the matches chained across panoramas. Without
    a facade estimate for a side, one is found by trying every distance from the road."""
    rays = [ray for ray in (_ray(item, scene) for item in observations) if ray is not None]
    tracks: list[DoorTrack] = []
    for side in SIDES:
        facade = facades.get(side) if facades else None
        tracks += _align_side([ray for ray in rays if ray.side == side], facade, tolerance_m)
    return tracks


def triangulate_tracks(
    tracks: list[DoorTrack], *, tolerance_m: float = RAY_CONSISTENCY_M
) -> list[DoorTrack]:
    """Place the tracks seen from two or more panoramas."""
    for track in tracks:
        if len(track.rays) >= 2:
            point = _consistent(track.rays, tolerance_m)
            if point is not None:
                track.position, track.triangulated = point, True
    return tracks


def estimate_facade(
    tracks: Sequence[DoorTrack],
    ine_points: Sequence[NumberedPoint],
    registry_points: Sequence[NumberedPoint],
    side: int,
) -> Facade | None:
    """The facade line of a side: the median across position of its triangulated doors,
    else of its INE points, else of its numbered records."""
    doors = [
        track.position[0]
        for track in tracks
        if track.side == side and track.triangulated and track.position is not None
    ]
    if len(doors) >= FACADE_MIN_TRACKS:
        return Facade(_median(doors), "doors", len(doors))
    for source, points in (("ine", ine_points), ("registry", registry_points)):
        across = [
            point.position[0] for point in points if point.position[0] * side >= SIDE_MIN_ACROSS_M
        ]
        if across:
            return Facade(_median(across), source, len(across))
    return None


def _median(values: Sequence[float]) -> float:
    middle = robust_median(values)
    if middle is None:
        raise ValueError("no finite value")
    return middle


def _on_facade(origin: Point, bearing: float, facade: Facade) -> Point | None:
    point = ray_line_intersection(origin, bearing, (facade.across_m, 0.0), 0.0)
    if point is None or distance(origin, point) > DOOR_DISTANCE_M:
        return None
    return point


def _place_single(tracks: Sequence[DoorTrack], facades: Mapping[int, Facade | None]) -> None:
    """Put the doors seen from one panorama where their ray meets the facade line."""
    for track in tracks:
        facade = facades.get(track.side)
        if track.triangulated or facade is None:
            continue
        points = [_on_facade(ray.origin, ray.bearing, facade) for ray in track.rays]
        found = [point for point in points if point is not None]
        if found:
            track.position = (
                facade.across_m,
                sum(point[1] for point in found) / len(found),
            )


def _reading_angles(reading: Reading) -> tuple[float, float]:
    x, y, width, height = reading.box
    view = reading.view
    return (
        bearing_from_pixel(view.heading, view.fov, x + width / 2),
        elevation_from_pixel(view.pitch, view.fov, y + height / 2),
    )


def _sits_on(door: DoorObservation, bearing: float, elevation: float) -> bool:
    offset = _signed(bearing - door.left_bearing)
    highest = door.bottom + ATTACH_HEIGHT_FACTOR * (door.top - door.bottom)
    return (
        -ATTACH_BEARING_DEGREES <= offset <= door.span + ATTACH_BEARING_DEGREES
        and door.bottom <= elevation <= highest
    )


def attach_numbers(
    readings: Sequence[Reading], tracks: Sequence[DoorTrack], scene: StreetScene
) -> list[Reading]:
    """Attach each reading to the door of its own panorama that it sits on, adding it to
    that door's track; returns the readings that sit on no door."""
    doors: dict[object, list[tuple[DoorRay, DoorTrack]]] = defaultdict(list)
    for track in tracks:
        for ray in track.rays:
            if ray.observation.kind != PLATE_KIND:
                doors[ray.camera_key].append((ray, track))
    left_over = []
    for reading in readings:
        key = _camera_key(reading.camera)
        if key not in scene.cameras:
            continue
        bearing, elevation = _reading_angles(reading)
        under = [
            (angle_difference(ray.observation.bearing, bearing), index, track)
            for index, (ray, track) in enumerate(doors[key])
            if _sits_on(ray.observation, bearing, elevation)
        ]
        if under:
            min(under, key=lambda item: item[:2])[2].readings.append(reading)
        else:
            left_over.append(reading)
    return left_over


def _covered(ray: DoorRay, scene: StreetScene) -> bool:
    """Whether the number tiles of the ray's panorama cover the door from edge to edge at
    the height of its top."""
    door = ray.observation
    views = scene.narrow_views.get(ray.camera_key, ())
    return all(
        any(
            angle_difference(bearing, view.heading) <= view.fov / 2
            and abs(door.top - view.pitch) <= view.fov / 2
            for view in views
        )
        for bearing in (door.left_bearing, door.bearing, door.left_bearing + door.span)
    )


def _number_fields(readings: Sequence[Reading]) -> tuple[str | None, int | None, frozenset[str]]:
    number, flags = slot_number(reading.number for reading in readings)
    return number, None if number is None else number_key(number), flags


def _door_slot(track: DoorTrack, position: Point, scene: StreetScene) -> Slot:
    number, key, flags = _number_fields(track.readings)
    kinds = Counter(ray.observation.kind for ray in track.rays)
    return Slot(
        track.side,
        position[1],
        position[0],
        True,
        kinds.most_common(1)[0][0],
        track.triangulated,
        len({ray.camera_key for ray in track.rays}),
        sum(ray.observation.tiles for ray in track.rays) + len(track.readings),
        number,
        key,
        len(track.readings),
        sum(_covered(ray, scene) for ray in track.rays),
        any(ray.observation.number_visible == "yes" for ray in track.rays),
        flags,
    )


@dataclass
class _Plate:
    side: int
    position: Point
    triangulated: bool
    readings: list[Reading]


def _merge_plates(plates: Sequence[_Plate]) -> list[_Plate]:
    """Wall plates within 2 m of each other with agreeing numbers are one plate."""
    merged: list[_Plate] = []
    for plate in sorted(
        plates,
        key=lambda item: (not item.triangulated, -len(item.readings), item.side, item.position[1]),
    ):
        for other in merged:
            if (
                other.side == plate.side
                and distance(other.position, plate.position) <= WALL_MERGE_M
                and all(
                    compatible_numbers(one.number, two.number)
                    for one in other.readings
                    for two in plate.readings
                )
            ):
                if other.triangulated == plate.triangulated:
                    weight, added = len(other.readings), len(plate.readings)
                    other.position = (
                        (other.position[0] * weight + plate.position[0] * added) / (weight + added),
                        (other.position[1] * weight + plate.position[1] * added) / (weight + added),
                    )
                other.readings.extend(plate.readings)
                break
        else:
            merged.append(
                _Plate(plate.side, plate.position, plate.triangulated, list(plate.readings))
            )
    return merged


def _door_takes(track: DoorTrack, plate: _Plate) -> bool:
    if track.readings:
        return all(
            compatible_numbers(one.number, other.number)
            for one in track.readings
            for other in plate.readings
        )
    seen = {ray.camera_key for ray in track.rays}
    return not any(_camera_key(reading.camera) in seen for reading in plate.readings)


def _join_doors(plates: Sequence[_Plate], doors: Sequence[DoorTrack]) -> list[_Plate]:
    """A wall plate within 2 m of a door is that door's number when the door reads the
    same number, or when the door is unread and the plate was read only from panoramas
    that did not see the door: the number tiles reach farther along the road than the
    wide tiles. Returns the plates that stay on the wall."""
    left = []
    for plate in plates:
        near = [
            (distance(track.position, plate.position), index)
            for index, track in enumerate(doors)
            if track.side == plate.side
            and track.position is not None
            and distance(track.position, plate.position) <= WALL_MERGE_M
            and _door_takes(track, plate)
        ]
        if near:
            doors[min(near)[1]].readings.extend(plate.readings)
        else:
            left.append(plate)
    return left


def _wall_plates(
    readings: Sequence[Reading], scene: StreetScene, facades: Mapping[int, Facade | None]
) -> list[_Plate]:
    """Readings that sit on no door, placed where their ray meets the facade line."""
    plates = []
    for reading in readings:
        bearing = scene.relative(_reading_angles(reading)[0])
        side = _side_of(bearing)
        facade = None if side is None else facades[side]
        if side is None or facade is None:
            continue
        point = _on_facade(scene.cameras[_camera_key(reading.camera)], bearing, facade)
        if point is not None:
            plates.append(_Plate(side, point, False, [reading]))
    return plates


def _plate_slot(plate: _Plate) -> Slot:
    number, key, flags = _number_fields(plate.readings)
    return Slot(
        plate.side,
        plate.position[1],
        plate.position[0],
        False,
        PLATE_KIND,
        plate.triangulated,
        len({_camera_key(reading.camera) for reading in plate.readings}),
        len(plate.readings),
        number,
        key,
        len(plate.readings),
        flags=flags,
    )


def _keys(numbers: Iterable[str]) -> list[int]:
    return [key for key in (number_key(number) for number in numbers) if key is not None]


def estimate_bias(
    registry_rows: Sequence[NumberedPoint], side_models: Iterable[SideModel]
) -> Bias | None:
    """How far the database puts numbered records from the slots that read their numbers;
    None below three such matches."""
    slots = [slot for side in side_models for slot in side.slots if slot.key is not None]
    offsets = []
    for record in registry_rows:
        keys = set(_keys(record.numbers))
        found = [slot for slot in slots if slot.key in keys]
        if found:
            nearest = min(
                found, key=lambda slot: distance(record.position, (slot.across_m, slot.along_m))
            )
            offsets.append(
                (record.position[0] - nearest.across_m, record.position[1] - nearest.along_m)
            )
    if len(offsets) < BIAS_MIN_MATCHES:
        return None
    return Bias(
        _median([across for across, _ in offsets]),
        _median([along for _, along in offsets]),
        len(offsets),
    )


def fit_sequence(
    side_model: SideModel,
    ine_points: Sequence[NumberedPoint] = (),
    registry_points: Sequence[NumberedPoint] = (),
) -> SideModel:
    """Fit position against number on one side, separately for odd and even numbers.

    Read slots weigh 1, INE points and numbered records 0.3. A source more than one door
    step off the line is out of sequence and left out of the refit; a slot so flagged
    stays in the list. The residual scale is what the margin of an answer is measured
    against.
    """
    priors = [
        (key, point.position[1])
        for points in (ine_points, registry_points)
        for point in points
        if point.position[0] * side_model.side >= SIDE_MIN_ACROSS_M
        for key in _keys(point.numbers)
    ]
    flagged: set[int] = set()
    flagged_points = 0
    residuals: list[float] = []
    weights: list[float] = []
    for parity in (0, 1):
        # (number, along, weight, slot index or None)
        sources: list[tuple[int, float, float, int | None]] = [
            (slot.key, slot.along_m, 1.0, index)
            for index, slot in enumerate(side_model.slots)
            if slot.key is not None and slot.key % 2 == parity
        ]
        sources += [(key, along, PRIOR_WEIGHT, None) for key, along in priors if key % 2 == parity]
        line = _fit_line(sources)
        if line is None:
            continue
        # Doors of one parity are two numbers apart.
        step = max(2 * abs(line[0]), DOOR_STEP_FLOOR_M)
        outside = [item for item in sources if abs(_residual(item, line)) > step]
        kept = [item for item in sources if item not in outside]
        line = _fit_line(kept) or line
        flagged |= {item[3] for item in outside if item[3] is not None}
        flagged_points += sum(item[3] is None for item in outside)
        if len(kept) >= 3:  # a line through two sources has no residual to speak of
            residuals += [abs(_residual(item, line)) for item in kept]
            weights += [item[2] for item in kept]
    spread = robust_median(residuals, weights)
    slots = tuple(
        replace(slot, flags=slot.flags | {"out_of_sequence"}) if index in flagged else slot
        for index, slot in enumerate(side_model.slots)
    )
    parities = {
        slot.key % 2
        for slot in slots
        if slot.key is not None and "out_of_sequence" not in slot.flags
    }
    return replace(
        side_model,
        slots=slots,
        # 1.4826 turns a median absolute residual into a standard deviation.
        residual_scale_m=max(RESIDUAL_FLOOR_M, 1.4826 * (spread or 0.0)),
        mixed_parity=len(parities) > 1,
        points_out_of_sequence=flagged_points,
    )


def _fit_line(sources) -> tuple[float, float] | None:
    return theil_sen(
        [(number, along) for number, along, _, _ in sources],
        [weight for _, _, weight, _ in sources],
    )


def _residual(source, line: tuple[float, float]) -> float:
    return source[1] - (line[0] * source[0] + line[1])


def _near_segment(points: Sequence[NumberedPoint], scene: StreetScene) -> tuple[NumberedPoint, ...]:
    """The points within 60 m along the road of the panoramas, and no farther across it
    than a door can be seen."""
    if not scene.cameras:
        return ()
    along = [position[1] for position in scene.cameras.values()]
    return tuple(
        point
        for point in points
        if min(along) - POINT_RADIUS_M <= point.position[1] <= max(along) + POINT_RADIUS_M
        and abs(point.position[0]) <= DOOR_DISTANCE_M
    )


def _ground_gaps(tracks: Sequence[DoorTrack]) -> tuple[float, ...]:
    """For doors placed on the facade line from one panorama: how far the distance to the
    door's foot, assuming level ground, is from the distance to that placement."""
    gaps = []
    for track in tracks:
        if track.triangulated or track.position is None or not track.on_door:
            continue
        for ray in track.rays:
            door = ray.observation
            if not door.clipped_bottom and door.bottom < -1:
                foot = CAMERA_HEIGHT_M / math.tan(math.radians(-door.bottom))
                gaps.append(abs(foot - distance(ray.origin, track.position)))
    return tuple(gaps)


def build_street_model(
    scene: StreetScene,
    observations: Sequence[DoorObservation] | None,
    readings: Sequence[Reading],
    *,
    ine_points: Sequence[NumberedPoint] = (),
    registry_points: Sequence[NumberedPoint] = (),
    tolerance_m: float = RAY_CONSISTENCY_M,
) -> StreetModel:
    """The street model of a capture. Without a door inventory (`observations` None),
    every reading is treated as a wall plate and aligned like a door.

    `registry_points` must not contain the record being answered.
    """
    ine = _near_segment(ine_points, scene)
    registry = _near_segment(registry_points, scene)
    plate_mode = observations is None
    if observations is None:
        observations = plate_observations(readings)

    def facades_from(tracks):
        return {side: estimate_facade(tracks, ine, registry, side) for side in SIDES}

    # The facade is part of the match cost and comes from the matches, so align twice:
    # first at the distance that explains the rays best, then at the estimate.
    first = triangulate_tracks(
        align_panoramas(observations, scene, tolerance_m=tolerance_m), tolerance_m=tolerance_m
    )
    tracks = triangulate_tracks(
        align_panoramas(observations, scene, facades=facades_from(first), tolerance_m=tolerance_m),
        tolerance_m=tolerance_m,
    )
    facades = facades_from(tracks)
    _place_single(tracks, facades)

    placed = [track for track in tracks if track.position is not None]
    doors: list[DoorTrack] = []
    on_doors = joined = 0
    if plate_mode:
        plates = [
            _Plate(
                track.side,
                track.position,
                track.triangulated,
                [reading for ray in track.rays for reading in ray.observation.readings],
            )
            for track in placed
            if track.position is not None
        ]
        wall = sum(len(plate.readings) for plate in plates)
        plates = _merge_plates(plates)
    else:
        doors = placed
        plates = _wall_plates(attach_numbers(readings, tracks, scene), scene, facades)
        on_doors = sum(len(track.readings) for track in doors)
        plates = _merge_plates(plates)
        wall = sum(len(plate.readings) for plate in plates)
        plates = _join_doors(plates, doors)
        joined = wall - sum(len(plate.readings) for plate in plates)
        wall -= joined
    slots = [_door_slot(track, track.position, scene) for track in doors if track.position]
    slots += [_plate_slot(plate) for plate in plates]

    sides = {
        side: SideModel(
            side,
            facades[side],
            tuple(
                sorted(
                    (slot for slot in slots if slot.side == side),
                    key=lambda slot: (slot.along_m, slot.across_m),
                )
            ),
        )
        for side in SIDES
    }
    bias = estimate_bias(registry, sides.values())
    if bias is not None:
        registry = tuple(
            NumberedPoint(
                (point.position[0] - bias.across_m, point.position[1] - bias.along_m),
                point.numbers,
            )
            for point in registry
        )
    sides = {side: fit_sequence(model, ine, registry) for side, model in sides.items()}
    every_slot = [slot for model in sides.values() for slot in model.slots]
    counts = {
        "observations": len(observations),
        "tracks": len(tracks),
        "tracks_multi_camera": sum(track.triangulated for track in tracks),
        "tracks_unplaced": len(tracks) - len(placed),
        "readings": len(readings),
        "readings_on_doors": on_doors,
        "readings_joined_to_doors": joined,
        "readings_on_walls": wall,
        "readings_unplaced": len(readings) - on_doors - joined - wall,
        "slots": len(every_slot),
        "wall_slots": sum(not slot.on_door for slot in every_slot),
        "slots_out_of_sequence": sum("out_of_sequence" in slot.flags for slot in every_slot),
        "points_out_of_sequence": sum(model.points_out_of_sequence for model in sides.values()),
        "cameras_excluded": scene.excluded_cameras,
    }
    return StreetModel(
        scene,
        sides,
        tuple(tracks),
        ine,
        registry,
        bias,
        plate_mode,
        counts,
        _ground_gaps(tracks),
    )


def numbered_points(
    scene: StreetScene, records: Iterable[tuple[float, float, Sequence[str]]]
) -> tuple[NumberedPoint, ...]:
    """(latitude, longitude, numbers) records placed in the street frame."""
    return tuple(
        NumberedPoint(scene.point(latitude, longitude), tuple(numbers))
        for latitude, longitude, numbers in records
    )


def case_street_model(
    case,
    *,
    ine_records: Iterable[tuple[float, float, Sequence[str]]] = (),
    registry_records: Iterable[tuple[float, float, Sequence[str]]] = (),
    tolerance_m: float = RAY_CONSISTENCY_M,
) -> StreetModel:
    """The street model of one captured case. A case without wide door tiles is
    modelled from its number readings alone.

    `registry_records` must not contain the record being answered.
    """
    scene = street_scene(case)
    return build_street_model(
        scene,
        door_observations(case) if has_door_inventory(case) else None,
        case_readings(case),
        ine_points=numbered_points(scene, ine_records),
        registry_points=numbered_points(scene, registry_records),
        tolerance_m=tolerance_m,
    )


def slot_intervals(slots: Sequence[Slot]) -> list[tuple[float, float]]:
    """The stretch of road each slot of a side owns: half way to each neighbour, and no
    more than 6 m either way. `slots` are in order along the road."""
    intervals = []
    for index, slot in enumerate(slots):
        low, high = slot.along_m - SLOT_CAP_M, slot.along_m + SLOT_CAP_M
        if index:
            low = max(low, (slots[index - 1].along_m + slot.along_m) / 2)
        if index + 1 < len(slots):
            high = min(high, (slot.along_m + slots[index + 1].along_m) / 2)
        intervals.append((low, high))
    return intervals


def _points_at(points: Sequence[NumberedPoint], slot: Slot) -> list[NumberedPoint]:
    place = (slot.across_m, slot.along_m)
    return [point for point in points if distance(point.position, place) <= INE_CHECK_M]


def _agrees(points: Sequence[NumberedPoint], slot: Slot, number: str | None) -> bool | None:
    near = _points_at(points, slot)
    if number is None or not near:
        return None
    return any(normalise_number(other) == number for point in near for other in point.numbers)


def _neighbours(model: SideModel, index: int) -> tuple[Slot | None, Slot | None]:
    return (
        model.slots[index - 1] if index else None,
        model.slots[index + 1] if index + 1 < len(model.slots) else None,
    )


def _inferred(model: SideModel, index: int, ine_points: Sequence[NumberedPoint]) -> str | None:
    """The number of an unread door between two read neighbours with exactly one number
    missing between them, unless INE has another number there."""
    before, after = _neighbours(model, index)
    if before is None or after is None or before.key is None or after.key is None:
        return None
    if "out_of_sequence" in before.flags | after.flags:
        return None
    step = 1 if model.mixed_parity else 2
    if abs(after.key - before.key) != 2 * step:
        return None
    key = (before.key + after.key) // 2
    if any(key not in _keys(point.numbers) for point in _points_at(ine_points, model.slots[index])):
        return None
    return str(key)


def _has_no_number(model: SideModel, index: int) -> bool:
    slot = model.slots[index]
    return (
        slot.covered_cameras >= 2
        and not slot.number_seen
        and any(
            other is not None and other.number is not None for other in _neighbours(model, index)
        )
    )


def assign(target: Point, street_model: StreetModel, k: float = MARGIN_K) -> Assignment:
    """Answer one coordinate-only record, given in the street frame, or abstain.

    The record is moved by the database bias, given a road side, and answered from the
    slot whose stretch it falls in when it is at least `k` residual scales from the next.
    """
    if not (math.isfinite(k) and k >= 0):
        raise ValueError("k must be zero or positive")
    if not street_model.scene.has_imagery:
        return Assignment("abstain", reason="no_imagery")
    sides = street_model.sides
    if all(model.facade is None for model in sides.values()):
        return Assignment("abstain", reason="no_facade")
    if not any(model.slots for model in sides.values()):
        return Assignment("abstain", reason="no_doors")
    across, along = target
    if street_model.bias is not None:
        across -= street_model.bias.across_m
        along -= street_model.bias.along_m
    if abs(across) >= SIDE_MIN_ACROSS_M:
        side = 1 if across > 0 else -1
    else:
        nearby = [
            number
            for number, model in sides.items()
            if any(abs(slot.along_m - along) <= SIDE_NEARBY_M for slot in model.slots)
        ]
        if len(nearby) != 1:
            return Assignment("abstain", reason="side_ambiguous")
        side = nearby[0]
    model = sides[side]
    if model.facade is None:
        return Assignment("abstain", reason="no_facade", side=side)
    if not model.slots:
        return Assignment("abstain", reason="no_doors", side=side)
    holding = [
        (min(along - low, high - along), index)
        for index, (low, high) in enumerate(slot_intervals(model.slots))
        if low <= along <= high
    ]
    if not holding:
        return Assignment("abstain", reason="target_outside_span", side=side)
    margin, index = max(holding)
    slot = model.slots[index]
    found = Assignment(
        "abstain",
        side=side,
        slot=slot,
        margin_m=margin,
        scale_m=model.residual_scale_m,
    )
    if margin < k * model.residual_scale_m or "conflicting" in slot.flags:
        return replace(found, reason="ambiguous_slot")
    kind, number = "direct", slot.number
    if number is None:
        kind = "inferred"
        number = _inferred(model, index, street_model.ine_points) if slot.on_door else None
        if number is None:
            if slot.on_door and _has_no_number(model, index):
                return replace(found, kind="no_number_seen")
            return replace(found, reason="unread_slot")
    return replace(
        found,
        kind=kind,
        number=number,
        ine_agrees=_agrees(street_model.ine_points, slot, number),
        registry_agrees=_agrees(street_model.registry_points, slot, number),
    )


# The plate-centred model of the superseded plan.

PLATE_MERGE_M = 4.0
CONFLICT_M = 1.5
INFER_MAX_ACROSS_M = 5.0
INFER_MAX_GAP_M = 30.0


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
