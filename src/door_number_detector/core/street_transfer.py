"""Read a street capture on another machine without moving its coordinates.

For when the machine that captures (and holds the coordinates) cannot reach the reader:

1. `pack` (capture machine): puts the captured images in a zip, each named by its own
   SHA-256, door tiles marked as such. No manifest, labels, coordinates, panorama ids,
   dates or grouping by address. `--task doors` or `--task number` packs one kind.
2. `read` (reader machine): reads every image with the AI gateway into a readings file,
   numbers on number tiles and the door inventory on door tiles. Before any door tile it
   reads a drawn door, to check that the boxes come back in the expected order.
   Resumable; one line per image. The file holds the numbers read: keep it local.
3. `merge` (capture machine): writes a copy of the manifest with those readings, next to
   the original, for `core.street_eval`; frames of a kind that was not packed keep what
   they hold. `--allow-unread N` accepts up to N images the gateway keeps refusing and
   stores them as unread with nothing found, which can only lower a score.

Every command prints counts only.
"""

import argparse
import hashlib
import json
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from door_number_detector.core.capture import (
    _atomic_write_manifest,
    _ocr_records,
    _outside_repository,
)
from door_number_detector.core.config import Config
from door_number_detector.core.guided import _normalized_box
from door_number_detector.core.ocr import DoorNumberOCR, OCRReading, OCRSettings
from door_number_detector.core.ocr_backends import build_reader
from door_number_detector.core.replay import DOOR_TASK, NUMBER_TASK, _readings
from door_number_detector.core.vlm_reader import (
    DOOR_KINDS,
    VISIBILITY,
    GatewayError,
    bgr_array,
)

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_IMAGE_SIDE = 2048
MAX_IMAGES = 50_000
# Consecutive failures that mean the gateway is down, not that one image is odd.
MAX_CONSECUTIVE_ERRORS = 10
TASKS = (NUMBER_TASK, DOOR_TASK)
# Where a frame keeps the readings of each kind of tile.
_FIELDS = {NUMBER_TASK: "ocr", DOOR_TASK: "doors"}
_IMAGE_NAME = re.compile(r"([0-9a-f]{64})(\.doors)?\.(?:png|jpg|jpeg)")
# The drawn door of the probe, as (left, top, right, bottom) on a 0-1 scale.
PROBE_DOOR = (0.20, 0.35, 0.40, 0.85)
PROBE_MIN_OVERLAP = 0.5


def _load_manifest(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("version") != 1 or not isinstance(manifest.get("cases"), list):
        raise ValueError("expected a version 1 manifest")
    return manifest


def _frame_images(manifest: dict, base_dir: Path):
    """(frame, image path) for every stored image; paths stay inside the capture."""
    base = base_dir.resolve()
    for case in manifest["cases"]:
        for frame in case["frames"]:
            if "image" not in frame:
                continue
            path = (base / frame["image"]).resolve()
            if not path.is_relative_to(base) or path.stat().st_size > MAX_IMAGE_BYTES:
                raise ValueError("an image is outside the capture folder or too large")
            yield frame, path


def _task(frame) -> str:
    return DOOR_TASK if frame.get("task") == DOOR_TASK else NUMBER_TASK


def pack(manifest_path: Path, target: Path, *, tasks=TASKS) -> dict[str, object]:
    manifest = _load_manifest(manifest_path)
    images: dict[str, Path] = {}
    frames = 0
    for frame, path in _frame_images(manifest, manifest_path.parent):
        task = _task(frame)
        if task not in tasks:
            continue
        frames += 1
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        mark = ".doors" if task == DOOR_TASK else ""
        images.setdefault(f"{digest}{mark}{path.suffix.lower()}", path)
    if not images:
        raise ValueError("the capture has no images of the chosen tiles")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_STORED) as archive:
        # Sorted by hash, so the order says nothing about which images belong together;
        # a fixed date, so neither do the file times.
        for name in sorted(images):
            archive.writestr(zipfile.ZipInfo(name), images[name].read_bytes())
    temporary.replace(target)
    return {
        "frames": frames,
        "images": len(images),
        "door_images": sum(".doors." in name for name in images),
        "bytes": target.stat().st_size,
    }


