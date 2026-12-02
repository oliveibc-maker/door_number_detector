"""Offline OCR coverage on captured Street View frames; makes no network calls.

Reruns OCR with chosen settings on every stored frame and on crops of the regions
that OCR proposes, then reports counts only: never numbers, OCR text, labels or
coordinates. `--reader` swaps the production PaddleOCR 2.7 reader for PP-OCRv5 or
Florence-2 loaded from `--model-dir`, or for a vision-language model (`gemini`,
`localvlm`; see `core.ocr_backends` and `core.vlm_reader`). The vision-language
readers make network calls to the model only, never to Street View; use them with
`--upscale 1 --max-regions-per-view 0` so the model reads each tile once at its
native size. `--checkpoint` keeps a count-only progress file, so a long run with a
slow local model can be restarted without reading finished cases again.
"""

import argparse
import hashlib
import json
import math
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from door_number_detector.core.config import Config
from door_number_detector.core.controlled import crop_pixel_box
from door_number_detector.core.guided import GuidedSearch
from door_number_detector.core.ocr import DoorNumberOCR, OCRSettings
from door_number_detector.core.ocr_backends import READERS, VLM_READERS, build_reader
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.regions import propose_regions
from door_number_detector.core.replay import _LABELLED_CATEGORIES, ReplayScene

_DEFAULT_SETTINGS = OCRSettings()


def _image_numbers(image, ocr, *, max_regions, crop_padding):
    """Best confidence (0-100) per number read in one frame or its region crops."""
    observations = GuidedSearch._observations_from_readings(0, ocr.extract_observations(image))
    best: dict[str, int] = {}
    for item in observations:
        if item.candidate is not None:
            best[item.candidate.number] = max(
                best.get(item.candidate.number, 0), item.candidate.confidence
            )
    regions = propose_regions(observations, limit=max_regions) if max_regions > 0 else ()
    for region in regions:
        crop = image.crop(crop_pixel_box(region, image, padding=crop_padding))
        crop_observations = GuidedSearch._observations_from_readings(
            0, ocr.extract_crop_observations(crop)
        )
        identifiers = tuple(item.identifier for item in crop_observations)
        for candidate in GuidedSearch._selected_candidates(crop_observations, identifiers):
            best[candidate.number] = max(best.get(candidate.number, 0), candidate.confidence)
    return best


def stored_image_numbers(case, *, base_dir, ocr, max_regions=3, crop_padding=0.1):
    """Best confidence per number for each stored image of a case, with OCR run again."""
    scene = ReplayScene(
        {key: value for key, value in case.items() if key != "label"},
        base_dir=base_dir,
        allow_image_files=True,
    )
    return [
        _image_numbers(image, ocr, max_regions=max_regions, crop_padding=crop_padding)
        for image in scene.images.values()
        if "image" in scene.frames[image.info["replay_frame"]]
    ]


def evaluate_case(case, *, base_dir, ocr, threshold=99, max_regions=3, crop_padding=0.1):
    category = case["category"]
    labels = parse_ocr_text(case.get("label") or "") if category in _LABELLED_CATEGORIES else []
    started = time.perf_counter()
    per_image = stored_image_numbers(
        case, base_dir=base_dir, ocr=ocr, max_regions=max_regions, crop_padding=crop_padding
    )
    seconds = time.perf_counter() - started
    report = {"id": case["id"], "scored": len(labels) == 1, "images": len(per_image)}
    report["seconds"] = seconds
    if not report["scored"]:
        return report
    label = labels[0]
    label_confidences = [numbers[label] for numbers in per_image if label in numbers]
    distractor_images: dict[str, int] = {}
    for numbers in per_image:
        for number, confidence in numbers.items():
            if number != label and confidence >= threshold:
                distractor_images[number] = distractor_images.get(number, 0) + 1
    report |= {
        "label_read": bool(label_confidences),
        "label_best_confidence": max(label_confidences, default=None),
        "label_images_at_threshold": sum(value >= threshold for value in label_confidences),
        "distractors_at_threshold": len(distractor_images),
        "distractors_at_threshold_2plus": sum(count >= 2 for count in distractor_images.values()),
    }
    return report


