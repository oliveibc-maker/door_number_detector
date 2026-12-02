"""Street-scale capture: FOV 20 tiles across the facade band from every nearby panorama.

For each workbook row, finds the panoramas within 45 m with free metadata requests,
then fetches number tiles at headings −45° to +45° around the bearing to the target
(both road sides when the camera is within 6 m), at pitches 0 and 12. With --doors it
also fetches wide door tiles (FOV 40, pitch −5) from every panorama on the road, three
headings per side around the road-perpendicular bearing; --doors-only --manifest adds
those to an existing capture without fetching the number tiles again. Each tile is read
by the chosen reader and stored with its camera, so `core.street_eval`, `core.ocr_eval`
and `core.replay` can work on it offline. Without --confirm-spend no Street View
client or reader is created. The output must be outside the repository. Labels are
stored for scoring but never printed.
"""

import argparse
import json
import re
from collections.abc import Callable, Sequence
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
from door_number_detector.core.replay import DOOR_TASK, NUMBER_TASK, _camera
from door_number_detector.core.sources import read_excel_any
from door_number_detector.core.street_model import case_cameras, road_scene
from door_number_detector.core.vlm_reader import bgr_array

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
DOOR_TILES_PER_PANORAMA = 2 * len(DOOR_OFFSETS)
_CASE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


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


def door_plan(cameras: Sequence[CameraPosition]) -> list[tuple[CameraPosition, GuidedView]]:
    """Wide door tiles from every panorama on the road of a case; none when the panoramas
    do not tell which way the road runs, as such a case cannot be modelled."""
    if not cameras:
        return []
    scene = road_scene(cameras)
    if scene.axis_source == "none":
        return []
    return [
        (camera, view)
        for camera in cameras
        if scene.includes(camera)
        for view in door_views(scene.axis_bearing)
    ]


def pending_door_tiles(case) -> list[tuple[CameraPosition, GuidedView]]:
    """The wide tiles of a captured case's plan that it does not hold yet."""
    default_camera = _camera(case["camera"])
    held = {
        GuidedSearch._view_key(
            _camera(frame["camera"]) if "camera" in frame else default_camera,
            GuidedView(frame["heading"], frame.get("pitch", 0), frame.get("fov", 90)),
        )
        for frame in case["frames"]
        if frame.get("task") == DOOR_TASK
    }
    return [
        (camera, view)
        for camera, view in door_plan(case_cameras(case))
        if GuidedSearch._view_key(camera, view) not in held
    ]


def _capture_tiles(
    street_view,
    plan,
    *,
    root: Path,
    case_id: str,
    task: str,
    read: Callable[[object], list] | None,
    totals: dict[str, int],
    limit: int | None = None,
    first: int = 0,
) -> tuple[list[dict[str, object]], int]:
    """Fetch the tiles of a plan once each, store and read them; returns the frames and
    the number of image requests made. Without `read` the frames are marked unread."""
    prefix, field = ("d", "doors") if task == DOOR_TASK else ("", "ocr")
    frames: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    attempts = 0
    for camera, view in plan:
        if limit is not None and attempts >= limit:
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
        relative_path = Path("cases") / case_id / f"{prefix}{first + len(frames) + 1:03d}.png"
        image_path = root / relative_path
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(image_path, format="PNG", optimize=True)
        frame: dict[str, object] = {
            "camera": _camera_record(camera),
            "heading": view.heading,
            "pitch": view.pitch,
            "fov": view.fov,
            "task": task,
            "image": relative_path.as_posix(),
            field: [],
        }
        if read is None:
            frame["unread"] = True
        else:
            try:
                frame[field] = read(image)
            except Exception:
                frame["unread"] = True
                totals["reader_errors"] += 1
        frames.append(frame)
    return frames, attempts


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
    doors: bool = False,
    door_reader: Callable[[object], list] | None = None,
) -> dict[str, object]:
    """Number tiles, and with `doors` wide door tiles, for each workbook row. Without
    `ocr_service` or `door_reader` those tiles are stored unread."""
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
        "door_tile_attempts": 0,
        "door_tiles_saved": 0,
        "cases_without_road_axis": 0,
        "fetch_errors": 0,
        "reader_errors": 0,
    }
    read_numbers = None
    if ocr_service is not None:

        def read_numbers(image):
            return _ocr_records(ocr_service.extract_observations(image))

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
        frames, attempts = _capture_tiles(
            street_view,
            capture_plan(panoramas, latitude, longitude),
            root=root,
            case_id=case_id,
            task=NUMBER_TASK,
            read=read_numbers,
            totals=totals,
            limit=max_images_per_address,
        )
        totals["image_attempts"] += attempts
        totals["images_saved"] += len(frames)
        if doors:
            plan = door_plan([panorama.camera for panorama in panoramas])
            totals["cases_without_road_axis"] += not plan
            wide, attempts = _capture_tiles(
                street_view,
                plan,
                root=root,
                case_id=case_id,
                task=DOOR_TASK,
                read=door_reader,
                totals=totals,
            )
            totals["door_tile_attempts"] += attempts
            totals["door_tiles_saved"] += len(wide)
            frames += wide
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
        "estimated_image_cost_eur": round(
            (totals["image_attempts"] + totals["door_tile_attempts"]) * IMAGE_COST_EUR, 4
        ),
    }
    result |= totals
    usage = getattr(getattr(ocr_service, "reader", None), "usage", None)
    if usage is not None:
        result |= usage.as_dict()
    return result


