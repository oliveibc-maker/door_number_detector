"""Explicit-coverage offline replay; never constructs a live Street View client."""

import argparse
import hashlib
import json
import math
import re
import statistics
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from PIL import Image

from door_number_detector.core.candidate_selection import AgreementSelector, CandidateSelector
from door_number_detector.core.controlled import ControlledSearch, SearchPlan
from door_number_detector.core.google_street_view import (
    CameraPosition,
    PanoramaNeighbor,
    StreetViewFetcher,
)
from door_number_detector.core.guided import GuidedSearch, GuidedView, SearchLimits, _normalized_box
from door_number_detector.core.ocr import DoorNumberOCR, OCRReading
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.perception import LocalHTTPPerception

_LABELLED_CATEGORIES = frozenset({"visible", "registry"})
# What a stored frame was captured for; a frame without a task is a number tile.
NUMBER_TASK = "number"
DOOR_TASK = "doors"
_DEFAULT_PLAN = SearchPlan()
_OFF_AXIS_DEGREES = 30


class ReplayCoverageError(ValueError):
    pass


def _readings(records):
    readings = []
    for record in records:
        text = record["text"]
        confidence = record["confidence"]
        if not isinstance(text, str) or not text.strip() or len(text) > 512:
            raise ValueError("invalid replay OCR text")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ValueError("invalid replay OCR confidence")
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("invalid replay OCR confidence")
        readings.append(
            OCRReading(
                text, confidence, _normalized_box(record["box"]), tuple(parse_ocr_text(text))
            )
        )
    return readings


def _camera(record):
    latitude, longitude = record["latitude"], record["longitude"]
    if any(
        isinstance(axis, bool) or not isinstance(axis, (int, float))
        for axis in (latitude, longitude)
    ):
        raise ValueError("invalid replay camera")
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("invalid replay camera")
    road_heading = record.get("road_heading")
    if road_heading is not None and (
        isinstance(road_heading, bool)
        or not isinstance(road_heading, (int, float))
        or not math.isfinite(road_heading)
        or not 0 <= road_heading < 360
    ):
        raise ValueError("invalid replay road heading")
    date = record.get("date")
    return CameraPosition(
        latitude,
        longitude,
        road_heading,
        False,
        record.get("pano_id"),
        date if isinstance(date, str) and len(date) <= 10 else None,
    )


def number_frames(frames):
    """The frames whose readings are numbers; wide door tiles of street captures are not."""
    return [frame for frame in frames if frame.get("task", NUMBER_TASK) == NUMBER_TASK]


def _fingerprint(image):
    return image.size, hashlib.sha256(image.tobytes()).digest()


