import json, os, sys
from tests.test_domains import DomainCase, write, quiet
from tests.test_trusted import reviewer_transcript
from ironpale import common as C, handoff, paths, return_check, spin


class SharedCheckout(DomainCase):
    """One working copy for everyone: the envelope binds only the agent the ticket was handed to."""

    def test_reviewer_and_coordinator_are_not_judged_by_someone_elses_envelope(self):
        handoff.handoff(self.repo, "T-1", self.repo, [], domain="payments", accept=["has a test"], out=quiet)
        write(self.repo, "src/pay/match.py", "x = 2\n")
        owner = {"cwd": self.repo, "agent_id": "a", "agent_type": "payments", "last_assistant_message": "nothing"}
        self.assertEqual(return_check.check(owner)[0], 2)                           # the owner is held to the envelope
        other = {"cwd": self.repo, "agent_id": "b", "agent_type": "web", "last_assistant_message": "looked around"}
        self.assertEqual(return_check.check(other)[0], 0)                           # another agent is not
        self.assertEqual(spin.lock({"cwd": self.repo})[0], 0)                       # nor the main session

    def test_closing_the_ticket_removes_its_envelope(self):
        handoff.handoff(self.repo, "T-1", self.repo, [], domain="payments", out=quiet)
        self.assertIsNotNone(C.envelope(self.repo))
        handoff.record_return(self.repo, "T-1", "blocked", note="needs a human", out=quiet)
        self.assertIsNone(C.envelope(self.repo))

    def test_the_same_ticket_cannot_be_handed_off_forever(self):
        lines = []
        for _ in range(3):
            self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, [], domain="payments", out=quiet), 0)
            handoff.record_return(self.repo, "T-1", "finding", note="again", out=quiet)
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, [], domain="payments", out=lines.append), 3)
        self.assertIn("HANDOFF_REPEAT", "\n".join(lines))
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["src/pay/match.py"], domain="payments", force="split the goal", out=quiet), 0)


class LinkedRoots(DomainCase):
    """A session that also works in a second folder next to the project."""

    def setUp(self):
        super().setUp()
        import tempfile
        self.other = tempfile.mkdtemp()
        write(self.other, "shop/app.cjs", "a\nb\n")
        write(self.other, ".env.jobs", "K=1\n")
        cfg = json.load(open(os.path.join(self.repo, "ironpale.json"), encoding="utf-8"))
        cfg.update(linked_roots=[self.other], secret_paths=[".env.jobs", "private/*"])
        write(self.repo, "ironpale.json", json.dumps(cfg))

    def test_reports_may_cite_files_in_a_linked_folder(self):
        from ironpale import receipts
        self.assertEqual(receipts.lint("read shop/app.cjs:2", self.repo), (1, []))
        self.assertEqual(len(receipts.lint("read shop/app.cjs:9 and shop/nope.cjs", self.repo)[1]), 2)

    def test_secrets_in_a_linked_folder_are_closed_to_agents(self):
        def guard(path, **extra):
            return paths.guard({"cwd": self.repo, "tool_name": "Read", "tool_input": {"file_path": path}, **extra})[0]
        self.assertEqual(guard(os.path.join(self.other, ".env.jobs"), agent_id="a"), 2)
        self.assertEqual(guard(os.path.join(self.other, "private", "z.txt"), agent_id="a"), 2)
        self.assertEqual(guard(os.path.join(self.other, "shop", "app.cjs"), agent_id="a"), 0)
        self.assertEqual(guard(os.path.join(self.other, ".env.jobs")), 0)             # the main session may
        shell = {"cwd": self.repo, "agent_id": "a", "tool_input": {"command": "cat " + os.path.join(self.other, "private", "z.txt")}}
        self.assertEqual(paths.guard(shell)[0], 2)


class ReviewerWithoutDomains(DomainCase):
    def test_a_reviewer_is_not_held_to_the_builders_envelope(self):
        cfg = json.load(open(os.path.join(self.repo, "ironpale.json"), encoding="utf-8"))
        cfg["agent_return"] = {"agents": "checker", "status_regex": "(?i)STATUS\\W*(ok|finding)",
                               "review": {"agents": ["checker"], "status_map": {"ok": "verified", "finding": "finding"}}}
        write(self.repo, "ironpale.json", json.dumps(cfg))
        handoff.handoff(self.repo, "T-1", self.repo, ["README.md"], force="no specialist", out=quiet)
        builder = {"cwd": self.repo, "agent_id": "a", "agent_type": "anyone", "last_assistant_message": "nothing"}
        self.assertEqual(return_check.check(builder)[0], 2)
        # Gate change: the reviewer comes with its own transcript (no review is recorded without one).
        checker = {"cwd": self.repo, "agent_id": "b", "agent_type": "checker", "last_assistant_message": "STATUS: ok\nticket: T-1",
               "agent_transcript_path": reviewer_transcript(self, "b")}
        rc, msgs = return_check.check(checker)
        self.assertEqual(rc, 0)
        self.assertIn("[REVIEW] T-1", "\n".join(msgs))
