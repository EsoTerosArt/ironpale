"""The core rules: open tickets do not share files, a ticket is ended explicitly and a superseded attempt changes
nothing, a domain's anchored guards and a purpose's floor cannot be switched off, the config is type-checked, key
values are found in their usual encodings, splinters are recorded and counted, every event says where it came from,
and tool output is measured."""
import base64
import json
import os
import urllib.parse
import unittest

from tests.test_ironpale import RepoCase, quiet, sh, write
from ironpale import common as C
from ironpale import handoff, install, project, return_check, tokens, vault

HOME = os.environ["IRONPALE_HOME"]


class Lines:
    def __init__(self):
        self.lines = []

    def __call__(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))

    def __str__(self):
        return "\n".join(self.lines)


# ---------------------------------------------------------------- overlap
class Overlap(RepoCase):
    def test_entries_cover_each_other_both_ways(self):
        self.assertEqual(handoff.overlap(["src/pay/match.py"], ["src/pay/*"]), ["src/pay/match.py"])
        self.assertEqual(handoff.overlap(["src/*"], ["src/pay/*"]), ["src/*"])
        self.assertEqual(handoff.overlap(["src/web/*"], ["src/pay/*"]), [])

    def test_a_second_open_ticket_on_the_same_files_is_refused_and_force_is_logged(self):
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)
        out = Lines()
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py", "b.py"], out=out), 3)
        self.assertIn("HANDOFF_OVERLAP", str(out))
        self.assertIn("T-1", str(out))
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], force="T-1 is parked", out=quiet), 0)

    def test_a_returned_ticket_no_longer_holds_its_files(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        handoff.record_return(self.repo, "T-1", "blocked", out=quiet)
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], out=quiet), 0)


# ---------------------------------------------------------------- close and attempts
class CloseAndAttempts(RepoCase):
    def test_close_ends_the_ticket_once_and_a_closed_id_takes_no_handoff(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        self.assertEqual(handoff.close(self.repo, "T-1", "abandoned", "wrong approach", out=quiet), 0)
        self.assertIsNone(C.envelope(self.repo))
        self.assertEqual(handoff.close(self.repo, "T-1", "abandoned", out=quiet), 0)
        self.assertEqual(len([e for e in C.events(self.repo) if e.get("event") == "close"]), 1)
        self.assertEqual(handoff.lifecycle(self.repo)["T-1"]["state"], "closed")
        out = Lines()
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=out), 3)
        self.assertIn("HANDOFF_CLOSED", str(out))
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], force="reopened: new facts", out=quiet), 0)

    def test_closing_an_unknown_ticket_is_an_error(self):
        self.assertEqual(handoff.close(self.repo, "NOPE", "done", out=quiet), 2)

    def test_close_remove_keeps_a_worktree_with_uncommitted_work(self):
        wt = self.repo + "-wt"
        sh("git", "worktree", "add", "-q", "-b", "wt", wt, cwd=self.repo)
        self.addCleanup(lambda: sh("git", "worktree", "remove", "--force", wt, cwd=self.repo))
        handoff.handoff(self.repo, "T-5", wt, ["a.py"], out=quiet)
        write(wt, "a.py", "changed\n")
        self.assertEqual(handoff.close(self.repo, "T-5", "superseded", remove=True, out=quiet), 3)
        self.assertTrue(os.path.isdir(wt))
        sh("git", "checkout", "--", "a.py", cwd=wt)
        self.assertEqual(handoff.close(self.repo, "T-5", "superseded", remove=True, out=quiet), 0)
        self.assertFalse(os.path.isdir(wt))

    def test_each_handoff_is_a_new_attempt_and_an_old_envelope_put_back_by_hand_is_rejected(self):
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        self.assertEqual(C.envelope(self.repo)["attempt"], 1)
        old = C.envelope(self.repo)
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        self.assertEqual(C.envelope(self.repo)["attempt"], 2)
        self.assertTrue(return_check.stale(old, self.repo))
        self.assertFalse(return_check.stale(C.envelope(self.repo), self.repo))
        with open(os.path.join(self.repo, C.ENVELOPE), "w", encoding="utf-8") as f:
            json.dump(old, f)
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "a1", "last_assistant_message": "x"})
        self.assertEqual(rc, 2)         # not the envelope the last handoff wrote: it cannot pass as "superseded"
        self.assertIn("RETURN_ENVELOPE_CHANGED", " ".join(msgs))
        self.assertNotIn("RETURN_STALE", " ".join(msgs))


