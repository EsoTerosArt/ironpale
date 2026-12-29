"""Codex and Qoder: their hook input goes through the same guards, and `install --tool` writes their settings.

The inputs follow the vendors' documented hook payloads (Codex: `Bash` with a command string, `apply_patch` with the
patch text in `tool_input.command`; Qoder CLI: Claude Code's own shape; Qoder IDE: its own action names). The tools
themselves are not run here: this is the payload contract, not a live run. Each denial comes
with the call that must still pass.
"""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from tests.test_ironpale import RepoCase, write
from ironpale import common as C
from ironpale import hook, install, tools

PATCH = """*** Begin Patch
*** Update File: a.py
@@
-x = 1
+x = 2
*** Add File: new.py
+y = 1
*** Delete File: old.py
*** Update File: b.py
*** Move to: c.py
*** End Patch"""


def patch_of(*names):
    return "*** Begin Patch\n" + "".join(f"*** Update File: {n}\n@@\n-a\n+b\n" for n in names) + "*** End Patch"


class PatchReading(unittest.TestCase):
    def test_every_file_a_patch_names_is_found_with_its_action(self):
        self.assertEqual(tools.patch_files(PATCH), [("Edit", "a.py"), ("Write", "new.py"), ("Edit", "old.py"),
                                                    ("Edit", "b.py"), ("Write", "c.py")])

    def test_a_patch_is_split_into_one_event_per_file(self):
        out = tools.events("codex", {"cwd": "/r", "tool_name": "apply_patch", "tool_input": {"command": PATCH}})
        self.assertEqual([(e["tool_name"], os.path.basename(e["tool_input"]["file_path"])) for e in out],
                         [("Edit", "a.py"), ("Write", "new.py"), ("Edit", "old.py"), ("Edit", "b.py"), ("Write", "c.py")])
        self.assertTrue(all("command" not in e["tool_input"] for e in out))  # a patch is never read as a shell line
        self.assertTrue(all(e["cwd"] == "/r" for e in out))
        self.assertTrue(all(os.path.isabs(e["tool_input"]["file_path"]) for e in out))   # anchored at the event's cwd

    def test_a_patch_that_names_no_file_cannot_be_read(self):
        for bad in ("", "*** Begin Patch\n*** End Patch", None, ["apply_patch"]):
            with self.assertRaises(ValueError):
                tools.events("codex", {"tool_name": "apply_patch", "tool_input": {"command": bad}})

    def test_a_codex_shell_call_is_passed_as_a_shell_call(self):
        out = tools.events("codex", {"tool_name": "Bash", "tool_input": {"command": "git status"}})
        self.assertEqual(out, [{"tool_name": "Bash", "tool_input": {"command": "git status"}}])
        self.assertEqual(tools.events("claude", {"cwd": "/r", "tool_input": {"file_path": "a.py"}})[0]["tool_input"],
                         {"file_path": "a.py"})                              # Claude Code's input is left exactly as sent
        out = tools.events("codex", {"tool_name": "Bash", "tool_input": {"command": ["cat", "my keys.env"]}})
        self.assertEqual(out[0]["tool_input"]["command"], "cat 'my keys.env'")

    def test_codex_shell_output_is_read_as_stdout(self):
        out = tools.events("codex", {"tool_name": "Bash", "tool_input": {"command": "t"},
                                     "tool_response": {"output": "FAILED (failures=1)", "exit_code": 1}})
        self.assertEqual(out[0]["tool_response"], {"stdout": "FAILED (failures=1)", "stderr": ""})
        kept = {"stdout": "a", "stderr": "b"}
        self.assertEqual(tools.events("codex", {"tool_name": "Bash", "tool_response": kept})[0]["tool_response"], kept)

    def test_qoder_cli_input_is_claude_codes_and_its_ide_names_are_mapped(self):
        data = {"cwd": "/r", "tool_name": "Write", "tool_input": {"file_path": "/r/a.py", "content": "x"}}
        self.assertEqual(tools.events("qoder", data), [data])
        out = tools.events("qoder", {"tool_name": "create_file", "tool_input": {"file_path": "a.py", "file_content": "x"}})
        self.assertEqual((out[0]["tool_name"], out[0]["tool_input"]), ("Write", {"file_path": "a.py", "content": "x"}))
        self.assertEqual(tools.events("qoder", {"tool_name": "run_in_terminal",
                                                "tool_input": {"command": "ls"}})[0]["tool_name"], "Bash")


