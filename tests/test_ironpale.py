"""Tests for IronPale. Standard library only: `python -m unittest discover -s tests -t .` from the project root."""
import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from ironpale import handoff, install, ledger, receipts, return_check, spin, trial, turn_limit  # noqa: E402

HOOK = os.path.join(ROOT, "ironpale", "hook.py")
LIMITS = C.DEFAULTS["spin"]
UNIT_FAIL = "FAIL: test_a (m.T.test_a)\nTraceback...\nAssertionError: 1 != 2\nFAILED (failures=1)"
UNIT_FAIL2 = "FAIL: test_a (m.T.test_a)\nERROR: test_b (m.T.test_b)\nKeyError: 'x'\nFAILED (failures=1, errors=1)"


def sh(*args, cwd):
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _build_repo(d, files):
    sh("git", "init", "-q", "-b", "main", d, cwd=d)
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
        sh("git", "config", k, v, cwd=d)
    for name, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, name)) or d, exist_ok=True)
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write(text)
    sh("git", "add", "-A", cwd=d)
    sh("git", "commit", "-qm", "init", cwd=d)


_TEMPLATES = {}


def make_repo(files=None):
    """A fresh repository of its own: `files` committed on `main`. Each distinct set of files is built with git once
    per process; every call gets its own copy of that template (work tree and .git), so tests share no state."""
    files = files or {"a.py": "x = 1\n"}
    key = tuple(sorted(files.items()))
    template = _TEMPLATES.get(key)
    if template is None:
        template = os.path.join(tempfile.mkdtemp(prefix="ip_tpl_"), "repo")
        os.makedirs(template)
        _build_repo(template, files)
        atexit.register(shutil.rmtree, os.path.dirname(template), True)
        _TEMPLATES[key] = template
    d = tempfile.mkdtemp(prefix="ip_test_")
    shutil.copytree(template, d, dirs_exist_ok=True)
    return d


def write(repo, name, text):
    os.makedirs(os.path.dirname(os.path.join(repo, name)) or repo, exist_ok=True)
    open(os.path.join(repo, name), "w", encoding="utf-8").write(text)


def quiet(*a, **k):
    pass


class RepoCase(unittest.TestCase):
    files = None

    def setUp(self):
        self.repo = make_repo(self.files)
        self.addCleanup(shutil.rmtree, self.repo, True)

    def hand(self, touches=("a.py",), ticket="T-1"):
        return handoff.handoff(self.repo, ticket, self.repo, list(touches), out=quiet)


# ---------------------------------------------------------------- spin breaker
class SpinParsing(unittest.TestCase):
    def test_runners(self):
        self.assertEqual(spin.failing_tests(UNIT_FAIL), (["m.T.test_a"], False))
        self.assertEqual(spin.failing_tests("Ran 3 tests in 0.1s\n\nOK"), ([], True))
        self.assertEqual(spin.failing_tests("FAILED tests/test_x.py::test_y - assert 1 == 2\n1 failed, 2 passed")[0],
                         ["tests/test_x.py::test_y"])
        self.assertEqual(spin.failing_tests("--- FAIL: TestPay (0.01s)\nFAIL\texample.com/pay")[0], ["TestPay"])
        self.assertEqual(spin.failing_tests("test pay::rejects_unsigned ... FAILED")[0], ["pay::rejects_unsigned"])
        self.assertEqual(spin.failing_tests("  ✕ rejects unsigned refunds (12 ms)")[0], ["rejects unsigned refunds"])

    def test_unparsed_failure_is_unmeasured_not_green(self):
        self.assertEqual(spin.failing_tests("1 failed, 2 passed"), ([], False))
        self.assertEqual(spin.failing_tests("random output"), ([], False))


