"""A guard that cannot run must not let a call through, and an agent must not be able to rewrite its own envelope.

Each case comes with its opposite (the call that must still pass), so a fix that simply blocks everything fails too.
"""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from tests.test_ironpale import HOOK, RepoCase, quiet, write
from ironpale import common as C
from ironpale import handoff, hook, paths, return_check

REPORT = "**Decisions** kept it small\n**Files** a.py\n**Note for next turn** none"


class FailClosed(RepoCase):
    def run_cli(self, name, raw):
        return subprocess.run([sys.executable, "-I", "-B", HOOK, name], input=raw, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=self.repo)

    def test_unreadable_input_denies_a_pre_call_guard_and_only_reports_an_after_call_one(self):
        r = self.run_cli("path-guard", "this is not json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("IRONPALE_CRASH", r.stderr)
        r = self.run_cli("spin-post", "this is not json")
        self.assertEqual(r.returncode, 0)
        self.assertIn("IRONPALE_CRASH", r.stderr)
        self.assertIn("alert", [e["event"] for e in C.events(self.repo)])     # the coordinator is told at Stop

    def test_a_json_list_is_not_a_hook_input(self):
        self.assertEqual(self.run_cli("spin-lock", "[1, 2]").returncode, 2)

    def test_good_input_still_passes(self):
        r = self.run_cli("path-guard", json.dumps({"cwd": self.repo, "tool_name": "Read",
                                                   "tool_input": {"file_path": os.path.join(self.repo, "a.py")}}))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_crashing_guard_is_denied_before_the_call_and_reported_after(self):
        data = {"cwd": self.repo, "tool_input": {"file_path": "a.py"}}
        with mock.patch.object(C, "hook_input", return_value=data), \
                mock.patch.object(paths, "guard", side_effect=RuntimeError("boom")):
            self.assertEqual(hook.run_hook("path-guard"), 2)
        with mock.patch.object(C, "hook_input", return_value={"cwd": self.repo}), \
                mock.patch("ironpale.ledger.stop", side_effect=RuntimeError("boom")):
            self.assertEqual(hook.run_hook("ledger"), 0)
        alerts = [e for e in C.events(self.repo) if e.get("event") == "alert"]
        self.assertEqual([a["hook"] for a in alerts], ["path-guard", "ledger"])
        self.assertIn("RuntimeError: boom", alerts[0]["text"])

    def test_a_guard_switched_off_does_not_crash_or_deny(self):
        write(self.repo, C.CONFIG, json.dumps({"guards": ["ledger"]}))
        with mock.patch.object(C, "hook_input", return_value={"cwd": self.repo}), \
                mock.patch.object(paths, "guard", side_effect=RuntimeError("boom")):
            self.assertEqual(hook.run_hook("path-guard"), 0)


class EnvelopeGuard(RepoCase):
    files = {"a.py": "x = 1\n", "b.py": "y = 1\n"}

    def guard(self, tool, agent=True):
        data = {"cwd": self.repo, "tool_name": tool, "tool_input": {"file_path": os.path.join(self.repo, C.ENVELOPE)}}
        if agent:
            data["agent_id"] = "t"
        return paths.guard(data)

    def test_an_agent_may_read_its_envelope_but_not_edit_it(self):
        self.hand()
        self.assertEqual(self.guard("Read")[0], 0)
        for tool in ("Write", "Edit", "MultiEdit"):
            rc, msg = self.guard(tool)
            self.assertEqual(rc, 2, tool)
            self.assertIn("PATH_ENVELOPE", msg)

    def test_the_main_session_is_not_restricted(self):
        self.hand()
        self.assertEqual(self.guard("Write", agent=False)[0], 0)

    def check(self, text=REPORT):
        return return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": text})

    def test_an_envelope_widened_through_the_shell_cannot_pass_the_return(self):
        self.hand()
        env = C.envelope(self.repo)
        env["touches"] = ["a.py", "b.py"]
        write(self.repo, C.ENVELOPE, json.dumps(env, ensure_ascii=False, indent=1))
        write(self.repo, "b.py", "y = 2\n")
        rc, msgs = self.check(REPORT.replace("a.py", "a.py, b.py"))
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_ENVELOPE_CHANGED" in m for m in msgs))

    def test_an_untouched_envelope_passes(self):
        self.hand()
        write(self.repo, "a.py", "x = 2\n")
        rc, msgs = self.check()
        self.assertEqual(rc, 0, msgs)
        self.assertFalse(any("RETURN_ENVELOPE_CHANGED" in m for m in msgs))

    def test_the_digest_is_recorded_at_handoff(self):
        self.hand()
        e = [x for x in C.events(self.repo) if x["event"] == "handoff"][-1]
        self.assertEqual(e["envelope_sha256"], C.envelope_digest(self.repo))

    def test_a_new_handoff_replaces_the_digest(self):
        self.hand(touches=("a.py",))
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py", "b.py"], out=quiet)   # the coordinator widens it
        write(self.repo, "b.py", "y = 2\n")
        rc, msgs = self.check(REPORT.replace("a.py", "a.py, b.py"))
        self.assertEqual(rc, 0, msgs)

    def test_an_envelope_no_handoff_wrote_is_not_claimed_changed(self):
        write(self.repo, C.ENVELOPE, json.dumps({"ticket": "X", "base": C.git("rev-parse", "HEAD", cwd=self.repo).strip(),
                                                 "touches": ["a.py"]}))
        write(self.repo, "a.py", "x = 2\n")
        rc, msgs = self.check()
        self.assertFalse(any("RETURN_ENVELOPE_CHANGED" in m for m in msgs))


class PreWriteTouches(RepoCase):
    """The file set is enforced before the write, not only on return."""
    files = {"a.py": "x = 1\n", "b.py": "y = 1\n", "src/p.py": "p = 1\n", "tests/test_a.py": "def test_a():\n    pass\n"}

    def guard(self, name, tool="Write", **who):
        data = {"cwd": self.repo, "tool_name": tool, "tool_input": {"file_path": os.path.join(self.repo, name)}}
        data.update(who or {"agent_id": "t"})
        return paths.guard(data)

    def test_inside_passes_outside_is_denied(self):
        self.hand(touches=("a.py", "src", "tests/*"))
        for name in ("a.py", "src/p.py", "src/new.py", "tests/test_a.py"):
            self.assertEqual(self.guard(name)[0], 0, name)
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            rc, msg = self.guard("b.py", tool)
            self.assertEqual(rc, 2, tool)
            self.assertIn("PATH_TOUCHES", msg)
        self.assertEqual(self.guard("srcx/p.py")[0], 2)          # a directory touch is not a name prefix

    def test_reading_outside_is_allowed(self):
        self.hand()
        self.assertEqual(self.guard("b.py", "Read")[0], 0)

    def test_the_reviewer_and_the_main_session_are_not_bound(self):
        self.hand()
        self.assertEqual(self.guard("b.py", agent_type="marshal", agent_id="r")[0], 0)
        self.assertEqual(self.guard("b.py", cwd=self.repo)[0], 0)        # no agent id: the coordinator

    def test_without_an_envelope_nothing_is_restricted(self):
        self.assertEqual(self.guard("b.py")[0], 0)

    def test_a_path_outside_the_repository_is_not_this_guards_business(self):
        self.hand()
        outside = os.path.join(os.path.dirname(self.repo), "scratch_elsewhere.txt")
        data = {"cwd": self.repo, "agent_id": "t", "tool_name": "Write", "tool_input": {"file_path": outside}}
        self.assertEqual(paths.guard(data)[0], 0)


if __name__ == "__main__":
    unittest.main()