class ThroughTheGuards(RepoCase):
    files = {"a.py": "x = 1\n", "rules.md": "the rules\n"}

    def setUp(self):
        super().setUp()
        write(self.repo, C.CONFIG, json.dumps({"human_only_paths": ["rules.md"], "secret_paths": ["private/*"]}))

    def call(self, tool, data, name="path-guard"):
        data = dict({"cwd": self.repo, "agent_id": "a1", "session_id": "s", "hook_event_name": "PreToolUse"}, **data)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(C, "hook_input", return_value=data), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = hook.run_hook(name, tool)
        return rc, err.getvalue().strip()

    def test_a_codex_patch_on_a_human_only_file_is_denied_even_among_allowed_ones(self):
        rc, err = self.call("codex", {"tool_name": "apply_patch", "tool_input": {"command": patch_of("a.py", "rules.md")}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_HUMAN_ONLY", err)
        self.assertIn("rules.md", err)
        self.assertEqual(self.call("codex", {"tool_name": "apply_patch", "tool_input": {"command": patch_of("a.py")}}),
                         (0, ""))

    def test_a_codex_patch_on_the_hook_settings_is_denied(self):
        for target in (".codex/hooks.json", ".codex/config.toml", ".qoder/settings.json"):
            rc, err = self.call("codex", {"tool_name": "apply_patch", "tool_input": {"command": patch_of(target)}})
            self.assertEqual(rc, 2, target)
            self.assertIn("PATH_HUMAN_ONLY", err)

    def test_a_codex_patch_that_cannot_be_read_is_denied(self):
        rc, err = self.call("codex", {"tool_name": "apply_patch", "tool_input": {"command": "+just text"}})
        self.assertEqual(rc, 2)
        self.assertIn("IRONPALE_CRASH", err)

    def test_a_codex_shell_command_naming_a_secret_is_denied(self):
        rc, err = self.call("codex", {"tool_name": "Bash", "tool_input": {"command": "cat private/notes.txt"}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", err)
        self.assertEqual(self.call("codex", {"tool_name": "Bash", "tool_input": {"command": "git status"}})[0], 0)

    def test_qoder_writes_are_guarded_by_both_names(self):
        for action, key in (("Write", "content"), ("create_file", "file_content")):
            rc, err = self.call("qoder", {"tool_name": action, "tool_input": {"file_path": "rules.md", key: "x"}})
            self.assertEqual(rc, 2, action)
            self.assertIn("PATH_HUMAN_ONLY", err)
            self.assertEqual(self.call("qoder", {"tool_name": action, "tool_input": {"file_path": "a.py", key: "x"}})[0], 0)


class Install(RepoCase):
    PY = "C:/py/python.exe"

    def test_codex_gets_its_own_file_its_matchers_and_the_tool_on_each_command(self):
        s = install.merge({}, python=self.PY, tool="codex")
        groups = [(event, g.get("matcher"), h["command"]) for event, gs in s["hooks"].items() for g in gs
                  for h in g["hooks"]]
        self.assertEqual(sorted((e, m) for e, m, _ in groups),
                         [("PostToolUse", "Bash"), ("PreToolUse", "Bash|apply_patch"), ("PreToolUse", "apply_patch")])
        self.assertTrue(all(c.endswith(" --tool codex") for _, _, c in groups))
        self.assertEqual(install._names(s), {"path-guard", "spin-lock", "spin-post"})
        self.assertTrue(install.settings_path(self.repo, "codex").replace("\\", "/").endswith("/.codex/hooks.json"))

    def test_the_claude_install_is_what_it_was(self):
        s = install.merge({}, python=self.PY)
        commands = [h["command"] for gs in s["hooks"].values() for g in gs for h in g["hooks"]]
        self.assertEqual(len(commands), 7)
        self.assertTrue(all("--tool" not in c for c in commands))
        self.assertEqual(s["hooks"]["PreToolUse"][0]["matcher"],
                         "Read|Edit|Write|NotebookEdit|MultiEdit|Bash|PowerShell|Agent|Task")

    def test_a_hook_name_is_read_before_the_tool(self):
        self.assertEqual(install.hook_name('"p" -I -B "C:/x/ironpale/hook.py" path-guard --tool codex'), "path-guard")
        self.assertEqual(install.hook_name('"p" -I -B "C:/x/ironpale/hook.py" ledger'), "ledger")
        self.assertEqual(install.hook_name("echo hi"), "")

    def test_install_and_uninstall_touch_only_their_tools_file(self):
        quiet = lambda *_: None  # noqa: E731
        install.install(self.repo, out=quiet, tool="qoder")
        install.install(self.repo, out=quiet, tool="codex")
        self.assertFalse(os.path.exists(install.settings_path(self.repo)))          # no Claude settings were written
        self.assertEqual(install.installed(self.repo, "qoder"), {"path-guard", "spin-lock", "spin-post"})
        self.assertEqual(install.installed(self.repo), {"path-guard", "spin-lock", "spin-post"})
        install.install(self.repo, out=quiet, tool="codex")                         # idempotent
        self.assertEqual(len(json.load(open(install.settings_path(self.repo, "codex")))["hooks"]["PreToolUse"]), 2)
        install.uninstall(self.repo, out=quiet, tool="codex")
        self.assertEqual(install.installed(self.repo, "codex"), set())
        self.assertEqual(install.installed(self.repo, "qoder"), {"path-guard", "spin-lock", "spin-post"})

    def test_install_says_what_is_not_there_yet_and_what_the_user_must_do(self):
        lines = []
        install.install(self.repo, out=lines.append, tool="codex")
        text = "\n".join(lines)
        self.assertIn("return-check", text)
        self.assertIn("/hooks", text)


if __name__ == "__main__":
    unittest.main()
