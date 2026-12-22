"""Throughput driver for the street agent (WP5 of docs/agents/application-plan.md).

One `core.street_agent run` process works one record at a time, about 40 seconds each.
The agent keeps one process per output folder, so the driver scales by dealing the
records out to N folders, one worker process each, and running them side by side.

    python -m door_number_detector.core.street_driver run TARGETS --output ROOT --workers N
        [--limit N] [--confirm-spend] [--max-input-tokens PER_WORKER] [--model M] [--max-views V]
        [--reasoning-effort E] [--address-db DB] [--geocode]
    python -m door_number_detector.core.street_driver status ROOT
    python -m door_number_detector.core.street_driver merge ROOT

`run` deals TARGETS round-robin into ROOT/shard-001 ... shard-N (each a sheet with the
original row ids, so a case has the id it has in a single-process run), starts one worker
per shard that still has records to do, and watches them. Run the same command again to
resume: finished records are skipped, and a changed target list or worker count is
refused. Without --confirm-spend nothing is written or started; it prints the plan.

Stop with Ctrl-C: each worker finishes the record it is on and ends (a second Ctrl-C ends
them at once). A worker that fails, for example on the token cap or a gateway error, asks
the others to stop the same way, so a broken gateway or key is not hammered by N workers.
`--max-input-tokens` is the agent's cap per output folder, so it applies to each worker;
the total allowed is N times it. The model, its settings and what it sees are the
agent's, unchanged: the driver adds no setting of its own to a worker's folder.

`merge` writes ROOT/answers.xlsx (every worker's answers in the original order, for
`scripts/blind_test.py`) and prints the summed counts. Output is counts only. ROOT holds
real coordinates and must be outside the repository; worker logs are in ROOT/shard-*/run.log.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from door_number_detector.core import street_agent as agent
from door_number_detector.core.capture import _outside_repository
from door_number_detector.core.street_agent import Target

MAX_WORKERS = 64
MANIFEST = "driver.json"
LOCK = "driver.lock"
SHARD_SHEET = "targets.xlsx"
STAGGER_S = 2.0  # between worker starts, so that N workers do not open at the same second
POLL_S = 10.0
REPORT_S = 60.0
SRC = Path(__file__).resolve().parents[2]  # the folder holding the door_number_detector package


# -- the split -------------------------------------------------------------------------


def shard_name(index: int) -> str:
    return f"shard-{index + 1:03d}"


def split(targets: Sequence[Target], workers: int) -> list[list[Target]]:
    """Round-robin, so that a street or an area that is slow does not fall on one worker."""
    return [list(targets[index::workers]) for index in range(workers)]


def interleave(shards: Sequence[Sequence[Target]]) -> list[Target]:
    """The original order of a round-robin split."""
    longest = max((len(shard) for shard in shards), default=0)
    return [shard[row] for row in range(longest) for shard in shards if row < len(shard)]


def digest(targets: Sequence[Target]) -> str:
    text = "\n".join(f"{t.case}|{t.latitude!r}|{t.longitude!r}" for t in targets)
    return hashlib.sha256(text.encode()).hexdigest()


def write_shard(path: Path, targets: Sequence[Target]) -> None:
    """A sheet the agent reads as a blind-test sheet: the row id and a map link."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "rows"
    sheet.append(["ID", "MAP"])
    for target in targets:
        sheet.append([target.case, "open map"])
        link = sheet.cell(row=sheet.max_row, column=2)
        link.hyperlink = f"https://www.google.com/maps/search/?api=1&query={target.latitude!r},{target.longitude!r}"
    temporary = path.with_name(path.stem + ".tmp.xlsx")
    workbook.save(temporary)
    temporary.replace(path)


def _manifest_of(targets: Sequence[Target], workers: int) -> dict[str, object]:
    return {"workers": workers, "records": len(targets), "targets_sha256": digest(targets)}


def check_manifest(root: Path, targets: Sequence[Target], workers: int) -> bool:
    """Whether ROOT already holds this split; a split of other targets or workers is an
    error, because its finished records would not be where this one looks."""
    path = root / MANIFEST
    if not path.is_file():
        return False
    if json.loads(path.read_text(encoding="utf-8")) != _manifest_of(targets, workers):
        raise ValueError(
            "this folder holds a split of other targets or another number of workers; "
            "use a new folder, or the same targets and --workers as before"
        )
    return True


