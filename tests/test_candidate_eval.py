import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from test_address_points import LATITUDE, STEP, point, write_geopackage

from door_number_detector.core import candidate_eval, grid_capture
from door_number_detector.core.address_points import AddressPoints, build_address_db


def frame(*texts, crop_texts=()):
    return {
        "heading": 90,
        "fov": 30,
        "ocr": [
            {"text": text, "confidence": 0.95, "box": [0.1 * index, 0.2, 0.05, 0.05]}
            for index, text in enumerate(texts)
        ],
        "crops": [
            {
                "box": [0, 0, 0.5, 0.5],
                "ocr": [
                    {"text": text, "confidence": 0.99, "box": [0.2, 0.2, 0.1, 0.1]}
                    for text in crop_texts
                ],
            }
        ],
    }


def case(case_id, label, frames, *, longitude=-9.0 + STEP, category="visible"):
    return {
        "id": case_id,
        "category": category,
        "label": label,
        "heading": 0,
        "target_latitude": LATITUDE,
        "target_longitude": longitude,
        "camera": {"latitude": LATITUDE - 0.0001, "longitude": longitude, "pano_id": "main"},
        "neighbors": [
            {"latitude": LATITUDE - 0.0001, "longitude": longitude - 2 * STEP, "pano_id": "west"},
            {"latitude": LATITUDE - 0.0001, "longitude": longitude + 2 * STEP, "pano_id": "east"},
            {"latitude": LATITUDE - 0.0001, "longitude": longitude + 4 * STEP, "pano_id": "far"},
        ],
        "frames": [
            {"camera": {"latitude": LATITUDE - 0.0001, "longitude": longitude, "pano_id": "main"}}
            | item
            | {"heading": 90 + index}
            for index, item in enumerate(frames)
        ],
    }


class ChooseTests(unittest.TestCase):
    POINTS = [point(["12"], 1), point(["10"], 9), point(["14"], 9)]

    def test_only_nearby_numbers_count_and_most_frames_win(self):
        frames = [{"7": 99, "10": 80}, {"7": 99, "14": 90}, {"14": 60}]

        self.assertEqual(
            candidate_eval.choose(self.POINTS, frames, min_confidence=0, min_frames=1), "14"
        )
        self.assertEqual(
            candidate_eval.choose(self.POINTS, frames, min_confidence=70, min_frames=1), "14"
        )
        self.assertIsNone(
            candidate_eval.choose(self.POINTS, frames, min_confidence=70, min_frames=2)
        )
        self.assertIsNone(
            candidate_eval.choose(self.POINTS, [{"7": 99}], min_confidence=0, min_frames=1)
        )

    def test_ties_prefer_confidence_then_nearer_point(self):
        self.assertEqual(
            candidate_eval.choose(
                self.POINTS, [{"10": 90, "14": 95}], min_confidence=0, min_frames=1
            ),
            "14",
        )
        self.assertEqual(
            candidate_eval.choose(
                self.POINTS, [{"14": 90, "12": 90}], min_confidence=0, min_frames=1
            ),
            "12",
        )

    def test_recorded_frame_numbers_include_crops_and_skip_watermarks(self):
        numbers = candidate_eval.recorded_frame_numbers(
            frame("12", "© 2024 Google", crop_texts=("14",))
        )

        self.assertEqual(numbers, {"12": 95, "14": 99})


class CandidateEvalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        source = self.root / "addresses.gpkg"
        write_geopackage(
            source,
            [
                (-9.0, LATITUDE, "10"),
                (-9.0 + STEP, LATITUDE, "12"),
                (-9.0 + 2 * STEP, LATITUDE, "14"),
            ],
        )
        self.database = self.root / "addresses.sqlite"
        build_address_db(source, self.database)
        cases = [
            # Label read once among distractors: OCR rules answer correctly.
            case("c0001", "12", [frame("7", "12"), frame("7")]),
            # Neighbour read twice, label never: OCR rules answer wrongly.
            case("c0002", "12", [frame("14"), frame("14")]),
            # Nothing near is read: OCR abstains, lookup answers the nearest point.
            case("c0003", "12", [frame("7")]),
            # Not labelled: skipped.
            case("c0004", "", [frame("12")], category="no_number_visible"),
        ]
        self.manifest = self.root / "capture" / "manifest.json"
        self.manifest.parent.mkdir()
        self.manifest.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *extra):
        output = StringIO()
        with redirect_stdout(output):
            code = candidate_eval.main(
                [str(self.manifest), "--address-db", str(self.database), *extra]
            )
        return code, output.getvalue()

    def test_recorded_ocr_rules_report_counts_only(self):
        code, output = self.run_main()

        self.assertEqual(code, 0)
        self.assertNotIn("38.7", output)
        summary = json.loads(output)["summary"]
        self.assertEqual((summary["cases"], summary["scored"]), (4, 3))
        self.assertEqual(summary["label_in_candidates"], 3)
        self.assertEqual(summary["label_read"], 1)
        self.assertEqual(summary["candidates_per_case"], {"p50": 3, "p90": 3})
        counts = {
            name: (rule["answered"], rule["correct"], rule["wrong"])
            for name, rule in summary["rules"].items()
        }
        self.assertEqual(counts["lookup"], (3, 3, 0))
        self.assertEqual(counts["ocr_candidates"], (2, 1, 1))
        self.assertEqual(counts["ocr_candidates_2plus"], (1, 0, 1))
        self.assertEqual(counts["ocr_then_lookup"], (3, 2, 1))
        self.assertEqual(counts["ocr_2plus_then_lookup"], (3, 2, 1))

    def test_rerun_needs_image_permission_and_reader_needs_rerun(self):
        for extra in (["--rerun-ocr"], ["--reader", "florence2"]):
            with (
                self.subTest(extra=extra),
                self.assertRaises(SystemExit),
                redirect_stderr(StringIO()),
            ):
                self.run_main(*extra)

    def test_recorded_mode_rejects_frames_without_recorded_ocr(self):
        cases = json.loads(self.manifest.read_text(encoding="utf-8"))["cases"]
        del cases[0]["frames"][0]["ocr"]
        self.manifest.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")
        error = StringIO()

        with self.assertRaises(SystemExit), redirect_stderr(error):
            self.run_main()

        self.assertIn("--rerun-ocr", error.getvalue())

    def test_recorded_mode_passes_over_wide_door_tiles(self):
        cases = json.loads(self.manifest.read_text(encoding="utf-8"))["cases"]
        cases[0]["frames"].append({"heading": 0, "fov": 40, "task": "doors", "doors": []})
        self.manifest.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")

        code, output = self.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["summary"]["candidates_per_case"], {"p50": 3, "p90": 3})

    def test_rerun_uses_stored_images(self):
        cases = json.loads(self.manifest.read_text(encoding="utf-8"))["cases"][:1]
        for index, item in enumerate(cases[0]["frames"]):
            item["image"] = f"{index}.png"
            Image.new("RGB", (20, 20), "white").save(self.manifest.parent / item["image"])
        self.manifest.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")

        with (
            patch.object(
                candidate_eval, "stored_image_numbers", return_value=[{"12": 90}, {"12": 80}]
            ) as stored,
            patch("door_number_detector.core.ocr.DoorNumberOCR"),
        ):
            code, output = self.run_main("--rerun-ocr", "--allow-image-files")

        self.assertEqual(code, 0)
        stored.assert_called_once()
        rules = json.loads(output)["summary"]["rules"]
        self.assertEqual(rules["ocr_candidates_2plus"]["correct"], 1)


class AddressViewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        source = self.root / "addresses.gpkg"
        write_geopackage(
            source,
            [(-9.0 + index * STEP, LATITUDE, str(10 + 2 * index)) for index in range(6)],
        )
        self.database = self.root / "addresses.sqlite"
        build_address_db(source, self.database)
        self.points = AddressPoints(self.database)

    def tearDown(self):
        self.points.close()
        self.temporary.cleanup()

    def test_views_aim_at_nearest_points_from_camera_and_two_neighbours(self):
        target = case("c0001", "12", [frame("12")])

        pairs = grid_capture.address_views(target, self.points, radius_m=12)

        self.assertEqual({camera.pano_id for camera, _ in pairs}, {"main", "west", "east"})
        self.assertEqual({view.fov for _, view in pairs}, {20})
        self.assertEqual({view.pitch for _, view in pairs}, {0, 10})
        main = sorted(round(view.heading) for camera, view in pairs if camera.pano_id == "main")
        # Point 12 is straight north; 10 and 14 are about 38 degrees either side.
        self.assertEqual(main, [0, 0, 38, 38, 322, 322])

    def test_without_nearby_points_views_aim_at_the_target(self):
        target = case("c0001", "12", [frame("12")], longitude=-8.0)
        target["neighbors"] = []

        pairs = grid_capture.address_views(target, self.points)

        self.assertEqual(
            [(round(view.heading), view.pitch) for _, view in pairs], [(0, 0), (0, 10)]
        )

    def test_preview_with_addresses_counts_planned_views_without_a_client(self):
        manifest = self.root / "dev" / "manifest.json"
        manifest.parent.mkdir()
        manifest.write_text(
            json.dumps({"version": 1, "cases": [case("c0001", "12", [frame("12")])]}),
            encoding="utf-8",
        )
        output = StringIO()
        with (
            patch.object(grid_capture, "Config") as config,
            redirect_stdout(output),
        ):
            code = grid_capture.main(
                [
                    str(manifest),
                    "--output",
                    str(self.root / "aimed"),
                    "--aim-addresses",
                    str(self.database),
                ]
            )

        self.assertEqual(code, 0)
        config.assert_not_called()
        report = json.loads(output.getvalue())
        # 4 points from each of 3 cameras at 2 pitches, less one merged heading per pitch
        # from the west camera, where two far points are about 5 degrees apart.
        self.assertEqual(report["max_images"], 22)

    def test_aimed_capture_records_each_frame_camera(self):
        class FakeStreetView:
            def get_image(self, camera, *, heading, pitch, fov):
                return Image.new("RGB", (40, 40), "white")

        target = case("c0001", "12", [frame("12")])
        grid_capture.capture_grid(
            [target],
            self.root / "aimed",
            street_view=FakeStreetView(),
            max_images_per_case=5,
            plan=lambda item: grid_capture.address_views(item, self.points),
        )

        saved = json.loads((self.root / "aimed" / "manifest.json").read_text(encoding="utf-8"))
        frames = saved["cases"][0]["frames"]
        self.assertEqual(len(frames), 5)
        self.assertEqual({item["camera"]["pano_id"] for item in frames}, {"main", "west"})
        self.assertEqual(len(saved["cases"][0]["neighbors"]), 3)


if __name__ == "__main__":
    unittest.main()
