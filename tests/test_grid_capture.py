import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from door_number_detector.core import capture, grid_capture, ocr_eval
from door_number_detector.core.ocr import OCRReading


class FakeStreetView:
    def __init__(self):
        self.requests = []

    def get_image(self, camera, *, heading, pitch, fov):
        self.requests.append((camera.pano_id, heading, pitch, fov))
        return Image.new("RGB", (40, 40), "white")


def source_case(case_id, label, read_text, *, road_heading=None, target_longitude=0.001):
    return {
        "id": case_id,
        "category": "visible",
        "label": label,
        "heading": 90,
        "target_latitude": 0,
        "target_longitude": target_longitude,
        "camera": {"latitude": 0, "longitude": 0, "pano_id": "p", "road_heading": road_heading},
        "frames": [
            {
                "heading": 90,
                "fov": 30,
                "ocr": [{"text": read_text, "confidence": 0.99, "box": [0.2, 0.2, 0.1, 0.1]}],
            }
        ],
    }


class GridCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "dev-capture" / "manifest.json"
        self.source.parent.mkdir()
        cases = [source_case("c0001", "12", "12"), source_case("c0002", "4821", "7")]
        self.source.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *extra):
        output = StringIO()
        with redirect_stdout(output):
            code = grid_capture.main(
                [str(self.source), "--output", str(self.root / "grid"), *extra]
            )
        return code, output.getvalue()

    def test_preview_selects_unread_cases_without_creating_a_client(self):
        with (
            patch.object(grid_capture, "Config") as config,
            patch.object(grid_capture, "StreetViewFetcher") as street_view,
        ):
            code, output = self.run_main("--only-unread")

        self.assertEqual(code, 0)
        config.assert_not_called()
        street_view.assert_not_called()
        self.assertNotIn("4821", output)
        report = json.loads(output)
        self.assertEqual(report["cases_selected"], 1)
        self.assertEqual(report["max_images"], 14)
        self.assertEqual(report["max_image_cost_eur"], 0.0896)

    def test_far_target_grid_is_fov_15_around_target_heading(self):
        camera, views = grid_capture.grid_views(source_case("c0001", "12", "12"))

        self.assertEqual(camera.pano_id, "p")
        self.assertEqual(len(views), 14)
        self.assertEqual({view.fov for view in views}, {15})
        self.assertEqual({view.pitch for view in views}, {0, 10})
        self.assertEqual(sorted({round(view.heading) for view in views}), list(range(60, 121, 10)))

    def test_near_camera_grid_faces_both_sides_and_respects_cap(self):
        case = source_case("c0003", "12", "7", road_heading=0, target_longitude=0.00001)
        street_view = FakeStreetView()

        _, views = grid_capture.grid_views(case)
        summary = grid_capture.capture_grid(
            [case], self.root / "grid", street_view=street_view, max_images_per_case=20
        )

        self.assertEqual(len(views), 28)
        self.assertEqual(summary["image_attempts"], 20)
        self.assertEqual(
            {round(heading) for _, heading, _, _ in street_view.requests[:2]}, {60, 240}
        )

    def test_captured_grid_is_resumable_and_readable_by_ocr_eval(self):
        case = source_case("c0002", "4821", "7")
        street_view = FakeStreetView()
        output = self.root / "grid"

        first = grid_capture.capture_grid(
            [case], output, street_view=street_view, max_images_per_case=3
        )
        second = grid_capture.capture_grid(
            [case], output, street_view=street_view, max_images_per_case=3
        )

        self.assertEqual((first["images_saved"], second["skipped_existing"]), (3, 1))
        self.assertEqual(len(street_view.requests), 3)
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

        class ReadsLabel:
            def extract_observations(self, image):
                return [OCRReading("4821", 0.99, (0.2, 0.2, 0.1, 0.1), ("4821",))]

            def extract_crop_observations(self, image):
                return []

        report = ocr_eval.evaluate_case(manifest["cases"][0], base_dir=output, ocr=ReadsLabel())
        self.assertEqual(report["images"], 3)
        self.assertEqual(report["label_images_at_threshold"], 3)

    def test_output_cannot_overwrite_source_or_sit_in_repository(self):
        with (
            self.assertRaises(SystemExit),
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
        ):
            grid_capture.main([str(self.source), "--output", str(self.source.parent)])
        with self.assertRaisesRegex(ValueError, "outside the repository"):
            grid_capture.capture_grid(
                [],
                capture.REPO_ROOT / "data" / "must-not-be-created",
                street_view=FakeStreetView(),
                max_images_per_case=1,
            )


if __name__ == "__main__":
    unittest.main()