def prepare(root: Path, targets: Sequence[Target], workers: int) -> list[Path]:
    """Write the manifest and the shard sheets (once); the shard folders."""
    shards = split(targets, workers)
    held = check_manifest(root, targets, workers)
    root.mkdir(parents=True, exist_ok=True)
    folders = []
    for index, shard in enumerate(shards):
        folder = root / shard_name(index)
        folder.mkdir(exist_ok=True)
        sheet = folder / SHARD_SHEET
        if not sheet.is_file():
            write_shard(sheet, shard)
        elif agent.read_targets(sheet) != shard:
            raise ValueError("a shard sheet does not match the targets; use a new folder")
        folders.append(folder)
    if not held:
        (root / MANIFEST).write_text(
            json.dumps(_manifest_of(targets, workers), indent=1), encoding="utf-8"
        )
    return folders


def records_done(folder: Path) -> int:
    cases = folder / "cases"
    return sum(1 for _ in cases.glob("*.json")) if cases.is_dir() else 0


# -- the plan --------------------------------------------------------------------------


def plan(args, targets: Sequence[Target]) -> dict[str, object]:
    """What `run` would do, without writing or starting anything."""
    root = args.output
    shards = split(targets, args.workers)
    check_manifest(root, targets, args.workers)
    folders = [root / shard_name(index) for index in range(args.workers)]
    previews = [
        agent.preview(shard, folder, max_views=args.max_views, geocode=args.geocode)
        for shard, folder in zip(shards, folders, strict=True)
    ]

    def total(key: str) -> float:
        return sum(float(str(preview[key])) for preview in previews)

    pending = [int(str(preview["records_still_to_do"])) for preview in previews]
    return {
        "workers": args.workers,
        "workers_with_records_to_do": sum(1 for count in pending if count),
        "records": len(targets),
        "records_per_worker": {"fewest": len(shards[-1]), "most": len(shards[0])},
        "records_still_to_do": sum(pending),
        "max_street_view_images": int(total("max_street_view_images")),
        "max_street_view_cost_eur": round(total("max_street_view_cost_eur"), 2),
        "google_road_maps": int(total("google_road_maps")),
        "max_maps_and_address_cost_usd": round(total("max_maps_and_address_cost_usd"), 2),
        "max_gateway_calls": int(total("max_gateway_calls")),
        "max_input_tokens_per_worker": args.max_input_tokens,
        "max_input_tokens_in_all": args.max_input_tokens * args.workers,
        "confirmation_required": True,
    }


# -- the workers -----------------------------------------------------------------------


def worker_command(folder: Path, args) -> list[str]:
    """One `street_agent run` process on one shard, with the driver's settings passed
    through; the agent's own defaults are the same ones a single-process run has."""
    command = [
        sys.executable,
        "-m",
        "door_number_detector.core.street_agent",
        "run",
        str(folder / SHARD_SHEET),
        "--output",
        str(folder),
        "--confirm-spend",
        "--max-views",
        str(args.max_views),
        "--max-input-tokens",
        str(args.max_input_tokens),
        "--reasoning-effort",
        args.reasoning_effort,
    ]
    if args.model:
        command += ["--model", args.model]
    if args.address_db:
        command += ["--address-db", str(args.address_db)]
    if args.geocode:
        command.append("--geocode")
    return command


def worker_environment() -> dict[str, str]:
    """The parent's environment (keys included), with this checkout first on the path."""
    environment = dict(os.environ)
    held = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = str(SRC) + (os.pathsep + held if held else "")
    return environment


def _process_options() -> dict[str, Any]:
    """A worker in its own process group, so that Ctrl-C reaches the driver only, which
    then asks for a stop that waits for the record under way."""
    if os.name == "posix":
        return {"start_new_session": True}
    return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}


class Lock:
    """One driver per ROOT: two would start two workers on a folder."""

    def __init__(self, root: Path):
        self.path = root / LOCK

    @staticmethod
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)  # POSIX only: on Windows signal 0 is Ctrl-C
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def acquire(self) -> None:
        for _ in range(2):
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                held = self.path.read_text(encoding="utf-8").strip()
                pid = int(held) if held.isdigit() else 0
                if os.name == "posix" and pid and not self._alive(pid):
                    self.path.unlink(missing_ok=True)  # left by a driver that is gone
                    continue
                raise ValueError(
                    f"another driver holds this folder (process {pid or 'unknown'}); "
                    f"if none is running, delete {LOCK} in it"
                ) from None
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
            return
        raise ValueError(f"could not take {LOCK}")

    def release(self) -> None:
        self.path.unlink(missing_ok=True)


