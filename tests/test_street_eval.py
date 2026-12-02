import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import pandas as pd
from support.street_synthetic import Door, Settings, Street
from test_address_points import write_geopackage

from door_number_detector.core import street_eval
from door_number_detector.core.address_points import build_address_db

# Odd numbers on the left, even on the right, all distinctive so a leak would show:
# the second right-hand door is unread and the fourth has no number.
RIGHT = [
    (-12.0, "4810", True),
    (-6.0, "4812", False),
    (0.0, "4814", True),
    (6.0, None, False),
    (12.0, "4816", True),
]
LEFT = [(-9.0, "4801", True), (-3.0, "4803", True), (3.0, "4805", True), (9.0, "4807", True)]
SECRETS = ("4801", "4803", "4810", "4812", "4814", "4899", "41.000", "-8.000", "pano0")
# Case index of each captured door and the category its label has.
CASES = {0: "visible", 1: "visible", 2: "visible", 3: "no_number_visible", 6: "registry"}


def laid_out(**settings):
    doors = [
        Door(side, along, side * 6.0, 1.0, 2.1, "door", number, readable)
        for side, layout in ((1, RIGHT), (-1, LEFT))
        for along, number, readable in layout
    ]
    return Street(Settings(**settings), doors=doors)


def cases(layout, **capture):
    found = []
    for index, category in CASES.items():
        case = layout.case(index, **capture)
        case["category"] = category
        found.append(case)
    # The registry holds another number than the one on the door.
    found[-1]["label"] = "4899"
    return found


class EvalTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def write_manifest(self, captured, name="manifest.json"):
        path = self.root / name
        path.write_text(json.dumps({"version": 1, "cases": captured}), encoding="utf-8")
        return path

    def address_db(self, *doors):
        rows = []
        for across, along, number in doors:
            latitude, longitude = self.layout.latitude_longitude(across, along)
            rows.append((longitude, latitude, number))
        write_geopackage(self.root / "adr.gpkg", rows)
        build_address_db(self.root / "adr.gpkg", self.root / "addresses.sqlite")
        return str(self.root / "addresses.sqlite")

    def run_main(self, manifest, *extra):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = street_eval.main([str(manifest), *extra])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def report(self, manifest, *extra):
        code, output, errors = self.run_main(manifest, *extra)
        self.assertEqual(code, 0, errors)
        for secret in SECRETS:
            self.assertNotIn(secret, output)
        return json.loads(output)


class StreetEvalTests(EvalTestCase):
    def setUp(self):
        super().setUp()
        self.layout = laid_out()
        self.manifest = self.write_manifest(cases(self.layout))
        self.addresses = self.address_db((-6.0, -3.0, "4803"), (6.0, 0.0, "4814"))

    def test_gate_counts_answers_on_the_confirmed_rows(self):
        report = self.report(self.manifest, "--address-db", self.addresses)

        self.assertEqual(set(report), {"configuration", "gate", "summary"})
        self.assertEqual(report["configuration"]["model"], "sequence")
        gate = report["gate"]
        self.assertEqual((gate["rows"], gate["k"], gate["scored"]), ("confirmed", 1.0, 3))
        self.assertEqual((gate["answered"], gate["correct"], gate["wrong"]), (3, 3, 0))
        self.assertEqual((gate["direct_correct"], gate["inferred_correct"]), (2, 1))
        self.assertTrue(gate["passes"])

    def test_summary_holds_the_curve_diagnostics_and_agreement(self):
        summary = self.report(self.manifest, "--address-db", self.addresses)["summary"]

        self.assertEqual(set(summary), {"all", "visible", "registry", "no_number_visible"})
        everything = summary["all"]
        self.assertEqual((everything["cases"], everything["scored"]), (5, 4))
        self.assertEqual([row["k"] for row in everything["curve"]], [0.5, 1.0, 1.5, 2.0])
        default = everything["curve"][1]
        self.assertEqual((default["answered"], default["correct"], default["wrong"]), (4, 3, 1))
        self.assertEqual(default["registry_disputed"], 1)
        self.assertEqual(default["wrong_share"], 0.25)
        self.assertEqual(default["wrong_share_excluding_disputed"], 0.0)
        self.assertEqual(default["coverage"], 1.0)
        self.assertGreaterEqual(
            everything["curve"][0]["answered"], everything["curve"][3]["answered"]
        )
        self.assertEqual(everything["assignment_kinds"], {"direct": 3, "inferred": 1})
        self.assertEqual(everything["abstain_reasons"], {})
        self.assertEqual(everything["axis_source"], {"cameras": 5})
        self.assertEqual(everything["plate_mode_cases"], 0)
        self.assertEqual(everything["facade_source"], {"doors": 10})
        self.assertEqual(set(everything["tracks_multi_camera_by_ray_tolerance_m"]), {"2", "3", "5"})
        self.assertGreater(everything["doors_per_case"]["p50"], 0)
        self.assertGreater(everything["readings_on_doors"], 0)
        self.assertEqual(everything["facade_target_offset_above_3m"], 0)
        self.assertEqual(everything["bias_applied"], 0)
        self.assertNotIn("registry_records", everything)
        self.assertEqual(everything["label_read"], 2)
        self.assertEqual(everything["label_on_a_slot"], 2)
        self.assertEqual(everything["label_slot_within_m"]["4"], 2)
        self.assertEqual(everything["agreement"]["reading_and_ine_vs_registry"], 1)
        self.assertEqual(everything["answers"]["count"], 4)
        self.assertGreaterEqual(everything["answers"]["cameras_per_slot"]["p50"], 2)
        self.assertGreater(everything["answers"]["tiles_per_slot"]["p50"], 2)
        self.assertEqual(sum(everything["answers"]["ine"].values()), 4)
        self.assertEqual(summary["registry"]["scored"], 1)
        self.assertEqual(summary["no_number_visible"]["scored"], 0)
        self.assertEqual(everything["no_number_rows"]["rows"], 1)
        self.assertEqual(everything["no_number_rows"]["by_k"]["1"], {"seen": 1})

    def test_a_holdout_manifest_is_gated_on_every_scored_row(self):
        report = self.report(self.manifest, "--address-db", self.addresses, "--holdout")

        gate = report["gate"]
        self.assertEqual((gate["rows"], gate["scored"], gate["wrong"]), ("holdout", 4, 1))
        self.assertFalse(gate["passes"])
        self.assertTrue(gate["passes_excluding_disputed"])
        self.assertTrue(report["configuration"]["holdout"])

    def test_no_answers_give_no_verdict(self):
        unread = self.write_manifest(cases(self.layout, numbers=False), "unread.json")

        gate = self.report(unread)["gate"]

        self.assertEqual(gate["answered"], 0)
        self.assertIsNone(gate["passes"])

    def test_case_reports_hold_counts_only(self):
        report = self.report(self.manifest, "--cases")

        first = report["cases"][0]
        self.assertEqual(first["answer"]["kind"], "direct")
        self.assertGreaterEqual(first["answer"]["cameras"], 2)
        self.assertNotIn("label", first)
        self.assertNotIn("number", first["answer"])
        self.assertNotIn("ground_contact_gaps_m", first)
        self.assertEqual(report["summary"]["all"]["ine_available"], 0)

    def test_a_capture_without_door_tiles_is_modelled_from_its_readings(self):
        plates = self.write_manifest(cases(self.layout, doors=False), "plates.json")

        everything = self.report(plates)["summary"]["all"]

        self.assertEqual(everything["plate_mode_cases"], 5)
        self.assertEqual(everything["readings_on_doors"], 0)
        self.assertGreater(everything["readings_on_walls"], 0)
        self.assertGreater(everything["curve"][1]["correct"], 0)

    def test_rejects_bad_manifests_and_input_files(self):
        code, _, errors = self.run_main(self.manifest, "--address-db", str(self.root / "no.sqlite"))
        self.assertEqual(code, 2)
        pd.DataFrame({"NOME_COMPLETO_PORTA": ["1"], "LATITUDE": [0], "LONGITUDE": [0]}).to_excel(
            self.root / "plain.xlsx", index=False
        )
        code, _, errors = self.run_main(
            self.manifest, "--registry-rows", str(self.root / "plain.xlsx")
        )
        self.assertEqual(code, 2)
        self.assertIn("ID_RUA", errors)
        code, _, _ = self.run_main(self.manifest, "--registry-rows", str(self.root / "no.xlsx"))
        self.assertEqual(code, 2)
        code, _, _ = self.run_main(self.manifest, "--model", "plates")
        self.assertEqual(code, 2)
        broken = self.write_manifest([], "broken.json")
        broken.write_text(json.dumps({"version": 2, "cases": []}), encoding="utf-8")
        code, _, errors = self.run_main(broken)
        self.assertEqual(code, 2)
        self.assertIn("version 1", errors)