def _archive_images(archive: zipfile.ZipFile) -> dict[tuple[str, str], str]:
    """The file name of each (kind of tile, image hash) in an archive made by pack."""
    names = archive.namelist()
    matches = [_IMAGE_NAME.fullmatch(name) for name in names]
    if not 1 <= len(names) <= MAX_IMAGES or not all(matches):
        raise ValueError("not an archive made by pack")
    if any(info.file_size > MAX_IMAGE_BYTES for info in archive.infolist()):
        raise ValueError("an image is larger than expected")
    return {
        (DOOR_TASK if match.group(2) else NUMBER_TASK, match.group(1)): match.group(0)
        for match in matches
        if match
    }


def _check_doors(records: object) -> None:
    if not isinstance(records, list):
        raise ValueError("invalid door records")
    for record in records:
        _normalized_box(record["box"])
        if (
            record["kind"] not in DOOR_KINDS
            or record["number_visible"] not in VISIBILITY
            or not isinstance(record["number_text"], str)
        ):
            raise ValueError("invalid door record")


def _load_readings(path: Path) -> tuple[dict, dict[tuple[str, str], list[dict]]]:
    """(settings, readings by (kind of tile, image hash)); a last line cut short is
    ignored. Files from before door tiles hold number readings only."""
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        settings = {"tasks": [NUMBER_TASK], **json.loads(lines[0])["settings"]}
    except (IndexError, KeyError, TypeError, ValueError):
        raise ValueError("not a readings file") from None
    readings: dict[tuple[str, str], list[dict]] = {}
    for number, line in enumerate(lines[1:], start=2):
        try:
            record = json.loads(line)
            task = DOOR_TASK if "doors" in record else NUMBER_TASK
            found = record[_FIELDS[task]]
            if task == DOOR_TASK:
                _check_doors(found)
            else:
                _readings(found)
            readings[task, record["sha256"]] = found
        except (KeyError, TypeError, ValueError):
            if number != len(lines):
                raise ValueError("the readings file is damaged") from None
    return settings, readings


def _reading_line(key: tuple[str, str], records: list[dict]) -> str:
    return json.dumps({"sha256": key[1], _FIELDS[key[0]]: records}) + "\n"


def _open_image(content: bytes) -> Image.Image:
    with Image.open(BytesIO(content)) as source:
        if max(source.size) > MAX_IMAGE_SIDE:
            raise ValueError("an image is larger than expected")
        return source.convert("RGB")


def _records(readings: list[OCRReading]) -> list[dict[str, object]]:
    """JSON records whose boxes cannot pass the image edge by a rounding error."""
    records = _ocr_records(readings)
    for record, reading in zip(records, readings, strict=True):
        x, y, width, height = reading.box
        record["box"] = [x, y, min(width, 1 - x), min(height, 1 - y)]
    return records