# ---------------------------------------------------------------- anchored guards and floors
class AnchoredGuards(RepoCase):
    def config(self, **extra):
        cfg = {"domains": {"pay": {"paths": ["a.py"], "role": "payments",
                                   "requires_guards": [{"guard": "return-check", "reason": "money moves on a return"}]}}}
        cfg.update(extra)
        write(self.repo, C.CONFIG, json.dumps(cfg))

    def test_a_domain_is_not_handed_off_while_an_anchored_guard_is_off_or_not_installed(self):
        self.config()
        out = Lines()
        self.assertEqual(handoff.handoff(self.repo, "P-1", self.repo, [], domain="pay", out=out), 3)
        self.assertIn("not installed", str(out))
        self.assertIn("money moves on a return", str(out))
        install.install(self.repo, out=quiet)
        self.assertIn("return-check", install.installed(self.repo))
        self.assertEqual(handoff.handoff(self.repo, "P-1", self.repo, [], domain="pay", out=quiet), 0)

    def test_force_does_not_pass_an_anchored_guard_that_is_switched_off(self):
        install.install(self.repo, out=quiet)
        self.config(guards=["path-guard"])
        out = Lines()
        self.assertEqual(handoff.handoff(self.repo, "P-1", self.repo, ["a.py"], domain="pay", force="urgent",
                                                 out=out), 3)
        self.assertIn("switched off", str(out))

    def test_the_money_floor_puts_guards_back_and_says_so(self):
        write(self.repo, C.CONFIG, json.dumps({"purpose": "money", "guards": ["path-guard"]}))
        self.assertIn("return-check", C.config(self.repo)["guards"])
        self.assertIn("CONFIG-W-FLOOR", [p["code"] for p in C.config_problems(self.repo)])
        write(self.repo, C.CONFIG, json.dumps({"purpose": "prototype", "guards": ["path-guard"]}))
        self.assertEqual(C.config(self.repo)["guards"], ["path-guard"])


# ---------------------------------------------------------------- deeper validation
class Validation(RepoCase):
    def codes(self, cfg):
        write(self.repo, C.CONFIG, json.dumps(cfg))
        return [p["code"] for p in C.config_problems(self.repo)]

    def test_a_wrong_type_is_an_error_and_stops_agents(self):
        self.assertEqual(self.codes({"guards": "path-guard"}), ["CONFIG-E-TYPE"])
        self.assertEqual(self.codes({"max_open_handoffs": "2"}), ["CONFIG-E-TYPE"])
        self.assertEqual(self.codes({"link_guard": 1}), ["CONFIG-E-TYPE"])
        self.assertTrue(C.config_errors(self.repo))
        self.assertEqual(self.codes({"max_open_handoffs": 3, "target": None, "lost_after_hours": 0.5}), [])

    def test_names_regexes_and_domains(self):
        self.assertEqual(self.codes({"guards": ["path-gaurd"]}), ["CONFIG-W-UNKNOWN-GUARD"])
        self.assertEqual(self.codes({"extra_tamper_regex": ["("]}), ["CONFIG-E-BAD-REGEX"])
        self.assertEqual(self.codes({"agent_commands_denied": [["[", "x"]]}), ["CONFIG-E-BAD-REGEX"])
        self.assertEqual(self.codes({"agent_commands_allowed": ["shipp"]}), ["CONFIG-W-UNKNOWN-COMMAND"])
        self.assertEqual(self.codes({"domains": {"marshal": {"paths": ["a.py"]}}}), ["CONFIG-E-RESERVED"])
        self.assertEqual(self.codes({"domains": {"pay": {"role": "x"}}}), ["CONFIG-E-DOMAIN"])
        self.assertEqual(self.codes({"domains": {"pay": {"paths": ["a.py"], "requires_guards": ["trial"]}}}),
                         ["CONFIG-E-UNKNOWN-GUARD"])


