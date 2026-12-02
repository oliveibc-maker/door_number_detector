"""Street-scale capture: FOV 20 tiles across the facade band from every nearby panorama.

For each workbook row, finds the panoramas within 45 m with free metadata requests,
then fetches tiles at headings −45° to +45° around the bearing to the target (both
road sides when the camera is within 6 m), at pitches 0 and 12. Each tile is read by
the chosen reader and stored with its camera, so `core.street_eval`, `core.ocr_eval`
and `core.replay` can work on it offline. Without --confirm-spend no Street View
client or reader is created. The output must be outside the repository. Labels are
stored for scoring but never printed.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

from door_number_detector.core.capture import (
    _MANUAL_CATEGORIES,
    IMAGE_COST_EUR,
    _atomic_write_manifest,
    _camera_record,
    _ocr_records,
    _outside_repository,
    _valid_rows,
)
from door_number_detector.core.config import Config
from door_number_detector.core.controlled import SearchPlan, initial_views
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
from door_number_detector.core.guided import GuidedSearch, GuidedView
from door_number_detector.core.ocr import DoorNumberOCR, OCRSettings
from door_number_detector.core.ocr_backends import READERS, VLM_READERS, build_reader
from door_number_detector.core.panoramas import MAX_PANORAMAS, Panorama, discover_panoramas
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.sources import read_excel_any

TILE_FOV = 20
TILE_OFFSETS = (0, -15, 15, -30, 30, -45, 45)
TILE_PITCHES = (0, 12)
# Wide tiles for the door inventory: they reach from the door tops down to the ground.
DOOR_FOV = 40
DOOR_PITCH = -5
DOOR_OFFSETS = (-40, 0, 40)
NEAR_CAMERA_M = 6.0
MAX_IMAGES_PER_ADDRESS = 70
MAX_ADDRESSES = 500


def tile_views(
    camera: CameraPosition,
    latitude: float,
    longitude: float,
    *,
    fov: int = TILE_FOV,
    offsets=TILE_OFFSETS,
    pitches=TILE_PITCHES,
    near_camera_m: float = NEAR_CAMERA_M,
) -> list[GuidedView]:
    """Facade-band tiles from one camera: 14 for a far camera, 28 for a near one."""
    target = CameraPosition(latitude, longitude, None, False)
    plan = SearchPlan(
        tile_fov=fov, tile_offsets=offsets, tile_pitches=pitches, near_camera_m=near_camera_m
    )
    return initial_views(camera, target, plan)


def door_views(road_bearing: float) -> list[GuidedView]:
    """Wide door tiles: three headings around each road-perpendicular bearing."""
    return [
        GuidedView((road_bearing + side + offset) % 360, DOOR_PITCH, DOOR_FOV)
        for side in (90, -90)
        for offset in DOOR_OFFSETS
    ]


def capture_plan(
    panoramas: list[Panorama], latitude: float, longitude: float, **options
) -> list[tuple[CameraPosition, GuidedView]]:
    return [
        (panorama.camera, view)
        for panorama in panoramas
        for view in tile_views(panorama.camera, latitude, longitude, **options)
    ]


def capture_street_set(
    dataframe: pd.DataFrame,
    output_dir: str | Path,
    *,
    street_view,
    ocr_service,
    max_addresses: int,
    max_images_per_address: int = MAX_IMAGES_PER_ADDRESS,
    max_panoramas: int = MAX_PANORAMAS,
) -> dict[str, object]:
    if not 1 <= max_addresses <= MAX_ADDRESSES:
        raise ValueError(f"max_addresses must be between 1 and {MAX_ADDRESSES}")
    if not 1 <= max_images_per_address <= 200:
        raise ValueError("max_images_per_address must be between 1 and 200")
    root = _outside_repository(Path(output_dir))
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("version") != 1 or not isinstance(manifest.get("cases"), list):
            raise ValueError("existing manifest has an unsupported format")
        cases = manifest["cases"]
    else:
        cases = []
    existing_ids = {case["id"] for case in cases}
    _atomic_write_manifest(manifest_path, cases)

    rows = _valid_rows(dataframe, max_addresses)
    totals = {
        "skipped_existing": 0,
        "no_imagery": 0,
        "panoramas": 0,
        "image_attempts": 0,
        "images_saved": 0,
        "fetch_errors": 0,
        "reader_errors": 0,
    }
    metadata_before = street_view.get_call_counts()[1]
    for row_number, row in enumerate(rows, start=1):
        case_id = f"c{row_number:04d}"
        if case_id in existing_ids:
            totals["skipped_existing"] += 1
            continue
        latitude = float(str(row["LATITUDE"]))
        longitude = float(str(row["LONGITUDE"]))
        panoramas = discover_panoramas(
            street_view, latitude, longitude, max_panoramas=max_panoramas
        )
        if not panoramas:
            totals["no_imagery"] += 1
            continue
        totals["panoramas"] += len(panoramas)
        frames: list[dict[str, object]] = []
        seen: set[tuple[object, ...]] = set()
        attempts = saved = 0
        for camera, view in capture_plan(panoramas, latitude, longitude):
            if attempts >= max_images_per_address:
                break
            key = GuidedSearch._view_key(camera, view)
            if key in seen:
                continue
            seen.add(key)
            attempts += 1
            try:
                image = street_view.get_image(
                    camera, heading=view.heading, pitch=view.pitch, fov=view.fov
                )
            except Exception:
                totals["fetch_errors"] += 1
                continue
            if image is None:
                continue
            saved += 1
            relative_path = Path("cases") / case_id / f"{saved:03d}.png"
            image_path = root / relative_path
            image_path.parent.mkdir(parents=True, exist_ok=True)
            image.save(image_path, format="PNG", optimize=True)
            try:
                readings = ocr_service.extract_observations(image)
            except Exception:
                readings = []
                totals["reader_errors"] += 1
            frames.append(
                {
                    "camera": _camera_record(camera),
                    "heading": view.heading,
                    "pitch": view.pitch,
                    "fov": view.fov,
                    "image": relative_path.as_posix(),
                    "ocr": _ocr_records(readings),
                }
            )
        totals["image_attempts"] += attempts
        totals["images_saved"] += saved
        nearest = panoramas[0].camera
        label_value = row.get("NOME_COMPLETO_PORTA", "")
        label = "" if pd.isna(label_value) else str(label_value).strip()
        manual_category = str(row.get("MANUAL_CATEGORY", "")).strip().lower()
        category = manual_category if manual_category in _MANUAL_CATEGORIES else "registry"
        if category in {"visible", "registry"} and len(parse_ocr_text(label)) != 1:
            category = "uncertain"
        cases.append(
            {
                "id": case_id,
                "category": category,
                "label": label,
                "heading": StreetViewFetcher.heading_to_target(nearest, latitude, longitude),
                "target_latitude": latitude,
                "target_longitude": longitude,
                "camera": _camera_record(nearest),
                "neighbors": [_camera_record(item.camera) for item in panoramas[1:]],
                "panorama_distances_m": [round(item.distance_m, 1) for item in panoramas],
                "frames": frames,
            }
        )
        existing_ids.add(case_id)
        _atomic_write_manifest(manifest_path, cases)

    result: dict[str, object] = {
        "rows_selected": len(rows),
        "cases_captured": len(existing_ids),
        "metadata_calls": max(0, street_view.get_call_counts()[1] - metadata_before),
        "estimated_image_cost_eur": round(totals["image_attempts"] * IMAGE_COST_EUR, 4),
    }
    result |= totals
    usage = getattr(getattr(ocr_service, "reader", None), "usage", None)
    if usage is not None:
        result |= usage.as_dict()
    return result


class _NoReading:
    """Stands in for the OCR service when the images are read on another machine."""

    def extract_observations(self, image):
        return []


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-addresses", type=int, required=True)
    parser.add_argument("--max-images-per-address", type=int, default=MAX_IMAGES_PER_ADDRESS)
    parser.add_argument("--max-panoramas", type=int, default=MAX_PANORAMAS)
    parser.add_argument("--reader", choices=READERS, default="gemini")
    parser.add_argument("--model", help="model identifier for a vision-language reader")
    parser.add_argument("--model-url", help="loopback chat-completions URL for --reader localvlm")
    parser.add_argument("--model-dir", type=Path, help="for --reader ppocrv5 or florence2")
    parser.add_argument(
        "--skip-reading",
        action="store_true",
        help="store the images only; core.street_transfer reads them on another machine",
    )
    parser.add_argument("--confirm-spend", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.max_addresses <= MAX_ADDRESSES:
        parser.error(f"--max-addresses must be between 1 and {MAX_ADDRESSES}")
    if not 1 <= args.max_images_per_address <= 200:
        parser.error("--max-images-per-address must be between 1 and 200")
    if not 1 <= args.max_panoramas <= 10:
        parser.error("--max-panoramas must be between 1 and 10")
    try:
        output_dir = _outside_repository(args.output)
        dataframe = read_excel_any(args.workbook)
        rows = _valid_rows(dataframe, args.max_addresses)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not args.confirm_spend:
        print(
            json.dumps(
                {
                    "rows_to_capture": len(rows),
                    "max_images_per_address": args.max_images_per_address,
                    "max_panoramas": args.max_panoramas,
                    "reader": None if args.skip_reading else args.reader,
                    "max_image_cost_eur": round(
                        len(rows) * args.max_images_per_address * IMAGE_COST_EUR, 4
                    ),
                    "confirmation_required": True,
                },
                indent=2,
            )
        )
        return 0
    config = Config()
    if args.skip_reading:
        ocr_service: _NoReading | DoorNumberOCR = _NoReading()
    else:
        try:
            reader = build_reader(
                args.reader,
                args.model_dir,
                model=args.model,
                model_url=args.model_url,
                config=config,
            )
        except ValueError as exc:
            parser.error(str(exc))
        # Vision-language readers see the tile once at its native size; OCR readers keep
        # the production 2x scan.
        settings = OCRSettings(upscale=1) if args.reader in VLM_READERS else OCRSettings()
        ocr_service = DoorNumberOCR(reader=reader, settings=settings)
    street_view = StreetViewFetcher(
        config.google_api_key, size=config.street_view_size, https_proxy=config.https_proxy
    )
    summary = capture_street_set(
        dataframe,
        output_dir,
        street_view=street_view,
        ocr_service=ocr_service,
        max_addresses=args.max_addresses,
        max_images_per_address=args.max_images_per_address,
        max_panoramas=args.max_panoramas,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