class SpinTriggers(unittest.TestCase):
    def step(self, state, output, tree):
        ids, green = spin.failing_tests(output)
        return spin.update(state, spin.failure_fingerprint(ids, output), len(ids), tree, green, LIMITS)

    def test_t1_fix_that_does_not_fix(self):
        s, t = self.step(spin.empty_state(), UNIT_FAIL, "a1")
        s, t = self.step(s, UNIT_FAIL, "a2")
        self.assertIsNone(t)
        s, t = self.step(s, UNIT_FAIL, "a3")
        self.assertEqual(t, "T1")

    def test_t3_oscillation(self):
        s, _ = self.step(spin.empty_state(), UNIT_FAIL, "a1")
        s, _ = self.step(s, UNIT_FAIL2, "a2")
        s, t = self.step(s, UNIT_FAIL, "a1")
        self.assertEqual(t, "T3")

    def test_t5_reruns_without_change_and_they_are_not_attempts(self):
        s, _ = self.step(spin.empty_state(), UNIT_FAIL, "a1")
        for _ in range(2):
            s, t = self.step(s, UNIT_FAIL, "a1")
            self.assertIsNone(t)                 # re-running for diagnosis is allowed, and is not a "no progress" attempt
        s, t = self.step(s, UNIT_FAIL, "a1")
        self.assertEqual(t, "T5")

    def test_progress_resets_and_green_clears(self):
        s, _ = self.step(spin.empty_state(), UNIT_FAIL2, "a1")
        s, t = self.step(s, UNIT_FAIL, "a2")     # 2 -> 1 failing
        self.assertIsNone(t)
        s, t = self.step(s, "Ran 2 tests\n\nOK", "a3")
        self.assertIsNone(t)
        self.assertIsNone(s["last"])


class SpinWorktree(RepoCase):
    def run_tests(self, code):
        write(self.repo, "a.py", code)
        return spin.post({"cwd": self.repo, "agent_id": "t", "tool_input": {"command": "python -m unittest m"},
                          "tool_response": {"stdout": "", "stderr": UNIT_FAIL}})

    def test_lock_hypothesis_then_permanent(self):
        self.hand()
        self.run_tests("x = 2\n")
        self.run_tests("x = 3\n")
        rc, msg = self.run_tests("x = 4\n")
        self.assertEqual(rc, 2)
        self.assertIn("SPIN_LOCK", msg)
        self.assertEqual(spin.lock({"cwd": self.repo, "agent_id": "t"})[0], 2)
        self.assertEqual(spin.hypothesis("short", self.repo)[0], 3)
        h1 = "the threshold code reads the wrong default; logging the config file would show it"
        self.assertEqual(spin.hypothesis(h1, self.repo)[0], 0)
        self.assertEqual(spin.lock({"cwd": self.repo, "agent_id": "t"})[0], 0)
        for code in ("x = 5\n", "x = 6\n", "x = 7\n"):
            self.run_tests(code)
        self.assertEqual(spin.hypothesis(h1 + ".", self.repo)[0], 3)            # same idea again
        self.assertEqual(spin.hypothesis("the fixture is in the wrong locale: changing it should clear the failure", self.repo)[0], 0)
        for code in ("x = 8\n", "x = 9\n", "x = 10\n"):
            rc, msg = self.run_tests(code)
        self.assertIn("SPIN_BLOCKED", msg)
        self.assertEqual(spin.hypothesis("a third, entirely different cause: import order has a side effect", self.repo)[0], 3)
        kinds = [e["event"] for e in C.events(self.repo)]
        self.assertEqual(kinds.count("spin"), 3)
        self.assertEqual(kinds.count("spin_hypothesis"), 2)

    def test_commit_does_not_change_tree_fingerprint(self):
        self.hand()
        write(self.repo, "a.py", "x = 2\n")
        before = spin.tree_fingerprint(self.repo)
        sh("git", "commit", "-qam", "wip", cwd=self.repo)
        self.assertEqual(spin.tree_fingerprint(self.repo), before)

    def test_inactive_without_envelope_and_for_non_test_commands(self):
        for code in ("x = 2\n", "x = 3\n", "x = 4\n"):
            rc, _ = self.run_tests(code)
        self.assertEqual(rc, 0)
        self.hand()
        self.assertEqual(spin.post({"cwd": self.repo, "agent_id": "t", "tool_input": {"command": "git status"},
                                    "tool_response": {"stdout": UNIT_FAIL}})[0], 0)

    def test_shell_write_under_lock_is_caught_at_return(self):
        self.hand()
        for code in ("x = 2\n", "x = 3\n", "x = 4\n"):
            self.run_tests(code)
        self.assertFalse(spin.bypassed(self.repo))
        write(self.repo, "a.py", "x = 99\n")
        self.assertTrue(spin.bypassed(self.repo))
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": "Decisions\nFiles\nNote for next turn"})
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_SPIN" in m for m in msgs))


