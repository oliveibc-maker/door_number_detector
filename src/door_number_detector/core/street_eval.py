"""Offline evaluation of the street model on a captured manifest; counts only.

For every labelled case, places the recorded readings with `core.street_model`,
answers under a grid of rules and compares with the label. With `--address-db`, the
nearest INE address number within 10 m gives a third, independent source, and the
summary counts how the three sources agree. Never prints numbers, labels, OCR text or
coordinates. No network calls.
"""

import argparse
import json
import math
from collections import Counter
from pathlib import Path

from door_number_detector.core.address_points import AddressPoints
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.replay import _LABELLED_CATEGORIES
from door_number_detector.core.street_model import (
    Rule,
    case_readings,
    case_scene,
    decide,
    localise,
)

RULE_DISTANCES_M = (4, 6, 8, 10)
RULE_MARGINS_M = (0, 2, 4)
RULE_MIN_CAMERAS = (1, 2)
DEFAULT_RULE = Rule(max_distance_m=6, margin_m=2, min_tiles=1, min_cameras=1)
LABEL_RADII_M = (4, 6, 10, 20)
INE_RADIUS_M = 10.0


def rules() -> list[Rule]:
    return [
        Rule(max_distance_m=distance, margin_m=margin, min_cameras=cameras)
        for distance in RULE_DISTANCES_M
        for margin in RULE_MARGINS_M
        for cameras in RULE_MIN_CAMERAS
    ]


def _rule_key(rule: Rule) -> str:
    return f"{rule.max_distance_m:g}m/{rule.margin_m:g}m/{rule.min_cameras}cam"


def _outcome(answer: str | None, label: str) -> str:
    if answer is None:
        return "abstain"
    return "correct" if answer == label else "wrong"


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


def evaluate_case(case, *, points: AddressPoints | None = None) -> dict[str, object]:
    category = case["category"]
    labels = parse_ocr_text(case.get("label") or "") if category in _LABELLED_CATEGORIES else []
    readings = case_readings(case)
    scene = case_scene(case)
    plates, counts = localise(readings, scene)
    report: dict[str, object] = {
        "id": case["id"],
        "category": category,
        "scored": len(labels) == 1,
        "frames": len(case["frames"]),
        "cameras": len({frame.get("camera", {}).get("pano_id") for frame in case["frames"]}),
        "readings": len(readings),
        "plates": len(plates),
        "nearest_plate_distance_m": round(plates[0].distance_m, 1) if plates else None,
    }
    report |= counts
    if not report["scored"]:
        return report
    label = labels[0]
    ine_nearest = None
    if points is not None:
        near = points.near(case["target_latitude"], case["target_longitude"], INE_RADIUS_M)
        ine_nearest = near[0].numbers if near else None
    label_plates = [plate for plate in plates if plate.number == label]
    report |= {
        "label_read": any(reading.number == label for reading in readings),
        "label_plate_distance_m": (
            round(min(plate.distance_m for plate in label_plates), 1) if label_plates else None
        ),
        "ine_available": ine_nearest is not None,
        "ine_has_label": (label in ine_nearest) if ine_nearest is not None else None,
    }
    results = {}
    for rule in rules():
        direct = decide(plates, rule)
        entry: dict[str, object] = {
            "direct": _outcome(direct.number, label),
            "reason": direct.reason,
        }
        if direct.number is None:
            inferred = decide(plates, Rule(**(vars(rule) | {"infer": True})))
            entry["inferred"] = (
                _outcome(inferred.number, label) if inferred.kind == "inferred" else None
            )
        else:
            entry["inferred"] = None
        entry["answer_in_ine"] = (
            (direct.number in ine_nearest)
            if direct.number is not None and ine_nearest is not None
            else None
        )
        results[_rule_key(rule)] = entry
    report["rules"] = results
    default = decide(plates, DEFAULT_RULE)
    report["agreement"] = _agreement(default.number, label, ine_nearest)
    report["abstain_reason"] = default.reason if default.number is None else None
    return report


