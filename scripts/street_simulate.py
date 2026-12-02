"""Precision and coverage of the door-sequence model on synthetic streets; counts only.

Step 2 of docs/agents/door-sequence-plan.md. Builds made-up streets (doors every 3 to
8 m on both sides, 60% of numbered doors readable, half a degree of box noise), captures
them as the pipeline would and scores them like `core.street_eval`, for each camera
position error and target coordinate offset. The curve shows what coverage a 5% wrong
share can buy at each noise level. No network calls and no real data.
"""

import argparse
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPOSITORY / "src"), str(REPOSITORY / "tests")]

from support.street_synthetic import Street, street  # noqa: E402

from door_number_detector.core.address_points import AddressPoint  # noqa: E402
from door_number_detector.core.geometry import LocalFrame, distance  # noqa: E402
from door_number_detector.core.street_eval import (  # noqa: E402
    K_VALUES,
    evaluate_case,
    summarize_group,
)

CAMERA_NOISE_M = (0.0, 1.0, 2.0, 3.0, 4.0, 6.0)
TARGET_OFFSETS_M = ((0.0, 0.0), (2.0, 2.0), (4.0, 3.0), (8.0, 6.0))  # (along, across)
MODES = ("doors", "plates")
BOX_NOISE_DEGREES = 0.5
# Targets this far from the ends of a synthetic street have neighbours on both sides.
TARGET_REACH_M = 30.0


class _Points:
    """A synthetic street's INE points behind the lookup `core.street_eval` uses."""

    def __init__(self, layout: Street):
        self.points = layout.ine_points()

    def near(self, latitude: float, longitude: float, radius_m: float) -> list[AddressPoint]:
        frame = LocalFrame(latitude, longitude)
        found = [
            AddressPoint(numbers, distance((0.0, 0.0), frame.to_xy(*point)), *point, "", "")
            for *point, numbers in self.points
        ]
        return sorted(
            (item for item in found if item.distance_m <= radius_m),
            key=lambda item: item.distance_m,
        )


class _Records:
    """The other numbered doors of a synthetic street as its database records."""

    def __init__(self, layout: Street, index: int):
        self.records = layout.records(exclude=index)

    def around(self, latitude, longitude, labels):
        return self.records, {"target_not_found": 0, "same_door_excluded": 0}


def simulate(
    *,
    camera_noise_m: float,
    target_offset_m: tuple[float, float],
    mode: str,
    streets: int,
    targets: int,
    database_records: bool = True,
    record_error_m: tuple[tuple[float, float], tuple[float, float]] | None = None,
) -> dict[str, object]:
    """`core.street_eval`'s summary over `targets` doors of each of `streets` streets."""
    reports = []
    for seed in range(1, streets + 1):
        layout = street(
            seed=seed,
            box_degrees=BOX_NOISE_DEGREES,
            camera_m=camera_noise_m,
            target_along_m=target_offset_m[0],
            target_across_m=target_offset_m[1],
            record_error_m=record_error_m,
        )
        inner = [i for i, door in enumerate(layout.doors) if abs(door.along) < TARGET_REACH_M]
        layout.random.shuffle(inner)
        for index in inner[:targets]:
            reports.append(
                evaluate_case(
                    layout.case(index, doors=mode == "doors"),
                    points=_Points(layout),
                    registry=_Records(layout, index) if database_records else None,
                )
            )
    return summarize_group(reports)


def _row(summary: dict) -> str:
    cells = []
    for point in summary["curve"]:
        share = point["wrong_share"]
        cells.append(
            f"{point['correct']:4d} /{point['wrong']:3d} "
            f"({'  -' if share is None else f'{100 * share:3.0f}'}%)"
        )
    return " | ".join(cells)


def _offset(text: str) -> tuple[float, float]:
    along, _, across = text.partition(":")
    return float(along), float(across)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--streets", type=int, default=20)
    parser.add_argument("--targets", type=int, default=8, help="doors answered per street")
    parser.add_argument("--camera-noise", type=float, nargs="+", default=list(CAMERA_NOISE_M))
    parser.add_argument(
        "--target-offset",
        type=_offset,
        nargs="+",
        default=list(TARGET_OFFSETS_M),
        help="ALONG:ACROSS metres",
    )
    parser.add_argument("--mode", choices=MODES, nargs="+", default=list(MODES))
    parser.add_argument(
        "--no-records", action="store_true", help="without the street's numbered records"
    )
    parser.add_argument(
        "--record-error",
        type=float,
        nargs=4,
        metavar=("ALONG_P50", "ALONG_P90", "ACROSS_P50", "ACROSS_P90"),
        help="records off their doors with these sizes, as measured, instead of --target-offset",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.streets <= 500 or not 1 <= args.targets <= 30:
        parser.error("--streets must be 1 to 500 and --targets 1 to 30")
    measured = None
    if args.record_error is not None:
        along, along_high, across, across_high = args.record_error
        if not (0 <= along <= along_high and 0 <= across <= across_high):
            parser.error("--record-error needs 0 <= p50 <= p90 for along and across")
        measured = ((along, along_high), (across, across_high))
        args.target_offset = [(0.0, 0.0)]
    print("correct / wrong (wrong share of answered) at each margin factor k")
    heading = " | ".join(f"{f'k = {k:g}':^16}" for k in K_VALUES)
    print(f"{'mode':6} {'camera':>6} {'target':>8} {'scored':>6} | {heading}")
    for mode in args.mode:
        for noise in args.camera_noise:
            for offset in args.target_offset:
                summary = simulate(
                    camera_noise_m=noise,
                    target_offset_m=offset,
                    mode=mode,
                    streets=args.streets,
                    targets=args.targets,
                    database_records=not args.no_records,
                    record_error_m=measured,
                )
                target = "measured" if measured else f"{offset[0]:g}/{offset[1]:g}m"
                print(
                    f"{mode:6} {f'{noise:g}m':>6} {target:>8} "
                    f"{summary['scored']:6d} | {_row(summary)}",
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
