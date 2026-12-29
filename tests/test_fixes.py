"""A ticket needs a stated end, a domain's anchored guards keep running for the life of its ticket, a project
resolves cited files from the folders a domain owns, long multi-dot file names are read whole, and an agent may run
only the IronPale commands on its list."""
import json
import os
import unittest
from unittest import mock

import tests
from tests.test_core import Lines
from tests.test_ironpale import RepoCase, quiet, sh, write
from ironpale import common as C
from ironpale import handoff, hook, install, receipts
from ironpale.shell_guard import check_coordinator_commands

H = "C:/tools/ironpale/ironpale/hook.py"


class StatedEnd(RepoCase):
    def setUp(self):
        super().setUp()
        C.DEFAULTS["min_accept"] = tests.SHIPPED_MIN_ACCEPT
        self.addCleanup(C.DEFAULTS.__setitem__, "min_accept", 0)

    def test_a_ticket_without_an_acceptance_item_is_not_handed_off(self):
        self.assertEqual(tests.SHIPPED_MIN_ACCEPT, 1)
        out = Lines()
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=out), 3)
        self.assertIn("HANDOFF_NO_ACCEPT", str(out))
        self.assertIsNone(C.envelope(self.repo))
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], accept=["  "], out=quiet), 3)
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], accept=["prints 3"], out=quiet), 0)

    def test_force_or_the_project_setting_lets_it_through(self):
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], force="spike", out=quiet), 0)
        write(self.repo, C.CONFIG, json.dumps({"min_accept": 0}))
        sh("git", "add", "-A", cwd=self.repo)       # the config is a locked (human-only) file: committed before it is handed off
        sh("git", "commit", "-qm", "cfg", cwd=self.repo)
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["b.py"], out=quiet), 0)


class AnchoredForTheTicketsLife(RepoCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, C, "ORIGIN", C.ORIGIN)       # run_hook names the hook as the origin of later events
        install.install(self.repo, out=quiet)
        self.cfg = {"domains": {"pay": {"paths": ["a.py"],
                                        "requires_guards": [{"guard": "ledger", "reason": "requests are counted"}]}}}
        write(self.repo, C.CONFIG, json.dumps(self.cfg))

    def run_guard(self, name):
        calls = []
        with mock.patch.object(C, "hook_input", return_value={"cwd": self.repo, "agent_id": "a1"}), \
                mock.patch.object(hook.ledger, "stop", side_effect=lambda d: calls.append(d) or (0, "")):
            hook.run_hook(name)
        return calls

    def test_the_envelope_carries_the_anchored_guards_and_they_run_after_guards_drops_them(self):
        self.assertEqual(handoff.handoff(self.repo, "P-1", self.repo, [], domain="pay", out=quiet), 0)
        self.assertEqual(C.envelope(self.repo)["guards_required"], ["ledger"])
        self.cfg["guards"] = ["path-guard"]
        write(self.repo, C.CONFIG, json.dumps(self.cfg))
        self.assertNotIn("ledger", C.config(self.repo)["guards"])
        self.assertEqual(len(self.run_guard("ledger")), 1)

    def test_without_a_ticket_a_switched_off_guard_stays_off(self):
        self.cfg["guards"] = ["path-guard"]
        write(self.repo, C.CONFIG, json.dumps(self.cfg))
        self.assertEqual(self.run_guard("ledger"), [])

    def test_a_requirement_without_a_reason_is_a_warning(self):
        write(self.repo, C.CONFIG, json.dumps({"domains": {"pay": {"paths": ["a.py"], "requires_guards": ["ledger"]}}}))
        self.assertEqual([p["code"] for p in C.config_problems(self.repo)], ["CONFIG-W-NO-REASON"])

    def test_a_domain_cannot_take_a_claude_code_agent_name(self):
        write(self.repo, C.CONFIG, json.dumps({"domains": {"Explore": {"paths": ["a.py"]}}}))
        self.assertEqual([p["code"] for p in C.config_problems(self.repo)], ["CONFIG-E-RESERVED"])


class HubReceipts(RepoCase):
    """A project owns folders of other repositories through `linked_roots`; its agents cite files the way their
    own repository names them."""

    def setUp(self):
        super().setUp()
        self.linked = self.repo + "-drive"
        os.makedirs(os.path.join(self.linked, "shop", "web", "public"))
        os.makedirs(os.path.join(self.linked, "shop", "test"))
        self.addCleanup(__import__("shutil").rmtree, self.linked, True)
        write(os.path.join(self.linked, "shop", "web", "public"), "index.html", "<html>\n")
        write(os.path.join(self.linked, "shop", "test"), "Cart.rounding.test.js", "a\nb\n")
        write(self.repo, C.CONFIG, json.dumps({"linked_roots": [self.linked], "domains": {
            "front": {"paths": ["shop/web/*"]}, "other": {"paths": ["elsewhere/*"]}}}))

    def test_a_file_cited_from_the_domains_own_folder_resolves(self):
        text = "Changed public/index.html and test/Cart.rounding.test.js:2"
        self.assertEqual(receipts.lint(text, self.repo, domain="front"), (2, []))
        self.assertEqual(len(receipts.lint(text, self.repo, domain="other")[1]), 2)
        self.assertEqual(len(receipts.lint(text, self.repo)[1]), 2)

    def test_an_invented_file_is_still_caught(self):
        self.assertEqual(receipts.lint("see public/nope.html", self.repo, domain="front")[1], ["public/nope.html (no such file)"])

    def test_long_multi_dot_names_are_read_whole(self):
        found = receipts.REFERENCE.findall("x C:/a/Cart.rounding.test.js:12, b/c.js.before-fix-1. lib/x.ts.")
        self.assertEqual([p for p, _ in found], ["C:/a/Cart.rounding.test.js", "b/c.js.before-fix-1", "lib/x.ts"])


class AgentCommandList(unittest.TestCase):
    def blocked(self, command, cfg=None):
        return check_coordinator_commands(command, cfg or {})[0] == 2

    def test_quoted_variable_code_and_continued_forms_are_refused(self):
        for c in (f'python {H} "verdict" --ticket t --accept', f"python {H} 'ship' --ticket t",
                  f"c=verdict; python {H} $c --ticket t", f"$h = '{H}'; & python $h verdict",
                  f'python -c "import runpy; runpy.run_path(\'{H}\')"', f'& python "{H}" `\n ship --ticket t',
                  "python -m ironpale.hook ship --ticket t", "ironpale verdict --ticket t --accept"):
            self.assertTrue(self.blocked(c), c)

    def test_guards_and_writing_flags_are_refused(self):
        for c in (f"python {H} return-check < fake.json", f"python {H} recover --settle",
                  f"python {H} domains --generate", f"python {H} vault --secure", f"python {H} lesson --domain d --text t"):
            self.assertTrue(self.blocked(c), c)

    def test_reading_commands_and_searches_stay_free(self):
        for c in (f'python "{H}" recall "price" --domain api', f"python {H} hypothesis \"stale cache\"",
                  f"python {H} status", f"python {H} domains --check", f"python {H} recover", f"python {H}",
                  'grep -rn "hook.py verdict" README.md', f"cat {H}", 'rg "ironpale ship" docs/', "npm test"):
            self.assertFalse(self.blocked(c), c)

    def test_a_project_can_allow_one(self):
        self.assertFalse(self.blocked(f"python {H} lesson --domain d --text t", {"agent_commands_allowed": ["lesson"]}))


if __name__ == "__main__":
    unittest.main()
