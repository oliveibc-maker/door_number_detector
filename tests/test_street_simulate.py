import importlib.util
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "street_simulate.py"


def load():
    spec = importlib.util.spec_from_file_location("street_simulate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StreetSimulateTests(unittest.TestCase):
    def run_main(self, *arguments):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = load().main(list(arguments))
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def test_prints_a_curve_for_each_mode_and_noise_setting(self):
        code, output, _ = self.run_main(
            "--streets", "1", "--targets", "3", "--camera-noise", "0", "--target-offset", "1:1"
        )

        self.assertEqual(code, 0)
        lines = output.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual([line.split()[0] for line in lines[2:]], ["doors", "plates"])
        self.assertEqual(lines[2].count("|"), 4)
        self.assertIn("1/1m", lines[2])
        self.assertNotIn("41.0", output)

    def test_rejects_sizes_out_of_range(self):
        code, _, errors = self.run_main("--streets", "0")

        self.assertEqual(code, 2)
        self.assertIn("--streets", errors)


if __name__ == "__main__":
    unittest.main()
