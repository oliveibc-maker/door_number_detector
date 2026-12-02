"""Pack a capture's images for the Stage 1 reader evaluation on another machine.

The archive holds the images under neutral names and a manifest with only what
core.ocr_eval needs: category, label and view angles. Coordinates, panorama ids, dates,
stored OCR and original ids are left out; each camera becomes a made-up position. It
still holds street photos and door numbers: keep it on company machines and delete it
after the run. On 402:
    scripts\\windows\\export_stage1.bat
"""

import argparse
import json
import zipfile
from pathlib import Path


def export(source: Path, target: Path) -> dict[str, int]:
    manifest = json.loads(source.read_text(encoding="utf-8"))
    base = source.parent.resolve()
    cases = []
    files: list[tuple[Path, str]] = []
    for case_number, case in enumerate(manifest["cases"], 1):
        # Different cameras must stay different, or their views would collide.
        cameras: dict[str, int] = {json.dumps(case["camera"], sort_keys=True): 0}
        frames = []
        for frame in case["frames"]:
            if "image" not in frame:
                continue
            path = (base / frame["image"]).resolve()
            if not path.is_relative_to(base):
                raise ValueError("an image is outside the capture folder")
            name = f"c{case_number:04d}-{len(frames) + 1:03d}{path.suffix.lower()}"
            files.append((path, name))
            entry = {"heading": frame["heading"], "image": name}
            # The task keeps wide door tiles from being read as number tiles.
            entry |= {key: frame[key] for key in ("pitch", "fov", "task") if key in frame}
            if "camera" in frame:
                key = json.dumps(frame["camera"], sort_keys=True)
                index = cameras.setdefault(key, len(cameras))
                entry["camera"] = {"latitude": index / 1000, "longitude": 0}
            frames.append(entry)
        if frames:
            cases.append(
                {
                    "id": f"c{case_number:04d}",
                    "category": case["category"],
                    "label": case.get("label"),
                    "camera": {"latitude": 0, "longitude": 0},
                    "heading": 0,
                    "frames": frames,
                }
            )
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps({"version": 1, "cases": cases}))
        for path, name in files:
            archive.write(path, name)
    return {"cases": len(cases), "images": len(files), "bytes": target.stat().st_size}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest", type=Path, default=Path(r"C:\dnd\data\eval\dev-capture\manifest.json")
    )
    parser.add_argument("--output", type=Path, default=Path(r"C:\dnd\eval\stage1-dev.zip"))
    args = parser.parse_args(argv)
    print(json.dumps(export(args.manifest, args.output), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
