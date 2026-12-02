"""Offline accuracy of door-number lookup in local address points; no network calls.

For each workbook row with a single registry door number, finds the numbered
address points near the row's coordinates and reports counts only: never
numbers, labels, streets or coordinates. Rules answer with the nearest point's
number when it is within a distance and no differently numbered point is within
a margin of it. Diagnostics count whether street or postcode matching could have
rejected wrong nearest points, and whether missing labels exist with another suffix.
"""

import argparse
import json
import math
from pathlib import Path

import pandas as pd

from door_number_detector.core.address_points import AddressPoints, lookup_number
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.sources import read_excel_any

MAX_ROWS = 5000
LABEL_RADII_M = (5, 10, 20, 30, 50)
RULE_DISTANCES_M = (5, 10, 15, 20, 30)
RULE_MARGINS_M = (0, 3, 5, 10)
_REQUIRED_COLUMNS = {"NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"}


def _quantiles(values):
    if not values:
        return None
    ordered = sorted(values)

    def pick(fraction):
        return round(ordered[max(0, math.ceil(fraction * len(ordered)) - 1)], 1)

    return {"p25": pick(0.25), "p50": pick(0.5), "p75": pick(0.75), "p90": pick(0.9)}


def _base_number(number: str) -> str:
    return "".join(character for character in number if character.isdigit())


def _coordinate(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def scored_rows(dataframe: pd.DataFrame):
    """(latitude, longitude, label) for rows with valid coordinates and one door number."""
    if not _REQUIRED_COLUMNS.issubset(dataframe.columns):
        raise ValueError("workbook is missing required columns")
    rows, skipped = [], 0
    for record in dataframe[sorted(_REQUIRED_COLUMNS)].to_dict("records"):
        latitude = _coordinate(record["LATITUDE"])
        longitude = _coordinate(record["LONGITUDE"])
        value = record["NOME_COMPLETO_PORTA"]
        labels = [] if pd.isna(value) else parse_ocr_text(str(value))
        if (
            latitude is None
            or longitude is None
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
            or len(labels) != 1
        ):
            skipped += 1
            continue
        rows.append((latitude, longitude, labels[0]))
    return rows, skipped


def evaluate(rows, points: AddressPoints, *, radius_m=50.0):
    label_within = dict.fromkeys(LABEL_RADII_M, 0)
    rules = {
        (distance, margin): {"answered": 0, "correct": 0, "wrong": 0}
        for distance in RULE_DISTANCES_M
        for margin in RULE_MARGINS_M
    }
    nearest_distances, label_distances = [], []
    no_points = label_is_nearest = 0
    diagnostics = dict.fromkeys(
        (
            "nearest_wrong",
            "nearest_wrong_same_street_as_label",
            "nearest_wrong_same_postcode_as_label",
            "label_missing",
            "label_missing_same_base_number",
        ),
        0,
    )
    for latitude, longitude, label in rows:
        near = points.near(latitude, longitude, radius_m)
        label_point = next((item for item in near if label in item.numbers), None)
        if not near:
            no_points += 1
        else:
            nearest_distances.append(near[0].distance_m)
            label_is_nearest += label in near[0].numbers
            if label not in near[0].numbers and label_point is not None:
                # Would matching the street or postcode have rejected the wrong point?
                diagnostics["nearest_wrong"] += 1
                diagnostics["nearest_wrong_same_street_as_label"] += (
                    near[0].street.casefold() == label_point.street.casefold()
                )
                diagnostics["nearest_wrong_same_postcode_as_label"] += (
                    near[0].postcode == label_point.postcode
                )
        if label_point is None:
            # Missing, or written with another suffix ("12" for "12A", or the reverse)?
            diagnostics["label_missing"] += 1
            base = _base_number(label)
            diagnostics["label_missing_same_base_number"] += any(
                _base_number(number) == base for item in near for number in item.numbers
            )
        else:
            label_distances.append(label_point.distance_m)
            for radius in LABEL_RADII_M:
                label_within[radius] += label_point.distance_m <= radius
        for (distance, margin), counts in rules.items():
            answer = lookup_number(near, max_distance_m=distance, margin_m=margin)
            if answer is not None:
                counts["answered"] += 1
                counts["correct" if answer == label else "wrong"] += 1
    return {
        "scored": len(rows),
        "no_point_within_radius": no_points,
        "label_is_nearest": label_is_nearest,
        "label_within_m": {str(radius): count for radius, count in label_within.items()},
        "nearest_distance_m": _quantiles(nearest_distances),
        "label_distance_m": _quantiles(label_distances),
        "diagnostics": diagnostics,
        "rules": [
            {"max_distance_m": distance, "margin_m": margin} | counts
            for (distance, margin), counts in rules.items()
        ],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--address-db", type=Path, required=True)
    parser.add_argument("--radius-m", type=float, default=50.0)
    args = parser.parse_args(argv)
    if not math.isfinite(args.radius_m) or not 1 <= args.radius_m <= 200:
        parser.error("--radius-m must be between 1 and 200")
    try:
        dataframe = read_excel_any(args.workbook)
        rows, skipped = scored_rows(dataframe)
        points = AddressPoints(args.address_db)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if len(rows) > MAX_ROWS:
        parser.error(f"at most {MAX_ROWS} scored rows")
    try:
        summary = evaluate(rows, points, radius_m=args.radius_m)
    finally:
        points.close()
    print(
        json.dumps(
            {
                "configuration": {"radius_m": args.radius_m},
                "summary": {"rows": len(dataframe), "skipped_rows": skipped} | summary,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
