"""Tests for multi-project use: presets, init/status, guard toggles, the path guard, machine config and the Judge."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
HOME = os.environ["IRONPALE_HOME"]                 # set in tests/__init__.py: never the real ~/.ironpale

import tests  # noqa: E402
from ironpale import common as C  # noqa: E402
from ironpale import handoff, install, judge, paths, presets, project, return_check, spin  # noqa: E402
from tests.test_ironpale import RepoCase, quiet, sh, write  # noqa: E402

HOOK = os.path.join(ROOT, "ironpale", "hook.py")


def machine(cfg):
    json.dump(cfg, open(os.path.join(HOME, "config.json"), "w", encoding="utf-8"))


class Clean(RepoCase):
    def setUp(self):
        super().setUp()
        for name in os.listdir(HOME):
            os.remove(os.path.join(HOME, name))


# ---------------------------------------------------------------- presets and init
class Presets(unittest.TestCase):
    def test_purposes(self):
        money = presets.build("money", "python", C.DEFAULTS)
        self.assertEqual((money["max_open_handoffs"], money["hypotheses_per_worktree"]), (1, 1))
        self.assertIn("*mainnet*", money["human_only_paths"])
        self.assertIn(".env", money["secret_paths"])           # defaults kept, money patterns added
        self.assertIn("*mnemonic*", money["secret_paths"])
        content = presets.build("content", "python")
        self.assertNotIn("spin-post", content["guards"])       # no tests, so no spin breaker
        self.assertEqual(content["test_globs"], [])            # purpose wins over stack
        self.assertNotIn("return-check", presets.build("prototype")["guards"])

    def test_every_preset_names_real_guards(self):
        for purpose in presets.PURPOSES:
            for guard in presets.build(purpose).get("guards", []):
                self.assertIn(guard, presets.ALL_GUARDS)
        self.assertEqual(sorted(presets.ALL_GUARDS), sorted(C.DEFAULTS["guards"]))
        self.assertEqual(sorted(presets.ALL_GUARDS), sorted(h[2] for h in install.HOOKS))


class Init(Clean):
    files = {"a.py": "x = 1\n", "package.json": "{}\n", "CLAUDE.md": "# My project\n\nExisting rules.\n"}

    def test_init_is_safe_to_repeat(self):
        self.assertEqual(project.init(self.repo, "money", out=quiet), 0)
        cfg = json.load(open(os.path.join(self.repo, "ironpale.json"), encoding="utf-8"))
        self.assertEqual((cfg["purpose"], cfg["stack"]), ("money", "node"))            # stack detected
        md = open(os.path.join(self.repo, "CLAUDE.md"), encoding="utf-8").read()
        self.assertTrue(md.startswith("# My project\n\nExisting rules."))             # the user's text is untouched
        self.assertIn("At most 1 open", md)
        self.assertIn("Decisions · Files · Note for next turn", md)
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".claude", "agents", "marshal.md")))
        write(self.repo, ".claude/agents/builder.md", "mine\n")
        cfg["max_open_handoffs"] = 2
        json.dump(cfg, open(os.path.join(self.repo, "ironpale.json"), "w"))
        project.init(self.repo, "prototype", out=quiet)                                # re-run with another purpose
        self.assertEqual(json.load(open(os.path.join(self.repo, "ironpale.json")))["purpose"], "money")   # config kept
        self.assertEqual(open(os.path.join(self.repo, ".claude", "agents", "builder.md")).read(), "mine\n")
        md = open(os.path.join(self.repo, "CLAUDE.md"), encoding="utf-8").read()
        self.assertEqual(md.count(project.BEGIN), 1)                                   # block replaced, not duplicated
        self.assertIn("At most 2 open", md)                                  # and follows the edited config
        project.init(self.repo, "prototype", force=True, out=quiet)
        self.assertEqual(json.load(open(os.path.join(self.repo, "ironpale.json")))["purpose"], "prototype")

    def test_principles_starters_are_added_once_and_named(self):
        lines = []
        write(self.repo, "THREAT_MODEL.md", "mine\n")
        project.init(self.repo, out=lines.append)
        self.assertIn("# Principles", open(os.path.join(self.repo, "PRINCIPLES.md"), encoding="utf-8").read())
        self.assertEqual(open(os.path.join(self.repo, "THREAT_MODEL.md")).read(), "mine\n")     # never overwritten
        self.assertIn("[INIT] THREAT_MODEL.md already exists; kept", lines)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude", "agents", "repo")))   # not an agent
        md = open(os.path.join(self.repo, "CLAUDE.md"), encoding="utf-8").read()
        self.assertIn("Read `PRINCIPLES.md` and `THREAT_MODEL.md` before deciding", md)
        status = []
        project.status(self.repo, out=status.append)
        self.assertIn("principles   PRINCIPLES.md · THREAT_MODEL.md", status)
        for name in ("builder.md", "marshal.md"):
            self.assertIn("THREAT_MODEL.md", open(os.path.join(self.repo, ".claude", "agents", name), encoding="utf-8").read())

    def test_no_principles_leaves_them_out(self):
        project.init(self.repo, principles=False, out=quiet)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "PRINCIPLES.md")))
        self.assertNotIn("PRINCIPLES.md", open(os.path.join(self.repo, "CLAUDE.md"), encoding="utf-8").read())
        status = []
        project.status(self.repo, out=status.append)
        self.assertTrue(any(l.startswith("principles   none · missing PRINCIPLES.md, THREAT_MODEL.md") for l in status))

    def test_status_reports_tuning_data(self):
        project.init(self.repo, out=quiet)
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        C.log_event(self.repo, event="spin", ticket="T-1", trigger="T1")
        lines = []
        self.assertEqual(project.status(self.repo, out=lines.append), 0)
        text = "\n".join(lines)
        for expected in ("purpose code", "open tickets 1 of 2", "spin 1", "T1 1", "key NOT found"):
            self.assertIn(expected, text)


# ---------------------------------------------------------------- guard toggles and machine-level config
class Toggles(Clean):
    def hook(self, name, data):
        return subprocess.run([sys.executable, "-I", "-B", HOOK, name], input=json.dumps(data), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", cwd=self.repo)

    def test_guard_switched_off_in_repo_config(self):
        self.hand()
        write(self.repo, "b.py", "outside\n")
        data = {"cwd": self.repo, "agent_id": "t", "last_assistant_message": "x"}
        self.assertEqual(self.hook("return-check", data).returncode, 2)
        write(self.repo, "ironpale.json", json.dumps({"guards": ["ledger"]}))
        sh("git", "add", "ironpale.json", cwd=self.repo)
        self.assertEqual(self.hook("return-check", data).returncode, 0)

    def test_layers_defaults_machine_repo(self):
        self.assertEqual(C.config(self.repo)["max_open_handoffs"], 2)
        machine({"max_open_handoffs": 5, "spin": {"no_progress": 9}})
        cfg = C.config(self.repo)
        self.assertEqual((cfg["max_open_handoffs"], cfg["spin"]["no_progress"], cfg["spin"]["same_code_reruns"]), (5, 9, 4))
        write(self.repo, "ironpale.json", json.dumps({"max_open_handoffs": 1}))
        self.assertEqual(C.config(self.repo)["max_open_handoffs"], 1)                  # the repository wins


class PathGuard(Clean):
    files = {"a.py": "x = 1\n", ".env": "K=1\n", "deploy/prod.yml": "a: 1\n"}

    def guard(self, path, tool="Edit", agent=True):
        data = {"cwd": self.repo, "tool_name": tool, "tool_input": {"file_path": os.path.join(self.repo, path)}}
        if agent:
            data["agent_id"] = "abc"
        return paths.guard(data)[0]

    hook = Toggles.hook

    def test_a_stopped_call_is_counted_by_code_and_nothing_else(self):
        project.init(self.repo, out=quiet)
        read = {"cwd": self.repo, "agent_id": "t", "tool_name": "Read", "tool_input": {"file_path": os.path.join(self.repo, ".env")}}
        self.assertEqual(self.hook("path-guard", read).returncode, 2)                    # no .env needed to be denied
        write_ = dict(read, tool_name="Write", tool_input={"file_path": os.path.join(self.repo, "ironpale.json"), "content": "{}"})
        self.assertEqual(self.hook("path-guard", write_).returncode, 2)
        main = dict(read)
        del main["agent_id"]
        self.assertEqual(self.hook("path-guard", main).returncode, 0)                   # the main session is not stopped
        denials = [e for e in C.events(self.repo) if e.get("event") == "deny"]
        self.assertEqual([(e["code"], e["tool"]) for e in denials], [("PATH_SECRET", "Read"), ("PATH_HUMAN_ONLY", "Write")])
        self.assertNotIn(".env", json.dumps(denials))                                     # no path is kept
        lines = []
        project.status(self.repo, out=lines.append)
        self.assertIn("stopped      2 call(s) in the last 7 days · PATH_SECRET 1 · PATH_HUMAN_ONLY 1", lines)
        import datetime
        later = datetime.datetime.now() + datetime.timedelta(days=8)
        self.assertEqual(project.stopped_line(self.repo, now=later), "none in the last 7 days")

    def test_init_ends_with_a_first_step_to_try(self):
        lines = []
        project.init(self.repo, out=lines.append)
        self.assertIn("ask for a sub-agent to read `.env`", lines[-1])

    def test_secret_and_human_only(self):
        write(self.repo, "ironpale.json", json.dumps({"human_only_paths": ["deploy/*"]}))
        self.assertEqual(self.guard(".env", "Read"), 2)                  # agents may not even read secrets
        self.assertEqual(self.guard("sub/.env", "Write"), 2)             # pattern without a slash matches by name
        self.assertEqual(self.guard("deploy/prod.yml", "Read"), 0)       # human-only: reading is fine
        self.assertEqual(self.guard("deploy/prod.yml", "Edit"), 2)
        self.assertEqual(self.guard("a.py"), 0)
        self.assertEqual(self.guard(".env", "Read", agent=False), 0)     # main session, a human is present
        self.hand()
        self.assertEqual(self.guard(".env", "Read", agent=False), 0)     # shared checkout: the envelope does not turn the main session into an agent

    def test_return_check_rejects_human_only_even_inside_touches(self):
        write(self.repo, "ironpale.json", json.dumps({"human_only_paths": ["deploy/*"]}))
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "cfg", cwd=self.repo)
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py", "deploy"], out=quiet)
        write(self.repo, "deploy/prod.yml", "a: 2\n")                    # e.g. written through the shell
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": "Decisions\nFiles\nNote for next turn"})
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_HUMAN_ONLY" in m for m in msgs))


class ProjectPatterns(Clean):
    def test_custom_failing_and_tamper_patterns_and_a_declared_gate_change(self):
        self.assertEqual(spin.failing_tests("CASE pay_refund: BROKEN", [r"^CASE (\S+): BROKEN"])[0], ["pay_refund"])
        diff = "diff --git a/tests/t.py b/tests/t.py\n--- a/tests/t.py\n+++ b/tests/t.py\n+TOLERANCE = 0.5"
        self.assertEqual(return_check.tampering(diff, ["tests/*"]), [])
        self.assertTrue(return_check.tampering(diff, ["tests/*"], [r"TOLERANCE\s*="]))
        self.hand(touches=("a.py", "tests"))
        write(self.repo, "tests/test_a.py", "import unittest\n@unittest.skip('x')\ndef test_a():\n    pass\n")
        report = "Decisions\nFiles: tests/test_a.py\nNote for next turn\nGate change: the test checked the old behaviour"
        self.assertEqual(return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": report})[0], 0)


# ---------------------------------------------------------------- judge
def reply(support=0.8, weakness="small_sample", harm=1.0):
    return {"model": "test-1", "answers": {"support": {"yesno": support}, "weakness": {"choice": weakness, "confidence": 0.7},
                                             "harm": {"score": harm}}}


class Judge(Clean):
    def setUp(self):
        super().setUp()
        self.sent = []
        open(os.path.join(HOME, "keys.env"), "w").write("OTHER=1\nTEST_JUDGE_KEY=test-key-value\n")

    def send(self, body, secret, timeout=10.0):
        self.sent.append((body, secret))
        return reply()

    def test_key_sources_env_then_pointer_then_home(self):
        self.assertEqual(judge.key(), "test-key-value")
        other = os.path.join(self.repo, "elsewhere.env")
        open(other, "w").write("TEST_JUDGE_KEY=from-pointer\n")
        machine({"judge": {"key_file": other}})
        self.assertEqual(judge.key(), "from-pointer")
        os.environ["TEST_JUDGE_KEY"] = "from-env"
        self.addCleanup(os.environ.pop, "TEST_JUDGE_KEY", None)
        self.assertEqual(judge.key(), "from-env")

    def test_repo_config_cannot_redirect_endpoint_or_key(self):
        write(self.repo, "ironpale.json", json.dumps({"judge": {"key_file": "evil.env", "endpoint": "https://evil.example",
                                                                  "model": "other"}}))
        judge.review("the fix works", "3 of 3 runs passed", "merge", self.repo, self.send)
        body, secret = self.sent[0]
        self.assertEqual((secret, body["model"]), ("test-key-value", tests.JUDGE_MODEL))
        self.assertTrue(tests.JUDGE_ENDPOINT.startswith("https://judge.test/"))

    def test_review_reads_typed_answers(self):
        r = judge.review("the fix works", "3 of 3 runs passed", "merge", self.repo, self.send)
        self.assertEqual((r["support"], r["weakness"], r["harm"], r["attempt"]), (0.8, "small_sample", 1.0, 1))
        self.assertIn("a score, not a verdict", judge.line(r))

    def test_leak_gate_blocks_before_the_network(self):
        code = "import os\ndef f():\n    pass\nclass A:\n    pass"
        for bad in ("SOME_API_KEY=abcdefgh12345678", "MY_JUDGE_KEY=abcdefgh12345678", "token sk-abcdefghijklmnopqrstuv", "seed: " + "ab" * 32, code, "x" * 4001):
            r = judge.review("claim", bad, "merge", self.repo, self.send)
            self.assertIn("not_connected", r, bad[:20])
        self.assertEqual(self.sent, [])                                    # nothing left the machine
        self.assertNotIn("not_connected", judge.review("claim", "primary_key = customer_id is set", "merge", self.repo, self.send))
        write(self.repo, "ironpale.json", json.dumps({"judge": {"forbidden_regex": ["customer-\\d+"]}}))
        self.assertIn("PROJECT_PATTERN", judge.review("claim", "customer-4411 paid", "merge", self.repo, self.send)["not_connected"])
        self.assertNotIn("test-key-value", json.dumps(judge.review("c", "e" * 10, "a", self.repo, self.send)))

    def test_unreachable_is_retried_refusal_is_not_score_never_invented(self):
        calls, naps = [], []

        def down(body, secret, timeout=10.0):
            calls.append(1)
            raise urllib.error.URLError("down")
        r = judge.review("c", "evidence here", "a", self.repo, down, naps.append)
        self.assertEqual((len(calls), len(naps)), (3, 2))
        self.assertTrue(r["not_connected"].startswith("UNREACHABLE"))
        self.assertEqual(judge.line(r), "not connected (UNREACHABLE: URLError)")
        os.remove(os.path.join(HOME, "keys.env"))
        self.assertIn("NO_KEY", judge.review("c", "evidence here", "a", self.repo, self.send)["not_connected"])
        bad = lambda b, s, timeout=10.0: {"answers": {"support": {"yesno": "high"}}}  # noqa: E731
        open(os.path.join(HOME, "keys.env"), "w").write("TEST_JUDGE_KEY=k\n")
        self.assertEqual(judge.review("c", "evidence here", "a", self.repo, bad)["not_connected"], "UNREADABLE_REPLY")

    def test_receipts_run_first_and_everything_is_logged(self):
        report = os.path.join(self.repo, "report.md")
        open(report, "w").write("# review\n")
        judge.judge_claim("fixed in src/missing.py:3", "a.py changed and 3 runs passed", "merge", self.repo, report, "T-1",
                          send=self.send, out=quiet)
        text = open(report, encoding="utf-8").read()
        self.assertIn("1 unresolved", text)
        self.assertIn("**Judge score:** support 0.8", text)
        self.assertIn("could not be found", self.sent[0][0]["state"]["evidence"])      # the Judge is told
        event = [e for e in C.events(self.repo) if e["event"] == "judge"][0]
        self.assertEqual((event["ticket"], event["support"], event["unresolved_receipts"]), ("T-1", 0.8, 1))

    def test_single_typed_question(self):
        send = lambda b, s, timeout=10.0: {"model": "m", "answers": {"q": {"choice": "B", "confidence": 0.9}}}  # noqa: E731
        self.assertEqual(judge.one("choice", "two titles", "which is clearer?", ["A", "B"], root=self.repo, send=send)["answer"], "B")
        with self.assertRaises(judge.JudgeError):
            judge.one("choice", "text", "q?", ["only one"], root=self.repo, send=send)



if __name__ == "__main__":
    unittest.main()
