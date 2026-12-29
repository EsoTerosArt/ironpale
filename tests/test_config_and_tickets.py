"""Config and ticket safety, each with the call that must still pass. A broken config never means "the project's
rules", an unknown key is reported, sub-agents do not run the coordinator's commands, lost tickets can be settled,
ticket commands are serialised, and generation is not additive."""
import io
import json
import os
import time
import unittest
from contextlib import redirect_stderr

from tests.test_ironpale import RepoCase, quiet, sh, write
from ironpale import common as C
from ironpale import domains, handoff, hook, paths

HOME = os.environ["IRONPALE_HOME"]


def bash(repo, command, **who):
    data = {"cwd": repo, "tool_name": "Bash", "tool_input": {"command": command}}
    data.update(who)
    return paths.guard(data)


class Lines:
    def __init__(self):
        self.lines = []

    def __call__(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))

    def __str__(self):
        return "\n".join(self.lines)


# ---------------------------------------------------------------- an unreadable config
class UnreadableConfig(RepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo, C.CONFIG, '{"human_only_paths": ["deploy/*"],}')      # trailing comma: not JSON

    def test_it_is_reported_as_an_error_and_the_result_is_not_looser_than_the_defaults(self):
        errors = C.config_errors(self.repo)
        self.assertEqual([e["code"] for e in errors], ["CONFIG-E-CONFIG-PARSE"])
        self.assertEqual(C.config(self.repo)["guards"], C.DEFAULTS["guards"])

    def test_a_top_level_that_is_not_an_object_is_an_error_too(self):
        write(self.repo, C.CONFIG, '["guards"]')
        self.assertEqual(C.config_errors(self.repo)[0]["code"], "CONFIG-E-CONFIG-PARSE")

    def test_no_ticket_is_handed_off_not_even_with_force(self):
        out = Lines()
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=out), 3)
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], force="urgent", out=out), 3)
        self.assertIn("HANDOFF_CONFIG", str(out))
        self.assertIsNone(C.envelope(self.repo))

    def test_a_sub_agent_is_stopped_the_main_session_is_not(self):
        data = {"cwd": self.repo, "tool_name": "Read", "tool_input": {"file_path": "a.py"}}
        self.assertIsNone(hook._config_gate("path-guard", data, self.repo))
        rc, msg = hook._config_gate("path-guard", dict(data, agent_id="a1"), self.repo)
        self.assertEqual(rc, 2)
        self.assertIn("IRONPALE_CONFIG", msg)
        self.assertIsNone(hook._config_gate("spin-post", dict(data, agent_id="a1"), self.repo))   # after the fact: no deny

    def test_the_coordinator_is_told_once_per_distinct_problem(self):
        data = {"cwd": self.repo, "agent_id": "a1"}
        for _ in range(3):
            hook._config_gate("path-guard", data, self.repo)
        alerts = [e for e in C.events(self.repo) if e.get("event") == "alert"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["reason"], "config_unreadable")
        write(self.repo, C.CONFIG, "{not json at all")
        hook._config_gate("path-guard", data, self.repo)
        self.assertEqual(len([e for e in C.events(self.repo) if e.get("event") == "alert"]), 2)

    def test_once_fixed_nothing_is_stopped(self):
        write(self.repo, C.CONFIG, '{"human_only_paths": ["deploy/*"]}')
        self.assertIsNone(hook._config_gate("path-guard", {"cwd": self.repo, "agent_id": "a1"}, self.repo))
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)

    def test_an_unreadable_machine_config_is_an_error_as_well(self):
        path = os.path.join(HOME, "config.json")
        write(self.repo, C.CONFIG, "{}")
        open(path, "w", encoding="utf-8").write("{oops")
        self.addCleanup(os.remove, path)
        self.assertEqual([e["path"] for e in C.config_errors(self.repo)], [path])


