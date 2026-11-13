"""Fixed zoom-grid capture for cases in an existing evaluation manifest.

Reuses each case's recorded camera, so no metadata calls are made. Without
--confirm-spend no Street View client is created. Labels are never printed.
"""

import argparse
import json
from pathlib import Path

from door_number_detector.core.capture import (
    IMAGE_COST_EUR,
    _atomic_write_manifest,
    _camera_record,
    _outside_repository,
)
from door_number_detector.core.config import Config
from door_number_detector.core.controlled import SearchPlan, initial_views
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
from door_number_detector.core.guided import GuidedView
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.replay import _LABELLED_CATEGORIES, _camera, _captured_numbers

GRID_OFFSETS = (-30, -20, -10, 0, 10, 20, 30)
GRID_PITCHES = (0, 10)
GRID_FOV = 15


def grid_views(case, *, fov=GRID_FOV, offsets=GRID_OFFSETS, pitches=GRID_PITCHES):
    camera = _camera(case["camera"])
    target = CameraPosition(case["target_latitude"], case["target_longitude"], None, False)
    bases = [
        view.heading
        for view in initial_views(camera, target, SearchPlan(tile_offsets=(0,), tile_pitches=(0,)))
    ]
    return camera, [
        GuidedView((base + offset) % 360, pitch, fov)
        for pitch in pitches
        for offset in offsets
        for base in bases
    ]


def select_cases(cases, *, only_unread):
    selected = []
    for case in cases:
        if case.get("target_latitude") is None or case.get("target_longitude") is None:
            continue
        if only_unread:
            labels = (
                parse_ocr_text(case.get("label") or "")
                if case["category"] in _LABELLED_CATEGORIES
                else []
            )
            if len(labels) != 1 or labels[0] in _captured_numbers(case):
                continue
        selected.append(case)
    return selected


def capture_grid(cases, output_dir, *, street_view, max_images_per_case):
    root = _outside_repository(Path(output_dir))
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / "manifest.json"
    captured = []
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("version") != 1 or not isinstance(manifest.get("cases"), list):
            raise ValueError("existing manifest has an unsupported format")
        captured = manifest["cases"]
    done = {case["id"] for case in captured}
    totals: dict[str, int | float] = {
        "cases_captured": 0,
        "skipped_existing": 0,
        "image_attempts": 0,
        "images_saved": 0,
        "fetch_errors": 0,
    }
    for case in cases:
        if case["id"] in done:
            totals["skipped_existing"] += 1
            continue
        camera, views = grid_views(case)
        frames: list[dict[str, object]] = []
        for view in views[:max_images_per_case]:
            totals["image_attempts"] += 1
            try:
                image = street_view.get_image(
                    camera, heading=view.heading, pitch=view.pitch, fov=view.fov
                )
            except Exception:
                image = None
            if image is None:
                totals["fetch_errors"] += 1
                continue
            relative_path = Path("cases") / case["id"] / f"{len(frames) + 1:03d}.png"
            (root / relative_path).parent.mkdir(parents=True, exist_ok=True)
            image.save(root / relative_path, format="PNG", optimize=True)
            totals["images_saved"] += 1
            frames.append(
                {
                    "camera": _camera_record(camera),
                    "heading": view.heading,
                    "pitch": view.pitch,
                    "fov": view.fov,
                    "image": relative_path.as_posix(),
                }
            )
        if frames:
            captured.append(
                {
                    key: case[key]
                    for key in (
                        "id",
                        "category",
                        "label",
                        "heading",
                        "target_latitude",
                        "target_longitude",
                        "camera",
                    )
                    if key in case
                }
                | {"frames": frames}
            )
            done.add(case["id"])
            totals["cases_captured"] += 1
            _atomic_write_manifest(manifest_path, captured)
    totals["estimated_image_cost_eur"] = round(totals["image_attempts"] * IMAGE_COST_EUR, 4)
    return totals


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--only-unread", action="store_true")
    parser.add_argument("--max-images-per-case", type=int, default=28)
    parser.add_argument("--confirm-spend", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.max_images_per_case <= 40:
        parser.error("--max-images-per-case must be between 1 and 40")
    try:
        output_dir = _outside_repository(args.output)
        if output_dir == args.source_manifest.expanduser().resolve().parent:
            raise ValueError("output must differ from the source manifest directory")
        manifest = json.loads(args.source_manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if manifest.get("version") != 1 or not isinstance(manifest.get("cases"), list):
        parser.error("expected a version 1 manifest")
    cases = select_cases(manifest["cases"], only_unread=args.only_unread)
    planned = sum(min(len(grid_views(case)[1]), args.max_images_per_case) for case in cases)
    if not args.confirm_spend:
        print(
            json.dumps(
                {
                    "cases_selected": len(cases),
                    "max_images": planned,
                    "max_image_cost_eur": round(planned * IMAGE_COST_EUR, 4),
                    "confirmation_required": True,
                },
                indent=2,
            )
        )
        return 0
    config = Config()
    street_view = StreetViewFetcher(
        config.google_api_key,
        size=config.street_view_size,
        https_proxy=config.https_proxy,
    )
    summary = capture_grid(
        cases,
        output_dir,
        street_view=street_view,
        max_images_per_case=args.max_images_per_case,
    )
    print(json.dumps({"cases_selected": len(cases)} | summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
