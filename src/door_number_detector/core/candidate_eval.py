"""Offline scoring of Street View evidence restricted to nearby address numbers.

For each labelled case in a capture manifest, the candidates are the door numbers
of address points near the case's target (`core.address_points`). Each frame's
numbers come from the OCR recorded at capture time, or with `--rerun-ocr` from
OCR run again on the stored images. Rules choose among the candidates only, and
fall back to the address lookup. Output is counts only: never numbers, labels,
OCR text or coordinates. No network calls.
"""

import argparse
import json
import math
from pathlib import Path

from door_number_detector.core.address_points import AddressPoint, AddressPoints, lookup_number
from door_number_detector.core.guided import GuidedSearch
from door_number_detector.core.ocr_backends import READERS, build_reader
from door_number_detector.core.ocr_eval import stored_image_numbers
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.replay import _LABELLED_CATEGORIES, _readings, number_frames

RULES = (
    "lookup",
    "ocr_candidates",
    "ocr_candidates_2plus",
    "ocr_then_lookup",
    "ocr_2plus_then_lookup",
)


def recorded_frame_numbers(frame) -> dict[str, int]:
    """Best confidence (0-100) per number in one frame's recorded OCR and crop OCR."""
    best: dict[str, int] = {}
    records = [frame.get("ocr", [])] + [crop.get("ocr", []) for crop in frame.get("crops", [])]
    for record in records:
        observations = GuidedSearch._observations_from_readings(0, _readings(record))
        identifiers = tuple(item.identifier for item in observations)
        for candidate in GuidedSearch._selected_candidates(observations, identifiers):
            best[candidate.number] = max(best.get(candidate.number, 0), candidate.confidence)
    return best


def choose(
    points: list[AddressPoint],
    frames: list[dict[str, int]],
    *,
    min_confidence: int,
    min_frames: int,
) -> str | None:
    """The nearby number read in the most frames (ties: higher confidence, then nearer)."""
    order: dict[str, float] = {}
    for point in points:
        for number in point.numbers:
            order.setdefault(number, point.distance_m)
    support: dict[str, int] = {}
    best: dict[str, int] = {}
    for numbers in frames:
        for number, confidence in numbers.items():
            if number in order and confidence >= min_confidence:
                support[number] = support.get(number, 0) + 1
                best[number] = max(best.get(number, 0), confidence)
    eligible = [number for number, count in support.items() if count >= min_frames]
    if not eligible:
        return None
    return min(eligible, key=lambda number: (-support[number], -best[number], order[number]))


def decide(points, frames, *, min_confidence, max_distance_m, margin_m):
    lookup = lookup_number(points, max_distance_m=max_distance_m, margin_m=margin_m)
    single = choose(points, frames, min_confidence=min_confidence, min_frames=1)
    repeated = choose(points, frames, min_confidence=min_confidence, min_frames=2)
    return {
        "lookup": lookup,
        "ocr_candidates": single,
        "ocr_candidates_2plus": repeated,
        "ocr_then_lookup": single if single is not None else lookup,
        "ocr_2plus_then_lookup": repeated if repeated is not None else lookup,
    }


def _quantiles(values):
    if not values:
        return None
    ordered = sorted(values)
    return {
        name: ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]
        for name, fraction in (("p50", 0.5), ("p90", 0.9))
    }


