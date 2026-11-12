#!/usr/bin/env python3
"""Probe whether the local VLM selects visually confirmed OCR evidence.

Uses the production LocalHTTPPlanner and its constrained action schema with a
synthetic image. Makes no Street View or database calls.

Run from the repository root with:
    uv run --locked --no-sync python scripts/diagnose_guided_candidate.py
"""

import argparse
import sys

from PIL import Image, ImageDraw

sys.path.insert(0, "src")

from door_number_detector.core.candidate_selection import Candidate  # noqa: E402
from door_number_detector.core.guided import (  # noqa: E402
    GuidedView,
    LocalHTTPPlanner,
    OCRObservation,
    parse_action,
)


def synthetic_facade() -> Image.Image:
    image = Image.new("RGB", (640, 640), (205, 198, 185))
    draw = ImageDraw.Draw(image)
    draw.rectangle((205, 180, 435, 620), fill=(165, 155, 140))
    draw.rectangle((250, 270, 390, 590), fill=(80, 55, 42))
    draw.rectangle((245, 285, 395, 400), fill=(245, 240, 220))

    segments = {
        "top": ((0, 0), (42, 0)),
        "upper_left": ((0, 0), (0, 30)),
        "upper_right": ((42, 0), (42, 30)),
        "middle": ((0, 30), (42, 30)),
        "lower_left": ((0, 30), (0, 60)),
        "lower_right": ((42, 30), (42, 60)),
        "bottom": ((0, 60), (42, 60)),
    }
    for digit_x, active in (
        (270, ("top", "upper_left", "middle", "lower_left", "lower_right", "bottom")),
        (328, ("top", "upper_right", "middle", "lower_left", "bottom")),
    ):
        for name in active:
            start, end = segments[name]
            draw.line(
                (digit_x + start[0], 305 + start[1], digit_x + end[0], 305 + end[1]),
                fill=(20, 20, 20),
                width=9,
            )
    return image


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080/v1/chat/completions")
    parser.add_argument("--model", default="qwen2.5-vl-3b")
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args()

    observation_id = "synthetic-ocr-62"
    observation = OCRObservation(
        observation_id,
        Candidate("62", 99),
        text="62",
        confidence=0.99,
        box=(0.38, 0.44, 0.24, 0.18),
    )
    planner = LocalHTTPPlanner(args.url, args.model, timeout=args.timeout)
    try:
        raw_action = planner.plan(
            image=synthetic_facade(),
            view=GuidedView(heading=0, pitch=0, fov=60),
            observations=(observation,),
            history=(),
        )
        action = parse_action(
            raw_action,
            allowed_location_ids=set(),
            allowed_panorama_ids=set(),
            allowed_observation_ids={observation_id},
            allowed_candidate_observation_ids={observation_id},
        )
    except Exception as exc:
        print(f"FAIL: local planner/schema check failed: {exc}")
        return 1
    finally:
        planner.close()

    if action.kind == "candidate" and observation_id in action.observation_ids:
        print("PASS: planner selected the visually supported OCR candidate.")
        return 0

    print(
        "FAIL: planner returned a valid action but did not select the visible "
        f"synthetic number (action type: {action.kind}). No Street View was used."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