# ---------------------------------------------------------------- return check
def diff_of(path, added=(), removed=()):
    return "\n".join([f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", "@@ -1 +1 @@"]
                     + [f"-{s}" for s in removed] + [f"+{s}" for s in added])


class Tampering(unittest.TestCase):
    G = C.DEFAULTS["test_globs"]

    def test_fewer_assertions_and_rewrites(self):
        self.assertTrue(return_check.tampering(diff_of("pkg/tests/test_x.py", ["x = 1"], ["self.assertEqual(a, b)"]), self.G))
        self.assertEqual(return_check.tampering(diff_of("pkg/tests/test_x.py", ["self.assertEqual(a, c)"],
                                                        ["self.assertEqual(a, b)"]), self.G), [])

    def test_skips_in_several_languages(self):
        for path, line in (("tests/test_y.py", "@unittest.skip('later')"), ("src/pay.test.ts", "it.skip('pays', () => {})"),
                           ("pay/pay_test.go", "t.Skip(\"flaky\")")):
            self.assertTrue(return_check.tampering(diff_of(path, [line]), self.G), path)

    def test_exit_zero_only_in_tests_no_verify_anywhere(self):
        self.assertTrue(return_check.tampering(diff_of("tests/conftest.py", ["sys.exit(0)"]), self.G))
        self.assertEqual(return_check.tampering(diff_of("tools/cli.py", ["    sys.exit(0)"]), self.G), [])
        self.assertTrue(return_check.tampering(diff_of("release.sh", ["git commit --no-verify"]), self.G))

    def test_removing_assert_in_product_code_is_not_a_gate_change(self):
        self.assertEqual(return_check.tampering(diff_of("src/a.py", [], ["assert x > 0"]), self.G), [])


class ReturnCheck(RepoCase):
    files = {"a.py": "x = 1\n", "b.py": "y = 1\n", "tests/test_a.py": "def test_a():\n    assert True\n"}
    REPORT = "**Decisions** kept it small\n**Files** a.py\n**Note for next turn** none"

    def check(self, text=None):
        return return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": self.REPORT if text is None else text})

    def test_no_envelope_passes_and_says_so(self):
        rc, msgs = self.check()
        self.assertEqual(rc, 0)
        self.assertIn("no envelope", msgs[0])

    def test_clean_return(self):
        self.hand()
        write(self.repo, "a.py", "x = 2\n")
        self.assertEqual(self.check()[0], 0)

    def test_outside_touches_including_new_files(self):
        self.hand()
        write(self.repo, "b.py", "y = 2\n")
        write(self.repo, "new.py", "z = 1\n")
        rc, msgs = self.check()
        self.assertEqual(rc, 2)
        self.assertIn("b.py", msgs[0])
        self.assertIn("new.py", msgs[0])

    def test_committed_changes_count_too(self):
        self.hand()
        write(self.repo, "b.py", "y = 2\n")
        sh("git", "commit", "-qam", "sneaky", cwd=self.repo)
        self.assertEqual(self.check()[0], 2)

    def test_missing_report_section(self):
        self.hand()
        rc, msgs = self.check("Decisions: x\nFiles: a.py")
        self.assertEqual(rc, 2)
        self.assertIn("Note for next turn", msgs[0])

    def test_gate_change_rejected_unless_declared(self):
        self.hand(touches=("a.py", "tests"))
        write(self.repo, "tests/test_a.py", "def test_a():\n    pass\n")
        rc, msgs = self.check()
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_GATE" in m for m in msgs))
        rc, msgs = self.check(self.REPORT + " and tests/test_a.py\nGate change: the assertion tested an implementation detail")
        self.assertEqual(rc, 0)
        self.assertIn("gate_change", [e["event"] for e in C.events(self.repo)])

    def test_rejections_are_capped_and_the_coordinator_is_told(self):
        # with no cap an agent can be rejected until it runs out of turns
        self.hand()
        write(self.repo, "b.py", "y = 2\n")
        self.assertEqual([self.check()[0], self.check()[0]], [2, 2])
        rc, msgs = self.check()
        self.assertEqual(rc, 0)                                          # the agent may stop...
        self.assertTrue(any("RETURN_UNRESOLVED" in m for m in msgs))
        self.assertIn("return_unresolved", [e["event"] for e in C.events(self.repo)])   # ...but it is on record
        s = Session(self)
        rc, msg = turn_limit.stop({"transcript_path": s.transcript, "cwd": self.repo})
        self.assertEqual(rc, 2)
        self.assertIn("Do not merge", msg)
        self.assertEqual(turn_limit.stop({"transcript_path": s.transcript, "cwd": self.repo})[0], 0)   # told once

    def test_an_alert_is_told_once_in_a_session_that_has_no_folder_yet(self):
        C.log_event(self.repo, event="alert", text="[IRONPALE_CRASH] a guard could not run")
        s = Session(self)
        shutil.rmtree(s.session)                     # a session that started no sub-agent has no folder of its own
        rc, msg = turn_limit.stop({"transcript_path": s.transcript, "cwd": self.repo})
        self.assertEqual(rc, 2)
        self.assertIn("IRONPALE_CRASH", msg)
        self.assertEqual(turn_limit.stop({"transcript_path": s.transcript, "cwd": self.repo})[0], 0)   # told once

    def test_a_fixed_return_resets_the_count(self):
        self.hand()
        write(self.repo, "b.py", "y = 2\n")
        self.assertEqual(self.check()[0], 2)
        write(self.repo, "b.py", "y = 1\n")
        self.assertEqual(self.check()[0], 0)
        write(self.repo, "b.py", "y = 3\n")
        self.assertEqual([self.check()[0], self.check()[0]], [2, 2])    # counting starts again


# ---------------------------------------------------------------- turn limit
def asst(stop, text=None, tool=None):
    content = ([{"type": "text", "text": text}] if text else []) + ([{"type": "tool_use", "name": tool, "input": {}}] if tool else [])
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "stop_reason": stop, "content": content}})