# ---------------------------------------------------------------- unknown keys
class UnknownKeys(RepoCase):
    def test_a_misspelt_key_is_a_warning_with_the_likely_name(self):
        write(self.repo, C.CONFIG, json.dumps({"human_only_path": ["deploy/*"], "x-team": "pay", "_note": "a note",
                                               "purpose": "money"}))
        problems = C.config_problems(self.repo)
        self.assertEqual([p["code"] for p in problems], ["CONFIG-W-UNKNOWN-KEY"])
        self.assertIn("human_only_paths", problems[0]["message"])

    def test_validate_exit_codes(self):
        out = Lines()
        write(self.repo, C.CONFIG, "{}")
        self.assertEqual(hook.validate(self.repo, out=out), 0)
        write(self.repo, C.CONFIG, json.dumps({"gaurds": []}))
        self.assertEqual(hook.validate(self.repo, out=out), 1)
        write(self.repo, C.CONFIG, "{")
        self.assertEqual(hook.validate(self.repo, out=out), 3)
        out = Lines()
        hook.validate(self.repo, as_json=True, out=out)
        self.assertEqual(json.loads(str(out))["problems"][0]["severity"], "error")

    def test_every_key_init_writes_is_known(self):
        from ironpale import presets
        for purpose in presets.PURPOSES:
            for stack in presets.STACKS:
                write(self.repo, C.CONFIG, json.dumps(presets.build(purpose, stack, C.DEFAULTS)))
                self.assertEqual(C.config_problems(self.repo), [], (purpose, stack))


# ---------------------------------------------------------------- the coordinator's commands
class CoordinatorCommands(RepoCase):
    HOOK = 'python "C:/tools/ironpale/ironpale/hook.py"'

    def test_a_sub_agent_cannot_record_ship_accept_or_hand_off(self):
        for cmd in ("verdict --ticket T-1 --accept", "ship --ticket T-1", "return --ticket T-1 --status verified",
                    "handoff --ticket T-2 --worktree .", "lesson add --domain pay --text x", "trial --branch b --command x",
                    "install", "uninstall", "init --force", "calibrate", "domains --generate"):
            rc, msg = bash(self.repo, f"{self.HOOK} {cmd}", agent_id="a1")
            self.assertEqual(rc, 2, cmd)
            self.assertIn("SHELL_COORDINATOR_ONLY", msg)

    def test_a_reviewer_without_an_envelope_is_denied_too(self):
        rc, _ = bash(self.repo, f"{self.HOOK} verdict --ticket T-1 --accept", agent_id="r1", agent_type="marshal")
        self.assertEqual(rc, 2)

    def test_the_main_session_runs_them(self):
        self.assertEqual(bash(self.repo, f"{self.HOOK} verdict --ticket T-1 --accept")[0], 0)

    def test_an_agents_own_and_read_only_commands_stay_free(self):
        for cmd in ('hypothesis "the boundary is off by one"', 'recall "signatures"', "receipts r.md", "status",
                    "judge --claim a --evidence b --action c", "tokens", "vault", "recover", "domains --check"):
            self.assertEqual(bash(self.repo, f"{self.HOOK} {cmd}", agent_id="a1")[0], 0, cmd)

    def test_words_that_only_look_like_a_command_are_not_denied(self):
        for cmd in ("grep -rn return_check ironpale", "cat ironpale/handoff.py", "git log -- ironpale/trial.py",
                    "python -m unittest tests.test_shipping"):
            self.assertEqual(bash(self.repo, cmd, agent_id="a1")[0], 0, cmd)

    def test_chained_and_aliased_forms_are_caught(self):
        for cmd in (f"echo ok && {self.HOOK} ship --ticket T-1", "python -m ironpale.hook verdict --ticket T-1 --accept",
                    "ironpale trial --branch b --command true"):
            self.assertEqual(bash(self.repo, cmd, agent_id="a1")[0], 2, cmd)

    def test_a_project_can_allow_one(self):
        write(self.repo, C.CONFIG, json.dumps({"agent_commands_allowed": ["trial"]}))
        self.assertEqual(bash(self.repo, f"{self.HOOK} trial --branch b --command x", agent_id="a1")[0], 0)
        self.assertEqual(bash(self.repo, f"{self.HOOK} ship --ticket T-1", agent_id="a1")[0], 2)


