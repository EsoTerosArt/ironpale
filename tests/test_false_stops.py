"""Stops that were wrong, each next to the calls that must stay stopped: code that looks like a key file, the
main session standing in a ticket's worktree, words in a report that are not files, and one record per unresolved return."""
import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.test_ironpale import RepoCase, quiet, sh, write
from tests.test_receipts_seen import FILES, result, use
from ironpale import common as C
from ironpale import handoff, paths, presets, receipts, return_check, shell_guard


class CodeIsNotAKeyFile(RepoCase):
    def rc(self, command, tool="Bash"):
        rc, msg = paths.guard({"cwd": self.repo, "tool_name": tool, "agent_id": "t", "tool_input": {"command": command}})
        self.assertIn("PATH_SECRET" if rc else "", msg)
        return rc

    def test_a_property_in_code_and_a_search_pattern_pass(self):
        for cmd in ("""node -e "document.onkeydown = e => { if (e.key === 'Enter') go(e.key); }" """,
                    "cat > ui.js <<'EOF'\nif (ev.key === 'Escape') close();\nreturn cfg.key || cfg.pem;\nEOF",
                    "python - <<'EOF'\nprint(sorted(rows, key=lambda w: w.key))\nEOF",
                    'grep -rn "e.key" src', "grep -rn e.key src", "rg -A 3 'pageCache.key' src",
                    r'grep -rnE "\.env" src', r"grep -v '^./\.env' list.txt", r'grep -rn "process\.env" src',
                    r"git grep -n 'process\\.env'",
                    "find . -type f ! -name .env -newer a.py", "find . -not -name '.env' | head",
                    "grep -rn --exclude=.env TOKEN ."):
            self.assertEqual(self.rc(cmd), 0, cmd)
        self.assertEqual(self.rc("Select-String -Path src/a.js -Pattern 'e.key'", "PowerShell"), 0)

    def test_a_real_key_file_stays_denied(self):
        for cmd in ("cat server.key", 'cat "server.key"', "cat certs/server.key", "cp server.key /tmp/x", "cat < server.key",
                    "cat ./server.pem", "openssl rsa -in server.key", "openssl genrsa -out server.key", "x --key=server.key",
                    'x --key="server.key"', "echo hi > server.key", 'echo "$(cat server.key)"', 'cat "my server.key"',
                    "python -c \"print(open('server.key').read())\"", "node -e \"fs.readFileSync(`server.key`)\"",
                    "python - <<'EOF'\nprint(open('server.key').read())\nEOF", "cat <<EOF | xargs cat\nserver.key\nEOF",
                    'bash -c "cd certs; cat server.key"', "bash <<'EOF'\ncd certs; cat server.key\nEOF",
                    'ssh host "cd certs; cat server.key"', "python -c \"import os; os.system('cat server.key')\"",
                    "grep -f server.key a.py", "grep '' server.key", 'grep "e.key" src && cat e.key', "grep x server.key",
                    "cat .env", "cat ./.env", "source .env", "grep -r x .env", r"type config\.env",
                    r'grep "x" "config\.env"', r"cat .env | grep '\.env'", "find . -name .env -exec cat {} +",
                    "find . ! -name .env; cat .env", "tar cf x.tar --exclude=a .env"):
            self.assertEqual(self.rc(cmd), 2, cmd)
        self.assertEqual(self.rc("Get-Content server.key", "PowerShell"), 2)
        self.assertEqual(self.rc("Select-String -Path server.key -Pattern x", "PowerShell"), 2)

    def test_the_money_words_stay_denied(self):
        cfg = {"secret_paths": presets.build("money", "node", C.DEFAULTS)["secret_paths"]}
        write(self.repo, C.CONFIG, json.dumps(cfg))
        for cmd in ("grep -rn PRIVATE_KEY .", "cat ops/mnemonic.txt", "cat x.keystore"):
            self.assertEqual(self.rc(cmd), 2, cmd)


