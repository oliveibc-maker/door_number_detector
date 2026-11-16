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
        class Cursor:
            timeout = None

            def __init__(self, metadata):
                self.metadata = metadata
                self.calls = []

            def execute(self, query, params=None):
                self.calls.append((query, params))

            def fetchone(self):
                query = self.calls[-1][0]
                return self.metadata if "sys.indexes" in query else (1, 1000)

        class Connection:
            def __init__(self, metadata):
                self.fake_cursor = Cursor(metadata)

            def cursor(self):
                return self.fake_cursor

        no_index = Connection(None)
        with self.assertRaisesRegex(ValueError, "indexed integer"):
            eval_extract.discover_indexed_streets(no_index, excluded_ids=[], count=1)
        self.assertEqual(len(no_index.fake_cursor.calls), 2)

        bad_type = Connection(("varchar",))
        with self.assertRaisesRegex(ValueError, "indexed integer"):
            eval_extract.discover_indexed_streets(bad_type, excluded_ids=[], count=1)

    def test_auto_street_discovery_uses_bounded_cross_apply_seeks(self):
        class Cursor:
            timeout = None

            def __init__(self):
                self.calls = []
                self.rows = []

            def execute(self, query, params=None):
                self.calls.append((query, params))
                if "sys.indexes" in query:
                    self.rows = [("int",)]
                elif "MIN(ID_RUA)" in query:
                    self.rows = [(1, 100000)]
                else:
                    self.rows = [(index,) for index in range(1000, 1060)]

            def fetchone(self):
                return self.rows[0] if self.rows else None

            def fetchall(self):
                return self.rows

        class Connection:
            def __init__(self):
                self.fake_cursor = Cursor()

            def cursor(self):
                return self.fake_cursor

        connection = Connection()
        ids = eval_extract.discover_indexed_streets(
            connection, excluded_ids=["10", "11"], count=50, seed=7
        )

        self.assertEqual(len(ids), 50)
        self.assertEqual(len(set(ids)), 50)
        sql, params = connection.fake_cursor.calls[-1]
        self.assertIn("CROSS APPLY", sql)
        self.assertIn("OPTION (LOOP JOIN, MAXDOP 1)", sql)
        self.assertEqual(len(params), eval_extract.AUTO_TARGET_SEEKS + 1 + 2)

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
