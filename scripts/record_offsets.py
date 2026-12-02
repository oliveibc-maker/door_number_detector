"""How far database records sit from address points with the same number, and how much
of that is one shift per street. Counts and metres only.

Step 1 of docs/agents/door-sequence-plan.md failed, and Street View can only pick a
record's door if the record is within a few metres of it, or off by about the same
amount as the other records of its street, which the street correction removes. On 402:
    %USERPROFILE%\\py311\\python.exe scripts\\record_offsets.py C:\\dnd\\eval\\n3\\dev.xlsx
        --address-db C:\\dnd\\data\\address\\ine-pt-2023.sqlite
No network. Never prints numbers, coordinates, street names or street ids.
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

# The repository's own code must win over any installed copy: 402's embedded Python
# neither adds the script's folder nor honours PYTHONPATH.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

import pandas as pd  # noqa: E402

from door_number_detector.core.address_points import AddressPoints  # noqa: E402
from door_number_detector.core.capture import _valid_rows  # noqa: E402
from door_number_detector.core.geometry import (  # noqa: E402
    LocalFrame,
    across_axis,
    along_axis,
    principal_bearing,
    robust_median,
)
from door_number_detector.core.parsing import parse_ocr_text  # noqa: E402
from door_number_detector.core.sources import read_excel_any  # noqa: E402
from door_number_detector.core.street_eval import _quantiles, _street_id  # noqa: E402

SEARCH_RADIUS_M = 50.0
# Points of the same street within this distance give the direction of the road.
ROAD_RADIUS_M = 60.0
MIN_STREET_ROWS = 3
WITHIN_M = (2, 4, 8)


def measure(dataframe: pd.DataFrame, points: AddressPoints) -> dict[str, object]:
    if "ID_RUA" not in dataframe.columns:
        raise ValueError("the workbook needs an ID_RUA column")
    rows = _valid_rows(dataframe, max(1, len(dataframe)))
    numbered = 0
    offsets: list[tuple[float, float]] = []
    along: list[float] = []
    across: list[float] = []
    streets: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for row in rows:
        label = row["NOME_COMPLETO_PORTA"]
        numbers = [] if pd.isna(label) else parse_ocr_text(str(label))
        if len(numbers) != 1:
            continue
        numbered += 1
        latitude, longitude = float(str(row["LATITUDE"])), float(str(row["LONGITUDE"]))
        near = points.near(latitude, longitude, SEARCH_RADIUS_M)
        point = next((item for item in near if numbers[0] in item.numbers), None)
        if point is None:
            continue
        frame = LocalFrame(point.latitude, point.longitude)
        offset = frame.to_xy(latitude, longitude)  # the record, seen from the point
        offsets.append(offset)
        street = _street_id(row["ID_RUA"])
        if street is not None:
            streets[street].append(offset)
        if point.street:
            line = [
                frame.to_xy(item.latitude, item.longitude)
                for item in points.near(point.latitude, point.longitude, ROAD_RADIUS_M)
                if item.street == point.street
            ]
            bearing = principal_bearing(line) if len(line) >= 3 else None
            if bearing is not None:
                along.append(abs(along_axis(offset, (0.0, 0.0), bearing)))
                across.append(abs(across_axis(offset, (0.0, 0.0), bearing)))
    before: list[float] = []
    after: list[float] = []
    shared = [group for group in streets.values() if len(group) >= MIN_STREET_ROWS]
    for group in shared:
        for index, own in enumerate(group):
            # The shift the other records of the street agree on, without this one.
            others = group[:index] + group[index + 1 :]
            shift = [robust_median([item[axis] for item in others]) or 0.0 for axis in (0, 1)]
            before.append(math.hypot(*own))
            after.append(math.hypot(own[0] - shift[0], own[1] - shift[1]))
    lengths = [math.hypot(*offset) for offset in offsets]
    return {
        "rows": len(rows),
        "rows_with_a_single_number": numbered,
        "rows_with_that_number_within_50m": len(offsets),
        "offset_m": _quantiles(lengths),
        "offset_within_m": {
            str(limit): sum(value <= limit for value in lengths) for limit in WITHIN_M
        },
        "rows_with_a_road_direction": len(along),
        "along_road_m": _quantiles(along),
        "across_road_m": _quantiles(across),
        "streets_with_3_or_more": len(shared),
        "rows_on_those_streets": len(before),
        "offset_on_those_streets_m": _quantiles(before),
        "offset_left_after_the_street_shift_m": _quantiles(after),
        "within_4m_before": sum(value <= 4 for value in before),
        "within_4m_after": sum(value <= 4 for value in after),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("workbook", type=Path, help="evaluation workbook with ID_RUA")
    parser.add_argument("--address-db", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        dataframe = read_excel_any(args.workbook)
        points = AddressPoints(args.address_db)
    except (OSError, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    try:
        result = measure(dataframe, points)
    except ValueError as exc:
        parser.error(str(exc))
    finally:
        points.close()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