class MainSessionInATicketsWorktree(RepoCase):
    def setUp(self):
        super().setUp()
        self.wt = self.repo + "_wt"
        sh("git", "worktree", "add", "-q", self.wt, "-b", "side", cwd=self.repo)
        self.addCleanup(shutil.rmtree, self.wt, True)
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.wt, ["a.py"], out=quiet), 0)
        self.projects = tempfile.mkdtemp(prefix="ip_projects_")
        self.addCleanup(shutil.rmtree, self.projects, True)

    def write_env(self, started, filed=None, **who):
        """A Write outside the ticket's file set, from a session started in `started` and filed under `filed`."""
        slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(filed or started))
        transcript = os.path.join(self.projects, slug, "s.jsonl")
        write(self.projects, slug + "/s.jsonl", "{}\n")
        env = {"IRONPALE_CLAUDE_PROJECTS": self.projects, "CLAUDE_PROJECT_DIR": started or ""}
        data = {"cwd": self.wt, "tool_name": "Write", "transcript_path": transcript,
                "tool_input": {"file_path": os.path.join(self.wt, "b.py")}}
        data.update(who)
        with mock.patch.dict(os.environ, env):
            return paths.guard(data)[0], C.bound(C.envelope(self.wt), data, self.wt)

    def test_the_main_session_is_free_there(self):
        self.assertEqual(self.write_env(self.repo), (0, False))

    def test_everyone_else_is_still_bound(self):
        self.assertEqual(self.write_env(self.repo, agent_id="t"), (2, True))               # a sub-agent
        self.assertEqual(self.write_env(self.wt), (2, True))                               # a session started there
        self.assertEqual(self.write_env(self.repo, filed=self.wt), (2, True))              # the two signs disagree
        self.assertEqual(self.write_env(self.wt, filed=self.repo), (2, True))
        self.assertEqual(self.write_env(self.repo, transcript_path=None), (2, True))       # nothing to go by
        self.assertEqual(self.write_env(self.repo, transcript_path=os.path.join(self.repo, "a.py")), (2, True))

    def test_an_agent_may_read_its_envelope_from_python(self):
        ok = "python -I -c \"import json; print(json.load(open('.ironpale_envelope.json'))['touches'])\""
        self.assertEqual(shell_guard.check_coordinator_commands(ok, C.config(self.wt))[0], 0)
        bad = "python -c \"open('.ironpale_envelope.json'); import ironpale.hook\""
        self.assertEqual(shell_guard.check_coordinator_commands(bad, C.config(self.wt))[0], 2)


class ReportWords(RepoCase):
    files = FILES

    def test_code_names_and_shortened_paths(self):
        self.assertEqual(receipts.lint("changed with sed/str.replace", self.repo), (0, []))
        self.assertEqual(receipts.lint_seen(r"see ...\notes-x.txt", self.repo, seen="wrote C:/x/notes-x.txt")[1], [])
        for text in (r"see ...\notes-x.txt", "see src/str.replace", "see lib/str.py", "see sed/str.replace:4", "see lib/pay.ts"):
            self.assertEqual(len(receipts.lint_seen(text, self.repo, seen="nothing")[1]), 1, text)


class OneRecord(RepoCase):
    def test_an_unresolved_return_is_recorded_once_and_again_after_a_new_handoff(self):
        def stop():
            return return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": "no sections"})[0]

        def records():
            return len([e for e in C.events(self.repo) if e["event"] == "return_unresolved"])
        self.hand()
        self.assertEqual([stop() for _ in range(8)], [2, 2, 0, 0, 0, 0, 0, 0])
        self.assertEqual(records(), 1)
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], force="again", out=quiet)
        self.assertEqual([stop() for _ in range(3)], [2, 2, 0])
        self.assertEqual(records(), 2)


if __name__ == "__main__":
    unittest.main()
