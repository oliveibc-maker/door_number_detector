"""Read a street capture on another machine without moving its coordinates.

For when the machine that captures (and holds the coordinates) cannot reach the reader:

1. `pack` (capture machine): puts the captured images in a zip, each named by its own
   SHA-256. No manifest, labels, coordinates, panorama ids, dates or grouping by address.
2. `read` (reader machine): reads every image with the AI gateway into a readings file.
   Resumable; one line per image. The file holds the numbers read: keep it local.
3. `merge` (capture machine): writes a copy of the manifest with those readings, next to
   the original, for `core.street_eval`. `--allow-unread N` accepts up to N images the
   gateway keeps refusing and stores them as read with nothing found, which can only
   lower a score.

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

from PIL import Image

from door_number_detector.core.capture import (
    _atomic_write_manifest,
    _ocr_records,
    _outside_repository,
)
from door_number_detector.core.config import Config
from door_number_detector.core.ocr import DoorNumberOCR, OCRReading, OCRSettings
from door_number_detector.core.ocr_backends import build_reader
from door_number_detector.core.replay import _readings

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_IMAGE_SIDE = 2048
MAX_IMAGES = 50_000
# Consecutive failures that mean the gateway is down, not that one image is odd.
MAX_CONSECUTIVE_ERRORS = 10
_IMAGE_NAME = re.compile(r"([0-9a-f]{64})\.(?:png|jpg|jpeg)")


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


def pack(manifest_path: Path, target: Path) -> dict[str, object]:
    manifest = _load_manifest(manifest_path)
    images: dict[str, Path] = {}
    frames = 0
    for _, path in _frame_images(manifest, manifest_path.parent):
        frames += 1
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        images.setdefault(f"{digest}{path.suffix.lower()}", path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_STORED) as archive:
        # Sorted by hash, so the order says nothing about which images belong together;
        # a fixed date, so neither do the file times.
        for name in sorted(images):
            archive.writestr(zipfile.ZipInfo(name), images[name].read_bytes())
    temporary.replace(target)
    return {"frames": frames, "images": len(images), "bytes": target.stat().st_size}


def _load_readings(path: Path) -> tuple[dict[str, object], dict[str, list[dict]]]:
    """(settings, readings by image hash); a last line cut short is ignored."""
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        settings = json.loads(lines[0])["settings"]
    except (IndexError, KeyError, TypeError, ValueError):
        raise ValueError("not a readings file") from None
    readings: dict[str, list[dict]] = {}
    for number, line in enumerate(lines[1:], start=2):
        try:
            record = json.loads(line)
            _readings(record["ocr"])
            readings[record["sha256"]] = record["ocr"]
        except (KeyError, TypeError, ValueError):
            if number != len(lines):
                raise ValueError("the readings file is damaged") from None
    return settings, readings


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
    done: dict[str, list[dict]] = {}
    if output.exists():
        found, done = _load_readings(output)
        if found != settings:
            raise ValueError("the readings file was made with other settings; use another name")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Rewritten whole, so a line cut short by the earlier run cannot corrupt the next.
    temporary = output.with_name(output.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps({"settings": settings}) + "\n")
        for digest, records in done.items():
            handle.write(json.dumps({"sha256": digest, "ocr": records}) + "\n")
    temporary.replace(output)
    lock = threading.Lock()
    stop = threading.Event()
    errors: dict[str, int] = {}
    consecutive = read_now = 0

    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        matches = [_IMAGE_NAME.fullmatch(name) for name in names]
        if not 1 <= len(names) <= MAX_IMAGES or not all(matches):
            raise ValueError("not an archive made by pack")
        if any(info.file_size > MAX_IMAGE_BYTES for info in archive.infolist()):
            raise ValueError("an image is larger than expected")
        digests = {match.group(1): match.group(0) for match in matches if match}
        pending = [digest for digest in sorted(digests) if digest not in done]

        def read_one(digest: str) -> None:
            nonlocal consecutive, read_now
            if stop.is_set():
                return
            with lock:
                content = archive.read(digests[digest])
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("an image does not match its name; pack again")
            image = _open_image(content)
            try:
                records = _records(ocr.extract_observations(image))
            except Exception as exc:
                name = type(exc).__name__
                # Only the gateway's own messages are known to hold no address or key.
                name += f": {exc}" if name == "GatewayError" else ""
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
                    handle.write(json.dumps({"sha256": digest, "ocr": records}) + "\n")
                if read_now % 100 == 0:
                    print(f"  {len(done) + read_now}/{len(digests)} images", flush=True)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(read_one, digest) for digest in pending]
            try:
                for future in futures:
                    future.result()
            except BaseException:
                stop.set()
                raise
    result: dict[str, object] = {
        "images": len(digests),
        "already_read": len(digests) - len(pending),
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


def merge(
    manifest_path: Path, readings_path: Path, output: Path, *, allow_unread: int = 0
) -> dict[str, object]:
    if output.resolve().parent != manifest_path.resolve().parent:
        raise ValueError("the merged manifest must be next to the original")
    if output.resolve() == manifest_path.resolve():
        raise ValueError("the merged manifest must not replace the original")
    manifest = _load_manifest(manifest_path)
    settings, readings = _load_readings(readings_path)
    frames = missing = with_lines = 0
    for frame, path in _frame_images(manifest, manifest_path.parent):
        frames += 1
        records = readings.get(hashlib.sha256(path.read_bytes()).hexdigest())
        if records is None:
            missing += 1
            frame["ocr"] = []
            continue
        frame["ocr"] = records
        with_lines += bool(records)
    if not frames:
        raise ValueError("the capture has no images")
    if missing > allow_unread:
        raise ValueError(f"{missing} of {frames} images have no reading; run read again")
    _atomic_write_manifest(output, manifest["cases"])
    return {
        "frames": frames,
        "frames_with_readings": with_lines,
        "unread_counted_as_empty": missing,
        "settings": settings,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    packer = commands.add_parser("pack")
    packer.add_argument("manifest", type=Path)
    packer.add_argument("--output", type=Path, required=True)
    reading = commands.add_parser("read")
    reading.add_argument("archive", type=Path)
    reading.add_argument("--output", type=Path, required=True)
    reading.add_argument("--model", help="gateway model name; default AI_GATEWAY_MODEL")
    reading.add_argument("--upscale", type=int, default=1)
    reading.add_argument("--workers", type=int, default=6)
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
            result = pack(args.manifest, output)
        elif args.command == "merge":
            if not 0 <= args.allow_unread <= 100:
                raise ValueError("--allow-unread must be between 0 and 100")
            result = merge(args.manifest, args.readings, output, allow_unread=args.allow_unread)
        else:
            if not 1 <= args.workers <= 16:
                raise ValueError("--workers must be between 1 and 16")
            reader = build_reader("gateway", None, model=args.model, config=Config())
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
