import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import pandas as pd
from test_address_points import write_geopackage

from door_number_detector.core.address_points import build_address_db
from door_number_detector.core.geometry import LocalFrame

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "record_offsets.py"
FRAME = LocalFrame(41.0, -8.0)
COLUMNS = ["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]


def load():
    spec = importlib.util.spec_from_file_location("record_offsets", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RecordOffsetTests(unittest.TestCase):
    """Two synthetic streets running east, 300 m apart: one whose records are all 3 m
    east and 4 m north of their points, one whose records are scattered."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        points, rows = [], []
        for number, shift in zip((4810, 4812, 4814, 4816), [(3, 4)] * 4):
            self.add(points, rows, 1, number, (10 * (number - 4810), 0), shift)
        scattered = [(7, 0), (-7, 0), (0, 7), (0, -7)]
        for number, shift in zip((4910, 4912, 4914, 4916), scattered):
            self.add(points, rows, 2, number, (10 * (number - 4910), 300), shift)
        # A number the address file does not know, and a record without a number.
        rows.append((1, "4899", *FRAME.to_latitude_longitude((5, 5))))
        rows.append((1, "SN", *FRAME.to_latitude_longitude((6, 6))))
        write_geopackage(self.root / "adr.gpkg", points)
        build_address_db(self.root / "adr.gpkg", self.root / "ine.sqlite")
        pd.DataFrame(rows, columns=COLUMNS).to_excel(self.root / "rows.xlsx", index=False)

    def add(self, points, rows, street, number, position, shift):
        latitude, longitude = FRAME.to_latitude_longitude(position)
        points.append((longitude, latitude, str(number)))
        record = FRAME.to_latitude_longitude((position[0] + shift[0], position[1] + shift[1]))
        rows.append((street, str(number), *record))

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *arguments):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = load().main(list(arguments))
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def test_separates_a_street_shift_from_scatter(self):
        code, output, errors = self.run_main(
            str(self.root / "rows.xlsx"), "--address-db", str(self.root / "ine.sqlite")
        )

        self.assertEqual(code, 0, errors)
        for secret in ("4810", "4899", "41.000", "-8.000", "Sintetica"):
            self.assertNotIn(secret, output)
        result = json.loads(output)
        self.assertEqual(result["rows"], 10)
        self.assertEqual(result["rows_with_a_single_number"], 9)
        self.assertEqual(result["rows_with_that_number_within_50m"], 8)
        self.assertEqual(result["offset_m"], {"p50": 5.0, "p90": 7.0})
        self.assertEqual(result["offset_within_m"], {"2": 0, "4": 0, "8": 8})
        # The roads run east: the shifted street is off 3 m along and 4 m across.
        self.assertEqual(result["rows_with_a_road_direction"], 8)
        self.assertEqual(result["streets_with_3_or_more"], 2)
        self.assertEqual(result["rows_on_those_streets"], 8)
        self.assertEqual(result["within_4m_after"], 4)
        self.assertEqual(result["offset_left_after_the_street_shift_m"]["p50"], 0.0)
        self.assertGreater(result["offset_left_after_the_street_shift_m"]["p90"], 6)

    def test_missing_files_and_columns_are_refused(self):
        code, _, _ = self.run_main(
            str(self.root / "none.xlsx"), "--address-db", str(self.root / "ine.sqlite")
        )
        self.assertEqual(code, 2)
        pd.DataFrame({"NOME_COMPLETO_PORTA": ["1"], "LATITUDE": [0], "LONGITUDE": [0]}).to_excel(
            self.root / "plain.xlsx", index=False
        )
        code, _, errors = self.run_main(
            str(self.root / "plain.xlsx"), "--address-db", str(self.root / "ine.sqlite")
        )
        self.assertEqual(code, 2)
        self.assertIn("ID_RUA", errors)


if __name__ == "__main__":
    unittest.main()
