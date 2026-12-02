"""Offline evaluation of the door-sequence street model on a captured manifest; counts only.

For every case, builds the street model from the captured frames (`core.street_model`),
answers the case's coordinate at several margin factors and compares with the label.
With `--address-db`, INE points feed the model, and the nearest INE number within 10 m
is a third source for the agreement table. With `--registry-rows`, the street's other
numbered records from the evaluation workbook (matched by ID_RUA) feed the sequence fit
and the database bias; the record being answered never does. Never prints numbers,
labels, OCR text, coordinates or panorama ids. No network calls.
"""

import argparse
import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from door_number_detector.core.address_points import AddressPoints
from door_number_detector.core.capture import _valid_rows
from door_number_detector.core.geometry import LocalFrame, distance
from door_number_detector.core.panoramas import MAX_DISTANCE_M
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.replay import _LABELLED_CATEGORIES
from door_number_detector.core.sources import read_excel_any
from door_number_detector.core.street_model import (
    MARGIN_K,
    POINT_RADIUS_M,
    RAY_CONSISTENCY_M,
    SIDES,
    Assignment,
    StreetModel,
    assign,
    case_readings,
    case_street_model,
)

K_VALUES = (0.5, MARGIN_K, 1.5, 2.0)
RAY_TOLERANCES_M = (2.0, RAY_CONSISTENCY_M, 5.0)
INE_RADIUS_M = 10.0
# Far enough to hold every point within 60 m of any panorama of a case.
INE_QUERY_RADIUS_M = POINT_RADIUS_M + MAX_DISTANCE_M
LABEL_RADII_M = (4, 6, 10, 20)
FACADE_OFFSET_LIMIT_M = 3.0
SAME_RECORD_M = 1.0
# A record this close with the target's number is almost always the same door entered
# twice, which would hand the model its answer.
SAME_DOOR_M = 10.0
NO_NUMBER_CATEGORY = "no_number_visible"
GATE_WRONG_SHARE = 0.05
_ANSWERS = ("direct", "inferred")


def _street_id(value) -> str | None:
    if pd.isna(value):
        return None
    text = str(value).strip().removesuffix(".0")
    return text or None


class RegistryRecords:
    """The numbered records of an evaluation workbook, looked up by a target's street."""

    def __init__(self, dataframe: pd.DataFrame):
        if "ID_RUA" not in dataframe.columns:
            raise ValueError("registry workbook needs an ID_RUA column")
        self._rows = []
        for row in _valid_rows(dataframe, max(1, len(dataframe))):
            label = row["NOME_COMPLETO_PORTA"]
            numbers = [] if pd.isna(label) else parse_ocr_text(str(label))
            self._rows.append(
                (
                    _street_id(row["ID_RUA"]),
                    float(str(row["LATITUDE"])),
                    float(str(row["LONGITUDE"])),
                    tuple(numbers) if len(numbers) == 1 else (),
                )
            )

    def around(
        self, latitude: float, longitude: float, labels: Sequence[str]
    ) -> tuple[list[tuple[float, float, tuple[str, ...]]], dict[str, int]]:
        """(latitude, longitude, numbers) of the other numbered records on the streets of
        the record at this coordinate, and counts of what was left out."""
        frame = LocalFrame(latitude, longitude)
        away = [distance((0.0, 0.0), frame.to_xy(row[1], row[2])) for row in self._rows]
        here = [row for row, metres in zip(self._rows, away) if metres <= SAME_RECORD_M]
        streets = {row[0] for row in here if row[0] is not None}
        records = []
        same_door = 0
        for (street, row_latitude, row_longitude, numbers), metres in zip(self._rows, away):
            if street not in streets or metres <= SAME_RECORD_M or not numbers:
                continue
            if metres <= SAME_DOOR_M and numbers[0] in labels:
                same_door += 1
                continue
            records.append((row_latitude, row_longitude, numbers))
        return records, {"target_not_found": int(not streets), "same_door_excluded": same_door}


def _outcome(answer: Assignment, label: str) -> str:
    if answer.kind not in _ANSWERS:
        return "abstain"
    return "correct" if answer.number == label else "wrong"


def _agreement(answer: str | None, label: str, ine_nearest: tuple[str, ...] | None) -> str:
    """How the Street View answer, the registry label and INE relate for one case."""
    if answer is None:
        if ine_nearest is None:
            return "abstain_ine_missing"
        return "abstain_registry_" + ("equals_ine" if label in ine_nearest else "differs_ine")
    matches_registry = answer == label
    if ine_nearest is None:
        return "reading_" + ("matches" if matches_registry else "differs") + "_registry_ine_missing"
    matches_ine = answer in ine_nearest
    if matches_registry and matches_ine:
        return "all_three_agree"
    if matches_registry:
        return "reading_and_registry_vs_ine"
    if matches_ine:
        return "reading_and_ine_vs_registry"
    return "reading_alone"