def _manifest_cases(manifest_path: Path) -> list[dict]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cases = manifest.get("cases")
    if manifest.get("version") != 1 or not isinstance(cases, list):
        raise ValueError("expected a version 1 manifest")
    if not all(
        isinstance(case.get("id"), str) and _CASE_ID.fullmatch(case["id"]) for case in cases
    ):
        raise ValueError("the manifest has a case id this tool did not write")
    return cases


def door_tile_preview(cases: Sequence[dict]) -> dict[str, int]:
    """What adding the missing wide tiles to these cases would fetch; no network."""
    pending = [pending_door_tiles(case) for case in cases]
    without = sum(not door_plan(case_cameras(case)) for case in cases)
    return {
        "cases": len(cases),
        "cases_without_road_axis": without,
        "cases_already_complete": sum(not tiles for tiles in pending) - without,
        "panoramas": sum(len(tiles) for tiles in pending) // DOOR_TILES_PER_PANORAMA,
        "tiles": sum(len(tiles) for tiles in pending),
    }


def add_door_tiles(
    manifest_path: Path,
    *,
    street_view,
    door_reader: Callable[[object], list] | None = None,
    max_addresses: int | None = None,
) -> dict[str, object]:
    """Append the missing wide door tiles to the cases of an existing capture, next to
    its images; the number tiles and their readings are left as they are. A copy of the
    manifest from before the first addition is kept beside it."""
    manifest_path = Path(manifest_path)
    root = _outside_repository(manifest_path.parent)
    cases = _manifest_cases(manifest_path)
    backup = manifest_path.with_name(manifest_path.stem + ".before-doors.json")
    if not backup.exists():
        backup.write_bytes(manifest_path.read_bytes())
    selected = cases[:max_addresses]
    totals = {"door_tile_attempts": 0, "door_tiles_saved": 0, "fetch_errors": 0, "reader_errors": 0}
    before = door_tile_preview(selected)
    for case in selected:
        plan = pending_door_tiles(case)
        if not plan:
            continue
        frames, attempts = _capture_tiles(
            street_view,
            plan,
            root=root,
            case_id=case["id"],
            task=DOOR_TASK,
            read=door_reader,
            totals=totals,
            first=sum(frame.get("task") == DOOR_TASK for frame in case["frames"]),
        )
        totals["door_tile_attempts"] += attempts
        totals["door_tiles_saved"] += len(frames)
        if frames:
            case["frames"] += frames
            _atomic_write_manifest(manifest_path, cases)
    result: dict[str, object] = {
        "cases": before["cases"],
        "cases_without_road_axis": before["cases_without_road_axis"],
        "cases_already_complete": before["cases_already_complete"],
        "estimated_image_cost_eur": round(totals["door_tile_attempts"] * IMAGE_COST_EUR, 4),
    }
    return result | totals


