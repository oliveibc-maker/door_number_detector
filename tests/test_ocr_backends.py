import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from door_number_detector.core.ocr import DoorNumberOCR
from door_number_detector.core.ocr_backends import (
    PPOCRv5Reader,
    build_reader,
    florence_lines,
)


class FakePPOCRv5Engine:
    def __init__(self, pages):
        self.pages = pages
        self.images = []

    def predict(self, image):
        self.images.append(image)
        return self.pages


def join_tokens(tokens):
    return "".join(token.replace("Ġ", " ") for token in tokens)


class PPOCRv5ReaderTests(unittest.TestCase):
    def test_converts_results_to_paddle_2_lines_that_door_number_ocr_reads(self):
        engine = FakePPOCRv5Engine(
            [
                {
                    "rec_texts": ["275", "Google"],
                    "rec_scores": [0.995, 0.9],
                    "rec_polys": [
                        np.array([[20, 40], [100, 40], [100, 60], [20, 60]]),
                        np.array([[0, 180], [40, 180], [40, 196], [0, 196]]),
                    ],
                }
            ]
        )
        ocr = DoorNumberOCR(reader=PPOCRv5Reader(Path("unused"), engine=engine))

        readings = ocr.extract_observations(Image.new("RGB", (100, 100), "white"))

        self.assertEqual(engine.images[0].shape, (200, 200, 3))
        self.assertEqual([reading.text for reading in readings], ["275", "Google"])
        self.assertEqual(readings[0].number_candidates, ("275",))
        self.assertAlmostEqual(readings[0].confidence, 0.995)
        for actual, expected in zip(readings[0].box, (0.1, 0.2, 0.4, 0.1), strict=True):
            self.assertAlmostEqual(actual, expected)

    def test_empty_result_gives_no_readings(self):
        engine = FakePPOCRv5Engine([{"rec_texts": [], "rec_scores": [], "rec_polys": []}])
        ocr = DoorNumberOCR(reader=PPOCRv5Reader(Path("unused"), engine=engine))

        self.assertEqual(ocr.extract_observations(Image.new("RGB", (50, 50), "white")), [])

    def test_missing_model_directories_are_rejected_before_import(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "PP-OCRv5_server_det").mkdir()
            with self.assertRaisesRegex(ValueError, "PP-OCRv5_server_rec"):
                PPOCRv5Reader(Path(directory))


class FlorenceLinesTests(unittest.TestCase):
    QUAD = ["<loc_639>", "<loc_525>", "<loc_711>", "<loc_525>"]
    QUAD += ["<loc_711>", "<loc_555>", "<loc_639>", "<loc_555>"]

    def test_text_tokens_then_eight_locations_make_one_line(self):
        tokens = ["<s>", "275", *self.QUAD, "@", "Ġ20", "26", "ĠGoogle", *self.QUAD, "</s>"]
        probabilities = [1.0, 0.98, *[0.3] * 8, 0.8, 0.5, 0.9, 1.0, *[0.3] * 8, 1.0]

        lines = florence_lines(tokens, probabilities, 640, 640, join_tokens)

        self.assertEqual([line[1][0] for line in lines], ["275", "@ 2026 Google"])
        self.assertAlmostEqual(lines[0][1][1], 0.98)
        self.assertAlmostEqual(lines[1][1][1], 0.8 * 0.5 * 0.9 * 1.0)
        self.assertEqual(
            [[round(x, 2), round(y, 2)] for x, y in lines[0][0]],
            [[409.28, 336.32], [455.36, 336.32], [455.36, 355.52], [409.28, 355.52]],
        )

    def test_incomplete_location_runs_and_empty_text_are_dropped(self):
        tokens = ["12", *self.QUAD[:3], "34", *self.QUAD, *self.QUAD, "56", *self.QUAD[:5]]

        lines = florence_lines(tokens, [0.9] * len(tokens), 100, 100, join_tokens)

        self.assertEqual([line[1][0] for line in lines], ["34"])

    def test_lines_are_read_by_door_number_ocr(self):
        class Reader:
            def ocr(self, image):
                height, width = image.shape[:2]
                tokens = ["63", "A", *FlorenceLinesTests.QUAD]
                return [florence_lines(tokens, [0.99, 0.98, *[0.1] * 8], width, height, "".join)]

        readings = DoorNumberOCR(reader=Reader()).extract_observations(
            Image.new("RGB", (640, 640), "white")
        )

        self.assertEqual(readings[0].number_candidates, ("63A",))
        self.assertAlmostEqual(readings[0].confidence, 0.99 * 0.98)


class BuildReaderTests(unittest.TestCase):
    def test_paddle_uses_the_production_reader(self):
        self.assertIsNone(build_reader("paddle", None))

    def test_alternative_readers_require_a_model_directory(self):
        for name in ("ppocrv5", "florence2"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "--model-dir"):
                build_reader(name, None)

    def test_missing_florence_directory_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            build_reader("florence2", Path("/nonexistent/florence"))

    def test_unknown_reader_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown reader"):
            build_reader("other", Path("."))

    def test_import_loads_no_optional_ocr_library(self):
        code = (
            "import sys, door_number_detector.core.ocr_eval; "
            "print(sorted({'paddleocr', 'torch', 'transformers'} & set(sys.modules)))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )

        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
