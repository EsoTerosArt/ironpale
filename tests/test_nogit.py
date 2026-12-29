"""Tests for projects that are a plain folder, not a git repository, and for role agents that return without an envelope."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from ironpale import domains, handoff, install, learn, memory, paths, presets, project, receipts, return_check, turn_limit  # noqa: E402
from tests.test_ironpale import Session, quiet  # noqa: E402

HOME = os.environ["IRONPALE_HOME"]
CONFIG = {
    "guards": ["path-guard", "return-check", "turn-limit", "resume-gate", "ledger"],
    "memory_sources": ["*.md", "plans/*.md"],
    "exclude_paths": ["old/*", "archive*"],
    "lesson_groups": ["crew-writer"],
    "agent_return": {"agents": "crew-*", "status_regex": "(?i)STATE\\W*(checked|problem|stuck|unknown)",
                     "hint": "Start with `STATE: checked|problem|stuck|unknown`."},
}


class Plain(unittest.TestCase):
    def setUp(self):
        for name in os.listdir(HOME):
            p = os.path.join(HOME, name)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        self.root = tempfile.mkdtemp(prefix="ip_plain_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.w("ironpale.json", json.dumps(CONFIG))
        self.w("CLAUDE.md", "# rules\n")
        self.w("plans/board.md", "# Board\n\nThe refund limit is 30 days, decided in March.\n\nLaunch day is not fixed yet.\n")
        self.w("app/page.tsx", "export default function Page() {}\n")
        self.w("node_modules/pkg/README.md", "refund limit is 999\n")
        self.w("old/rules.md", "refund limit was 60 days\n")
        self.w("archive-1/notes.md", "refund limit backup\n")
        self.w(".env.local", "KEY=1\n")

    def w(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.root, name)) or self.root, exist_ok=True)
        open(os.path.join(self.root, name), "w", encoding="utf-8").write(text)

    def test_root_is_found_by_the_config_file_and_state_stays_inside_the_project(self):
        self.assertFalse(C.is_git(self.root))
        deep = os.path.join(self.root, "app")
        self.assertEqual(os.path.normcase(C.toplevel(deep)), os.path.normcase(self.root))
        self.assertIsNone(C.toplevel(tempfile.gettempdir()))
        C.log_event(self.root, event="x")
        self.assertTrue(os.path.exists(os.path.join(self.root, ".ironpale", "state", "events.jsonl")))
        self.assertEqual(C.events(self.root)[0]["event"], "x")

    def test_files_walk_skips_dependencies_excluded_folders_and_own_state(self):
        C.log_event(self.root, event="x")
        found = C.files(self.root, C.config(self.root))
        self.assertIn("plans/board.md", found)
        self.assertIn("app/page.tsx", found)
        for gone in ("node_modules/pkg/README.md", "old/rules.md", "archive-1/notes.md", ".ironpale/state/events.jsonl"):
            self.assertNotIn(gone, found)

    def test_recall_reads_the_documents_and_only_the_projects_own(self):
        hits = memory.recall(self.root, "what is the refund limit?")
        self.assertIn("30 days", hits[0][1]["text"])
        self.assertEqual(hits[0][1]["source"], "plans/board.md:3")
        sources = {d["source"].split(":")[0] for _s, d, _st in hits}
        self.assertEqual(sources, {"plans/board.md"})                    # node_modules, old and archived files are not memory

    def test_lessons_work_and_can_be_filed_under_an_agent_name(self):
        self.assertEqual(learn.add(self.root, "crew-writer", "Never write a mock server; tests run the real one.", out=quiet), 0)
        self.assertEqual(learn.add(self.root, "shared", "Prices come from the price file, never from memory.", out=quiet), 0)
        self.assertEqual(learn.add(self.root, "nobody", "This group does not exist in the configuration.", out=quiet), 3)
        self.assertIn("mock server", memory.recall(self.root, "mock server tests", domain="crew-writer")[0][1]["text"])

    def test_init_installs_only_enabled_guards_keeps_agents_and_other_hooks(self):
        self.w(".claude/agents/crew-writer.md", "---\nname: crew-writer\n---\nmine\n")
        self.w(".claude/settings.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "node tools/guard.js"}]}]}}))
        lines = []
        self.assertEqual(project.init(self.root, claude_md=False, templates=False, out=lines.append), 0)
        self.assertEqual(json.load(open(os.path.join(self.root, "ironpale.json")))["lesson_groups"], ["crew-writer"])   # config kept
        self.assertEqual(os.listdir(os.path.join(self.root, ".claude", "agents")), ["crew-writer.md"])                   # no templates
        cmds = [h["command"] for gs in install.read(self.root)["hooks"].values() for g in gs for h in g["hooks"]]
        self.assertIn("node tools/guard.js", cmds)
        ours = [c.rsplit(" ", 1)[-1] for c in cmds if install.MARK in c]
        self.assertEqual(sorted(ours), sorted(CONFIG["guards"]))          # the spin hooks are not installed
        self.assertTrue(any("not a git repository" in line for line in lines))
        self.assertEqual(open(os.path.join(self.root, "CLAUDE.md")).read(), "# rules\n")

    def test_handoff_explains_that_it_needs_git(self):
        lines = []
        self.assertEqual(handoff.handoff(self.root, "T-1", self.root, ["app"], out=lines.append), 3)
        self.assertIn("HANDOFF_NO_BASE", lines[-1])

    def test_path_guard_protects_secrets_from_agents(self):
        data = {"cwd": self.root, "agent_id": "a1", "tool_name": "Read", "tool_input": {"file_path": os.path.join(self.root, ".env.local")}}
        self.assertEqual(paths.guard(data)[0], 2)
        data["tool_input"]["file_path"] = os.path.join(self.root, "app", "page.tsx")
        self.assertEqual(paths.guard(data)[0], 0)


class RoleReturn(Plain):
    def back(self, text, agent="crew-reviewer", agent_id="z1"):
        rc, msgs = return_check.check({"cwd": self.root, "agent_type": agent, "agent_id": agent_id, "last_assistant_message": text})
        return rc, "\n".join(msgs)

    def test_status_line_is_required_with_the_projects_own_hint(self):
        rc, text = self.back("Had a look, all fine.")
        self.assertEqual(rc, 2)
        self.assertIn("STATE: checked|problem", text)
        self.assertEqual(self.back("STATE: checked\nRead it in the record, line 1200.")[0], 0)

    def test_cited_files_must_exist_hosts_and_urls_are_not_files(self):
        rc, text = self.back("STATE: problem\nProblem in app/api/orders/route.ts:40.")
        self.assertEqual(rc, 2)
        self.assertIn("RETURN_RECEIPTS", text)
        ok = ("STATE: problem\nProblem in app/page.tsx:1. The card is at cards.example/og/3.png, "
              "source https://docs.example.com/prices/list.json")
        self.assertEqual(self.back(ok, agent_id="z2")[0], 0)
        self.assertEqual(receipts.lint("see cards.example/og/3.png and app/page.tsx:1", self.root), (1, []))

    def test_file_names_with_several_dots_are_one_file(self):
        self.w("lib/release.12345.json", "{}\n")
        self.w("app/next.config.prod.mjs", "x\n")
        self.assertEqual(receipts.lint("read lib/release.12345.json and app/next.config.prod.mjs:1.", self.root), (2, []))
        total, bad = receipts.lint("read lib/release.1234.json", self.root)
        self.assertEqual((total, bad), (1, ["lib/release.1234.json (no such file)"]))

    def test_other_agents_are_not_checked_and_rejections_are_capped_per_agent(self):
        self.assertEqual(self.back("no status here", agent="Explore")[0], 0)
        self.assertEqual([self.back("x")[0], self.back("x")[0], self.back("x")[0]], [2, 2, 0])
        self.assertEqual(self.back("y", agent_id="z9")[0], 2)            # another agent starts its own count
        s = Session(self)
        rc, msg = turn_limit.stop({"transcript_path": s.transcript, "cwd": self.root})
        self.assertEqual(rc, 2)
        self.assertIn("crew-reviewer", msg)


class Preset(unittest.TestCase):
    def test_money_preset_does_not_hide_ordinary_code(self):
        secret = presets.build("money", "node", C.DEFAULTS)["secret_paths"]
        self.assertFalse(C.matches("components/pay-button.tsx", secret))
        self.assertFalse(C.matches("lib/sampleData.ts", secret))
        self.assertFalse(C.matches(".env.template", secret))
        for hidden in (".env", ".env.local", ".env.mainnet", "keys/server.pem", "ops/mnemonic.txt", "x/wallet.dat"):
            self.assertTrue(C.matches(hidden, secret), hidden)

    def test_domains_check_runs_on_a_plain_folder(self):
        root = tempfile.mkdtemp(prefix="ip_plain_")
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "models"))
        open(os.path.join(root, "models", "a.txt"), "w").write("// a\n")
        open(os.path.join(root, "ironpale.json"), "w").write(json.dumps({"domains": {"model": {"paths": ["models/*"]}}}))
        lines = []
        domains.check(root, lines.append)
        self.assertIn("model 1", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()


class Tables(Plain):
    def test_table_rows_are_separate_entries_with_their_header(self):
        self.w("plans/decisions.md", "# Decisions\n\n| # | Decision | Status |\n|---|---|---|\n"
               + "".join(f"| K{i} | filler topic number {i} | decided |\n" for i in range(1, 40))
               + "| R40 | Refund limit 30 days | decided |\n\nAfter the table.\n")
        hits = memory.recall(self.root, "refund limit", k=1)
        self.assertIn("R40", hits[0][1]["text"])                       # row 40 is found although the table is long
        self.assertIn("Decision", hits[0][1]["text"])                  # with the header for context
        self.assertEqual(hits[0][1]["source"], "plans/decisions.md:44")
