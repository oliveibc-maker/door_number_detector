"""Step 3 of docs/agents/door-sequence-plan.md on 402: wide door tiles and the holdout.

    scripts\\windows\\street_step3.bat                  preview both captures; spends nothing
    scripts\\windows\\street_step3.bat --confirm-spend  capture, then pack for reading on the PC
    scripts\\windows\\street_step3.bat finish           after the readings are back: merge,
                                                      evaluate and give the combined gate

The captures are the wide door tiles for the rows of the Stage 2 manifest, added to it,
and number and door tiles for the holdout. Nothing is read here: 402 cannot reach the
gateway. Prints counts only and deletes nothing; it lists what to delete at the end.
"""

import argparse
import json
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

# The repository's own code must win over any installed copy: 402's embedded Python
# neither adds the script's folder nor honours PYTHONPATH.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

from door_number_detector.core import street_capture, street_eval, street_transfer  # noqa: E402

DEV_ZIP, HOLDOUT_ZIP = "step3-dev-doors.zip", "step3-holdout.zip"
DEV_READINGS, HOLDOUT_READINGS = "step3-dev-doors.jsonl", "step3-holdout.jsonl"
MERGED = "manifest-step3.json"
ALLOW_UNREAD = 2
_SUMMED = (
    "scored",
    "answered",
    "correct",
    "wrong",
    "direct_correct",
    "direct_wrong",
    "inferred_correct",
    "inferred_wrong",
    "registry_disputed",
)


class StepFailed(RuntimeError):
    pass


def call(command, arguments: list[str]) -> dict:
    """Run one tool's command line, show its counts and return them."""
    output = StringIO()
    with redirect_stdout(output):
        try:
            code = command(arguments)
        except SystemExit as exc:
            code = exc.code
    text = output.getvalue()
    print(text, end="", flush=True)
    if code not in (0, None):
        raise StepFailed(f"{command.__module__.rsplit('.', 1)[-1]} stopped with code {code}")
    return json.loads(text)


def _captures(args) -> tuple[list[str], list[str]]:
    dev = ["--doors-only", "--manifest", str(args.dev_manifest), "--skip-reading"]
    holdout = [
        str(args.holdout_rows),
        "--output",
        str(args.holdout_capture),
        "--max-addresses",
        str(args.max_holdout),
        "--doors",
        "--skip-reading",
    ]
    return dev, holdout


def preview(args) -> None:
    dev_arguments, holdout_arguments = _captures(args)
    print("== wide door tiles for the captured dev rows", flush=True)
    dev = call(street_capture.main, dev_arguments)
    print("== number and door tiles for the holdout", flush=True)
    holdout = call(street_capture.main, holdout_arguments)
    most = dev["image_cost_eur"] + holdout["max_image_cost_eur"]
    print(
        f"\nAt most {dev['tiles'] + holdout['max_tiles']} images, EUR {most:.2f} of Street View. "
        "Nothing was spent. To capture, run again with --confirm-spend."
    )


def capture(args) -> None:
    dev_arguments, holdout_arguments = _captures(args)
    results: dict[str, object] = {}

    def save():
        _write(args.results / "capture.json", results)

    print("== wide door tiles for the captured dev rows", flush=True)
    results["dev_capture"] = call(street_capture.main, [*dev_arguments, "--confirm-spend"])
    save()
    print("== number and door tiles for the holdout", flush=True)
    results["holdout_capture"] = call(street_capture.main, [*holdout_arguments, "--confirm-spend"])
    save()
    print("== packing for the PC", flush=True)
    args.transfer.mkdir(parents=True, exist_ok=True)
    results["dev_pack"] = call(
        street_transfer.main,
        [
            "pack",
            str(args.dev_manifest),
            "--task",
            "doors",
            "--output",
            str(args.transfer / DEV_ZIP),
        ],
    )
    results["holdout_pack"] = call(
        street_transfer.main,
        [
            "pack",
            str(args.holdout_capture / "manifest.json"),
            "--output",
            str(args.transfer / HOLDOUT_ZIP),
        ],
    )
    save()
    print(
        f"\nCarry {DEV_ZIP} and {HOLDOUT_ZIP} from {args.transfer} to the PC, read them there "
        f"into {DEV_READINGS} and {HOLDOUT_READINGS}, bring those two files back to "
        f"{args.transfer} and run: scripts\\windows\\street_step3.bat finish"
    )


