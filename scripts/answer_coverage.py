"""What the street agent could see for each record, set against what it answered.

Counts only: never the numbers, coordinates, street names or the model's notes.

1. With `--answers`: the answers by outcome (counted, number given but not counted, no
   number, cannot tell) and by evidence, and how many notes of the "cannot tell" and "no
   number" answers contain each of a fixed list of terms. This part needs no network.
2. With `--confirm-lookups`: for every record the panoramas within 45 m, found by the
   agent's own `nearby_panoramas` (Street View metadata requests, which are free, at most
   26 a record), shown as three coverage groups and, with `--answers`, by outcome. The
   results are kept per record in a checkpoint without coordinates, so a stopped run
   goes on where it stopped. Imagery may have been updated since the agent ran.

On 402, in the repository folder (the preview needs no network and spends nothing):
    %USERPROFILE%\\py311\\python.exe scripts\\answer_coverage.py C:\\dnd\\eval\\n6\\dev.xlsx
        --answers C:\\dnd\\eval\\h2-answers-pilot.xlsx
    ... the same with --confirm-lookups > C:\\dnd\\eval\\pilot-coverage.json
"""

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path

# The repository's own code must win over any installed copy: 402's embedded Python
# neither adds the script's folder nor honours PYTHONPATH.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

from openpyxl import load_workbook  # noqa: E402

from door_number_detector.core.config import Config  # noqa: E402
from door_number_detector.core.google_street_view import (  # noqa: E402
    CameraPosition,
    StreetViewFetcher,
)
from door_number_detector.core.parsing import parse_ocr_text  # noqa: E402
from door_number_detector.core.street_agent import (  # noqa: E402
    AgentError,
    Target,
    nearby_panoramas,
    read_targets,
)

NO_NUMBER = {"NONE", "SN", "S/N"}
CONFIDENT = ("sure", "fairly")
OUTCOMES = ("counted", "number_not_counted", "no_number", "cannot_tell", "unclear", "blank")
NEAR_M = 20.0
ATTEMPTS = 3
PAUSE_S = 5.0
# What the model's notes say, as fixed words. A note may hold several; a count of notes
# with a word is a hint at the reason, not a judgement of it.
NOTE_TERMS = {
    "which_building_or_door": r"\bwhich\b|\beither\b|\bneither\b|belongs",
    "nothing_readable": r"\bnothing\b|\bnone\b|\bblank\b|no (door )?number|not (visible|readable)",
    "gate_wall_or_fence": r"\bgate\b|\bwall\b|\bfence\b|\bhedge\b",
    "rural_or_open_ground": r"\brural\b|\bisolated\b|\bplot\b|\bfarm\b|\bdirt\b|\btrack\b|\bfield\b",
    "says_no_street_view": r"no street view|no panoramas?\b|no imagery",
}
# Panorama coverage of a record, from the nearest panorama within 45 m.
BUCKETS = ("no_panorama_within_45m", "nearest_over_20m", "nearest_within_20m")

Lookup = tuple[int, float | None]  # panoramas within 45 m, distance of the nearest


def _text(value: object) -> str:
    """A cell as typed: Excel hands 12 back as a number, sometimes as 12.0."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def read_answers(path: Path) -> dict[str, dict[str, str]]:
    workbook = load_workbook(path, data_only=True)
    if "rows" not in workbook.sheetnames:
        raise ValueError("the answers have no tab called rows")
    rows = workbook["rows"].iter_rows(values_only=True)
    header = [_text(value).upper() for value in next(rows, ())]
    if "ID" not in header or "NUMBER" not in header:
        raise ValueError("the answers need the columns ID and NUMBER")
    answers = {}
    for values in rows:
        row = dict(zip(header, (_text(value) for value in values)))
        if row.get("ID"):
            answers[row["ID"]] = row
    return answers


def outcome(row: dict[str, str]) -> str:
    """How the model answered: the blind test's reading of NUMBER and SURE."""
    number = row.get("NUMBER", "")
    if not number:
        return "blank"
    if number == "?":
        return "cannot_tell"
    if number.upper() in NO_NUMBER:
        return "no_number"
    if len(parse_ocr_text(number)) != 1:
        return "unclear"
    return "counted" if row.get("SURE", "").lower() in CONFIDENT else "number_not_counted"


def tally_answers(answers: dict[str, dict[str, str]]) -> dict[str, object]:
    by_outcome = Counter(outcome(row) for row in answers.values())
    evidence: dict[str, Counter[str]] = defaultdict(Counter)
    terms: dict[str, Counter[str]] = defaultdict(Counter)
    for row in answers.values():
        kind = outcome(row)
        evidence[kind][row.get("EVIDENCE", "").lower() or "none"] += 1
        if kind in ("cannot_tell", "no_number"):
            note = row.get("NOTES", "").lower()
            for name, pattern in NOTE_TERMS.items():
                terms[kind][name] += bool(re.search(pattern, note))
    return {
        "records": len(answers),
        "by_outcome": {kind: by_outcome[kind] for kind in OUTCOMES},
        "by_outcome_and_evidence": {
            kind: dict(evidence[kind]) for kind in OUTCOMES if kind in evidence
        },
        "notes_with_term": {kind: dict(terms[kind]) for kind in ("cannot_tell", "no_number")},
    }


