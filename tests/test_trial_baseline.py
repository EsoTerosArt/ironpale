"""A trial reuses the target's baseline from a sealed `trial_baseline` event instead of running the command on the
target again, but only for the same target commit and the same command, only from the trusted event log, only when that
baseline was measured, and never in a way that could excuse a failure a fresh baseline would blame on the branch."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from ironpale import hook, trial  # noqa: E402
from tests.test_ironpale import RepoCase, sh, write  # noqa: E402
from tests.test_trial_flaky import RUNNER  # noqa: E402

LOG = "events.jsonl"


class BaselineReuse(RepoCase):
    """The stand-in test command of test_trial_flaky: a run is "merged" when a.py says BAD; it logs each call."""
    files = {"a.py": "x = 1\n", "b.py": "y = 1\n"}

    def setUp(self):
        super().setUp()
        self.aux = tempfile.mkdtemp(prefix="ip_aux_")
        self.addCleanup(shutil.rmtree, self.aux, True)
        self.log = os.path.join(self.aux, "calls.log")
        self.runner = os.path.join(self.aux, "runner.py")
        with open(self.runner, "w", encoding="utf-8") as f:
            f.write(RUNNER)
        sh("git", "checkout", "-q", "-b", "feat", "main", cwd=self.repo)
        write(self.repo, "a.py", "x = 1\n# BAD\n")
        sh("git", "commit", "-qam", "feat", cwd=self.repo)
        sh("git", "checkout", "-q", "main", cwd=self.repo)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().split()

    def go(self, flaky="", steady="", pre="", extra="", **kw):
        cmd = f'"{sys.executable}" "{self.runner}" "{self.log}" "{flaky}" "{steady}" "{pre}"' + extra
        lines = []
        rc = trial.trial(self.repo, "feat", cmd, out=lines.append, ticket="T-1", **kw)
        return rc, "\n".join(lines)

    def reset_calls(self):
        if os.path.exists(self.log):
            os.remove(self.log)

    def baselines(self, raw=False):
        return [e for e in C.events(self.repo, raw=raw) if e.get("event") == "trial_baseline"]

    def test_same_commit_and_command_reuses_the_baseline(self):
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])
        ev = self.baselines()[-1]
        self.assertEqual(ev["commit"], sh("git", "rev-parse", "main", cwd=self.repo).stdout.strip())
        self.assertEqual((ev["rc"], ev["failing"], ev["measured"]), (0, [], True))
        self.assertEqual(len(ev["command_sha256"]), 64)
        self.reset_calls()
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertIn("NEW failures ['m.T.test_x']", out)
        self.assertIn("baseline reused from " + ev["time"], out)
        self.assertEqual(self.calls(), ["merged", "merged"])          # the merged runs are never skipped

    def without(self, *names):
        """Runs of the command no longer report `names` as failing (as if they had been fixed meanwhile)."""
        orig = trial.run

        def run(command, cwd, timeout):
            out, rc = orig(command, cwd, timeout)
            for n in names:
                out = out.replace(f"FAIL: {n} (m.T.{n})", "")
            return out, rc
        return mock.patch.object(trial, "run", run)

    def test_pre_existing_failures_are_reused_when_they_cannot_excuse_anything(self):
        self.go(steady="test_x", pre="test_old")       # records main failing m.T.test_old
        self.reset_calls()
        # The same target and command, but now the merged run fails only on what the branch broke: nothing on the
        # recorded list is excused, so a fresh baseline could not change the verdict.
        with self.without("test_old"):
            rc, out = self.go(steady="test_x", pre="test_old")
        self.assertEqual(rc, 3)
        self.assertIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "merged"])

    def test_a_recorded_failure_is_never_used_to_excuse_a_failure_now(self):
        self.go(pre="test_old")                        # main fails test_old: recorded, trial green with it declared
        self.reset_calls()
        rc, out = self.go(pre="test_old")
        self.assertEqual(rc, 0)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base"])            # excusing it needs a baseline measured now

    def test_a_different_target_commit_is_not_reused(self):
        self.go(steady="test_x")
        write(self.repo, "b.py", "y = 2\n")
        sh("git", "commit", "-qam", "main moves", cwd=self.repo)
        self.reset_calls()
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_a_different_command_is_not_reused(self):
        self.go(steady="test_x")
        self.reset_calls()
        rc, out = self.go(steady="test_x", extra=" other")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_fresh_baseline_forces_a_run(self):
        self.go(steady="test_x")
        self.reset_calls()
        rc, out = self.go(steady="test_x", fresh_baseline=True)
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_cli_flag_reaches_the_trial(self):
        with mock.patch.object(trial, "trial", return_value=0) as t, \
                mock.patch("ironpale.caller.gate", return_value=0):
            hook.main(["trial", "--repo", self.repo, "--branch", "feat", "--command", "x", "--fresh-baseline"])
            self.assertTrue(t.call_args.kwargs.get("fresh_baseline"))
            hook.main(["trial", "--repo", self.repo, "--branch", "feat", "--command", "x"])
            self.assertFalse(t.call_args.kwargs.get("fresh_baseline"))

    def forged(self, **over):
        record = {"event": "trial_baseline", "origin": "cli", "time": "2026-01-15T00:00:00",
                  "commit": sh("git", "rev-parse", "main", cwd=self.repo).stdout.strip(),
                  "command_sha256": "0" * 64, "rc": 0, "failing": [], "measured": True, "complete": True}
        record.update(over)
        return record

    def test_a_forged_unsealed_event_is_not_used(self):
        C.log_event(self.repo, event="note")           # sealing has begun in this log
        cmd = f'"{sys.executable}" "{self.runner}" "{self.log}" "" "test_x" ""'
        rec = self.forged(command_sha256=trial.command_digest(cmd))       # "main was clean": would skip the run
        with open(os.path.join(C.state_dir(self.repo), LOG), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_an_unsealed_line_the_reader_still_counts_is_not_enough(self):
        # No sealed event yet: the trusted reader counts lines from before sealing began, but they carry no seal.
        cmd = f'"{sys.executable}" "{self.runner}" "{self.log}" "" "test_x" ""'
        with open(os.path.join(C.state_dir(self.repo), LOG), "a", encoding="utf-8") as f:
            f.write(json.dumps(self.forged(command_sha256=trial.command_digest(cmd))) + "\n")
        self.assertEqual(len(self.baselines()), 1)
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_an_edited_event_is_not_used(self):
        self.go(steady="test_x")
        path = os.path.join(C.state_dir(self.repo), LOG)
        lines = open(path, encoding="utf-8").read().splitlines(keepends=True)
        i = next(i for i, line in enumerate(lines) if '"trial_baseline"' in line)
        rec = json.loads(lines[i])
        lines[i] = lines[i].replace(f'"time": "{rec["time"]}"', '"time": "2026-01-01T00:00:00"')   # still reusable
        self.assertNotEqual(json.loads(lines[i])["time"], rec["time"])
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(lines))
        self.assertEqual(self.baselines(), [])         # the seal no longer vouches for it
        self.reset_calls()
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertIn("base", self.calls())

    def unmeasured_first(self, result):
        orig = trial.run
        n = []

        def fake(command, cwd, timeout):
            n.append(1)
            return result if len(n) == 2 else orig(command, cwd, timeout)
        with mock.patch.object(trial, "run", fake):
            rc, _ = self.go(steady="test_x")
        self.assertEqual(rc, 4)
        ev = self.baselines()[-1]
        self.assertFalse(ev["measured"])

    def test_an_unreadable_baseline_is_recorded_unmeasured_and_not_reused(self):
        self.unmeasured_first(("garbage, no test names\n", 1))
        self.reset_calls()
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_a_timed_out_baseline_is_not_reused(self):
        self.unmeasured_first(("", None))
        self.assertTrue(self.baselines()[-1]["timed_out"])
        self.reset_calls()
        rc, out = self.go(steady="test_x")
        self.assertEqual(rc, 3)
        self.assertNotIn("baseline reused", out)
        self.assertEqual(self.calls(), ["merged", "base", "merged"])

    def test_an_incomplete_record_is_not_reused(self):
        with mock.patch.object(trial, "MAX_FAILING", 1):
            self.go(steady="test_x", pre="test_p,test_q")
        ev = self.baselines()[-1]
        self.assertFalse(ev["complete"])
        self.assertEqual(len(ev["failing"]), 1)
        self.reset_calls()
        with self.without("test_p", "test_q"):     # nothing recorded would be excused: only `complete` refuses it
            rc, out = self.go(steady="test_x", pre="test_p,test_q")
        self.assertNotIn("baseline reused", out)
        self.assertIn("base", self.calls())

    def test_a_green_merge_runs_once_and_records_no_baseline(self):
        rc, _ = self.go()
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls(), ["merged"])
        self.assertEqual(self.baselines(raw=True), [])


if __name__ == "__main__":
    unittest.main()