def combined_gate(dev: dict, holdout: dict) -> dict[str, object]:
    """The primary gate: the confirmed rows and the holdout together, at the default
    margin, and the curve over the same rows."""
    gates = (dev["gate"], holdout["gate"])
    total: dict[str, object] = {key: sum(gate[key] for gate in gates) for key in _SUMMED}
    answered, wrong = total["answered"], total["wrong"]
    total["wrong_share"] = round(wrong / answered, 3) if answered else None
    total["coverage"] = round(answered / total["scored"], 3) if total["scored"] else None
    total |= street_eval.verdict(answered, wrong, total["registry_disputed"])
    confirmed = dev["summary"].get("visible", {}).get("curve", [])
    curve = []
    for first, second in zip(confirmed, holdout["summary"]["all"]["curve"]):
        row = {"k": first["k"]}
        for key in ("answered", "correct", "wrong", "registry_disputed"):
            row[key] = first[key] + second[key]
        curve.append(row)
    return {"rows": "confirmed and holdout", **total, "curve": curve}


def _write(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, indent=2), encoding="utf-8")


def finish(args) -> None:
    holdout_manifest = args.holdout_capture / "manifest.json"
    evaluations = {}
    for name, manifest, readings, rows, extra in (
        ("dev", args.dev_manifest, DEV_READINGS, args.dev_rows, []),
        ("holdout", holdout_manifest, HOLDOUT_READINGS, args.holdout_rows, ["--holdout"]),
    ):
        if not (args.transfer / readings).is_file():
            raise StepFailed(f"{readings} is not in the transfer folder")
        merged = manifest.with_name(MERGED)
        print(f"== {name}: merging the readings", flush=True)
        call(
            street_transfer.main,
            [
                "merge",
                str(manifest),
                str(args.transfer / readings),
                "--output",
                str(merged),
                "--allow-unread",
                str(ALLOW_UNREAD),
            ],
        )
        print(f"== {name}: evaluating", flush=True)
        output = StringIO()
        with redirect_stdout(output):
            try:
                street_eval.main(
                    [
                        str(merged),
                        "--address-db",
                        str(args.address_db),
                        "--registry-rows",
                        str(rows),
                        *extra,
                    ]
                )
            except SystemExit as exc:
                raise StepFailed(f"street_eval stopped with code {exc.code}") from None
        evaluations[name] = json.loads(output.getvalue())
        _write(args.results / f"{name}.json", evaluations[name])
    gate = combined_gate(evaluations["dev"], evaluations["holdout"])
    _write(args.results / "gate.json", gate)
    print(json.dumps(gate, indent=2))
    print(
        f"\nShare gate.json, dev.json and holdout.json from {args.results} (counts only).\n"
        "Then delete, on 402 and on the PC:\n"
        f"  {args.transfer / DEV_ZIP}\n  {args.transfer / HOLDOUT_ZIP}\n"
        f"  {args.transfer / DEV_READINGS}\n  {args.transfer / HOLDOUT_READINGS}\n"
        "Keep the captures and manifests."
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("step", nargs="?", choices=("capture", "finish"), default="capture")
    parser.add_argument("--confirm-spend", action="store_true")
    parser.add_argument(
        "--dev-manifest",
        type=Path,
        default=Path(r"C:\dnd\data\eval\street-capture\manifest-luna.json"),
    )
    parser.add_argument("--dev-rows", type=Path, default=Path(r"C:\dnd\eval\n3\dev.xlsx"))
    parser.add_argument("--holdout-rows", type=Path, default=Path(r"C:\dnd\eval\n3\holdout.xlsx"))
    parser.add_argument(
        "--holdout-capture", type=Path, default=Path(r"C:\dnd\data\eval\street-holdout")
    )
    parser.add_argument("--max-holdout", type=int, default=29)
    parser.add_argument(
        "--address-db", type=Path, default=Path(r"C:\dnd\data\address\ine-pt-2023.sqlite")
    )
    parser.add_argument("--transfer", type=Path, default=Path(r"C:\dnd\transfer\step3"))
    parser.add_argument("--results", type=Path, default=Path(r"C:\dnd\eval\street-step3"))
    args = parser.parse_args(argv)
    if args.step == "finish" and args.confirm_spend:
        parser.error("finish spends nothing; leave --confirm-spend out")
    needed = [args.dev_manifest, args.holdout_rows]
    if args.step == "finish":
        needed += [args.dev_rows, args.address_db, args.holdout_capture / "manifest.json"]
    missing = [str(path) for path in needed if not path.is_file()]
    if missing:
        parser.error("missing: " + ", ".join(missing))
    try:
        if args.step == "finish":
            finish(args)
        elif args.confirm_spend:
            capture(args)
        else:
            preview(args)
    except StepFailed as exc:
        print(f"\nStopped: {exc}. Nothing was deleted; the same command continues.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