def evaluate(cases, *, points, frame_numbers, radius_m, **rule_options):
    totals = {
        "cases": len(cases),
        "scored": 0,
        "cases_without_candidates": 0,
        "label_in_candidates": 0,
        "label_read": 0,
        "label_read_and_in_candidates": 0,
    }
    rules = {name: {"answered": 0, "correct": 0, "wrong": 0} for name in RULES}
    candidate_counts = []
    for case in cases:
        labels = (
            parse_ocr_text(case.get("label") or "")
            if case.get("category") in _LABELLED_CATEGORIES
            else []
        )
        if len(labels) != 1:
            continue
        label = labels[0]
        totals["scored"] += 1
        near = points.near(case["target_latitude"], case["target_longitude"], radius_m)
        candidates = {number for point in near for number in point.numbers}
        candidate_counts.append(len(candidates))
        totals["cases_without_candidates"] += not candidates
        frames = frame_numbers(case)
        read = any(label in numbers for numbers in frames)
        totals["label_in_candidates"] += label in candidates
        totals["label_read"] += read
        totals["label_read_and_in_candidates"] += read and label in candidates
        for name, answer in decide(near, frames, **rule_options).items():
            if answer is not None:
                rules[name]["answered"] += 1
                rules[name]["correct" if answer == label else "wrong"] += 1
    return totals | {"candidates_per_case": _quantiles(candidate_counts), "rules": rules}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--address-db", type=Path, required=True)
    parser.add_argument("--radius-m", type=float, default=30.0)
    parser.add_argument("--min-confidence", type=int, default=0)
    parser.add_argument("--lookup-max-distance-m", type=float, default=15.0)
    parser.add_argument("--lookup-margin-m", type=float, default=0.0)
    parser.add_argument("--rerun-ocr", action="store_true")
    parser.add_argument("--allow-image-files", action="store_true")
    parser.add_argument("--reader", choices=READERS, default="paddle")
    parser.add_argument("--model-dir", type=Path)
    args = parser.parse_args(argv)
    if not math.isfinite(args.radius_m) or not 1 <= args.radius_m <= 200:
        parser.error("--radius-m must be between 1 and 200")
    if not 0 <= args.min_confidence <= 100:
        parser.error("--min-confidence must be between 0 and 100")
    for value in (args.lookup_max_distance_m, args.lookup_margin_m):
        if not math.isfinite(value) or value < 0:
            parser.error("lookup distances must be finite and non-negative")
    if args.rerun_ocr and not args.allow_image_files:
        parser.error("--rerun-ocr requires --allow-image-files")
    if not args.rerun_ocr and (args.reader != "paddle" or args.model_dir is not None):
        parser.error("--reader and --model-dir apply only with --rerun-ocr")
    if args.manifest.stat().st_size > 8 * 1024 * 1024:
        parser.error("manifest exceeds 8 MiB")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    cases = manifest.get("cases")
    if manifest.get("version") != 1 or not isinstance(cases, list) or not 1 <= len(cases) <= 1000:
        parser.error("expected version 1 and 1 to 1000 cases")
    if args.rerun_ocr:
        from door_number_detector.core.ocr import DoorNumberOCR

        try:
            ocr = DoorNumberOCR(reader=build_reader(args.reader, args.model_dir))
        except ValueError as exc:
            parser.error(str(exc))

        def frame_numbers(case):
            return stored_image_numbers(case, base_dir=args.manifest.parent, ocr=ocr)

    else:
        if any(
            "ocr" not in frame for case in cases for frame in number_frames(case.get("frames", []))
        ):
            parser.error("frames lack recorded OCR; use --rerun-ocr --allow-image-files")

        def frame_numbers(case):
            return [recorded_frame_numbers(frame) for frame in number_frames(case["frames"])]

    try:
        points = AddressPoints(args.address_db)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        summary = evaluate(
            cases,
            points=points,
            frame_numbers=frame_numbers,
            radius_m=args.radius_m,
            min_confidence=args.min_confidence,
            max_distance_m=args.lookup_max_distance_m,
            margin_m=args.lookup_margin_m,
        )
    finally:
        points.close()
    print(
        json.dumps(
            {
                "configuration": {
                    "radius_m": args.radius_m,
                    "min_confidence": args.min_confidence,
                    "lookup_max_distance_m": args.lookup_max_distance_m,
                    "lookup_margin_m": args.lookup_margin_m,
                    "ocr": "rerun" if args.rerun_ocr else "recorded",
                    "reader": args.reader if args.rerun_ocr else None,
                },
                "summary": summary,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