def _door_reader(reader):
    """A function reading one wide tile with a reader that can list doors."""

    def read(image):
        return reader.doors(bgr_array(image))

    return read


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path, nargs="?")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-addresses", type=int)
    parser.add_argument("--max-images-per-address", type=int, default=MAX_IMAGES_PER_ADDRESS)
    parser.add_argument("--max-panoramas", type=int, default=MAX_PANORAMAS)
    parser.add_argument("--doors", action="store_true", help="also capture wide door tiles")
    parser.add_argument(
        "--doors-only", action="store_true", help="add wide door tiles to --manifest"
    )
    parser.add_argument("--manifest", type=Path, help="existing capture for --doors-only")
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
    if args.max_addresses is not None and not 1 <= args.max_addresses <= MAX_ADDRESSES:
        parser.error(f"--max-addresses must be between 1 and {MAX_ADDRESSES}")
    if not 1 <= args.max_images_per_address <= 200:
        parser.error("--max-images-per-address must be between 1 and 200")
    if not 1 <= args.max_panoramas <= 10:
        parser.error("--max-panoramas must be between 1 and 10")
    if (args.doors or args.doors_only) and not args.skip_reading and args.reader != "gateway":
        parser.error("only --reader gateway lists doors; or use --skip-reading")
    if args.doors_only:
        return _doors_only(parser, args)
    return _capture(parser, args)


def _preview(counts: dict[str, int], args, *, tiles: int, cost_key: str) -> int:
    preview: dict[str, object] = dict(counts)
    preview |= {
        "reader": None if args.skip_reading else args.reader,
        cost_key: round(tiles * IMAGE_COST_EUR, 4),
        "confirmation_required": True,
    }
    print(json.dumps(preview, indent=2))
    return 0


def _clients(parser, args):
    """The reader, if the images are read here, and the Street View client."""
    config = Config()
    reader = None
    if not args.skip_reading:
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
    street_view = StreetViewFetcher(
        config.google_api_key, size=config.street_view_size, https_proxy=config.https_proxy
    )
    return reader, street_view


def _doors_only(parser, args) -> int:
    if args.manifest is None or args.workbook is not None or args.output is not None:
        parser.error("--doors-only takes --manifest, and no workbook or --output")
    try:
        _outside_repository(args.manifest.parent)
        counts = door_tile_preview(_manifest_cases(args.manifest)[: args.max_addresses])
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    if not args.confirm_spend:
        return _preview(counts, args, tiles=counts["tiles"], cost_key="image_cost_eur")
    reader, street_view = _clients(parser, args)
    summary = add_door_tiles(
        args.manifest,
        street_view=street_view,
        door_reader=None if reader is None else _door_reader(reader),
        max_addresses=args.max_addresses,
    )
    usage = getattr(reader, "usage", None)
    if usage is not None:
        summary |= usage.as_dict()
    print(json.dumps(summary, indent=2))
    return 0


def _capture(parser, args) -> int:
    if args.workbook is None or args.output is None or args.max_addresses is None:
        parser.error("a capture needs a workbook, --output and --max-addresses")
    if args.manifest is not None:
        parser.error("--manifest is for --doors-only")
    try:
        output_dir = _outside_repository(args.output)
        dataframe = read_excel_any(args.workbook)
        rows = _valid_rows(dataframe, args.max_addresses)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not args.confirm_spend:
        wide = DOOR_TILES_PER_PANORAMA * args.max_panoramas if args.doors else 0
        tiles = len(rows) * (args.max_images_per_address + wide)
        counts = {
            "rows_to_capture": len(rows),
            "max_images_per_address": args.max_images_per_address,
            "max_door_tiles_per_address": wide,
            "max_panoramas": args.max_panoramas,
            "max_tiles": tiles,
        }
        return _preview(counts, args, tiles=tiles, cost_key="max_image_cost_eur")
    reader, street_view = _clients(parser, args)
    ocr_service = None
    if reader is not None:
        # Vision-language readers see the tile once at its native size; OCR readers keep
        # the production 2x scan.
        settings = OCRSettings(upscale=1) if args.reader in VLM_READERS else OCRSettings()
        ocr_service = DoorNumberOCR(reader=reader, settings=settings)
    summary = capture_street_set(
        dataframe,
        output_dir,
        street_view=street_view,
        ocr_service=ocr_service,
        max_addresses=args.max_addresses,
        max_images_per_address=args.max_images_per_address,
        max_panoramas=args.max_panoramas,
        doors=args.doors,
        door_reader=_door_reader(reader) if reader is not None and args.doors else None,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
