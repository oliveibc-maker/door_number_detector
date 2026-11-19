import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from door_number_detector.core import ocr_eval
from door_number_detector.core.ocr import OCRReading, OCRSettings


class ScriptedOcr:
    """Returns readings keyed by image width so each stored frame can differ."""

    def __init__(self, full, crop=()):
        self.full = full
        self.crop = list(crop)
        self.crop_calls = 0

    def extract_observations(self, image):
        return list(self.full.get(image.width, []))

    def extract_crop_observations(self, image):
        self.crop_calls += 1
        return list(self.crop)


def reading(text, confidence, box=(0.2, 0.2, 0.1, 0.1)):
    return OCRReading(text, confidence, box, (text,) if text.isdigit() else ())


class OcrEvalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        for width in (40, 41, 42):
            Image.new("RGB", (width, 40), "white").save(self.root / f"{width}.png")

    def tearDown(self):
        self.temporary.cleanup()

    def case(self, label="12"):
        return {
            "id": "c0001",
            "category": "visible",
            "label": label,
            "camera": {"latitude": 0, "longitude": 0},
            "heading": 90,
            "frames": [
                {"heading": heading, "fov": 30, "image": f"{width}.png"}
                for heading, width in ((90, 40), (115, 41), (65, 42))
            ],
        }

    def test_counts_label_reads_and_repeated_distractors(self):
        ocr = ScriptedOcr(
            {
                40: [reading("12", 0.99), reading("7", 0.995)],
                41: [reading("12", 0.995), reading("7", 0.99)],
                42: [reading("12", 0.5)],
            }
        )

        report = ocr_eval.evaluate_case(self.case(), base_dir=self.root, ocr=ocr)

        self.assertTrue(report["scored"])
        self.assertEqual(report["images"], 3)
        self.assertTrue(report["label_read"])
        self.assertEqual(report["label_best_confidence"], 100)
        self.assertEqual(report["label_images_at_threshold"], 2)
        self.assertEqual(report["distractors_at_threshold"], 1)
        self.assertEqual(report["distractors_at_threshold_2plus"], 1)

    def test_crop_readings_of_proposed_regions_count(self):
        ocr = ScriptedOcr({40: [reading("12", 0.6)]}, crop=[reading("12", 0.99)])

        report = ocr_eval.evaluate_case(self.case(), base_dir=self.root, ocr=ocr)

        self.assertEqual(ocr.crop_calls, 1)
        self.assertEqual(report["label_images_at_threshold"], 1)

    def test_unparseable_labels_are_not_scored(self):
        report = ocr_eval.evaluate_case(
            self.case(label="SN"), base_dir=self.root, ocr=ScriptedOcr({})
        )

        self.assertFalse(report["scored"])
        self.assertNotIn("label_read", report)
        self.assertEqual(ocr_eval.summarize([report])["scored"], 0)

    def test_cli_summary_is_count_only_and_uses_requested_settings(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(
            json.dumps({"version": 1, "cases": [self.case(label="4821")]}), encoding="utf-8"
        )
        ocr = ScriptedOcr({40: [reading("4821", 0.99)], 41: [reading("4821", 0.99)]})
        output = StringIO()
        with (
            patch.object(ocr_eval, "DoorNumberOCR", return_value=ocr) as factory,
            redirect_stdout(output),
        ):
            exit_code = ocr_eval.main(
                [
                    str(manifest),
                    "--allow-image-files",
                    "--upscale",
                    "3",
                    "--det-limit-side-len",
                    "1920",
                    "--summary-only",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertNotIn("4821", output.getvalue())
        factory.assert_called_once_with(
            reader=None, settings=OCRSettings(upscale=3, det_limit_side_len=1920)
        )
        report = json.loads(output.getvalue())
        self.assertEqual(set(report), {"configuration", "summary"})
        self.assertEqual(report["summary"]["label_at_threshold_2plus"], 1)

    def test_cli_uses_an_alternative_reader_from_its_model_directory(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"version": 1, "cases": [self.case()]}), encoding="utf-8")
        model_dir = self.root / "ppocrv5-models"
        reader = object()
        output = StringIO()
        with (
            patch.object(ocr_eval, "build_reader", return_value=reader) as build,
            patch.object(ocr_eval, "DoorNumberOCR", return_value=ScriptedOcr({})) as factory,
            redirect_stdout(output),
        ):
            exit_code = ocr_eval.main(
                [
                    str(manifest),
                    "--allow-image-files",
                    "--reader",
                    "ppocrv5",
                    "--model-dir",
                    str(model_dir),
                    "--summary-only",
                ]
            )

        self.assertEqual(exit_code, 0)
        build.assert_called_once_with("ppocrv5", model_dir)
        factory.assert_called_once_with(reader=reader, settings=OCRSettings())
        configuration = json.loads(output.getvalue())["configuration"]
        self.assertEqual(configuration["reader"], "ppocrv5")
        self.assertEqual(configuration["reader_model"], "ppocrv5-models")

    def test_cli_rejects_reader_option_mismatches(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"version": 1, "cases": [self.case()]}), encoding="utf-8")
        invalid = (
            ["--reader", "ppocrv5"],
            ["--reader", "florence2", "--model-dir", str(self.root), "--det-db-thresh", "0.1"],
            ["--model-dir", str(self.root)],
        )
        for options in invalid:
            with (
                self.subTest(options=options),
                patch.object(ocr_eval, "DoorNumberOCR") as factory,
                redirect_stderr(StringIO()),
                self.assertRaises(SystemExit),
            ):
                ocr_eval.main([str(manifest), "--allow-image-files", *options])
            factory.assert_not_called()

    def test_cli_requires_explicit_image_permission(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            ocr_eval.main([str(self.root / "manifest.json")])


if __name__ == "__main__":
    unittest.main()
