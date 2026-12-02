import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
from PIL import Image
from test_panoramas import FakeStreetView, offset, road_cameras

from door_number_detector.core import street_capture
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
from door_number_detector.core.ocr import OCRReading, OCRSettings
from door_number_detector.core.vlm_reader import ReaderUsage


class CapturingStreetView(FakeStreetView):
    def __init__(self, cameras):
        super().__init__(cameras)
        self.requests = []

    def get_image(self, camera, *, heading, pitch, fov):
        self.requests.append((camera.pano_id, heading, pitch, fov))
        return Image.new("RGB", (40, 40), "white")


class FakeOCR:
    def __init__(self):
        self.images = 0
        self.reader = type("Reader", (), {"usage": ReaderUsage(calls=0)})()

    def extract_observations(self, image):
        self.images += 1
        self.reader.usage.calls += 1
        return [OCRReading("12", 0.99, (0.4, 0.4, 0.1, 0.1), ("12",))]


def workbook(*targets):
    return pd.DataFrame(
        {
            "NOME_COMPLETO_PORTA": ["12"] * len(targets),
            "LATITUDE": [target[0] for target in targets],
            "LONGITUDE": [target[1] for target in targets],
            "MANUAL_CATEGORY": ["visible"] + [""] * (len(targets) - 1),
        }
    )


class TileViewTests(unittest.TestCase):
    def test_far_camera_gets_fourteen_tiles_around_the_target_bearing(self):
        camera = CameraPosition(*offset(0, -8), 90, False, "p")

        views = street_capture.tile_views(camera, *offset(0, 0))

        self.assertEqual(len(views), 14)
        self.assertEqual({view.fov for view in views}, {20})
        self.assertEqual({view.pitch for view in views}, {0, 12})
        self.assertEqual({round(view.heading) for view in views}, {315, 330, 345, 0, 15, 30, 45})

    def test_near_camera_faces_both_road_sides(self):
        camera = CameraPosition(*offset(0, -3), 90, False, "p")

        views = street_capture.tile_views(camera, *offset(0, 0))

        self.assertEqual(len(views), 28)
        self.assertEqual(sum(round(view.heading) in {0, 180} for view in views), 4)


class DoorViewTests(unittest.TestCase):
    def test_six_wide_tiles_look_at_both_sides_of_the_road(self):
        views = street_capture.door_views(90)

        self.assertEqual(len(views), 6)
        self.assertEqual({(view.fov, view.pitch) for view in views}, {(40, -5)})
        self.assertEqual({view.heading for view in views}, {140, 180, 220, 320, 0, 40})


class CaptureStreetSetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "street"
        self.street_view = CapturingStreetView(road_cameras(-20, -10, 0, 10, 20, 30))

    def tearDown(self):
        self.temporary.cleanup()

    def test_captures_tiles_from_every_nearby_panorama_with_camera_records(self):
        ocr = FakeOCR()

        summary = street_capture.capture_street_set(
            workbook(offset(0, 7), offset(0, 900)),
            self.root,
            street_view=self.street_view,
            ocr_service=ocr,
            max_addresses=5,
        )

        self.assertEqual(summary["cases_captured"], 1)
        self.assertEqual(summary["no_imagery"], 1)
        self.assertEqual(summary["panoramas"], 5)
        self.assertEqual(summary["image_attempts"], 70)
        self.assertEqual(summary["images_saved"], 70)
        self.assertEqual(summary["reader_calls"], 70)
        self.assertEqual(summary["estimated_image_cost_eur"], 0.448)
        self.assertGreater(summary["metadata_calls"], 0)
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        case = manifest["cases"][0]
        self.assertEqual(case["category"], "visible")
        self.assertEqual(len(case["frames"]), 70)
        self.assertEqual(len(case["neighbors"]), 4)
        self.assertEqual(len(case["panorama_distances_m"]), 5)
        frame = case["frames"][0]
        self.assertEqual(frame["camera"]["pano_id"], "p2")
        self.assertEqual(frame["camera"]["date"], "2024-05")
        self.assertEqual(frame["fov"], 20)
        self.assertEqual(frame["ocr"][0]["text"], "12")
        self.assertTrue((self.root / frame["image"]).is_file())
        self.assertEqual(len({frame["camera"]["pano_id"] for frame in case["frames"]}), 5)

    def test_image_cap_and_resume(self):
        rows = workbook(offset(0, 6))
        first = street_capture.capture_street_set(
            rows,
            self.root,
            street_view=self.street_view,
            ocr_service=FakeOCR(),
            max_addresses=1,
            max_images_per_address=10,
            max_panoramas=2,
        )
        second = street_capture.capture_street_set(
            rows, self.root, street_view=self.street_view, ocr_service=FakeOCR(), max_addresses=1
        )

        self.assertEqual(first["image_attempts"], 10)
        self.assertEqual(first["panoramas"], 2)
        self.assertEqual(second["skipped_existing"], 1)
        self.assertEqual(second["image_attempts"], 0)

    def test_output_inside_the_repository_is_refused(self):
        with self.assertRaises(ValueError):
            street_capture.capture_street_set(
                workbook(offset(0, 6)),
                Path(__file__).resolve().parent / "street",
                street_view=self.street_view,
                ocr_service=FakeOCR(),
                max_addresses=1,
            )


class MainTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workbook = self.root / "dev.xlsx"
        workbook(offset(0, 6), offset(0, 7)).to_excel(self.workbook, index=False)

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *extra):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = street_capture.main(
                    [str(self.workbook), "--output", str(self.root / "out"), *extra]
                )
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def test_preview_makes_no_client_and_prints_the_cap(self):
        with (
            patch.object(street_capture, "Config") as config,
            patch.object(street_capture, "StreetViewFetcher") as fetcher,
            patch.object(street_capture, "build_reader") as reader,
        ):
            code, output, _ = self.run_main("--max-addresses", "2")

        self.assertEqual(code, 0)
        config.assert_not_called()
        fetcher.assert_not_called()
        reader.assert_not_called()
        report = json.loads(output)
        self.assertEqual(report["rows_to_capture"], 2)
        self.assertEqual(report["reader"], "gemini")
        self.assertEqual(report["max_image_cost_eur"], 0.896)
        self.assertTrue(report["confirmation_required"])

    def test_confirmed_run_uses_native_size_for_vision_language_readers(self):
        street_view = CapturingStreetView(road_cameras(-10, 0, 10))
        built = {}

        def fake_door_number_ocr(*, reader, settings):
            built["settings"] = settings
            return FakeOCR()

        config = type(
            "Config",
            (),
            {"google_api_key": "key", "street_view_size": "640x640", "https_proxy": "http://p"},
        )
        fetcher = MagicMock(return_value=street_view)
        fetcher.heading_to_target = StreetViewFetcher.heading_to_target
        fetcher.distance_m = StreetViewFetcher.distance_m
        configuration = config()
        with (
            patch.object(street_capture, "Config", return_value=configuration),
            patch.object(street_capture, "StreetViewFetcher", fetcher),
            patch.object(street_capture, "build_reader", return_value=object()) as reader,
            patch.object(street_capture, "DoorNumberOCR", fake_door_number_ocr),
        ):
            code, output, _ = self.run_main("--max-addresses", "1", "--confirm-spend")

        self.assertEqual(code, 0)
        self.assertEqual(built["settings"], OCRSettings(upscale=1))
        reader.assert_called_once_with(
            "gemini", None, model=None, model_url=None, config=configuration
        )
        self.assertEqual(json.loads(output)["cases_captured"], 1)
        self.assertNotIn("41.", output)

    def test_skip_reading_stores_images_without_any_reader(self):
        street_view = CapturingStreetView(road_cameras(-10, 0, 10))
        config = type(
            "Config",
            (),
            {"google_api_key": "key", "street_view_size": "640x640", "https_proxy": "http://p"},
        )
        fetcher = MagicMock(return_value=street_view)
        fetcher.heading_to_target = StreetViewFetcher.heading_to_target
        fetcher.distance_m = StreetViewFetcher.distance_m
        with (
            patch.object(street_capture, "Config", return_value=config()),
            patch.object(street_capture, "StreetViewFetcher", fetcher),
            patch.object(street_capture, "build_reader") as reader,
        ):
            code, output, _ = self.run_main(
                "--max-addresses", "1", "--skip-reading", "--confirm-spend"
            )

        self.assertEqual(code, 0)
        reader.assert_not_called()
        report = json.loads(output)
        self.assertGreater(report["images_saved"], 0)
        self.assertEqual(report["reader_errors"], 0)

    def test_invalid_arguments_are_rejected(self):
        code, _, errors = self.run_main("--max-addresses", "0")
        self.assertEqual(code, 2)
        self.assertIn("--max-addresses", errors)
        code, _, errors = self.run_main("--max-addresses", "1", "--max-panoramas", "11")
        self.assertEqual(code, 2)
