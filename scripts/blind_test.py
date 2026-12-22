"""Blind human test: how often does a person name a record's door number from the pin
alone? Step H1 of docs/agents/human-method-plan.md. Counts only.

`sheet` writes a workbook to fill in by hand: a row id and a Google Maps link to each
pin, never the registry number. `score` compares the filled sheet with the registry.
`cross` puts the person's and the model's sheets side by side against the registry.
`pilot-sheet` and `compare` are for records that have no registry number
(docs/agents/application-plan.md, phase 1): `pilot-sheet` writes the sheet of the
records the model gave a confident number for, without the number; `compare` sets the
person's filled sheet against the model's answers. Neither side is the truth there.
`pilot-sheet --uncounted K` adds K records the model did not answer, drawn at random, so
that `compare` can say how many of those a person reads (the retest of that plan).
On 402:
    %USERPROFILE%\\py311\\python.exe scripts\\blind_test.py sheet C:\\dnd\\eval\\n3\\dev.xlsx
        --output C:\\dnd\\eval\\blind-sheet.xlsx
    %USERPROFILE%\\py311\\python.exe scripts\\blind_test.py sheet C:\\dnd\\eval\\n3\\dev.xlsx
        --output C:\\dnd\\eval\\blind-sheet-2.xlsx --exclude C:\\dnd\\eval\\blind-sheet.xlsx
    %USERPROFILE%\\py311\\python.exe scripts\\blind_test.py score C:\\dnd\\eval\\n3\\dev.xlsx
        C:\\dnd\\eval\\blind-sheet.xlsx
    %USERPROFILE%\\py311\\python.exe scripts\\blind_test.py cross C:\\dnd\\eval\\n3\\dev.xlsx
        C:\\dnd\\eval\\blind-sheet.xlsx C:\\dnd\\eval\\h2-answers.xlsx
    %USERPROFILE%\\py311\\python.exe scripts\\blind_test.py pilot-sheet
        C:\\dnd\\eval\\pilot\\dev.xlsx C:\\dnd\\eval\\h2-answers-pilot.xlsx
        --output C:\\dnd\\eval\\pilot-sheet.xlsx
    %USERPROFILE%\\py311\\python.exe scripts\\blind_test.py compare
        C:\\dnd\\eval\\pilot-sheet.xlsx C:\\dnd\\eval\\h2-answers-pilot.xlsx
No network. Prints counts and row ids only: no numbers, coordinates or street ids.
"""

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

# The repository's own code must win over any installed copy: 402's embedded Python
# neither adds the script's folder nor honours PYTHONPATH.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

import pandas as pd  # noqa: E402
from openpyxl import Workbook, load_workbook  # noqa: E402
from openpyxl.styles import Font  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402

from door_number_detector.core.capture import _valid_rows  # noqa: E402
from door_number_detector.core.parsing import parse_ocr_text  # noqa: E402
from door_number_detector.core.sources import read_excel_any  # noqa: E402
from door_number_detector.core.street_model import number_key  # noqa: E402