# ---------------------------------------------------------------- lost tickets
class LostTickets(RepoCase):
    def worktree(self, name):
        wt = os.path.join(os.path.dirname(self.repo), os.path.basename(self.repo) + "-" + name)
        sh("git", "worktree", "add", "-q", "-b", name, wt, cwd=self.repo)
        self.addCleanup(lambda: sh("git", "worktree", "remove", "--force", wt, cwd=self.repo))
        return wt

    def test_a_ticket_whose_worktree_is_gone_is_lost_and_settles_once(self):
        wt = self.worktree("t1")
        self.assertEqual(handoff.handoff(self.repo, "T-1", wt, ["a.py"], out=quiet), 0)
        sh("git", "worktree", "remove", "--force", wt, cwd=self.repo)
        self.assertIn("T-1", handoff.lost(self.repo))
        out = Lines()
        handoff.recover(self.repo, out=out)
        self.assertIn("LOST", str(out))
        self.assertIn("T-1", handoff.open_tickets(self.repo))            # listing alone changes nothing
        handoff.recover(self.repo, out=quiet, settle=True)
        handoff.recover(self.repo, out=quiet, settle=True)
        settled = [e for e in C.events(self.repo) if e.get("event") == "return" and e.get("ticket") == "T-1"]
        self.assertEqual(len(settled), 1)
        self.assertEqual((settled[0]["status"], settled[0]["reason"]), ("blocked", "lost"))
        self.assertNotIn("T-1", handoff.open_tickets(self.repo))

    def test_an_idle_worktree_is_lost_an_active_one_is_not(self):
        wt = self.worktree("t2")
        handoff.handoff(self.repo, "T-2", wt, ["a.py"], out=quiet)
        self.assertEqual(handoff.lost(self.repo), {})
        later = time.time() + (C.DEFAULTS["lost_after_hours"] + 1) * 3600
        self.assertIn("T-2", handoff.lost(self.repo, now=later))

    def test_settling_frees_the_handoff_slot(self):
        wts = [self.worktree(f"s{i}") for i in range(3)]
        for i, wt in enumerate(wts[:2]):
            handoff.handoff(self.repo, f"S-{i}", wt, ["a.py"], out=quiet)
        self.assertEqual(handoff.handoff(self.repo, "S-2", wts[2], ["a.py"], out=quiet), 3)      # limit 2
        sh("git", "worktree", "remove", "--force", wts[0], cwd=self.repo)
        handoff.recover(self.repo, out=quiet, settle=True)
        self.assertEqual(handoff.handoff(self.repo, "S-2", wts[2], ["a.py"], out=quiet), 0)


# ---------------------------------------------------------------- one ticket command at a time
class StateLock(RepoCase):
    def test_a_nested_acquire_fails_at_once_instead_of_waiting(self):
        with C.state_lock(self.repo):
            start = time.time()
            with self.assertRaises(C.Busy):
                with C.state_lock(self.repo, wait=5):
                    pass
            self.assertLess(time.time() - start, 1)

    def test_a_ticket_command_waits_for_the_lock_and_gives_up_with_exit_4(self):
        lock = os.path.join(C.state_dir(self.repo), "state.lock")
        open(lock, "w").write("other")
        err = io.StringIO()
        start = time.time()
        with redirect_stderr(err):
            rc = hook.main(["recover", "--repo", self.repo])
        self.assertEqual(rc, 4)
        self.assertIn("IRONPALE_BUSY", err.getvalue())
        self.assertGreater(time.time() - start, 5)
        os.remove(lock)

    def test_a_lock_left_by_a_dead_process_is_taken_over(self):
        lock = os.path.join(C.state_dir(self.repo), "state.lock")
        open(lock, "w").write("dead")
        old = time.time() - 120
        os.utime(lock, (old, old))
        with C.state_lock(self.repo, wait=1):
            pass
        self.assertFalse(os.path.exists(lock))

    def test_events_stay_one_per_line(self):
        for i in range(50):
            C.log_event(self.repo, event="probe", i=i, text="é" * 50)
        probes = [e for e in C.events(self.repo) if e.get("event") == "probe"]
        self.assertEqual([e["i"] for e in probes], list(range(50)))


# ---------------------------------------------------------------- generation is not additive
class Orphans(RepoCase):
    def test_a_domain_taken_out_of_the_table_loses_its_generated_agent_a_hand_written_one_stays(self):
        table = {"pay": {"paths": ["a.py"], "role": "payments"}, "web": {"paths": ["web/*"], "role": "the page"}}
        write(self.repo, C.CONFIG, json.dumps({"domains": table}))
        domains.generate(self.repo, out=quiet)
        write(self.repo, ".claude/agents/mine.md", "---\nname: mine\n---\nhand-written\n")
        del table["web"]
        write(self.repo, C.CONFIG, json.dumps({"domains": table}))
        self.assertEqual(domains.orphans(self.repo), ["web"])
        self.assertEqual(domains.check(self.repo, out=quiet), 4)
        domains.generate(self.repo, out=quiet)
        agents = os.path.join(self.repo, ".claude", "agents")
        self.assertEqual(sorted(os.listdir(agents)), ["mine.md", "pay.md"])
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".ironpale", "knowledge", "web.md")))


if __name__ == "__main__":
    unittest.main()
