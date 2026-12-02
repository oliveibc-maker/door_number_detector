"""Synthetic streets for the door-sequence model. Nothing here is a real location.

A street runs through a made-up origin with doors every few metres on both sides, odd
numbers on the left and even on the right, with gaps, letter suffixes and doors without
a number. Panoramas stand along the road; the captured case holds the wide door tiles
and narrow number tiles the pipeline would take, rendered from the true camera positions
while the manifest records noisy ones. Targets, INE points and numbered records are
offset from their doors as the real sources are.
"""

import math
import random
from dataclasses import dataclass, replace

from door_number_detector.core.geometry import LocalFrame, bearing_of, distance, unit_vector
from door_number_detector.core.google_street_view import CameraPosition
from door_number_detector.core.panoramas import road_axis
from door_number_detector.core.street_capture import door_views, tile_views

ORIGIN = (41.0, -8.0)
CAMERA_HEIGHT_M = 2.4
DOOR_VIEW_RANGE_M = 30.0
PLATE_READ_RANGE_M = 20.0
PLATE_HEIGHT_M = 1.8
PLATE_SIZE_M = (0.3, 0.15)


@dataclass(frozen=True)
class Noise:
    camera_m: float = 0.0  # each panorama's recorded position is off by up to this
    box_degrees: float = 0.0  # each box edge is off by up to this
    target_along_m: float = 0.0  # each target is off its door by up to this
    target_across_m: float = 0.0


@dataclass(frozen=True)
class Settings:
    seed: int = 1
    length_m: float = 90.0
    road_bearing: float = 70.0
    facade_m: float = 6.0
    door_spacing_m: tuple[float, float] = (3.0, 8.0)
    panorama_spacing_m: tuple[float, float] = (8.0, 12.0)
    readability: float = 0.6
    gap_share: float = 0.1
    suffix_share: float = 0.05
    unnumbered_share: float = 0.1
    garage_share: float = 0.15
    ine_share: float = 0.5
    ine_noise_m: float = 1.5
    record_noise_m: float = 0.5
    database_bias_m: tuple[float, float] = (0.0, 0.0)  # (across, along)
    report_road_heading: bool = False
    # ((along p50, along p90), (across p50, across p90)): how far records, targets and
    # numbered ones alike, are off their doors, as measured on real data. Replaces the
    # target offsets and the record noise.
    record_error_m: tuple[tuple[float, float], tuple[float, float]] | None = None
    noise: Noise = Noise()


@dataclass(frozen=True)
class Door:
    side: int  # 1 right of the road bearing, -1 left
    along: float
    across: float
    width: float
    height: float
    kind: str
    number: str | None
    readable: bool


@dataclass(frozen=True)
class Panorama:
    pano_id: str
    true: tuple[float, float]  # (across, along)
    recorded: tuple[float, float]


def record_error(chance: random.Random, quantiles: tuple[float, float]) -> float:
    """A signed offset whose size has the given median and 90th percentile, with a tail
    reaching 1.45 times the latter."""
    median, high = quantiles
    knots = ((0.0, 0.0), (0.5, median), (0.9, high), (1.0, 1.45 * high))
    share = chance.random()
    for (below, low), (above, top) in zip(knots, knots[1:]):
        if share <= above:
            break
    size = low + (top - low) * (share - below) / (above - below)
    return size * chance.choice((-1.0, 1.0))


def _signed(degrees: float) -> float:
    return (degrees + 180) % 360 - 180


def _column(bearing_offset: float, fov: float) -> float:
    return (math.tan(math.radians(bearing_offset)) / math.tan(math.radians(fov / 2)) + 1) / 2


def _row(elevation: float, pitch: float, fov: float) -> float:
    return (1 - math.tan(math.radians(elevation - pitch)) / math.tan(math.radians(fov / 2))) / 2


