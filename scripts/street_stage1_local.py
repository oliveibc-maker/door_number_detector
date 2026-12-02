"""Run Stage 1 of docs/agents/street-reading-plan.md with a local model: no cloud, no cost.

1. Checks llama-server, the two model files (and their SHA-256) and the free memory.
2. Starts llama-server on loopback with the model, or reuses one already serving it,
   and waits until the model is loaded.
3. Reads one stored image as a smoke test and estimates the time for each capture.
4. Runs core.ocr_eval with the local reader on the dev, grid and aimed captures, dev
   first. Each capture has a progress file, so the run can be stopped (Ctrl+C) and
   started again without reading finished addresses twice.

Everything is written to RESULTS as counts and timings only: no numbers, labels or
coordinates. Nothing leaves the machine. On 402:
    scripts\\windows\\street_stage1_local.bat
    scripts\\windows\\street_stage1_local.bat --preset gemma-4-26b-a4b
Elsewhere, pass --llama-server, --models-dir, --data-dir and --results explicitly.
"""

import argparse
import atexit
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

# The repository's own code must win over any installed copy, here and in core.ocr_eval.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))
    os.environ["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(SRC), os.environ.get("PYTHONPATH", "")])
    )

CAPTURES = ("dev-capture", "grid-capture", "aimed-capture")
DOWNLOAD = "https://huggingface.co/{repo}/resolve/main/{name}"
# Each preset: the Hugging Face repository, its two files with their SHA-256 (the model,
# then its vision projector), the image tokens to ask llama-server for (minimum,
# maximum) and any extra llama-server arguments. The 4-bit files are the usual CPU
# choice; Q8_0 is closer to the original weights and about twice as slow.
PRESETS = {
    "qwen3-vl-8b": {
        "repo": "Qwen/Qwen3-VL-8B-Instruct-GGUF",
        "files": {
            "Qwen3VL-8B-Instruct-Q4_K_M.gguf": (
                "67d1659bfe71b89d50b45a4ad1a9e5b997e5bb16ce5da66a6a6167abd569e9e2"
            ),
            "mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf": (
                "c6ba85508d82f42590e6eb77d5340369ab6fecf107a7561d809523d8aa5f3bfd"
            ),
        },
        "image_tokens": (1024, 2048),
        "server_args": [],
    },
    "qwen3-vl-8b-q8": {
        "repo": "Qwen/Qwen3-VL-8B-Instruct-GGUF",
        "files": {
            "Qwen3VL-8B-Instruct-Q8_0.gguf": (
                "0d264b3941185d00a74f75c4245521dae088ff1efc90ab8d1754e83f5844adb0"
            ),
            "mmproj-Qwen3VL-8B-Instruct-F16.gguf": (
                "ca524100ebf825c9a870db1c580d03879e0da0ab2541697e2458e64891cf9d38"
            ),
        },
        "image_tokens": (1024, 2048),
        "server_args": [],
    },
    # Gemma 4 reads an image at 1,120 tokens at most, and its vision encoder needs all
    # of them in one batch, so the batch sizes are raised above llama-server's 512.
    # 26B A4B is a mixture of experts: 26B of weights in memory, about 4B used per
    # token, so it runs much faster on a CPU than its size suggests.
    "gemma-4-26b-a4b": {
        "repo": "ggml-org/gemma-4-26B-A4B-it-GGUF",
        "files": {
            "gemma-4-26B-A4B-it-Q4_0.gguf": (
                "d208665ab1cd3a69f7a9a4bc59430e8448c8093d9b06334f566ac59d6d504a03"
            ),
            "mmproj-gemma-4-26B-A4B-it-Q8_0.gguf": (
                "cc4e855736da450bf1e162d8cccfe0ad685727d0c9e04ef7dd8d884f3121039b"
            ),
        },
        "image_tokens": (1120, 1120),
        "server_args": ["-b", "2048", "-ub", "2048"],
    },
    "gemma-4-12b": {
        "repo": "ggml-org/gemma-4-12B-it-GGUF",
        "files": {
            "gemma-4-12B-it-Q4_0.gguf": (
                "3712b9bd32cae83a22f67ee7a4466d8d7a4f21646ac8a07d19bf9418e8767a70"
            ),
            "mmproj-gemma-4-12B-it-Q8_0.gguf": (
                "6b1088334bda27d7f293dcf426c0efaf1f1f20b65415ea354b695dbed9a0d65d"
            ),
        },
        "image_tokens": (1120, 1120),
        "server_args": ["-b", "2048", "-ub", "2048"],
    },
}
MEMORY_HEADROOM_GB = 2.0
LOAD_TIMEOUT_SECONDS = 15 * 60
MAX_ATTEMPTS = 3