def bucket(lookup: Lookup) -> str:
    count, nearest = lookup
    if not count or nearest is None:
        return "no_panorama_within_45m"
    return "nearest_within_20m" if nearest <= NEAR_M else "nearest_over_20m"


def tally_coverage(
    lookups: dict[str, Lookup], answers: dict[str, dict[str, str]] | None
) -> dict[str, object]:
    counts = [count for count, _ in lookups.values()]
    result: dict[str, object] = {
        "records_looked_up": len(lookups),
        "by_coverage": dict(Counter(bucket(item) for item in lookups.values())),
        "median_panoramas": statistics.median(counts) if counts else None,
    }
    if answers is not None:
        crossed: dict[str, Counter[str]] = defaultdict(Counter)
        for case, lookup in lookups.items():
            if case in answers:
                crossed[outcome(answers[case])][bucket(lookup)] += 1
        result["by_outcome_and_coverage"] = {
            kind: {name: crossed[kind][name] for name in BUCKETS}
            for kind in OUTCOMES
            if kind in crossed
        }
    return result


def fingerprint(targets: Sequence[Target]) -> str:
    text = "|".join(f"{item.case},{item.latitude},{item.longitude}" for item in targets)
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def look_up(
    street_view,
    targets: Sequence[Target],
    checkpoint: Path,
    *,
    stamp: str,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, Lookup], int]:
    """(lookups by case id, records that still failed). Done records are not looked up
    again; a record whose metadata requests fail is tried `ATTEMPTS` times. `stamp` is
    the fingerprint of all the workbook's rows, so that a run with `--limit` can go on."""
    done: dict[str, Lookup] = {}
    if checkpoint.exists():
        saved = json.loads(checkpoint.read_text(encoding="utf-8"))
        if saved.get("fingerprint") != stamp:
            raise ValueError("the checkpoint belongs to other rows: move it away or give another")
        done = {case: (int(item[0]), item[1]) for case, item in saved["lookups"].items()}
    failed = 0
    for index, target in enumerate(targets, start=1):
        if target.case not in done:
            for attempt in range(ATTEMPTS):
                try:
                    cameras = nearby_panoramas(street_view, target.latitude, target.longitude)
                    break
                except AgentError:
                    if attempt + 1 < ATTEMPTS:
                        time.sleep(PAUSE_S)
            else:
                failed += 1
                continue
            here = CameraPosition(target.latitude, target.longitude, None, False)
            nearest = min(
                (StreetViewFetcher.distance_m(camera, here) for camera in cameras), default=None
            )
            done[target.case] = (len(cameras), None if nearest is None else round(nearest, 1))
            checkpoint.write_text(
                json.dumps({"fingerprint": stamp, "lookups": done}), encoding="utf-8"
            )
        if progress is not None:
            progress(index, len(targets))
    return {target.case: done[target.case] for target in targets if target.case in done}, failed


def _street_view() -> StreetViewFetcher:
    config = Config()
    return StreetViewFetcher(
        config.google_api_key, size=config.street_view_size, https_proxy=config.https_proxy
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("workbook", type=Path, help="the workbook the agent worked on")
    parser.add_argument("--answers", type=Path, help="the agent's answers.xlsx")
    parser.add_argument("--confirm-lookups", action="store_true", help="make the metadata requests")
    parser.add_argument("--limit", type=int, help="only the first N rows")
    parser.add_argument("--checkpoint", type=Path, help="default: next to the workbook")
    args = parser.parse_args(argv)
    try:
        everything = read_targets(args.workbook)
        answers = read_answers(args.answers) if args.answers else None
    except (OSError, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    if answers is not None:
        unknown = set(answers) - {item.case for item in everything}
        if unknown:
            parser.error(f"{len(unknown)} answer ids are not rows of this workbook")
    targets = everything[: args.limit]
    result: dict[str, object] = {"records": len(targets)}
    if answers is not None:
        result["answers"] = tally_answers(answers)
    if not args.confirm_lookups:
        result["lookups"] = {
            "preview": True,
            "records": len(targets),
            "free_metadata_requests_at_most": 26 * len(targets),
        }
    else:
        checkpoint = args.checkpoint or args.workbook.with_name("answer-coverage.checkpoint.json")

        def progress(done: int, total: int) -> None:
            if done % 20 == 0 or done == total:
                print(f"{done} of {total} records", file=sys.stderr)

        try:
            lookups, failed = look_up(
                _street_view(),
                targets,
                checkpoint,
                stamp=fingerprint(everything),
                progress=progress,
            )
        except (OSError, ValueError) as exc:
            parser.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        result["coverage"] = tally_coverage(lookups, answers) | {"records_failed": failed}
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