class RegistryRowsTests(EvalTestCase):
    """A database whose coordinates are all 1 m across and 3 m along off the doors."""

    def setUp(self):
        super().setUp()
        self.layout = laid_out(database_bias_m=(1.0, 3.0), record_noise_m=0.0)
        rows = [
            (7, numbers[0], latitude, longitude)
            for latitude, longitude, numbers in self.layout.records()
        ]
        # The same door entered twice, and a record of another street next door.
        first = self.layout.target(0)
        twice = self.layout.latitude_longitude(first[0], first[1] + 3.0)
        other = self.layout.latitude_longitude(first[0], first[1] - 3.0)
        rows += [(7, "4810", *twice), (9, "4850", *other)]
        # The record of the door without a number has none.
        rows.append((7, None, *self.layout.latitude_longitude(*self.layout.target(3))))
        self.rows = pd.DataFrame(
            rows, columns=["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]
        )
        self.workbook = self.root / "rows.xlsx"
        self.rows.to_excel(self.workbook, index=False)

    def test_the_target_its_double_and_other_streets_are_left_out(self):
        target = self.layout.latitude_longitude(*self.layout.target(0))

        records, counts = street_eval.RegistryRecords(self.rows).around(*target, ["4810"])

        numbers = sorted(record[2][0] for record in records)
        self.assertEqual(numbers, sorted(n for _, n, _ in RIGHT[1:] + LEFT if n))
        self.assertEqual(counts, {"target_not_found": 0, "same_door_excluded": 1})
        records, counts = street_eval.RegistryRecords(self.rows).around(0.0, 0.0, [])
        self.assertEqual((records, counts["target_not_found"]), ([], 1))

    def test_records_of_the_street_reveal_and_remove_the_bias(self):
        manifest = self.write_manifest(cases(self.layout))

        aided = self.report(manifest, "--registry-rows", str(self.workbook))
        alone = self.report(manifest)

        everything = aided["summary"]["all"]
        self.assertTrue(aided["configuration"]["registry_rows"])
        self.assertEqual(everything["bias_applied"], 5)
        self.assertAlmostEqual(everything["bias_along_m"]["p50"], 3.0, delta=0.5)
        self.assertEqual(everything["registry_records"]["targets_not_found"], 0)
        self.assertEqual(everything["registry_records"]["same_door_records_excluded"], 1)
        self.assertEqual(aided["gate"]["correct"], 3)
        self.assertLess(alone["gate"]["correct"], 3)


if __name__ == "__main__":
    unittest.main()
