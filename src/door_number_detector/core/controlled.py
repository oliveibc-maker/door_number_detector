"""Bounded application-owned search with optional local visual perception."""

import logging
import math
import time
from collections import deque
from dataclasses import dataclass

from PIL import Image

from door_number_detector.core.candidate_selection import Candidate, CandidateSelector
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
from door_number_detector.core.guided import (
    GuidedAction,
    GuidedSearch,
    GuidedSearchResult,
    GuidedView,
    OCRObservation,
    SearchLimits,
    _normalized_box,
    _number,
)
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.perception import VisualPerception
from door_number_detector.core.regions import propose_regions

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchPlan:
    tile_fov: int = 30
    tile_offsets: tuple[float, ...] = (0, -25, 25, -50, 50)
    tile_pitches: tuple[float, ...] = (0,)
    near_camera_m: float = 5.0
    max_regions_per_view: int = 3
    zoom_source_min_fov: int = 20

    def __post_init__(self) -> None:
        if isinstance(self.tile_fov, bool) or not isinstance(self.tile_fov, int):
            raise ValueError("tile_fov must be an integer")
        if not 10 <= self.tile_fov <= 120:
            raise ValueError("tile_fov must be in [10, 120]")
        if not self.tile_offsets or any(not math.isfinite(value) for value in self.tile_offsets):
            raise ValueError("tile_offsets must be non-empty and finite")
        if not self.tile_pitches or any(
            not math.isfinite(value) or not -90 <= value <= 90 for value in self.tile_pitches
        ):
            raise ValueError("tile_pitches must be non-empty and within [-90, 90]")
        if not math.isfinite(self.near_camera_m) or self.near_camera_m <= 0:
            raise ValueError("near_camera_m must be positive and finite")
        if (
            isinstance(self.max_regions_per_view, bool)
            or not isinstance(self.max_regions_per_view, int)
            or self.max_regions_per_view <= 0
        ):
            raise ValueError("max_regions_per_view must be a positive integer")
        if (
            isinstance(self.zoom_source_min_fov, bool)
            or not isinstance(self.zoom_source_min_fov, int)
            or not 10 <= self.zoom_source_min_fov <= 120
        ):
            raise ValueError("zoom_source_min_fov must be in [10, 120]")


def initial_views(
    camera: CameraPosition, target: CameraPosition, plan: SearchPlan
) -> list[GuidedView]:
    distance = StreetViewFetcher.distance_m(camera, target)
    target_heading = StreetViewFetcher.heading_to_target(camera, target.latitude, target.longitude)
    if distance > plan.near_camera_m:
        bases = [target_heading]
    elif camera.road_heading is not None:
        bases = [(camera.road_heading + 90) % 360, (camera.road_heading - 90) % 360]
    else:
        bases = [target_heading, (target_heading + 180) % 360]
    return [
        GuidedView((base + offset) % 360, pitch, plan.tile_fov)
        for pitch in plan.tile_pitches
        for offset in plan.tile_offsets
        for base in bases
    ]


def crop_pixel_box(
    region, image: Image.Image, *, padding: float = 0.1
) -> tuple[int, int, int, int]:
    left, top, width, height = _normalized_box(region)
    return (
        max(0, math.floor((left - width * padding) * image.width)),
        max(0, math.floor((top - height * padding) * image.height)),
        min(image.width, math.ceil((left + width * (1 + padding)) * image.width)),
        min(image.height, math.ceil((top + height * (1 + padding)) * image.height)),
    )


def zoom_view(view: GuidedView, image: Image.Image, region) -> GuidedView:
    left, top, width, height = _normalized_box(region)
    zoom_fov = math.ceil(
        math.degrees(2 * math.atan(math.tan(math.radians(view.fov / 2)) * max(width, height) * 1.5))
    )
    return GuidedSearch._region_view(
        view,
        image,
        GuidedAction(
            "inspect_region",
            box=(left, top, width, height),
            fov=max(10, min(view.fov - 1, zoom_fov)),
        ),
    )


