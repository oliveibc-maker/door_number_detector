"""Run Stage 1 of docs/agents/street-reading-plan.md in one go, with Gemini on Vertex AI.

1. Checks that the Google Gen AI SDK is installed and that .env names a Google Cloud
   project (GOOGLE_CLOUD_PROJECT, or a service-account key file that carries one).
2. Sends one short text request per candidate Gemini Flash model through HTTPS_PROXY
   and keeps the first model that answers. A connection error means the proxy blocks
   the Vertex AI endpoint; 401/403 means the key or its role is wrong; 404 means the
   model is not available in that project and location.
3. Reads one stored image as a smoke test and reports how many lines it returned.
4. Runs core.ocr_eval with the Gemini reader on the dev, grid and aimed captures.

Everything is written to RESULTS as counts only: no numbers, labels, coordinates,
project names or keys. Run from the repository so .env loads. On 402:
    scripts\\windows\\street_stage1.bat
On the dev box, pass --data-dir and --results explicitly.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from door_number_detector.core.config import Config

CAPTURES = ("dev-capture", "grid-capture", "aimed-capture")
# Cheapest Flash tier that reads small text well, newest first. Flash-Lite is cheaper
# again; pass --model to try it.
CANDIDATE_MODELS = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
)
WHEEL_COMMAND = (
    r"cd /d C:\dnd\ocr-readers && for %f in (wheelhouse-ppocrv5\pip-*.whl) do "
    r"%USERPROFILE%\py311\python.exe %f/pip install --no-index --find-links wheelhouse-gemini "
    r"-r wheelhouse-gemini\requirements-gemini-win.txt"
)


def error_name(exc: BaseException) -> str:
    """Exception class and HTTP status only; messages could carry URLs or project names."""
    code = getattr(exc, "code", None)
    cause = exc.__cause__ or exc.__context__
    name = type(exc).__name__
    if isinstance(code, int):
        name += f" {code}"
    if cause is not None:
        name += f" ({type(cause).__name__})"
    return name


def check_sdk():
    try:
        from google import genai
    except ImportError:
        return None
    return genai.__version__


def build_client(config: Config):
    from door_number_detector.core.vlm_reader import GeminiReader

    # The reader builds the authenticated Vertex AI client; its model is irrelevant here.
    return GeminiReader(
        CANDIDATE_MODELS[0],
        project=config.google_cloud_project,
        location=config.google_cloud_location,
        credentials_file=config.google_application_credentials,
        proxy=config.https_proxy,
    ).client


def pick_model(client, candidates):
    """First candidate that answers a short text request; with every attempt's outcome."""
    attempts = []
    for model in candidates:
        try:
            client.models.generate_content(model=model, contents="Reply with the word OK.")
        except Exception as exc:
            attempts.append({"model": model, "error": error_name(exc)})
            # Only "model not found" is worth trying the next candidate for.
            if getattr(exc, "code", None) == 404:
                continue
            return None, attempts
        attempts.append({"model": model, "error": None})
        return model, attempts
    return None, attempts


def smoke_test(manifest_path: Path, config: Config, model: str):
    """Read the first stored image of a manifest once; counts only."""
    from PIL import Image

    from door_number_detector.core.ocr import DoorNumberOCR, OCRSettings
    from door_number_detector.core.vlm_reader import GeminiReader

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    frame = next(
        (
            frame
            for case in manifest.get("cases", [])
            for frame in case.get("frames", [])
            if "image" in frame
        ),
        None,
    )
    if frame is None:
        return {"error": "no stored image"}
    reader = GeminiReader(
        model,
        project=config.google_cloud_project,
        location=config.google_cloud_location,
        credentials_file=config.google_application_credentials,
        proxy=config.https_proxy,
    )
    ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))
    started = time.perf_counter()
    try:
        with Image.open(manifest_path.parent / frame["image"]) as source:
            readings = ocr.extract_observations(source.convert("RGB"))
    except Exception as exc:
        return {"error": error_name(exc)}
    return {
        "seconds": round(time.perf_counter() - started, 1),
        "lines_read": len(readings),
        "number_lines": sum(bool(reading.number_candidates) for reading in readings),
    } | reader.usage.as_dict()


