"""One event shape for every coding tool: a tool's own field names go in, the same guards decide, and the answer goes
back in the form that tool reads.

The made-up tool here differs from the default in every way an entry can describe (nested and renamed fields, its own
names for actions and for input keys, a JSON answer on exit 0), so the layer is tested without leaning on any one
real tool. Each denial comes with the call that must still pass.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from tests.test_ironpale import HOOK, RepoCase, write
from ironpale import common as C
from ironpale import hook, paths, tools


def json_answer(name, rc, message):
    return 0, json.dumps({"decision": "deny" if rc == 2 else "allow", "reason": message}), ""


OTHER = {"label": "Other Tool",
         "fields": {"cwd": "workspaceRoot", "tool_name": "toolCall.name", "tool_input": "toolCall.args",
                    "agent_id": "agentId"},
         "tool_names": {"read_file": "Read", "write_file": "Write", "shell": "Bash"},
         "input_fields": {"path": "file_path", "cmd": "command"},
         "answer": json_answer}


class Neutral(unittest.TestCase):
    def test_the_default_tool_is_passed_through_as_a_copy(self):
        data = {"cwd": "/r", "tool_name": "Read", "tool_input": {"file_path": "a.py"}, "agent_id": "a1", "extra": 1}
        out = tools.neutral("claude", data)
        self.assertEqual(out, data)
        self.assertIsNot(out, data)
        self.assertEqual(tools.neutral(None, data), data)                    # no tool named: the default

    def test_fields_names_and_input_keys_are_translated_and_the_rest_is_kept(self):
        with mock.patch.dict(tools.TOOLS, {"other": OTHER}):
            out = tools.neutral("other", {"workspaceRoot": "/r", "agentId": "a1", "sessionId": "s",
                                          "toolCall": {"name": "write_file", "args": {"path": "a.py", "text": "x"}}})
        self.assertEqual((out["cwd"], out["agent_id"], out["tool_name"]), ("/r", "a1", "Write"))
        self.assertEqual(out["tool_input"], {"file_path": "a.py", "text": "x"})
        self.assertEqual(out["sessionId"], "s")                              # untranslated fields are still there

    def test_a_missing_or_oddly_shaped_field_is_left_out_not_invented(self):
        with mock.patch.dict(tools.TOOLS, {"other": OTHER}):
            out = tools.neutral("other", {"workspaceRoot": "/r", "toolCall": "not a dict"})
        self.assertEqual(out["cwd"], "/r")
        self.assertNotIn("tool_name", out)
        self.assertNotIn("tool_input", out)

    def test_an_unknown_tool_is_refused(self):
        for bad in ("nope", "", 3):
            with self.assertRaises(tools.UnknownTool):
                tools.neutral(bad, {})

    def test_the_tool_is_read_from_the_command_line(self):
        self.assertEqual(tools.from_argv([]), "claude")
        self.assertEqual(tools.from_argv(["--tool", "other"]), "other")
        self.assertEqual(tools.from_argv(["--tool=other"]), "other")
        self.assertEqual(tools.from_argv(["--tool"]), "")                    # a name is owed: refused later, not defaulted

    def test_the_default_answer_is_the_exit_code_and_the_reason_on_stderr(self):
        self.assertEqual(tools.answer("claude", "path-guard", 2, "why"), (2, "", "why"))
        self.assertEqual(tools.answer("claude", "path-guard", 0, ""), (0, "", ""))


class ThroughTheGuards(RepoCase):
    files = {"a.py": "x = 1\n", "rules.md": "the rules\n"}

    def setUp(self):
        super().setUp()
        write(self.repo, C.CONFIG, json.dumps({"human_only_paths": ["rules.md"]}))
        patch = mock.patch.dict(tools.TOOLS, {"other": OTHER})
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, name, action, args, tool="other"):
        data = {"workspaceRoot": self.repo, "agentId": "a1", "toolCall": {"name": action, "args": args}}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(C, "hook_input", return_value=data), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = hook.run_hook(name, tool)
        return rc, out.getvalue().strip(), err.getvalue().strip()

    def test_a_denial_reaches_the_other_tool_in_its_own_form(self):
        rc, out, err = self.call("path-guard", "write_file", {"path": os.path.join(self.repo, "rules.md")})
        self.assertEqual((rc, err), (0, ""))                                 # this tool reads the answer, not the code
        answer = json.loads(out)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("PATH_HUMAN_ONLY", answer["reason"])

    def test_the_call_that_must_pass_still_passes(self):
        rc, out, _ = self.call("path-guard", "write_file", {"path": os.path.join(self.repo, "a.py")})
        self.assertEqual((rc, json.loads(out)["decision"]), (0, "allow"))
        rc, out, _ = self.call("path-guard", "read_file", {"path": os.path.join(self.repo, "rules.md")})
        self.assertEqual(json.loads(out)["decision"], "allow")               # a read of a human-only file is allowed

    def test_the_same_input_without_its_tool_named_is_not_understood(self):
        # Why the tool is named on the command line: read as the default tool, these fields mean nothing, so nothing
        # is checked. An install that forgets `--tool` guards nothing, and this test is the reminder.
        rc, out, err = self.call("path-guard", "write_file", {"path": os.path.join(self.repo, "rules.md")}, tool="claude")
        self.assertEqual((rc, out, err), (0, "", ""))

    def test_a_shell_command_is_checked_under_the_other_tool_too(self):
        write(self.repo, C.CONFIG, json.dumps({"secret_paths": ["keys.env"]}))
        rc, out, _ = self.call("path-guard", "shell", {"cmd": "cat keys.env"})
        self.assertEqual(json.loads(out)["decision"], "deny")
        rc, out, _ = self.call("path-guard", "shell", {"cmd": "git status"})
        self.assertEqual(json.loads(out)["decision"], "allow")

    def test_a_guard_that_crashes_denies_in_the_tools_form(self):
        with mock.patch.object(paths, "guard", side_effect=RuntimeError("boom")):
            rc, out, _ = self.call("path-guard", "write_file", {"path": "a.py"})
        answer = json.loads(out)
        self.assertEqual((rc, answer["decision"]), (0, "deny"))
        self.assertIn("IRONPALE_CRASH", answer["reason"])


class CommandLine(RepoCase):
    def run_cli(self, name, data, *extra):
        return subprocess.run([sys.executable, "-I", "-B", HOOK, name, *extra], input=json.dumps(data),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=self.repo)

    def good(self):
        return {"cwd": self.repo, "tool_name": "Read", "tool_input": {"file_path": os.path.join(self.repo, "a.py")}}

    def test_naming_the_default_tool_changes_nothing(self):
        plain, named = self.run_cli("path-guard", self.good()), self.run_cli("path-guard", self.good(), "--tool", "claude")
        self.assertEqual((plain.returncode, plain.stdout, plain.stderr), (0, "", ""))
        self.assertEqual((named.returncode, named.stdout, named.stderr), (0, "", ""))

    def test_an_unknown_tool_denies_before_a_call_and_is_reported_after_one(self):
        r = self.run_cli("path-guard", self.good(), "--tool", "nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("IRONPALE_CRASH", r.stderr)
        self.assertIn("nope", r.stderr)
        self.assertIn("alert", [e["event"] for e in C.events(self.repo)])    # and the coordinator is told at Stop
        self.assertEqual(self.run_cli("path-guard", self.good(), "--tool").returncode, 2)      # a name is owed
        r = self.run_cli("spin-post", {"cwd": self.repo}, "--tool", "nope")
        self.assertEqual(r.returncode, 0)                                    # after the fact: reported, not looped on
        self.assertIn("IRONPALE_CRASH", r.stderr)


if __name__ == "__main__":
    unittest.main()
