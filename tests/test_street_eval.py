import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from test_address_points import write_geopackage
from test_street_model import C1, C2, ORIGIN, PLATES, camera_at, case_with, frame_for

from door_number_detector.core import street_eval
from door_number_detector.core.address_points import build_address_db
from door_number_detector.core.geometry import LocalFrame

FRAME = LocalFrame(*ORIGIN)


def address_rows(*entries):
    """(longitude, latitude, number) rows for points at local (x, y) metres."""
    rows = []
    for number, (x, y) in entries:
        latitude, longitude = FRAME.to_latitude_longitude((x, y))
        rows.append((longitude, latitude, number))
    return rows


class StreetEvalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        write_geopackage(self.root / "adr.gpkg", address_rows(("12", (0, 0)), ("14", (9, 0))))
        build_address_db(self.root / "adr.gpkg", self.root / "addresses.sqlite")
        agreeing = case_with(
            [
                frame_for(camera, xy, number, heading_offset=offset)
                for camera, offset in ((C1, -4), (C2, 6))
                for number, xy in PLATES.items()
            ],
            [C1, C2],
        )
        # Registry says 4821, Street View and INE both say 12 at the target.
        disputed = case_with([frame_for(C1, PLATES["12"], "12")], [C1], label="4821")
        disputed["id"] = "c0002"
        disputed["category"] = "registry"
        unread = case_with([frame_for(C1, PLATES["10"], "10")], [C1], label="4822")
        unread["id"] = "c0003"
        unread["category"] = "registry"
        unlabelled = case_with([], [camera_at(0, -8, "p9")], label="SN")
        unlabelled["id"] = "c0004"
        unlabelled["category"] = "uncertain"
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(
            json.dumps({"version": 1, "cases": [agreeing, disputed, unread, unlabelled]}),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *extra):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = street_eval.main([str(self.manifest), *extra])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def test_summary_counts_answers_agreement_and_disputes(self):
        code, output, _ = self.run_main("--address-db", str(self.root / "addresses.sqlite"))

        self.assertEqual(code, 0)
        self.assertNotIn("4821", output)
        self.assertNotIn("4822", output)
        self.assertNotIn(str(ORIGIN[0]), output)
        report = json.loads(output)
        self.assertEqual(set(report), {"configuration", "summary"})
        self.assertEqual(report["configuration"]["default_rule"], "6m/2m/1cam")
        summary = report["summary"]
        self.assertEqual(set(summary), {"all", "visible", "registry", "uncertain"})
        everything = summary["all"]
        self.assertEqual(everything["cases"], 4)
        self.assertEqual(everything["scored"], 3)
        self.assertEqual(everything["label_read"], 1)
        self.assertEqual(everything["label_plate_within_m"]["4"], 1)
        self.assertEqual(everything["ine_available"], 3)
        self.assertEqual(everything["ine_has_label"], 1)
        default = next(row for row in everything["rules"] if row["rule"] == "6m/2m/1cam")
        self.assertEqual((default["answered"], default["correct"], default["wrong"]), (2, 1, 1))
        self.assertEqual(default["registry_disputed"], 1)
        self.assertEqual(default["wrong_share"], 0.5)
        self.assertEqual(default["wrong_share_excluding_disputed"], 0.0)
        self.assertEqual(default["inferred_correct"], 0)
        self.assertEqual(
            everything["agreement"],
            {
                "abstain_registry_differs_ine": 1,
                "all_three_agree": 1,
                "reading_and_ine_vs_registry": 1,
            },
        )
        self.assertEqual(everything["abstain_reasons"], {"none_near": 1})
        self.assertEqual(summary["visible"]["scored"], 1)
        self.assertEqual(summary["registry"]["scored"], 2)
        self.assertEqual(summary["uncertain"]["scored"], 0)
        strict = next(row for row in everything["rules"] if row["rule"] == "6m/2m/2cam")
        self.assertEqual((strict["correct"], strict["wrong"]), (1, 0))

    def test_runs_without_an_address_database(self):
        code, output, _ = self.run_main("--cases")

        self.assertEqual(code, 0)
        report = json.loads(output)
        self.assertIsNone(report["configuration"]["ine_radius_m"])
        self.assertEqual(report["summary"]["all"]["ine_available"], 0)
        self.assertEqual(
            report["summary"]["all"]["agreement"],
            {
                "abstain_ine_missing": 1,
                "reading_differs_registry_ine_missing": 1,
                "reading_matches_registry_ine_missing": 1,
            },
        )
        cases = report["cases"]
        self.assertEqual([case["id"] for case in cases], ["c0001", "c0002", "c0003", "c0004"])
        self.assertEqual(cases[0]["plates"], 3)
        self.assertEqual(cases[0]["cameras"], 2)
        self.assertFalse(cases[3]["scored"])
        self.assertNotIn("label", cases[0])

    def test_rejects_bad_manifests_and_address_files(self):
        self.manifest.write_text(json.dumps({"version": 2, "cases": []}), encoding="utf-8")
        code, _, errors = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("version 1", errors)
        self.manifest.write_text(json.dumps({"version": 1, "cases": [{}]}), encoding="utf-8")
        code, _, errors = self.run_main("--address-db", str(self.root / "missing.sqlite"))
        self.assertEqual(code, 2)
