import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from door_number_detector.core import street_transfer
from door_number_detector.core.ocr import OCRReading
from door_number_detector.core.street_model import case_readings
from door_number_detector.core.vlm_reader import GatewayError, ReaderUsage

SETTINGS = {"reader": "gateway", "model": "m", "reasoning_effort": "low", "upscale": 1}


class FakeOCR:
    """Reads the image's width as its number; fails on the widths in `failing`."""

    def __init__(self, failing=()):
        self.failing = set(failing)
        self.widths = []
        self.reader = SimpleNamespace(usage=ReaderUsage())

    def extract_observations(self, image):
        self.widths.append(image.width)
        if image.width in self.failing:
            raise GatewayError("HTTP 500")
        text = str(image.width)
        return [OCRReading(text, 0.99, (0.7, 0.1, 0.30000000000000004, 0.2), (text,))]


class StreetTransferTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.capture = self.root / "capture"
        (self.capture / "cases").mkdir(parents=True)
        camera = {"latitude": 41.5, "longitude": -8.5, "pano_id": "pano", "date": "2024-01"}
        frames = []
        for width in (41, 42, 43):
            name = f"cases/{width}.png"
            Image.new("RGB", (width, 40), "white").save(self.capture / name)
            frames.append({"camera": camera, "heading": width, "fov": 20, "image": name, "ocr": []})
        self.manifest = self.capture / "manifest.json"
        case = {
            "id": "row-7",
            "category": "registry",
            "label": "41",
            "camera": camera,
            "target_latitude": 41.5,
            "target_longitude": -8.5,
            "frames": frames,
        }
        self.manifest.write_text(json.dumps({"version": 1, "cases": [case]}), encoding="utf-8")
        self.archive = self.root / "images.zip"
        self.readings = self.root / "readings.jsonl"
        self.merged = self.capture / "manifest-read.json"

    def read(self, ocr, **options):
        with redirect_stdout(StringIO()):
            return street_transfer.read(
                self.archive, self.readings, ocr=ocr, settings=SETTINGS, workers=1, **options
            )

    def test_pack_read_and_merge_keep_everything_but_the_images_at_home(self):
        packed = street_transfer.pack(self.manifest, self.archive)
        self.assertEqual((packed["frames"], packed["images"]), (3, 3))
        content = self.archive.read_bytes()
        for private in (b"41.5", b"pano", b"row-7", b"2024-01", b"registry", b"manifest"):
            self.assertNotIn(private, content)
        with zipfile.ZipFile(self.archive) as archive:
            for info in archive.infolist():
                self.assertRegex(info.filename, r"^[0-9a-f]{64}\.png$")
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))

        result = self.read(FakeOCR())
        self.assertEqual((result["read_now"], result["missing"]), (3, 0))

        before = self.manifest.read_bytes()
        merged = street_transfer.merge(self.manifest, self.readings, self.merged)
        self.assertEqual(merged["frames_with_readings"], 3)
        self.assertEqual(self.manifest.read_bytes(), before)
        case = json.loads(self.merged.read_text(encoding="utf-8"))["cases"][0]
        self.assertEqual((case["target_latitude"], case["label"]), (41.5, "41"))
        # Each reading went back to its own image, and its box passes the box check.
        numbers = {item.view.heading: item.number for item in case_readings(case)}
        self.assertEqual(numbers, {41: "41", 42: "42", 43: "43"})

    def test_read_resumes_and_retries_only_what_failed(self):
        street_transfer.pack(self.manifest, self.archive)
        first = self.read(FakeOCR(failing={42}))
        self.assertEqual((first["read_now"], first["missing"]), (2, 1))
        self.assertEqual(first["errors"], {"GatewayError: HTTP 500": 1})
        with self.assertRaisesRegex(ValueError, "1 of 3 images have no reading"):
            street_transfer.merge(self.manifest, self.readings, self.merged)
        self.assertFalse(self.merged.exists())
        # An image the gateway keeps refusing can be accepted as read with nothing found.
        accepted = street_transfer.merge(self.manifest, self.readings, self.merged, allow_unread=1)
        self.assertEqual(
            (accepted["frames_with_readings"], accepted["unread_counted_as_empty"]), (2, 1)
        )
        case = json.loads(self.merged.read_text(encoding="utf-8"))["cases"][0]
        numbers = {item.view.heading: item.number for item in case_readings(case)}
        self.assertEqual(numbers, {41: "41", 43: "43"})
        self.merged.unlink()

        with self.readings.open("a", encoding="utf-8") as handle:
            handle.write('{"sha256": "cut sho')
        ocr = FakeOCR()
        second = self.read(ocr)
        self.assertEqual(ocr.widths, [42])
        self.assertEqual((second["already_read"], second["missing"]), (2, 0))
        street_transfer.merge(self.manifest, self.readings, self.merged)

    def test_read_stops_when_the_gateway_is_down(self):
        street_transfer.pack(self.manifest, self.archive)
        ocr = FakeOCR(failing={41, 42, 43})
        with patch.object(street_transfer, "MAX_CONSECUTIVE_ERRORS", 2):
            result = self.read(ocr)
        self.assertTrue(result["stopped_early"])
        self.assertEqual((len(ocr.widths), result["missing"]), (2, 3))

    def test_other_settings_damaged_files_and_foreign_archives_are_refused(self):
        street_transfer.pack(self.manifest, self.archive)
        self.read(FakeOCR())
        with self.assertRaisesRegex(ValueError, "other settings"):
            street_transfer.read(
                self.archive, self.readings, ocr=FakeOCR(), settings=SETTINGS | {"upscale": 2}
            )
        lines = self.readings.read_text(encoding="utf-8").splitlines()
        self.readings.write_text("\n".join([lines[0], "{", *lines[1:]]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "damaged"):
            street_transfer.merge(self.manifest, self.readings, self.merged)
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("../x.png", b"")
        self.readings.unlink()
        with self.assertRaisesRegex(ValueError, "made by pack"):
            self.read(FakeOCR())

    def test_merge_never_replaces_the_original_and_stays_next_to_it(self):
        for output in (self.manifest, self.root / "elsewhere.json"):
            with self.assertRaises(ValueError):
                street_transfer.merge(self.manifest, self.readings, output)

    def test_cli_prints_counts_only(self):
        output = StringIO()
        with redirect_stdout(output):
            code = street_transfer.main(["pack", str(self.manifest), "--output", str(self.archive)])
        self.assertEqual(code, 0)
        self.assertEqual(set(json.loads(output.getvalue())), {"frames", "images", "bytes"})
        reader = SimpleNamespace(model="m", reasoning_effort="low", usage=ReaderUsage())
        ocr = FakeOCR(failing={41})
        ocr.reader = reader
        output = StringIO()
        arguments = ["read", str(self.archive), "--output", str(self.readings)]
        with (
            patch.object(street_transfer, "Config"),
            patch.object(street_transfer, "build_reader", return_value=reader),
            patch.object(street_transfer, "DoorNumberOCR", return_value=ocr),
            redirect_stdout(output),
        ):
            code = street_transfer.main(arguments)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(output.getvalue())["missing"], 1)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            street_transfer.main([*arguments, "--workers", "99"])


if __name__ == "__main__":
    unittest.main()