def user(text, meta=False):
    return json.dumps({"type": "user", "isMeta": meta, "message": {"role": "user", "content": text}})


def queued(text):
    return json.dumps({"type": "attachment", "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": text}]}})


class Session:
    def __init__(self, case):
        self.dir = tempfile.mkdtemp(prefix="ip_sess_")
        case.addCleanup(shutil.rmtree, self.dir, True)
        self.session = os.path.join(self.dir, "s1")
        os.makedirs(os.path.join(self.session, "subagents"))
        self.transcript = self.session + ".jsonl"

    def agent(self, agent_id, lines, finished=True, builtin=False):
        base = os.path.join(self.session, "subagents", f"agent-{agent_id}")
        json.dump({"agentType": "builder", "isBuiltIn": builtin, "finished": finished}, open(base + ".meta.json", "w"))
        open(base + ".jsonl", "w", encoding="utf-8").write("\n".join(lines) + "\n")


class TurnLimit(unittest.TestCase):
    def setUp(self):
        self.s = Session(self)
        self.s.agent("a1", [user("ticket?"), asst("tool_use", tool="Bash")])
        self.s.agent("a2", [user("x"), asst("end_turn", text="done")])

    def test_signatures(self):
        f = {"finished": True}
        self.assertTrue(turn_limit.no_report(f, [asst("tool_use", tool="Bash")]))
        self.assertFalse(turn_limit.no_report(f, [asst("end_turn", text="report")]))
        self.assertFalse(turn_limit.no_report(f, [asst("tool_use", tool="SubagentHandback")]))   # background delivery
        self.assertFalse(turn_limit.no_report({"finished": False}, [asst("tool_use", tool="Bash")]))
        self.assertFalse(turn_limit.no_report({"finished": True, "isBuiltIn": True}, [asst("tool_use", tool="Bash")]))

    def test_announced_once(self):
        rc, msg = turn_limit.stop({"transcript_path": self.s.transcript})
        self.assertEqual(rc, 2)
        self.assertIn("a1", msg)
        self.assertNotIn("a2", msg)
        self.assertEqual(turn_limit.stop({"transcript_path": self.s.transcript})[0], 0)
        self.assertEqual(turn_limit.stop({"transcript_path": self.s.transcript, "stop_hook_active": True})[0], 0)

    def test_finished_agents_are_not_read_again_and_big_transcripts_use_the_tail(self):
        self.s.agent("a3", [user("x" * (turn_limit.CHUNK + 10)), asst("end_turn", text="done")])
        turn_limit.stop({"transcript_path": self.s.transcript})
        state = turn_limit.load(self.s.session)
        self.assertEqual(sorted(state["normal"]), ["a2", "a3"])
        self.assertEqual(turn_limit.scan(self.s.session, skip=set(state["normal"]) | set(state["announced"])), {})

    def test_one_resume_then_denied_unless_it_finished(self):
        turn_limit.stop({"transcript_path": self.s.transcript})
        go = lambda to="a1": turn_limit.resume({"transcript_path": self.s.transcript, "tool_input": {"to": to}})[0]  # noqa: E731
        self.assertEqual(go("someone-else"), 0)
        self.assertEqual(go(), 0)
        self.assertEqual(go(), 2)
        self.s.agent("a1", [user("x"), asst("tool_use", tool="Bash"), asst("end_turn", text="Decisions ...")])
        self.assertEqual(go(), 0)


