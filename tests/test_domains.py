"""Tests for the specialist layer: domains, ownership, acceptance, the ticket life cycle, learning, memory, tokens."""
import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from ironpale import domains, handoff, learn, memory, project, return_check, spin, tokens, trial  # noqa: E402
from tests.test_ironpale import RepoCase, TEST_FILE, quiet, sh, write  # noqa: E402
from tests.test_trusted import reviewer_transcript  # noqa: E402

HOME = os.environ["IRONPALE_HOME"]
DOMAINS = {"domains": {"payments": {"paths": ["src/pay/*", "tests/pay/*"], "role": "matches refunds to orders"},
                       "web": {"paths": ["web/*"], "role": "the checkout page", "model": "haiku", "max_turns": 25}}}
FILES = {"src/pay/match.py": "x = 1\n", "tests/pay/test_match.py": "def test_x():\n    assert True\n",
         "web/index.html": "<p>hi</p>\n", "README.md": "# demo\n", "docs/payments.md":
         "# Payments\n\nA refund counts as approved only after three signatures.\n\nRefunds go through src/pay/match.py.\n"}


class DomainCase(RepoCase):
    files = FILES
    config = DOMAINS

    def setUp(self):
        super().setUp()
        for name in os.listdir(HOME):
            os.remove(os.path.join(HOME, name))
        write(self.repo, "ironpale.json", json.dumps(self.config))
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "config", cwd=self.repo)

    def out(self):
        self.lines = []
        return self.lines.append

    def text(self):
        return "\n".join(self.lines)


# ---------------------------------------------------------------- domains and generated agents
class Domains(DomainCase):
    def test_ownership(self):
        cfg = C.config(self.repo)
        self.assertEqual(domains.owners("src/pay/match.py", cfg), ["payments"])
        self.assertEqual(domains.owners("src/pay", cfg), ["payments"])              # a directory inside the domain
        self.assertEqual(domains.owners("web/index.html", cfg), ["web"])
        self.assertEqual(domains.owners("README.md", cfg), [])

    def test_generate_agents_and_knowledge_files(self):
        self.assertEqual(domains.generate(self.repo, quiet), 0)
        pay = open(os.path.join(self.repo, ".claude", "agents", "payments.md"), encoding="utf-8").read()
        for expected in ("name: payments", "model: sonnet", "maxTurns: 40", "omitClaudeMd: true", "`src/pay/*`",
                         ".ironpale/knowledge/payments.md", 'recall "<question>" --domain payments', "Acceptance", domains.MARK):
            self.assertIn(expected, pay)
        web = open(os.path.join(self.repo, ".claude", "agents", "web.md"), encoding="utf-8").read()
        self.assertIn("model: haiku", web)
        self.assertIn("maxTurns: 25", web)
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".ironpale", "knowledge", "web.md")))

    def test_regenerate_follows_the_table_but_never_overwrites_hand_written_agents(self):
        domains.generate(self.repo, quiet)
        write(self.repo, ".claude/agents/web.md", "---\nname: web\n---\nmine\n")           # no marker: hand-written
        cfg = json.loads(json.dumps(DOMAINS))
        cfg["domains"]["payments"]["role"] = "decides whether a refund is due"
        write(self.repo, "ironpale.json", json.dumps(cfg))
        domains.generate(self.repo, quiet)
        self.assertIn("decides whether a refund is due", open(os.path.join(self.repo, ".claude/agents/payments.md"), encoding="utf-8").read())
        self.assertIn("mine", open(os.path.join(self.repo, ".claude/agents/web.md")).read())

    def test_check_reports_two_owners_unowned_and_budget(self):
        cfg = json.loads(json.dumps(DOMAINS))
        cfg["domains"]["web"]["paths"].append("src/pay/*")               # the same pattern twice: a real tie
        cfg["knowledge_budget_bytes"] = 200
        write(self.repo, "ironpale.json", json.dumps(cfg))
        domains.generate(self.repo, quiet)
        write(self.repo, ".ironpale/knowledge/payments.md", "x" * 500)
        self.assertEqual(domains.check(self.repo, self.out()), 4)
        for expected in ("TWO OWNERS src/pay/match.py", "have no owner", "over the 200 budget"):
            self.assertIn(expected, self.text())

    def test_suggest_and_init_generate(self):
        domains.suggest(self.repo, self.out())
        self.assertIn('"src/*"', self.text())
        project.init(self.repo, out=quiet)
        md = open(os.path.join(self.repo, "CLAUDE.md"), encoding="utf-8").read()
        self.assertIn("`payments` (matches refunds to orders)", md)
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".claude", "agents", "payments.md")))


