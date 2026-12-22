import importlib.util
import json
import tempfile
import unittest
from collections import Counter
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

    def write_model(self, answers, evidence=None):
        """The model's answers in the layout of a sheet, saved as model.xlsx."""
        self.make_sheet()
        self.fill(answers)
        workbook = load_workbook(self.sheet)
        rows = workbook["rows"]
        rows.cell(row=1, column=8, value="EVIDENCE")
        for number in range(2, rows.max_row + 1):
            case = rows.cell(row=number, column=1).value
            rows.cell(row=number, column=8, value=(evidence or {}).get(case))
        workbook.save(self.sheet)
        self.sheet.rename(self.root / "model.xlsx")
        return self.root / "model.xlsx"

    def model_answers(self):
        return {
            "c0004": ("4991", "sure", "", ""),
            "c0005": ("4992", "fairly", "", ""),
            "c0006": ("4993", "sure", "", ""),
            "c0007": ("4994", "sure", "", ""),
            "c0008": ("4995", "fairly", "", ""),
            "c0009": ("4996", "sure", "", ""),
            "c0010": ("4997", "guess", "", ""),
            "c0011": ("?", "", "", ""),
            "c0012": ("none", "", "", ""),
        }

    def test_pilot_sheet_holds_only_the_counted_answers_and_never_their_numbers(self):
        model = self.write_model(self.model_answers())
        pilot = self.root / "pilot.xlsx"

        code, output, errors = self.run_main("pilot-sheet", self.workbook, model, "--output", pilot)

        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output), {"records_in_answers": 12, "counted_answers": 6})
        rows = list(load_workbook(pilot)["rows"].iter_rows())
        ids = [row[0].value for row in rows[1:]]
        self.assertEqual(set(ids), {f"c{n:04d}" for n in range(4, 10)})
        self.assertNotEqual(ids, sorted(ids))
        for row in rows[1:]:
            self.assertIn("query=41.00", row[1].hyperlink.target)
        cells = [
            str(cell.value)
            for sheet in load_workbook(pilot)
            for r in sheet.iter_rows()
            for cell in r
        ]
        self.assertFalse([text for text in cells if "499" in text])
        self.assertEqual([cell.value for cell in rows[0]][:3], ["ID", "MAP", "NUMBER"])

    def test_pilot_sheet_is_never_overwritten_and_needs_a_counted_answer(self):
        model = self.write_model(self.model_answers())
        pilot = self.root / "pilot.xlsx"
        self.run_main("pilot-sheet", self.workbook, model, "--output", pilot)

        code, _, errors = self.run_main("pilot-sheet", self.workbook, model, "--output", pilot)

        self.assertEqual(code, 2)
        self.assertIn("not overwritten", errors)
        empty = self.write_model({"c0004": ("4991", "guess", "", "")})
        code, _, errors = self.run_main(
            "pilot-sheet", self.workbook, empty, "--output", self.root / "other.xlsx"
        )
        self.assertEqual(code, 2)
        self.assertIn("no counted answer", errors)

    def test_pilot_sheet_refuses_answers_of_another_workbook(self):
        model = self.write_model(self.model_answers())
        short = self.root / "short.xlsx"
        pd.DataFrame([(1, "x", 41.0, -8.0, None)], columns=COLUMNS).to_excel(short, index=False)

        code, _, errors = self.run_main(
            "pilot-sheet", short, model, "--output", self.root / "pilot.xlsx"
        )

        self.assertEqual(code, 2)
        self.assertIn("answer ids are not rows of this workbook", errors)

    def test_compare_sets_the_persons_reading_against_the_models_counted_answers(self):
        evidence = {
            "c0004": "read",
            "c0005": "read",
            "c0006": "label_confirmed",
            "c0007": "read",
            "c0008": "label_confirmed",
            "c0009": "read",
        }
        model = self.write_model(self.model_answers(), evidence)
        self.make_sheet()
        self.fill(
            {
                "c0004": ("4991", "sure", "", ""),  # agrees
                "c0005": ("4992", "fairly", "", ""),  # agrees
                "c0006": ("4777", "sure", "", ""),  # differs
                "c0007": ("4994A", "sure", "", ""),  # the model's number, with a suffix
                "c0008": ("4995", "guess", "", ""),  # a guess is not a reading
                "c0009": ("?", "", "", ""),
                "c0010": ("4997", "sure", "", ""),  # not a counted answer
            }
        )

        code, output, errors = self.run_main("compare", self.sheet, model)

        self.assertEqual(code, 0, errors)
        for secret in ("499", "477", "41.0", "-8.0"):
            self.assertNotIn(secret, output)
        result = json.loads(output)
        self.assertEqual(result["records_in_model_answers"], 12)
        self.assertEqual((result["counted_answers"], result["answered_share"]), (6, 0.5))
        self.assertEqual(result["counted_answers_on_the_sheet"], 6)
        self.assertEqual(result["person_gave_a_confident_number"], 4)
        self.assertEqual(
            result["model_against_person"],
            {"numbers_given": 4, "agree": 2, "differ_in_suffix_only": 1, "differ": 1},
        )
        self.assertEqual(result["agreement_share"], 0.5)
        self.assertEqual(result["by_model_evidence"]["read"]["agree"], 2)
        self.assertEqual(result["by_model_evidence"]["read"]["differ_in_suffix_only"], 1)
        self.assertEqual(result["by_model_evidence"]["label_confirmed"]["differ"], 1)
        self.assertEqual(
            (
                result["person_gave_a_guess"],
                result["person_cannot_tell"],
                result["sheet_rows_that_are_not_counted_answers"],
            ),
            (1, 1, 6),  # this sheet has all twelve rows, six of them not counted
        )
        self.assertEqual(
            result["pilot_gate"],
            {
                "answered_share_needed": 0.25,
                "answered_share_meets_gate": True,
                "agreement_share_needed": 0.9,
                "agreement_share_meets_gate": False,
                "agreement_unclear_from": 0.85,
                "agreement_band": "fail",
            },
        )

    def test_the_agreement_gate_has_three_bands_fixed_in_advance(self):
        band = load().agreement_band

        self.assertEqual(band(None), "no_confident_reading")
        self.assertEqual(band(1.0), "pass")
        self.assertEqual(band(0.9), "pass")
        self.assertEqual(band(0.899), "unclear")
        self.assertEqual(band(0.85), "unclear")
        self.assertEqual(band(0.849), "fail")

    def test_compare_has_no_agreement_when_the_person_read_nothing(self):
        model = self.write_model(self.model_answers())
        self.make_sheet()

        code, output, errors = self.run_main("compare", self.sheet, model)

        self.assertEqual(code, 0, errors)
        result = json.loads(output)
        self.assertIsNone(result["agreement_share"])
        self.assertFalse(result["pilot_gate"]["agreement_share_meets_gate"])
        self.assertEqual(result["pilot_gate"]["agreement_band"], "no_confident_reading")
        self.assertEqual(result["person_confident_share_of_counted_on_the_sheet"], 0.0)

    def test_pilot_sheet_can_add_records_the_model_did_not_answer(self):
        model = self.write_model(self.model_answers())
        first, second = self.root / "first.xlsx", self.root / "second.xlsx"

        code, output, errors = self.run_main(
            "pilot-sheet", self.workbook, model, "--output", first, "--uncounted", 3
        )
        self.run_main("pilot-sheet", self.workbook, model, "--output", second, "--uncounted", 3)

        self.assertEqual(code, 0, errors)
        self.assertEqual(
            json.loads(output),
            {
                "records_in_answers": 12,
                "counted_answers": 6,
                "uncounted_in_answers": 6,
                "uncounted_sampled": 3,
            },
        )
        ids = {row["ID"] for row in load().read_sheet(first)}
        counted = {f"c{n:04d}" for n in range(4, 10)}
        others = {f"c{n:04d}" for n in range(10, 16)}
        self.assertTrue(counted <= ids)
        self.assertEqual(len(ids & others), 3)
        self.assertEqual(len(ids), 9)
        self.assertEqual(ids, {row["ID"] for row in load().read_sheet(second)})
        code, _, errors = self.run_main(
            "pilot-sheet", self.workbook, model, "--output", self.root / "x.xlsx", "--uncounted", 7
        )
        self.assertEqual(code, 2)
        self.assertIn("only 6 records", errors)

    def test_compare_scales_the_uncounted_sample_to_what_a_person_reads_in_all_records(self):
        model = self.write_model(self.model_answers())
        self.make_sheet()
        agreeing = {  # the person's reading of the six counted records, equal to the model's
            f"c{n:04d}": (self.model_answers()[f"c{n:04d}"][:2] + ("", "")) for n in range(4, 10)
        }
        agreeing["c0010"] = ("4997", "sure", "", "")  # an uncounted record the person reads
        agreeing["c0011"] = ("?", "", "", "")
        agreeing["c0012"] = ("none", "", "", "")
        agreeing["c0014"] = ("12", "guess", "", "")
        agreeing["c0015"] = ("4999", "fairly", "", "")  # c0013 stays blank
        self.fill(agreeing)

        code, output, errors = self.run_main("compare", self.sheet, model)

        self.assertEqual(code, 0, errors)
        for secret in ("499", "41.0", "-8.0"):
            self.assertNotIn(secret, output)
        retest = json.loads(output)["retest"]
        self.assertEqual((retest["uncounted_records"], retest["uncounted_sampled"]), (6, 6))
        self.assertEqual(
            retest["person_reading_of_the_sample"],
            {
                "confident_number": 2,
                "guess": 1,
                "cannot_tell": 1,
                "no_number": 1,
                "blank_or_unclear": 1,
            },
        )
        self.assertEqual(retest["person_confident_share_of_uncounted"]["estimate"], 0.333)
        # six counted records read, and a third of the six others: 8 of 12
        readable = retest["readable_share_of_all_records"]
        self.assertEqual(readable["estimate"], 0.667)
        self.assertAlmostEqual(readable["low"], 0.548, places=3)
        self.assertAlmostEqual(readable["high"], 0.85, places=3)
        self.assertEqual(retest["counted_share_over_readable_share"]["estimate"], 0.75)
        self.assertEqual(retest["counted_answers_not_on_the_sheet"], 0)
        self.assertEqual(retest["reading"], "bar_met")

    def test_compare_has_no_retest_block_for_a_sheet_of_counted_answers_only(self):
        model = self.write_model(self.model_answers())
        pilot = self.root / "pilot.xlsx"
        self.run_main("pilot-sheet", self.workbook, model, "--output", pilot)

        code, output, errors = self.run_main("compare", pilot, model)

        self.assertEqual(code, 0, errors)
        self.assertIsNone(json.loads(output)["retest"])

    def test_the_retest_reading_follows_the_rule_fixed_before_the_run(self):
        retest = load()._retest

        def reading(records, counted, confident, uncounted_confident, agreement=0.95, sampled=60):
            sample = Counter(
                confident_number=uncounted_confident, cannot_tell=sampled - uncounted_confident
            )
            return retest(records, counted, counted, confident, sample, agreement)

        # 20 of 200 answered and a person reads 3 of 60 others: out of reach for these records
        self.assertEqual(reading(200, 20, 17, 3)["reading"], "bar_out_of_reach_for_these_records")
        # the same answers while a person reads half of the others: the model misses numbers
        self.assertEqual(reading(200, 20, 17, 30)["reading"], "model_misses_numbers_a_person_reads")
        # 40 answered and the readable share only a little higher: the user decides
        self.assertEqual(reading(200, 40, 36, 6)["reading"], "the_user_decides")
        # at the bar: met with 90% agreement or more, else the user decides
        self.assertEqual(reading(200, 60, 55, 6, agreement=0.95)["reading"], "bar_met")
        self.assertEqual(reading(200, 60, 55, 6, agreement=0.8)["reading"], "the_user_decides")
        self.assertEqual(reading(200, 60, 55, 6, agreement=None)["reading"], "the_user_decides")
        # an interval that crosses a threshold is flagged
        self.assertTrue(reading(200, 20, 17, 8)["reading_is_uncertain"])
        self.assertFalse(reading(200, 20, 17, 0)["reading_is_uncertain"])

    def test_compare_refuses_ids_it_cannot_match_or_that_repeat(self):
        model = self.write_model(self.model_answers())
        foreign = self.root / "foreign.xlsx"
        self.make_sheet()
        workbook = load_workbook(self.sheet)
        workbook["rows"].cell(row=2, column=1, value="c9999")
        workbook.save(foreign)
        repeated = self.root / "repeated.xlsx"
        workbook = load_workbook(self.sheet)
        workbook["rows"].cell(row=3, column=1, value=workbook["rows"].cell(row=2, column=1).value)
        workbook.save(repeated)

        code, _, errors = self.run_main("compare", foreign, model)
        self.assertEqual(code, 2)
        self.assertIn("are not rows of the model's answers", errors)
        code, _, errors = self.run_main("compare", repeated, model)
        self.assertEqual(code, 2)
        self.assertIn("row ids repeat", errors)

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