def summarize(reports):
    scored = [report for report in reports if report["scored"]]
    seconds = sorted(report["seconds"] for report in reports)
    return {
        "cases": len(reports),
        "scored": len(scored),
        "images": sum(report["images"] for report in reports),
        "label_read": sum(report["label_read"] for report in scored),
        "label_at_threshold": sum(report["label_images_at_threshold"] >= 1 for report in scored),
        "label_at_threshold_2plus": sum(
            report["label_images_at_threshold"] >= 2 for report in scored
        ),
        "cases_with_distractor_at_threshold": sum(
            report["distractors_at_threshold"] >= 1 for report in scored
        ),
        "cases_with_distractor_at_threshold_2plus": sum(
            report["distractors_at_threshold_2plus"] >= 1 for report in scored
        ),
        "median_seconds_per_case": statistics.median(seconds) if seconds else None,
        "p90_seconds_per_case": (
            seconds[max(0, math.ceil(0.9 * len(seconds)) - 1)] if seconds else None
        ),
    }


def _load_checkpoint(path: Path, header: dict[str, object]) -> dict[str, dict[str, object]]:
    """Reports of the cases that an earlier run with the same header finished."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    if not lines:
        return {}
    try:
        stored = json.loads(lines[0])
    except ValueError:
        stored = None
    if stored != header:
        raise ValueError(
            "the checkpoint belongs to another manifest or configuration; "
            "delete it or name another file"
        )
    reports: dict[str, dict[str, object]] = {}
    for line in lines[1:]:
        try:
            report = json.loads(line)
        except ValueError:
            continue  # a line cut short when the earlier run stopped
        if isinstance(report, dict) and isinstance(report.get("id"), str):
            reports[report["id"]] = report
    return reports


def _write_checkpoint(path: Path, header: dict[str, object], reports) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in (header, *reports):
            handle.write(json.dumps(record) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--allow-image-files", action="store_true", required=True)
    parser.add_argument("--reader", choices=READERS, default="paddle")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--model", help="model identifier for a vision-language reader")
    parser.add_argument("--model-url", help="loopback chat-completions URL for --reader localvlm")
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="cases evaluated at once; above 1 only with a vision-language reader",
    )
    parser.add_argument("--upscale", type=int, default=_DEFAULT_SETTINGS.upscale)
    parser.add_argument("--det-db-thresh", type=float, default=_DEFAULT_SETTINGS.det_db_thresh)
    parser.add_argument(
        "--det-db-box-thresh", type=float, default=_DEFAULT_SETTINGS.det_db_box_thresh
    )
    parser.add_argument(
        "--det-db-unclip-ratio", type=float, default=_DEFAULT_SETTINGS.det_db_unclip_ratio
    )
    parser.add_argument(
        "--det-limit-side-len", type=int, default=_DEFAULT_SETTINGS.det_limit_side_len
    )
    parser.add_argument("--crop-padding", type=float, default=0.1)
    parser.add_argument("--max-regions-per-view", type=int, default=3)
    parser.add_argument("--confidence-threshold", type=int, default=99)
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument(
        "--checkpoint",
        type=Path,
        help="count-only progress file; a rerun with the same manifest and settings "
        "skips the cases it lists",
    )
    args = parser.parse_args(argv)
    if not math.isfinite(args.crop_padding) or not 0 <= args.crop_padding <= 1:
        parser.error("--crop-padding must be in [0, 1]")
    if args.max_regions_per_view < 0:
        parser.error("--max-regions-per-view must be zero or positive")
    if not 1 <= args.confidence_threshold <= 100:
        parser.error("--confidence-threshold must be between 1 and 100")
    try:
        settings = OCRSettings(
            upscale=args.upscale,
            det_db_thresh=args.det_db_thresh,
            det_db_box_thresh=args.det_db_box_thresh,
            det_db_unclip_ratio=args.det_db_unclip_ratio,
            det_limit_side_len=args.det_limit_side_len,
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.reader == "paddle" and args.model_dir is not None:
        parser.error("--model-dir applies only to --reader ppocrv5 or florence2")
    if args.reader != "paddle" and settings != OCRSettings(upscale=settings.upscale):
        parser.error("--det-* settings apply only to --reader paddle")
    if args.reader not in VLM_READERS and (args.model or args.model_url):
        parser.error("--model and --model-url apply only to vision-language readers")
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16")
    if args.workers > 1 and args.reader not in VLM_READERS:
        parser.error("--workers above 1 applies only to vision-language readers")
    if args.manifest.stat().st_size > 8 * 1024 * 1024:
        parser.error("manifest exceeds 8 MiB")
    manifest_bytes = args.manifest.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    cases = manifest.get("cases")
    if manifest.get("version") != 1 or not isinstance(cases, list) or not 1 <= len(cases) <= 1000:
        parser.error("expected version 1 and 1 to 1000 cases")
    try:
        # Config loads .env, which carries the cloud readers' settings on 402.
        config = Config() if args.reader in ("gemini", "gateway") else None
        reader = build_reader(
            args.reader, args.model_dir, model=args.model, model_url=args.model_url, config=config
        )
    except ValueError as exc:
        parser.error(str(exc))
    ocr = DoorNumberOCR(reader=reader, settings=settings)
    reader_model = args.model_dir.name if args.model_dir is not None else args.model
    if args.reader in ("gemini", "gateway") and reader_model is None:
        reader_model = reader.model
    configuration = {
        "reader": args.reader,
        "reader_model": reader_model,
        "ocr": asdict(settings),
        "crop_padding": args.crop_padding,
        "max_regions_per_view": args.max_regions_per_view,
        "confidence_threshold": args.confidence_threshold,
        "workers": args.workers,
    }
    if args.reader == "gateway":
        configuration["reasoning_effort"] = reader.reasoning_effort
    finished: dict[str, dict[str, object]] = {}
    if args.checkpoint is not None:
        # Through JSON once, so it compares equal to the header read back from the file.
        header = json.loads(
            json.dumps(
                {
                    "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                    "configuration": {
                        key: value for key, value in configuration.items() if key != "workers"
                    },
                }
            )
        )
        try:
            finished = _load_checkpoint(args.checkpoint, header)
        except ValueError as exc:
            parser.error(str(exc))
        # Rewritten whole, so a line cut short by the earlier run cannot corrupt the next.
        _write_checkpoint(args.checkpoint, header, finished.values())
    checkpoint_lock = threading.Lock()

    def evaluate(case):
        if case["id"] in finished:
            return finished[case["id"]]
        report = evaluate_case(
            case,
            base_dir=args.manifest.parent,
            ocr=ocr,
            threshold=args.confidence_threshold,
            max_regions=args.max_regions_per_view,
            crop_padding=args.crop_padding,
        )
        if args.checkpoint is not None:
            with checkpoint_lock, args.checkpoint.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(report) + "\n")
        return report

    if args.workers > 1:
        # Vision-language readers wait on the network, so cases run in parallel threads;
        # PaddleOCR is not thread-safe and keeps the sequential path.
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            reports = list(pool.map(evaluate, cases))
    else:
        reports = [evaluate(case) for case in cases]
    summary = summarize(reports)
    usage = getattr(reader, "usage", None)
    if usage is not None:
        summary |= usage.as_dict()
    if args.checkpoint is not None:
        # The reader's usage counts cover only the cases read in this run.
        summary["cases_from_checkpoint"] = sum(case["id"] in finished for case in cases)
    output = {"configuration": configuration, "summary": summary}
    if not args.summary_only:
        output["cases"] = reports
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
