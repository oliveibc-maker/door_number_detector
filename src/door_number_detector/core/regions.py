"""OCR-driven region proposals for targeted Street View zooms."""

import math
import re
from collections.abc import Sequence

from door_number_detector.core.guided import OCRObservation
from door_number_detector.core.ocr import WATERMARK_STRIP_FRACTION
from door_number_detector.core.parsing import GOOGLE_WATERMARK_PATTERN

Region = tuple[float, float, float, float]


def _normalized_box(box: object) -> Region | None:
    if not isinstance(box, (tuple, list)) or len(box) != 4:
        return None
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in box):
        return None
    left, top, width, height = (float(value) for value in box)
    if not all(math.isfinite(value) for value in (left, top, width, height)):
        return None
    right = min(1.0, left + width)
    bottom = min(1.0, top + height)
    left = max(0.0, left)
    top = max(0.0, top)
    if right <= left or bottom <= top:
        return None
    if 0 <= left and 0 <= top and left + width <= 1 and top + height <= 1:
        return left, top, width, height
    return left, top, right - left, bottom - top


def _padded(box: Region) -> Region:
    left, top, width, height = box
    pad_x, pad_y = width * 0.5, height * 0.5
    padded_left = max(0.0, left - pad_x)
    padded_top = max(0.0, top - pad_y)
    padded_right = min(1.0, left + width + pad_x)
    padded_bottom = min(1.0, top + height + pad_y)
    return (
        padded_left,
        padded_top,
        padded_right - padded_left,
        padded_bottom - padded_top,
    )


def _overlaps(first: Region, second: Region) -> bool:
    first_left, first_top, first_width, first_height = _padded(first)
    second_left, second_top, second_width, second_height = _padded(second)
    epsilon = 1e-12
    return (
        first_left < second_left + second_width - epsilon
        and second_left < first_left + first_width - epsilon
        and first_top < second_top + second_height - epsilon
        and second_top < first_top + first_height - epsilon
    )


def propose_regions(
    observations: Sequence[OCRObservation], *, limit: int = 3
) -> tuple[Region, ...]:
    """Rank OCR boxes and merge nearby text into a small set of zoom regions."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("limit must be a non-negative integer")
    ranked = []
    for index, observation in enumerate(observations):
        box = _normalized_box(observation.box)
        if box is None or box[1] >= 1 - WATERMARK_STRIP_FRACTION:
            continue
        if GOOGLE_WATERMARK_PATTERN.search(observation.text.upper()):
            continue
        text = observation.text.strip()
        if observation.candidate is not None:
            score = 3
        elif any(character.isdigit() for character in text):
            score = 2
        elif 1 <= len(text) <= 4:
            score = 1
        else:
            continue
        ranked.append((score, box[2] * box[3], index, box))

    ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
    selected: list[Region] = []
    seen: set[Region] = set()
    for _, _, _, box in ranked:
        if box in seen:
            continue
        seen.add(box)
        overlap_index = next(
            (index for index, current in enumerate(selected) if _overlaps(box, current)),
            None,
        )
        if overlap_index is not None:
            current = selected[overlap_index]
            left = min(box[0], current[0])
            top = min(box[1], current[1])
            right = max(box[0] + box[2], current[0] + current[2])
            bottom = max(box[1] + box[3], current[1] + current[3])
            selected[overlap_index] = (left, top, right - left, bottom - top)
        elif len(selected) < limit:
            selected.append(box)
    return tuple(selected[:limit])