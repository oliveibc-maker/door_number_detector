"""Explicit-coverage offline replay; never constructs a live Street View client."""

import argparse
import hashlib
import json
import math
import re
import statistics
import time
from dataclasses import asdict
from pathlib import Path

from PIL import Image

from door_number_detector.core.candidate_selection import CandidateSelector
from door_number_detector.core.controlled import ControlledSearch
from door_number_detector.core.google_street_view import (
    CameraPosition,
    PanoramaNeighbor,
    StreetViewFetcher,
)
from door_number_detector.core.guided import GuidedSearch, GuidedView, SearchLimits, _normalized_box
from door_number_detector.core.ocr import DoorNumberOCR, OCRReading
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.perception import LocalHTTPPerception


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
    return CameraPosition(latitude, longitude, None, False, record.get("pano_id"))


def _fingerprint(image):
    return image.size, hashlib.sha256(image.tobytes()).digest()


class ReplayScene:
    def __init__(self, case, *, base_dir: Path, allow_image_files=False):
        self.camera = _camera(case["camera"])
        self.frames = {}
        self.images: dict[tuple[object, ...], Image.Image] = {}
        self.crop_records: dict[tuple[object, ...], dict] = {}
        self.image_calls = 0
        self.metadata_calls = 0
        self.missing: list[str] = []
        frames = case["frames"]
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
):
    case_id = case["id"]
    if not isinstance(case_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case_id) is None:
        raise ValueError("replay IDs must be sanitized identifiers")
    category = case["category"]
    if category not in {"visible", "uncertain", "no_number_visible", "no_building"}:
        raise ValueError("invalid replay category")
    label = case.get("label")
    if category == "visible" and (not isinstance(label, str) or not label.strip()):
        raise ValueError("visible cases require a manual label")
    if category == "visible":
        labels = parse_ocr_text(label)
        if len(labels) != 1:
            raise ValueError("visible cases require one unambiguous manual label")
        label = labels[0]
    scene = ReplayScene(case, base_dir=base_dir, allow_image_files=allow_image_files)
    selector = CandidateSelector(threshold)
    started = time.perf_counter()
    result = ControlledSearch(
        scene, ocr or scene, perception or scene, selector, limits=limits or SearchLimits()
    ).run(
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
    return {
        "id": case_id,
        "category": category,
        "covered": covered,
        "missing_operations": sorted(set(scene.missing)),
        "stop_reason": result.stop_reason,
        "correct": prediction == label if covered and category == "visible" else None,
        "wrong": (prediction is not None and prediction != label)
        if covered and category == "visible"
        else None,
        "accepted": prediction is not None,
        "negative_accepted": covered and category == "no_building" and prediction is not None,
        "image_attempts": result.image_calls,
        "billed_image_calls": 0,
        "model_attempts": result.model_calls,
        "crop_agreements": result.crop_agreements,
        "crop_disagreements": result.crop_disagreements,
        "seconds": time.perf_counter() - started,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--confidence-threshold", type=int, default=99)
    parser.add_argument("--allow-image-files", action="store_true")
    parser.add_argument("--pixel-ocr", action="store_true")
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
    try:
        limits = SearchLimits(
            args.max_images,
            args.max_model_calls,
            args.max_panorama_moves,
            args.max_metadata_discoveries,
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.manifest.stat().st_size > 8 * 1024 * 1024:
        parser.error("manifest exceeds 8 MiB")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if manifest.get("version") != 1 or not 1 <= len(manifest["cases"]) <= 1000:
        parser.error("expected version 1 and 1 to 1000 cases")
    identifiers = [case["id"] for case in manifest["cases"]]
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
            )
            for case in manifest["cases"]
        ]
    finally:
        if perception is not None:
            perception.close()
    comparable = [report for report in reports if report["correct"] is not None]
    print(
        json.dumps(
            {
                "configuration": {
                    "confidence_threshold": args.confidence_threshold,
                    "limits": asdict(limits),
                    "pixel_ocr": args.pixel_ocr,
                    "perception": args.model or "recorded",
                },
                "cases": reports,
                "summary": {
                    "covered": sum(report["covered"] for report in reports),
                    "visible_evaluated": len(comparable),
                    "correct": sum(report["correct"] for report in comparable),
                    "wrong": sum(report["wrong"] for report in comparable),
                    "negative_accepted": sum(report["negative_accepted"] for report in reports),
                    "abstained": sum(
                        not report["accepted"] for report in reports if report["covered"]
                    ),
                    "median_seconds": statistics.median(report["seconds"] for report in reports),
                    "image_attempts": sum(report["image_attempts"] for report in reports),
                    "billed_image_calls": 0,
                },
            },
            indent=2,
        )
    )
    return 0 if all(report["covered"] for report in reports) else 2


if __name__ == "__main__":
    raise SystemExit(main())