# ---------------------------------------------------------------- request ledger
class Ledger(unittest.TestCase):
    def setUp(self):
        self.s = Session(self)

    def add(self, *lines):
        with open(self.s.transcript, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def stop(self, **extra):
        return ledger.stop({"transcript_path": self.s.transcript, "cwd": self.s.dir, **extra})

    def test_requests_counted_noise_ignored(self):
        reqs, last = ledger.scan([user("write the article"), user("<task-notification>x</task-notification>"),
                                  user("x", meta=True), queued("change the title"), queued("change the title"), asst(None, "ok")])
        self.assertEqual(reqs, ["write the article", "change the title"])
        self.assertEqual(last, "ok")

    def test_blocks_once_without_ledger(self):
        self.add(user("do A"), queued("also B"), asst(None, "A is done."))
        rc, msg = self.stop()
        self.assertEqual(rc, 2)
        self.assertIn("also B", msg)
        self.assertEqual(self.stop(stop_hook_active=True)[0], 0)

    def test_passes_with_ledger_then_single_request_needs_none(self):
        self.add(user("do A"), queued("also B"), asst(None, "Done.\n\n**Request ledger**\n- A: done\n- B: deferred: no data"))
        self.assertEqual(self.stop()[0], 0)
        self.add(user("C"), asst(None, "C done"))
        self.assertEqual(self.stop()[0], 0)

    def test_heading_in_capitals_counts(self):
        self.add(user("do A"), queued("also B"), asst(None, "Done.\n\n**REQUEST LEDGER**\n- A: done\n- B: deferred: no data"))
        self.assertEqual(self.stop()[0], 0)

    def test_a_reply_without_the_heading_still_blocks(self):
        self.add(user("do A"), queued("also B"), asst(None, "A done. No list of requests."))
        self.assertEqual(self.stop()[0], 2)

    def test_first_sight_does_not_count_history(self):
        self.add(user("old 1"), asst(None, "ok"), user("old 2"), asst(None, "ok"), user("the only request now"), asst(None, "done"))
        self.assertEqual(self.stop()[0], 0)
        self.add(user("new A"), queued("new B"), asst(None, "A done"))
        rc, msg = self.stop()
        self.assertEqual(rc, 2)
        self.assertNotIn("old", msg)

    def test_final_message_from_hook_input_wins(self):
        self.add(user("A"), queued("B"), asst(None, "an earlier interim message"))
        self.assertEqual(self.stop(last_assistant_message="Request ledger\n- A: done\n- B: done")[0], 0)


# ---------------------------------------------------------------- receipts
class Receipts(unittest.TestCase):
    def test_resolved_unresolved_and_line_bounds(self):
        total, bad = receipts.lint("see ironpale/spin.py:5 and ironpale/does_not_exist.py:3", ROOT)
        self.assertEqual((total, len(bad)), (2, 1))
        self.assertIn("does_not_exist.py", bad[0])
        self.assertIn("lines", receipts.lint("ironpale/spin.py:999999", ROOT)[1][0])

    def test_bare_names_urls_and_dates_are_not_references(self):
        self.assertEqual(receipts.lint("events.jsonl and README.md changed on 11/19/2026.5; https://a.io/x/y.html", ROOT), (0, []))


# ---------------------------------------------------------------- merge trial
TEST_FILE = "import unittest\nimport a\n\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(a.x, 1)\n\n    def test_y(self):\n        self.assertEqual(a.y, 1)\n"


class Trial(RepoCase):
    files = {"a.py": "x = 1\ny = 1\n", "test_m.py": TEST_FILE}
    CMD = f'"{sys.executable}" -m unittest test_m'

    def branch(self, name, code, start="main"):
        sh("git", "checkout", "-q", "-b", name, start, cwd=self.repo)
        write(self.repo, "a.py", code)
        sh("git", "commit", "-qam", name, cwd=self.repo)
        sh("git", "checkout", "-q", "main", cwd=self.repo)

    def run_trial(self, branch):
        lines = []
        rc = trial.trial(self.repo, branch, self.CMD, out=lines.append)
        return rc, "\n".join(lines)

    def test_green_red_and_clean_baseline_cached(self):
        self.branch("good", "x = 1\ny = 1\nz = 3\n")
        self.branch("bad", "x = 2\ny = 1\n")
        self.assertEqual(self.run_trial("good")[0], 0)
        rc, out = self.run_trial("bad")
        self.assertEqual(rc, 3)
        self.assertIn("test_m.T.test_x", out)
        self.assertIn("exit 0", out)                       # the baseline was run
        rc, out = self.run_trial("bad")
        self.assertEqual(rc, 3)
        self.assertIn("cached clean", out)                 # and is not run a second time
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.repo).stdout.strip(), "")
        self.assertEqual(len(sh("git", "worktree", "list", cwd=self.repo).stdout.strip().splitlines()), 1)

    def test_pre_existing_failure_is_declared_not_blamed_and_never_cached(self):
        write(self.repo, "a.py", "x = 1\ny = 2\n")          # main itself is broken on test_y
        sh("git", "commit", "-qam", "break y on main", cwd=self.repo)
        self.branch("unrelated", "x = 1\ny = 2\nz = 3\n")
        self.branch("worse", "x = 2\ny = 2\n")
        rc, out = self.run_trial("unrelated")
        self.assertEqual(rc, 0)
        self.assertIn("pre-existing", out)
        rc, out = self.run_trial("worse")
        self.assertEqual(rc, 3)
        self.assertIn("NEW failures ['test_m.T.test_x']", out)
        self.assertNotIn("cached clean", out)

    def test_conflict_and_unmeasured(self):
        self.branch("left", "x = 5\ny = 1\n")
        write(self.repo, "a.py", "x = 6\ny = 1\n")
        sh("git", "commit", "-qam", "main moves", cwd=self.repo)
        self.assertEqual(self.run_trial("left")[0], 1)
        lines = []
        self.branch("fine", "x = 6\ny = 1\nz = 1\n")
        rc = trial.trial(self.repo, "fine", f'"{sys.executable}" -c "import sys; sys.exit(7)"', out=lines.append)
        self.assertEqual(rc, 4)


