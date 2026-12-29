"""One file, several spellings: through a linked folder (macOS keeps /tmp and the temp folder behind links) or in another
letter case. A guard that compares the spelling lets the second one through. Each case comes with a neighbour that passes."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_ironpale import RepoCase, write
from tests.test_locked import make_link
from ironpale import caller, paths, vault
from ironpale import common as C


class ThroughALink(RepoCase):
    def setUp(self):
        super().setUp()
        self.side = tempfile.mkdtemp(prefix="ip_link_")
        self.addCleanup(shutil.rmtree, self.side, True)
        self.link = os.path.join(self.side, "way")
        if not make_link(self.link, self.repo):
            self.skipTest("links cannot be made here")
        self.addCleanup(lambda: (os.remove if os.path.islink(self.link) and os.name != "nt" else os.rmdir)(self.link))
        self.hand(("a.py",))

    def call(self, tool, *parts):
        return paths.guard({"cwd": self.repo, "agent_id": "t", "tool_name": tool,
                            "tool_input": {"file_path": os.path.join(self.link, *parts)}})

    def test_the_rules_hold_for_a_path_through_the_link(self):
        for tool, name, code in (("Edit", "b.py", "PATH_TOUCHES"), ("Read", ".env", "PATH_SECRET"),
                                 ("Write", C.ENVELOPE, "PATH_ENVELOPE"), ("Edit", ".claude/settings.json", "PATH_HUMAN_ONLY")):
            rc, msg = self.call(tool, *name.split("/"))
            self.assertEqual(rc, 2, name)
            self.assertIn(code, msg)

    def test_the_tickets_own_file_passes_through_the_link(self):
        self.assertEqual(self.call("Edit", "a.py")[0], 0)
        self.assertEqual(self.call("Read", "b.py")[0], 0)

    def test_a_shell_command_naming_a_secret_through_the_link(self):
        run = lambda name: paths.guard({"cwd": self.repo, "agent_id": "t", "tool_name": "Bash", "tool_input": {  # noqa: E731
            "command": "cat " + os.path.join(self.link, name).replace("\\", "/")}})[0]
        self.assertEqual((run(".env"), run("a.py")), (2, 0))

    def test_below(self):
        self.assertEqual(C.below(os.path.join(self.link, "new", "x.py"), self.repo), "new/x.py")      # not there yet
        self.assertEqual(C.below(os.path.join(self.repo, "a.py"), self.repo), "a.py")
        self.assertIsNone(C.below(os.path.join(self.side, "a.py"), self.repo))
        self.assertIsNone(C.below(self.repo + "_other/a.py", self.repo))

    def test_the_key_file_through_the_link(self):
        write(self.repo, "keys.env", "X_KEY=1\n")
        with mock.patch.object(vault, "key_files", lambda: [os.path.join(self.repo, "keys.env")]):
            self.assertIn("PATH_KEY_FILE", self.call("Read", "keys.env")[1])
            self.assertEqual(self.call("Read", "a.py")[0], 0)


class LetterCase(RepoCase):
    def test_another_letter_case_is_the_same_rule(self):
        self.assertTrue(C.matches(".ENV", [".env"]))
        self.assertTrue(C.matches("Keys/Server.PEM", ["*.pem"]))
        self.assertFalse(C.matches("environment.py", [".env"]))
        for name in (".Claude/Settings.json", ".CODEX/hooks.json"):
            rc, msg = paths.guard({"cwd": self.repo, "agent_id": "t", "tool_name": "Write",
                                   "tool_input": {"file_path": os.path.join(self.repo, *name.split("/"))}})
            self.assertEqual(rc, 2, name)
            self.assertIn("PATH_HUMAN_ONLY", msg)

    def test_the_repository_itself_in_another_letter_case(self):
        other = os.path.join(os.path.dirname(self.repo), os.path.basename(self.repo).upper())
        if not os.path.isdir(other):
            self.skipTest("this file system tells letter case apart")
        self.assertEqual(C.below(os.path.join(other, "b.py"), self.repo), "b.py")

    def test_macos_paths_are_compared_without_letter_case(self):
        with mock.patch.object(C.sys, "platform", "darwin"):
            self.assertEqual(C.same_path(os.path.join(self.repo, "A.py")), C.same_path(os.path.join(self.repo, "a.py")))


class ProcessTable(unittest.TestCase):
    TABLE = ("    1     0 /sbin/launchd\n  410     1 /Applications/Some App.app/Contents/MacOS/Some App\n"
             "  512   410 claude\n  600   512 /bin/zsh\nnot a row\n")

    def test_ps_output_is_read(self):
        self.assertEqual(caller._ps_table(self.TABLE),
                         {1: (0, "launchd"), 410: (1, "Some App"), 512: (410, "claude"), 600: (512, "zsh")})

    @unittest.skipIf(os.name == "nt", "ps is not on Windows")
    def test_without_proc_the_parents_come_from_ps(self):
        with mock.patch.object(caller.os.path, "isdir", lambda p: False):
            self.assertTrue(caller._ancestors())


if __name__ == "__main__":
    unittest.main()