ROWS = 50
# Stage 2 captured the first 47 valid rows of the development workbook; those come
# first so the model can later be compared with the person on stored images.
CAPTURED_ROWS = 47
SEED = 1
MAP_LINK = "https://www.google.com/maps/search/?api=1&query={latitude},{longitude}"
COLUMNS = ("ID", "MAP", "NUMBER", "SURE", "DECIDED_BY", "PIN_MISPLACED", "NOTES")
SURE = ("sure", "fairly", "guess")
CONFIDENT = ("sure", "fairly")
DECIDED_BY = ("pin on the building", "numbers of the neighbours", "other")
PIN_MISPLACED = ("no", "yes")
# The EVIDENCE column of the model's answers (`core.street_agent`); a person's sheet has none.
EVIDENCE = (
    "read",
    "read_confirmed",
    "read_doubtful",
    "label_confirmed",
    "label",
    "register",
    "neighbours",
    "nothing",
)
NO_NUMBER = {"NONE", "SN", "S/N"}
CANNOT_TELL = {"?"}
# Fixed before the run: the share of confident answers that differ from the registry.
PERSON_CAN_SHARE = 0.10
BUSINESS_DECIDES_SHARE = 0.25
# The bar for the model in step H2, agreed after H1 and before it was built. An answer
# is a confident number; anything but the registry number is wrong.
BAR_WRONG_SHARE = 0.25
BAR_ANSWERED_SHARE = 0.50
# The pilot gate of docs/agents/application-plan.md, fixed before any pilot row is run.
PILOT_ANSWERED_SHARE = 0.25
# Agreement with the person runs about 9 points above agreement with the registry, because
# the two make the same mistakes (the baseline on run B), so 80% right becomes about 90%.
PILOT_AGREEMENT_SHARE = 0.90
PILOT_AGREEMENT_UNCLEAR_SHARE = 0.85
# The retest of docs/agents/application-plan.md (decision R2, fixed before its run): with
# the answered share under the bar and the share of records a person reads at least as
# high, the model misses numbers a person reads when it answers under this part of them.
RETEST_MISSES_BELOW = 0.5
Z95 = 1.96
INSTRUCTIONS = (
    "Open each MAP link and find the door number as you normally would.",
    "Do not look the record up anywhere else: the point is to work from the pin alone.",
    "NUMBER: the number you would give this record, for example 12 or 12A.",
    "NUMBER: write none if the entrance has no number, and ? if you cannot tell.",
    "SURE: sure, fairly or guess.",
    "DECIDED_BY: what settled it: the pin sat on that building, the numbers of the "
    "neighbours told you, or something else (say what in NOTES).",
    "PIN_MISPLACED: yes if the pin was not on the building or door you chose.",
    "Leave ID and MAP as they are. NOTES is free and is never read by the scoring.",
)


def _cases(dataframe: pd.DataFrame) -> list[dict[str, object]]:
    """The workbook's valid rows with the case ids `core.street_capture` gives them."""
    rows = _valid_rows(dataframe, max(1, len(dataframe)))
    for number, row in enumerate(rows, start=1):
        row["case"] = f"c{number:04d}"
    return rows


def _label(row: dict[str, object]) -> str | None:
    """The record's registry number when it has exactly one, else None."""
    value = row.get("NOME_COMPLETO_PORTA")
    numbers = [] if pd.isna(value) else parse_ocr_text(str(value))
    return numbers[0] if len(numbers) == 1 else None


def _with_prefix(row: dict[str, object]) -> str | None:
    """The registry number with its letter in front, where the registry writes one with a
    space ("J 182"): `_label` keeps the digits only, and a plate read as J182 is that same
    number. None for every other row."""
    label = _label(row)
    if label is None:
        return None
    joined = "".join(str(row.get("NOME_COMPLETO_PORTA")).split()).upper()
    prefixed = len(joined) == len(label) + 1 and joined[0].isalpha() and joined[1:] == label
    return joined if prefixed and parse_ocr_text(joined) == [joined] else None


def _checked_by_hand(row: dict[str, object]) -> bool:
    value = row.get("MANUAL_CATEGORY")
    return not pd.isna(value) and bool(str(value).strip())


def choose(
    dataframe: pd.DataFrame,
    *,
    rows: int,
    captured_rows: int,
    seed: int,
    exclude: frozenset[str] = frozenset(),
):
    """Rows nobody checked by hand that have one registry number: the captured ones
    first, then a random draw from the rest, in shuffled order. `exclude` holds the case
    ids of earlier sheets, whose rows are not eligible."""
    cases = _cases(dataframe)
    unchecked = [row for row in cases if not _checked_by_hand(row) and _label(row) is not None]
    eligible = [row for row in unchecked if str(row["case"]) not in exclude]
    captured = [row for row in eligible if int(str(row["case"])[1:]) <= captured_rows][:rows]
    rest = [row for row in eligible if int(str(row["case"])[1:]) > captured_rows]
    chance = random.Random(seed)
    chosen = captured + chance.sample(rest, min(len(rest), rows - len(captured)))
    chance.shuffle(chosen)
    counts = {
        "rows_in_workbook": len(cases),
        "rows_eligible": len(eligible),
        "rows_in_sheet": len(chosen),
        "of_them_already_captured": len(captured),
    }
    if exclude:
        counts["rows_excluded"] = len(unchecked) - len(eligible)
    return chosen, counts


