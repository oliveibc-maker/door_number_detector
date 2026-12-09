import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

from door_number_detector.core import eval_extract


def base_dev():
    return pd.DataFrame(
        {
            "ID_RUA": [10, 10],
            "NOME_COMPLETO_PORTA": ["12", "14"],
            "LATITUDE": [38.7, 38.71],
            "LONGITUDE": [-9.1, -9.11],
            "SOURCE_EXPECTED": ["x", "y"],
            "MANUAL_CATEGORY": ["visible", "visible"],
        }
    )


def street(labels, start=0.0):
    return pd.DataFrame(
        {
            "NOME_COMPLETO_PORTA": labels,
            "LATITUDE": [39.0 + start + index / 1000 for index in range(len(labels))],
            "LONGITUDE": [-8.0] * len(labels),
        }
    )


class FakeCursor:
    """Answers the discovery queries like SQL Server; like pyodbc, has no extra attributes."""

    __slots__ = (
        "metadata",
        "bounds",
        "histogram",
        "sample",
        "streets",
        "seek_error",
        "calls",
        "rows",
    )

    def __init__(self, *, metadata, bounds, histogram, sample, streets, seek_error=None):
        self.seek_error = seek_error
        self.metadata = metadata
        self.bounds = bounds
        self.histogram = histogram
        self.sample = sample
        self.streets = sorted(streets)
        self.calls = []
        self.rows = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "sys.indexes" in query:
            self.rows = [self.metadata] if self.metadata is not None else []
        elif "MIN(ID_RUA)" in query:
            self.rows = [self.bounds]
        elif "SHOW_STATISTICS" in query:
            if self.histogram is None:
                raise RuntimeError("statistics are not readable")
            self.rows = list(self.histogram)
        elif "TABLESAMPLE" in query:
            if self.sample is None:
                raise RuntimeError("sampling is not allowed")
            excluded = set(params or [])
            self.rows = [(item,) for item in self.sample if item not in excluded]
        elif "p.ID_RUA >= ?" in query:
            if self.seek_error is not None:
                raise self.seek_error
            target, maximum, *excluded = params
            following = [
                item for item in self.streets if target <= item <= maximum and item not in excluded
            ]
            self.rows = [(following[0],)] if following else []
        elif "p.ID_RUA > ?" in query:
            top, anchor, *excluded = params
            following = [item for item in self.streets if item > anchor and item not in excluded]
            self.rows = [(item,) for item in following[:top]]
        else:
            self.rows = []

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(
        self,
        *,
        metadata=("int", 0, "ix_rua"),
        bounds=(1, 100000),
        histogram=None,
        sample=None,
        streets=(),
        seek_error=None,
    ):
        self.fake_cursor = FakeCursor(
            metadata=metadata,
            bounds=bounds,
            histogram=histogram,
            sample=sample,
            streets=streets,
            seek_error=seek_error,
        )

    def cursor(self):
        return self.fake_cursor


class FakeSource:
    def __init__(self, streets):
        self.streets = streets
        self.queried = []

    def __call__(self, street_id):
        self.queried.append(street_id)
        if street_id not in self.streets:
            raise ValueError("No rows found")
        return self.streets[street_id]


