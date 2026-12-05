import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "blind_test.py"
COLUMNS = ["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE", "MANUAL_CATEGORY"]


def load():
    spec = importlib.util.spec_from_file_location("blind_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BlindTestTests(unittest.TestCase):
    """A synthetic workbook: two rows checked by hand, one without a number, then
    twelve numbered rows 4810, 4812, ... of which the first three count as captured."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        rows = [
            (1, "4801", 41.0, -8.0, "visible"),
            (1, "4803", 41.0001, -8.0, "visible"),
            (1, "SN", 41.0002, -8.0, None),
        ]
        rows += [(2, str(4810 + 2 * i), 41.001 + i * 0.0001, -8.001, None) for i in range(12)]
        pd.DataFrame(rows, columns=COLUMNS).to_excel(self.root / "dev.xlsx", index=False)
        self.workbook = str(self.root / "dev.xlsx")
        self.sheet = self.root / "sheet.xlsx"

    def tearDown(self):
        self.temporary.cleanup()

    def run_main(self, *arguments):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = load().main([str(argument) for argument in arguments])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def make_sheet(self, *extra):
        code, output, errors = self.run_main(
            "sheet", self.workbook, "--output", self.sheet, "--captured-rows", "6", *extra
        )
        self.assertEqual(code, 0, errors)
        return json.loads(output)

    def label(self, case):
        """The synthetic registry number of a numbered row, from its case id."""
        return str(4810 + 2 * (int(case[1:]) - 4))

    def fill(self, answers):
        """Write `answers[case] = (number, sure, decided_by, pin_misplaced)` into the sheet."""
        workbook = load_workbook(self.sheet)
        for row in workbook["rows"].iter_rows(min_row=2):
            for cell, value in zip(row[2:6], answers.get(row[0].value, ())):
                cell.value = value
        workbook.save(self.sheet)

    def test_sheet_has_pins_and_no_numbers(self):
        counts = self.make_sheet("--rows", "8")

        self.assertEqual(
            counts,
            {
                "rows_in_workbook": 15,
                "rows_eligible": 12,
                "rows_in_sheet": 8,
                "of_them_already_captured": 3,
            },
        )
        workbook = load_workbook(self.sheet)
        rows = list(workbook["rows"].iter_rows())
        self.assertEqual([cell.value for cell in rows[0]][:3], ["ID", "MAP", "NUMBER"])
        ids = [row[0].value for row in rows[1:]]
        self.assertEqual(len(set(ids)), 8)
        self.assertTrue({"c0004", "c0005", "c0006"} <= set(ids))
        self.assertFalse({"c0001", "c0002", "c0003"} & set(ids))
        self.assertNotEqual(ids, sorted(ids))
        for row in rows[1:]:
            self.assertIn("query=41.00", row[1].hyperlink.target)
        cells = [str(cell.value) for sheet in workbook for row in sheet.iter_rows() for cell in row]
        self.assertFalse([text for text in cells if "48" in text])
        self.assertEqual(len(workbook["rows"].data_validations.dataValidation), 3)

    def test_a_filled_sheet_is_never_overwritten(self):
        self.make_sheet()

        code, _, errors = self.run_main("sheet", self.workbook, "--output", self.sheet)

        self.assertEqual(code, 2)
        self.assertIn("not overwritten", errors)

    def ids(self, path):
        return {row["ID"] for row in load().read_sheet(path)}

    def test_a_second_sheet_shares_no_row_with_the_first(self):
        self.make_sheet("--rows", "6")
        first = self.root / "first.xlsx"
        self.sheet.rename(first)

        counts = self.make_sheet("--rows", "6", "--exclude", first)

        self.assertEqual(len(self.ids(self.sheet)), 6)
        self.assertFalse(self.ids(first) & self.ids(self.sheet))
        self.assertEqual(counts["rows_excluded"], 6)
        self.assertEqual(counts["of_them_already_captured"], 0)

    def test_several_earlier_sheets_can_be_excluded(self):
        earlier = []
        for name in ("first.xlsx", "second.xlsx"):
            self.make_sheet("--rows", "4", *earlier)
            self.sheet.rename(self.root / name)
            earlier += ["--exclude", self.root / name]

        counts = self.make_sheet("--rows", "6", *earlier)

        self.assertEqual((counts["rows_excluded"], counts["rows_in_sheet"]), (8, 4))
        for name in ("first.xlsx", "second.xlsx"):
            self.assertFalse(self.ids(self.root / name) & self.ids(self.sheet))

    def test_scores_counts_by_confidence_reason_and_pin(self):
        self.make_sheet()
        pin, neighbours = "pin on the building", "numbers of the neighbours"
        answers = {f"c{n:04d}": (self.label(f"c{n:04d}"), "sure", pin, "no") for n in range(4, 11)}
        answers["c0004"] = (int(self.label("c0004")), "Sure", pin, "no")  # typed as a number
        answers["c0009"] = (self.label("c0009") + "A", "fairly", neighbours, "no")
        answers["c0010"] = ("4999", "fairly", neighbours, "yes")
        answers["c0011"] = ("4998", "guess", "other", "yes")
        answers["c0012"] = ("?", "", "", "yes")
        answers["c0013"] = ("none", "sure", "", "no")
        answers["c0014"] = ("12 or 14", "guess", "", "")
        self.fill(answers)

        code, output, errors = self.run_main("score", self.workbook, self.sheet)

        self.assertEqual(code, 0, errors)
        for secret in ("48", "49", "41.0", "-8.0"):
            self.assertNotIn(secret, output)
        result = json.loads(output)
        self.assertEqual(result["rows_in_sheet"], 12)
        self.assertEqual(result["rows_left_blank"], 1)
        self.assertEqual(result["cannot_tell"], 1)
        self.assertEqual(result["entrance_without_a_number"], 1)
        self.assertEqual(result["ids_with_an_answer_that_is_not_one_number"], ["c0014"])
        self.assertEqual(
            result["all_answers"],
            {"numbers_given": 8, "agree": 5, "differ_in_suffix_only": 1, "differ": 2},
        )
        self.assertEqual(
            result["confident_answers"],
            {"numbers_given": 7, "agree": 5, "differ_in_suffix_only": 1, "differ": 1},
        )
        self.assertEqual(result["by_how_sure"]["sure"]["agree"], 5)
        self.assertEqual(result["by_how_sure"]["guess"]["differ"], 1)
        self.assertEqual(result["by_what_decided"][pin]["agree"], 5)
        self.assertEqual(result["by_what_decided"][neighbours]["numbers_given"], 2)
        self.assertEqual(result["by_pin_misplaced"]["yes"]["differ"], 2)
        self.assertEqual(
            result["rule"],
            {"differing_share": 0.286, "band": "the_pin_does_not_identify_the_door"},
        )
        self.assertNotIn("by_evidence", result)

    def test_score_counts_by_evidence_when_the_sheet_has_it(self):
        self.make_sheet()
        self.fill(
            {
                "c0004": (self.label("c0004"), "sure", "", ""),
                "c0005": ("4999", "sure", "", ""),
                "c0006": (self.label("c0006"), "guess", "", ""),
            }
        )
        evidence = {"c0004": "read", "c0005": "read", "c0006": "label"}
        workbook = load_workbook(self.sheet)
        rows = workbook["rows"]
        rows.cell(row=1, column=8, value="EVIDENCE")
        for number in range(2, rows.max_row + 1):
            rows.cell(
                row=number, column=8, value=evidence.get(rows.cell(row=number, column=1).value)
            )
        workbook.save(self.sheet)

        code, output, errors = self.run_main("score", self.workbook, self.sheet)

        self.assertEqual(code, 0, errors)
        result = json.loads(output)
        self.assertEqual(
            result["by_evidence"]["read"],
            {"numbers_given": 2, "agree": 1, "differ_in_suffix_only": 0, "differ": 1},
        )
        self.assertEqual(result["by_evidence"]["label"]["agree"], 1)

    def test_a_registry_number_with_a_letter_in_front_agrees_in_both_spellings(self):
        rows = [(3, "J 4821", 41.0, -8.0, None), (3, "4823 A", 41.0001, -8.0, None)]
        rows += [(3, "4825 4827", 41.0002, -8.0, None), (3, "4829", 41.0003, -8.0, None)]
        dataframe = pd.DataFrame(rows, columns=COLUMNS)
        module = load()

        def outcome(case, number):
            filled = [{"ID": case, "NUMBER": number, "SURE": "sure"}]
            return module.score(dataframe, filled)["confident_answers"]

        agree = {"numbers_given": 1, "agree": 1, "differ_in_suffix_only": 0, "differ": 0}
        differ = {"numbers_given": 1, "agree": 0, "differ_in_suffix_only": 0, "differ": 1}
        self.assertEqual(outcome("c0001", "J4821"), agree)  # as on the plate
        self.assertEqual(outcome("c0001", "4821"), agree)  # as counted before
        self.assertEqual(outcome("c0001", "K4821"), differ)
        self.assertEqual(outcome("c0002", "4823A"), agree)
        self.assertEqual(outcome("c0002", "A4823"), differ)
        self.assertEqual(outcome("c0004", "J4829"), differ)  # the registry has no letter
        with self.assertRaises(ValueError):  # two numbers in the registry: not a scored row
            outcome("c0003", "48254827")

    def test_cross_puts_person_and_model_side_by_side(self):
        self.make_sheet()
        person = {f"c{n:04d}": (self.label(f"c{n:04d}"), "sure", "", "") for n in range(4, 9)}
        person["c0008"] = ("4999", "sure", "", "")  # shared with the model, registry differs
        person["c0009"] = (self.label("c0009"), "fairly", "", "")  # the model differs
        person["c0010"] = (self.label("c0010"), "sure", "", "")  # only the person
        person["c0011"] = ("?", "", "", "")
        person["c0012"] = ("4998", "guess", "", "")  # a guess is not an answer
        model = {case: answer for case, answer in person.items() if case <= "c0008"}
        model["c0009"] = ("4997", "fairly", "", "")
        model["c0011"] = ("4996", "sure", "", "")  # only the model, wrong
        model["c0012"] = (self.label("c0012"), "fairly", "", "")  # only the model, right
        self.fill(person)
        self.sheet.rename(self.root / "person.xlsx")
        self.make_sheet()
        self.fill(model)

        code, output, errors = self.run_main(
            "cross", self.workbook, self.root / "person.xlsx", self.sheet
        )

        self.assertEqual(code, 0, errors)
        for secret in ("48", "49", "41.0", "-8.0"):
            self.assertNotIn(secret, output)
        result = json.loads(output)
        self.assertEqual(result["rows"], 12)
        self.assertEqual(result["neither_answered"], 3)
        self.assertEqual(
            result["both_gave_the_same_number"],
            {"numbers_given": 5, "agree": 4, "differ_in_suffix_only": 0, "differ": 1},
        )
        different = result["both_answered_with_different_numbers"]
        self.assertEqual((different["person"]["agree"], different["model"]["differ"]), (1, 1))
        self.assertEqual(result["only_the_person_answered"]["agree"], 1)
        self.assertEqual(
            result["only_the_model_answered"],
            {"numbers_given": 2, "agree": 1, "differ_in_suffix_only": 0, "differ": 1},
        )
        self.assertEqual(
            result["h2_bar_if_the_shared_numbers_are_right"],
            {"answered_share": 0.667, "wrong_share": 0.25, "passes": True},
        )
        self.assertEqual(
            result["ids_where_both_gave_the_same_number_and_the_registry_differs"], ["c0008"]
        )

    def test_cross_refuses_sheets_with_different_rows(self):
        self.make_sheet("--rows", "8")
        self.sheet.rename(self.root / "person.xlsx")
        self.make_sheet("--rows", "9")

        code, _, errors = self.run_main(
            "cross", self.workbook, self.root / "person.xlsx", self.sheet
        )

        self.assertEqual(code, 2)
        self.assertIn("same row ids", errors)

    def test_the_rule_has_three_bands_fixed_in_advance(self):
        band = load().band

        self.assertEqual(band(0, 0)["band"], None)
        self.assertEqual(band(30, 3)["band"], "a_person_can_do_it")
        self.assertEqual(band(30, 4)["band"], "the_business_decides_the_acceptable_error")
        self.assertEqual(band(40, 10)["band"], "the_business_decides_the_acceptable_error")
        self.assertEqual(band(40, 11)["band"], "the_pin_does_not_identify_the_door")

    def test_refuses_another_workbook_and_a_sheet_without_columns(self):
        self.make_sheet()
        pd.DataFrame([(1, "4801", 41.0, -8.0, None)], columns=COLUMNS).to_excel(
            self.root / "other.xlsx", index=False
        )

        code, _, errors = self.run_main("score", self.root / "other.xlsx", self.sheet)

        self.assertEqual(code, 2)
        self.assertIn("not rows of this workbook", errors)
        pd.DataFrame({"ID": ["c0004"]}).to_excel(
            self.root / "bare.xlsx", index=False, sheet_name="rows"
        )
        code, _, errors = self.run_main("score", self.workbook, self.root / "bare.xlsx")
        self.assertEqual(code, 2)
        self.assertIn("missing columns", errors)
        code, _, _ = self.run_main("score", self.workbook, self.root / "absent.xlsx")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