def read(
    archive_path: Path, output: Path, *, ocr, settings: dict[str, object], workers: int = 6
) -> dict[str, object]:
    with zipfile.ZipFile(archive_path) as archive:
        images = _archive_images(archive)
        settings = settings | {"tasks": sorted({task for task, _ in images})}
        done: dict[tuple[str, str], list[dict]] = {}
        if output.exists():
            found, done = _load_readings(output)
            if found != settings:
                raise ValueError("the readings file was made with other settings; use another name")
        output.parent.mkdir(parents=True, exist_ok=True)
        # Rewritten whole, so a line cut short by the earlier run cannot corrupt the next.
        temporary = output.with_name(output.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({"settings": settings}) + "\n")
            for key, records in done.items():
                handle.write(_reading_line(key, records))
        temporary.replace(output)
        lock = threading.Lock()
        stop = threading.Event()
        errors: dict[str, int] = {}
        consecutive = read_now = 0
        pending = [key for key in sorted(images) if key not in done]

        def read_one(key: tuple[str, str]) -> None:
            nonlocal consecutive, read_now
            if stop.is_set():
                return
            task, digest = key
            with lock:
                content = archive.read(images[key])
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("an image does not match its name; pack again")
            image = _open_image(content)
            try:
                if task == DOOR_TASK:
                    records = ocr.reader.doors(bgr_array(image))
                else:
                    records = _records(ocr.extract_observations(image))
            except Exception as exc:
                name = _error_name(exc)
                with lock:
                    errors[name] = errors.get(name, 0) + 1
                    consecutive += 1
                    if consecutive >= MAX_CONSECUTIVE_ERRORS:
                        stop.set()
                return
            with lock:
                consecutive = 0
                read_now += 1
                with output.open("a", encoding="utf-8") as handle:
                    handle.write(_reading_line(key, records))
                if read_now % 100 == 0:
                    print(f"  {len(done) + read_now}/{len(images)} images", flush=True)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(read_one, key) for key in pending]
            try:
                for future in futures:
                    future.result()
            except BaseException:
                stop.set()
                raise
    result: dict[str, object] = {
        "images": len(images),
        "door_images": sum(task == DOOR_TASK for task, _ in images),
        "already_read": len(images) - len(pending),
        "read_now": read_now,
        "missing": len(pending) - read_now,
        "stopped_early": stop.is_set(),
        "errors": errors,
        "settings": settings,
    }
    usage = getattr(getattr(ocr, "reader", None), "usage", None)
    if usage is not None:
        result |= usage.as_dict()
    return result


def _error_name(exc: BaseException) -> str:
    """Only the gateway's own messages are known to hold no address or key."""
    name = type(exc).__name__
    return f"{name}: {exc}" if isinstance(exc, GatewayError) else name


def probe_door_image(size: int = 640) -> Image.Image:
    """A drawn house front with one door, away from the diagonal so that swapped box
    coordinates show, and a window that must not be listed."""
    image = Image.new("RGB", (size, size), (206, 196, 178))
    draw = ImageDraw.Draw(image)

    def box(left, top, right, bottom):
        return [round(value * size) for value in (left, top, right, bottom)]

    left, top, right, bottom = PROBE_DOOR
    draw.rectangle(box(0.0, bottom, 1.0, 1.0), fill=(118, 114, 108))
    draw.rectangle(box(*PROBE_DOOR), fill=(232, 228, 220), outline=(60, 50, 40), width=3)
    draw.rectangle(box(left + 0.015, top + 0.015, right - 0.015, bottom), fill=(104, 62, 36))
    for panel in (top + 0.06, top + 0.27):
        draw.rectangle(
            box(left + 0.045, panel, right - 0.045, panel + 0.15), outline=(60, 36, 20), width=3
        )
    draw.ellipse(box(right - 0.055, 0.62, right - 0.03, 0.645), fill=(214, 176, 60))
    draw.rectangle(box(0.62, 0.40, 0.84, 0.60), fill=(96, 128, 156), outline="white", width=6)
    draw.line(box(0.73, 0.40, 0.73, 0.60), fill="white", width=4)
    return image


def _overlap(first, second) -> float:
    """Intersection over union of two (left, top, right, bottom) boxes."""
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    shared = max(0.0, width) * max(0.0, height)
    total = sum((box[2] - box[0]) * (box[3] - box[1]) for box in (first, second)) - shared
    return shared / total if total > 0 else 0.0


def probe_doors(reader) -> dict[str, object]:
    """Whether the reader lists the drawn door where it is."""
    doors = reader.doors(bgr_array(probe_door_image()))
    best = 0.0
    for record in doors:
        x, y, width, height = record["box"]
        best = max(best, _overlap((x, y, x + width, y + height), PROBE_DOOR))
    return {
        "doors_listed": len(doors),
        "drawn_door_overlap": round(best, 2),
        "drawn_door_ok": best >= PROBE_MIN_OVERLAP,
    }