def _evidence(answer: Assignment) -> dict[str, object]:
    """What supports one answer, as counts and metres."""
    slot = answer.slot
    return {
        "kind": answer.kind,
        "reason": answer.reason,
        "cameras": None if slot is None else slot.cameras,
        "tiles": None if slot is None else slot.tiles,
        "margin_m": None if answer.margin_m is None else round(answer.margin_m, 1),
        "scale_m": None if answer.scale_m is None else round(answer.scale_m, 1),
        "ine_agrees": answer.ine_agrees,
        "registry_agrees": answer.registry_agrees,
        "out_of_sequence": slot is not None and "out_of_sequence" in slot.flags,
    }


def _model_report(
    models: Mapping[float, StreetModel], target: tuple[float, float]
) -> dict[str, object]:
    model = models[RAY_CONSISTENCY_M]
    facade = model.sides[1 if target[0] >= 0 else -1].facade
    facades = [model.sides[side].facade for side in SIDES]
    report: dict[str, object] = {
        "axis_source": model.scene.axis_source,
        "panoramas": len(model.scene.cameras),
        "plate_mode": model.plate_mode,
        "tracks_by_tolerance": {
            f"{tolerance:g}": item.counts["tracks_multi_camera"]
            for tolerance, item in models.items()
        },
        "facade_sources": ["none" if item is None else item.source for item in facades],
        "facade_target_offset_m": (
            None if facade is None else round(abs(facade.across_m - target[0]), 1)
        ),
        "ground_contact_gaps_m": [round(gap, 1) for gap in model.ground_contact_gaps_m],
        "slots_per_side": [len(model.sides[side].slots) for side in SIDES],
        "bias": (
            None
            if model.bias is None
            else {
                "along_m": round(model.bias.along_m, 1),
                "across_m": round(model.bias.across_m, 1),
                "matches": model.bias.matches,
            }
        ),
    }
    report |= model.counts
    return report


def evaluate_case(
    case, *, points: AddressPoints | None = None, registry: RegistryRecords | None = None
) -> dict[str, object]:
    category = case["category"]
    stated = parse_ocr_text(case.get("label") or "")
    labels = stated if category in _LABELLED_CATEGORIES else []
    label = labels[0] if len(labels) == 1 else None
    latitude, longitude = case["target_latitude"], case["target_longitude"]
    ine_records: list[tuple[float, float, tuple[str, ...]]] = []
    ine_nearest = None
    if points is not None:
        near = points.near(latitude, longitude, INE_QUERY_RADIUS_M)
        ine_records = [(point.latitude, point.longitude, point.numbers) for point in near]
        close = [point for point in near if point.distance_m <= INE_RADIUS_M]
        ine_nearest = close[0].numbers if close else None
    records: list[tuple[float, float, tuple[str, ...]]] = []
    registry_counts = None
    if registry is not None:
        records, registry_counts = registry.around(latitude, longitude, stated)
        registry_counts["records"] = len(records)

    models = {
        tolerance: case_street_model(
            case, ine_records=ine_records, registry_records=records, tolerance_m=tolerance
        )
        for tolerance in RAY_TOLERANCES_M
    }
    model = models[RAY_CONSISTENCY_M]
    target = model.scene.point(latitude, longitude)
    answers = {k: assign(target, model, k) for k in K_VALUES}
    default = answers[MARGIN_K]
    report: dict[str, object] = {
        "id": case["id"],
        "category": category,
        "scored": label is not None,
        "frames": len(case["frames"]),
        "registry": registry_counts,
        "answer": _evidence(default),
    }
    report |= _model_report(models, target)
    if category == NO_NUMBER_CATEGORY:
        report["no_number"] = {
            f"{k:g}": (
                "seen"
                if answer.kind == "no_number_seen"
                else "answered_a_number"
                if answer.kind in _ANSWERS
                else "abstain"
            )
            for k, answer in answers.items()
        }
    if label is None:
        return report

    corrected = target
    if model.bias is not None:
        corrected = (target[0] - model.bias.across_m, target[1] - model.bias.along_m)
    holding = [
        distance(corrected, (slot.across_m, slot.along_m))
        for side in model.sides.values()
        for slot in side.slots
        if slot.number == label
    ]
    curve = {}
    for k, answer in answers.items():
        outcome = _outcome(answer, label)
        curve[f"{k:g}"] = {
            "kind": answer.kind,
            "outcome": outcome,
            # On a registry-only row, Street View and INE agreeing against the registry.
            "disputed": category == "registry"
            and outcome == "wrong"
            and ine_nearest is not None
            and answer.number in ine_nearest,
        }
    report |= {
        "label_read": any(reading.number == label for reading in case_readings(case)),
        "label_slot_distance_m": round(min(holding), 1) if holding else None,
        "ine_available": ine_nearest is not None,
        "ine_has_label": (label in ine_nearest) if ine_nearest is not None else None,
        "curve": curve,
        "agreement": _agreement(default.number, label, ine_nearest),
    }
    return report


