import hashlib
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
        self.assertEqual(
            set(json.loads(output.getvalue())), {"frames", "images", "door_images", "bytes"}
        )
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


DOOR = {"box": [0.1, 0.2, 0.3, 0.6], "kind": "door", "number_visible": "no", "number_text": ""}


def drawn_door_record(**changes):
    left, top, right, bottom = street_transfer.PROBE_DOOR
    return DOOR | {"box": [left, top, right - left, bottom - top]} | changes


class FakeDoorReader:
    """Lists one door per tile, as wide as the image is; the probe gets `probe`."""

    def __init__(self, *, probe=None, failing=()):
        self.model, self.reasoning_effort = "m", "low"
        self.usage = ReaderUsage()
        self.probe = [drawn_door_record()] if probe is None else probe
        self.failing = set(failing)
        self.widths = []

    def doors(self, image):
        width = image.shape[1]
        if width == 640:
            if isinstance(self.probe, Exception):
                raise self.probe
            return self.probe
        self.widths.append(width)
        if width in self.failing:
            raise GatewayError("HTTP 500")
        return [DOOR | {"number_text": str(width)}]


class DoorTransferTests(unittest.TestCase):
    """A capture whose number tiles are read already, with two wide door tiles added."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.capture = self.root / "capture"
        (self.capture / "cases").mkdir(parents=True)
        camera = {"latitude": 41.5, "longitude": -8.5, "pano_id": "pano"}
        read = {"text": "9", "confidence": 0.99, "box": [0.1, 0.1, 0.2, 0.2]}
        frames = []
        for width, task in ((41, None), (51, "doors"), (52, "doors")):
            name = f"cases/{width}.png"
            Image.new("RGB", (width, 40), "white").save(self.capture / name)
            frame = {"camera": camera, "heading": width, "fov": 20, "image": name}
            if task is None:
                frame["ocr"] = [read]
            else:
                frame |= {"task": task, "fov": 40, "doors": [], "unread": True}
            frames.append(frame)
        self.manifest = self.capture / "manifest-luna.json"
        case = {"id": "c0001", "category": "visible", "label": "9", "camera": camera}
        self.manifest.write_text(
            json.dumps({"version": 1, "cases": [case | {"frames": frames}]}), encoding="utf-8"
        )
        self.archive = self.root / "doors.zip"
        self.readings = self.root / "doors.jsonl"
        self.merged = self.capture / "manifest-step3.json"

    def read(self, reader):
        ocr = FakeOCR()
        ocr.reader = reader
        with redirect_stdout(StringIO()):
            result = street_transfer.read(
                self.archive, self.readings, ocr=ocr, settings=SETTINGS, workers=1
            )
        return result, ocr

    def frames(self, path):
        return json.loads(path.read_text(encoding="utf-8"))["cases"][0]["frames"]

    def test_door_tiles_travel_marked_and_come_back_as_doors(self):
        packed = street_transfer.pack(self.manifest, self.archive, tasks=("doors",))
        self.assertEqual((packed["frames"], packed["door_images"]), (2, 2))
        with zipfile.ZipFile(self.archive) as archive:
            for name in archive.namelist():
                self.assertRegex(name, r"^[0-9a-f]{64}\.doors\.png$")

        result, ocr = self.read(FakeDoorReader())

        self.assertEqual((result["read_now"], result["door_images"]), (2, 2))
        self.assertEqual(result["settings"]["tasks"], ["doors"])
        self.assertEqual(ocr.widths, [])  # no number reading of a wide tile
        merged = street_transfer.merge(self.manifest, self.readings, self.merged)
        self.assertEqual((merged["frames"], merged["frames_left_as_they_were"]), (2, 1))
        number, first, second = self.frames(self.merged)
        self.assertEqual(number["ocr"][0]["text"], "9")
        self.assertEqual(
            [first["doors"][0]["number_text"], second["doors"][0]["number_text"]], ["51", "52"]
        )
        self.assertNotIn("unread", first)

    def test_both_kinds_are_packed_by_default(self):
        packed = street_transfer.pack(self.manifest, self.archive)

        self.assertEqual((packed["images"], packed["door_images"]), (3, 2))
        result, ocr = self.read(FakeDoorReader())
        self.assertEqual(result["settings"]["tasks"], ["doors", "number"])
        self.assertEqual(ocr.widths, [41])
        merged = street_transfer.merge(self.manifest, self.readings, self.merged)
        self.assertEqual(merged["frames_with_readings"], 3)

    def test_an_unread_door_tile_stays_marked_and_can_be_read_later(self):
        street_transfer.pack(self.manifest, self.archive, tasks=("doors",))
        result, _ = self.read(FakeDoorReader(failing={52}))
        self.assertEqual(result["missing"], 1)
        with self.assertRaisesRegex(ValueError, "1 of 2 images have no reading"):
            street_transfer.merge(self.manifest, self.readings, self.merged)
        street_transfer.merge(self.manifest, self.readings, self.merged, allow_unread=1)
        self.assertEqual(
            [frame.get("unread", False) for frame in self.frames(self.merged)],
            [False, False, True],
        )
        reader = FakeDoorReader()
        result, _ = self.read(reader)
        self.assertEqual((result["already_read"], reader.widths), (1, [52]))

    def test_damaged_door_readings_are_refused(self):
        street_transfer.pack(self.manifest, self.archive, tasks=("doors",))
        self.read(FakeDoorReader())
        lines = self.readings.read_text(encoding="utf-8").splitlines()
        broken = json.loads(lines[1])
        broken["doors"][0]["kind"] = "window"
        self.readings.write_text(
            "\n".join([lines[0], json.dumps(broken), *lines[2:]]), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "damaged"):
            street_transfer.merge(self.manifest, self.readings, self.merged)

    def test_a_capture_without_the_chosen_tiles_is_not_packed(self):
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        manifest["cases"][0]["frames"] = manifest["cases"][0]["frames"][:1]
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "chosen tiles"):
            street_transfer.pack(self.manifest, self.archive, tasks=("doors",))

    def test_readings_files_from_before_door_tiles_still_merge(self):
        digest = hashlib.sha256((self.capture / "cases/41.png").read_bytes()).hexdigest()
        self.readings.write_text(
            json.dumps({"settings": SETTINGS}) + "\n" + json.dumps({"sha256": digest, "ocr": []}),
            encoding="utf-8",
        )

        merged = street_transfer.merge(self.manifest, self.readings, self.merged)

        self.assertEqual((merged["frames"], merged["frames_left_as_they_were"]), (1, 2))

    def command(self, reader, *extra):
        ocr = FakeOCR()
        ocr.reader = reader
        output = StringIO()
        with (
            patch.object(street_transfer, "Config"),
            patch.object(street_transfer, "build_reader", return_value=reader),
            patch.object(street_transfer, "DoorNumberOCR", return_value=ocr),
            redirect_stdout(output),
        ):
            code = street_transfer.main(
                ["read", str(self.archive), "--output", str(self.readings), *extra]
            )
        return code, output.getvalue()

    def test_door_tiles_are_read_only_after_the_drawn_door(self):
        street_transfer.pack(self.manifest, self.archive, tasks=("doors",))
        # Coordinates the wrong way round, as from a model that put x first.
        left, top, right, bottom = street_transfer.PROBE_DOOR
        swapped = drawn_door_record(box=[top, left, bottom - top, right - left])
        for probe in ([swapped], [], GatewayError("HTTP 400")):
            with self.subTest(probe=probe):
                reader = FakeDoorReader(probe=probe)
                code, output = self.command(reader)
                self.assertEqual(code, 4)
                self.assertFalse(json.loads(output)["door_probe"]["drawn_door_ok"])
                self.assertEqual(reader.widths, [])
                self.assertFalse(self.readings.exists())
        reader = FakeDoorReader()
        code, output = self.command(reader)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.splitlines()[0])["door_probe"]["drawn_door_overlap"], 1.0
        )
        self.assertEqual(sorted(reader.widths), [51, 52])

    def test_the_probe_can_be_skipped(self):
        street_transfer.pack(self.manifest, self.archive, tasks=("doors",))
        code, output = self.command(FakeDoorReader(probe=[]), "--skip-door-probe")
        self.assertEqual(code, 0)
        self.assertNotIn("door_probe", output)

    def test_the_probe_picture_has_a_door_where_it_is_expected(self):
        image = street_transfer.probe_door_image()
        left, top, right, bottom = street_transfer.PROBE_DOOR
        inside = image.getpixel((round((left + right) * 320), round((top + bottom) * 320)))
        wall = image.getpixel((round((right + 0.1) * 640), round((top + 0.35) * 640)))
        self.assertNotEqual(inside, wall)


if __name__ == "__main__":
    unittest.main()
