"""The parallel test runner (tests/fast.py): one process per test module, several at once, each with its own home and
temp folder. A module that fails, crashes, hangs or runs no tests fails the whole run, and its output is shown."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tests import fast  # noqa: E402

PASS = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        pass\n\n    def test_two(self):\n        pass\n"
FAIL = ("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_good(self):\n        pass\n\n"
        "    def test_bad(self):\n        self.assertEqual(1, 2)\n")
CRASH = "import os\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_dies(self):\n        os._exit(3)\n"
EMPTY = "import unittest\n\n\nclass T(unittest.TestCase):\n    pass\n"
HANG = "import time\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_waits(self):\n        time.sleep(60)\n"
# Writes what it sees of its own surroundings to a probe folder the test names (never printed).
PROBE = ("import json\nimport os\nimport tempfile\nimport unittest\n\n\nclass T(unittest.TestCase):\n"
         "    def test_probe(self):\n"
         "        seen = {k: os.environ.get(k) for k in ('IRONPALE_HOME', 'IRONPALE_CLAUDE_PROJECTS')}\n"
         "        seen['tmp'] = tempfile.gettempdir()\n"
         "        with open(os.path.join(os.environ['IP_FAST_PROBE'], __name__ + '.json'), 'w') as f:\n"
         "            json.dump(seen, f)\n")


class FastRunner(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ip_fastroot_")
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "pkg"))
        open(os.path.join(self.root, "pkg", "__init__.py"), "w").close()

    def module(self, name, text):
        with open(os.path.join(self.root, "pkg", name + ".py"), "w", encoding="utf-8") as f:
            f.write(text)

    def go(self, *args):
        lines = []
        rc = fast.main(["--root", self.root, "--start", "pkg", *args], out=lines.append)
        return rc, "\n".join(lines)

    def test_all_green_exits_zero_and_counts_every_test(self):
        self.module("test_a", PASS)
        self.module("test_b", PASS)
        rc, out = self.go()
        self.assertEqual(rc, 0, out)
        self.assertIn("4 tests", out)
        self.assertIn("pkg.test_a", out)
        self.assertIn("pkg.test_b", out)

    def test_failing_crashing_empty_and_hanging_modules_each_fail_the_run(self):
        self.module("test_ok", PASS)
        self.module("test_fail", FAIL)
        self.module("test_crash", CRASH)
        self.module("test_empty", EMPTY)
        self.module("test_hang", HANG)
        rc, out = self.go("--timeout", "8", "-j", "5")
        self.assertEqual(rc, 1, out)
        # The failing module's own output is shown, in the form a trial reads (test ids).
        self.assertIn("FAIL: test_bad (pkg.test_fail.T", out)        # Python 3.11 added the test name at the end
        status = {line.split()[-1]: line for line in out.splitlines() if line.startswith("  ") and "pkg.test_" in line}
        self.assertIn("ok", status["pkg.test_ok"])
        self.assertIn("failed", status["pkg.test_fail"])
        self.assertIn("crashed", status["pkg.test_crash"])
        self.assertIn("no tests", status["pkg.test_empty"])
        self.assertIn("timed out", status["pkg.test_hang"])
        self.assertFalse(out.rstrip().endswith("\nOK"), out)        # an empty module itself says OK before Python 3.12

    def test_a_module_that_cannot_be_imported_fails(self):
        self.module("test_ok", PASS)
        self.module("test_broken", "import no_such_module_anywhere\n")
        rc, out = self.go()
        self.assertEqual(rc, 1, out)
        self.assertIn("no_such_module_anywhere", out)

    def test_no_modules_at_all_is_not_green(self):
        rc, out = self.go()
        self.assertEqual(rc, 1, out)

    def test_each_module_has_its_own_home_projects_and_temp_folder(self):
        probe = tempfile.mkdtemp(prefix="ip_probe_")
        self.addCleanup(shutil.rmtree, probe, True)
        self.module("test_p1", PROBE)
        self.module("test_p2", PROBE)
        with mock.patch.dict(os.environ, {"IP_FAST_PROBE": probe}):
            rc, out = self.go("-j", "2")
        self.assertEqual(rc, 0, out)
        seen = []
        for i in (1, 2):
            with open(os.path.join(probe, f"pkg.test_p{i}.json"), encoding="utf-8") as f:
                seen.append(json.load(f))
        for key in ("IRONPALE_HOME", "IRONPALE_CLAUDE_PROJECTS", "tmp"):
            self.assertTrue(seen[0][key] and seen[1][key], key)
            self.assertNotEqual(os.path.normcase(seen[0][key]), os.path.normcase(seen[1][key]), key)
        self.assertNotEqual(os.path.normcase(seen[0]["IRONPALE_HOME"]),
                            os.path.normcase(os.environ.get("IRONPALE_HOME", "")))

    def test_jobs_option_is_checked(self):
        self.module("test_a", PASS)
        self.assertEqual(self.go("-j", "0")[0], 2)


if __name__ == "__main__":
    unittest.main()