class Street:
    def __init__(self, settings: Settings = Settings(), *, doors: list[Door] | None = None):
        self.settings = settings
        self.frame = LocalFrame(*ORIGIN)
        self.random = random.Random(settings.seed)
        self.doors = self._build_doors() if doors is None else doors
        self.panoramas = self._build_panoramas()

    def _build_doors(self) -> list[Door]:
        settings, chance = self.settings, self.random
        doors = []
        for side in (1, -1):
            along = -settings.length_m / 2 + chance.uniform(0, 3)
            number = 2 if side == 1 else 1
            previous = None
            while along < settings.length_m / 2:
                garage = chance.random() < settings.garage_share
                text: str | None
                if chance.random() < settings.unnumbered_share:
                    text = None
                elif previous and chance.random() < settings.suffix_share:
                    text, previous = f"{previous}A", None
                else:
                    if chance.random() < settings.gap_share:
                        number += 2
                    text = previous = str(number)
                    number += 2
                doors.append(
                    Door(
                        side,
                        along,
                        side * settings.facade_m,
                        chance.uniform(2.4, 3.0) if garage else chance.uniform(0.9, 1.2),
                        2.2 if garage else 2.1,
                        "garage" if garage else "door",
                        text,
                        text is not None and chance.random() < settings.readability,
                    )
                )
                along += chance.uniform(*settings.door_spacing_m)
        return doors

    def _build_panoramas(self) -> list[Panorama]:
        settings, chance = self.settings, self.random
        panoramas = []
        along = -settings.length_m / 2 - 5 + chance.uniform(0, 4)
        while along < settings.length_m / 2 + 5:
            true = (chance.uniform(-0.3, 0.3), along)
            radius = settings.noise.camera_m * math.sqrt(chance.random())
            angle = chance.uniform(0, 2 * math.pi)
            recorded = (true[0] + radius * math.cos(angle), true[1] + radius * math.sin(angle))
            panoramas.append(Panorama(f"pano{len(panoramas):02d}", true, recorded))
            along += chance.uniform(*settings.panorama_spacing_m)
        return panoramas

    def latitude_longitude(self, across: float, along: float) -> tuple[float, float]:
        road = unit_vector(self.settings.road_bearing)
        right = unit_vector(self.settings.road_bearing + 90)
        return self.frame.to_latitude_longitude(
            (along * road[0] + across * right[0], along * road[1] + across * right[1])
        )

    def camera(self, panorama: Panorama) -> CameraPosition:
        heading = self.settings.road_bearing if self.settings.report_road_heading else None
        return CameraPosition(
            *self.latitude_longitude(*panorama.recorded), heading, False, panorama.pano_id
        )

    def camera_record(self, panorama: Panorama) -> dict[str, object]:
        camera = self.camera(panorama)
        return {
            "latitude": camera.latitude,
            "longitude": camera.longitude,
            "pano_id": camera.pano_id,
            "road_heading": camera.road_heading,
        }

    def _box(self, panorama: Panorama, view, edges, height_range, *, noise: random.Random):
        """Normalised [x, y, width, height] of a flat object on a facade in one view, and
        the share of its width inside the view; None when it is not in view."""
        (first_across, first_along), (second_across, second_along) = edges
        centre = ((first_across + second_across) / 2, (first_along + second_along) / 2)
        offsets = []
        for across, along in edges:
            relative = bearing_of((across - panorama.true[0], along - panorama.true[1]))
            offsets.append(_signed(self.settings.road_bearing + relative - view.heading))
        left, right = sorted(offsets)
        reach = distance(panorama.true, centre)
        low, high = (math.degrees(math.atan2(h - CAMERA_HEIGHT_M, reach)) for h in height_range)
        jitter = self.settings.noise.box_degrees
        left, right, low, high = (
            value + noise.uniform(-jitter, jitter) for value in (left, right, low, high)
        )
        if abs(left) >= 80 or abs(right) >= 80 or right <= left or high <= low:
            return None
        x0, x1 = _column(left, view.fov), _column(right, view.fov)
        y0, y1 = _row(high, view.pitch, view.fov), _row(low, view.pitch, view.fov)
        cx0, cx1 = max(0.0, x0), min(1.0, x1)
        cy0, cy1 = max(0.0, y0), min(1.0, y1)
        if cx1 - cx0 < 0.005 or cy1 - cy0 < 0.005:
            return None
        return [cx0, cy0, min(cx1 - cx0, 1 - cx0), min(cy1 - cy0, 1 - cy0)], (cx1 - cx0) / (x1 - x0)

    def _facing(self, panorama: Panorama, door: Door, reach: float) -> bool:
        across = door.across - panorama.true[0]
        away = math.hypot(across, door.along - panorama.true[1])
        return away <= reach and abs(across) / away >= math.sin(math.radians(15))

    def door_records(self, panorama: Panorama, view, *, tag: bool = False) -> list[dict]:
        noise = random.Random(f"{self.settings.seed}/{panorama.pano_id}/{view.heading:.3f}")
        records = []
        for index, door in enumerate(self.doors):
            if not self._facing(panorama, door, DOOR_VIEW_RANGE_M):
                continue
            edges = [(door.across, door.along + end * door.width / 2) for end in (-1, 1)]
            found = self._box(panorama, view, edges, (0.0, door.height), noise=noise)
            if found is None or found[1] < 0.15:
                continue
            if door.number is None:
                visible = "no"
            else:
                visible = "yes" if door.readable else noise.choice(("no", "unsure"))
            records.append(
                {
                    "box": found[0],
                    "kind": door.kind,
                    "number_visible": visible,
                    "number_text": f"#{index}" if tag else "",
                }
            )
        return records

    def plate_records(self, panorama: Panorama, view) -> list[dict]:
        noise = random.Random(
            f"{self.settings.seed}/{panorama.pano_id}/{view.heading:.3f}/{view.pitch}"
        )
        records = []
        width, height = PLATE_SIZE_M
        for door in self.doors:
            if not door.readable or not self._facing(panorama, door, PLATE_READ_RANGE_M):
                continue
            edges = [(door.across, door.along + end * width / 2) for end in (-1, 1)]
            heights = (PLATE_HEIGHT_M - height / 2, PLATE_HEIGHT_M + height / 2)
            found = self._box(panorama, view, edges, heights, noise=noise)
            if found is not None and found[1] > 0.99:
                records.append({"text": door.number, "confidence": 0.99, "box": found[0]})
        return records

    def _record(self, door: Door, key: str, spread: tuple[float, float]) -> tuple[float, float]:
        """The (across, along) coordinate the database holds for a door, off it by up to
        `spread` (across, along) unless the settings give a measured error."""
        chance = random.Random(f"{self.settings.seed}/{key}")
        if self.settings.record_error_m is None:
            across, along = (chance.uniform(-limit, limit) for limit in spread)
        else:
            along_error, across_error = self.settings.record_error_m
            across = record_error(chance, across_error)
            along = record_error(chance, along_error)
        bias = self.settings.database_bias_m
        return door.across + bias[0] + across, door.along + bias[1] + along

    def target(self, index: int) -> tuple[float, float]:
        noise = self.settings.noise
        return self._record(
            self.doors[index], f"target/{index}", (noise.target_across_m, noise.target_along_m)
        )

    def case(
        self,
        index: int,
        *,
        max_panoramas: int = 5,
        doors: bool = True,
        numbers: bool = True,
        tag: bool = False,
    ) -> dict:
        """A version-1 manifest case captured for door `index`."""
        latitude, longitude = self.latitude_longitude(*self.target(index))
        target = self.target(index)
        near = sorted(
            (item for item in self.panoramas if distance(item.recorded, target) <= 45),
            key=lambda item: distance(item.recorded, target),
        )[:max_panoramas]
        axis = road_axis([self.camera(item) for item in near])
        frames: list[dict] = []
        for panorama in near:
            record = self.camera_record(panorama)
            if numbers:
                for view in tile_views(self.camera(panorama), latitude, longitude):
                    frames.append(
                        {
                            "camera": record,
                            "heading": view.heading,
                            "pitch": view.pitch,
                            "fov": view.fov,
                            "ocr": self.plate_records(panorama, view),
                        }
                    )
            if doors and axis is not None:
                for view in door_views(axis[0]):
                    frames.append(
                        {
                            "camera": record,
                            "heading": view.heading,
                            "pitch": view.pitch,
                            "fov": view.fov,
                            "task": "doors",
                            "doors": self.door_records(panorama, view, tag=tag),
                        }
                    )
        door = self.doors[index]
        return {
            "id": f"c{index + 1:04d}",
            "category": "visible" if door.number is not None else "no_number_visible",
            "label": door.number or "SN",
            "heading": 0,
            "target_latitude": latitude,
            "target_longitude": longitude,
            "camera": self.camera_record(near[0]) if near else {"latitude": 0, "longitude": 0},
            "neighbors": [self.camera_record(item) for item in near[1:]],
            "frames": frames,
        }

    def ine_points(self) -> list[tuple[float, float, tuple[str, ...]]]:
        """(latitude, longitude, numbers) for the share of numbered doors INE knows."""
        chance = random.Random(f"{self.settings.seed}/ine")
        points = []
        for door in self.doors:
            if door.number is None or chance.random() >= self.settings.ine_share:
                continue
            noise = self.settings.ine_noise_m
            position = self.latitude_longitude(
                door.across + chance.uniform(-noise, noise),
                door.along + chance.uniform(-noise, noise),
            )
            points.append((*position, (door.number,)))
        return points

    def records(self, *, exclude: int | None = None) -> list[tuple[float, float, tuple[str, ...]]]:
        """(latitude, longitude, numbers) of the street's numbered database records,
        without the record being answered."""
        noise = self.settings.record_noise_m
        points = []
        for index, door in enumerate(self.doors):
            if door.number is None or index == exclude:
                continue
            position = self.latitude_longitude(
                *self._record(door, f"record/{index}", (noise, noise))
            )
            points.append((*position, (door.number,)))
        return points


def street(**changes) -> Street:
    """A street with `Settings` fields or `Noise` fields changed."""
    noise = {key: changes.pop(key) for key in list(changes) if key in Noise.__dataclass_fields__}
    return Street(replace(Settings(), noise=Noise(**noise), **changes))
