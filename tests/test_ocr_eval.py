import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from door_number_detector.core import ocr_eval
from door_number_detector.core.ocr import OCRReading, OCRSettings
from door_number_detector.core.vlm_reader import ReaderUsage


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
        build.assert_called_once_with("ppocrv5", model_dir, model=None, model_url=None, config=None)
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
            ["--model", "gemini-3.8-flash"],
            ["--reader", "gemini", "--model-dir", str(self.root)],
            ["--reader", "localvlm", "--model", "qwen3-vl"],
            ["--max-regions-per-view", "-1"],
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

    def test_zero_regions_skips_crops(self):
        ocr = ScriptedOcr({40: [reading("12", 0.6)]}, crop=[reading("12", 0.99)])

        report = ocr_eval.evaluate_case(self.case(), base_dir=self.root, ocr=ocr, max_regions=0)

        self.assertEqual(ocr.crop_calls, 0)
        self.assertEqual(report["label_best_confidence"], 60)

    def test_cli_vision_language_reader_reports_usage_and_model(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"version": 1, "cases": [self.case()]}), encoding="utf-8")
        reader = SimpleNamespace(
            model="gemini-3.8-flash", usage=ReaderUsage(calls=3, input_tokens=2100)
        )
        ocr = ScriptedOcr({40: [reading("12", 0.99)]}, crop=[reading("7", 0.99)])
        output = StringIO()
        with (
            patch.object(ocr_eval, "Config") as config,
            patch.object(ocr_eval, "build_reader", return_value=reader) as build,
            patch.object(ocr_eval, "DoorNumberOCR", return_value=ocr) as factory,
            redirect_stdout(output),
        ):
            exit_code = ocr_eval.main(
                [
                    str(manifest),
                    "--allow-image-files",
                    "--reader",
                    "gemini",
                    "--upscale",
                    "1",
                    "--max-regions-per-view",
                    "0",
                    "--summary-only",
                ]
            )

        self.assertEqual(exit_code, 0)
        build.assert_called_once_with(
            "gemini", None, model=None, model_url=None, config=config.return_value
        )
        factory.assert_called_once_with(reader=reader, settings=OCRSettings(upscale=1))
        self.assertEqual(ocr.crop_calls, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["configuration"]["reader_model"], "gemini-3.8-flash")
        self.assertEqual(report["configuration"]["max_regions_per_view"], 0)
        self.assertEqual(report["summary"]["reader_calls"], 3)
        self.assertEqual(report["summary"]["reader_input_tokens"], 2100)
        self.assertEqual(report["summary"]["label_read"], 1)

    def test_cli_workers_run_cases_in_parallel_for_vision_language_readers(self):
        manifest = self.root / "manifest.json"
        cases = [dict(self.case(), id=f"c{index:04d}") for index in range(1, 5)]
        manifest.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")
        reader = SimpleNamespace(model="gemini-3.8-flash", usage=ReaderUsage())
        ocr = ScriptedOcr({40: [reading("12", 0.99)], 41: [reading("12", 0.99)]})
        output = StringIO()
        with (
            patch.object(ocr_eval, "Config"),
            patch.object(ocr_eval, "build_reader", return_value=reader),
            patch.object(ocr_eval, "DoorNumberOCR", return_value=ocr),
            redirect_stdout(output),
        ):
            exit_code = ocr_eval.main(
                [str(manifest), "--allow-image-files", "--reader", "gemini", "--workers", "3"]
            )

        self.assertEqual(exit_code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["configuration"]["workers"], 3)
        self.assertEqual(report["summary"]["scored"], 4)
        self.assertEqual(report["summary"]["label_at_threshold_2plus"], 4)
        self.assertEqual([case["id"] for case in report["cases"]], [case["id"] for case in cases])

    def run_with_checkpoint(self, manifest, checkpoint, ocr, *extra):
        output, errors = StringIO(), StringIO()
        with (
            patch.object(ocr_eval, "DoorNumberOCR", return_value=ocr),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            exit_code = ocr_eval.main(
                [str(manifest), "--allow-image-files", "--checkpoint", str(checkpoint), *extra]
            )
        return exit_code, output.getvalue()

    def test_cli_checkpoint_skips_cases_finished_by_an_earlier_run(self):
        manifest = self.root / "manifest.json"
        cases = [dict(self.case(), id=f"c{index:04d}") for index in range(1, 4)]
        manifest.write_text(json.dumps({"version": 1, "cases": cases}), encoding="utf-8")
        checkpoint = self.root / "progress" / "dev.jsonl"
        first = ScriptedOcr({40: [reading("12", 0.99)]})
        exit_code, output = self.run_with_checkpoint(manifest, checkpoint, first)
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(output)["summary"]["cases_from_checkpoint"], 0)
        lines = checkpoint.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 4)  # the header and one report per case
        self.assertNotIn('"label"', checkpoint.read_text(encoding="utf-8"))
        # The earlier run stopped while writing the third case.
        checkpoint.write_text("\n".join(lines[:3]) + '\n{"id": "c00', encoding="utf-8")

        class CountingOcr(ScriptedOcr):
            calls = 0

            def extract_observations(self, image):
                CountingOcr.calls += 1
                return super().extract_observations(image)

        exit_code, output = self.run_with_checkpoint(
            manifest, checkpoint, CountingOcr({40: [reading("99", 0.99)]})
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(CountingOcr.calls, 3)  # only the third case's three frames
        report = json.loads(output)
        self.assertEqual(report["summary"]["cases_from_checkpoint"], 2)
        self.assertEqual(report["summary"]["label_read"], 2)
        self.assertEqual(len(checkpoint.read_text(encoding="utf-8").splitlines()), 4)

    def test_cli_checkpoint_from_other_settings_is_rejected(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"version": 1, "cases": [self.case()]}), encoding="utf-8")
        checkpoint = self.root / "dev.jsonl"
        ocr = ScriptedOcr({40: [reading("12", 0.99)]})
        self.assertEqual(self.run_with_checkpoint(manifest, checkpoint, ocr)[0], 0)
        with self.assertRaises(SystemExit):
            self.run_with_checkpoint(manifest, checkpoint, ocr, "--confidence-threshold", "90")
        manifest.write_text(
            json.dumps({"version": 1, "cases": [self.case(label="14")]}), encoding="utf-8"
        )
        with self.assertRaises(SystemExit):
            self.run_with_checkpoint(manifest, checkpoint, ocr)

    def test_cli_workers_need_a_vision_language_reader(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"version": 1, "cases": [self.case()]}), encoding="utf-8")
        for options in (["--workers", "2"], ["--reader", "gemini", "--workers", "17"]):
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
