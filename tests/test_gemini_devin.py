"""Gemini CLI and Devin: their hook input goes through the same guards, and `install --tool` writes their settings.

The inputs follow the vendors' published hook documentation (Gemini CLI: `BeforeTool` / `AfterTool`, tools
`run_shell_command`, `read_file`, `read_many_files`, `write_file`, `replace`; Devin: Claude Code's event names, tools
`exec`, `read`, `write`, `edit`, `apply_patch`). The tools themselves are not run here:
this is the payload contract, not a live run. Each denial comes with the call that must still pass.
"""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from tests.test_ironpale import RepoCase, write
from tests.test_codex_qoder import patch_of
from ironpale import common as C
from ironpale import hook, install, tools


class Shapes(unittest.TestCase):
    def test_gemini_names_become_the_names_the_guards_read(self):
        for theirs, ours in (("run_shell_command", "Bash"), ("read_file", "Read"), ("write_file", "Write"),
                             ("replace", "Edit")):
            out = tools.events("gemini", {"tool_name": theirs, "tool_input": {"file_path": "/r/a.py", "command": "ls"}})
            self.assertEqual(out[0]["tool_name"], ours)
        self.assertEqual(tools.events("gemini", {"tool_name": "glob", "tool_input": {"pattern": "*"}})[0]["tool_name"],
                         "glob")                                         # what is not known is passed as it came

    def test_a_gemini_read_of_many_files_is_one_read_per_file(self):
        out = tools.events("gemini", {"cwd": "/r", "tool_name": "read_many_files",
                                      "tool_input": {"include": ["a.py", "private/k.txt"]}})
        self.assertEqual([(e["tool_name"], os.path.basename(e["tool_input"]["file_path"])) for e in out],
                         [("Read", "a.py"), ("Read", "k.txt")])
        self.assertTrue(all(os.path.isabs(e["tool_input"]["file_path"]) for e in out))
        for bad in (None, [], [""], [3], {}):
            with self.assertRaises(ValueError):
                tools.events("gemini", {"tool_name": "read_many_files", "tool_input": {"include": bad}})

    def test_gemini_and_devin_shell_output_is_read_as_stdout(self):
        out = tools.events("gemini", {"tool_name": "run_shell_command", "tool_input": {"command": "t"},
                                      "tool_response": {"llmContent": "FAILED (failures=1)", "returnDisplay": "x"}})
        self.assertEqual(out[0]["tool_response"], {"stdout": "FAILED (failures=1)", "stderr": ""})
        out = tools.events("devin", {"tool_name": "exec", "tool_input": {"command": "t"},
                                     "tool_response": {"success": False, "output": "1 failed", "error": "exit 1"}})
        self.assertEqual((out[0]["tool_name"], out[0]["tool_response"]), ("Bash", {"stdout": "1 failed", "stderr": "exit 1"}))
        kept = {"stdout": "a", "stderr": "b"}
        self.assertEqual(tools.events("devin", {"tool_name": "exec", "tool_response": kept})[0]["tool_response"], kept)

    def test_a_devin_file_call_is_read_by_whichever_key_carries_its_path(self):
        for key in tools.DEVIN_PATH_KEYS:
            out = tools.events("devin", {"cwd": "/r", "tool_name": "write", "tool_input": {key: "a.py", "content": "x"}})
            self.assertEqual(out[0]["tool_name"], "Write", key)
            self.assertEqual(os.path.basename(out[0]["tool_input"]["file_path"]), "a.py", key)
        for name in ("read", "write", "edit"):
            for bad in ({}, {"content": "x"}, {"path": ""}, {"path": 3}):
                with self.assertRaises(ValueError):
                    tools.events("devin", {"tool_name": name, "tool_input": bad})

    def test_a_devin_patch_is_split_like_any_patch(self):
        out = tools.events("devin", {"cwd": "/r", "tool_name": "apply_patch",
                                     "tool_input": {"command": patch_of("a.py", "b.py")}})
        self.assertEqual([os.path.basename(e["tool_input"]["file_path"]) for e in out], ["a.py", "b.py"])


