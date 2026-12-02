import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pandas as pd

from door_number_detector.core import lookup_eval
from door_number_detector.core.address_points import (
    AddressPoint,
    AddressPoints,
    build_address_db,
    door_numbers,
    gpkg_point,
    lookup_number,
)

# Synthetic points along a street at latitude 38.7, about 9 m apart (0.0001 degrees of
# longitude); none of these are real addresses.
LATITUDE = 38.7
STEP = 0.0001


def gpkg_blob(x, y, *, multipoint=True, envelope=True):
    flags = 0b1 | (0b10 if envelope else 0)
    header = b"GP" + bytes([0, flags]) + struct.pack("<i", 4258)
    if envelope:
        header += struct.pack("<dddd", x, x, y, y)
    point = struct.pack("<BIdd", 1, 1, x, y)
    if multipoint:
        return header + struct.pack("<BII", 1, 4, 1) + point
    return header + point


def write_geopackage(path, rows, *, srs=4258):
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE gpkg_geometry_columns (
            table_name TEXT, column_name TEXT, geometry_type_name TEXT, srs_id INTEGER
        );
        CREATE TABLE "aapi.address_view" (
            id INTEGER, geom BLOB, locatordesignator TEXT, thoroughfare TEXT, postcode TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO gpkg_geometry_columns VALUES ('aapi.address_view', 'geom', 'MULTIPOINT', ?)",
        (srs,),
    )
    connection.executemany(
        'INSERT INTO "aapi.address_view" VALUES (?, ?, ?, ?, ?)',
        [
            (index, gpkg_blob(longitude, latitude), number, "Rua Sintetica", "0000-000")
            for index, (longitude, latitude, number) in enumerate(rows)
        ],
    )
    connection.commit()
    connection.close()


def point(numbers, distance):
    return AddressPoint(tuple(numbers), distance, 0.0, 0.0, "", "")


class GeometryTests(unittest.TestCase):
    def test_point_and_single_multipoint_geometries(self):
        self.assertEqual(gpkg_point(gpkg_blob(-9.1, 38.7)), (-9.1, 38.7))
        self.assertEqual(gpkg_point(gpkg_blob(-9.1, 38.7, multipoint=False)), (-9.1, 38.7))
        self.assertEqual(gpkg_point(gpkg_blob(-9.1, 38.7, envelope=False)), (-9.1, 38.7))

    def test_empty_and_invalid_geometries(self):
        empty = bytearray(gpkg_blob(0, 0))
        empty[3] |= 0b10000
        self.assertIsNone(gpkg_point(bytes(empty)))
        with self.assertRaisesRegex(ValueError, "GeoPackage"):
            gpkg_point(b"XX" + bytes(20))

    def test_door_numbers_are_normalised_like_ocr(self):
        self.assertEqual(door_numbers("12 a"), ("12A",))
        self.assertEqual(door_numbers("7"), ("7",))
        self.assertEqual(door_numbers(""), ())
        self.assertEqual(door_numbers(None), ())


class AddressDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "addresses.gpkg"
        write_geopackage(
            self.source,
            [
                (-9.0, LATITUDE, "10"),
                (-9.0 + STEP, LATITUDE, "12"),
                (-9.0 + 2 * STEP, LATITUDE, "14 a"),
                (-9.0 + 3 * STEP, LATITUDE, ""),
                (-9.0 + 4 * STEP, LATITUDE, None),
            ],
        )
        self.database = self.root / "addresses.sqlite"

    def tearDown(self):
        self.temporary.cleanup()

    def test_build_keeps_numbered_points_and_refuses_overwrite(self):
        counts = build_address_db(self.source, self.database)

        self.assertEqual(counts, {"source_points": 5, "numbered_points": 3, "skipped_geometry": 0})
        with self.assertRaisesRegex(ValueError, "already exists"):
            build_address_db(self.source, self.database)

    def test_build_rejects_other_coordinate_systems(self):
        other = self.root / "projected.gpkg"
        write_geopackage(other, [(0, 0, "1")], srs=3763)

        with self.assertRaisesRegex(ValueError, "EPSG"):
            build_address_db(other, self.root / "projected.sqlite")

    def test_near_returns_points_within_radius_nearest_first(self):
        build_address_db(self.source, self.database)
        points = AddressPoints(self.database)
        try:
            near = points.near(LATITUDE + 0.00001, -9.0 + STEP, 15)
        finally:
            points.close()

        self.assertEqual([item.numbers for item in near], [("12",), ("10",), ("14A",)])
        self.assertLess(near[0].distance_m, 1.5)
        self.assertAlmostEqual(near[1].distance_m, 8.7, delta=0.3)
        self.assertEqual(near[0].street, "Rua Sintetica")

    def test_rejects_files_that_are_not_address_databases(self):
        other = self.root / "other.sqlite"
        sqlite3.connect(other).close()
        with self.assertRaisesRegex(ValueError, "not an address database"):
            AddressPoints(other)
        with self.assertRaisesRegex(ValueError, "does not exist"):
            AddressPoints(self.root / "missing.sqlite")


class LookupNumberTests(unittest.TestCase):
    def test_answers_nearest_point_within_distance_and_margin(self):
        points = [point(["12"], 3), point(["12"], 4), point(["14"], 9)]

        self.assertEqual(lookup_number(points, max_distance_m=5, margin_m=5), "12")
        self.assertIsNone(lookup_number(points, max_distance_m=2, margin_m=0))
        self.assertIsNone(lookup_number(points, max_distance_m=5, margin_m=7))
        self.assertIsNone(lookup_number([], max_distance_m=5, margin_m=0))

    def test_points_with_several_numbers_are_not_answered(self):
        self.assertIsNone(lookup_number([point(["12", "14"], 1)], max_distance_m=5, margin_m=0))


class LookupEvalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        source = self.root / "addresses.gpkg"
        write_geopackage(
            source,
            [(-9.0, LATITUDE, "10"), (-9.0 + STEP, LATITUDE, "12"), (-8.0, LATITUDE, "99")],
        )
        self.database = self.root / "addresses.sqlite"
        build_address_db(source, self.database)
        self.workbook = self.root / "rows.xlsx"
        pd.DataFrame(
            {
                "NOME_COMPLETO_PORTA": ["10", "10", "12 B", "abc", "10"],
                "LATITUDE": [LATITUDE, LATITUDE, LATITUDE, LATITUDE, 10.0],
                "LONGITUDE": [-9.0, -9.0 + STEP, -9.0, -9.0, 10.0],
            }
        ).to_excel(self.workbook, index=False)

    def tearDown(self):
        self.temporary.cleanup()

    def test_reports_counts_only(self):
        output = StringIO()
        with redirect_stdout(output):
            code = lookup_eval.main([str(self.workbook), "--address-db", str(self.database)])

        self.assertEqual(code, 0)
        text = output.getvalue()
        for private in ("12B", "Rua Sintetica", "38.7"):
            self.assertNotIn(private, text)
        summary = json.loads(text)["summary"]
        self.assertEqual((summary["rows"], summary["skipped_rows"], summary["scored"]), (5, 1, 4))
        self.assertEqual(summary["no_point_within_radius"], 1)
        self.assertEqual(summary["label_is_nearest"], 1)
        self.assertEqual(summary["label_within_m"]["5"], 1)
        self.assertEqual(summary["label_within_m"]["10"], 2)
        rule = next(
            item
            for item in summary["rules"]
            if (item["max_distance_m"], item["margin_m"]) == (5, 0)
        )
        self.assertEqual((rule["answered"], rule["correct"], rule["wrong"]), (3, 1, 2))
        self.assertEqual(
            summary["diagnostics"],
            {
                "nearest_wrong": 1,
                "nearest_wrong_same_street_as_label": 1,
                "nearest_wrong_same_postcode_as_label": 1,
                "label_missing": 2,
                "label_missing_same_base_number": 1,
            },
        )


if __name__ == "__main__":
    unittest.main()
