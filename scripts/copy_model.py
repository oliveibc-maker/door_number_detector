"""Copy a model preset's files to this machine over an unreliable link, with resume.

Reads each file from SOURCE (for example a drive redirected by Remote Desktop,
\\\\tsclient\\C\\models, or a network share) in small blocks and appends them to a
`.part` file. When the link drops it waits and continues from the last byte, for as
long as needed; after a reboot or Ctrl+C the same command continues too. A finished
file is checked against its published SHA-256 before it gets its final name.

On 402, inside a Remote Desktop session with the PC's drive shared:
    scripts\\windows\\copy_model.bat \\\\tsclient\\C\\models --preset gemma-4-26b-a4b
"""

import argparse
import errno
import hashlib
import shutil
import sys
import time
from pathlib import Path

# The embedded Python on 402 does not put the script's folder on the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from street_stage1_local import PRESETS  # noqa: E402

BLOCK = 1024 * 1024
# Recopied when the script starts, in case the last writes did not reach the disk.
OVERLAP = 8 * BLOCK
RETRY_SECONDS = 15
REPORT_SECONDS = 30


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(8 * BLOCK):
            digest.update(block)
    return digest.hexdigest()


def describe(done: int, total: int, speed: float) -> str:
    left = f"{(total - done) / speed / 3600:.1f} h left" if speed > 0 else "waiting"
    return f"{done / 1e9:.2f} of {total / 1e9:.2f} GB, {speed / 1e6:.2f} MB/s, {left}"


def copy_blocks(source: Path, part: Path, total: int, overlap: int) -> None:
    """Append the missing bytes of `source` to `part`; raises OSError when the link drops."""
    with source.open("rb") as reader, part.open("r+b" if part.exists() else "w+b") as writer:
        start = max(0, min(part.stat().st_size, total) - overlap)
        writer.truncate(start)
        writer.seek(start)
        reader.seek(start)
        done = reported = start
        clock = time.monotonic()
        while done < total:
            block = reader.read(min(BLOCK, total - done))
            if not block:
                raise OSError("the source ended early")
            writer.write(block)
            done += len(block)
            elapsed = time.monotonic() - clock
            if elapsed >= REPORT_SECONDS:
                writer.flush()
                speed = (done - reported) / elapsed
                print(f"  {time.strftime('%H:%M')}  {describe(done, total, speed)}", flush=True)
                reported, clock = done, time.monotonic()


def copy_file(source: Path, destination: Path, sha256: str, retry_seconds: float) -> bool:
    if destination.exists():
        print(f"{destination.name}: already there, checking it...", flush=True)
        if sha256_of(destination) == sha256:
            print("  ok")
            return True
        print("  it is incomplete or damaged. Delete it and run this command again.")
        return False
    total = source.stat().st_size
    part = destination.with_name(destination.name + ".part")
    held = part.stat().st_size if part.exists() else 0
    if shutil.disk_usage(destination.parent).free < total - held + 1e9:
        print(f"Not enough free disk space for {destination.name} ({total / 1e9:.1f} GB).")
        return False
    print(
        f"{destination.name}: {total / 1e9:.2f} GB, {held / 1e9:.2f} GB already copied", flush=True
    )
    overlap = OVERLAP
    while True:
        try:
            copy_blocks(source, part, total, overlap)
            break
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                print("  the disk is full. Free space and run this command again.")
                return False
            overlap = 0  # so that frequent drops still make progress
            print(
                f"  {time.strftime('%H:%M')}  link lost ({type(exc).__name__}); trying again in "
                f"{retry_seconds:.0f} s. Reconnect Remote Desktop if it is closed.",
                flush=True,
            )
            time.sleep(retry_seconds)
    print("  copied, checking it...", flush=True)
    if sha256_of(part) != sha256:
        print(f"  the copy does not match the published file. Delete {part} and check")
        print("  that the download on the PC is complete before copying again.")
        return False
    part.replace(destination)
    print("  ok")
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="folder that holds the downloaded files")
    parser.add_argument("--preset", choices=sorted(PRESETS), required=True)
    parser.add_argument("--models-dir", type=Path, default=Path(r"C:\llama\models"))
    parser.add_argument("--retry-seconds", type=float, default=RETRY_SECONDS)
    args = parser.parse_args(argv)
    files = PRESETS[args.preset]["files"]
    # Only here, at the start, is an unreachable source a mistake rather than a dropped link.
    missing = [
        name
        for name in files
        if not (args.models_dir / name).exists() and not (args.source / name).is_file()
    ]
    if missing:
        print(f"Not found in {args.source}: " + ", ".join(missing))
        print("Check the folder, and that the PC's drive is shared in Remote Desktop")
        print("(Local Resources > More > Drives).")
        return 2
    args.models_dir.mkdir(parents=True, exist_ok=True)
    try:
        # The small projector file first, so a bad setup shows within minutes.
        for name in reversed(list(files)):
            if not copy_file(
                args.source / name, args.models_dir / name, files[name], args.retry_seconds
            ):
                return 3
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue from here.")
        return 130
    print("\nAll files are in place.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