def _quantiles(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)

    def pick(fraction):
        return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)], 1)

    return {"p50": pick(0.5), "p90": pick(0.9)}


def _counted(values: Iterable) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _score(scored: Sequence[dict], k: float) -> dict[str, Any]:
    """Answered, right and wrong rows at one margin factor; inferred answers also apart."""
    entries = [report["curve"][f"{k:g}"] for report in scored]
    counts = Counter(
        (entry["kind"], entry["outcome"]) for entry in entries if entry["outcome"] != "abstain"
    )
    correct = sum(counts[kind, "correct"] for kind in _ANSWERS)
    wrong = sum(counts[kind, "wrong"] for kind in _ANSWERS)
    answered = correct + wrong
    disputed = sum(entry["disputed"] for entry in entries)
    return {
        "k": k,
        "answered": answered,
        "correct": correct,
        "wrong": wrong,
        "direct_correct": counts["direct", "correct"],
        "direct_wrong": counts["direct", "wrong"],
        "inferred_correct": counts["inferred", "correct"],
        "inferred_wrong": counts["inferred", "wrong"],
        "registry_disputed": disputed,
        "wrong_share": round(wrong / answered, 3) if answered else None,
        "wrong_share_excluding_disputed": (
            round((wrong - disputed) / (answered - disputed), 3) if answered - disputed else None
        ),
        "coverage": round(answered / len(scored), 3) if scored else None,
    }


def gate(reports: Sequence[dict], *, holdout: bool) -> dict[str, object]:
    """The primary gate at the default margin: wrong at most 5% of answered, on the
    confirmed rows, or on every scored row of a holdout manifest. No answers, no verdict."""
    scored = [
        report
        for report in reports
        if report["scored"] and (holdout or report["category"] == "visible")
    ]
    score = _score(scored, MARGIN_K)
    return {
        "rows": "holdout" if holdout else "confirmed",
        "scored": len(scored),
        **score,
        **verdict(score["answered"], score["wrong"], score["registry_disputed"]),
    }


def verdict(answered: int, wrong: int, disputed: int) -> dict[str, object]:
    """Whether wrong answers stay within 5% of answered ones, with and without the
    disputed registry rows; no answers, no verdict."""
    return {
        "max_wrong_share": GATE_WRONG_SHARE,
        "passes": wrong <= GATE_WRONG_SHARE * answered if answered else None,
        "passes_excluding_disputed": (
            wrong - disputed <= GATE_WRONG_SHARE * (answered - disputed)
            if answered - disputed
            else None
        ),
    }