# ---------------------------------------------------------------- handoff with domains
class DomainHandoff(DomainCase):
    def hand(self, ticket="T-1", **kw):
        return handoff.handoff(self.repo, ticket, self.repo, kw.pop("touches", []), out=self.out(), **kw)

    def test_domain_gives_the_file_set_and_acceptance_items(self):
        self.assertEqual(self.hand(domain="payments", accept=["rejects unsigned", "has a test"]), 0)
        env = C.envelope(self.repo)
        self.assertEqual((env["domain"], env["touches"]), ("payments", ["src/pay/*", "tests/pay/*"]))
        self.assertEqual(env["accept"], {"A1": "rejects unsigned", "A2": "has a test"})

    def test_owner_is_inferred_and_foreign_split_unowned_are_refused(self):
        self.assertEqual(self.hand(touches=["src/pay/match.py"]), 0)
        self.assertEqual(C.envelope(self.repo)["domain"], "payments")
        self.assertEqual(self.hand("T-2", domain="payments", touches=["web/index.html"]), 3)
        self.assertIn("HANDOFF_FOREIGN", self.text())
        self.assertEqual(self.hand("T-2", touches=["src/pay/match.py", "web/index.html"]), 3)
        self.assertIn("HANDOFF_SPLIT", self.text())
        self.assertEqual(self.hand("T-2", touches=["README.md"]), 3)
        self.assertIn("HANDOFF_UNOWNED", self.text())
        self.assertEqual(self.hand("T-2", touches=["README.md"], force="docs fix, no specialist"), 0)
        self.assertEqual(self.hand("T-3", domain="nope"), 3)

    def test_glob_touches_work_in_the_return_check(self):
        self.hand(domain="payments")
        write(self.repo, "src/pay/match.py", "x = 2\n")
        report = "Decisions\nFiles: src/pay/match.py\nNote for next turn"
        self.assertEqual(return_check.check({"cwd": self.repo, "agent_id": "t", "agent_type": (C.envelope(self.repo) or {}).get("domain"), "last_assistant_message": report})[0], 0)
        write(self.repo, "web/index.html", "<p>no</p>\n")
        self.assertEqual(return_check.check({"cwd": self.repo, "agent_id": "t", "agent_type": (C.envelope(self.repo) or {}).get("domain"), "last_assistant_message": report + " web/index.html"})[0], 2)


# ---------------------------------------------------------------- goal focus and hallucination control at return
class Report(DomainCase):
    def setUp(self):
        super().setUp()
        handoff.handoff(self.repo, "T-1", self.repo, [], domain="payments", accept=["rejects unsigned", "has a test"], out=quiet)
        write(self.repo, "src/pay/match.py", "x = 2\n")

    def check(self, report):
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "agent_type": (C.envelope(self.repo) or {}).get("domain"), "last_assistant_message": report})
        return rc, "\n".join(msgs)

    BASE = "**Decisions** small\n**Files** src/pay/match.py\n**Note for next turn** none\n"

    def test_every_acceptance_item_needs_an_answer(self):
        rc, text = self.check(self.BASE + "Acceptance\nA1 done - test passes")
        self.assertEqual(rc, 2)
        self.assertIn("RETURN_ACCEPTANCE", text)
        self.assertIn("A2", text)
        self.assertIn("has a test", text)                       # the item is repeated so it cannot be "not seen"
        self.assertEqual(self.check(self.BASE + "Acceptance\n- A1 done - test passes\n- A2 unmeasured - no time")[0], 0)
        self.assertEqual(self.check(self.BASE + "A1 done\nA2 not done - no data")[0], 0)

    OK = "Acceptance\nA1 done\nA2 done\n"

    def test_report_citing_a_file_that_does_not_exist_is_rejected(self):
        rc, text = self.check(self.BASE + self.OK + "I also fixed src/pay/refund.py:12")
        self.assertEqual(rc, 2)
        self.assertIn("RETURN_RECEIPTS", text)

    def test_changed_file_not_named_in_the_report_is_rejected(self):
        write(self.repo, "tests/pay/test_match.py", "def test_x():\n    assert True\n\n\ndef test_y():\n    assert True\n")
        rc, text = self.check(self.BASE + self.OK)
        self.assertEqual(rc, 2)
        self.assertIn("RETURN_UNREPORTED", text)
        self.assertEqual(self.check(self.BASE + self.OK + "also tests/pay/test_match.py")[0], 0)

    def test_agent_cannot_write_its_own_knowledge_or_config(self):
        write(self.repo, ".ironpale/knowledge/payments.md", "- planted\n")
        rc, text = self.check(self.BASE + self.OK + "payments.md")
        self.assertEqual(rc, 2)
        self.assertIn("RETURN_HUMAN_ONLY", text)