def merge(
    manifest_path: Path, readings_path: Path, output: Path, *, allow_unread: int = 0
) -> dict[str, object]:
    if output.resolve().parent != manifest_path.resolve().parent:
        raise ValueError("the merged manifest must be next to the original")
    if output.resolve() == manifest_path.resolve():
        raise ValueError("the merged manifest must not replace the original")
    manifest = _load_manifest(manifest_path)
    settings, readings = _load_readings(readings_path)
    frames = missing = with_lines = left = 0
    for frame, path in _frame_images(manifest, manifest_path.parent):
        task = _task(frame)
        if task not in settings["tasks"]:
            left += 1
            continue
        frames += 1
        records = readings.get((task, hashlib.sha256(path.read_bytes()).hexdigest()))
        if records is None:
            missing += 1
            frame[_FIELDS[task]] = []
            frame["unread"] = True
            continue
        frame.pop("unread", None)
        frame[_FIELDS[task]] = records
        with_lines += bool(records)
    if not frames:
        raise ValueError("the capture has no images of the tiles that were read")
    if missing > allow_unread:
        raise ValueError(f"{missing} of {frames} images have no reading; run read again")
    _atomic_write_manifest(output, manifest["cases"])
    return {
        "frames": frames,
        "frames_with_readings": with_lines,
        "unread_counted_as_empty": missing,
        "frames_left_as_they_were": left,
        "settings": settings,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    packer = commands.add_parser("pack")
    packer.add_argument("manifest", type=Path)
    packer.add_argument("--output", type=Path, required=True)
    packer.add_argument("--task", choices=("all", *TASKS), default="all")
    reading = commands.add_parser("read")
    reading.add_argument("archive", type=Path)
    reading.add_argument("--output", type=Path, required=True)
    reading.add_argument("--model", help="gateway model name; default AI_GATEWAY_MODEL")
    reading.add_argument("--upscale", type=int, default=1)
    reading.add_argument("--workers", type=int, default=6)
    reading.add_argument(
        "--skip-door-probe", action="store_true", help="read door tiles without the drawn door"
    )
    merger = commands.add_parser("merge")
    merger.add_argument("manifest", type=Path)
    merger.add_argument("readings", type=Path)
    merger.add_argument("--output", type=Path, required=True)
    merger.add_argument(
        "--allow-unread",
        type=int,
        default=0,
        help="images without a reading to accept as read with nothing found",
    )
    args = parser.parse_args(argv)
    try:
        output = _outside_repository(args.output)
        if args.command == "pack":
            tasks = TASKS if args.task == "all" else (args.task,)
            result = pack(args.manifest, output, tasks=tasks)
        elif args.command == "merge":
            if not 0 <= args.allow_unread <= 100:
                raise ValueError("--allow-unread must be between 0 and 100")
            result = merge(args.manifest, args.readings, output, allow_unread=args.allow_unread)
        else:
            if not 1 <= args.workers <= 16:
                raise ValueError("--workers must be between 1 and 16")
            reader = build_reader("gateway", None, model=args.model, config=Config())
            with zipfile.ZipFile(args.archive) as archive:
                doors = any(task == DOOR_TASK for task, _ in _archive_images(archive))
            if doors and not args.skip_door_probe:
                try:
                    probe = probe_doors(reader)
                except GatewayError as exc:
                    probe = {"drawn_door_ok": False, "error": _error_name(exc)}
                print(json.dumps({"door_probe": probe}), flush=True)
                if not probe["drawn_door_ok"]:
                    return 4
            result = read(
                args.archive,
                output,
                ocr=DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=args.upscale)),
                settings={
                    "reader": "gateway",
                    "model": reader.model,
                    "reasoning_effort": reader.reasoning_effort,
                    "upscale": args.upscale,
                },
                workers=args.workers,
            )
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
    print(json.dumps(result, indent=2))
    return 3 if result.get("missing") else 0


if __name__ == "__main__":
    raise SystemExit(main())