def request_stop(folders: Sequence[Path]) -> None:
    for folder in folders:
        (folder / agent.STOP_FILE).write_text("", encoding="utf-8")


def supervise(
    processes: Sequence[Any],
    folders: Sequence[Path],
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    say: Callable[[str], None],
    total: int,
    stop_asked: bool = False,
    poll_s: float | None = None,
    report_s: float | None = None,
) -> dict[str, object]:
    """Wait for the workers. A worker that fails, or a Ctrl-C, asks the others to stop
    after the record they are on; a second Ctrl-C ends them at once. Counts only."""
    poll_s = POLL_S if poll_s is None else poll_s
    report_s = REPORT_S if report_s is None else report_s
    started = clock()
    next_report = started + report_s
    interrupts = 0

    def running() -> list[Any]:
        return [process for process in processes if process.poll() is None]

    while running():
        try:
            sleep(poll_s)
        except KeyboardInterrupt:
            interrupts += 1
            if interrupts == 1:
                request_stop(folders)
                stop_asked = True
                say("stop asked: each worker ends after its record; Ctrl-C again ends them now")
            else:
                for process in running():
                    process.terminate()
                say("workers ended at once; a record under way is lost and runs again")
                break
        failing = sum(1 for process in processes if process.poll() not in (None, 0))
        if failing and not stop_asked:
            request_stop(folders)
            stop_asked = True
            say(f"{failing} worker(s) failed: the others stop after their record")
        if clock() >= next_report:
            next_report = clock() + report_s
            done = sum(records_done(folder) for folder in folders)
            hours = max(clock() - started, 1e-9) / 3600
            say(
                f"{len(running())} of {len(processes)} workers running, records done "
                f"{done} of {total}, about {done / hours:.0f} records an hour since this start"
            )
    for process in processes:
        process.wait()
    codes = [process.returncode for process in processes]
    failed = sum(1 for code in codes if code not in (0, None))
    seconds = clock() - started
    done = sum(records_done(folder) for folder in folders)
    return {
        "workers_started": len(processes),
        "workers_failed": failed,
        "stop_asked": stop_asked,
        "seconds": round(seconds),
        "records_done": done,
    }


def run(
    args,
    targets: Sequence[Target],
    *,
    popen: Callable[..., Any],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    say: Callable[[str], None],
) -> tuple[dict[str, object], int]:
    root = args.output
    folders = prepare(root, targets, args.workers)
    lock = Lock(root)
    lock.acquire()
    handles = []
    processes: list[Any] = []
    launch_error: BaseException | None = None
    try:
        for folder in folders:
            (folder / agent.STOP_FILE).unlink(missing_ok=True)  # one left by an earlier stop
        pending = [
            (folder, shard)
            for folder, shard in zip(folders, split(targets, args.workers), strict=True)
            if records_done(folder) < len(shard)
        ]
        say(f"starting {len(pending)} of {args.workers} workers on {len(targets)} records")
        try:
            for position, (folder, _) in enumerate(pending):
                if position:
                    sleep(STAGGER_S)
                log = open(folder / "run.log", "ab")  # noqa: SIM115 - closed below
                handles.append(log)
                processes.append(
                    popen(
                        worker_command(folder, args),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        env=worker_environment(),
                        **_process_options(),
                    )
                )
        except (OSError, KeyboardInterrupt) as exc:
            # The workers already started must not be left running with no one watching.
            launch_error = exc
            request_stop([folder for folder, _ in pending])
            say("start-up interrupted: the workers started stop after their record")
        outcome = supervise(
            processes,
            [folder for folder, _ in pending],
            sleep=sleep,
            clock=clock,
            say=say,
            total=sum(len(shard) for _, shard in pending),
            stop_asked=launch_error is not None,
        )
    finally:
        for handle in handles:
            handle.close()
        lock.release()
    if isinstance(launch_error, OSError):
        raise launch_error
    result = merge(root)
    result["driver"] = outcome
    return result, 1 if outcome["workers_failed"] else 0


# -- what the workers made --------------------------------------------------------------


