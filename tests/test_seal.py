"""The sealed event log shows any change to it, and the coordinator's commands need a caller the runtime established:
a person at a terminal, or the main session through a pass its own guard issued. A sub-agent, or its script, gets none."""
import json
import os
import threading
import unittest
from unittest import mock

from tests.test_ironpale import RepoCase, quiet
from ironpale import caller, paths, seal, vault
from ironpale import common as C

HOME = os.environ["IRONPALE_HOME"]
H = "C:/tools/ironpale/ironpale/hook.py"


def log_path(repo):
    return os.path.join(C.state_dir(repo), "events.jsonl")


def lines(repo):
    return open(log_path(repo), encoding="utf-8").read().splitlines()


def rewrite(repo, new):
    with open(log_path(repo), "w", encoding="utf-8") as f:
        f.write("\n".join(new) + "\n")


class SealedLog(RepoCase):
    def setUp(self):
        super().setUp()
        for i in range(5):
            C.log_event(self.repo, event="note", n=i)

    def problems(self):
        return seal.audit(C.state_dir(self.repo))["problems"]

    def test_an_untouched_log_holds_and_every_line_is_sealed(self):
        self.assertEqual(self.problems(), [])
        self.assertTrue(all('"seal": "' in line for line in lines(self.repo)))
        self.assertEqual(seal.report(self.repo, out=quiet), 0)
        self.assertEqual([e["n"] for e in C.events(self.repo)], list(range(5)))

    def test_a_changed_line_breaks_the_chain(self):
        ls = lines(self.repo)
        ls[2] = ls[2].replace('"n": 2', '"n": 7')
        rewrite(self.repo, ls)
        self.assertIn("line 3", self.problems()[0])
        self.assertEqual(seal.report(self.repo, out=quiet), 3)

    def test_a_byte_that_is_not_utf8_costs_its_line_and_nothing_else(self):
        path = os.path.join(C.state_dir(self.repo), "events.jsonl")
        with open(path, "ab") as f:
            f.write(b'{"event": "note", "n": "\xff\xfe"}\n')
        C.log_event(self.repo, event="note", n=5)
        self.assertEqual([e["n"] for e in C.events(self.repo)], list(range(6)))     # read on, without that line
        self.assertIn("line 6: not sealed", "\n".join(self.problems()))             # and it is named
        with open(path, "rb") as f:
            raw = f.read()
        with open(path, "wb") as f:                                                 # inside a sealed line: its seal fails
            f.write(raw.replace(b'"n": 2', b'"n": \xff', 1))
        self.assertNotIn(2, [e["n"] for e in C.events(self.repo)])
        self.assertTrue(any("line 3" in p for p in self.problems()))

    def test_a_removed_line_breaks_the_chain(self):
        ls = lines(self.repo)
        rewrite(self.repo, ls[:1] + ls[2:])
        self.assertTrue(any("line 2" in p for p in self.problems()))

    def test_lines_cut_off_the_end_are_noticed(self):
        rewrite(self.repo, lines(self.repo)[:3])
        self.assertTrue(any("cut off" in p for p in self.problems()))

    def test_a_line_written_around_ironpale_is_noticed(self):
        with open(log_path(self.repo), "a", encoding="utf-8") as f:
            f.write(json.dumps({"event": "verdict", "ticket": "T-1", "accepted": True}) + "\n")
        self.assertTrue(any("not sealed" in p for p in self.problems()))

    def test_a_line_sealed_with_another_key_is_noticed(self):
        last = lines(self.repo)[-1]
        forged = json.dumps({"event": "verdict", "ticket": "T-1"})
        with open(log_path(self.repo), "a", encoding="utf-8") as f:
            f.write(forged[:-1] + f', "seal": "{seal.mac(b"0" * 64, last[-34:-2], forged)}"}}\n')
        self.assertTrue(any("line 6" in p for p in self.problems()))

    def test_a_changed_head_is_noticed(self):
        path = os.path.join(C.state_dir(self.repo), seal.HEAD)
        head = json.load(open(path, encoding="utf-8"))
        head["n"] = 3
        json.dump(head, open(path, "w", encoding="utf-8"))
        self.assertIn("head file was changed", " ".join(self.problems()))

    def test_lines_from_before_sealing_are_counted_not_judged(self):
        rewrite(self.repo, [json.dumps({"event": "old"})] * 2 + lines(self.repo))
        result = seal.audit(C.state_dir(self.repo))
        self.assertEqual((result["before"], result["sealed"], result["problems"]), (2, 5, []))

    def test_parallel_writers_extend_one_chain(self):
        def burst(k):
            for i in range(15):
                C.log_event(self.repo, event="burst", k=k, i=i)
        threads = [threading.Thread(target=burst, args=(k,)) for k in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        result = seal.audit(C.state_dir(self.repo))
        self.assertEqual((result["sealed"], result["problems"]), (95, []))

    def test_the_seal_key_is_a_key_file(self):
        self.assertTrue(paths._is_key_file(seal.key_path()))
        rc, _ = paths.guard({"tool_name": "Read", "tool_input": {"file_path": seal.key_path()}, "cwd": self.repo})
        self.assertEqual(rc, 2)
        self.assertIn(seal.key().decode(), vault.values())


class Caller(RepoCase):
    def setUp(self):
        super().setUp()
        self.clear()
        self.addCleanup(self.clear)
        self.addCleanup(setattr, C, "CALLER", None)

    @staticmethod
    def clear():
        for name in caller.pass_files():
            os.remove(os.path.join(HOME, name))

    def test_a_pass_is_good_once_for_its_command_and_ticket(self):
        self.assertEqual(caller.issue(f'python "{H}" verdict --ticket T-1 --accept'), 1)
        self.assertFalse(caller.take("verdict", "T-2"))
        self.assertFalse(caller.take("ship", "T-1"))
        self.assertTrue(caller.take("verdict", "T-1"))
        self.assertFalse(caller.take("verdict", "T-1"))

    def test_the_coordinators_real_spellings_get_their_passes(self):
        # measured: a coordinator keeps the CLI in a variable, and mixes calls with unrelated Python code
        self.assertEqual(caller.issue(f'H="python {H}"; $H return --ticket T-1 --status verified; $H ship --ticket T-1'), 2)
        self.assertTrue(caller.take("return", "T-1") and caller.take("ship", "T-1"))
        self.assertEqual(caller.issue(f'python "{H}" return --ticket T-2 --status unmeasured; python -I -c "import json"'), 1)
        self.assertEqual(caller.issue(f"$h = '{H}'; & python $h close --ticket T-3 --reason done"), 1)

    def test_an_agent_cannot_hide_the_cli_in_a_variable_but_may_read_through_one(self):
        from ironpale.shell_guard import check_coordinator_commands
        self.assertEqual(check_coordinator_commands(f'H="python {H}"; $H verdict --ticket T-1 --accept', {})[0], 2)
        self.assertEqual(check_coordinator_commands(f"$h = '{H}'; & python $h recall price", {})[0], 0)

    def test_reading_commands_get_no_pass_and_need_none(self):
        self.assertEqual(caller.issue(f"python {H} status && python {H} recall x"), 0)
        self.assertEqual(caller.gate("status", ["status"], "", self.repo), 0)

    def test_an_expired_or_forged_pass_is_not_taken(self):
        caller.issue(f"python {H} ship --ticket T-1", now=1000)
        self.assertFalse(caller.take("ship", "T-1"))
        caller.issue(f"python {H} ship --ticket T-1")
        for name in caller.pass_files():
            with open(os.path.join(HOME, name), encoding="utf-8") as f:
                p = json.load(f)
            p["ticket"] = "T-9"
            with open(os.path.join(HOME, name), "w", encoding="utf-8") as f:
                json.dump(p, f)
        self.assertFalse(caller.take("ship", "T-9"))

    def test_under_claude_code_a_guarded_repo_needs_a_pass(self):
        with mock.patch.object(caller, "under_claude", return_value=True), \
                mock.patch.object(caller, "guarded", return_value=True):
            self.assertEqual(caller.gate("verdict", ["verdict", "--ticket", "T-1"], "T-1", self.repo, out=quiet), 5)
            caller.issue(f"python {H} verdict --ticket T-1 --accept")
            self.assertEqual(caller.gate("verdict", ["verdict", "--ticket", "T-1"], "T-1", self.repo, out=quiet), 0)
            self.assertEqual(C.CALLER, "coordinator")
            self.assertEqual(caller.gate("domains", ["domains", "--generate"], "", self.repo, out=quiet), 5)
            self.assertEqual(caller.gate("domains", ["domains", "--check"], "", self.repo, out=quiet), 0)

    def test_a_person_at_a_terminal_needs_none(self):
        with mock.patch.object(caller, "under_claude", return_value=False):
            self.assertEqual(caller.gate("verdict", ["verdict"], "T-1", self.repo, out=quiet), 0)
        self.assertEqual(C.CALLER, "human")
        C.log_event(self.repo, event="verdict", ticket="T-1")
        self.assertEqual(C.events(self.repo)[-1]["caller"], "human")

    def test_the_main_sessions_guard_issues_the_pass_and_a_sub_agents_does_not(self):
        cmd = f'python "{H}" verdict --ticket T-1 --accept'
        base = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": self.repo}
        paths.guard(dict(base, agent_id="a1"))
        self.assertFalse(caller.take("verdict", "T-1"))
        self.assertEqual(paths.guard(base)[0], 0)
        self.assertTrue(caller.take("verdict", "T-1"))

    def test_a_tools_shell_is_under_claude_code(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertTrue(caller.under_claude())


if __name__ == "__main__":
    unittest.main()