def _quantiles(values):
    if not values:
        return None
    ordered = sorted(values)

    def pick(fraction):
        return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)], 1)

    return {"p50": pick(0.5), "p90": pick(0.9)}


def summarize_group(reports) -> dict[str, object]:
    scored = [report for report in reports if report["scored"]]
    label_distances = [
        report["label_plate_distance_m"]
        for report in scored
        if report["label_plate_distance_m"] is not None
    ]
    summary: dict[str, object] = {
        "cases": len(reports),
        "scored": len(scored),
        "frames_per_case": _quantiles([report["frames"] for report in reports]),
        "cameras_per_case": _quantiles([report["cameras"] for report in reports]),
        "plates_per_case": _quantiles([report["plates"] for report in reports]),
        "unlocalised_rays": sum(report["unlocalised_rays"] for report in reports),
        "conflicts_dropped": sum(report["conflicts_dropped"] for report in reports),
        "label_read": sum(report["label_read"] for report in scored),
        "label_plate_within_m": {
            str(radius): sum(value <= radius for value in label_distances)
            for radius in LABEL_RADII_M
        },
        "nearest_plate_distance_m": _quantiles(
            [
                report["nearest_plate_distance_m"]
                for report in reports
                if report["nearest_plate_distance_m"] is not None
            ]
        ),
        "ine_available": sum(report["ine_available"] for report in scored),
        "ine_has_label": sum(bool(report["ine_has_label"]) for report in scored),
    }
    rule_rows = []
    for rule in rules():
        key = _rule_key(rule)
        entries = [report["rules"][key] for report in scored]
        correct = sum(entry["direct"] == "correct" for entry in entries)
        wrong = sum(entry["direct"] == "wrong" for entry in entries)
        disputed = sum(
            entry["direct"] == "wrong" and entry["answer_in_ine"] is True for entry in entries
        )
        rule_rows.append(
            {
                "rule": key,
                "answered": correct + wrong,
                "correct": correct,
                "wrong": wrong,
                "wrong_share": round(wrong / (correct + wrong), 3) if correct + wrong else None,
                "registry_disputed": disputed,
                "wrong_share_excluding_disputed": (
                    round((wrong - disputed) / (correct + wrong - disputed), 3)
                    if correct + wrong - disputed
                    else None
                ),
                "inferred_correct": sum(entry["inferred"] == "correct" for entry in entries),
                "inferred_wrong": sum(entry["inferred"] == "wrong" for entry in entries),
            }
        )
    summary["rules"] = rule_rows
    summary["default_rule"] = _rule_key(DEFAULT_RULE)
    summary["agreement"] = dict(sorted(Counter(report["agreement"] for report in scored).items()))
    summary["abstain_reasons"] = dict(
        sorted(
            Counter(
                report["abstain_reason"]
                for report in scored
                if report["abstain_reason"] is not None
            ).items()
        )
    )
    return summary


def summarize(reports) -> dict[str, object]:
    groups: dict[str, list] = {"all": list(reports)}
    for report in reports:
        groups.setdefault(report["category"], []).append(report)
    return {name: summarize_group(group) for name, group in groups.items()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--address-db", type=Path)
    parser.add_argument("--cases", action="store_true", help="also print per-case counts")
    args = parser.parse_args(argv)
    if args.manifest.stat().st_size > 64 * 1024 * 1024:
        parser.error("manifest exceeds 64 MiB")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    cases = manifest.get("cases")
    if manifest.get("version") != 1 or not isinstance(cases, list) or not 1 <= len(cases) <= 2000:
        parser.error("expected version 1 and 1 to 2000 cases")
    points = None
    if args.address_db is not None:
        try:
            points = AddressPoints(args.address_db)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    try:
        reports = [evaluate_case(case, points=points) for case in cases]
    finally:
        if points is not None:
            points.close()
    output: dict[str, object] = {
        "configuration": {
            "default_rule": _rule_key(DEFAULT_RULE),
            "ine_radius_m": INE_RADIUS_M if points is not None else None,
        },
        "summary": summarize(reports),
    }
    if args.cases:
        output["cases"] = reports
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