@dataclass(frozen=True)
class SearchEvidence:
    image_number: int
    camera: CameraPosition
    view: GuidedView
    observations: tuple[OCRObservation, ...]
    crop_box: tuple[float, float, float, float] | None = None
    transcription: str | None = None


@dataclass(frozen=True)
class ControlledSearchResult(GuidedSearchResult):
    evidence: tuple[SearchEvidence, ...] = ()
    crop_agreements: int = 0
    crop_disagreements: int = 0


class ControlledSearch(GuidedSearch):
    def __init__(
        self,
        street_view,
        ocr_service,
        perception: VisualPerception | None,
        candidate_selector: CandidateSelector,
        *,
        limits: SearchLimits | None = None,
        plan: SearchPlan | None = None,
    ):
        self.street_view = street_view
        self.ocr_service = ocr_service
        self.perception = perception
        self.candidate_selector = candidate_selector
        self.limits = limits or SearchLimits()
        self.plan = plan or SearchPlan()

    def run(
        self,
        camera: CameraPosition,
        *,
        initial_heading: float,
        initial_pitch: float = 0,
        initial_alternative_heading: float | None = None,
        target_latitude: float | None = None,
        target_longitude: float | None = None,
        cancel_event=None,
    ) -> ControlledSearchResult:
        heading = _number(initial_heading, "initial_heading") % 360
        pitch = _number(initial_pitch, "initial_pitch")
        if not -90 <= pitch <= 90:
            raise ValueError("initial_pitch must be in [-90, 90]")
        if (target_latitude is None) != (target_longitude is None):
            raise ValueError("both target coordinates are required")
        target = camera
        if target_latitude is not None and target_longitude is not None:
            latitude = _number(target_latitude, "target_latitude")
            longitude = _number(target_longitude, "target_longitude")
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError("invalid target coordinates")
            target = CameraPosition(latitude, longitude, None, False)
        if self.perception is None:
            queue = deque((camera, view) for view in initial_views(camera, target, self.plan))
        else:
            queue = deque([(camera, GuidedView(heading, pitch, 90))])
            if initial_alternative_heading is not None:
                alternative = _number(initial_alternative_heading, "alternative_heading") % 360
                queue.append((camera, GuidedView(alternative, pitch, 90)))
            else:
                for offset in (-30, 30, -90, 90, 180):
                    queue.append((camera, GuidedView((heading + offset) % 360, pitch, 60)))
        current_camera = camera
        visited = {self._view_key(camera, GuidedView(0, 0, 90))[:-3]}
        tried = set()
        discovered = set()
        candidates: list[Candidate] = []
        candidate_indices: dict[tuple[object, ...], int] = {}
        evidence: list[SearchEvidence] = []
        image_calls = model_calls = panorama_moves = metadata_discoveries = 0
        crop_agreements = crop_disagreements = 0
        usable_images = 0

        def cancelled():
            return cancel_event is not None and cancel_event.is_set()

        def finish(reason):
            return ControlledSearchResult(
                tuple(candidates),
                reason,
                image_calls,
                model_calls,
                panorama_moves,
                metadata_discoveries,
                tuple(evidence),
                crop_agreements,
                crop_disagreements,
            )

        def accepted():
            decision = self.candidate_selector.select(candidates)
            return (
                decision is not None
                and decision.accepted
                and self.candidate_selector.should_stop([decision.candidate])
            )

        def retain(observations, view, *, compose=False):
            readings = [item.candidate for item in observations if item.candidate is not None]
            if compose:
                readings = list(
                    self._selected_candidates(
                        observations, tuple(item.identifier for item in observations)
                    )
                )
            for reading in readings:
                key = (*self._view_key(current_camera, view), reading.number)
                candidate = Candidate(
                    reading.number,
                    reading.confidence,
                    self._heading_offset(view.heading, heading),
                    round(view.pitch),
                    view.fov,
                )
                index = candidate_indices.get(key)
                if index is None:
                    candidate_indices[key] = len(candidates)
                    candidates.append(candidate)
                elif candidate.confidence > candidates[index].confidence:
                    candidates[index] = candidate

        def observe(image, *, crop=False):
            if crop and hasattr(self.ocr_service, "extract_crop_observations"):
                readings = self.ocr_service.extract_crop_observations(image)
            elif hasattr(self.ocr_service, "extract_observations"):
                readings = self.ocr_service.extract_observations(image)
            else:
                return tuple(
                    OCRObservation(f"ocr-{index}", item, item.number, item.confidence / 100)
                    for index, item in enumerate(self.ocr_service.extract_door_number(image))
                )
            return self._observations_from_readings(image_calls, readings)

        while queue:
            if cancelled():
                return finish("cancelled")
            if image_calls >= self.limits.max_images:
                return finish("image_budget_exhausted" if usable_images else "image_unavailable")
            next_camera, view = queue.popleft()
            key = self._view_key(next_camera, view)
            camera_key = key[:-3]
            current_key = self._view_key(current_camera, view)[:-3]
            if key in tried or (camera_key in visited and camera_key != current_key):
                continue
            if camera_key != current_key:
                if panorama_moves >= self.limits.max_panorama_moves:
                    continue
                panorama_moves += 1
                visited.add(camera_key)
                offsets = (25, -25) if self.perception is None else (30, -30)
                fallback_fov = self.plan.tile_fov if self.perception is None else 60
                for offset in offsets:
                    queue.appendleft(
                        (
                            next_camera,
                            GuidedView((view.heading + offset) % 360, pitch, fallback_fov),
                        )
                    )
            current_camera = next_camera
            tried.add(key)
            image_calls += 1
            try:
                image = self.street_view.get_image(
                    current_camera, heading=view.heading, pitch=view.pitch, fov=view.fov
                )
            except Exception:
                return finish("image_error")
            if cancelled():
                return finish("cancelled")
            if image is None:
                continue
            usable_images += 1
            try:
                observations = observe(image)
            except Exception:
                return finish("ocr_error")
            evidence.append(SearchEvidence(image_calls, current_camera, view, observations))
            retain(observations, view)
            logger.info(
                "Guided view: image=%s panorama=%s fov=%s OCR observations=%s number observations=%s",
                image_calls,
                panorama_moves,
                view.fov,
                len(observations),
                sum(item.candidate is not None for item in observations),
            )
            if cancelled():
                return finish("cancelled")
            if accepted():
                return finish("candidate_found")

            neighbor_views = []
            if (
                camera_key not in discovered
                and current_camera.pano_id is not None
                and metadata_discoveries < self.limits.max_metadata_discoveries
                and panorama_moves < self.limits.max_panorama_moves
                and hasattr(self.street_view, "find_neighbor_cameras")
            ):
                discovered.add(camera_key)
                remaining = self.limits.max_metadata_discoveries - metadata_discoveries
                before = self.street_view.get_call_counts()[1]
                try:
                    neighbors = self.street_view.find_neighbor_cameras(
                        current_camera,
                        heading=view.heading,
                        max_probes=min(4, remaining),
                        cancel_event=cancel_event,
                    )
                except Exception:
                    neighbors = []
                metadata_discoveries += min(
                    remaining, max(0, self.street_view.get_call_counts()[1] - before)
                )
                if cancelled():
                    return finish("cancelled")
                for neighbor in sorted(neighbors, key=lambda item: item.distance_m):
                    neighbor_heading = StreetViewFetcher.heading_to_target(
                        neighbor.camera, target.latitude, target.longitude
                    )
                    neighbor_fov = self.plan.tile_fov if self.perception is None else 90
                    neighbor_view = GuidedView(neighbor_heading, pitch, neighbor_fov)
                    neighbor_key = self._view_key(neighbor.camera, neighbor_view)[:-3]
                    if (
                        neighbor.camera.pano_id is not None
                        and neighbor_key not in visited
                        and 2 <= StreetViewFetcher.distance_m(current_camera, neighbor.camera) <= 35
                        and StreetViewFetcher.distance_m(camera, neighbor.camera) <= 35
                    ):
                        neighbor_views.append((neighbor.camera, neighbor_view))

            zooms = []
            minimum_source_fov = self.plan.zoom_source_min_fov if self.perception is None else 60
            if view.fov >= minimum_source_fov:
                if self.perception is None:
                    regions = propose_regions(observations, limit=self.plan.max_regions_per_view)
                    logger.info(
                        "Guided localization: image=%s regions=%s", image_calls, len(regions)
                    )
                else:
                    if model_calls >= self.limits.max_model_calls:
                        return finish("model_budget_exhausted")
                    model_calls += 1
                    model_started = time.perf_counter()
                    try:
                        regions = self.perception.locate_regions(image, cancel_event=cancel_event)
                        if not isinstance(regions, (tuple, list)) or len(regions) > 3:
                            raise ValueError("invalid region count")
                        regions = tuple(_normalized_box(region) for region in regions)
                    except ValueError:
                        return finish("invalid_action")
                    except Exception:
                        return finish("planner_error")
                    if cancelled():
                        return finish("cancelled")
                    logger.info(
                        "Guided localization: image=%s regions=%s model_seconds=%.2f",
                        image_calls,
                        len(regions),
                        time.perf_counter() - model_started,
                    )
                crop_keys = set()
                for region in regions:
                    left, top, width, height = region
                    pixel_box = crop_pixel_box(region, image)
                    if pixel_box in crop_keys:
                        continue
                    crop_keys.add(pixel_box)
                    crop = image.crop(pixel_box)
                    crop_box = (
                        pixel_box[0] / image.width,
                        pixel_box[1] / image.height,
                        crop.width / image.width,
                        crop.height / image.height,
                    )
                    try:
                        crop_observations = observe(crop, crop=True)
                    except Exception:
                        return finish("ocr_error")
                    retain(crop_observations, view, compose=True)
                    evidence.append(
                        SearchEvidence(
                            image_calls, current_camera, view, crop_observations, crop_box
                        )
                    )
                    logger.info(
                        "Guided crop OCR: image=%s crop=%s observations=%s number observations=%s",
                        image_calls,
                        len(crop_keys),
                        len(crop_observations),
                        sum(item.candidate is not None for item in crop_observations),
                    )
                    if cancelled():
                        return finish("cancelled")
                    if accepted():
                        return finish("candidate_found")
                    if self.perception is not None:
                        if model_calls >= self.limits.max_model_calls:
                            return finish("model_budget_exhausted")
                        model_calls += 1
                        try:
                            text = self.perception.read_crop(crop, cancel_event=cancel_event)
                            if text is not None and (not isinstance(text, str) or len(text) > 32):
                                raise ValueError("invalid transcription")
                        except ValueError:
                            return finish("invalid_action")
                        except Exception:
                            return finish("planner_error")
                        evidence[-1] = SearchEvidence(
                            image_calls, current_camera, view, crop_observations, crop_box, text
                        )
                        if cancelled():
                            return finish("cancelled")
                        if text is not None:
                            numbers = set(parse_ocr_text(text))
                            crop_numbers = {
                                item.number
                                for item in self._selected_candidates(
                                    crop_observations,
                                    tuple(item.identifier for item in crop_observations),
                                )
                            }
                            if len(numbers) == 1 and numbers.issubset(crop_numbers):
                                crop_agreements += 1
                            else:
                                crop_disagreements += 1
                        logger.info(
                            "Guided crop read: image=%s readable=%s agreements=%s disagreements=%s",
                            image_calls,
                            text is not None,
                            crop_agreements,
                            crop_disagreements,
                        )
                    zoom = zoom_view(view, image, region)
                    zooms.append((current_camera, zoom))
            queue.extendleft(reversed(zooms))
            queue.extend(neighbor_views)
            if model_calls >= self.limits.max_model_calls:
                return finish("model_budget_exhausted")
        return finish("search_complete" if usable_images else "image_unavailable")
