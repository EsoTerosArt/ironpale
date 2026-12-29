"""Boundary rules kept as settings: links, dirty worktrees, denied commands, denied agent types, writes
outside the repository, the Judge's report label. Each case comes with the call that must pass."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tests.test_ironpale import RepoCase, quiet, sh, write
from ironpale import common as C
from ironpale import handoff, judge, paths


def bash(repo, command, **who):
    data = {"cwd": repo, "tool_name": "Bash", "tool_input": {"command": command}}
    data.update(who)
    return paths.guard(data)


def make_link(link, target):
    """A junction on Windows (no admin rights needed), a symlink elsewhere. -> True if made."""
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True, text=True)
        return r.returncode == 0
    os.symlink(target, link)
    return True


class Links(RepoCase):
    def test_creating_a_link_is_denied_in_every_session_searching_for_the_word_is_not(self):
        for cmd in ("mklink /J data C:/real", "cmd //c mklink /J a b", "ln -s ../real data",
                    "New-Item -ItemType Junction -Path a -Target b", "echo x && ln -sf a b"):
            rc, msg = bash(self.repo, cmd)
            self.assertEqual(rc, 2, cmd)
            self.assertIn("SHELL_LINK", msg)
        for cmd in ("grep -rn mklink .", "ln -l", "echo ln", "git log --oneline"):
            self.assertEqual(bash(self.repo, cmd)[0], 0, cmd)

    def test_deleting_a_folder_that_holds_a_link_is_denied_a_plain_folder_is_not(self):
        target = tempfile.mkdtemp(prefix="ip_target_")
        self.addCleanup(shutil.rmtree, target, True)
        write(target, "precious.txt", "keep\n")
        holder = os.path.join(self.repo, "holder")
        os.makedirs(holder)
        if not make_link(os.path.join(holder, "data"), target):
            self.skipTest("links cannot be made here")
        self.addCleanup(lambda: subprocess.run(["cmd", "/c", "rmdir", os.path.join(holder, "data")]) if os.name == "nt"
                        else os.unlink(os.path.join(holder, "data")))
        for cmd in ("rm -rf holder", "Remove-Item -Recurse -Force holder", "cmd //c rmdir /s /q holder"):
            rc, msg = bash(self.repo, cmd)
            self.assertEqual(rc, 2, cmd)
            self.assertIn("SHELL_LINK_DELETE", msg)
        os.makedirs(os.path.join(self.repo, "plain"))
        write(self.repo, "plain/x.txt", "x\n")
        self.assertEqual(bash(self.repo, "rm -rf plain")[0], 0)

    def test_a_dirty_worktree_cannot_be_force_removed_a_clean_one_can(self):
        wt = os.path.join(os.path.dirname(self.repo), os.path.basename(self.repo) + "_wt")
        sh("git", "worktree", "add", "-q", wt, "-b", "side", cwd=self.repo)
        self.addCleanup(shutil.rmtree, wt, True)
        self.assertEqual(bash(self.repo, f"git worktree remove --force {wt}")[0], 0)
        write(wt, "unsaved_report.md", "review\n")
        rc, msg = bash(self.repo, f"git worktree remove --force {wt}")
        self.assertEqual(rc, 2)
        self.assertIn("SHELL_DIRTY_WORKTREE", msg)

    def test_the_switch_turns_it_off(self):
        write(self.repo, C.CONFIG, json.dumps({"link_guard": False}))
        self.assertEqual(bash(self.repo, "mklink /J data C:/real")[0], 0)


class DeniedCommands(RepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo, C.CONFIG, json.dumps({"agent_commands_denied": [[r"\bgit\s+push\b", "publishing"],
                                                                          [r"\bgit\s+merge\b", "merging is the coordinator's"]]}))

    def test_a_bound_agent_is_denied_the_coordinator_is_not(self):
        self.hand()
        rc, msg = bash(self.repo, "git push origin main", agent_id="t")
        self.assertEqual(rc, 2)
        self.assertIn("publishing", msg)
        self.assertEqual(bash(self.repo, "git status", agent_id="t")[0], 0)
        self.assertEqual(bash(self.repo, "git push origin main")[0], 0)            # main session

    def test_without_an_envelope_an_agent_is_not_bound(self):
        self.assertEqual(bash(self.repo, "git push", agent_id="t")[0], 0)

    def test_the_envelope_allows_one_exact_command_and_nothing_around_it(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet, allow_commands=[r"git merge old-branch"])
        self.assertEqual(bash(self.repo, "git merge old-branch", agent_id="t")[0], 0)
        self.assertEqual(bash(self.repo, "git merge other-branch", agent_id="t")[0], 2)
        self.assertEqual(bash(self.repo, "git merge old-branch && git push", agent_id="t")[0], 2)
        e = [x for x in C.events(self.repo) if x["event"] == "handoff"][-1]
        self.assertEqual(e["allowed_commands"], ["git merge old-branch"])


class AgentTypes(RepoCase):
    def start(self, kind):
        return paths.guard({"cwd": self.repo, "tool_name": "Agent", "tool_input": {"subagent_type": kind, "prompt": "x"}})

    def test_denied_types_are_refused_others_start(self):
        write(self.repo, C.CONFIG, json.dumps({"denied_agent_types": ["", "general-purpose"]}))
        for kind in ("", "general-purpose"):
            rc, msg = self.start(kind)
            self.assertEqual(rc, 2, kind)
            self.assertIn("AGENT_TYPE", msg)
        self.assertEqual(self.start("Explore")[0], 0)

    def test_nothing_is_refused_by_default(self):
        self.assertEqual(self.start("")[0], 0)


class WritesOutside(RepoCase):
    def write_to(self, path, **who):
        data = {"cwd": self.repo, "tool_name": "Write", "tool_input": {"file_path": path}}
        data.update(who or {"agent_id": "t"})
        return paths.guard(data)

    def test_a_bound_agent_writes_outside_only_under_temp(self):
        self.hand()
        self.assertEqual(self.write_to(os.path.join(tempfile.gettempdir(), "ip_scratch.txt"))[0], 0)
        rc, msg = self.write_to(os.path.join(os.path.expanduser("~"), "ip_not_here.txt"))
        self.assertEqual(rc, 2)
        self.assertIn("PATH_OUTSIDE", msg)
        self.assertEqual(self.write_to(os.path.join(os.path.expanduser("~"), "ip_not_here.txt"), cwd=self.repo)[0], 0)

    def test_anywhere_turns_it_off(self):
        write(self.repo, C.CONFIG, json.dumps({"agent_write_outside": "anywhere"}))
        self.hand()
        self.assertEqual(self.write_to(os.path.join(os.path.expanduser("~"), "ip_not_here.txt"))[0], 0)


class Defaults(RepoCase):
    def test_keys_env_is_a_secret_path(self):
        self.hand()
        rc, msg = paths.guard({"cwd": self.repo, "agent_id": "t", "tool_name": "Read",
                               "tool_input": {"file_path": os.path.join(self.repo, "keys.env")}})
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", msg)

    def test_the_judge_line_uses_the_projects_label(self):
        def down(*a, **k):
            raise judge.JudgeError("UNREACHABLE test")
        lines = []
        judge.judge_claim("c", "e", "a", self.repo, send=down, sleep=lambda s: None, out=lines.append)
        self.assertTrue(any(x.startswith("**Judge score:**") for x in lines), lines)
        write(self.repo, C.CONFIG, json.dumps({"judge_label": "Points"}))
        lines = []
        judge.judge_claim("c", "e", "a", self.repo, send=down, sleep=lambda s: None, out=lines.append)
        self.assertTrue(any(x.startswith("**Points:**") for x in lines), lines)


if __name__ == "__main__":
    unittest.main()
