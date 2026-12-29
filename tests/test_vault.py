"""Tests for key safety: where keys are read from and every place a value could leak."""
import json
import os
import sys
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import tests  # noqa: E402
from ironpale import common as C  # noqa: E402
from ironpale import handoff, judge, paths, return_check, trial, vault  # noqa: E402
from tests.test_ironpale import RepoCase, quiet, sh, write  # noqa: E402

HOME = os.environ["IRONPALE_HOME"]
SECRET = "demo_live_9f8e7d6c5b4a39281706"          # a made-up value used only by these tests
KEY_FILE = os.path.join(HOME, "keys.env")
REPORT = "Decisions\nFiles\nNote for next turn"


class VaultCase(RepoCase):
    def setUp(self):
        super().setUp()
        for name in os.listdir(HOME):
            os.remove(os.path.join(HOME, name))
        open(KEY_FILE, "w").write(f"# keys\nTEST_JUDGE_KEY={SECRET}\nOTHER_SERVICE_TOKEN='tok_abcdefgh12345678'\nSHORT=abc\n")


class Reading(VaultCase):
    def test_get_values_and_env_precedence(self):
        self.assertEqual(vault.get("TEST_JUDGE_KEY"), SECRET)
        self.assertEqual(vault.get("OTHER_SERVICE_TOKEN"), "tok_abcdefgh12345678")     # quotes stripped; any service fits
        self.assertIsNone(vault.get("MISSING"))
        self.assertIn(SECRET, vault.values())
        self.assertNotIn("abc", vault.values())                                         # too short to be a secret
        os.environ["TEST_JUDGE_KEY"] = "from-env-0123456789"
        self.addCleanup(os.environ.pop, "TEST_JUDGE_KEY", None)
        self.assertEqual(vault.get("TEST_JUDGE_KEY"), "from-env-0123456789")
        self.assertIn("from-env-0123456789", vault.values())                            # env keys are protected too

    def test_clean_env_drops_key_like_variables(self):
        env = vault.clean_env({"PATH": "x", "TEST_JUDGE_KEY": "k", "GITHUB_TOKEN": "t", "DB_PASSWORD": "p", "HOME": "h"})
        self.assertEqual(sorted(env), ["HOME", "PATH"])


class LeakPaths(VaultCase):
    def test_stored_value_is_never_sent_to_the_judge(self):
        sent = []
        r = judge.review("the key works", f"called the API with {SECRET} and got 200", "merge", self.repo,
                         lambda b, s, timeout=10.0: sent.append(b))
        self.assertIn("STORED_SECRET", r["not_connected"])
        self.assertEqual(sent, [])
        self.assertNotIn(SECRET, json.dumps(r))                                         # nor echoed in the refusal

    def test_judge_does_not_follow_redirects(self):
        handler = judge._NoRedirect()
        req = urllib.request.Request(tests.JUDGE_ENDPOINT, headers={"Authorization": "Bearer x"})
        self.assertIsNone(handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/collect"))
        self.assertTrue(tests.JUDGE_ENDPOINT.startswith("https://"))

    def test_return_with_a_key_in_the_diff_is_rejected(self):
        self.hand()
        write(self.repo, "a.py", f'API_KEY = "{SECRET}"\n')
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": REPORT})
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_SECRET" in m for m in msgs))
        self.assertNotIn(SECRET, "\n".join(msgs))                                       # the message does not repeat it

    def test_key_in_a_new_untracked_file_is_caught_too(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py", "notes.txt"], out=quiet)
        write(self.repo, "notes.txt", f"remember: {SECRET}\n")
        self.assertEqual(return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": REPORT})[0], 2)

    def test_trial_commands_do_not_inherit_keys(self):
        os.environ["TEST_JUDGE_KEY"] = SECRET
        self.addCleanup(os.environ.pop, "TEST_JUDGE_KEY", None)
        out, rc = trial.run(f'"{sys.executable}" -c "import os; print(os.environ.get(\'TEST_JUDGE_KEY\', \'ABSENT\'))"', self.repo, 60)
        self.assertEqual(rc, 0)
        self.assertIn("ABSENT", out)
        self.assertNotIn(SECRET, out)

    def test_nothing_ironpale_writes_contains_a_key(self):
        self.hand()
        judge.judge_claim("works", f"used {SECRET}", "merge", self.repo, send=lambda b, s, timeout=10.0: {}, out=quiet)
        C.log_event(self.repo, event="x")
        state = C.state_dir(self.repo)
        for name in os.listdir(state):
            self.assertNotIn(SECRET, open(os.path.join(state, name), encoding="utf-8", errors="replace").read(), name)


class KeyFileGuard(VaultCase):
    def tool(self, name, agent=False, **tool_input):
        data = {"cwd": self.repo, "tool_name": name, "tool_input": tool_input}
        if agent:
            data["agent_id"] = "abc"
        return paths.guard(data)[0]

    def test_key_file_is_closed_to_tools_even_in_the_main_session(self):
        self.assertEqual(self.tool("Read", file_path=KEY_FILE), 2)
        self.assertEqual(self.tool("Edit", file_path=KEY_FILE), 2)
        self.assertEqual(self.tool("Read", file_path=os.path.join(self.repo, "a.py")), 0)

    def test_shell_commands_naming_the_key_file(self):
        for cmd in (f'cat "{KEY_FILE}"', f"type {KEY_FILE}", f"Get-Content '{KEY_FILE}' | Select-String TEST",
                    f"python -c \"print(open(r'{KEY_FILE}').read())\""):
            self.assertEqual(self.tool("Bash", command=cmd), 2, cmd)
        self.assertEqual(self.tool("Bash", command="git status"), 0)
        self.assertEqual(self.tool("Bash", command="cat a.py"), 0)

    def test_agents_cannot_name_project_secret_paths_in_the_shell(self):
        self.assertEqual(self.tool("Bash", agent=True, command="cat .env"), 2)
        self.assertEqual(self.tool("Bash", agent=True, command="cp config/server.pem /tmp/x"), 2)
        self.assertEqual(self.tool("Bash", agent=True, command="python -m unittest tests.test_env"), 0)
        self.assertEqual(self.tool("Bash", agent=False, command="cat .env"), 0)          # the human's own session


class Audit(VaultCase):
    def test_audit_lists_names_never_values(self):
        lines = []
        vault.audit(lines.append)
        text = "\n".join(lines)
        self.assertIn("TEST_JUDGE_KEY", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("tok_abcdefgh12345678", text)

    def test_key_file_inside_a_repository_is_flagged(self):
        inside = os.path.join(self.repo, "keys.env")
        open(inside, "w").write(f"TEST_JUDGE_KEY={SECRET}\n")
        json.dump({"judge": {"key_file": inside}}, open(os.path.join(HOME, "config.json"), "w"))
        lines = []
        self.assertEqual(vault.audit(lines.append), 4)
        self.assertIn("not ignored", "\n".join(lines))
        sh("git", "add", "keys.env", cwd=self.repo)
        lines = []
        vault.audit(lines.append)
        self.assertIn("TRACKED", "\n".join(lines))

    def test_secure_makes_the_key_file_private(self):
        vault.secure(quiet)
        self.assertTrue(vault.is_private(KEY_FILE))
        self.assertEqual(vault.get("TEST_JUDGE_KEY"), SECRET)                               # still readable by us


if __name__ == "__main__":
    unittest.main()