def _shards_of(root: Path) -> tuple[list[Path], list[list[Target]]]:
    path = root / MANIFEST
    if not path.is_file():
        raise ValueError("this folder holds no split; run the driver on the targets first")
    workers = int(json.loads(path.read_text(encoding="utf-8"))["workers"])
    folders = [root / shard_name(index) for index in range(workers)]
    return folders, [agent.read_targets(folder / SHARD_SHEET) for folder in folders]


def status(root: Path) -> dict[str, object]:
    """Records done per worker and whether a driver is running. Reads only."""
    folders, shards = _shards_of(root)
    ledger: Counter[str] = Counter()
    for folder in folders:
        ledger.update(agent._read_json(folder / "ledger.json"))
    done = [records_done(folder) for folder in folders]
    result: dict[str, object] = {
        "driver_running": (root / LOCK).is_file(),
        "workers": len(folders),
        "records": sum(len(shard) for shard in shards),
        "records_done": sum(done),
        "records_done_per_worker": done,
        "workers_finished": sum(
            1 for count, shard in zip(done, shards, strict=True) if count >= len(shard)
        ),
        "gateway_calls": ledger["gateway_calls"],
        "gateway_input_tokens": ledger["gateway_input_tokens"],
    }
    waits = agent.mean_wait_ms(ledger)
    if waits:
        result["mean_wait_ms_per_request"] = waits
    return result


def merge(root: Path) -> dict[str, object]:
    """Write ROOT/answers.xlsx from every worker's cases, in the original order, and give
    the run summary of the whole: the agent's own, over the summed ledgers."""
    folders, shards = _shards_of(root)
    targets = interleave(shards)
    answers: dict[str, dict] = {}
    ledger: Counter[str] = Counter()
    for folder, shard in zip(folders, shards, strict=True):
        answers.update(agent._answers(folder, shard))
        ledger.update(agent._read_json(folder / "ledger.json"))
    agent.write_answers(root / "answers.xlsx", targets, answers)
    store = agent.Store(root)  # reads nothing of its own: ROOT has no ledger
    store.ledger = ledger
    return agent.run_summary(targets, answers, store)


# -- command line ----------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    running = commands.add_parser("run", help="deal the records out and run the workers")
    running.add_argument("targets", type=Path)
    running.add_argument("--output", type=Path, required=True)
    running.add_argument("--workers", type=int, required=True)
    running.add_argument("--limit", type=int, help="only the first N rows, as the agent's --limit")
    running.add_argument("--confirm-spend", action="store_true")
    running.add_argument("--max-views", type=int, default=agent.MAX_VIEWS)
    running.add_argument(
        "--max-input-tokens",
        type=int,
        default=agent.MAX_INPUT_TOKENS,
        help="the agent's cap per output folder, so per worker",
    )
    running.add_argument("--model", help="gateway model name; default AI_GATEWAY_MODEL")
    running.add_argument("--reasoning-effort", default=agent.REASONING_EFFORT)
    running.add_argument("--address-db", type=Path)
    running.add_argument("--geocode", action="store_true")
    for name, help_text in (
        ("status", "records done per worker (reads only)"),
        ("merge", "write ROOT/answers.xlsx and give the summed counts"),
    ):
        commands.add_parser(name, help=help_text).add_argument("root", type=Path)
    return parser


def main(
    argv: list[str] | None = None,
    *,
    popen: Callable[..., Any] = subprocess.Popen,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    code = 0

    def say(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    try:
        if args.command == "run":
            args.output = _outside_repository(args.output)
            if not 1 <= args.workers <= MAX_WORKERS:
                parser.error(f"--workers must be 1 to {MAX_WORKERS}")
            if not 1 <= args.max_views <= agent.MAX_VIEWS:
                parser.error(f"--max-views must be 1 to {agent.MAX_VIEWS}")
            targets = agent.read_targets(args.targets)
            if args.limit is not None:
                if args.limit < 1:
                    parser.error("--limit must be positive")
                targets = targets[: args.limit]
            if not targets:
                parser.error("no rows to work on")
            if args.workers > len(targets):
                parser.error("more workers than records")
            if args.confirm_spend:
                result, code = run(args, targets, popen=popen, sleep=sleep, clock=clock, say=say)
            else:
                result = plan(args, targets)
        else:
            result = (status if args.command == "status" else merge)(_outside_repository(args.root))
    except (agent.AgentError, OSError) as exc:
        parser.error(f"{type(exc).__name__}: {exc}")
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