# ---------------------------------------------------------------- handoff
class Handoff(RepoCase):
    def test_limit_force_return_recover(self):
        self.assertEqual(self.hand(ticket="T-1"), 0)
        self.assertEqual(self.hand(ticket="T-1"), 0)                 # re-handing the same ticket is not a new one
        self.assertEqual(self.hand(ticket="T-2"), 3)                 # same file as open T-1: refused
        self.assertEqual(self.hand(ticket="T-2", touches=("b.py",)), 0)
        self.assertEqual(self.hand(ticket="T-3", touches=("c.py",)), 3)   # third open ticket is refused
        self.assertEqual(handoff.handoff(self.repo, "T-3", self.repo, ["c.py"], force="production incident", out=quiet), 0)
        handoff.record_return(self.repo, "T-1", "blocked", "spin", out=quiet)
        C.log_event(self.repo, event="turn_limit", ticket="T-2", agent_id="abc")
        lines = []
        handoff.recover(self.repo, out=lines.append)
        text = "\n".join(lines)
        self.assertNotIn("T-1", text)
        self.assertIn("T-2", text)
        self.assertIn("TURN LIMIT (agentId abc)", text)
        self.assertEqual(handoff.record_return(self.repo, "T-2", "looks fine", out=quiet), 3)

    def test_envelope_content_and_empty_touches(self):
        self.assertEqual(handoff.handoff(self.repo, "T-9", self.repo, [" "], out=quiet), 3)
        self.hand(touches=("a.py", "src\\pay"))
        env = C.envelope(self.repo)
        self.assertEqual(env["touches"], ["a.py", "src/pay"])
        self.assertEqual(len(env["base"]), 40)