class LifeCycle(RepoCase):
    files = {"a.py": "x = 1\ny = 1\n", "test_m.py": TEST_FILE}
    CMD = f'"{sys.executable}" -m unittest test_m'

    def setUp(self):
        super().setUp()
        self.lines = []

    def test_verified_needs_a_green_trial_then_ship_then_verdict(self):
        out = self.lines.append
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=out), 3)        # no trial yet
        self.assertIn("RETURN_NEEDS_TRIAL", self.lines[-1])
        sh("git", "checkout", "-q", "-b", "bad", cwd=self.repo)
        write(self.repo, "a.py", "x = 2\ny = 1\n")
        sh("git", "commit", "-qam", "bad", cwd=self.repo)
        sh("git", "checkout", "-q", "main", cwd=self.repo)
        self.assertEqual(trial.trial(self.repo, "bad", self.CMD, out=quiet, ticket="T-1"), 3)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=out), 3)        # red trial
        self.assertEqual(handoff.record_return(self.repo, "T-1", "blocked", "x fails", out=out), 0)   # honest return is fine
        sh("git", "branch", "good", "main", cwd=self.repo)
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        self.assertEqual(trial.trial(self.repo, "good", self.CMD, out=quiet, ticket="T-1"), 0)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=out), 3)        # green trial, no review
        self.assertIn("RETURN_NEEDS_REVIEW", self.lines[-1])
        review = "Ticket: T-1\nClaim: it works\nEvidence: 3 runs green\nAction: merge\nVerdict: verified"
        # Gate change: the reviewer comes with its own transcript (no review is recorded without one).
        self.assertEqual(return_check.check({"cwd": self.repo, "agent_type": "marshal", "agent_id": "m1", "last_assistant_message":
                                             review, "agent_transcript_path": reviewer_transcript(self, "m1")})[0], 0)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", evidence="see src/nope.py:3", out=out), 3)
        self.assertIn("RETURN_RECEIPTS", self.lines[-1])                                         # invented evidence
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", evidence="3 runs green", out=out), 0)
        self.assertEqual(handoff.lifecycle(self.repo)["T-1"]["state"], "unshipped")
        self.assertEqual(handoff.verdict(self.repo, "T-1", True, out=out), 3)                    # nothing shipped yet
        self.assertEqual(handoff.ship(self.repo, "T-1", "released in 1.2", out=out), 0)
        self.assertEqual(handoff.verdict(self.repo, "T-1", False, "", out=out), 3)               # a rejection needs a reason
        self.assertEqual(handoff.verdict(self.repo, "T-1", False, "users still see the old price", out=out), 0)
        self.assertEqual(handoff.lifecycle(self.repo)["T-1"]["state"], "rejected")
        self.assertIn("lesson add", self.lines[-1])

    def test_unshipped_work_blocks_new_handoffs(self):
        write(self.repo, "ironpale.json", json.dumps({"verified_requires_trial": False, "verified_requires_review": False, "max_unshipped": 1}))
        for t in ("T-1",):
            handoff.handoff(self.repo, t, self.repo, ["a.py"], out=quiet)
            handoff.record_return(self.repo, t, "verified", out=quiet)
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], out=self.lines.append), 3)
        self.assertIn("HANDOFF_UNSHIPPED", self.lines[-1])
        handoff.ship(self.repo, "T-1", out=quiet)
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], out=quiet), 0)


