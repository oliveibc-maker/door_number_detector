"""One-time, explicit-consent capture of Street View evaluation fixtures."""

import argparse
import json
import math
from pathlib import Path

import pandas as pd

from door_number_detector.core.config import Config
from door_number_detector.core.controlled import (
    SearchPlan,
    crop_pixel_box,
    initial_views,
    zoom_view,
)
from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)
from door_number_detector.core.guided import GuidedSearch, GuidedView
from door_number_detector.core.ocr import DoorNumberOCR
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.regions import propose_regions
from door_number_detector.core.sources import read_excel_any

IMAGE_COST_EUR = 0.0064
REPO_ROOT = Path(__file__).resolve().parents[3]
_REQUIRED_COLUMNS = {"NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"}
_MANUAL_CATEGORIES = {"visible", "uncertain", "no_number_visible", "no_building"}


def _outside_repository(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    # REPO_ROOT is wrong for an installed package, so also refuse any path inside a git checkout.
    inside_checkout = any((parent / ".git").exists() for parent in (resolved, *resolved.parents))
    if inside_checkout or resolved.is_relative_to(REPO_ROOT.resolve()):
        raise ValueError("capture output must be outside the repository")
    return resolved


def _valid_rows(dataframe: pd.DataFrame, maximum: int) -> list[dict[str, object]]:
    if not _REQUIRED_COLUMNS.issubset(dataframe.columns):
        raise ValueError("workbook is missing required columns")
    rows = []
    for values in dataframe.itertuples(index=False, name=None):
        row = dict(zip(dataframe.columns, values))
        try:
            latitude = float(row["LATITUDE"])
            longitude = float(row["LONGITUDE"])
        except (TypeError, ValueError):
            continue
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            continue
        row["LATITUDE"] = latitude
        row["LONGITUDE"] = longitude
        rows.append(row)
        if len(rows) >= maximum:
            break
    return rows


def _camera_record(camera: CameraPosition) -> dict[str, object]:
    return {
        "latitude": camera.latitude,
        "longitude": camera.longitude,
        "road_heading": camera.road_heading,
        "pano_id": camera.pano_id,
        "date": camera.date,
    }


def _ocr_records(readings) -> list[dict[str, object]]:
    records = []
    for reading in readings:
        if not isinstance(reading.text, str) or not reading.text.strip() or len(reading.text) > 512:
            continue
        if not math.isfinite(reading.confidence) or not 0 <= reading.confidence <= 1:
            continue
        records.append(
            {
                "text": reading.text,
                "confidence": reading.confidence,
                "box": list(reading.box),
            }
        )
    return records


class _CaseCapture:
    def __init__(
        self,
        street_view,
        ocr_service,
        output_dir: Path,
        case_id: str,
        max_images: int,
        plan: SearchPlan,
    ):
        self.street_view = street_view
        self.ocr_service = ocr_service
        self.output_dir = output_dir
        self.case_id = case_id
        self.max_images = max_images
        self.plan = plan
        self.attempted_images = 0
        self.saved_images = 0
        self.fetch_errors = 0
        self.ocr_errors = 0
        self.seen: set[tuple[object, ...]] = set()
        self.frames: list[dict[str, object]] = []

    def capture_view(self, camera: CameraPosition, view: GuidedView) -> bool:
        if self.attempted_images >= self.max_images:
            return False
        key = GuidedSearch._view_key(camera, view)
        if key in self.seen:
            return True
        self.seen.add(key)
        self.attempted_images += 1
        try:
            image = self.street_view.get_image(
                camera, heading=view.heading, pitch=view.pitch, fov=view.fov
            )
        except Exception:
            self.fetch_errors += 1
            return True
        if image is None:
            return True

        self.saved_images += 1
        relative_path = Path("cases") / self.case_id / f"{self.saved_images:03d}.png"
        image_path = self.output_dir / relative_path
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(image_path, format="PNG", optimize=True)

        try:
            readings = self.ocr_service.extract_observations(image)
        except Exception:
            readings = []
            self.ocr_errors += 1
        observations = GuidedSearch._observations_from_readings(self.attempted_images, readings)
        regions = propose_regions(observations, limit=self.plan.max_regions_per_view)
        crop_records = []
        for region in regions:
            pixel_box = crop_pixel_box(region, image)
            crop = image.crop(pixel_box)
            try:
                if hasattr(self.ocr_service, "extract_crop_observations"):
                    crop_readings = self.ocr_service.extract_crop_observations(crop)
                else:
                    crop_readings = self.ocr_service.extract_observations(crop)
            except Exception:
                crop_readings = []
                self.ocr_errors += 1
            crop_records.append(
                {
                    "box": [
                        pixel_box[0] / image.width,
                        pixel_box[1] / image.height,
                        crop.width / image.width,
                        crop.height / image.height,
                    ],
                    "ocr": _ocr_records(crop_readings),
                }
            )

        self.frames.append(
            {
                "camera": _camera_record(camera),
                "heading": view.heading,
                "pitch": view.pitch,
                "fov": view.fov,
                "image": relative_path.as_posix(),
                "ocr": _ocr_records(readings),
                "regions": [list(region) for region in regions],
                "crops": crop_records,
            }
        )
        if view.fov >= self.plan.zoom_source_min_fov:
            for region in regions:
                if self.attempted_images >= self.max_images:
                    break
                self.capture_view(camera, zoom_view(view, image, region))
        return True


def _atomic_write_manifest(path: Path, cases: list[dict[str, object]]) -> None:
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"version": 1, "cases": cases}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def capture_evaluation_set(
    dataframe: pd.DataFrame,
    output_dir: str | Path,
    *,
    street_view,
    ocr_service,
    max_addresses: int,
    max_images_per_address: int = 40,
) -> dict[str, int | float]:
    if not 1 <= max_addresses <= 200:
        raise ValueError("max_addresses must be between 1 and 200")
    if not 1 <= max_images_per_address <= 100:
        raise ValueError("max_images_per_address must be between 1 and 100")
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
    skipped = 0
    attempted_images = 0
    saved_images = 0
    no_imagery = 0
    ocr_errors = 0
    fetch_errors = 0
    metadata_before = street_view.get_call_counts()[1]
    for row_number, row in enumerate(rows, start=1):
        case_id = f"c{row_number:04d}"
        if case_id in existing_ids:
            skipped += 1
            continue
        latitude = float(str(row["LATITUDE"]))
        longitude = float(str(row["LONGITUDE"]))
        target = CameraPosition(latitude, longitude, None, False)
        try:
            camera = street_view.resolve_camera(latitude, longitude)
        except NoImageryAvailable:
            no_imagery += 1
            continue
        heading = StreetViewFetcher.heading_to_target(camera, latitude, longitude)
        main_plan = SearchPlan(
            tile_offsets=(0, -25, 25, -50, 50, -75, 75),
            tile_pitches=(0,),
        )
        capture = _CaseCapture(
            street_view, ocr_service, root, case_id, max_images_per_address, main_plan
        )
        for view in initial_views(camera, target, main_plan):
            if capture.attempted_images >= max_images_per_address:
                break
            capture.capture_view(camera, view)

        neighbors = []
        if capture.attempted_images < max_images_per_address and camera.pano_id is not None:
            try:
                neighbors = street_view.find_neighbor_cameras(camera, heading=heading, max_probes=4)
            except Exception:
                neighbors = []
        nearest = sorted(neighbors, key=lambda item: item.distance_m)[:2]
        neighbor_records = [_camera_record(item.camera) for item in nearest]
        neighbor_plan = SearchPlan(tile_offsets=(0, -25, 25), tile_pitches=(0,))
        for neighbor in nearest:
            neighbor_heading = StreetViewFetcher.heading_to_target(
                neighbor.camera, latitude, longitude
            )
            for offset in neighbor_plan.tile_offsets:
                if capture.attempted_images >= max_images_per_address:
                    break
                view = GuidedView(
                    (neighbor_heading + offset) % 360,
                    0,
                    neighbor_plan.tile_fov,
                )
                capture.capture_view(neighbor.camera, view)

        pitch_plan = SearchPlan(
            tile_offsets=(0, -25, 25, -50, 50, -75, 75),
            tile_pitches=(15,),
        )
        for view in initial_views(camera, target, pitch_plan):
            if capture.attempted_images >= max_images_per_address:
                break
            capture.capture_view(camera, view)

        label_value = row.get("NOME_COMPLETO_PORTA", "")
        label = "" if pd.isna(label_value) else str(label_value).strip()
        manual_category = str(row.get("MANUAL_CATEGORY", "")).strip().lower()
        category = manual_category if manual_category in _MANUAL_CATEGORIES else "registry"
        if category in {"visible", "registry"} and len(parse_ocr_text(label)) != 1:
            category = "uncertain"
        case = {
            "id": case_id,
            "category": category,
            "label": label,
            "heading": heading,
            "target_latitude": latitude,
            "target_longitude": longitude,
            "camera": _camera_record(camera),
            "neighbors": neighbor_records,
            "frames": capture.frames,
        }
        cases.append(case)
        existing_ids.add(case_id)
        attempted_images += capture.attempted_images
        saved_images += capture.saved_images
        ocr_errors += capture.ocr_errors
        fetch_errors += capture.fetch_errors
        _atomic_write_manifest(manifest_path, cases)

    metadata_calls = max(0, street_view.get_call_counts()[1] - metadata_before)
    result = {
        "rows_selected": len(rows),
        "cases_captured": len(existing_ids),
        "skipped_existing": skipped,
        "no_imagery": no_imagery,
        "image_attempts": attempted_images,
        "images_saved": saved_images,
        "metadata_calls": metadata_calls,
        "ocr_errors": ocr_errors,
        "fetch_errors": fetch_errors,
        "estimated_image_cost_eur": round(attempted_images * IMAGE_COST_EUR, 4),
    }
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-addresses", type=int, required=True)
    parser.add_argument("--max-images-per-address", type=int, default=40)
    parser.add_argument("--confirm-spend", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.max_addresses <= 200:
        parser.error("--max-addresses must be between 1 and 200")
    if not 1 <= args.max_images_per_address <= 100:
        parser.error("--max-images-per-address must be between 1 and 100")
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
    street_view = StreetViewFetcher(
        config.google_api_key,
        size=config.street_view_size,
        https_proxy=config.https_proxy,
    )
    summary = capture_evaluation_set(
        dataframe,
        output_dir,
        street_view=street_view,
        ocr_service=DoorNumberOCR(),
        max_addresses=args.max_addresses,
        max_images_per_address=args.max_images_per_address,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
