"""Receipts the agent cannot fake and that do not stop an honest report. A cited file must appear in the agent's own
transcript (opened, searched, listed or run); a path that does not exist here but that its own tool calls made or used
is a mention, not an invented citation; a path that appears nowhere is still rejected. A re-handoff of the same ticket
into the same worktree keeps the first attempt's base, so the work done since then still counts."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
from tests.test_ironpale import RepoCase, quiet, sh, write
from tests.test_trusted import reviewer_transcript
from ironpale import common as C
from ironpale import handoff, judge, receipts, return_check

FILES = {"a.py": "x = 1\n", "src/pay.py": "def pay():\n    return 1\n", "src/other.py": "A = 1\nB = 2\nC = 3\n",
         "tests/test_pay.py": "def test_pay():\n    assert True\n"}


def use(name, **inp):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "u", "name": name, "input": inp}]}}


def result(content):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "u", "content": content}]}}


def report(*extra, files="src/pay.py"):
    return "\n".join(["verified", "**Decisions** kept it small", f"**Files** {files}", *extra,
                      "**Note for next turn** none"])


class Seen(RepoCase):
    files = FILES

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="ip_tr_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def transcript(self, *lines, name="agent.jsonl"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            for line in lines:
                f.write((line if isinstance(line, str) else json.dumps(line)) + "\n")
        return path

    def builder(self, text, *lines, path=None):
        """A builder that edited src/pay.py and handed back `text`; `lines` are its other transcript lines."""
        edit = use("Edit", file_path=os.path.join(self.repo, "src", "pay.py"), old_string="1", new_string="2")
        data = {"cwd": self.repo, "agent_id": "t", "last_assistant_message": text}
        if path is not False:
            data["agent_transcript_path"] = path or self.transcript(edit, *lines, use("SubagentHandback", message=text))
        rc, msgs = return_check.check(data)
        return rc, "\n".join(msgs)

    def hand(self, touches=("src/pay.py",), ticket="T-1"):
        self.assertEqual(handoff.handoff(self.repo, ticket, self.repo, list(touches), out=quiet), 0)
        write(self.repo, "src/pay.py", "def pay():\n    return 2\n")

    # ------------------------------------------------------------------ the linter itself
    def test_lint_seen_unit(self):
        text = "read src/other.py:2 and src/pay.py; made evals/judge.py; dreamt src/ghost.py"
        seen = "Read C:\\x\\src\\other.py\nWrite C:/tmp/fx/evals/judge.py\n" + os.path.join(self.repo, "src", "pay.py")
        total, bad, mentions = receipts.lint_seen(text, self.repo, seen=seen)
        self.assertEqual(total, 4)
        self.assertEqual(mentions, ["evals/judge.py"])
        self.assertEqual(bad, ["src/ghost.py (no such file)"])
        total, bad, mentions = receipts.lint_seen(text, self.repo, seen="nothing here")
        self.assertIn("src/other.py:2 (cited but never opened)", bad)
        self.assertIn("src/pay.py (cited but never opened)", bad)
        self.assertIn("evals/judge.py (no such file)", bad)
        self.assertEqual(mentions, [])
        # existing callers: same signature, same answer as before when nothing was seen
        self.assertEqual(receipts.lint(text, self.repo), (4, ["evals/judge.py (no such file)", "src/ghost.py (no such file)"]))
        self.assertEqual(receipts.lint(text, self.repo, seen="nothing")[0], 4)

    def test_a_line_of_a_missing_file_is_a_claim_even_if_the_path_was_named(self):
        _t, bad, mentions = receipts.lint_seen("see src/ghost.py:12", self.repo, seen="cat src/ghost.py -> not found")
        self.assertEqual((bad, mentions), (["src/ghost.py:12 (no such file)"], []))

    def test_doubled_backslashes_and_module_runs_count_as_seen(self):
        seen = "'C:\\\\x\\\\src\\\\other.py' and python -m unittest tests.test_pay -v"
        _t, bad, _m = receipts.lint_seen("src/other.py and tests/test_pay.py", self.repo, seen=seen)
        self.assertEqual(bad, [])

    def test_a_cited_path_inside_a_longer_name_is_not_seen(self):
        _t, bad, _m = receipts.lint_seen("see src/other.py", self.repo, seen="xsrc/other.pyc")
        self.assertEqual(bad, ["src/other.py (cited but never opened)"])

    def test_seen_text_skips_bad_lines_and_the_handback(self):
        path = self.transcript("not json {", use("Read", file_path="Q/one.py"), result([{"type": "text", "text": "Q/two.py"}]),
                               use("SubagentHandback", message="Q/three.py"), {"message": {"role": "user", "content": "Q/four.py"}})
        text = receipts.seen_text({"agent_transcript_path": path})
        self.assertIn("Q/one.py", text)
        self.assertIn("Q/two.py", text)
        self.assertNotIn("Q/three.py", text)       # the report itself is not evidence that a file was opened
        self.assertNotIn("Q/four.py", text)        # nor is the prompt
        self.assertIsNone(receipts.seen_text({"agent_transcript_path": os.path.join(self.tmp, "missing.jsonl")}))
        self.assertIsNone(receipts.seen_text({}))

    # ------------------------------------------------------------------ the builder's return
    def test_a_real_file_never_opened_is_rejected(self):
        self.hand()
        rc, text = self.builder(report("I checked src/other.py:2 too"))
        self.assertEqual(rc, 2, text)
        self.assertIn("RETURN_RECEIPTS", text)
        self.assertIn("src/other.py:2 (cited but never opened)", text)
        self.assertIn("open the file before citing it, or remove the citation", text)

    def test_the_handback_alone_does_not_make_a_file_seen(self):
        self.hand()
        rc, text = self.builder(report("see src/other.py"))      # the citation is only in the SubagentHandback input
        self.assertEqual(rc, 2, text)
        self.assertIn("cited but never opened", text)

    def test_seen_through_read_input(self):
        self.hand()
        rc, text = self.builder(report("I checked src/other.py:2 too"),
                                use("Read", file_path=os.path.join(self.repo, "src", "other.py").replace("/", "\\")))
        self.assertEqual(rc, 0, text)
        self.assertNotIn("RETURN_RECEIPTS_NOTE", text)

    def test_seen_through_a_grep_result(self):
        self.hand()
        rc, text = self.builder(report("constant at src/other.py:3"), use("Grep", pattern="C ="),
                                result([{"type": "text", "text": "src\\other.py:3:C = 3"}]))
        self.assertEqual(rc, 0, text)

    def test_seen_through_a_bash_command(self):
        self.hand()
        rc, text = self.builder(report("ran tests/test_pay.py"), use("Bash", command="python -m pytest tests/test_pay.py -q"),
                                result("1 passed"))
        self.assertEqual(rc, 0, text)

    def test_a_fixture_the_agent_made_is_a_mention_not_an_error(self):
        self.hand()
        rc, text = self.builder(report("the probe wrote evals/judge.py and fx/deep/case.json in a temp repo"),
                                use("Write", file_path=os.path.join(self.tmp, "probe", "evals", "judge.py"), content="x"),
                                use("Bash", command="mkdir -p fx/deep && echo 1 > fx/deep/case.json"))
        self.assertEqual(rc, 0, text)
        self.assertIn("RETURN_RECEIPTS_NOTE", text)
        self.assertIn("evals/judge.py", text)
        self.assertIn("fx/deep/case.json", text)

    def test_an_invented_path_is_still_rejected(self):
        self.hand()
        rc, text = self.builder(report("the bug was in src/ghost.py:12"), use("Read", file_path="src/other.py"))
        self.assertEqual(rc, 2, text)
        self.assertIn("src/ghost.py:12 (no such file)", text)

    def test_no_transcript_checks_existence_only_and_says_so(self):
        self.hand()
        rc, text = self.builder(report("I checked src/other.py:2 too"), path=False)
        self.assertEqual(rc, 0, text)
        self.assertIn("[RETURN_RECEIPTS_NOTE] the transcript could not be read; citations were checked for existence only",
                      text)
        rc, text = self.builder(report("I checked src/ghost.py"), path=False)
        self.assertIn("src/ghost.py (no such file)", text)
        rc, text = self.builder(report("I checked src/other.py:2 too"), path=os.path.join(self.tmp, "gone.jsonl"))
        self.assertIn("could not be read", text)

    # ------------------------------------------------------------------ the reviewer and role agents
    def review(self, evidence, *lines):
        text = "\n".join(["Ticket: T-1", "Claim: it pays", f"Evidence: {evidence}", "Action: merge", "Verdict: finding"])
        data = {"cwd": self.repo, "agent_type": "marshal", "agent_id": "m1", "last_assistant_message": text}
        # Gate change: the reviewer's transcript is where Claude Code keeps it (no review is recorded otherwise).
        data["agent_transcript_path"] = reviewer_transcript(self, "m1", *lines, use("SubagentHandback", message=text))
        with mock.patch.object(judge, "key", return_value=None):       # a key another test left must not call out
            rc, msgs = return_check.check(data)
        return rc, "\n".join(msgs)

    def test_the_review_evidence_gets_the_same_check(self):
        self.hand()
        rc, text = self.review("read src/other.py:2")
        self.assertEqual(rc, 2, text)
        self.assertIn("REVIEW_RECEIPTS", text)
        self.assertIn("cited but never opened", text)
        self.assertIn("open the file before citing it, or remove the citation", text)
        rc, text = self.review("read src/other.py:2", use("Read", file_path="src/other.py"))
        self.assertEqual(rc, 0, text)
        self.assertIn("T-1 · finding recorded", text)

    def test_a_role_agent_gets_the_same_check(self):
        write(self.repo, C.CONFIG, json.dumps({"agent_return": {"agents": "checker", "status_regex": "(?i)STATUS\\W*(ok|finding)"}}))
        text = "STATUS: ok\nsrc/other.py looks fine"
        back = lambda *lines: return_check.check({"cwd": self.repo, "agent_type": "checker", "agent_id": "e1",  # noqa: E731
                                                  "last_assistant_message": text,
                                                  "agent_transcript_path": self.transcript(*lines, name="e.jsonl")})
        rc, msgs = back()
        self.assertEqual(rc, 2, msgs)
        self.assertIn("cited but never opened", "\n".join(msgs))
        rc, msgs = back(use("Glob", pattern="src/*"), result("src/other.py\nsrc/pay.py"))
        self.assertEqual(rc, 0, msgs)


class ReHandoff(RepoCase):
    files = FILES
    REPORT = "**Decisions** x\n**Files** src/other.py\n**Note for next turn** none"

    def handoffs(self):
        return [e for e in C.events(self.repo) if e.get("event") == "handoff"]

    def check(self, text):
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": text})
        return rc, "\n".join(msgs)

    def test_same_ticket_keeps_base_and_the_earlier_uncommitted_work_counts(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py", "src/other.py"], out=quiet)
        first = C.envelope(self.repo)["base"]
        write(self.repo, "src/other.py", "A = 9\n")                            # attempt 1 commits one file ...
        sh("git", "commit", "-qm", "attempt 1", "--", "src/other.py", cwd=self.repo)
        write(self.repo, "src/pay.py", "def pay():\n    return 2\n")          # ... and leaves one uncommitted
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py", "src/other.py"], out=quiet), 0)
        env = C.envelope(self.repo)
        self.assertEqual(env["base"], first)
        self.assertEqual(env["dirty_at_handoff"], {})
        self.assertTrue(self.handoffs()[-1].get("kept_base"))
        write(self.repo, "src/other.py", "A = 10\n")                           # attempt 2
        rc, text = self.check(self.REPORT)
        self.assertEqual(rc, 2, text)
        self.assertIn("RETURN_UNREPORTED", text)
        self.assertIn("src/pay.py", text)

    def test_committed_work_of_the_earlier_attempt_counts_too(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py", "src/other.py"], out=quiet)
        write(self.repo, "src/pay.py", "def pay():\n    return 2\n")
        sh("git", "commit", "-qam", "attempt 1", cwd=self.repo)
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py", "src/other.py"], out=quiet)
        write(self.repo, "src/other.py", "A = 9\n")
        rc, text = self.check(self.REPORT)
        self.assertIn("RETURN_UNREPORTED", text)
        self.assertIn("src/pay.py", text)

    def test_the_earlier_snapshot_comes_from_the_sealed_log_not_the_envelope(self):
        write(self.repo, "notes.txt", "already here\n")                         # dirty before the first handoff
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], force="test", out=quiet)
        self.assertIn("notes.txt", C.envelope(self.repo)["dirty_at_handoff"])
        self.assertIn("notes.txt", self.handoffs()[-1]["dirty_at_handoff"])   # sealed with the handoff
        path = os.path.join(self.repo, C.ENVELOPE)
        with open(path, "a", encoding="utf-8") as f:
            f.write(" ")                                                        # an edited envelope decides nothing
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], force="again", out=quiet)
        self.assertEqual(sorted(C.envelope(self.repo)["dirty_at_handoff"]), ["notes.txt"])

    def test_a_file_dirty_before_attempt_one_is_not_blamed_after_a_recorded_return(self):
        write(self.repo, "notes.txt", "the user's own notes\n")
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], out=quiet)
        write(self.repo, "src/pay.py", "def pay():\n    return 2\n")
        handoff.record_return(self.repo, "T-1", "finding", out=quiet)           # deletes the envelope
        out = []
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], out=out.append), 0)
        self.assertIn("notes.txt", C.envelope(self.repo)["dirty_at_handoff"])
        self.assertTrue(any("HANDOFF_NOTE" in m and "first base" in m for m in out))     # the kept base is said
        rc, text = self.check("**Decisions** x\n**Files** src/pay.py\n**Note for next turn** none")
        self.assertNotIn("notes.txt", text)

    def test_an_explicit_base_wins(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], out=quiet)
        write(self.repo, "a.py", "x = 2\n")
        sh("git", "commit", "-qam", "next", cwd=self.repo)
        head = sh("git", "rev-parse", "HEAD", cwd=self.repo).stdout.strip()
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], base=head, out=quiet)
        self.assertEqual(C.envelope(self.repo)["base"], head)
        self.assertFalse(self.handoffs()[-1].get("kept_base"))

    def test_a_different_ticket_does_not_keep_base(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["src/pay.py"], out=quiet)
        write(self.repo, "src/pay.py", "def pay():\n    return 2\n")
        sh("git", "commit", "-qam", "T-1 work", cwd=self.repo)
        handoff.record_return(self.repo, "T-1", "finding", out=quiet)
        head = sh("git", "rev-parse", "HEAD", cwd=self.repo).stdout.strip()
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["src/other.py"], out=quiet), 0)
        self.assertEqual(C.envelope(self.repo)["base"], head)
        self.assertFalse(self.handoffs()[-1].get("kept_base"))


if __name__ == "__main__":
    unittest.main()