# ---------------------------------------------------------------- learning loop
class Lessons(DomainCase):
    GOOD = "Unsigned is not approved: require three signatures before payout (src/pay/match.py)."

    def add(self, **kw):
        kw.setdefault("domain", "payments")
        kw.setdefault("text", self.GOOD)
        return learn.add(self.repo, out=self.out(), **kw)

    def test_append_only_ids_and_supersede(self):
        self.assertEqual(self.add(ticket="T-1", kind="rule-leak"), 0)
        self.assertEqual(self.add(domain="web", text="The pay button must be disabled while a payment is pending."), 0)
        self.assertEqual(self.add(text="Require six signatures for amounts over the daily limit.", supersedes="L-0001"), 0)
        ids = [e["id"] for e in learn.read_all(self.repo)]
        self.assertEqual(sorted(ids), ["L-0001", "L-0002", "L-0003"])                 # ids are unique across domains
        active = [e["id"] for e in learn.entries(self.repo, "payments")]
        self.assertEqual(active, ["L-0003"])                                          # the superseded one is not served
        raw = open(os.path.join(self.repo, ".ironpale/knowledge/payments.md"), encoding="utf-8").read()
        self.assertIn("L-0001", raw)                                                  # but it stays in the file as history
        self.assertTrue(raw.index("L-0001") < raw.index("L-0003"))                    # appended, never reordered

    def test_refusals(self):
        self.assertEqual(self.add(domain="nope"), 3)
        self.assertEqual(self.add(text="too short"), 3)
        self.assertEqual(self.add(text="x" * 700), 3)
        self.assertEqual(self.add(text="The retry logic lives in src/pay/does_not_exist.py and must be idempotent."), 3)
        self.assertIn("does not exist", self.text())                                  # memory holds no invented facts
        self.assertEqual(self.add(supersedes="L-0099"), 3)
        open(os.path.join(HOME, "keys.env"), "w").write("TEST_JUDGE_KEY=demo_live_9f8e7d6c5b4a39281706\n")
        self.assertEqual(self.add(text="Use the key demo_live_9f8e7d6c5b4a39281706 for the sandbox calls."), 3)
        self.assertEqual(learn.read_all(self.repo), [])

    def test_shared_lessons_and_budget_note(self):
        cfg = dict(DOMAINS, knowledge_budget_bytes=300)
        write(self.repo, "ironpale.json", json.dumps(cfg))
        self.assertEqual(self.add(domain="shared", text="Every ticket names its acceptance items before work starts."), 0)
        self.add()
        self.add(text="Refunds are matched by order id, never by amount, to avoid double refunds.")
        self.assertIn("over the 300 budget", self.text())

    def test_lesson_linked_to_a_failure_is_shown_when_it_happens_again(self):
        handoff.handoff(self.repo, "T-1", self.repo, [], domain="payments", out=quiet)
        failing = "FAIL: test_x (tests.pay.test_match.T.test_x)\nAssertionError: 1 != 2\nFAILED (failures=1)"

        def run(code):
            write(self.repo, "src/pay/match.py", code)
            return spin.post({"cwd": self.repo, "agent_id": "t", "agent_type": (C.envelope(self.repo) or {}).get("domain"), "tool_input": {"command": "python -m unittest"},
                              "tool_response": {"stdout": "", "stderr": failing}})
        for code in ("x = 2\n", "x = 3\n", "x = 4\n"):
            rc, msg = run(code)
        self.assertEqual(rc, 2)
        self.assertNotIn("seen before", msg)
        self.assertEqual(self.add(from_ticket="T-1", text="test_x fails when the fixture amount is a float: use Decimal."), 0)
        self.assertIn("linked to failure", self.text())
        self.assertIn("seen before", spin.lock({"cwd": self.repo, "agent_id": "t", "agent_type": "payments"})[1])
        self.assertIn("use Decimal", spin.lock({"cwd": self.repo, "agent_id": "t", "agent_type": "payments"})[1])