def error_name(exc: BaseException) -> str:
    """Exception class only; messages could carry paths."""
    cause = exc.__cause__ or exc.__context__
    name = type(exc).__name__
    if cause is not None:
        name += f" ({type(cause).__name__})"
    return name


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def available_memory_gb() -> float | None:
    """Free physical memory, or None when it cannot be read."""
    try:
        if sys.platform == "win32":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.ullAvailPhys / 2**30
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2**20
    except Exception:
        return None
    return None


class Server:
    """llama-server on loopback: reuse a running one or start and stop our own."""

    def __init__(self, base_url: str, alias: str):
        self.base_url = base_url
        self.alias = alias
        self.process: subprocess.Popen | None = None
        self.log = None
        self.session = requests.Session()
        self.session.trust_env = False  # never send loopback traffic through a proxy

    def state(self) -> str:
        """'ready', 'loading', 'other_model' or 'down'."""
        try:
            health = self.session.get(self.base_url + "/health", timeout=5)
        except requests.RequestException:
            return "down"
        if health.status_code != 200:
            return "loading"
        try:
            models = self.session.get(self.base_url + "/v1/models", timeout=5).json()
            names = {item.get("id") for item in models.get("data", [])}
        except (requests.RequestException, ValueError, AttributeError):
            return "loading"
        return "ready" if self.alias in names else "other_model"

    def start(self, command: list[str], log_path: Path) -> None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log = log_path.open("ab")
        self.process = subprocess.Popen(command, stdout=self.log, stderr=subprocess.STDOUT)

    def wait_ready(self, timeout: float) -> str:
        """'ready', 'exited' or 'timeout'."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                return "exited"
            if self.state() == "ready":
                return "ready"
            time.sleep(3)
        return "timeout"

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None
        if self.log is not None:
            self.log.close()
            self.log = None


def log_tail(path: Path, lines: int = 15) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def stored_images(manifest_path: Path) -> tuple[int, int, Path | None]:
    """(cases, stored images, first image path) of a capture manifest."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cases = manifest.get("cases", [])
    images = [
        manifest_path.parent / frame["image"]
        for case in cases
        for frame in case.get("frames", [])
        if "image" in frame
    ]
    return len(cases), len(images), images[0] if images else None


def smoke_test(image_path: Path, chat_url: str, alias: str):
    """Read one stored image once; counts and seconds only."""
    from PIL import Image

    from door_number_detector.core.ocr import DoorNumberOCR, OCRSettings
    from door_number_detector.core.vlm_reader import LocalVLMReader

    reader = LocalVLMReader(chat_url, alias)
    ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))
    started = time.perf_counter()
    try:
        with Image.open(image_path) as source:
            readings = ocr.extract_observations(source.convert("RGB"))
    except Exception as exc:
        return {"error": error_name(exc)}
    return {
        "seconds": round(time.perf_counter() - started, 1),
        "lines_read": len(readings),
        "number_lines": sum(bool(reading.number_candidates) for reading in readings),
    } | reader.usage.as_dict()


def finished_cases(checkpoint: Path) -> int:
    try:
        return max(0, len(checkpoint.read_text(encoding="utf-8").splitlines()) - 1)
    except OSError:
        return 0