class ThroughTheGuards(RepoCase):
    files = {"a.py": "x = 1\n", "rules.md": "the rules\n"}

    def setUp(self):
        super().setUp()
        write(self.repo, C.CONFIG, json.dumps({"human_only_paths": ["rules.md"], "secret_paths": ["private/*"]}))

    def call(self, tool, data, name="path-guard"):
        data = dict({"cwd": self.repo, "agent_id": "a1", "session_id": "s"}, **data)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(C, "hook_input", return_value=data), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = hook.run_hook(name, tool)
        return rc, err.getvalue().strip()

    def test_gemini_writes_and_edits_of_a_human_only_file_are_denied(self):
        for action in ("write_file", "replace"):
            rc, err = self.call("gemini", {"tool_name": action, "tool_input": {"file_path": "rules.md", "content": "x"}})
            self.assertEqual(rc, 2, action)
            self.assertIn("PATH_HUMAN_ONLY", err)
            self.assertEqual(self.call("gemini", {"tool_name": action,
                                                  "tool_input": {"file_path": "a.py", "content": "x"}})[0], 0)

    def test_gemini_reads_of_a_secret_are_denied_one_by_one_or_many_at_once(self):
        rc, err = self.call("gemini", {"tool_name": "read_file", "tool_input": {"file_path": "private/notes.txt"}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", err)
        rc, err = self.call("gemini", {"tool_name": "read_many_files",
                                       "tool_input": {"include": ["a.py", "private/notes.txt"]}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", err)
        self.assertEqual(self.call("gemini", {"tool_name": "read_many_files", "tool_input": {"include": ["a.py"]}})[0], 0)
        self.assertEqual(self.call("gemini", {"tool_name": "read_many_files", "tool_input": {}})[0], 2)

    def test_a_gemini_shell_command_naming_a_secret_is_denied(self):
        rc, err = self.call("gemini", {"tool_name": "run_shell_command",
                                       "tool_input": {"command": "cat private/notes.txt"}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", err)
        self.assertEqual(self.call("gemini", {"tool_name": "run_shell_command",
                                              "tool_input": {"command": "git status"}})[0], 0)

    def test_devin_calls_are_guarded_under_its_own_names(self):
        rc, err = self.call("devin", {"tool_name": "write", "tool_input": {"path": "rules.md", "content": "x"}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_HUMAN_ONLY", err)
        rc, err = self.call("devin", {"tool_name": "read", "tool_input": {"file_path": "private/notes.txt"}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", err)
        rc, err = self.call("devin", {"tool_name": "exec", "tool_input": {"command": "cat private/notes.txt"}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", err)
        self.assertEqual(self.call("devin", {"tool_name": "edit", "tool_input": {"path": "a.py"}})[0], 0)
        self.assertEqual(self.call("devin", {"tool_name": "exec", "tool_input": {"command": "git status"}})[0], 0)

    def test_a_devin_file_call_with_no_path_is_denied(self):
        rc, err = self.call("devin", {"tool_name": "write", "tool_input": {"content": "x"}})
        self.assertEqual(rc, 2)
        self.assertIn("IRONPALE_CRASH", err)

    def test_the_new_hook_settings_are_human_only(self):
        for tool, action, key in (("gemini", "write_file", "file_path"), ("devin", "write", "path")):
            for target in (".gemini/settings.json", ".devin/hooks.v1.json", ".devin/config.json"):
                rc, err = self.call(tool, {"tool_name": action, "tool_input": {key: target, "content": "{}"}})
                self.assertEqual(rc, 2, (tool, target))
                self.assertIn("PATH_HUMAN_ONLY", err)


class Install(RepoCase):
    PY = "C:/py/python.exe"

    def groups(self, s):
        return [(event, g.get("matcher"), h) for event, gs in s["hooks"].items() for g in gs for h in g["hooks"]]

    def test_gemini_gets_its_event_names_milliseconds_and_no_unknown_key(self):
        s = install.merge({}, python=self.PY, tool="gemini")
        groups = self.groups(s)
        self.assertEqual(sorted({e for e, _, _ in groups}), ["AfterTool", "BeforeTool"])
        self.assertEqual(sorted(h["timeout"] for _, _, h in groups), [15000, 15000, 30000])
        self.assertTrue(all(set(h) == {"type", "command", "timeout", "description"} for _, _, h in groups))
        self.assertTrue(all(h["command"].endswith(" --tool gemini") for _, _, h in groups))
        self.assertEqual(install._names(s), {"path-guard", "spin-lock", "spin-post"})
        self.assertTrue(install.settings_path(self.repo, "gemini").replace("\\", "/").endswith("/.gemini/settings.json"))

    def test_a_gemini_command_starts_with_the_call_sign_on_windows_only(self):
        self.assertTrue(install.command("path-guard", self.PY, "gemini", windows=True).startswith('& "C:/py/python.exe" '))
        self.assertTrue(install.command("path-guard", self.PY, "gemini", windows=False).startswith('"C:/py/python.exe" '))
        self.assertTrue(install.command("path-guard", self.PY, "codex", windows=True).startswith('"C:/py/python.exe" '))
        with_sign = install.command("spin-post", self.PY, "gemini", windows=True)
        self.assertTrue(install.ours(with_sign))
        self.assertEqual(install.hook_name(with_sign), "spin-post")

    def test_devin_file_is_the_hooks_object_itself_and_a_second_install_changes_nothing(self):
        install.install(self.repo, out=lambda *_: None, tool="devin")
        path = install.settings_path(self.repo, "devin")
        self.assertTrue(path.replace("\\", "/").endswith("/.devin/hooks.v1.json"))
        first = open(path, encoding="utf-8").read()
        data = json.loads(first)
        self.assertEqual(sorted(data), ["PostToolUse", "PreToolUse"])           # no `hooks` key around it
        hooks = [h for gs in data.values() for g in gs for h in g["hooks"]]
        self.assertTrue(all(set(h) == {"type", "command", "timeout"} for h in hooks))
        self.assertEqual(sorted(h["timeout"] for h in hooks), [15, 15, 30])     # seconds
        install.install(self.repo, out=lambda *_: None, tool="devin")
        self.assertEqual(open(path, encoding="utf-8").read(), first)
        self.assertEqual(install.installed(self.repo, "devin"), set() if not all(
            os.path.exists(p) for h in hooks for p in h["command"].split('"')[1::2]) else
            {"path-guard", "spin-lock", "spin-post"})

    def test_someone_elses_devin_hook_is_kept_and_uninstall_leaves_only_it(self):
        path = install.settings_path(self.repo, "devin")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        theirs = {"PreToolUse": [{"matcher": "^exec$", "hooks": [{"type": "command", "command": "./check.sh"}]}]}
        open(path, "w", encoding="utf-8").write(json.dumps(theirs))
        install.install(self.repo, out=lambda *_: None, tool="devin")
        commands = [h["command"] for gs in json.load(open(path, encoding="utf-8")).values() for g in gs for h in g["hooks"]]
        self.assertIn("./check.sh", commands)
        self.assertEqual(len(commands), 4)
        install.uninstall(self.repo, out=lambda *_: None, tool="devin")
        self.assertEqual(json.load(open(path, encoding="utf-8")), theirs)

    def test_the_other_tools_install_is_what_it_was(self):
        for tool, key in (("claude", "statusMessage"), ("codex", "statusMessage"), ("qoder", "statusMessage")):
            s = install.merge({}, python=self.PY, tool=tool)
            self.assertTrue(all(key in h and h["timeout"] in (15, 30, 60) for _, _, h in self.groups(s)), tool)
            self.assertTrue(all(not h["command"].startswith("&") for _, _, h in self.groups(s)), tool)


if __name__ == "__main__":
    unittest.main()
