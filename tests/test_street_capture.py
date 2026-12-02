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


class DoorPlanTests(unittest.TestCase):
    def test_every_panorama_on_the_road_gets_six_tiles_across_it(self):
        cameras = road_cameras(-10, 0, 10, road_heading=None)
        side_street = CameraPosition(*offset(0, 30), None, False, "side")

        plan = street_capture.door_plan([*cameras, side_street])

        self.assertEqual(len(plan), 18)
        self.assertEqual({camera.pano_id for camera, _ in plan}, {"p0", "p1", "p2"})
        headings = {round(view.heading) % 360 for _, view in plan}
        self.assertEqual(headings, {140, 180, 220, 320, 0, 40})

    def test_a_lone_panorama_without_a_heading_gets_none(self):
        self.assertEqual(street_capture.door_plan(road_cameras(0, road_heading=None)), [])
        self.assertEqual(len(street_capture.door_plan(road_cameras(0))), 6)
        self.assertEqual(street_capture.door_plan([]), [])


class DoorCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "street"
        self.street_view = CapturingStreetView(road_cameras(-20, -10, 0, 10, 20, 30))
        self.listed = []

    def tearDown(self):
        self.temporary.cleanup()

    def list_doors(self, image):
        self.listed.append(image.size)
        return [
            {"box": [0.1, 0.1, 0.2, 0.5], "kind": "door", "number_visible": "no", "number_text": ""}
        ]

    def capture(self, **options):
        return street_capture.capture_street_set(
            workbook(offset(0, 7)),
            self.root,
            street_view=self.street_view,
            max_addresses=1,
            **options,
        )

    def manifest(self):
        return json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))["cases"]

    def test_doors_adds_wide_tiles_marked_with_their_task(self):
        summary = self.capture(ocr_service=FakeOCR(), doors=True, door_reader=self.list_doors)

        self.assertEqual((summary["door_tile_attempts"], summary["door_tiles_saved"]), (30, 30))
        self.assertEqual(summary["estimated_image_cost_eur"], 0.64)
        frames = self.manifest()[0]["frames"]
        wide = [frame for frame in frames if frame["task"] == "doors"]
        self.assertEqual(len(wide), 30)
        self.assertEqual({(frame["fov"], frame["pitch"]) for frame in wide}, {(40, -5)})
        self.assertEqual(wide[0]["doors"][0]["kind"], "door")
        self.assertNotIn("ocr", wide[0])
        self.assertEqual(wide[0]["image"], "cases/c0001/d001.png")
        self.assertTrue((self.root / wide[-1]["image"]).is_file())
        self.assertEqual(len(self.listed), 30)
        narrow = [frame for frame in frames if frame["task"] == "number"]
        self.assertEqual(narrow[0]["image"], "cases/c0001/001.png")
        self.assertNotIn("unread", narrow[0])

    def test_unread_captures_are_marked(self):
        self.capture(ocr_service=None, doors=True)

        frames = self.manifest()[0]["frames"]
        self.assertTrue(all(frame["unread"] for frame in frames))
        self.assertEqual({tuple(frame.get("doors", frame.get("ocr"))) for frame in frames}, {()})

    def test_a_reader_failure_leaves_the_tile_unread(self):
        def failing(image):
            raise RuntimeError("down")

        summary = self.capture(ocr_service=FakeOCR(), doors=True, door_reader=failing)

        self.assertEqual(summary["reader_errors"], 30)
        wide = [frame for frame in self.manifest()[0]["frames"] if frame["task"] == "doors"]
        self.assertTrue(all(frame["unread"] and frame["doors"] == [] for frame in wide))

    def test_wide_tiles_are_added_to_an_existing_capture_once(self):
        self.capture(ocr_service=FakeOCR())
        manifest = self.root / "manifest.json"
        before = manifest.read_bytes()
        narrow = self.manifest()[0]["frames"]
        requests = len(self.street_view.requests)
        metadata = self.street_view.metadata_calls

        preview = street_capture.door_tile_preview(self.manifest())
        self.assertEqual((preview["panoramas"], preview["tiles"]), (5, 30))
        first = street_capture.add_door_tiles(
            manifest, street_view=self.street_view, door_reader=self.list_doors
        )
        again = street_capture.add_door_tiles(manifest, street_view=self.street_view)

        self.assertEqual((first["door_tile_attempts"], first["door_tiles_saved"]), (30, 30))
        self.assertEqual(first["estimated_image_cost_eur"], 0.192)
        self.assertEqual((again["door_tile_attempts"], again["cases_already_complete"]), (0, 1))
        self.assertEqual(len(self.street_view.requests), requests + 30)
        self.assertEqual(self.street_view.metadata_calls, metadata)
        frames = self.manifest()[0]["frames"]
        self.assertEqual(frames[: len(narrow)], narrow)
        self.assertEqual(len(frames), len(narrow) + 30)
        backup = self.root / "manifest.before-doors.json"
        self.assertEqual(backup.read_bytes(), before)

    def test_tiles_that_failed_to_download_are_fetched_on_the_next_run(self):
        self.capture(ocr_service=FakeOCR())
        manifest = self.root / "manifest.json"
        working = self.street_view.get_image

        def flaky(camera, *, heading, pitch, fov):
            if fov == 40 and camera.pano_id == "p2":
                raise OSError("dropped")
            return working(camera, heading=heading, pitch=pitch, fov=fov)

        self.street_view.get_image = flaky
        first = street_capture.add_door_tiles(manifest, street_view=self.street_view)
        self.street_view.get_image = working
        second = street_capture.add_door_tiles(manifest, street_view=self.street_view)

        self.assertEqual((first["door_tiles_saved"], first["fetch_errors"]), (24, 6))
        self.assertEqual(second["door_tiles_saved"], 6)
        images = [frame["image"] for frame in self.manifest()[0]["frames"]]
        self.assertEqual(len(images), len(set(images)))

    def test_foreign_manifests_are_refused(self):
        self.root.mkdir(parents=True)
        manifest = self.root / "manifest.json"
        manifest.write_text(
            json.dumps({"version": 1, "cases": [{"id": "../c1", "frames": []}]}), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "case id"):
            street_capture.add_door_tiles(manifest, street_view=self.street_view)
        self.assertEqual(list(self.root.iterdir()), [manifest])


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

    def test_preview_with_doors_counts_both_sets_of_tiles(self):
        with patch.object(street_capture, "StreetViewFetcher") as fetcher:
            code, output, _ = self.run_main("--max-addresses", "2", "--doors", "--skip-reading")

        self.assertEqual(code, 0)
        fetcher.assert_not_called()
        report = json.loads(output)
        self.assertEqual(report["max_door_tiles_per_address"], 30)
        self.assertEqual(report["max_tiles"], 200)
        self.assertEqual(report["max_image_cost_eur"], 1.28)
        self.assertIsNone(report["reader"])

    def number_capture(self):
        """An unread number-tile capture of one address, to add door tiles to."""
        manifest = self.root / "out" / "manifest.json"
        street_capture.capture_street_set(
            workbook(offset(0, 6)),
            manifest.parent,
            street_view=CapturingStreetView(road_cameras(-10, 0, 10)),
            ocr_service=None,
            max_addresses=1,
        )
        return manifest

    def doors_only(self, manifest, *extra):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = street_capture.main(["--doors-only", "--manifest", str(manifest), *extra])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def test_doors_only_previews_the_exact_tiles_without_a_client(self):
        manifest = self.number_capture()
        with (
            patch.object(street_capture, "Config") as config,
            patch.object(street_capture, "StreetViewFetcher") as fetcher,
        ):
            code, output, _ = self.doors_only(manifest, "--skip-reading")

        self.assertEqual(code, 0)
        config.assert_not_called()
        fetcher.assert_not_called()
        report = json.loads(output)
        self.assertEqual((report["cases"], report["panoramas"], report["tiles"]), (1, 3, 18))
        self.assertEqual(report["image_cost_eur"], 0.1152)
        self.assertTrue(report["confirmation_required"])
        self.assertNotIn("41.", output)

    def test_doors_only_captures_after_confirmation(self):
        config = type(
            "Config",
            (),
            {"google_api_key": "key", "street_view_size": "640x640", "https_proxy": "http://p"},
        )
        manifest = self.number_capture()
        street_view = CapturingStreetView(road_cameras(-10, 0, 10))
        with (
            patch.object(street_capture, "Config", return_value=config()),
            patch.object(street_capture, "StreetViewFetcher", return_value=street_view),
            patch.object(street_capture, "build_reader") as reader,
        ):
            code, output, _ = self.doors_only(manifest, "--skip-reading", "--confirm-spend")

        self.assertEqual(code, 0)
        reader.assert_not_called()
        self.assertEqual(json.loads(output)["door_tiles_saved"], 18)
        self.assertEqual({fov for _, _, _, fov in street_view.requests}, {40})

    def test_doors_need_a_reader_that_lists_them(self):
        for arguments in (["--doors"], ["--doors", "--reader", "paddle"]):
            with self.subTest(arguments=arguments):
                code, _, errors = self.run_main("--max-addresses", "1", *arguments)
                self.assertEqual(code, 2)
                self.assertIn("lists doors", errors)
        code, output, _ = self.run_main("--max-addresses", "1", "--doors", "--reader", "gateway")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["reader"], "gateway")

    def test_the_two_ways_of_running_do_not_mix(self):
        for arguments in (
            ["--doors-only"],
            ["--doors-only", "--manifest", "m.json", "--output", "o"],
            ["--max-addresses", "1", "--manifest", "m.json"],
            [],
        ):
            with self.subTest(arguments=arguments):
                code, _, errors = self.run_main(*arguments)
                self.assertEqual(code, 2, errors)

    def test_invalid_arguments_are_rejected(self):
        code, _, errors = self.run_main("--max-addresses", "0")
        self.assertEqual(code, 2)
        self.assertIn("--max-addresses", errors)
        code, _, errors = self.run_main("--max-addresses", "1", "--max-panoramas", "11")
        self.assertEqual(code, 2)
