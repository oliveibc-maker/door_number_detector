import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from door_number_detector.core.guided import SearchLimits
from door_number_detector.core.replay import main, run_case


def fixture():
    return {
        "id": "synthetic_62",
        "category": "visible",
        "label": "62",
        "camera": {"latitude": 0, "longitude": 0},
        "heading": 90,
        "frames": [
            {
                "heading": 90,
                "ocr": [{"text": "62", "confidence": 0.99, "box": [0.2, 0.2, 0.3, 0.3]}],
            }
        ],
    }


class ReplayTests(unittest.TestCase):
    def test_cli_reports_configuration_and_zero_billed_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps({"version": 1, "cases": [fixture()]}), encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main([str(path)])
        report = json.loads(output.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(report["summary"]["correct"], 1)
        self.assertEqual(report["summary"]["billed_image_calls"], 0)
        self.assertEqual(report["configuration"]["confidence_threshold"], 99)

    def test_cli_returns_nonzero_when_fixture_coverage_is_incomplete(self):
        case = fixture()
        case["frames"][0].update({"ocr": [], "regions": []})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps({"version": 1, "cases": [case]}), encoding="utf-8")
            with redirect_stdout(StringIO()):
                self.assertEqual(main([str(path)]), 2)

    def test_image_paths_cannot_escape_the_fixture_directory(self):
        case = fixture()
        case["frames"][0]["image"] = "../outside.png"
        with patch("PIL.Image.open", side_effect=AssertionError("must not open")):
            with self.assertRaisesRegex(ValueError, "outside fixture directory"):
                run_case(case, allow_image_files=True)

    def test_manual_letter_label_is_normalized_without_entering_prompts(self):
        case = fixture()
        case["label"] = "20 A"
        case["frames"][0]["ocr"][0]["text"] = "20A"
        self.assertTrue(run_case(case)["correct"])

    def test_number_accepted_on_labelled_no_building_is_reported(self):
        case = fixture()
        case["category"] = "no_building"
        report = run_case(case)
        self.assertTrue(report["negative_accepted"])
        self.assertIsNone(report["correct"])

    def test_recorded_ocr_replay_uses_no_network(self):
        with patch("requests.Session", side_effect=AssertionError("no network")):
            report = run_case(fixture())
        self.assertTrue(report["covered"])
        self.assertTrue(report["correct"])
        self.assertEqual(report["billed_image_calls"], 0)
        self.assertEqual(report["model_attempts"], 0)

    def test_missing_views_are_coverage_gaps_not_accuracy_misses(self):
        case = fixture()
        case["frames"][0]["ocr"] = []
        case["frames"][0]["regions"] = []
        report = run_case(case)
        self.assertFalse(report["covered"])
        self.assertIsNone(report["correct"])
        self.assertEqual(report["missing_operations"], ["view"])

    def test_recorded_crop_agreement_does_not_override_threshold(self):
        case = fixture()
        case["frames"][0].update(
            {
                "ocr": [],
                "regions": [[0.25, 0.25, 0.5, 0.5]],
                "crops": [
                    {
                        "box": [0.2, 0.2, 0.6, 0.6],
                        "ocr": [{"text": "62", "confidence": 0.65, "box": [0.1, 0.1, 0.5, 0.5]}],
                        "transcription": "62",
                    }
                ],
            }
        )
        report = run_case(case, limits=SearchLimits(max_images=1))
        self.assertTrue(report["covered"])
        self.assertFalse(report["accepted"])
        self.assertEqual(report["crop_agreements"], 1)

    def test_uncertain_cases_are_not_counted_as_labelled_misses(self):
        case = fixture()
        case["category"] = "uncertain"
        report = run_case(case)
        self.assertIsNone(report["correct"])
        self.assertIsNone(report["wrong"])

    def test_images_are_not_loaded_without_explicit_permission(self):
        case = fixture()
        case["frames"][0]["image"] = "unapproved.png"
        with self.assertRaisesRegex(ValueError, "explicit permission"):
            run_case(case)


if __name__ == "__main__":
    unittest.main()