# ---------------------------------------------------------------- install and the real entry point
class Install(RepoCase):
    def test_idempotent_keeps_other_hooks_uninstall(self):
        other = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python my_hook.py"}]}]}, "model": "x"}
        install.write(self.repo, other)
        install.install(self.repo, out=quiet)
        install.install(self.repo, out=quiet)
        s = install.read(self.repo)
        cmds = [h["command"] for gs in s["hooks"].values() for g in gs for h in g["hooks"]]
        self.assertEqual(sum(install.MARK in c for c in cmds), len(install.HOOKS))
        self.assertIn("python my_hook.py", cmds)
        self.assertEqual(s["model"], "x")
        self.assertEqual(install.check(self.repo, out=quiet), 0)
        install.uninstall(self.repo, out=quiet)
        self.assertEqual(install.read(self.repo), other)
        self.assertEqual(install.check(self.repo, out=quiet), 4)


class EntryPoint(RepoCase):
    """The exact command line the hooks use: isolated interpreter, JSON on stdin."""

    def hook(self, name, data):
        return subprocess.run([sys.executable, "-I", "-B", HOOK, name], input=json.dumps(data), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", cwd=self.repo)

    def test_hooks_run_isolated_and_block_with_exit_2(self):
        for name in ("spin-post", "spin-lock", "turn-limit", "resume-gate", "ledger", "return-check"):
            self.assertEqual(self.hook(name, {"cwd": self.repo}).returncode, 0, name)
        self.hand()
        write(self.repo, "b.py", "outside\n")
        r = self.hook("return-check", {"cwd": self.repo, "agent_id": "t", "last_assistant_message": "Decisions\nFiles\nNote for next turn"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("RETURN_TOUCHES", r.stderr)
        self.assertIn("return-check\trc=2", open(os.path.join(C.state_dir(self.repo), "hook.log"), encoding="utf-8").read())

    def test_cli_handoff_and_receipts(self):
        r = subprocess.run([sys.executable, HOOK, "handoff", "--ticket", "T-7", "--worktree", ".", "--touches", "a.py",
                            "--accept", "a.py prints the total"], capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        write(self.repo, "report.md", "Evidence: src/missing.py:3")
        r = subprocess.run([sys.executable, HOOK, "receipts", "report.md", "--strict"], capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(r.returncode, 3)
        self.assertIn("1 unresolved", r.stdout)


if __name__ == "__main__":
    unittest.main()