def run(results, name, arguments):
    print(f"\n== {name}", flush=True)
    completed = subprocess.run(
        [sys.executable, "-m", *arguments], capture_output=True, text=True, env=os.environ.copy()
    )
    output = completed.stdout.strip()
    try:
        value = json.loads(output)
    except ValueError:
        value = {"exit_code": completed.returncode, "error": completed.stderr.strip()[-600:]}
    results[name] = value
    print(json.dumps(value, indent=2) if completed.returncode == 0 else value, flush=True)
    return completed.returncode == 0


def explain(error: str) -> str:
    if " 401" in error or " 403" in error or "DefaultCredentialsError" in error:
        return (
            "Authentication failed. Check GOOGLE_APPLICATION_CREDENTIALS points at the "
            "service-account key, and that the account has the Vertex AI User role."
        )
    if " 404" in error:
        return "The model is not available in this project and location."
    if " 429" in error:
        return "Quota exhausted. Wait, or ask for a higher Vertex AI quota."
    return (
        "The request did not reach Vertex AI. The proxy probably blocks the endpoint; run "
        "this script on the dev box with the captures copied there (see the plan)."
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(r"C:\dnd\data\eval"))
    parser.add_argument(
        "--results", type=Path, default=Path(r"C:\dnd\eval\street-stage1-results.json")
    )
    parser.add_argument("--model", help="skip model discovery and use this Gemini model")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args(argv)
    config = Config()  # loads .env from the current directory
    results: dict[str, object] = {"workers": args.workers}

    def save():
        args.results.parent.mkdir(parents=True, exist_ok=True)
        args.results.write_text(json.dumps(results, indent=2), encoding="utf-8")

    version = check_sdk()
    results["sdk_version"] = version
    if version is None:
        print("The Google Gen AI SDK is not installed in this Python. Install the wheels with:")
        print(WHEEL_COMMAND)
        save()
        return 2
    key_file = config.google_application_credentials
    results["settings"] = {
        "project_set": bool(config.google_cloud_project),
        "key_file_set": bool(key_file),
        "key_file_exists": bool(key_file) and Path(key_file).is_file(),
        "location": config.google_cloud_location,
        "proxy_configured": bool(config.https_proxy),
    }
    if key_file and not Path(key_file).is_file():
        print("GOOGLE_APPLICATION_CREDENTIALS points at a file that does not exist.")
        save()
        return 2

    print("Connecting to Vertex AI...", flush=True)
    try:
        client = build_client(config)
    except Exception as exc:
        error = error_name(exc)
        results["api"] = {"reachable": False, "error": error}
        save()
        print(f"Could not create the Vertex AI client: {error}")
        if isinstance(exc, ValueError):
            print(str(exc))
        return 2
    candidates = (args.model,) if args.model else CANDIDATE_MODELS
    model, attempts = pick_model(client, candidates)
    results["api"] = {"reachable": model is not None, "attempts": attempts}
    results["model"] = model
    save()
    for attempt in attempts:
        status = "ok" if attempt["error"] is None else attempt["error"]
        print(f"  {attempt['model']}: {status}")
    if model is None:
        print(explain(attempts[-1]["error"] or ""))
        return 3
    print(f"Using {model}.", flush=True)

    manifests = {
        name: args.data_dir / name / "manifest.json"
        for name in CAPTURES
        if (args.data_dir / name / "manifest.json").is_file()
    }
    results["captures_found"] = sorted(manifests)
    if not manifests:
        print(f"No capture manifests found under {args.data_dir}")
        save()
        return 2

    if not args.skip_smoke:
        print("Smoke test on one stored image...", flush=True)
        smoke = smoke_test(next(iter(manifests.values())), config, model)
        results["smoke"] = smoke
        save()
        print(json.dumps(smoke, indent=2))
        if "error" in smoke:
            print(explain(str(smoke["error"])))
            return 3

    for name, manifest in manifests.items():
        run(
            results,
            f"ocr_eval_{name.replace('-', '_')}",
            [
                "door_number_detector.core.ocr_eval",
                str(manifest),
                "--allow-image-files",
                "--summary-only",
                "--reader",
                "gemini",
                "--model",
                model,
                "--upscale",
                "1",
                "--max-regions-per-view",
                "0",
                "--workers",
                str(args.workers),
            ],
        )
        save()
    print(f"\nDone. Paste the contents of {args.results}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
