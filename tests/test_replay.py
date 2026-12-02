import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from door_number_detector.core.controlled import SearchPlan
from door_number_detector.core.guided import SearchLimits
from door_number_detector.core.replay import _summarize, _summarize_diagnostics, main, run_case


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


def tile(heading, *texts):
    # Boxes in the watermark strip propose no zoom regions, so tiles need no crop records.
    ocr = [{"text": text, "confidence": 0.99, "box": [0.2, 0.95, 0.1, 0.04]} for text in texts]
    return {"heading": heading, "fov": 30, "ocr": ocr}


def ocr_case(label, *frames):
    return {
        "id": "c0001",
        "category": "visible",
        "label": label,
        "camera": {"latitude": 0, "longitude": 0},
        "heading": 90,
        "target_latitude": 0,
        "target_longitude": 0.001,
        "frames": list(frames),
    }


ONE_TILE = SearchPlan(tile_offsets=(0,), tile_pitches=(0,))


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

    def test_registry_category_is_scored_separately_from_manual_visible(self):
        case = fixture()
        case["category"] = "registry"

        report = run_case(case)

        self.assertTrue(report["correct"])
        self.assertEqual(report["category"], "registry")

    def test_ocr_perception_replays_recorded_tile_observations(self):
        case = fixture()
        case["category"] = "registry"
        case["target_latitude"] = 0
        case["target_longitude"] = 0.001
        case["frames"][0].update({"fov": 30, "heading": 90})

        report = run_case(
            case,
            perception_mode="ocr",
            plan=SearchPlan(tile_offsets=(0,), tile_pitches=(0,)),
            threshold=99,
        )

        self.assertTrue(report["covered"])
        self.assertTrue(report["correct"])
        self.assertEqual(report["model_attempts"], 0)
        self.assertEqual(report["billed_image_calls"], 0)

    def test_wide_door_tiles_are_not_replayed_as_number_tiles(self):
        case = fixture()
        case["frames"].append({"heading": 90, "fov": 40, "pitch": -5, "task": "doors", "doors": []})

        self.assertTrue(run_case(case)["correct"])
        case["frames"] = case["frames"][1:]
        with self.assertRaisesRegex(ValueError, "1 to 128 frames"):
            run_case(case)

    def test_view_tolerance_finds_nearby_frame_and_zero_tolerance_does_not(self):
        case = fixture()
        case["frames"][0]["heading"] = 91

        exact = run_case(case)
        tolerant = run_case(case, view_tolerance_degrees=1)

        self.assertFalse(exact["covered"])
        self.assertTrue(tolerant["covered"])

    def test_summary_only_omits_case_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps({"version": 1, "cases": [fixture()]}), encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main([str(path), "--summary-only"])

        report = json.loads(output.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(set(report), {"configuration", "summary"})
        self.assertIn("by_category", report["summary"])

    def test_cli_records_ocr_tuning_configuration(self):
        case = fixture()
        case["category"] = "registry"
        case["target_latitude"] = 0
        case["target_longitude"] = 0.001
        case["frames"][0]["fov"] = 30
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps({"version": 1, "cases": [case]}), encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main(
                    [
                        str(path),
                        "--perception",
                        "ocr",
                        "--tile-offsets",
                        "0",
                        "--tile-pitches",
                        "0",
                        "--tile-fov",
                        "30",
                        "--max-images",
                        "1",
                        "--summary-only",
                    ]
                )

        report = json.loads(output.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(report["configuration"]["perception"], "ocr")
        self.assertEqual(report["configuration"]["search_plan"]["tile_offsets"], [0.0])

    def test_uncovered_labelled_cases_do_not_dilute_wrong_share(self):
        reports = [
            {
                "category": "visible",
                "covered": False,
                "accepted": True,
                "correct": None,
                "wrong": None,
                "negative_accepted": False,
                "image_attempts": 1,
                "seconds": 1.0,
            },
            {
                "category": "visible",
                "covered": True,
                "accepted": True,
                "correct": False,
                "wrong": True,
                "negative_accepted": False,
                "image_attempts": 2,
                "seconds": 2.0,
            },
        ]

        summary = _summarize(reports)

        self.assertEqual(summary["by_category"]["visible"]["accepted"], 1)
        self.assertEqual(summary["by_category"]["visible"]["wrong_share_of_accepted"], 1.0)
        self.assertEqual(summary["by_category"]["visible"]["abstained"], 0)

    def test_images_are_not_loaded_without_explicit_permission(self):
        case = fixture()
        case["frames"][0]["image"] = "unapproved.png"
        with self.assertRaisesRegex(ValueError, "explicit permission"):
            run_case(case)

    def _diagnose(self, case, **kwargs):
        kwargs.setdefault("plan", ONE_TILE)
        report = run_case(case, perception_mode="ocr", diagnostics=True, **kwargs)
        self.assertTrue(report["covered"])
        return report["diagnostics"]

    def test_diagnostics_report_single_view_acceptance(self):
        found = self._diagnose(ocr_case("62", tile(90, "62")))

        self.assertEqual(found["outcome"], "correct")
        self.assertEqual(found["accept_path"], "single_view")
        self.assertTrue(found["label_in_capture"])
        self.assertEqual(found["chosen"]["support"], 1)
        self.assertEqual(found["chosen"]["abs_heading_offset"], 0)

    def test_disabled_single_view_leaves_label_read_but_not_accepted(self):
        found = self._diagnose(ocr_case("62", tile(90, "62")), single_view_confidence=None)

        self.assertEqual(found["outcome"], "label_not_accepted")
        self.assertEqual(found["label_best_confidence"], 99)
        self.assertNotIn("accept_path", found)

    def test_diagnostics_separate_capture_and_search_misses(self):
        missing = self._diagnose(ocr_case("17", tile(90, "62")), single_view_confidence=None)
        unsearched = self._diagnose(
            ocr_case("17", tile(90, "62"), tile(200, "17")), single_view_confidence=None
        )

        self.assertEqual(missing["outcome"], "label_not_in_capture")
        self.assertEqual(unsearched["outcome"], "label_not_in_search")
        self.assertTrue(unsearched["label_in_capture"])

    def test_wrong_answers_are_classified(self):
        suffix = self._diagnose(ocr_case("62A", tile(90, "62")))
        off_axis = self._diagnose(
            ocr_case("62", tile(90), tile(150, "17")),
            plan=SearchPlan(tile_offsets=(0, 60), tile_pitches=(0,)),
        )
        near_case = ocr_case("62", tile(90), tile(150, "17"))
        near_case["target_longitude"] = 0.00001
        near_case["frames"].insert(1, tile(270))
        near_off_axis = self._diagnose(
            near_case,
            plan=SearchPlan(tile_offsets=(0, 60), tile_pitches=(0,)),
        )

        self.assertEqual(suffix["outcome"], "suffix")
        self.assertEqual(off_axis["outcome"], "off_axis")
        self.assertEqual(off_axis["chosen"]["abs_heading_offset"], 60)
        self.assertEqual(off_axis["chosen"]["distinct_cameras"], 1)
        self.assertEqual(near_off_axis["outcome"], "off_axis")
        self.assertEqual(near_off_axis["chosen"]["abs_heading_offset"], 60)

    def test_cli_diagnostics_summary_is_count_only(self):
        case = ocr_case("4821", tile(90, "4821"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps({"version": 1, "cases": [case]}), encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main(
                    [
                        str(path),
                        "--perception",
                        "ocr",
                        "--tile-offsets",
                        "0",
                        "--single-view-confidence",
                        "off",
                        "--diagnostics",
                        "--summary-only",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertNotIn("4821", output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual(report["configuration"]["single_view_confidence"], "off")
        diagnostics = report["summary"]["diagnostics"]
        self.assertEqual(diagnostics["outcomes"], {"label_not_accepted": 1})
        self.assertEqual(diagnostics["not_accepted_label_confidences"], [99])
        self.assertEqual(diagnostics["wrong_cases"], [])
        self.assertEqual(diagnostics["distinct_camera_counts"], {"correct": {}, "wrong": {}})

    def test_diagnostics_summarize_distinct_camera_counts(self):
        reports = [
            {
                "id": "c0001",
                "correct": True,
                "wrong": False,
                "diagnostics": {
                    "outcome": "correct",
                    "accept_path": "agreement",
                    "chosen": {"distinct_cameras": 2},
                },
            },
            {
                "id": "c0002",
                "correct": False,
                "wrong": True,
                "diagnostics": {
                    "outcome": "wrong",
                    "accept_path": "agreement",
                    "chosen": {"distinct_cameras": 1},
                },
            },
        ]

        summary = _summarize_diagnostics(reports)

        self.assertEqual(
            summary["distinct_camera_counts"], {"correct": {"2": 1}, "wrong": {"1": 1}}
        )

    def test_cli_rejects_invalid_single_view_confidence(self):
        for value in ("0", "101", "never"):
            with self.subTest(value=value), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    main(["unused.json", "--single-view-confidence", value])


if __name__ == "__main__":
    unittest.main()