# ---------------------------------------------------------------- memory
class Memory(DomainCase):
    def setUp(self):
        super().setUp()
        learn.add(self.repo, "payments", "Unsigned is not approved: require three signatures before payout.", out=quiet)
        learn.add(self.repo, "web", "The pay button must be disabled while a payment is pending.", out=quiet)

    def test_recall_ranks_shows_sources_and_prefers_the_asking_domain(self):
        hits = memory.recall(self.repo, "how many signatures before a refund is approved?", domain="payments")
        self.assertIn("three signatures", hits[0][1]["text"])
        sources = [d["source"] for _s, d, _stale in hits]
        self.assertTrue(any(s.startswith(".ironpale/knowledge/payments.md:") for s in sources))   # a lesson, with its line
        self.assertTrue(any(s.startswith("docs/payments.md:") for s in sources))                   # and a document paragraph
        self.assertEqual(memory.recall(self.repo, "zebra quantum llama"), [])

    def test_superseded_lessons_are_not_served_and_stale_ones_are_marked(self):
        learn.add(self.repo, "payments", "Require six signatures before payout, three was not enough.", supersedes="L-0001", out=quiet)
        texts = [d["text"] for _s, d, _st in memory.recall(self.repo, "signatures before payout", k=10)]
        self.assertFalse(any("three signatures before payout" in t and "six" not in t and "Unsigned" in t for t in texts))
        learn.add(self.repo, "payments", "Refund matching lives in src/pay/match.py and is keyed by order id.", out=quiet)
        os.remove(os.path.join(self.repo, "src/pay/match.py"))
        stale = [st for _s, d, st in memory.recall(self.repo, "refund matching order id", k=10) if "Refund matching" in d["text"]]
        self.assertEqual(stale, [True])

    def test_show_says_when_nothing_matches(self):
        lines = []
        memory.show(self.repo, "zebra quantum llama", out=lines.append)
        self.assertIn("do not invent one", lines[0])


