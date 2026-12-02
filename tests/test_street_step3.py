import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
from PIL import Image
from support.street_synthetic import street
from test_address_points import write_geopackage
from test_panoramas import FakeStreetView

from door_number_detector.core import street_capture, street_transfer
from door_number_detector.core.address_points import build_address_db
from door_number_detector.core.google_street_view import StreetViewFetcher
from door_number_detector.core.vlm_reader import ReaderUsage

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "street_step3.py"
COLUMNS = ["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE", "MANUAL_CATEGORY"]


def load():
    spec = importlib.util.spec_from_file_location("street_step3", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unique_image(number):
    return Image.new("RGB", (16, 16), (number % 256, number // 256 % 256, 7))


class ImageStreetView(FakeStreetView):
    def __init__(self, cameras):
        super().__init__(cameras)
        self.images = 0

    def get_image(self, camera, *, heading, pitch, fov):
        self.images += 1
        return unique_image(self.images + 1000)


class EmptyReader:
    """Stands in for the gateway on the PC: every tile read, nothing found."""

    def __init__(self):
        self.reader = self
        self.usage = ReaderUsage()

    def extract_observations(self, image):
        return []

    def doors(self, image):
        return []


class StreetStep3Tests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.script = load()
        self.layout = street(seed=3)
        picks = [
            index
            for index, door in enumerate(self.layout.doors)
            if door.number and abs(door.along) < 15
        ][:2]
        dev = self.layout.case(picks[0], doors=False)
        for number, frame in enumerate(dev["frames"]):
            frame["image"] = f"cases/c0001/{number:03d}.png"
            (self.root / "dev" / "cases" / "c0001").mkdir(parents=True, exist_ok=True)
            unique_image(number).save(self.root / "dev" / frame["image"])
        dev["id"] = "c0001"
        self.dev_manifest = self.root / "dev" / "manifest-luna.json"
        self.dev_manifest.write_text(json.dumps({"version": 1, "cases": [dev]}), encoding="utf-8")
        for name, index, category in (
            ("dev.xlsx", picks[0], "visible"),
            ("holdout.xlsx", picks[1], ""),
        ):
            latitude, longitude = self.layout.latitude_longitude(*self.layout.target(index))
            pd.DataFrame(
                [(7, self.layout.doors[index].number, latitude, longitude, category)],
                columns=COLUMNS,
            ).to_excel(self.root / name, index=False)
        write_geopackage(self.root / "adr.gpkg", [])
        build_address_db(self.root / "adr.gpkg", self.root / "ine.sqlite")
        self.paths = [
            "--dev-manifest",
            str(self.dev_manifest),
            "--dev-rows",
            str(self.root / "dev.xlsx"),
            "--holdout-rows",
            str(self.root / "holdout.xlsx"),
            "--holdout-capture",
            str(self.root / "holdout"),
            "--address-db",
            str(self.root / "ine.sqlite"),
            "--transfer",
            str(self.root / "transfer"),
            "--results",
            str(self.root / "results"),
        ]

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *arguments):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = self.script.main([*arguments, *self.paths])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def capture(self):
        street_view = ImageStreetView([self.layout.camera(item) for item in self.layout.panoramas])
        config = SimpleNamespace(google_api_key="key", street_view_size="640x640", https_proxy="")
        fetcher = MagicMock(return_value=street_view)
        fetcher.heading_to_target = StreetViewFetcher.heading_to_target
        fetcher.distance_m = StreetViewFetcher.distance_m
        with (
            patch.object(street_capture, "Config", return_value=config),
            patch.object(street_capture, "StreetViewFetcher", fetcher),
        ):
            return self.run_main("--confirm-spend"), street_view

    def test_without_confirmation_it_only_previews(self):
        with (
            patch.object(street_capture, "Config") as config,
            patch.object(street_capture, "StreetViewFetcher") as fetcher,
        ):
            code, output, _ = self.run_main()

        self.assertEqual(code, 0, output)
        config.assert_not_called()
        fetcher.assert_not_called()
        # 30 wide tiles for the dev case and at most 100 images for the holdout row.
        self.assertIn("At most 130 images, EUR 0.83", output)
        self.assertIn("Nothing was spent", output)
        self.assertNotIn("41.0", output)
        self.assertFalse((self.root / "holdout").exists())

    def test_capture_packs_both_sets_and_finish_gives_the_combined_gate(self):
        (code, output, errors), street_view = self.capture()

        self.assertEqual(code, 0, output + errors)
        self.assertGreater(street_view.images, 30)
        transfer = self.root / "transfer"
        for name in (self.script.DEV_ZIP, self.script.HOLDOUT_ZIP):
            self.assertTrue((transfer / name).is_file())
        saved = json.loads((self.root / "results" / "capture.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["dev_capture"]["door_tiles_saved"], 30)
        self.assertEqual(saved["dev_pack"]["images"], saved["dev_pack"]["door_images"])
        self.assertGreater(saved["holdout_pack"]["images"], saved["holdout_pack"]["door_images"])

        code, output, _ = self.run_main("finish")
        self.assertEqual(code, 1)
        self.assertIn("not in the transfer folder", output)

        for archive, readings in (
            (self.script.DEV_ZIP, self.script.DEV_READINGS),
            (self.script.HOLDOUT_ZIP, self.script.HOLDOUT_READINGS),
        ):
            with redirect_stdout(StringIO()):
                street_transfer.read(
                    transfer / archive,
                    transfer / readings,
                    ocr=EmptyReader(),
                    settings={"reader": "gateway"},
                )
        code, output, errors = self.run_main("finish")

        self.assertEqual(code, 0, output + errors)
        gate = json.loads((self.root / "results" / "gate.json").read_text(encoding="utf-8"))
        self.assertEqual(
            (gate["rows"], gate["scored"], gate["answered"]), ("confirmed and holdout", 2, 0)
        )
        self.assertIsNone(gate["passes"])
        self.assertEqual([row["k"] for row in gate["curve"]], [0.5, 1.0, 1.5, 2.0])
        self.assertTrue((self.root / "results" / "holdout.json").is_file())
        self.assertIn("Then delete", output)
        self.assertTrue((transfer / self.script.DEV_ZIP).is_file())
        self.assertNotIn("41.0", output)

    def test_the_combined_gate_adds_the_confirmed_rows_to_the_holdout(self):
        def evaluation(answered, wrong, disputed, group):
            gate = dict.fromkeys(
                ("direct_correct", "direct_wrong", "inferred_correct", "inferred_wrong"), 0
            )
            gate |= {
                "scored": 30,
                "answered": answered,
                "correct": answered - wrong,
                "wrong": wrong,
                "registry_disputed": disputed,
            }
            row = {"k": 1.0, "answered": answered, "correct": answered - wrong, "wrong": wrong}
            return {
                "gate": gate,
                "summary": {group: {"curve": [row | {"registry_disputed": disputed}]}},
            }

        total = self.script.combined_gate(
            evaluation(10, 0, 0, "visible"), evaluation(20, 2, 1, "all")
        )

        self.assertEqual((total["answered"], total["wrong"], total["scored"]), (30, 2, 60))
        self.assertEqual(total["wrong_share"], 0.067)
        self.assertEqual(total["coverage"], 0.5)
        self.assertFalse(total["passes"])
        self.assertTrue(total["passes_excluding_disputed"])
        self.assertEqual(total["curve"][0]["wrong"], 2)

    def test_missing_inputs_and_mixed_flags_are_refused(self):
        self.dev_manifest.unlink()
        code, _, errors = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("missing", errors)
        code, _, errors = self.run_main("finish", "--confirm-spend")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
