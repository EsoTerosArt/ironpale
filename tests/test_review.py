"""Tests for the reviewer gate: `verified` needs the independent reviewer's own verdict, read from its report by a hook."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from ironpale import handoff, presets, return_check  # noqa: E402
from tests.test_ironpale import RepoCase, quiet, write  # noqa: E402
from tests.test_trusted import opened, reviewer_transcript  # noqa: E402

HOME = os.environ["IRONPALE_HOME"]


def report(ticket="T-1", verdict="verified", evidence="ran the check 3 times on a.py:1; all passed", drop=None):
    lines = {"Ticket": ticket, "Claim": "the change does what the ticket asks", "Evidence": evidence, "Action": "merge",
             "Verdict": verdict}
    return "I reviewed the diff.\n\n" + "\n".join(f"{k}: {v}" for k, v in lines.items() if k != drop)


class Review(RepoCase):
    def setUp(self):
        super().setUp()
        for name in os.listdir(HOME):
            os.remove(os.path.join(HOME, name))
        write(self.repo, "ironpale.json", json.dumps({"verified_requires_trial": False}))
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)

    def marshal(self, text, agent="marshal"):
        # Gate change: a review is recorded only with the reviewer's own transcript, so the reviewer here comes
        # with one, in which it opened the file its evidence cites. The assertions are unchanged.
        rc, msgs = return_check.check({"cwd": self.repo, "agent_type": agent, "agent_id": "m1", "last_assistant_message": text,
                                       "agent_transcript_path": reviewer_transcript(self, "m1", opened("a.py"))})
        return rc, "\n".join(msgs)

    def test_verified_is_refused_until_the_reviewer_says_so(self):
        lines = []
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=lines.append), 3)
        self.assertIn("RETURN_NEEDS_REVIEW", lines[-1])
        self.assertEqual(self.marshal(report(verdict="finding"))[0], 0)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=lines.append), 3)      # reviewer said no
        self.assertEqual(handoff.record_return(self.repo, "T-1", "finding", out=quiet), 0)              # honest return is fine
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)                               # second attempt
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=quiet), 3)             # old review does not carry over
        rc, text = self.marshal(report())
        self.assertEqual(rc, 0)
        self.assertIn("T-1 · verified recorded", text)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=quiet), 0)
        event = [e for e in C.events(self.repo) if e["event"] == "review"][-1]
        self.assertEqual((event["verdict"], event["reviewer"], event["agent_id"]), ("verified", "marshal", "m1"))

    def _transcript(self, *parts):
        # Gate change: the transcript is where Claude Code keeps it (see reviewer_transcript), not in the repository.
        return reviewer_transcript(self, "m1", *({"message": {"role": "assistant", "content": [p]}} for p in parts))

    def test_handed_back_report_is_the_report(self):
        # The agent waited on background work, stopped again with a short note; the hook's last message was the
        # note, the verdict sat in its SubagentHandback report, and the review was rejected as having no verdict
        path = self._transcript({"type": "tool_use", "name": "SubagentHandback", "input": {"message": report()}},
                                {"type": "text", "text": "The background command finished; nothing to add."})
        rc, msgs = return_check.check({"cwd": self.repo, "agent_type": "marshal", "agent_id": "m1",
                                       "last_assistant_message": "The background command finished; nothing to add.",
                                       "agent_transcript_path": path})
        self.assertEqual(rc, 0, msgs)
        self.assertIn("T-1 · verified recorded", "\n".join(msgs))

    def test_without_handback_the_last_text_still_counts(self):       # opposite direction: nothing handed back
        path = self._transcript({"type": "text", "text": "working"})
        rc, msgs = return_check.check({"cwd": self.repo, "agent_type": "marshal", "agent_id": "m1",
                                       "last_assistant_message": "working", "agent_transcript_path": path})
        self.assertIn("REVIEW_FORMAT", "\n".join(msgs))

    def test_only_the_reviewer_agent_can_record_a_review(self):
        self.marshal(report(), agent="builder")            # a builder writing the same lines goes through the normal check
        self.assertEqual([e for e in C.events(self.repo) if e["event"] == "review"], [])

    def test_review_format_ticket_verdict_and_invented_evidence(self):
        self.assertIn("REVIEW_FORMAT", self.marshal(report(drop="Evidence"))[1])
        self.assertIn("REVIEW_VERDICT", self.marshal(report(verdict="looks good"))[1])
        self.assertIn("REVIEW_TICKET", self.marshal(report(ticket="T-99"))[1])
        rc, text = self.marshal(report(evidence="read src/pay/nothing_here.py:40 and it is fine"))
        self.assertEqual(rc, 0)                            # third rejection: stop blocking ...
        self.assertIn("REVIEW_UNRECORDED", text)           # ... but nothing was recorded
        self.assertEqual([e for e in C.events(self.repo) if e["event"] == "review"], [])
        rc, text = self.marshal(report(evidence="read src/pay/nothing_here.py:40 and it is fine"))
        self.assertIn("REVIEW_RECEIPTS", text)

    def test_markdown_decorated_lines_are_read(self):
        text = "Done.\n\n**Ticket:** `T-1`\n**Claim:** it works\n**Evidence:** 3 runs, a.py:1\n**Action:** merge\n**Verdict:** verified."
        self.assertEqual(self.marshal(text)[0], 0)
        self.assertEqual(handoff.lifecycle(self.repo)["T-1"]["review"], "verified")

    def test_prototype_needs_no_review(self):
        self.assertFalse(presets.build("prototype")["verified_requires_review"])
        self.assertNotIn("verified_requires_review", presets.build("money"))       # default (required) stays


if __name__ == "__main__":
    unittest.main()