# ---------------------------------------------------------------- encoded key values
class EncodedSecrets(unittest.TestCase):
    VALUE = "sk-test-0123456789abcdef"

    def setUp(self):
        self.path = os.path.join(HOME, "keys.env")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(f"TEST_API_KEY={self.VALUE}\n")
        self.addCleanup(os.remove, self.path)

    def test_raw_and_common_encodings_are_found(self):
        v = self.VALUE
        for text in (v, urllib.parse.quote(v, safe=""), json.dumps({"k": v}), base64.b64encode(v.encode()).decode(),
                     base64.urlsafe_b64encode(v.encode()).decode().rstrip("="), "x?token=" + urllib.parse.quote_plus(v)):
            self.assertTrue(vault.contains_secret(f"before {text} after"), text)

    def test_a_basic_auth_header_is_found_whatever_the_user_name(self):
        for user in ("a", "ab", "abc", "alice", "service-account"):
            header = "Authorization: Basic " + base64.b64encode(f"{user}:{self.VALUE}".encode()).decode()
            self.assertTrue(vault.contains_secret(header), user)

    def test_other_text_is_not_flagged(self):
        self.assertFalse(vault.contains_secret("sk-test-0123456789 is not the key, nor is abcdef"))


# ---------------------------------------------------------------- splinters, reasons, origin
class Splinters(RepoCase):
    REPORT = ("verified\n**Decisions**\nx\n**Splinters**\n- docs/setup.md: names a script that is gone -> delete the line\n"
              "- none else\n**Files**\na.py\n")

    def test_lines_naming_a_file_are_read(self):
        self.assertEqual(return_check.splinters(self.REPORT)[0][0], "docs/setup.md")
        self.assertEqual(return_check.splinters("Splinters\nsrc/x.py: old name -> rename it\nDecisions\n")[0][0], "src/x.py")
        self.assertEqual(return_check.splinters("Decisions\nnothing\n"), [])

    def test_a_file_named_by_several_tickets_shows_in_status(self):
        for t in ("T-1", "T-2", "T-3"):
            C.log_event(self.repo, event="splinter", ticket=t, path="docs/setup.md", text="stale")
        C.log_event(self.repo, event="splinter", ticket="T-1", path="once.py", text="x")
        lines = project.recurring_splinters(self.repo)
        self.assertEqual(len(lines), 1)
        self.assertIn("docs/setup.md · 3 tickets", lines[0])

    def test_events_say_where_they_came_from(self):
        C.log_event(self.repo, event="probe")
        self.assertEqual(C.events(self.repo)[-1]["origin"], "cli")
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        handoff.record_return(self.repo, "T-1", "blocked", out=quiet, reason="needs_input")
        self.assertEqual(C.events(self.repo)[-1]["reason"], "needs_input")


# ---------------------------------------------------------------- tool output
class ByTool(RepoCase):
    def test_reads_of_the_same_file_and_range_count_as_re_reads(self):
        claude = os.path.join(self.repo, "claude-home")
        slug = __import__("re").sub(r"[^A-Za-z0-9]", "-", os.path.abspath(self.repo))
        folder = os.path.join(claude, "projects", slug, "s1", "subagents")
        os.makedirs(folder)

        def use(i, name, **inp):
            return {"message": {"role": "assistant", "content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}

        def result(i, text):
            return {"message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": text}]}}

        rows = [use("1", "Read", file_path="a.py"), result("1", "x" * 400),
                use("2", "Read", file_path="a.py"), result("2", "x" * 400),
                use("3", "Read", file_path="a.py", offset=10), result("3", "x" * 40),
                use("4", "Bash", command="pytest"), result("4", [{"type": "text", "text": "y" * 800}])]
        with open(os.path.join(folder, "agent-1.jsonl"), "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        old = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = claude
        try:
            data = tokens.by_tool(self.repo)
        finally:
            if old is None:
                del os.environ["CLAUDE_CONFIG_DIR"]
            else:
                os.environ["CLAUDE_CONFIG_DIR"] = old
        self.assertEqual(data["Read"], {"calls": 3, "chars": 840, "rereads": 1, "reread_chars": 400})
        self.assertEqual(data["Bash"]["chars"], 800)


if __name__ == "__main__":
    unittest.main()