def summarize_group(reports: Sequence[dict]) -> dict[str, object]:
    scored = [report for report in reports if report["scored"]]
    offsets = [
        report["facade_target_offset_m"]
        for report in reports
        if report["facade_target_offset_m"] is not None
    ]
    gaps = [gap for report in reports for gap in report["ground_contact_gaps_m"]]
    biases = [report["bias"] for report in reports if report["bias"] is not None]
    label_distances = [
        report["label_slot_distance_m"]
        for report in scored
        if report["label_slot_distance_m"] is not None
    ]
    answers = [report["answer"] for report in reports if report["answer"]["kind"] in _ANSWERS]
    summary: dict[str, object] = {
        "cases": len(reports),
        "scored": len(scored),
        "frames_per_case": _quantiles([report["frames"] for report in reports]),
        "panoramas_per_case": _quantiles([report["panoramas"] for report in reports]),
        "axis_source": _counted(report["axis_source"] for report in reports),
        "plate_mode_cases": sum(report["plate_mode"] for report in reports),
        "doors_per_case": _quantiles([report["observations"] for report in reports]),
        "tracks_multi_camera_by_ray_tolerance_m": {
            f"{tolerance:g}": sum(
                report["tracks_by_tolerance"][f"{tolerance:g}"] for report in reports
            )
            for tolerance in RAY_TOLERANCES_M
        },
        "facade_source": _counted(
            source for report in reports for source in report["facade_sources"]
        ),
        "facade_target_offset_m": _quantiles(offsets),
        "facade_target_offset_above_3m": sum(value > FACADE_OFFSET_LIMIT_M for value in offsets),
        "ground_contact_gap_m": _quantiles(gaps),
        "ground_contact_doors": len(gaps),
        "slots_per_side": _quantiles(
            [count for report in reports for count in report["slots_per_side"]]
        ),
        "bias_applied": len(biases),
        "bias_along_m": _quantiles([abs(bias["along_m"]) for bias in biases]),
        "bias_across_m": _quantiles([abs(bias["across_m"]) for bias in biases]),
    }
    for name in (
        "cameras_excluded",
        "readings",
        "tracks",
        "tracks_multi_camera",
        "tracks_unplaced",
        "readings_on_doors",
        "readings_joined_to_doors",
        "readings_on_walls",
        "readings_unplaced",
        "wall_slots",
        "slots_out_of_sequence",
        "points_out_of_sequence",
    ):
        summary[name] = sum(report[name] for report in reports)
    registry = [report["registry"] for report in reports if report["registry"] is not None]
    if registry:
        summary["registry_records"] = {
            "cases_with_records": sum(item["records"] > 0 for item in registry),
            "records_per_case": _quantiles([item["records"] for item in registry]),
            "targets_not_found": sum(item["target_not_found"] for item in registry),
            "same_door_records_excluded": sum(item["same_door_excluded"] for item in registry),
        }
    summary |= {
        "label_read": sum(report["label_read"] for report in scored),
        "label_on_a_slot": len(label_distances),
        "label_slot_within_m": {
            str(radius): sum(value <= radius for value in label_distances)
            for radius in LABEL_RADII_M
        },
        "ine_available": sum(report["ine_available"] for report in scored),
        "ine_has_label": sum(bool(report["ine_has_label"]) for report in scored),
        "curve": [_score(scored, k) for k in K_VALUES],
        "assignment_kinds": _counted(report["answer"]["kind"] for report in scored),
        "abstain_reasons": _counted(
            report["answer"]["reason"] for report in scored if report["answer"]["kind"] == "abstain"
        ),
        "agreement": _counted(report["agreement"] for report in scored),
        "answers": {
            "count": len(answers),
            "cameras_per_slot": _quantiles([item["cameras"] for item in answers]),
            "tiles_per_slot": _quantiles([item["tiles"] for item in answers]),
            "margin_m": _quantiles([item["margin_m"] for item in answers]),
            "scale_m": _quantiles([item["scale_m"] for item in answers]),
            "ine": _counted(_verdict(item["ine_agrees"]) for item in answers),
            "records": _counted(_verdict(item["registry_agrees"]) for item in answers),
            "out_of_sequence": sum(item["out_of_sequence"] for item in answers),
        },
    }
    unnumbered = [report["no_number"] for report in reports if "no_number" in report]
    if unnumbered:
        summary["no_number_rows"] = {
            "rows": len(unnumbered),
            "by_k": {f"{k:g}": _counted(item[f"{k:g}"] for item in unnumbered) for k in K_VALUES},
        }
    return summary


def _verdict(agrees: bool | None) -> str:
    return "silent" if agrees is None else "agrees" if agrees else "differs"


def summarize(reports: Sequence[dict]) -> dict[str, object]:
    groups: dict[str, list] = {"all": list(reports)}
    for report in reports:
        groups.setdefault(report["category"], []).append(report)
    return {name: summarize_group(group) for name, group in groups.items()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--model", choices=("sequence",), default="sequence")
    parser.add_argument("--address-db", type=Path)
    parser.add_argument(
        "--registry-rows", type=Path, help="evaluation workbook with ID_RUA and numbered records"
    )
    parser.add_argument(
        "--holdout", action="store_true", help="gate every scored row of this manifest"
    )
    parser.add_argument("--cases", action="store_true", help="also print per-case counts")
    args = parser.parse_args(argv)
    if args.manifest.stat().st_size > 64 * 1024 * 1024:
        parser.error("manifest exceeds 64 MiB")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    cases = manifest.get("cases")
    if manifest.get("version") != 1 or not isinstance(cases, list) or not 1 <= len(cases) <= 2000:
        parser.error("expected version 1 and 1 to 2000 cases")
    registry = None
    if args.registry_rows is not None:
        try:
            registry = RegistryRecords(read_excel_any(args.registry_rows))
        except (OSError, ValueError) as exc:
            parser.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    points = None
    if args.address_db is not None:
        try:
            points = AddressPoints(args.address_db)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    try:
        reports = [evaluate_case(case, points=points, registry=registry) for case in cases]
    finally:
        if points is not None:
            points.close()
    output: dict[str, object] = {
        "configuration": {
            "model": args.model,
            "default_k": MARGIN_K,
            "ray_tolerance_m": RAY_CONSISTENCY_M,
            "ine_radius_m": INE_RADIUS_M if points is not None else None,
            "registry_rows": registry is not None,
            "holdout": args.holdout,
        },
        "gate": gate(reports, holdout=args.holdout),
        "summary": summarize(reports),
    }
    if args.cases:
        output["cases"] = [
            {key: value for key, value in report.items() if key != "ground_contact_gaps_m"}
            for report in reports
        ]
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