# ---------------------------------------------------------------- token accounting
class Tokens(RepoCase):
    def test_usage_per_agent_type_from_transcripts(self):
        home = os.path.join(self.repo, "claude_home")
        os.environ["CLAUDE_CONFIG_DIR"] = home
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)
        self.assertIsNone(tokens.usage(self.repo))
        import re
        sub = os.path.join(home, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(self.repo)), "s1", "subagents")
        os.makedirs(sub)

        def agent(name, kind, rows, age_days=0):
            json.dump({"agentType": kind}, open(os.path.join(sub, f"agent-{name}.meta.json"), "w"))
            path = os.path.join(sub, f"agent-{name}.jsonl")
            with open(path, "w") as f:
                for i, (inp, write_, read, out) in enumerate(rows):
                    msg = {"role": "assistant", "id": f"{name}{i}", "usage": {"input_tokens": inp, "cache_creation_input_tokens": write_,
                                                                              "cache_read_input_tokens": read, "output_tokens": out}}
                    f.write(json.dumps({"message": msg}) + "\n" + json.dumps({"message": msg}) + "\n")   # duplicated line
            if age_days:
                old = time.time() - age_days * 86400
                os.utime(path, (old, old))
        agent("a", "payments", [(100, 1000, 0, 50), (10, 0, 1000, 20)])
        agent("b", "payments", [(5, 0, 900, 10)])
        agent("c", "marshal", [(1, 2, 3, 4)])
        agent("d", "payments", [(9999, 0, 0, 0)], age_days=30)
        data = tokens.usage(self.repo, days=7)
        self.assertEqual(data["payments"], {"runs": 2, "input": 115, "cache_write": 1000, "cache_read": 1900, "output": 80})
        self.assertEqual(data["marshal"]["runs"], 1)
        lines = []
        tokens.report(self.repo, out=lines.append)
        self.assertIn("payments", lines[2])
        self.assertIn("63%", lines[2])                       # 1900 of 3015 input tokens came from cache


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- a project's own development framework
class ProjectFramework(DomainCase):
    config = {"domains": {"web": {"paths": ["app/*"], "role": "pages"}, "api": {"paths": ["app/api/*", "lib/*"], "role": "endpoints"}},
              "report_sections": ["STATE", "Changed"], "agent_template": ".ironpale/agent_template.md",
              "verified_requires_trial": False,
              "agent_return": {"agents": "crew-*", "status_regex": "(?i)STATE\W*(checked|problem|stuck|unknown)",
                               "review": {"agents": ["crew-reviewer"], "ticket_regex": "(?im)^\W*JOB\W*:\s*(\S+)",
                                          "status_map": {"checked": "verified", "problem": "finding"}}}}
    files = dict(FILES, **{"app/page.tsx": "a\n", "app/api/route.ts": "b\n", "lib/x.ts": "c\n"})

    def test_most_specific_path_owns_the_file(self):
        cfg = C.config(self.repo)
        self.assertEqual(domains.owners("app/page.tsx", cfg), ["web"])
        self.assertEqual(domains.owners("app/api/route.ts", cfg), ["api"])          # app/api/* beats app/*
        self.assertEqual(domains.check(self.repo, quiet), 0)                        # no "two owners"
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["app/api/route.ts"], out=quiet), 0)
        self.assertEqual(C.envelope(self.repo)["domain"], "api")

    def test_project_template_in_its_own_language(self):
        write(self.repo, ".ironpale/agent_template.md", "---\nname: {name}\nmodel: {model}\n---\nYou are the {name} expert: {role}. "
              "Your paths: {paths}. Lessons: {knowledge}. Report: {sections}.\n")
        domains.generate(self.repo, quiet)
        text = open(os.path.join(self.repo, ".claude/agents/api.md"), encoding="utf-8").read()
        self.assertIn("You are the api expert: endpoints.", text)
        self.assertIn("**STATE**, **Changed**", text)
        self.assertIn(domains.MARK, text)                                           # added even though the template has none

    def test_work_already_in_the_tree_is_not_blamed_on_the_agent(self):
        write(self.repo, "lib/x.ts", "coordinator was editing this\n")              # modified before the handoff
        write(self.repo, "notes.txt", "scratch\n")                                  # untracked before the handoff
        lines = []
        handoff.handoff(self.repo, "T-1", self.repo, ["app/page.tsx"], out=lines.append)
        self.assertTrue(any("HANDOFF_NOTE" in line for line in lines))
        write(self.repo, "app/page.tsx", "changed\n")
        report = "STATE: checked\nChanged: app/page.tsx"
        self.assertEqual(return_check.check({"cwd": self.repo, "agent_id": "t", "agent_type": (C.envelope(self.repo) or {}).get("domain"), "last_assistant_message": report})[0], 0)
        write(self.repo, "notes.txt", "the agent touched it\n")                     # now the agent changes it
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "agent_type": (C.envelope(self.repo) or {}).get("domain"), "last_assistant_message": report + " notes.txt"})
        self.assertEqual(rc, 2)
        self.assertIn("notes.txt", "\n".join(msgs))

    def test_existing_role_agent_review_is_recorded_for_the_ticket(self):
        handoff.handoff(self.repo, "T-5", self.repo, ["app/page.tsx"], out=quiet)
        os.remove(os.path.join(self.repo, C.ENVELOPE))                              # the reviewer runs outside the envelope
        # Gate change: the reviewer comes with its own transcript (no review is recorded without one).
        path = reviewer_transcript(self, "z")
        back = lambda text, agent="crew-reviewer": return_check.check(  # noqa: E731
            {"cwd": self.repo, "agent_type": agent, "agent_id": "z", "last_assistant_message": text,
             "agent_transcript_path": path})
        self.assertEqual(handoff.record_return(self.repo, "T-5", "verified", out=quiet), 3)      # no review yet
        back("JOB: T-5\nSTATE: checked\nRead it in the record.", agent="crew-auditor")  # not a reviewer here
        self.assertIsNone(handoff.lifecycle(self.repo)["T-5"]["review"])
        back("STATE: checked\nA general question, no ticket.")                                   # no ticket named
        self.assertIsNone(handoff.lifecycle(self.repo)["T-5"]["review"])
        back("JOB: T-5\nSTATE: problem\nWrong limit.")
        self.assertEqual(handoff.lifecycle(self.repo)["T-5"]["review"], "finding")
        self.assertEqual(handoff.record_return(self.repo, "T-5", "verified", out=quiet), 3)
        rc, msgs = back("JOB: T-5\nSTATE: checked\nFixed, read it in the record.")
        self.assertIn("T-5 · verified recorded from crew-reviewer", "\n".join(msgs))
        self.assertEqual(handoff.record_return(self.repo, "T-5", "verified", out=quiet), 0)
