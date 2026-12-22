import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import pandas as pd
from openpyxl import Workbook

from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "answer_coverage.py"
COLUMNS = ["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]
ANSWER_COLUMNS = ["ID", "MAP", "NUMBER", "SURE", "DECIDED_BY", "PIN_MISPLACED", "NOTES", "EVIDENCE"]
# Six synthetic records: rows 1 to 3 have a panorama 8 m away (rows 2 and 3 far, see
# `StreetView`), row 4 has none, rows 5 and 6 are far from any road.
LATITUDES = [41.0, 41.1, 41.2, 41.3, 41.4, 41.5]
LONGITUDE = -8.0
ANSWERS = [
    ("c0001", "12", "sure", "read", "The door shows 12."),
    ("c0002", "14", "guess", "label", "A label said 14."),
    ("c0003", "?", "", "", "Either of the two houses; which one belongs to the pin is unclear."),
    ("c0004", "?", "", "", "No Street View panorama within reach, only a track."),
    ("c0005", "none", "", "", "A plot with nothing built on it."),
    ("c0006", "20", "fairly", "label_confirmed", "The gate carries a plate."),
]


def load():
    spec = importlib.util.spec_from_file_location("answer_coverage", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StreetView:
    """A panorama 8 m south of every pin, except at the latitudes given: none at all for
    `bare`, one 30 m south for `far`. `flaky` records fail once with a fallback camera."""

    def __init__(self, bare=(), far=(), flaky=()):
        self.bare, self.far, self.flaky = set(bare), set(far), set(flaky)
        self.requests = 0
        self.failed = set()
        self.seen = set()

    def resolve_camera(self, latitude, longitude):
        self.requests += 1
        key = round(latitude, 1)
        self.seen.add(key)
        if key in self.bare:
            raise NoImageryAvailable("synthetic")
        if key in self.flaky and key not in self.failed:
            self.failed.add(key)
            return CameraPosition(latitude, longitude, None, True)
        metres = 30 if key in self.far else 8
        south = StreetViewFetcher._offset_coordinate(round(latitude, 1), LONGITUDE, 180, metres)
        return CameraPosition(*south, 90.0, False, f"pano-{key}-{metres}", "2024-05")


class AnswerCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        rows = [(index, "SN", latitude, LONGITUDE) for index, latitude in enumerate(LATITUDES)]
        pd.DataFrame(rows, columns=COLUMNS).to_excel(self.root / "dev.xlsx", index=False)
        book = Workbook()
        sheet = book.active
        sheet.title = "rows"
        sheet.append(ANSWER_COLUMNS)
        for case, number, sure, evidence, note in ANSWERS:
            sheet.append([case, "", number, sure, "", "", note, evidence])
        book.save(self.root / "answers.xlsx")
        self.module = load()
        self.workbook = self.root / "dev.xlsx"

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *args, street_view=None):
        output, errors = StringIO(), StringIO()
        factory = mock.patch.object(
            self.module, "_street_view", side_effect=lambda: street_view or self.fail("network")
        )
        with factory, redirect_stdout(output), redirect_stderr(errors):
            try:
                code = self.module.main([str(self.workbook), *args])
            except SystemExit as exit_:
                code = exit_.code
        return code, output.getvalue(), errors.getvalue()

    def test_outcomes_follow_number_and_sureness(self):
        answers = self.module.read_answers(self.root / "answers.xlsx")
        kinds = [self.module.outcome(answers[case]) for case, *_ in ANSWERS]
        self.assertEqual(
            kinds,
            ["counted", "number_not_counted", "cannot_tell", "cannot_tell", "no_number", "counted"],
        )
        self.assertEqual(self.module.outcome({"NUMBER": ""}), "blank")
        self.assertEqual(self.module.outcome({"NUMBER": "12 or 14", "SURE": "sure"}), "unclear")

    def test_the_answers_alone_need_no_network(self):
        code, output, _ = self.run_main("--answers", str(self.root / "answers.xlsx"))
        self.assertEqual(code, 0)
        result = json.loads(output)
        answers = result["answers"]
        self.assertEqual(answers["by_outcome"]["counted"], 2)
        self.assertEqual(answers["by_outcome"]["cannot_tell"], 2)
        self.assertEqual(
            answers["by_outcome_and_evidence"]["counted"], {"read": 1, "label_confirmed": 1}
        )
        self.assertEqual(answers["notes_with_term"]["cannot_tell"]["which_building_or_door"], 1)
        self.assertEqual(answers["notes_with_term"]["cannot_tell"]["says_no_street_view"], 1)
        self.assertEqual(answers["notes_with_term"]["no_number"]["rural_or_open_ground"], 1)
        self.assertEqual(
            result["lookups"],
            {"preview": True, "records": 6, "free_metadata_requests_at_most": 156},
        )

    def test_lookups_group_records_by_coverage_and_outcome(self):
        street_view = StreetView(bare=[41.3], far=[41.1, 41.2])
        code, output, _ = self.run_main(
            "--answers",
            str(self.root / "answers.xlsx"),
            "--confirm-lookups",
            street_view=street_view,
        )
        self.assertEqual(code, 0)
        coverage = json.loads(output)["coverage"]
        self.assertEqual(coverage["records_failed"], 0)
        self.assertEqual(coverage["records_looked_up"], 6)
        self.assertEqual(
            coverage["by_coverage"],
            {"nearest_within_20m": 3, "nearest_over_20m": 2, "no_panorama_within_45m": 1},
        )
        crossed = coverage["by_outcome_and_coverage"]
        self.assertEqual(
            crossed["cannot_tell"],
            {"no_panorama_within_45m": 1, "nearest_over_20m": 1, "nearest_within_20m": 0},
        )
        self.assertEqual(crossed["counted"]["nearest_within_20m"], 2)

    def test_the_output_holds_no_coordinates_notes_or_numbers(self):
        _, output, _ = self.run_main(
            "--answers",
            str(self.root / "answers.xlsx"),
            "--confirm-lookups",
            street_view=StreetView(),
        )
        for text in ("41.", "-8.0", "track", "plate", "pano-", '"12"', "A label said"):
            self.assertNotIn(text, output)

    def test_a_stopped_run_goes_on_from_its_checkpoint(self):
        first = StreetView()
        self.run_main("--confirm-lookups", "--limit", "2", street_view=first)
        saved = (self.root / "answer-coverage.checkpoint.json").read_text()
        self.assertNotIn("41.", saved)
        again = StreetView()
        code, output, _ = self.run_main("--confirm-lookups", street_view=again)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["coverage"]["records_looked_up"], 6)
        self.assertEqual(first.seen, set(LATITUDES[:2]))
        self.assertEqual(again.seen, set(LATITUDES[2:]))

    def test_a_checkpoint_of_other_rows_is_refused(self):
        (self.root / "answer-coverage.checkpoint.json").write_text(
            json.dumps({"fingerprint": "another", "lookups": {}})
        )
        code, _, errors = self.run_main("--confirm-lookups", street_view=StreetView())
        self.assertEqual(code, 2)
        self.assertIn("other rows", errors)

    def test_a_failed_request_is_tried_again(self):
        with mock.patch.object(self.module.time, "sleep") as pause:
            code, output, _ = self.run_main(
                "--confirm-lookups", street_view=StreetView(flaky=[41.0, 41.5])
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["coverage"]["records_failed"], 0)
        self.assertEqual(pause.call_count, 2)

    def test_answer_ids_outside_the_workbook_are_refused(self):
        book = Workbook()
        sheet = book.active
        sheet.title = "rows"
        sheet.append(["ID", "NUMBER"])
        sheet.append(["c0099", "12"])
        book.save(self.root / "other.xlsx")
        code, _, errors = self.run_main("--answers", str(self.root / "other.xlsx"))
        self.assertEqual(code, 2)
        self.assertIn("not rows of this workbook", errors)


if __name__ == "__main__":
    unittest.main()