def run_eval(arguments: list[str], checkpoint: Path, total_cases: int):
    """Run core.ocr_eval, printing progress from its checkpoint; returns (ok, value)."""
    process = subprocess.Popen(
        [sys.executable, "-m", *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ.copy(),
    )
    shown = -1
    while True:
        try:
            stdout, stderr = process.communicate(timeout=60)
            break
        except subprocess.TimeoutExpired:
            done = finished_cases(checkpoint)
            if done != shown:
                shown = done
                print(f"  {time.strftime('%H:%M')}  {done}/{total_cases} addresses", flush=True)
        except BaseException:
            process.kill()
            raise
    if process.returncode == 0:
        try:
            return True, json.loads(stdout)
        except ValueError:
            pass
    # The last line of a traceback names the exception; the rest is file paths.
    last_line = (stderr.strip().splitlines() or [""])[-1]
    return False, {"exit_code": process.returncode, "error": last_line[:300]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=sorted(PRESETS), default="qwen3-vl-8b")
    parser.add_argument("--models-dir", type=Path, default=Path(r"C:\llama\models"))
    parser.add_argument("--model-file", type=Path, help="another GGUF model, with --mmproj-file")
    parser.add_argument("--mmproj-file", type=Path)
    parser.add_argument("--alias", help="model name to serve; defaults to the preset name")
    parser.add_argument("--llama-server", type=Path, default=Path(r"C:\llama\llama-server.exe"))
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--threads", type=int, default=os.cpu_count() or 4)
    parser.add_argument("--image-min-tokens", type=int, help="default: the preset's")
    parser.add_argument("--image-max-tokens", type=int, help="default: the preset's")
    parser.add_argument(
        "--server-arg",
        action="append",
        default=[],
        help="extra llama-server argument, written as --server-arg=-b --server-arg=2048; "
        "repeatable; replaces the preset's extras",
    )
    parser.add_argument("--data-dir", type=Path, default=Path(r"C:\dnd\data\eval"))
    parser.add_argument(
        "--results",
        type=Path,
        help=r"default: C:\dnd\eval\street-stage1-local-MODEL.json, one file per model",
    )
    parser.add_argument("--captures", nargs="+", choices=CAPTURES, default=list(CAPTURES))
    parser.add_argument(
        "--fresh", action="store_true", help="discard the progress files and read everything again"
    )
    parser.add_argument("--skip-hash", action="store_true")
    parser.add_argument("--skip-smoke", action="store_true")
    parser.add_argument("--ignore-memory", action="store_true")
    args = parser.parse_args(argv)
    if (args.model_file is None) != (args.mmproj_file is None):
        parser.error("--model-file and --mmproj-file go together")
    if args.model_file is not None and not args.alias:
        parser.error("--alias is required with --model-file")
    if not 1 <= args.threads <= 256:
        parser.error("--threads must be between 1 and 256")

    preset = PRESETS[args.preset]
    repo, hashes = preset["repo"], preset["files"]
    if args.model_file is not None:
        files, hashes, alias = [args.model_file, args.mmproj_file], {}, args.alias
        image_tokens, server_args = (1024, 2048), []
    else:
        files = [args.models_dir / name for name in hashes]
        alias = args.alias or args.preset
        image_tokens, server_args = preset["image_tokens"], preset["server_args"]
    if args.image_min_tokens is None:
        args.image_min_tokens = image_tokens[0]
    if args.image_max_tokens is None:
        args.image_max_tokens = max(image_tokens[1], args.image_min_tokens)
    if not 64 <= args.image_min_tokens <= args.image_max_tokens <= 4096:
        parser.error("image tokens must satisfy 64 <= min <= max <= 4096")
    if args.server_arg:
        server_args = args.server_arg
    if args.results is None:
        args.results = Path(r"C:\dnd\eval") / f"street-stage1-local-{alias}.json"
    base_url = f"http://127.0.0.1:{args.port}"
    chat_url = base_url + "/v1/chat/completions"
    results: dict[str, object] = {
        "reader": "localvlm",
        "model": alias,
        "files": [path.name for path in files],
        "threads": args.threads,
        "image_min_tokens": args.image_min_tokens,
        "image_max_tokens": args.image_max_tokens,
        "server_args": server_args,
    }

    def save():
        args.results.parent.mkdir(parents=True, exist_ok=True)
        args.results.write_text(json.dumps(results, indent=2), encoding="utf-8")

    manifests = {
        name: args.data_dir / name / "manifest.json"
        for name in args.captures
        if (args.data_dir / name / "manifest.json").is_file()
    }
    results["captures_found"] = list(manifests)
    if not manifests:
        print(f"No capture manifests found under {args.data_dir}")
        save()
        return 2

    server = Server(base_url, alias)
    atexit.register(server.stop)  # also when the script is interrupted while loading
    state = server.state()
    if state == "other_model":
        print(f"Another model is being served on port {args.port}. Stop it, or pass --port.")
        results["server"] = {"error": "other_model"}
        save()
        return 2
    if state == "down":
        missing = [path for path in [args.llama_server, *files] if not path.is_file()]
        results["missing_files"] = [path.name for path in missing]
        if missing:
            for path in missing:
                print(f"Missing: {path}")
                if path.name in hashes:
                    print("  download: " + DOWNLOAD.format(repo=repo, name=path.name))
            print("Download the model files on a PC with internet and copy them there.")
            save()
            return 2
        if not args.skip_hash and hashes:
            print("Checking the model files (about a minute)...", flush=True)
            wrong = [path.name for path in files if sha256_of(path) != hashes[path.name]]
            results["hash_mismatch"] = wrong
            if wrong:
                print("Damaged or different file, download it again: " + ", ".join(wrong))
                save()
                return 2
        needed = sum(path.stat().st_size for path in files) / 2**30 + MEMORY_HEADROOM_GB
        available = available_memory_gb()
        results["memory"] = {
            "needed_gb": round(needed, 1),
            "available_gb": None if available is None else round(available, 1),
        }
        if available is not None and available < needed and not args.ignore_memory:
            print(
                f"Only {available:.1f} GB of memory is free and the model needs about "
                f"{needed:.1f} GB. Free memory first (SQL Server may be holding it), or "
                "pass --ignore-memory to try anyway."
            )
            save()
            return 2
        command = [
            str(args.llama_server),
            "-m",
            str(files[0]),
            "--mmproj",
            str(files[1]),
            "--alias",
            alias,
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
            "-c",
            "4096",
            "-np",
            "1",
            "--threads",
            str(args.threads),
            "--no-mmproj-offload",
            "--no-webui",
            "--image-min-tokens",
            str(args.image_min_tokens),
            "--image-max-tokens",
            str(args.image_max_tokens),
            *server_args,
        ]
        log_path = args.results.with_name("street-stage1-local-server.log")

        def start_server() -> str:
            server.stop()
            server.start(command, log_path)
            return server.wait_ready(LOAD_TIMEOUT_SECONDS)

        print("Starting llama-server and loading the model (a few minutes)...", flush=True)
        started = time.perf_counter()
        outcome = start_server()
        results["server"] = {
            "started_here": True,
            "outcome": outcome,
            "load_seconds": round(time.perf_counter() - started),
        }
        if outcome != "ready":
            print(f"llama-server did not become ready ({outcome}). Last lines of {log_path}:")
            print(log_tail(log_path))
            server.stop()
            save()
            return 3
    else:
        if state == "loading":
            print("A llama-server on this port is still loading; waiting...", flush=True)
            if server.wait_ready(LOAD_TIMEOUT_SECONDS) != "ready":
                print(f"The server on port {args.port} did not become ready with {alias}.")
                results["server"] = {"error": "not_ready"}
                save()
                return 3
        results["server"] = {"started_here": False}

        def start_server() -> str:
            return "ready" if server.state() == "ready" else "down"

    print(f"Serving {alias} on {base_url}.", flush=True)
    save()

    try:
        counts = {name: stored_images(path) for name, path in manifests.items()}
        seconds_per_image = None
        if not args.skip_smoke:
            first_image = next(image for _, _, image in counts.values() if image is not None)
            print("Smoke test on one stored image...", flush=True)
            smoke = smoke_test(first_image, chat_url, alias)
            results["smoke"] = smoke
            save()
            print(json.dumps(smoke, indent=2))
            if "error" in smoke:
                print("The model did not answer. Look at the server log next to the results.")
                return 3
            if smoke["reader_invalid_responses"]:
                print(
                    "Warning: the answer to the test image was not valid JSON. If this "
                    "repeats, reader_invalid_responses in the results will show it."
                )
            seconds_per_image = smoke["seconds"]
            estimates = {}
            for name, (cases, images, _) in counts.items():
                hours = round(images * seconds_per_image / 3600, 1)
                estimates[name] = {"cases": cases, "images": images, "hours": hours}
                print(f"  {name}: {cases} addresses, {images} images, about {hours} h")
            results["estimates"] = estimates
            save()

        for name, manifest in manifests.items():
            key = f"ocr_eval_{name.replace('-', '_')}"
            # One progress file per capture, model and image size, so changing any of
            # them starts a new reading instead of reusing the old one.
            checkpoint = args.results.with_name(
                f"street-stage1-local-{name}-{alias}-{args.image_min_tokens}.jsonl"
            )
            if args.fresh:
                checkpoint.unlink(missing_ok=True)
            arguments = [
                "door_number_detector.core.ocr_eval",
                str(manifest),
                "--allow-image-files",
                "--summary-only",
                "--reader",
                "localvlm",
                "--model",
                alias,
                "--model-url",
                chat_url,
                "--upscale",
                "1",
                "--max-regions-per-view",
                "0",
                "--checkpoint",
                str(checkpoint),
            ]
            print(f"\n== {name}", flush=True)
            attempts = []
            for attempt in range(1, MAX_ATTEMPTS + 1):
                ok, value = run_eval(arguments, checkpoint, counts[name][0])
                if ok:
                    break
                attempts.append(value)
                print(f"  attempt {attempt} stopped: {value}", flush=True)
                if server.state() != "ready" and start_server() != "ready":
                    print("  llama-server is not running and could not be restarted.")
                    break
            results[key] = value
            if attempts:
                results[key + "_failed_attempts"] = attempts
            save()
            if not ok:
                print("Stopped. Run the same command again to continue from where it was.")
                return 3
            print(json.dumps(value, indent=2), flush=True)
            summary = value.get("summary", {})
            print(f"  {name}: label read in {summary.get('label_read')} of {summary.get('scored')}")
    except KeyboardInterrupt:
        results["interrupted"] = True
        save()
        print("\nInterrupted. Run the same command again to continue from where it was.")
        return 130
    finally:
        server.stop()
    print(f"\nDone. Paste the contents of {args.results}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
