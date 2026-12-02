"""Run Stage 1 of docs/agents/street-reading-plan.md through the company AI gateway.

1. Checks that .env has AI_GATEWAY_BASE_URL and AI_GATEWAY_API_KEY.
2. Reads a drawn door plate (no real data): this checks the route, the certificate, the
   key, the model name and the answer format, and whether the boxes are in the order the
   reader expects.
3. Reads one stored image as a smoke test.
4. Runs core.ocr_eval with the gateway reader on the dev capture (510 images). Each
   capture has a progress file, so a rerun does not read finished addresses again.

Everything is written to RESULTS as counts, timings and error names only: no numbers,
labels, coordinates, gateway address or key. On 402:
    scripts\\windows\\street_stage1_gateway.bat
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# The repository's own code must win over any installed copy, here and in core.ocr_eval.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))
    os.environ["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(SRC), os.environ.get("PYTHONPATH", "")])
    )

CAPTURES = ("dev-capture", "grid-capture", "aimed-capture")
PROBE_TEXT = "127"
PROBE_BOX = (0.60, 0.20, 0.80, 0.32)  # left, top, right, bottom; far from the diagonal


def error_name(exc: BaseException) -> str:
    """GatewayError messages are already safe; any other message could carry a path."""
    name = type(exc).__name__
    return f"{name}: {exc}" if name == "GatewayError" else name


def probe_image(size: int = 640):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (size, size), (150, 140, 130))
    draw = ImageDraw.Draw(image)
    box = [round(value * size) for value in PROBE_BOX]
    draw.rectangle(box, fill="white", outline="black", width=3)
    center = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    font = ImageFont.load_default(size=56)
    draw.text(center, PROBE_TEXT, fill=(20, 40, 120), font=font, anchor="mm")
    return image


def read_once(reader, image):
    """Readings of one image and its counts; GatewayError and others propagate."""
    from door_number_detector.core.ocr import DoorNumberOCR, OCRSettings

    ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))
    before = reader.usage.as_dict()
    started = time.perf_counter()
    readings = ocr.extract_observations(image.convert("RGB"))
    counts = {"seconds": round(time.perf_counter() - started, 1)}
    counts |= {key: value - before[key] for key, value in reader.usage.as_dict().items()}
    return readings, counts


def probe(reader):
    readings, counts = read_once(reader, probe_image())
    match = next((item for item in readings if PROBE_TEXT in item.number_candidates), None)
    counts["drawn_plate_read"] = match is not None
    if match is not None:
        left, top, width, height = match.box
        wanted = ((PROBE_BOX[0] + PROBE_BOX[2]) / 2, (PROBE_BOX[1] + PROBE_BOX[3]) / 2)
        found = (left + width / 2, top + height / 2)
        offset = max(abs(a - b) for a, b in zip(found, wanted, strict=True))
        counts["drawn_plate_box_offset"] = round(offset, 3)
        counts["drawn_plate_box_ok"] = offset <= 0.05
    return counts


def stored_images(manifest_path: Path) -> list[Path]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return [
        manifest_path.parent / frame["image"]
        for case in manifest.get("cases", [])
        for frame in case.get("frames", [])
        if "image" in frame
    ]


def explain(error: str) -> str:
    if not error.startswith("GatewayError"):
        return "Unexpected error, not from the gateway. Paste the error name."
    if "SSLError" in error:
        return (
            "The gateway's certificate was not accepted. Export the company's root "
            "certificate as a Base-64 .cer file and set AI_GATEWAY_CA_FILE to it."
        )
    if "budget_exceeded" in error:
        return "The key's budget is used up; the gateway's team can raise it."
    if "model_access_denied" in error:
        return "The key's team may not use this model; the gateway's team can open it."
    if "HTTP 401" in error or "HTTP 403" in error:
        return "The gateway refused the key, or the key may not use this model."
    if "HTTP 404" in error or "model" in error.lower():
        return "Check AI_GATEWAY_BASE_URL and the exact model name the gateway uses."
    if "reasoning_effort" in error:
        return "Run again with --reasoning-effort omit."
    if "HTTP 400" in error:
        return (
            "The gateway rejected the request. Check the model name, then try "
            "--reasoning-effort omit."
        )
    if "HTTP 429" in error or "RetryError" in error:
        return "Rate limit or budget of the key reached."
    if "HTTP 5" in error:
        return "The gateway answered with a server error. Try again, or ask its administrators."
    if "HTTP 3" in error:
        return "The address redirects. Set AI_GATEWAY_BASE_URL to the final https address."
    return "No answer from the gateway. Is this machine on the VPN, with a route to it?"


def run_eval(arguments):
    completed = subprocess.run(
        [sys.executable, "-m", *arguments], capture_output=True, text=True, env=os.environ.copy()
    )
    if completed.returncode == 0:
        try:
            return True, json.loads(completed.stdout)
        except ValueError:
            pass
    # Only the gateway's own safe errors are kept whole; others are cut to their name.
    last = (completed.stderr.strip().splitlines() or [""])[-1]
    match = re.search(r"GatewayError: [^\n]{1,120}", last)
    error = match.group(0) if match else re.split(r"[:\s]", last, maxsplit=1)[0][:80]
    return False, {"exit_code": completed.returncode, "error": error}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(r"C:\dnd\data\eval"))
    parser.add_argument(
        "--results", type=Path, default=Path(r"C:\dnd\eval\street-stage1-gateway.json")
    )
    parser.add_argument("--model", help="gateway model name; default AI_GATEWAY_MODEL")
    parser.add_argument("--reasoning-effort", help="omit, none, low, medium or high")
    parser.add_argument("--captures", nargs="+", choices=CAPTURES, default=["dev-capture"])
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--fresh", action="store_true", help="discard the progress files")
    parser.add_argument("--probe-only", action="store_true", help="stop after the drawn plate")
    args = parser.parse_args(argv)
    if args.reasoning_effort:
        os.environ["AI_GATEWAY_REASONING_EFFORT"] = args.reasoning_effort

    from PIL import Image

    from door_number_detector.core.config import Config
    from door_number_detector.core.ocr_backends import build_reader

    config = Config()  # loads .env from the current directory
    results: dict[str, object] = {
        "settings": {
            "base_url_set": bool(config.ai_gateway_base_url),
            "key_set": bool(config.ai_gateway_api_key),
            "ca_file_set": bool(config.ai_gateway_ca_file),
            "reasoning_effort": config.ai_gateway_reasoning_effort,
            "workers": args.workers,
        }
    }

    def save():
        args.results.parent.mkdir(parents=True, exist_ok=True)
        args.results.write_text(json.dumps(results, indent=2), encoding="utf-8")

    if config.ai_gateway_ca_file and not Path(config.ai_gateway_ca_file).is_file():
        print("AI_GATEWAY_CA_FILE points at a file that does not exist.")
        save()
        return 2
    try:
        reader = build_reader("gateway", None, model=args.model, config=config)
    except ValueError as exc:
        print(f"Settings: {exc}")
        save()
        return 2

    print("Reading a drawn plate through the gateway...", flush=True)
    try:
        results["probe"] = probe(reader)
    except Exception as exc:
        results["probe"] = {"error": error_name(exc)}
        save()
        print(json.dumps(results["probe"], indent=2))
        print(explain(error_name(exc)))
        return 3
    save()
    print(json.dumps(results["probe"], indent=2))
    if not results["probe"]["drawn_plate_read"]:
        print("The model answered but did not read the drawn plate. Not continuing.")
        return 3
    if not results["probe"]["drawn_plate_box_ok"]:
        print("Warning: boxes are off. Stage 1 counts are still valid; Stage 2 needs a fix.")
    if args.probe_only:
        return 0

    manifests = {
        name: args.data_dir / name / "manifest.json"
        for name in CAPTURES
        if name in args.captures and (args.data_dir / name / "manifest.json").is_file()
    }
    images = {name: stored_images(path) for name, path in manifests.items()}
    first = next((paths[0] for paths in images.values() if paths), None)
    if first is None:
        print(f"No captures with stored images under {args.data_dir}")
        save()
        return 2
    print("Smoke test on one stored image...", flush=True)
    try:
        with Image.open(first) as source:
            readings, counts = read_once(reader, source)
    except Exception as exc:
        results["smoke"] = {"error": error_name(exc)}
        save()
        print(explain(error_name(exc)))
        return 3
    results["smoke"] = counts | {"lines_read": len(readings)}
    save()
    print(json.dumps(results["smoke"], indent=2))

    for name, manifest in manifests.items():
        checkpoint = args.results.with_name(
            f"street-stage1-gateway-{name}-{re.sub(r'[^A-Za-z0-9.-]', '_', reader.model)}"
            f"-{reader.reasoning_effort}.jsonl"
        )
        if args.fresh:
            checkpoint.unlink(missing_ok=True)
        print(f"\n== {name}: {len(images[name])} images", flush=True)
        started = time.perf_counter()
        ok, value = run_eval(
            [
                "door_number_detector.core.ocr_eval",
                str(manifest),
                "--allow-image-files",
                "--summary-only",
                "--reader",
                "gateway",
                "--model",
                reader.model,
                "--upscale",
                "1",
                "--max-regions-per-view",
                "0",
                "--workers",
                str(args.workers),
                "--checkpoint",
                str(checkpoint),
            ]
        )
        value["elapsed_seconds"] = round(time.perf_counter() - started)
        results[f"ocr_eval_{name.replace('-', '_')}"] = value
        save()
        print(json.dumps(value, indent=2), flush=True)
        if not ok:
            print(explain(str(value["error"])))
            print("Run the same command again to continue from where it was.")
            return 3
        summary = value["summary"]
        print(f"  {name}: label read in {summary.get('label_read')} of {summary.get('scored')}")
    print(f"\nDone. Paste the contents of {args.results}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
