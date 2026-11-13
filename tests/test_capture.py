import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from PIL import Image

from door_number_detector.core import capture
from door_number_detector.core.controlled import SearchPlan
from door_number_detector.core.google_street_view import CameraPosition, PanoramaNeighbor
from door_number_detector.core.ocr import OCRReading
from door_number_detector.core.replay import run_case


class FakeStreetView:
    def __init__(self):
        self.camera = CameraPosition(0, 0, None, False, "pano")
        self.requests = []
        self.resolved = []
        self.neighbor_calls = 0

    def resolve_camera(self, latitude, longitude):
        self.resolved.append((latitude, longitude))
        return self.camera

    def get_image(self, camera, *, heading, pitch, fov):
        self.requests.append((camera, heading, pitch, fov))
        return Image.new("RGB", (40, 40), "white")

    def find_neighbor_cameras(self, camera, *, heading, max_probes, cancel_event=None):
        self.neighbor_calls += 1
        return []

    def get_call_counts(self):
        return len(self.requests), self.neighbor_calls


class EmptyOcr:
    def extract_observations(self, image):
        return []

    def extract_crop_observations(self, image):
        return []


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workbook = self.root / "rows.xlsx"
        pd.DataFrame(
            [
                {
                    "NOME_COMPLETO_PORTA": "12",
                    "LATITUDE": 0,
                    "LONGITUDE": 0,
                    "MANUAL_CATEGORY": "visible",
                }
            ]
        ).to_excel(self.workbook, index=False)

    def tearDown(self):
        self.temporary.cleanup()

    def test_preview_does_not_create_google_or_ocr_clients(self):
        with (
            patch.object(capture, "Config") as config,
            patch.object(capture, "StreetViewFetcher") as street_view,
            patch.object(capture, "DoorNumberOCR") as ocr,
        ):
            result = capture.main(
                [
                    str(self.workbook),
                    "--output",
                    str(self.root / "capture"),
                    "--max-addresses",
                    "1",
                ]
            )

        self.assertEqual(result, 0)
        config.assert_not_called()
        street_view.assert_not_called()
        ocr.assert_not_called()

    def test_image_attempt_cap_holds(self):
        street_view = FakeStreetView()
        summary = capture.capture_evaluation_set(
            pd.read_excel(self.workbook, dtype={"NOME_COMPLETO_PORTA": str}),
            self.root / "capture",
            street_view=street_view,
            ocr_service=EmptyOcr(),
            max_addresses=1,
            max_images_per_address=2,
        )

        self.assertEqual(summary["image_attempts"], 2)
        self.assertEqual(len(street_view.requests), 2)
        self.assertEqual(summary["estimated_image_cost_eur"], 0.0128)

    def test_resume_skips_a_case_already_in_manifest(self):
        street_view = FakeStreetView()
        dataframe = pd.read_excel(self.workbook, dtype={"NOME_COMPLETO_PORTA": str})
        output = self.root / "capture"
        capture.capture_evaluation_set(
            dataframe,
            output,
            street_view=street_view,
            ocr_service=EmptyOcr(),
            max_addresses=1,
            max_images_per_address=1,
        )
        previous_requests = len(street_view.requests)

        summary = capture.capture_evaluation_set(
            dataframe,
            output,
            street_view=street_view,
            ocr_service=EmptyOcr(),
            max_addresses=1,
            max_images_per_address=1,
        )

        self.assertEqual(summary["skipped_existing"], 1)
        self.assertEqual(len(street_view.requests), previous_requests)
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([case["id"] for case in manifest["cases"]], ["c0001"])

    def test_output_inside_repository_is_refused_before_fetching(self):
        street_view = FakeStreetView()
        output = capture.REPO_ROOT / "data" / "must-not-be-created"
        with self.assertRaisesRegex(ValueError, "outside the repository"):
            capture.capture_evaluation_set(
                pd.read_excel(self.workbook),
                output,
                street_view=street_view,
                ocr_service=EmptyOcr(),
                max_addresses=1,
            )
        self.assertEqual(street_view.requests, [])

    def test_output_inside_any_git_checkout_is_refused(self):
        (self.root / ".git").mkdir()
        with self.assertRaisesRegex(ValueError, "outside the repository"):
            capture._outside_repository(self.root / "capture")

    def test_neighbor_records_are_the_two_nearest_cameras_that_were_captured(self):
        street_view = FakeStreetView()
        cameras = [CameraPosition(0, 0.001 * index, None, False, f"n{index}") for index in range(3)]
        street_view.find_neighbor_cameras = lambda camera, **kwargs: [
            PanoramaNeighbor(cameras[0], 30.0, 0.0),
            PanoramaNeighbor(cameras[1], 10.0, 0.0),
            PanoramaNeighbor(cameras[2], 20.0, 0.0),
        ]
        output = self.root / "capture"
        capture.capture_evaluation_set(
            pd.read_excel(self.workbook, dtype={"NOME_COMPLETO_PORTA": str}),
            output,
            street_view=street_view,
            ocr_service=EmptyOcr(),
            max_addresses=1,
            max_images_per_address=40,
        )

        case = json.loads((output / "manifest.json").read_text(encoding="utf-8"))["cases"][0]
        self.assertEqual([item["pano_id"] for item in case["neighbors"]], ["n1", "n2"])
        fetched = {request[0].pano_id for request in street_view.requests}
        self.assertTrue({"n1", "n2"} <= fetched)
        self.assertNotIn("n0", fetched)

    def test_fetch_failures_are_counted(self):
        street_view = FakeStreetView()

        def failing_image(*args, **kwargs):
            raise RuntimeError("fetch failed")

        street_view.get_image = failing_image
        summary = capture.capture_evaluation_set(
            pd.read_excel(self.workbook, dtype={"NOME_COMPLETO_PORTA": str}),
            self.root / "capture",
            street_view=street_view,
            ocr_service=EmptyOcr(),
            max_addresses=1,
            max_images_per_address=2,
        )
        self.assertEqual(summary["fetch_errors"], 2)
        self.assertEqual(summary["images_saved"], 0)

    def test_ocr_records_keep_text_boxes_for_offline_replay(self):
        class OneReadingOcr(EmptyOcr):
            def extract_observations(self, image):
                return [OCRReading("12", 0.99, (0.2, 0.2, 0.2, 0.2), ("12",))]

        street_view = FakeStreetView()
        output = self.root / "capture"
        capture.capture_evaluation_set(
            pd.read_excel(self.workbook, dtype={"NOME_COMPLETO_PORTA": str}),
            output,
            street_view=street_view,
            ocr_service=OneReadingOcr(),
            max_addresses=1,
            max_images_per_address=1,
        )

        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        case = manifest["cases"][0]
        self.assertEqual(case["category"], "visible")
        self.assertEqual(case["frames"][0]["ocr"][0]["text"], "12")
        self.assertTrue((output / case["frames"][0]["image"]).is_file())
        replay = run_case(
            case,
            base_dir=output,
            allow_image_files=True,
            perception_mode="ocr",
            plan=SearchPlan(tile_offsets=(0,), tile_pitches=(0,)),
        )
        self.assertTrue(replay["covered"])


if __name__ == "__main__":
    unittest.main()
