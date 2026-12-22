import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

from door_number_detector.core import street_agent as agent
from door_number_detector.core import street_driver as driver
from door_number_detector.core.street_agent import Target

LATITUDE, LONGITUDE = 41.0, -8.0
ANSWER = {
    "number": "4801",
    "sure": "sure",
    "decided_by": "pin on the building",
    "pin_misplaced": "no",
    "note": "synthetic",
    "evidence": "read",
    "views": [],
}


def targets(count, first=1):
    return [
        Target(f"c{number:04d}", LATITUDE + number / 1000, LONGITUDE - number / 1000)
        for number in range(first, first + count)
    ]


class World:
    """A fake clock, and fake workers that finish a number of sleeps after they start."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []
        self.processes = []
        self.commands = []
        self.interrupt_on = set()  # sleep numbers (1, 2, ...) that raise Ctrl-C
        self.lifetimes = {}  # worker number (0, 1, ...) -> sleeps it lives
        self.codes = {}  # worker number -> exit code at the end
        self.launch_error_at = None
        self.leaves_cases = True  # a worker that ends well leaves a case file per record
        self.ignores_stop = False  # a worker in the middle of a long record

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if len(self.sleeps) in self.interrupt_on:
            raise KeyboardInterrupt
        self.now += seconds
        for process in self.processes:
            process.age += 1

    def popen(self, command, **kwargs):
        number = len(self.processes)
        if self.launch_error_at == number:
            raise OSError("synthetic")
        self.commands.append((command, kwargs))
        process = FakeProcess(self, number, command)
        self.processes.append(process)
        return process


class FakeProcess:
    def __init__(self, world, number, command):
        self.world, self.number, self.age = world, number, 0
        self.folder = Path(command[command.index("--output") + 1])
        self.returncode = None
        self.terminated = False

    def finished(self):
        if self.terminated:
            return True
        # A worker that is asked to stop ends at its next sleep.
        asked = (self.folder / agent.STOP_FILE).exists() and self.age > 0
        return (asked and not self.world.ignores_stop) or self.age >= self.world.lifetimes.get(
            self.number, 2
        )

    def poll(self):
        if self.returncode is None and self.finished():
            self.returncode = -15 if self.terminated else self.world.codes.get(self.number, 0)
            if self.returncode == 0 and self.world.leaves_cases:
                self.work()
        return self.returncode

    def work(self):
        """What a worker leaves behind: a case file for each record it was given."""
        if (self.folder / agent.STOP_FILE).exists():
            return
        sheet = agent.read_targets(self.folder / driver.SHARD_SHEET)
        cases = self.folder / "cases"
        cases.mkdir(exist_ok=True)
        for target in sheet:
            (cases / f"{target.case}.json").write_text(json.dumps(ANSWER), encoding="utf-8")
        ledger = {"gateway_calls": len(sheet), "gateway_input_tokens": 100 * len(sheet)}
        (self.folder / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.poll()


class DriverTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.world = World()

    def main(self, *arguments, world=None):
        world = world or self.world
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                code = driver.main(
                    [str(argument) for argument in arguments],
                    popen=world.popen,
                    sleep=world.sleep,
                    clock=world.clock,
                )
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def sheet(self, count, name="targets.xlsx"):
        path = self.root / name
        driver.write_shard(path, targets(count))
        return path


class SplitTests(DriverTestCase):
    def test_round_robin_keeps_every_record_once_and_the_original_order_comes_back(self):
        records = targets(10)

        shards = driver.split(records, 3)

        self.assertEqual([len(shard) for shard in shards], [4, 3, 3])
        self.assertEqual([t.case for t in shards[0]], ["c0001", "c0004", "c0007", "c0010"])
        self.assertEqual(driver.interleave(shards), records)

    def test_a_shard_sheet_reads_back_with_the_same_ids_and_exact_coordinates(self):
        records = [Target("c0007", 41.123456789012, -8.987654321098), Target("b-2", 40.5, -7.25)]

        driver.write_shard(self.root / "shard.xlsx", records)

        self.assertEqual(agent.read_targets(self.root / "shard.xlsx"), records)

    def test_the_digest_changes_with_the_order_the_ids_and_the_coordinates(self):
        records = targets(3)
        moved = [*records[:2], Target("c0003", records[2].latitude + 1e-9, records[2].longitude)]

        digests = {
            driver.digest(records),
            driver.digest(records[::-1]),
            driver.digest(moved),
            driver.digest(records[:2]),
        }

        self.assertEqual(len(digests), 4)
        self.assertEqual(driver.digest(records), driver.digest(list(records)))


class PrepareTests(DriverTestCase):
    def test_a_second_preparation_of_the_same_split_changes_nothing(self):
        root = self.root / "out"
        folders = driver.prepare(root, targets(5), 2)
        sheets = [folder / driver.SHARD_SHEET for folder in folders]
        before = [sheet.stat().st_mtime_ns for sheet in sheets]

        again = driver.prepare(root, targets(5), 2)

        self.assertEqual(again, folders)
        self.assertEqual([sheet.stat().st_mtime_ns for sheet in sheets], before)
        self.assertEqual([len(agent.read_targets(sheet)) for sheet in sheets], [3, 2])

    def test_other_targets_or_another_number_of_workers_are_refused(self):
        root = self.root / "out"
        driver.prepare(root, targets(5), 2)

        for records, workers in ((targets(5), 3), (targets(6), 2), (targets(5, first=2), 2)):
            with self.subTest(records=len(records), workers=workers):
                with self.assertRaisesRegex(ValueError, "other targets or another number"):
                    driver.prepare(root, records, workers)

    def test_a_changed_shard_sheet_is_refused(self):
        root = self.root / "out"
        folders = driver.prepare(root, targets(4), 2)
        driver.write_shard(folders[0] / driver.SHARD_SHEET, targets(1, first=50))

        with self.assertRaisesRegex(ValueError, "does not match"):
            driver.prepare(root, targets(4), 2)


class CommandTests(DriverTestCase):
    def args(self, **options):
        values = {
            "max_views": agent.MAX_VIEWS,
            "max_input_tokens": 1_000_000,
            "reasoning_effort": agent.REASONING_EFFORT,
            "model": None,
            "address_db": None,
            "geocode": False,
        }
        return mock.Mock(**(values | options))

    def test_a_worker_is_the_agents_run_on_its_own_shard_and_folder(self):
        folder = self.root / "shard-001"

        command = driver.worker_command(folder, self.args())

        self.assertEqual(command[1:4], ["-m", "door_number_detector.core.street_agent", "run"])
        self.assertEqual(command[4], str(folder / driver.SHARD_SHEET))
        self.assertEqual(command[command.index("--output") + 1], str(folder))
        self.assertIn("--confirm-spend", command)
        self.assertEqual(command[command.index("--max-input-tokens") + 1], "1000000")
        self.assertEqual(command[command.index("--max-views") + 1], str(agent.MAX_VIEWS))
        for optional in ("--model", "--address-db", "--geocode"):
            self.assertNotIn(optional, command)

    def test_the_real_agent_accepts_the_command_and_reads_the_shard(self):
        folder = self.root / "shard-001"
        folder.mkdir()
        driver.write_shard(folder / driver.SHARD_SHEET, targets(3))
        options = {"model": "synthetic", "address_db": Path("a.db"), "geocode": True}
        command = driver.worker_command(folder, self.args(**options))

        parsed = agent._parser().parse_args(command[3:])

        self.assertEqual(parsed.command, "run")
        self.assertTrue(parsed.confirm_spend)
        self.assertEqual(parsed.max_input_tokens, 1_000_000)
        self.assertEqual(parsed.model, "synthetic")
        # The same command without the spend flag only prints what it would do.
        output = io.StringIO()
        preview = [part for part in command[3:] if part != "--confirm-spend"]
        with contextlib.redirect_stdout(output):
            self.assertEqual(agent.main(preview[: preview.index("--max-views")]), 0)
        self.assertEqual(json.loads(output.getvalue())["records_still_to_do"], 3)

    def test_the_optional_settings_are_passed_through(self):
        options = {"model": "synthetic", "address_db": Path("a.db"), "geocode": True}

        command = driver.worker_command(self.root, self.args(**options))

        self.assertEqual(command[command.index("--model") + 1], "synthetic")
        self.assertEqual(command[command.index("--address-db") + 1], "a.db")
        self.assertIn("--geocode", command)

    def test_the_worker_finds_this_checkout_before_anything_else_on_the_path(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": "elsewhere"}):
            path = driver.worker_environment()["PYTHONPATH"].split(os.pathsep)

        self.assertEqual(path, [str(driver.SRC), "elsewhere"])
        self.assertTrue((driver.SRC / "door_number_detector" / "core").is_dir())


class LockTests(DriverTestCase):
    def test_a_second_driver_is_refused_and_the_lock_is_released(self):
        first = driver.Lock(self.root)
        first.acquire()

        with mock.patch.object(driver.Lock, "_alive", return_value=True):
            with self.assertRaisesRegex(ValueError, "another driver"):
                driver.Lock(self.root).acquire()
        first.release()
        driver.Lock(self.root).acquire()  # free again

    @unittest.skipUnless(os.name == "posix", "a dead driver is recognised on POSIX only")
    def test_a_lock_left_by_a_driver_that_is_gone_is_taken_over(self):
        (self.root / driver.LOCK).write_text("999999", encoding="utf-8")

        with mock.patch.object(driver.Lock, "_alive", return_value=False):
            driver.Lock(self.root).acquire()

        self.assertEqual((self.root / driver.LOCK).read_text(encoding="utf-8"), str(os.getpid()))


class SuperviseTests(DriverTestCase):
    def folders(self, count):
        folders = [self.root / driver.shard_name(index) for index in range(count)]
        for folder in folders:
            folder.mkdir()
        return folders

    def supervise(self, count, **options):
        self.world.leaves_cases = False
        folders = self.folders(count)
        for number, folder in enumerate(folders):
            command = ["python", "--output", str(folder)]
            self.world.processes.append(FakeProcess(self.world, number, command))
        messages = []
        outcome = driver.supervise(
            self.world.processes,
            folders,
            sleep=self.world.sleep,
            clock=self.world.clock,
            say=messages.append,
            total=count * 3,
            poll_s=10,
            report_s=20,
            **options,
        )
        return outcome, messages, folders

    def test_workers_that_finish_end_the_wait_with_no_stop_asked(self):
        outcome, _, folders = self.supervise(3)

        self.assertEqual(outcome["workers_failed"], 0)
        self.assertFalse(outcome["stop_asked"])
        self.assertFalse(any((folder / agent.STOP_FILE).exists() for folder in folders))

    def test_a_failing_worker_asks_the_others_to_stop(self):
        self.world.lifetimes = {0: 1, 1: 50, 2: 50}
        self.world.codes = {0: 1}

        outcome, messages, folders = self.supervise(3)

        self.assertEqual(outcome["workers_failed"], 1)
        self.assertTrue(outcome["stop_asked"])
        self.assertTrue(all((folder / agent.STOP_FILE).exists() for folder in folders))
        self.assertTrue(any("1 worker(s) failed" in message for message in messages))
        self.assertLess(self.world.now, 100)  # the others did not run their 50 sleeps

    def test_one_ctrl_c_asks_for_a_stop_and_waits_for_the_workers(self):
        self.world.lifetimes = {0: 50, 1: 50}
        self.world.interrupt_on = {2}

        outcome, messages, folders = self.supervise(2)

        self.assertTrue(outcome["stop_asked"])
        self.assertTrue(all((folder / agent.STOP_FILE).exists() for folder in folders))
        self.assertFalse(any(process.terminated for process in self.world.processes))
        self.assertTrue(any("stop asked" in message for message in messages))

    def test_a_second_ctrl_c_ends_the_workers_at_once(self):
        self.world.lifetimes = {0: 500, 1: 500}
        self.world.ignores_stop = True
        self.world.interrupt_on = {2, 3}

        outcome, messages, _ = self.supervise(2)

        self.assertTrue(all(process.terminated for process in self.world.processes))
        self.assertEqual(outcome["workers_failed"], 2)
        self.assertTrue(any("ended at once" in message for message in messages))

    def test_progress_lines_hold_counts_only(self):
        self.world.lifetimes = {0: 6, 1: 6}

        _, messages, _ = self.supervise(2)

        reports = [message for message in messages if "workers running" in message]
        self.assertTrue(reports)
        self.assertRegex(reports[0], r"^\d+ of 2 workers running, records done \d+ of 6, about")


class RunTests(DriverTestCase):
    def run_args(self, count, workers, *extra, name="out", confirm=True):
        arguments = [
            "run",
            self.sheet(count),
            "--output",
            self.root / name,
            "--workers",
            workers,
        ]
        return [*arguments, *(["--confirm-spend"] if confirm else []), *extra]

    def test_a_limit_takes_the_first_rows_only(self):
        code, output, errors = self.main(*self.run_args(10, 2, "--limit", 5))

        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["records"], 5)
        shards = [
            [
                t.case
                for t in agent.read_targets(
                    self.root / "out" / driver.shard_name(n) / driver.SHARD_SHEET
                )
            ]
            for n in range(2)
        ]
        self.assertEqual(shards, [["c0001", "c0003", "c0005"], ["c0002", "c0004"]])

    def test_a_limit_is_a_positive_number_and_a_larger_one_takes_all_the_rows(self):
        code, _, errors = self.main(*self.run_args(4, 2, "--limit", 0, confirm=False))
        self.assertEqual(code, 2)
        self.assertIn("--limit must be positive", errors)

        code, output, errors = self.main(*self.run_args(4, 2, "--limit", 99, confirm=False))
        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["records"], 4)

    def test_the_same_folder_with_another_limit_is_another_split(self):
        self.main(*self.run_args(8, 2, "--limit", 4))

        code, _, errors = self.main(*self.run_args(8, 2, "--limit", 6, confirm=False))

        self.assertEqual(code, 2)
        self.assertIn("other targets or another number", errors)

    def test_without_confirmation_it_prints_the_plan_and_writes_and_starts_nothing(self):
        code, output, errors = self.main(*self.run_args(10, 4, confirm=False))

        self.assertEqual(code, 0, errors)
        plan = json.loads(output)
        self.assertEqual((plan["workers"], plan["records"]), (4, 10))
        self.assertEqual(plan["records_still_to_do"], 10)
        self.assertEqual(plan["records_per_worker"], {"fewest": 2, "most": 3})
        self.assertEqual(plan["max_input_tokens_in_all"], 4 * agent.MAX_INPUT_TOKENS)
        self.assertTrue(plan["confirmation_required"])
        self.assertFalse((self.root / "out").exists())
        self.assertEqual(self.world.commands, [])
        self.assertNotIn("41.", output)  # no coordinate

    def test_the_plan_counts_what_is_already_done(self):
        self.main(*self.run_args(6, 2))
        code, output, errors = self.main(*self.run_args(6, 2, confirm=False))

        self.assertEqual(code, 0, errors)
        self.assertEqual(json.loads(output)["records_still_to_do"], 0)
        self.assertEqual(json.loads(output)["workers_with_records_to_do"], 0)

    def test_a_run_deals_the_records_out_and_merges_the_answers_in_the_original_order(self):
        (self.root / "out" / "shard-002").mkdir(parents=True)
        (self.root / "out" / "shard-002" / agent.STOP_FILE).write_text("", encoding="utf-8")

        code, output, errors = self.main(*self.run_args(7, 3, "--max-input-tokens", 500_000))

        self.assertEqual(code, 0, errors)
        self.assertEqual(len(self.world.commands), 3)
        self.assertEqual(self.world.sleeps[:2], [driver.STAGGER_S] * 2)
        for number, (command, kwargs) in enumerate(self.world.commands):
            folder = self.root / "out" / driver.shard_name(number)
            self.assertEqual(command[command.index("--output") + 1], str(folder))
            self.assertEqual(command[command.index("--max-input-tokens") + 1], "500000")
            self.assertEqual(kwargs["stdin"], driver.subprocess.DEVNULL)
            self.assertIn(str(driver.SRC), kwargs["env"]["PYTHONPATH"])
            self.assertTrue((folder / "run.log").is_file())
        # An earlier stop does not stop this run, and the lock is gone.
        self.assertFalse((self.root / "out" / "shard-002" / agent.STOP_FILE).exists())
        self.assertFalse((self.root / "out" / driver.LOCK).exists())
        summary = json.loads(output)
        self.assertEqual((summary["records"], summary["records_done"]), (7, 7))
        self.assertEqual(summary["driver"]["workers_failed"], 0)
        self.assertEqual(summary["paid_requests"]["gateway_calls"], 7)
        sheet = load_workbook(self.root / "out" / "answers.xlsx")["rows"]
        ids = [row[0].value for row in sheet.iter_rows(min_row=2)]
        self.assertEqual(ids, [f"c{number:04d}" for number in range(1, 8)])

    def test_run_again_starts_only_the_workers_that_have_records_left(self):
        self.main(*self.run_args(6, 3))
        (self.root / "out" / "shard-002" / "cases" / "c0002.json").unlink()
        self.world = World()

        code, _, errors = self.main(*self.run_args(6, 3))

        self.assertEqual(code, 0, errors)
        self.assertEqual(len(self.world.commands), 1)
        command = self.world.commands[0][0]
        self.assertEqual(
            command[command.index("--output") + 1], str(self.root / "out" / "shard-002")
        )

    def test_a_failing_worker_makes_the_run_fail_and_stops_the_others(self):
        self.world.lifetimes = {0: 1, 1: 50, 2: 50}
        self.world.codes = {0: 1}

        code, output, _ = self.main(*self.run_args(6, 3))

        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["driver"]["workers_failed"], 1)
        self.assertTrue((self.root / "out" / "shard-002" / agent.STOP_FILE).exists())
        self.assertFalse((self.root / "out" / driver.LOCK).exists())

    def test_a_worker_that_cannot_start_stops_the_ones_that_did(self):
        self.world.launch_error_at = 1

        code, _, errors = self.main(*self.run_args(6, 3))

        self.assertEqual(code, 2)
        self.assertIn("OSError", errors)
        self.assertEqual(len(self.world.commands), 1)
        self.assertTrue((self.root / "out" / "shard-001" / agent.STOP_FILE).exists())
        self.assertFalse((self.root / "out" / driver.LOCK).exists())

    def test_a_second_driver_on_the_same_folder_starts_nothing(self):
        arguments = self.run_args(4, 2)
        driver.prepare(self.root / "out", agent.read_targets(Path(arguments[1])), 2)
        (self.root / "out" / driver.LOCK).write_text(str(os.getpid()), encoding="utf-8")

        code, _, errors = self.main(*arguments)

        self.assertEqual(code, 2)
        self.assertIn("another driver", errors)
        self.assertEqual(self.world.commands, [])

    def test_refusals(self):
        sheet = self.sheet(3)
        inside = Path(driver.__file__).resolve().parents[3] / "data" / "split"
        for name, arguments, message in (
            ("no workers", ["--output", self.root / "o", "--workers", 0], "--workers must be"),
            ("too many", ["--output", self.root / "o", "--workers", 99], "--workers must be"),
            ("more than records", ["--output", self.root / "o", "--workers", 4], "more workers"),
            (
                "inside the repository",
                ["--output", inside, "--workers", 2],
                "outside the repository",
            ),
            (
                "other split",
                ["--output", self.root / "p", "--workers", 2, "--max-views", 99],
                "--max-views must be",
            ),
        ):
            with self.subTest(name):
                code, _, errors = self.main("run", sheet, *arguments)
                self.assertEqual(code, 2)
                self.assertIn(message, errors)
        self.assertEqual(self.world.commands, [])

    def test_a_split_of_other_targets_is_refused_even_for_the_plan(self):
        self.main(*self.run_args(6, 2))

        code, _, errors = self.main(*self.run_args(6, 3, confirm=False))

        self.assertEqual(code, 2)
        self.assertIn("other targets or another number", errors)


class StatusMergeTests(DriverTestCase):
    def prepared(self):
        root = self.root / "out"
        folders = driver.prepare(root, targets(5), 2)
        return root, folders

    def test_status_counts_records_per_worker_and_reads_only(self):
        root, folders = self.prepared()
        (folders[0] / "cases").mkdir()
        for case in ("c0001", "c0003"):
            (folders[0] / "cases" / f"{case}.json").write_text("{}", encoding="utf-8")
        (folders[1] / "ledger.json").write_text(
            json.dumps({"gateway_calls": 4, "gateway_input_tokens": 900}), encoding="utf-8"
        )
        (root / driver.LOCK).write_text("1", encoding="utf-8")
        before = sorted(path.name for path in root.rglob("*"))

        code, output, errors = self.main("status", root)

        self.assertEqual(code, 0, errors)
        status = json.loads(output)
        self.assertEqual(status["records_done_per_worker"], [2, 0])
        self.assertEqual((status["records"], status["records_done"]), (5, 2))
        self.assertEqual(status["workers_finished"], 0)
        self.assertEqual(status["gateway_input_tokens"], 900)
        self.assertTrue(status["driver_running"])
        self.assertEqual(sorted(path.name for path in root.rglob("*")), before)

    def test_status_and_merge_give_the_mean_wait_of_each_service(self):
        root, folders = self.prepared()
        waits = {
            "gateway_calls": 5,
            "gateway_wait_ms": 10_000,
            "aerial_maps": 4,
            "aerial_maps_wait_ms": 1_200,
        }
        for folder in folders:
            (folder / "ledger.json").write_text(json.dumps(waits), encoding="utf-8")

        _, status_output, _ = self.main("status", root)
        _, merge_output, _ = self.main("merge", root)

        for output in (status_output, merge_output):
            self.assertEqual(
                json.loads(output)["mean_wait_ms_per_request"], {"gateway": 2000, "aerial": 300}
            )

    def test_merge_sums_the_ledgers_and_keeps_the_original_order(self):
        root, folders = self.prepared()
        for folder, case in ((folders[1], "c0002"), (folders[0], "c0003"), (folders[0], "c0001")):
            (folder / "cases").mkdir(exist_ok=True)
            (folder / "cases" / f"{case}.json").write_text(json.dumps(ANSWER), encoding="utf-8")
        split_tokens = {
            "gateway_calls": 2,
            "gateway_input_tokens": 1000,
            "gateway_cache_read_tokens": 600,
            "gateway_cache_written_tokens": 300,
            "gateway_uncached_input_tokens": 100,
        }
        for folder in folders:
            (folder / "ledger.json").write_text(json.dumps(split_tokens), encoding="utf-8")

        code, output, errors = self.main("merge", root)

        self.assertEqual(code, 0, errors)
        summary = json.loads(output)
        self.assertEqual((summary["records"], summary["records_done"]), (5, 3))
        self.assertEqual(summary["input_tokens_by_cache"]["gross"], 2000)
        self.assertEqual(summary["input_tokens_by_cache"]["read_share"], 0.6)
        ids = [
            row[0].value
            for row in load_workbook(root / "answers.xlsx")["rows"].iter_rows(min_row=2)
        ]
        self.assertEqual(ids, ["c0001", "c0002", "c0003"])
        self.assertNotIn("4801", output)

    def test_a_folder_that_was_never_split_is_an_error(self):
        code, _, errors = self.main("status", self.root)

        self.assertEqual(code, 2)
        self.assertIn("no split", errors)


if __name__ == "__main__":
    unittest.main()