class EvalExtractTests(unittest.TestCase):
    def test_auto_street_discovery_requires_a_leading_integer_index(self):
        no_index = FakeConnection(metadata=None)
        with self.assertRaisesRegex(eval_extract.ExtractError, "first key"):
            eval_extract.discover_indexed_streets(no_index, excluded_ids=[], count=1)
        self.assertEqual(len(no_index.fake_cursor.calls), 2)

        for metadata in (("varchar", 0, "ix"), ("numeric", 2, "ix")):
            with (
                self.subTest(metadata=metadata),
                self.assertRaisesRegex(eval_extract.ExtractError, "non-integer"),
            ):
                eval_extract.discover_indexed_streets(
                    FakeConnection(metadata=metadata), excluded_ids=[], count=1
                )

    def test_numeric_keys_without_decimals_are_integers(self):
        connection = FakeConnection(metadata=("numeric", 0, "ix_rua"), streets=range(1000, 1060))

        ids = eval_extract.discover_indexed_streets(connection, excluded_ids=[], count=50)

        self.assertEqual(len(set(ids)), 50)

    def test_auto_street_discovery_uses_one_bounded_seek_per_target(self):
        connection = FakeConnection(streets=range(1000, 1060))

        ids = eval_extract.discover_indexed_streets(
            connection, excluded_ids=["10", "11"], count=50, seed=7
        )

        self.assertEqual(len(set(ids)), 50)
        calls = connection.fake_cursor.calls
        seeks = [params for query, params in calls if "p.ID_RUA >= ?" in query]
        self.assertLessEqual(len(seeks), eval_extract.AUTO_TARGET_SEEKS)
        self.assertTrue(all(len(params) == 2 + 2 for params in seeks))
        self.assertIn("READ UNCOMMITTED", calls[0][0])
        self.assertIn("READ COMMITTED;", calls[-1][0])

    def test_failing_seeks_report_the_step_and_sqlstate_only(self):
        class OperationalError(Exception):
            pass

        error = OperationalError("HYT00", "[HYT00] timeout on server-name")
        connection = FakeConnection(streets=range(1000, 1060), seek_error=error)

        with self.assertRaises(eval_extract.ExtractError) as raised:
            eval_extract.discover_indexed_streets(connection, excluded_ids=[], count=50)

        self.assertEqual(str(raised.exception), "street seeks: OperationalError HYT00")

    def test_histogram_spreads_targets_like_the_street_ids(self):
        # 100 streets in 10000-10099 and three far above: uniform targets would mostly
        # hit the three, the histogram puts most targets among the hundred.
        streets = [*range(10000, 10100), 90000000, 90000001, 90000002]
        histogram = [
            (10000, 0, 5, 0, 0),
            (10099, 490, 5, 98, 5),
            (90000000, 0, 5, 0, 0),
            (90000002, 5, 5, 1, 5),
        ]
        connection = FakeConnection(bounds=(10000, 90000002), histogram=histogram, streets=streets)

        ids = eval_extract.discover_indexed_streets(connection, excluded_ids=[], count=60)

        self.assertEqual(len(set(ids)), 60)
        queries = [call[0] for call in connection.fake_cursor.calls]
        self.assertTrue(any("SHOW_STATISTICS" in query for query in queries))
        self.assertFalse(any("p.ID_RUA > ?" in query for query in queries))

    def test_sparse_ids_without_statistics_use_a_page_sample(self):
        streets = [*range(10000, 10100), 90000000, 90000001, 90000002]
        connection = FakeConnection(bounds=(10000, 90000002), sample=streets[::2], streets=streets)

        ids = eval_extract.discover_indexed_streets(connection, excluded_ids=[], count=50)

        self.assertEqual(len(set(ids)), 50)
        queries = [call[0] for call in connection.fake_cursor.calls]
        self.assertTrue(any("TABLESAMPLE SYSTEM (2000 ROWS)" in query for query in queries))
        self.assertFalse(any("p.ID_RUA > ?" in query for query in queries))

    def test_without_statistics_or_sampling_streets_follow_found_and_lowest_ids(self):
        streets = [*range(10000, 10100), 90000000, 90000001, 90000002]
        connection = FakeConnection(bounds=(10000, 90000002), streets=streets)

        ids = eval_extract.discover_indexed_streets(connection, excluded_ids=[], count=60)

        self.assertEqual(len(set(ids)), 60)
        follow = [call for call in connection.fake_cursor.calls if "p.ID_RUA > ?" in call[0]]
        self.assertEqual(follow[-1][1][1], 9999)
        self.assertTrue(all(len(params) == 2 for _, params in follow))

    def test_too_few_streets_is_reported_with_a_printable_message(self):
        connection = FakeConnection(streets=range(1000, 1010))

        with self.assertRaisesRegex(eval_extract.ExtractError, "found 10 distinct streets"):
            eval_extract.discover_indexed_streets(connection, excluded_ids=[], count=60)

    def test_base_rows_stay_first_and_new_rows_are_capped_per_street(self):
        source = FakeSource(
            {
                "20": street(["1", "3", "5", "SN", "7 A 9"]),
                "30": street(["2", "4"], start=1),
                "40": street(["6", "8", "10"], start=2),
            }
        )

        dev, holdout, counts = eval_extract.build_workbooks(
            base_dev=base_dev(),
            dev_streets=["20", "30", "99"],
            holdout_streets=["40"],
            query=source,
            rows_per_street=2,
        )

        self.assertEqual(dev["NOME_COMPLETO_PORTA"].tolist()[:2], ["12", "14"])
        self.assertEqual(dev["MANUAL_CATEGORY"].tolist()[:2], ["visible", "visible"])
        self.assertEqual(len(dev), 6)
        self.assertEqual(set(dev["MANUAL_CATEGORY"].iloc[2:]), {""})
        self.assertEqual(len(holdout), 2)
        self.assertEqual(set(holdout["ID_RUA"]), {"40"})
        self.assertEqual(counts["streets_without_rows"], 1)
        self.assertEqual(counts["rows_without_single_number"], 2)
        self.assertEqual(list(dev.columns), eval_extract._COLUMNS)

    def test_streets_whose_query_fails_are_counted_and_skipped(self):
        def query(street_id):
            if street_id == "20":
                raise RuntimeError("timeout")
            return street(["2", "4"], start=1)

        dev, _, counts = eval_extract.build_workbooks(
            base_dev=base_dev(), dev_streets=["20", "30"], holdout_streets=["40"], query=query
        )

        self.assertEqual(counts["streets_failed"], 1)
        self.assertEqual(len(dev), 4)

    def test_rows_already_in_base_are_not_duplicated(self):
        base = base_dev()
        copy = base[["NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]].iloc[[0]]
        source = FakeSource({"10": copy})

        dev, _, counts = eval_extract.build_workbooks(
            base_dev=base, dev_streets=["10"], holdout_streets=[], query=source
        )

        self.assertEqual(len(dev), 2)
        self.assertEqual(counts["rows_already_in_base"], 1)

    def test_holdout_must_not_share_streets_with_dev_or_base(self):
        source = FakeSource({})
        for dev_streets, holdout_streets in ((["20"], ["20"]), ([], ["10"])):
            with self.subTest(holdout=holdout_streets):
                with self.assertRaisesRegex(ValueError, "must not"):
                    eval_extract.build_workbooks(
                        base_dev=base_dev(),
                        dev_streets=dev_streets,
                        holdout_streets=holdout_streets,
                        query=source,
                    )
        self.assertEqual(source.queried, [])

    def run_main(self, root, *extra):
        workbook = root / "base.xlsx"
        base_dev().to_excel(workbook, index=False)
        output = StringIO()
        with redirect_stdout(output):
            code = eval_extract.main(
                [
                    "--base-dev",
                    str(workbook),
                    "--dev-streets",
                    "20",
                    "--holdout-streets",
                    "40",
                    "--output-dir",
                    str(root / "eval"),
                    *extra,
                ]
            )
        return code, output.getvalue()

    def test_preview_makes_no_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(eval_extract, "Config") as config,
                patch.object(eval_extract, "query_sqlserver") as query,
            ):
                code, output = self.run_main(Path(directory))

        self.assertEqual(code, 0)
        config.assert_not_called()
        query.assert_not_called()
        self.assertEqual(json.loads(output)["queries"], 2)

    def test_auto_preview_does_not_connect_or_query(self):
        with tempfile.TemporaryDirectory() as directory:
            workbook = Path(directory) / "base.xlsx"
            base_dev().to_excel(workbook, index=False)
            output = StringIO()
            with (
                patch.object(eval_extract, "connect_sqlserver") as connect,
                patch.object(eval_extract, "discover_indexed_streets") as discover,
                redirect_stdout(output),
            ):
                code = eval_extract.main(
                    [
                        "--base-dev",
                        str(workbook),
                        "--auto-streets",
                        "--output-dir",
                        str(Path(directory) / "eval"),
                    ]
                )

        self.assertEqual(code, 0)
        connect.assert_not_called()
        discover.assert_not_called()
        summary = json.loads(output.getvalue())
        self.assertEqual(summary["dev_streets"], 50)
        self.assertEqual(summary["holdout_streets"], 10)
        self.assertEqual(summary["max_indexed_seeks"], eval_extract.AUTO_TARGET_SEEKS)

    def test_confirmed_auto_mode_writes_capped_non_overlapping_workbooks(self):
        streets = [str(value) for value in range(100, 160)]
        connection = Mock()
        query_rows = street([str(value) for value in range(1, 6)])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workbook = root / "base.xlsx"
            base_dev().to_excel(workbook, index=False)
            output = StringIO()
            with (
                patch.object(eval_extract, "Config"),
                patch.object(eval_extract, "connect_sqlserver", return_value=connection),
                patch.object(eval_extract, "discover_indexed_streets", return_value=streets),
                patch.object(eval_extract, "query_sqlserver", return_value=query_rows) as query,
                redirect_stdout(output),
            ):
                code = eval_extract.main(
                    [
                        "--base-dev",
                        str(workbook),
                        "--auto-streets",
                        "--output-dir",
                        str(root / "eval"),
                        "--confirm-query",
                    ]
                )
            dev = pd.read_excel(root / "eval" / "dev.xlsx", dtype={"NOME_COMPLETO_PORTA": str})
            holdout = pd.read_excel(root / "eval" / "holdout.xlsx")

        self.assertEqual(code, 0)
        self.assertEqual(len(dev), 200)
        self.assertEqual(len(holdout), 50)
        self.assertTrue(set(dev["ID_RUA"].iloc[17:].map(str)) <= set(streets[:50]))
        self.assertEqual(set(holdout["ID_RUA"].map(str)), set(streets[50:]))
        self.assertNotIn("4821", output.getvalue())
        self.assertEqual(query.call_count, 60)
        self.assertTrue(all(call.kwargs["row_limit"] == 100 for call in query.call_args_list))
        connection.close.assert_called_once()

    def test_selection_errors_print_their_message_and_blank_base_ids_are_ignored(self):
        failure = eval_extract.ExtractError("found 3 distinct streets with uniform sampling")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workbook = root / "base.xlsx"
            base = base_dev()
            base.loc[1, "ID_RUA"] = None
            base.to_excel(workbook, index=False)
            error = StringIO()
            with (
                patch.object(eval_extract, "Config"),
                patch.object(eval_extract, "connect_sqlserver", return_value=Mock()),
                patch.object(
                    eval_extract, "discover_indexed_streets", side_effect=failure
                ) as discover,
                redirect_stderr(error),
                self.assertRaises(SystemExit),
            ):
                eval_extract.main(
                    [
                        "--base-dev",
                        str(workbook),
                        "--auto-streets",
                        "--output-dir",
                        str(root / "eval"),
                        "--confirm-query",
                    ]
                )

        self.assertIn("found 3 distinct streets", error.getvalue())
        self.assertEqual(discover.call_args.kwargs["excluded_ids"], {"10"})

    def test_confirmed_run_writes_workbooks_with_counts_only_output(self):
        source = FakeSource({"20": street(["4821"]), "40": street(["9137"], start=1)})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(eval_extract, "Config"),
                patch.object(eval_extract, "connect_sqlserver", return_value=Mock()),
                patch.object(
                    eval_extract,
                    "query_sqlserver",
                    side_effect=lambda _, s, __, **kwargs: source(s),
                ),
            ):
                code, output = self.run_main(root, "--confirm-query")
            dev = pd.read_excel(root / "eval" / "dev.xlsx", dtype={"NOME_COMPLETO_PORTA": str})
            holdout = pd.read_excel(root / "eval" / "holdout.xlsx")

        self.assertEqual(code, 0)
        self.assertNotIn("4821", output)
        self.assertEqual(json.loads(output)["dev_rows"], 3)
        self.assertEqual(dev["NOME_COMPLETO_PORTA"].tolist(), ["12", "14", "4821"])
        self.assertEqual(len(holdout), 1)
        self.assertEqual(source.queried, ["20", "40"])

    def test_a_record_has_no_number_when_its_label_holds_no_digit(self):
        for label in ("Rua Teste Alfa", "", None, float("nan"), "S/N"):
            self.assertTrue(eval_extract._no_number(label), label)
        for label in ("Rua Teste Alfa 12", "12", "Rua 25 de Abril", "7A", "Rua Teste 5-7"):
            self.assertFalse(eval_extract._no_number(label), label)

    @staticmethod
    def draw(streets, with_number=1, first=0.0):
        """One random-page draw: per street one record without a number and `with_number`
        with one, as the cursor returns them (ID_RUA, label, LAT, LON)."""
        rows = []
        for index, street in enumerate(streets):
            for label in ["Rua Teste Alfa"] + ["Rua Teste Alfa 12"] * with_number:
                rows.append((street, label, 39.0 + first + index / 1000, -8.0 - len(rows) / 1e5))
        return rows

    def random_connection(self, *draws):
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchall.side_effect = list(draws)
        return connection, cursor

    def test_random_pages_give_records_without_a_number_a_few_per_street(self):
        streets = [100 + value for value in range(300)]
        connection, cursor = self.random_connection(self.draw(streets))

        dev, holdout, counts = eval_extract.sample_no_number_records(
            connection, dev_rows=200, holdout_rows=50, rows_per_street=2, seed=3
        )

        self.assertEqual((len(dev), len(holdout)), (200, 50))
        self.assertEqual(list(dev.columns), eval_extract._COLUMNS)
        self.assertTrue(dev["NOME_COMPLETO_PORTA"].map(eval_extract._no_number).all())
        self.assertFalse(set(dev["ID_RUA"]) & set(holdout["ID_RUA"]))
        self.assertEqual(counts["random_draws"], 1)
        self.assertEqual(counts["rows_sampled"], 600)
        self.assertEqual(counts["rows_with_a_number"], 300)
        sql = " ".join(call.args[0] for call in cursor.execute.call_args_list)
        self.assertIn("TABLESAMPLE SYSTEM (2000 ROWS) REPEATABLE (3000)", sql)
        self.assertIn("READ UNCOMMITTED", sql)
        self.assertIn("ESTADO_PORTA", sql)

    def test_random_pages_draw_again_until_enough_and_then_stop(self):
        first = self.draw([100 + value for value in range(100)])
        second = self.draw([300 + value for value in range(100)], first=1.0)
        third = self.draw([500 + value for value in range(100)], first=2.0)
        connection, cursor = self.random_connection(first, second, third)

        dev, holdout, counts = eval_extract.sample_no_number_records(
            connection, dev_rows=120, holdout_rows=30, rows_per_street=1, seed=0
        )

        self.assertEqual((len(dev), len(holdout)), (120, 30))
        self.assertEqual(counts["random_draws"], 2)
        self.assertEqual(
            [call for call in cursor.execute.call_args_list if "REPEATABLE" in call.args[0]][1]
            .args[0]
            .count("REPEATABLE (1)"),
            1,
        )

    def test_random_pages_skip_excluded_streets_and_repeated_records(self):
        rows = self.draw([100, 101, 102])
        connection, _ = self.random_connection(rows, rows, rows, rows, rows, rows)

        dev, holdout, counts = eval_extract.sample_no_number_records(
            connection, dev_rows=10, holdout_rows=0, excluded_streets={"101"}, seed=0
        )

        self.assertEqual(sorted(dev["ID_RUA"]), ["100", "102"])
        self.assertEqual(len(holdout), 0)
        self.assertEqual(counts["random_draws"], eval_extract.MAX_RANDOM_DRAWS)
        self.assertEqual(counts["streets_with_a_record"], 2)

    def run_no_number(self, root, *extra, rows=None):
        base = root / "base.xlsx"
        earlier = root / "earlier.xlsx"
        base_dev().to_excel(base, index=False)
        pd.DataFrame({"ID_RUA": [100, 8, None], "NOME_COMPLETO_PORTA": ["1", "2", "3"]}).to_excel(
            earlier, index=False
        )
        connection, _ = self.random_connection(*([rows] * 6 if rows else []))
        output, error = StringIO(), StringIO()
        with (
            patch.object(eval_extract, "Config"),
            patch.object(eval_extract, "connect_sqlserver", return_value=connection),
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            try:
                code = eval_extract.main(
                    [
                        "--base-dev",
                        str(base),
                        "--no-number",
                        "--exclude-streets-of",
                        str(earlier),
                        "--output-dir",
                        str(root / "eval"),
                        *extra,
                    ]
                )
            except SystemExit as exit_:
                code = exit_.code
        return code, output.getvalue(), error.getvalue(), connection

    def test_no_number_preview_makes_no_queries_and_names_what_it_will_draw(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output, _, connection = self.run_no_number(Path(directory))

        self.assertEqual(code, 0)
        connection.cursor.assert_not_called()
        summary = json.loads(output)
        self.assertEqual(summary["records"], "without_a_number")
        self.assertEqual(summary["street_selection"], "random_pages")
        self.assertEqual(summary["earlier_workbooks"], 2)
        self.assertEqual(summary["dev_rows_wanted"], 200)

    def test_the_preview_of_the_default_mode_still_works(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output = self.run_main(Path(directory))

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["queries"], 2)

    def test_no_number_run_excludes_earlier_streets_and_prints_counts_only(self):
        rows = self.draw([100, 8, 10] + [200 + value for value in range(300)], with_number=2)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code, output, _, connection = self.run_no_number(
                root, "--confirm-query", "--rows-per-street", "1", rows=rows
            )
            dev = pd.read_excel(root / "eval" / "dev.xlsx", dtype={"NOME_COMPLETO_PORTA": str})
            holdout = pd.read_excel(root / "eval" / "holdout.xlsx")

        self.assertEqual(code, 0)
        streets = set(dev["ID_RUA"].map(str)) | set(holdout["ID_RUA"].map(str))
        self.assertFalse(streets & {"100", "8", "10"})
        self.assertEqual((len(dev), len(holdout)), (200, 50))
        counts = json.loads(output)
        self.assertEqual(counts["dev_rows"], 200)
        self.assertEqual(counts["base_dev_rows"], 2)
        self.assertEqual(counts["random_draws"], 1)
        self.assertNotIn("Alfa", output)
        connection.close.assert_called_once()

    def test_no_number_takes_no_street_options_and_the_exclusion_needs_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = root / "base.xlsx"
            base_dev().to_excel(base, index=False)
            for extra, message in (
                (["--auto-streets", "--no-number"], "takes no street options"),
                (["--dev-streets", "20", "--no-number"], "takes no street options"),
                (["--auto-streets", "--exclude-streets-of", str(base)], "with --no-number only"),
                ([], "one of --dev-streets"),
            ):
                error = StringIO()
                with redirect_stderr(error), self.assertRaises(SystemExit):
                    eval_extract.main(
                        ["--base-dev", str(base), "--output-dir", str(root / "eval"), *extra]
                    )
                self.assertIn(message, error.getvalue())

    def test_an_excluded_workbook_needs_a_street_column(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = root / "base.xlsx"
            earlier = root / "earlier.xlsx"
            base_dev().to_excel(base, index=False)
            pd.DataFrame({"OTHER": [1]}).to_excel(earlier, index=False)
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit):
                eval_extract.main(
                    [
                        "--base-dev",
                        str(base),
                        "--no-number",
                        "--exclude-streets-of",
                        str(earlier),
                        "--output-dir",
                        str(root / "eval"),
                    ]
                )

        self.assertIn("no ID_RUA column", error.getvalue())

    def test_a_failing_random_draw_reports_the_step_and_sqlstate_only(self):
        class OperationalError(Exception):
            pass

        connection = Mock()
        connection.cursor.return_value.execute.side_effect = [
            None,
            OperationalError("HYT00", "[HYT00] timeout on server-name"),
        ]

        with self.assertRaises(eval_extract.ExtractError) as context:
            eval_extract.sample_no_number_records(connection)

        self.assertEqual(str(context.exception), "random pages: OperationalError HYT00")
        self.assertNotIn("server-name", str(context.exception))

    def test_street_ids_must_be_numeric_and_unique(self):
        for value in ("20,20", "20;DROP", ""):
            with self.subTest(value=value), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    eval_extract.main(
                        [
                            "--base-dev",
                            "x.xlsx",
                            "--dev-streets",
                            value,
                            "--holdout-streets",
                            "40",
                            "--output-dir",
                            "out",
                        ]
                    )


if __name__ == "__main__":
    unittest.main()