def write_sheet(chosen: list[dict[str, object]], path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "rows"
    sheet.append(COLUMNS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in chosen:
        sheet.append([row["case"], "open map"])
        link = sheet.cell(row=sheet.max_row, column=2)
        link.hyperlink = MAP_LINK.format(latitude=row["LATITUDE"], longitude=row["LONGITUDE"])
        link.style = "Hyperlink"
    last = max(2, sheet.max_row)
    for column, width in zip("ABCDEFG", (8, 12, 12, 10, 22, 16, 50)):
        sheet.column_dimensions[column].width = width
    for cell in sheet["C"]:
        cell.number_format = "@"  # text, so that 12A and 012 stay as typed
    for column, choices in (("D", SURE), ("E", DECIDED_BY), ("F", PIN_MISPLACED)):
        validation = DataValidation(
            type="list", formula1='"' + ",".join(choices) + '"', allow_blank=True
        )
        sheet.add_data_validation(validation)
        validation.add(f"{column}2:{column}{last}")
    sheet.freeze_panes = "A2"
    guide = workbook.create_sheet("how to fill")
    for line in INSTRUCTIONS:
        guide.append([line])
    guide.column_dimensions["A"].width = 110
    workbook.save(path)


def _text(value) -> str:
    """A cell as typed: Excel hands 12 back as a number, sometimes as 12.0."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def read_sheet(path: Path) -> list[dict[str, str]]:
    workbook = load_workbook(path, data_only=True)
    if "rows" not in workbook.sheetnames:
        raise ValueError("the sheet has no tab called rows")
    rows = workbook["rows"].iter_rows(values_only=True)
    header = [_text(value).upper() for value in next(rows, ())]
    missing = [name for name in COLUMNS[:6] if name != "MAP" and name not in header]
    if missing:
        raise ValueError("the sheet is missing columns: " + ", ".join(missing))
    filled = []
    for values in rows:
        row = dict(zip(header, (_text(value) for value in values)))
        if row.get("ID"):
            filled.append(row)
    return filled


def _choice(value: str, choices: tuple[str, ...]) -> str:
    value = value.lower()
    return value if value in choices else "not_stated"


def _answer(text: str) -> tuple[str, str | None]:
    """(`blank` | `cannot_tell` | `no_number` | `number` | `unclear`, the number)."""
    if not text:
        return "blank", None
    if text in CANNOT_TELL:
        return "cannot_tell", None
    if text.upper() in NO_NUMBER:
        return "no_number", None
    numbers = parse_ocr_text(text)
    return ("number", numbers[0]) if len(numbers) == 1 else ("unclear", None)


def _compare(number: str, label: str, with_prefix: str | None = None) -> str:
    """`with_prefix` is the label as `_with_prefix` gives it; either spelling agrees."""
    if number in (label, with_prefix):
        return "agree"
    same_digits = number_key(number) is not None and number_key(number) == number_key(label)
    return "differ_in_suffix_only" if same_digits else "differ"


def _tally(outcomes: list[str]) -> dict[str, int]:
    counts = Counter(outcomes)
    return {
        "numbers_given": len(outcomes),
        "agree": counts["agree"],
        "differ_in_suffix_only": counts["differ_in_suffix_only"],
        "differ": counts["differ"],
    }


def band(numbers_given: int, differing: int) -> dict[str, object]:
    """The rule fixed before the run, on confident answers; a suffix counts as differing."""
    if not numbers_given:
        return {"differing_share": None, "band": None}
    share = differing / numbers_given
    if share <= PERSON_CAN_SHARE:
        name = "a_person_can_do_it"
    elif share <= BUSINESS_DECIDES_SHARE:
        name = "the_business_decides_the_acceptable_error"
    else:
        name = "the_pin_does_not_identify_the_door"
    return {"differing_share": round(share, 3), "band": name}


def h2_bar(rows: int, answered: int, wrong: int) -> dict[str, object]:
    answered_share = answered / rows if rows else 0.0
    wrong_share = wrong / answered if answered else None
    return {
        "answered_share": round(answered_share, 3),
        "wrong_share": None if wrong_share is None else round(wrong_share, 3),
        "passes": wrong_share is not None
        and wrong_share <= BAR_WRONG_SHARE
        and answered_share >= BAR_ANSWERED_SHARE,
    }


def score(dataframe: pd.DataFrame, filled: list[dict[str, str]]) -> dict[str, object]:
    cases = _cases(dataframe)
    labels = {str(row["case"]): _label(row) for row in cases}
    prefixed = {str(row["case"]): _with_prefix(row) for row in cases}
    unknown = sorted({row["ID"] for row in filled if labels.get(row["ID"]) is None})
    if unknown:
        raise ValueError(f"{len(unknown)} sheet ids are not rows of this workbook")
    kinds: Counter[str] = Counter()
    unclear = []
    by_sure: dict[str, list[str]] = {}
    by_reason: dict[str, list[str]] = {}
    by_pin: dict[str, list[str]] = {}
    by_evidence: dict[str, list[str]] = {}
    for row in filled:
        kind, number = _answer(row.get("NUMBER", ""))
        kinds[kind] += 1
        if kind == "unclear":
            unclear.append(row["ID"])
        if number is None:
            continue
        outcome = _compare(number, str(labels[row["ID"]]), prefixed[row["ID"]])
        by_sure.setdefault(_choice(row.get("SURE", ""), SURE), []).append(outcome)
        by_reason.setdefault(_choice(row.get("DECIDED_BY", ""), DECIDED_BY), []).append(outcome)
        by_pin.setdefault(_choice(row.get("PIN_MISPLACED", ""), PIN_MISPLACED), []).append(outcome)
        by_evidence.setdefault(_choice(row.get("EVIDENCE", ""), EVIDENCE), []).append(outcome)
    everything = [outcome for outcomes in by_sure.values() for outcome in outcomes]
    confident = [outcome for name in CONFIDENT for outcome in by_sure.get(name, [])]
    result: dict[str, object] = {
        "rows_in_sheet": len(filled),
        "rows_left_blank": kinds["blank"],
        "cannot_tell": kinds["cannot_tell"],
        "entrance_without_a_number": kinds["no_number"],
        "all_answers": _tally(everything),
        "confident_answers": _tally(confident),
        "by_how_sure": {name: _tally(outcomes) for name, outcomes in sorted(by_sure.items())},
        "by_what_decided": {name: _tally(outcomes) for name, outcomes in sorted(by_reason.items())},
        "by_pin_misplaced": {name: _tally(outcomes) for name, outcomes in sorted(by_pin.items())},
        "rule": band(len(confident), len(confident) - confident.count("agree")),
        "h2_bar": h2_bar(len(filled), len(confident), len(confident) - confident.count("agree")),
    }
    if any(row.get("EVIDENCE") for row in filled):
        result["by_evidence"] = {
            name: _tally(outcomes) for name, outcomes in sorted(by_evidence.items())
        }
    if unclear:
        result["ids_with_an_answer_that_is_not_one_number"] = unclear
    return result


def _confident(filled: list[dict[str, str]]) -> dict[str, str | None]:
    """Per row id the one number given as sure or fairly, else None."""
    numbers = {}
    for row in filled:
        _, number = _answer(row.get("NUMBER", ""))
        numbers[row["ID"]] = number if _choice(row.get("SURE", ""), SURE) in CONFIDENT else None
    return numbers


def choose_counted(
    dataframe: pd.DataFrame, model: list[dict[str, str]], *, seed: int, uncounted: int = 0
) -> tuple[list[dict[str, object]], dict[str, int]]:
    """The records the model gave a confident number for, in shuffled order, and
    `uncounted` of the others drawn at random (the retest, which needs to know what a
    person reads where the model did not answer). Records need no registry number; the
    sheet written from them never shows the model's."""
    cases = {str(row["case"]): row for row in _cases(dataframe)}
    confident = _confident(model)
    unknown = [case for case in confident if case not in cases]
    if unknown:
        raise ValueError(f"{len(unknown)} answer ids are not rows of this workbook")
    counted = sorted(case for case in confident if confident[case] is not None)
    others = sorted(case for case in confident if confident[case] is None)
    if uncounted > len(others):
        raise ValueError(f"--uncounted asks for {uncounted}, but only {len(others)} records")
    drawn = random.Random(seed + 1).sample(others, uncounted) if uncounted else []
    chosen = [cases[case] for case in counted + drawn]
    random.Random(seed).shuffle(chosen)
    result = {"records_in_answers": len(confident), "counted_answers": len(counted)}
    if uncounted:
        result |= {"uncounted_in_answers": len(others), "uncounted_sampled": len(drawn)}
    return chosen, result


def agreement_band(agreement: float | None) -> str:
    """`pass` from the gate's share, `unclear` down to the unclear share, else `fail`."""
    if agreement is None:
        return "no_confident_reading"
    if agreement >= PILOT_AGREEMENT_SHARE:
        return "pass"
    return "unclear" if agreement >= PILOT_AGREEMENT_UNCLEAR_SHARE else "fail"


def _wilson(successes: int, total: int) -> tuple[float, float]:
    """The 95% Wilson interval of a share."""
    share = successes / total
    centre = (share + Z95**2 / (2 * total)) / (1 + Z95**2 / total)
    spread = Z95 * (share * (1 - share) / total + Z95**2 / (4 * total**2)) ** 0.5
    spread /= 1 + Z95**2 / total
    return max(0.0, centre - spread), min(1.0, centre + spread)


def _retest(
    records: int,
    counted: int,
    on_sheet: int,
    read_confidently: int,
    reading: Counter[str],
    agreement: float | None,
) -> dict[str, object]:
    """What the person read in the random sample of uncounted records, scaled to all of
    them, set against the share answered (decision R2 of the retest in
    docs/agents/application-plan.md). Counted answers not on the sheet are scaled from
    those that are."""
    sampled = sum(reading.values())
    uncounted = records - counted
    low, high = _wilson(reading["confident_number"], sampled)
    counted_readable = counted * read_confidently / on_sheet if on_sheet else 0.0

    def readable(share: float) -> float:
        return (counted_readable + uncounted * share) / records

    answered = counted / records
    estimate, lowest, highest = (
        readable(reading["confident_number"] / sampled),
        readable(low),
        readable(high),
    )
    ratio = answered / estimate if estimate else None
    ratio_low = answered / highest if highest else None
    ratio_high = answered / lowest if lowest else None
    if answered >= PILOT_ANSWERED_SHARE:
        met = agreement is not None and agreement >= PILOT_AGREEMENT_SHARE
        verdict = "bar_met" if met else "the_user_decides"
    elif estimate < PILOT_ANSWERED_SHARE:
        verdict = "bar_out_of_reach_for_these_records"
    elif ratio is not None and ratio < RETEST_MISSES_BELOW:
        verdict = "model_misses_numbers_a_person_reads"
    else:
        verdict = "the_user_decides"
    uncertain = answered < PILOT_ANSWERED_SHARE and (
        lowest < PILOT_ANSWERED_SHARE < highest
        or (
            ratio_low is not None
            and (ratio_high is None or ratio_low < RETEST_MISSES_BELOW < ratio_high)
        )
    )

    def interval(
        point: float | None, bottom: float | None, top: float | None
    ) -> dict[str, float | None]:
        return {
            name: None if value is None else round(value, 3)
            for name, value in (("estimate", point), ("low", bottom), ("high", top))
        }

    return {
        "uncounted_records": uncounted,
        "uncounted_sampled": sampled,
        "person_reading_of_the_sample": {
            name: reading[name]
            for name in (
                "confident_number",
                "guess",
                "cannot_tell",
                "no_number",
                "blank_or_unclear",
            )
        },
        "person_confident_share_of_uncounted": interval(
            reading["confident_number"] / sampled, low, high
        ),
        "readable_share_of_all_records": interval(estimate, lowest, highest),
        "counted_share_over_readable_share": interval(ratio, ratio_low, ratio_high),
        "counted_answers_not_on_the_sheet": counted - on_sheet,
        "reading": verdict,
        "reading_is_uncertain": uncertain,
    }


def compare(person: list[dict[str, str]], model: list[dict[str, str]]) -> dict[str, object]:
    """The person's blind reading of the counted answers against the model's, for records
    without a registry number. Agreement is not accuracy: the person is a noisy reference
    (docs/agents/application-plan.md, decision D4)."""
    model_rows = {row["ID"]: row for row in model}
    if len(model_rows) != len(model):
        raise ValueError("row ids repeat in the model's answers")
    if len({row["ID"] for row in person}) != len(person):
        raise ValueError("row ids repeat in the person's sheet")
    unknown = [row["ID"] for row in person if row["ID"] not in model_rows]
    if unknown:
        raise ValueError(f"{len(unknown)} sheet ids are not rows of the model's answers")
    counted = {case: number for case, number in _confident(model).items() if number is not None}
    kinds: Counter[str] = Counter()
    outcomes: list[str] = []
    by_evidence: dict[str, list[str]] = {}
    on_sheet = 0
    uncounted_reading: Counter[str] = Counter()
    for row in person:
        case = row["ID"]
        if case not in counted:
            kinds["not_a_counted_answer"] += 1
            kind, number = _answer(row.get("NUMBER", ""))
            if kind == "number" and number is not None:
                confident = _choice(row.get("SURE", ""), SURE) in CONFIDENT
                uncounted_reading["confident_number" if confident else "guess"] += 1
            else:
                uncounted_reading["blank_or_unclear" if kind in ("blank", "unclear") else kind] += 1
            continue
        on_sheet += 1
        kind, number = _answer(row.get("NUMBER", ""))
        if kind == "number" and number is not None:
            if _choice(row.get("SURE", ""), SURE) not in CONFIDENT:
                kinds["guess"] += 1
                continue
            outcome = _compare(counted[case], number)
            outcomes.append(outcome)
            evidence = _choice(model_rows[case].get("EVIDENCE", ""), EVIDENCE)
            by_evidence.setdefault(evidence, []).append(outcome)
        else:
            kinds[kind] += 1
    records = len(model)
    answered_share = len(counted) / records if records else 0.0
    agreement = outcomes.count("agree") / len(outcomes) if outcomes else None
    retest = (
        _retest(records, len(counted), on_sheet, len(outcomes), uncounted_reading, agreement)
        if uncounted_reading
        else None
    )
    return {
        "records_in_model_answers": records,
        "counted_answers": len(counted),
        "answered_share": round(answered_share, 3),
        "counted_answers_on_the_sheet": on_sheet,
        "person_gave_a_confident_number": len(outcomes),
        "person_confident_share_of_counted_on_the_sheet": (
            round(len(outcomes) / on_sheet, 3) if on_sheet else None
        ),
        "model_against_person": _tally(outcomes),
        "agreement_share": None if agreement is None else round(agreement, 3),
        "by_model_evidence": {name: _tally(found) for name, found in sorted(by_evidence.items())},
        "person_gave_a_guess": kinds["guess"],
        "person_cannot_tell": kinds["cannot_tell"],
        "person_found_no_number": kinds["no_number"],
        "person_blank_or_unclear": kinds["blank"] + kinds["unclear"],
        "sheet_rows_that_are_not_counted_answers": kinds["not_a_counted_answer"],
        "pilot_gate": {
            "answered_share_needed": PILOT_ANSWERED_SHARE,
            "answered_share_meets_gate": answered_share >= PILOT_ANSWERED_SHARE,
            "agreement_share_needed": PILOT_AGREEMENT_SHARE,
            "agreement_share_meets_gate": agreement is not None
            and agreement >= PILOT_AGREEMENT_SHARE,
            "agreement_unclear_from": PILOT_AGREEMENT_UNCLEAR_SHARE,
            "agreement_band": agreement_band(agreement),
        },
        "retest": retest,
    }


def cross(
    dataframe: pd.DataFrame, person: list[dict[str, str]], model: list[dict[str, str]]
) -> dict[str, object]:
    """The person's and the model's confident numbers side by side, each against the
    registry. Shows how much of the model's error the person shares."""
    cases = _cases(dataframe)
    labels = {str(row["case"]): _label(row) for row in cases}
    prefixed = {str(row["case"]): _with_prefix(row) for row in cases}
    first, second = _confident(person), _confident(model)
    if first.keys() != second.keys():
        raise ValueError("the two sheets do not hold the same row ids")
    unknown = [case for case in first if labels.get(case) is None]
    if unknown:
        raise ValueError(f"{len(unknown)} sheet ids are not rows of this workbook")
    groups: dict[str, list[str]] = {
        name: [] for name in ("same", "person_differs", "model_differs", "person", "model")
    }
    neither = 0
    shared_ids = []
    for case in sorted(first):
        a, b, label = first[case], second[case], str(labels[case])
        also = prefixed[case]
        if a is not None and b is not None:
            if a == b:
                groups["same"].append(_compare(a, label, also))
                if groups["same"][-1] != "agree":
                    shared_ids.append(case)
            else:
                groups["person_differs"].append(_compare(a, label, also))
                groups["model_differs"].append(_compare(b, label, also))
        elif a is not None:
            groups["person"].append(_compare(a, label, also))
        elif b is not None:
            groups["model"].append(_compare(b, label, also))
        else:
            neither += 1
    model_answers = [*groups["same"], *groups["model_differs"], *groups["model"]]
    wrong_elsewhere = [*groups["model_differs"], *groups["model"]]
    return {
        "rows": len(first),
        "neither_answered": neither,
        "both_gave_the_same_number": _tally(groups["same"]),
        "both_answered_with_different_numbers": {
            "person": _tally(groups["person_differs"]),
            "model": _tally(groups["model_differs"]),
        },
        "only_the_person_answered": _tally(groups["person"]),
        "only_the_model_answered": _tally(groups["model"]),
        # Not the pre-set score: the model's bar if, wherever the two gave the same
        # number, that number is right and the registry is not.
        "h2_bar_if_the_shared_numbers_are_right": h2_bar(
            len(first),
            len(model_answers),
            len(wrong_elsewhere) - wrong_elsewhere.count("agree"),
        ),
        "ids_where_both_gave_the_same_number_and_the_registry_differs": shared_ids,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sheet = commands.add_parser("sheet", help="write the sheet to fill in")
    sheet.add_argument("workbook", type=Path, help="development workbook")
    sheet.add_argument("--output", type=Path, required=True)
    sheet.add_argument("--rows", type=int, default=ROWS)
    sheet.add_argument("--captured-rows", type=int, default=CAPTURED_ROWS)
    sheet.add_argument("--seed", type=int, default=SEED)
    sheet.add_argument(
        "--exclude",
        type=Path,
        action="append",
        default=[],
        metavar="SHEET",
        help="an earlier sheet whose rows are left out; may be repeated",
    )
    scoring = commands.add_parser("score", help="score a filled sheet")
    scoring.add_argument("workbook", type=Path, help="the same development workbook")
    scoring.add_argument("sheet", type=Path)
    crossing = commands.add_parser("cross", help="the person and the model side by side")
    crossing.add_argument("workbook", type=Path, help="the same development workbook")
    crossing.add_argument("person", type=Path, help="the person's filled sheet")
    crossing.add_argument("model", type=Path, help="the model's answers in the same layout")
    pilot = commands.add_parser(
        "pilot-sheet", help="write the sheet of the model's counted answers, without them"
    )
    pilot.add_argument("workbook", type=Path, help="the workbook the model worked on")
    pilot.add_argument("model", type=Path, help="the model's answers")
    pilot.add_argument("--output", type=Path, required=True)
    pilot.add_argument("--seed", type=int, default=SEED)
    pilot.add_argument(
        "--uncounted",
        type=int,
        default=0,
        help="also this many records without a counted answer, drawn at random",
    )
    comparing = commands.add_parser("compare", help="the person's reading against the model's")
    comparing.add_argument("person", type=Path, help="the person's filled pilot sheet")
    comparing.add_argument("model", type=Path, help="the model's answers")
    args = parser.parse_args(argv)
    if args.command in ("sheet", "pilot-sheet") and args.output.exists():
        parser.error("the output file exists; it may hold answers, so it is not overwritten")
    if args.command == "sheet":
        if not 1 <= args.rows <= 200:
            parser.error("--rows must be 1 to 200")
    try:
        if args.command == "compare":
            print(json.dumps(compare(read_sheet(args.person), read_sheet(args.model)), indent=2))
            return 0
        dataframe = read_excel_any(args.workbook)
        if args.command == "pilot-sheet":
            if args.uncounted < 0:
                parser.error("--uncounted must not be negative")
            chosen, result = choose_counted(
                dataframe, read_sheet(args.model), seed=args.seed, uncounted=args.uncounted
            )
            if not chosen:
                parser.error("the model gave no counted answer")
            write_sheet(chosen, args.output)
        elif args.command == "sheet":
            used = frozenset(row["ID"] for path in args.exclude for row in read_sheet(path))
            chosen, result = choose(
                dataframe,
                rows=args.rows,
                captured_rows=args.captured_rows,
                seed=args.seed,
                exclude=used,
            )
            if not chosen:
                parser.error("no eligible rows in the workbook")
            write_sheet(chosen, args.output)
        elif args.command == "cross":
            result = cross(dataframe, read_sheet(args.person), read_sheet(args.model))
        else:
            result = score(dataframe, read_sheet(args.sheet))
    except OSError as exc:
        parser.error(type(exc).__name__)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
