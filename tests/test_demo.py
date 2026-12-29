"""The demo in examples/ runs from start to end and shows what the README says it shows."""
import os
import subprocess
import sys
import unittest

import tests  # noqa: F401

DEMO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples", "demo.py")


class Demo(unittest.TestCase):
    def test_it_runs_and_shows_each_guard(self):
        r = subprocess.run([sys.executable, "-B", DEMO], capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        for shown in ("PATH_TOUCHES", "PATH_SECRET", "SPIN_LOCK", "hypothesis 1/2 recorded", "RETURN_GATE", "RETURN_RECEIPTS",
                      "return-check: SENT BACK", "return-check: ok"):
            self.assertIn(shown, r.stdout)


if __name__ == "__main__":
    unittest.main()