class ReplayScene:
    def __init__(
        self,
        case,
        *,
        base_dir: Path,
        allow_image_files=False,
        view_tolerance_degrees=0,
    ):
        if not math.isfinite(view_tolerance_degrees) or not 0 <= view_tolerance_degrees <= 180:
            raise ValueError("view tolerance must be in [0, 180]")
        self.view_tolerance_degrees = view_tolerance_degrees
        self.camera = _camera(case["camera"])
        self.frames = {}
        self.images: dict[tuple[object, ...], Image.Image] = {}
        self.crop_records: dict[tuple[object, ...], dict] = {}
        self.image_calls = 0
        self.metadata_calls = 0
        self.missing: list[str] = []
        frames = case["frames"]
        if isinstance(frames, list):
            frames = number_frames(frames)
        if not isinstance(frames, list) or not 1 <= len(frames) <= 128:
            raise ValueError("replay requires 1 to 128 frames per case")
        for index, frame in enumerate(frames):
            camera = _camera(frame["camera"]) if "camera" in frame else self.camera
            view = GuidedView(frame["heading"], frame.get("pitch", 0), frame.get("fov", 90))
            if not all(math.isfinite(value) for value in (view.heading, view.pitch, view.fov)):
                raise ValueError("invalid replay view")
            if (
                not 0 <= view.heading < 360
                or not -90 <= view.pitch <= 90
                or not 10 <= view.fov <= 120
            ):
                raise ValueError("invalid replay view")
            if "image" in frame:
                if not allow_image_files:
                    raise ValueError("image-file replay requires explicit permission")
                image_path = (base_dir / frame["image"]).resolve()
                if (
                    not image_path.is_relative_to(base_dir.resolve())
                    or image_path.stat().st_size > 4 * 1024 * 1024
                ):
                    raise ValueError("replay image is outside fixture directory or too large")
                with Image.open(image_path) as source:
                    if max(source.size) > 2048:
                        raise ValueError("replay image dimensions exceed limit")
                    image = source.convert("RGB")
            else:
                size = frame.get("size", [100, 100])
                if len(size) != 2 or any(
                    isinstance(axis, bool) or not isinstance(axis, int) or not 1 <= axis <= 2048
                    for axis in size
                ):
                    raise ValueError("invalid synthetic image size")
                image = Image.new("RGB", tuple(size), (100, 120, 140))
            image.info["replay_frame"] = index
            key = GuidedSearch._view_key(camera, view)
            if key in self.images:
                raise ValueError("duplicate replay view")
            self.images[key] = image
            self.frames[index] = frame
            for crop in frame.get("crops", []):
                left, top, width, height = _normalized_box(crop["box"])
                pixels = (
                    round(left * image.width),
                    round(top * image.height),
                    round((left + width) * image.width),
                    round((top + height) * image.height),
                )
                crop_key = (index, _fingerprint(image.crop(pixels)))
                if crop_key in self.crop_records:
                    raise ValueError("ambiguous replay crop pixels")
                self.crop_records[crop_key] = crop
        self.neighbors = (
            [_camera(record) for record in case["neighbors"]] if "neighbors" in case else None
        )

    def _missing(self, kind):
        self.missing.append(kind)
        raise ReplayCoverageError("requested operation is not covered by the replay")

    def get_image(self, camera, *, heading, pitch, fov):
        self.image_calls += 1
        key = GuidedSearch._view_key(camera, GuidedView(heading, pitch, fov))
        image = self.images.get(key)
        if image is None and self.view_tolerance_degrees > 0:
            camera_key = key[:-3]
            candidates = []
            for stored_key, stored_image in self.images.items():
                if stored_key[:-3] != camera_key or stored_key[-1] != fov:
                    continue
                heading_delta = abs((stored_key[-3] - heading + 180) % 360 - 180)
                pitch_delta = abs(stored_key[-2] - pitch)
                if (
                    heading_delta <= self.view_tolerance_degrees
                    and pitch_delta <= self.view_tolerance_degrees
                ):
                    candidates.append((heading_delta + pitch_delta, stored_key, stored_image))
            if candidates:
                image = min(candidates, key=lambda item: (item[0], item[1]))[2]
        if image is None:
            return self._missing("view")
        return image.copy()

    def get_call_counts(self):
        return self.image_calls, self.metadata_calls

    def find_neighbor_cameras(self, camera, *, heading, max_probes, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            return []
        if self.neighbors is None:
            return self._missing("neighbors")
        self.metadata_calls += max_probes
        return [
            PanoramaNeighbor(neighbor, StreetViewFetcher.distance_m(camera, neighbor), 0)
            for neighbor in self.neighbors[:max_probes]
            if neighbor.pano_id != camera.pano_id
        ]

    def extract_observations(self, image):
        frame = self.frames[image.info["replay_frame"]]
        if "ocr" not in frame:
            return self._missing("ocr")
        return _readings(frame["ocr"])

    def _crop(self, image):
        record = self.crop_records.get((image.info["replay_frame"], _fingerprint(image)))
        return record if record is not None else self._missing("crop")

    def extract_crop_observations(self, image):
        record = self._crop(image)
        if "ocr" not in record:
            return self._missing("crop_ocr")
        return _readings(record["ocr"])

    def locate_regions(self, image, *, cancel_event=None):
        frame = self.frames[image.info["replay_frame"]]
        if "regions" not in frame:
            return self._missing("regions")
        return tuple(_normalized_box(box) for box in frame["regions"])

    def read_crop(self, image, *, cancel_event=None):
        record = self._crop(image)
        if "transcription" not in record:
            return self._missing("transcription")
        return record["transcription"]


def run_case(
    case,
    *,
    base_dir=Path("."),
    threshold=99,
    limits=None,
    allow_image_files=False,
    ocr=None,
    perception=None,
    perception_mode="recorded",
    plan=None,
    min_agreeing_views=2,
    single_view_confidence=99,
    view_tolerance_degrees=0,
    diagnostics=False,
):
    case_id = case["id"]
    if not isinstance(case_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case_id) is None:
        raise ValueError("replay IDs must be sanitized identifiers")
    category = case["category"]
    if category not in {*_LABELLED_CATEGORIES, "uncertain", "no_number_visible", "no_building"}:
        raise ValueError("invalid replay category")
    if perception_mode not in {"recorded", "ocr"}:
        raise ValueError("invalid replay perception mode")
    label = case.get("label")
    labelled = category in _LABELLED_CATEGORIES
    if labelled and (not isinstance(label, str) or not label.strip()):
        raise ValueError("visible cases require a manual label")
    if labelled:
        labels = parse_ocr_text(label)
        if len(labels) != 1:
            raise ValueError("visible cases require one unambiguous manual label")
        label = labels[0]
    scene = ReplayScene(
        {key: value for key, value in case.items() if key != "label"},
        base_dir=base_dir,
        allow_image_files=allow_image_files,
        view_tolerance_degrees=view_tolerance_degrees,
    )
    selector: CandidateSelector
    if perception_mode == "ocr":
        selector = AgreementSelector(
            threshold,
            min_views=min_agreeing_views,
            single_view_confidence=single_view_confidence,
        )
        search = ControlledSearch(
            scene,
            ocr if ocr is not None else scene,
            None,
            selector,
            limits=limits or SearchLimits(),
            plan=plan or SearchPlan(),
        )
    else:
        selector = CandidateSelector(threshold)
        search = ControlledSearch(
            scene,
            ocr if ocr is not None else scene,
            perception if perception is not None else scene,
            selector,
            limits=limits or SearchLimits(),
        )
    started = time.perf_counter()
    result = search.run(
        scene.camera,
        initial_heading=case["heading"],
        initial_pitch=case.get("pitch", 0),
        initial_alternative_heading=case.get("alternative_heading"),
        target_latitude=case.get("target_latitude"),
        target_longitude=case.get("target_longitude"),
    )
    decision = selector.select(list(result.candidates))
    failed = result.stop_reason in {"image_error", "ocr_error", "planner_error", "invalid_action"}
    prediction = (
        decision.candidate.number
        if decision is not None and decision.accepted and not failed
        else None
    )
    covered = not scene.missing
    report = {
        "id": case_id,
        "category": category,
        "covered": covered,
        "missing_operations": sorted(set(scene.missing)),
        "stop_reason": result.stop_reason,
        "correct": prediction == label if covered and labelled else None,
        "wrong": (prediction is not None and prediction != label) if covered and labelled else None,
        "accepted": prediction is not None,
        "negative_accepted": covered and category == "no_building" and prediction is not None,
        "image_attempts": result.image_calls,
        "billed_image_calls": 0,
        "model_attempts": result.model_calls,
        "crop_agreements": result.crop_agreements,
        "crop_disagreements": result.crop_disagreements,
        "seconds": time.perf_counter() - started,
    }
    if diagnostics:
        found = _diagnose(case, label if labelled else None, result, decision, prediction, selector)
        report["diagnostics"] = found
        found["outcome"] = _outcome(report, found, label, prediction)
    return report


def _numbers_read(observations, *, compose):
    numbers = {item.candidate.number for item in observations if item.candidate is not None}
    if compose:
        identifiers = tuple(item.identifier for item in observations)
        numbers.update(
            item.number for item in GuidedSearch._selected_candidates(observations, identifiers)
        )
    return numbers


def _captured_numbers(case):
    numbers = set()
    for frame in case["frames"]:
        records = [frame.get("ocr", [])] + [crop.get("ocr", []) for crop in frame.get("crops", [])]
        for record in records:
            observations = GuidedSearch._observations_from_readings(0, _readings(record))
            numbers |= _numbers_read(observations, compose=True)
    return numbers


def _diagnose(case, label, result, decision, prediction, selector):
    """Count-only evidence about one case; never includes numbers, text or coordinates."""
    candidates = list(result.candidates)
    found: dict[str, object] = {}
    if label is not None:
        label_confidences = [item.confidence for item in candidates if item.number == label]
        found["label_in_capture"] = label in _captured_numbers(case)
        found["label_in_search"] = bool(label_confidences)
        found["label_best_confidence"] = max(label_confidences, default=None)
    if decision is None:
        return found
    chosen = decision.candidate.number
    readings = [item for item in candidates if item.number == chosen]
    supporting = [
        item
        for item in result.evidence
        if chosen in _numbers_read(item.observations, compose=item.crop_box is not None)
    ]
    offsets = []
    target_latitude = case.get("target_latitude")
    target_longitude = case.get("target_longitude")
    if target_latitude is not None and target_longitude is not None:
        for item in supporting:
            bearing = StreetViewFetcher.heading_to_target(
                item.camera, target_latitude, target_longitude
            )
            offsets.append(abs(GuidedSearch._heading_offset(item.view.heading, bearing)))
    offset = min(offsets) if offsets else None
    support = sum(item.confidence >= selector.confidence_threshold for item in readings)
    found["chosen"] = {
        "support": support,
        "max_confidence": max(item.confidence for item in readings),
        "distinct_cameras": len(
            {GuidedSearch._view_key(item.camera, item.view)[:-3] for item in supporting}
        ),
        "abs_heading_offset": None if offset is None else 5 * round(offset / 5),
    }
    if prediction is not None:
        if isinstance(selector, AgreementSelector):
            found["accept_path"] = "agreement" if support >= selector.min_views else "single_view"
        else:
            found["accept_path"] = "threshold"
    return found


def _outcome(report, found, label, prediction):
    if not report["covered"] or report["correct"] is None:
        return None
    if report["correct"]:
        return "correct"
    if report["wrong"]:
        if re.sub(r"[A-Z]+$", "", prediction) == re.sub(r"[A-Z]+$", "", label):
            return "suffix"
        offset = found["chosen"]["abs_heading_offset"]
        if offset is not None and offset > _OFF_AXIS_DEGREES:
            return "off_axis"
        return "other"
    if not found["label_in_capture"]:
        return "label_not_in_capture"
    if not found["label_in_search"]:
        return "label_not_in_search"
    return "label_not_accepted"


def _percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _summarize(reports):
    categories = {}
    for category in sorted({report["category"] for report in reports}):
        group = [report for report in reports if report["category"] == category]
        labelled = category in _LABELLED_CATEGORIES
        scored = [report for report in group if report["correct"] is not None]
        scored_reports = scored if labelled else group
        accepted = sum(report["accepted"] for report in scored_reports)
        wrong = sum(report["wrong"] is True for report in scored)
        correct = sum(report["correct"] is True for report in scored)
        image_attempts = [report["image_attempts"] for report in group]
        categories[category] = {
            "cases": len(group),
            "covered": sum(report["covered"] for report in group),
            "correct": correct if labelled else None,
            "wrong": wrong if labelled else None,
            "accepted": accepted,
            "abstained": sum(not report["accepted"] for report in group if report["covered"]),
            "wrong_share_of_accepted": wrong / accepted if labelled and accepted else None,
            "negative_accepted": sum(report["negative_accepted"] for report in group),
            "images_p50": statistics.median(image_attempts),
            "images_p90": _percentile(image_attempts, 0.9),
        }
    labelled_reports = [report for report in reports if report["correct"] is not None]
    accepted_labelled = sum(report["accepted"] for report in labelled_reports)
    wrong_labelled = sum(report["wrong"] is True for report in labelled_reports)
    registry_reports = [
        report
        for report in reports
        if report["category"] == "registry" and report["correct"] is not None
    ]
    image_attempts = [report["image_attempts"] for report in reports]
    summary = {
        "covered": sum(report["covered"] for report in reports),
        "visible_evaluated": sum(report["category"] == "visible" for report in labelled_reports),
        "registry_evaluated": len(registry_reports),
        "registry_correct": sum(report["correct"] is True for report in registry_reports),
        "correct": sum(report["correct"] is True for report in labelled_reports),
        "wrong": wrong_labelled,
        "wrong_share_of_accepted": (
            wrong_labelled / accepted_labelled if accepted_labelled else None
        ),
        "negative_accepted": sum(report["negative_accepted"] for report in reports),
        "abstained": sum(not report["accepted"] for report in reports if report["covered"]),
        "median_seconds": statistics.median(report["seconds"] for report in reports),
        "images_p50": statistics.median(image_attempts),
        "images_p90": _percentile(image_attempts, 0.9),
        "image_attempts": sum(image_attempts),
        "billed_image_calls": 0,
        "by_category": categories,
    }
    diagnosed = [report for report in reports if "diagnostics" in report]
    if diagnosed:
        summary["diagnostics"] = _summarize_diagnostics(diagnosed)
    return summary


def _summarize_diagnostics(reports):
    found = [report["diagnostics"] for report in reports]
    accept_paths = Counter(
        f"{'correct' if item['outcome'] == 'correct' else 'wrong'}_{item['accept_path']}"
        for item in found
        if "accept_path" in item and item["outcome"] is not None
    )
    camera_counts = {
        outcome: dict(
            Counter(
                str(report["diagnostics"]["chosen"]["distinct_cameras"])
                for report in reports
                if report[outcome] is True and "chosen" in report["diagnostics"]
            )
        )
        for outcome in ("correct", "wrong")
    }
    wrong_kinds = {"suffix", "off_axis", "other"}
    return {
        "outcomes": dict(Counter(item["outcome"] for item in found if item["outcome"])),
        "label_in_capture": sum(item.get("label_in_capture") is True for item in found),
        "label_in_search": sum(item.get("label_in_search") is True for item in found),
        "accept_paths": dict(accept_paths),
        "distinct_camera_counts": camera_counts,
        "not_accepted_label_confidences": sorted(
            item["label_best_confidence"]
            for item in found
            if item["outcome"] == "label_not_accepted"
        ),
        "wrong_cases": [
            {
                "id": report["id"],
                "kind": report["diagnostics"]["outcome"],
                "accept_path": report["diagnostics"].get("accept_path"),
                **report["diagnostics"]["chosen"],
                "label_in_search": report["diagnostics"]["label_in_search"],
            }
            for report in reports
            if report["diagnostics"]["outcome"] in wrong_kinds
        ],
    }


def _float_tuple(value):
    try:
        values = tuple(float(part.strip()) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a comma-separated list of numbers") from exc
    if not values or any(not math.isfinite(item) for item in values):
        raise argparse.ArgumentTypeError("expected one or more finite numbers")
    return values


def _single_view_confidence(value):
    if value.strip().lower() == "off":
        return None
    try:
        confidence = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected 1 to 100 or off") from exc
    if not 1 <= confidence <= 100:
        raise argparse.ArgumentTypeError("expected 1 to 100 or off")
    return confidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--confidence-threshold", type=int, default=99)
    parser.add_argument("--perception", choices=("recorded", "ocr"), default="recorded")
    parser.add_argument("--min-agreeing-views", type=int, default=2)
    parser.add_argument("--single-view-confidence", type=_single_view_confidence, default=99)
    parser.add_argument("--near-camera-meters", type=float, default=_DEFAULT_PLAN.near_camera_m)
    parser.add_argument("--tile-offsets", type=_float_tuple, default=_DEFAULT_PLAN.tile_offsets)
    parser.add_argument("--tile-pitches", type=_float_tuple, default=_DEFAULT_PLAN.tile_pitches)
    parser.add_argument("--tile-fov", type=int, default=_DEFAULT_PLAN.tile_fov)
    parser.add_argument(
        "--max-regions-per-view", type=int, default=_DEFAULT_PLAN.max_regions_per_view
    )
    parser.add_argument("--view-tolerance-degrees", type=float, default=0)
    parser.add_argument("--allow-image-files", action="store_true")
    parser.add_argument("--pixel-ocr", action="store_true")
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument("--diagnostics", action="store_true")
    parser.add_argument("--model-url")
    parser.add_argument("--model")
    parser.add_argument("--max-images", type=int, default=12)
    parser.add_argument("--max-model-calls", type=int, default=16)
    parser.add_argument("--max-panorama-moves", type=int, default=2)
    parser.add_argument("--max-metadata-discoveries", type=int, default=8)
    args = parser.parse_args(argv)
    if not 0 <= args.confidence_threshold <= 100:
        parser.error("confidence threshold must be between 0 and 100")
    if bool(args.model_url) != bool(args.model):
        parser.error("set both --model-url and --model")
    if args.perception == "ocr" and args.model_url:
        parser.error("--model-url cannot be used with --perception ocr")
    if not 1 <= args.min_agreeing_views:
        parser.error("--min-agreeing-views must be positive")
    if (
        not math.isfinite(args.view_tolerance_degrees)
        or not 0 <= args.view_tolerance_degrees <= 180
    ):
        parser.error("--view-tolerance-degrees must be in [0, 180]")
    try:
        limits = SearchLimits(
            args.max_images,
            args.max_model_calls,
            args.max_panorama_moves,
            args.max_metadata_discoveries,
        )
        plan = SearchPlan(
            tile_fov=args.tile_fov,
            tile_offsets=args.tile_offsets,
            tile_pitches=args.tile_pitches,
            near_camera_m=args.near_camera_meters,
            max_regions_per_view=args.max_regions_per_view,
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.manifest.stat().st_size > 8 * 1024 * 1024:
        parser.error("manifest exceeds 8 MiB")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    cases = manifest.get("cases")
    if manifest.get("version") != 1 or not isinstance(cases, list) or not 1 <= len(cases) <= 1000:
        parser.error("expected version 1 and 1 to 1000 cases")
    identifiers = [case["id"] for case in cases]
    if len(set(identifiers)) != len(identifiers):
        parser.error("duplicate case identifiers")
    perception = LocalHTTPPerception(args.model_url, args.model) if args.model_url else None
    ocr = DoorNumberOCR() if args.pixel_ocr else None
    try:
        reports = [
            run_case(
                case,
                base_dir=args.manifest.parent,
                threshold=args.confidence_threshold,
                limits=limits,
                allow_image_files=args.allow_image_files,
                ocr=ocr,
                perception=perception,
                perception_mode=args.perception,
                plan=plan,
                min_agreeing_views=args.min_agreeing_views,
                single_view_confidence=args.single_view_confidence,
                view_tolerance_degrees=args.view_tolerance_degrees,
                diagnostics=args.diagnostics,
            )
            for case in cases
        ]
    finally:
        if perception is not None:
            perception.close()
    configuration = {
        "confidence_threshold": args.confidence_threshold,
        "limits": asdict(limits),
        "perception": args.model or args.perception,
        "pixel_ocr": args.pixel_ocr,
        "view_tolerance_degrees": args.view_tolerance_degrees,
    }
    if args.perception == "ocr":
        configuration.update(
            min_agreeing_views=args.min_agreeing_views,
            single_view_confidence=(
                "off" if args.single_view_confidence is None else args.single_view_confidence
            ),
            search_plan=asdict(plan),
        )
    if args.diagnostics:
        configuration["diagnostics"] = True
    output = {"configuration": configuration, "summary": _summarize(reports)}
    if not args.summary_only:
        output["cases"] = reports
    print(json.dumps(output, indent=2))
    return 0 if all(report["covered"] for report in reports) else 2


if __name__ == "__main__":
    raise SystemExit(main())
