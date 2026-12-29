"""A trial must not blame a branch for a failure that does not repeat: new failures are re-run once on the merge."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from ironpale import trial  # noqa: E402
from tests.test_ironpale import RepoCase, sh, write  # noqa: E402

# Stands in for a test command. It lives OUTSIDE the repo (the trial cleans the tree) and keeps its call log there too.
# argv: log, flaky names (fail on the first merged run only), steady names (fail on every merged run), pre-existing
# names (fail everywhere). A run is "merged" when a.py says BAD.
RUNNER = r'''import sys
log, flaky, steady, pre = sys.argv[1], sys.argv[2].split(","), sys.argv[3].split(","), sys.argv[4].split(",")
merged = "BAD" in open("a.py").read()
prior = open(log).read().split() if __import__("os").path.exists(log) else []
open(log, "a").write(("merged" if merged else "base") + "\n")
fails = [n for n in pre if n]
if merged:
    fails += [n for n in steady if n]
    if prior.count("merged") == 0:
        fails += [n for n in flaky if n]
for n in fails:
    print("FAIL: %s (m.T.%s)" % (n, n))
if fails:
    print("FAILED (failures=%d)" % len(fails))
    sys.exit(1)
'''


class FlakyTrial(RepoCase):
    files = {"a.py": "x = 1\n", "b.py": "y = 1\n"}

    def setUp(self):
        super().setUp()
        self.aux = tempfile.mkdtemp(prefix="ip_aux_")
        self.addCleanup(shutil.rmtree, self.aux, True)
        self.log = os.path.join(self.aux, "calls.log")
        self.runner = os.path.join(self.aux, "runner.py")
        open(self.runner, "w", encoding="utf-8").write(RUNNER)
        sh("git", "checkout", "-q", "-b", "feat", "main", cwd=self.repo)
        write(self.repo, "a.py", "x = 1\n# BAD\n")
        sh("git", "commit", "-qam", "feat", cwd=self.repo)
        sh("git", "checkout", "-q", "main", cwd=self.repo)

    def go(self, flaky="", steady="", pre="", main_pre=None):
        cmd = f'"{sys.executable}" "{self.runner}" "{self.log}" "{flaky}" "{steady}" "{pre}"'
        lines = []
        rc = trial.trial(self.repo, "feat", cmd, out=lines.append, ticket="T-1")
        return rc, "\n".join(lines)

    def calls(self):
        return open(self.log).read().split() if os.path.exists(self.log) else []

    def trial_event(self):
        return [e for e in C.events(self.repo) if e.get("event") == "trial"][-1]

    def test_flaky_new_failure_is_unmeasured_not_red(self):
        rc, out = self.go(flaky="test_x")
        self.assertEqual(rc, 4)
        self.assertIn("TRIAL UNMEASURED", out)
        self.assertIn("did not repeat", out)
        self.assertIn("flaky", out)
        self.assertIn("m.T.test_x", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])
        ev = self.trial_event()
        self.assertEqual((ev["rc"], ev["reason"]), (4, "unmeasured"))
        self.assertEqual(ev["flaky"], ["m.T.test_x"])

    def test_steady_new_failure_stays_red_after_one_rerun(self):
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertIn("NEW failures ['m.T.test_x']", out)
        self.assertEqual(self.calls().count("merged"), 2)
        self.assertNotIn("flaky", self.trial_event())

    def test_green_first_run_is_not_rerun(self):
        rc, _ = self.go()
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls(), ["merged"])

    def test_pre_existing_only_is_not_rerun(self):
        rc, out = self.go(pre="test_old")
        self.assertEqual(rc, 0)
        self.assertIn("pre-existing", out)
        self.assertEqual(self.calls(), ["merged", "base"])

    def test_mixed_names_the_steady_one_and_mentions_flaky(self):
        rc, out = self.go(flaky="test_f", steady="test_s")
        self.assertEqual(rc, 3)
        self.assertIn("NEW failures ['m.T.test_s']", out)
        self.assertIn("flaky", out)
        self.assertIn("m.T.test_f", out)
        self.assertEqual(self.trial_event()["flaky"], ["m.T.test_f"])

    def test_second_run_that_cannot_be_set_up_is_unmeasured(self):
        orig = trial.run
        n = []

        def fake(command, cwd, timeout):
            n.append(1)
            out = orig(command, cwd, timeout)
            if len(n) == 2:      # after the baseline, make the second merge impossible
                write(cwd, "a.py", "local edit\n")
            return out
        trial.run = fake
        self.addCleanup(setattr, trial, "run", orig)
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 4)
        self.assertIn("TRIAL UNMEASURED", out)

    def patch_run(self, edit_on):
        orig = trial.run
        n = []

        def fake(command, cwd, timeout):
            n.append(1)
            if len(n) == 3 and edit_on == "crash":
                return "Traceback (most recent call last):\nImportError: boom\n", 1
            out = orig(command, cwd, timeout)
            if len(n) == 2 and edit_on == "baseline":     # the baseline run edits a tracked file the merge does not touch
                write(cwd, "b.py", "y = 99\n")
            return out
        trial.run = fake
        self.addCleanup(setattr, trial, "run", orig)
        return n

    def test_state_left_by_the_baseline_run_is_not_carried_into_the_second_run(self):
        n = self.patch_run("baseline")
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 4)
        self.assertEqual(len(n), 2)                        # the second merged run never started
        self.assertNotIn("TRIAL RED", out)

    def test_second_run_that_crashes_is_unreadable_not_flaky(self):
        self.patch_run("crash")
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 4)
        self.assertIn("could not be read", out)
        self.assertNotIn("(flaky)", out)
        self.assertNotIn("flaky", self.trial_event())


if __name__ == "__main__":
    unittest.main()
