"""`hook.py run`: an agent sees the failures and the end of a command's output; the whole of it goes to a log."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import caller, paths, run, shell_guard, spin  # noqa: E402
from ironpale import common as C  # noqa: E402
from tests.test_ironpale import HOOK, RepoCase, write  # noqa: E402

PY = sys.executable
# A unittest module with many passing tests and, when FAIL is set, one failing test: verbose output runs to hundreds
# of lines, the shape of output that costs an agent its context. A file `fail.flag` next to it adds the failing test.
MANY = '''import os, unittest
class T(unittest.TestCase):
    pass
for i in range(300):
    setattr(T, "test_%03d" % i, lambda self: None)
if os.path.exists("fail.flag"):
    def test_fail(self):
        self.assertEqual(1, 2)
    T.test_fail = test_fail
'''


class RunCase(RepoCase):
    def setUp(self):
        super().setUp()
        self.work = tempfile.mkdtemp(prefix="ip_run_")       # scripts live outside the repo; the repo holds the logs
        self.addCleanup(shutil.rmtree, self.work, True)

    def script(self, name, text):
        write(self.work, name, text)
        return f'"{PY}" {name}'

    def go(self, command, tail=None, timeout=60):
        lines = []
        rc = run.run(self.repo, [command], tail=tail, cwd=self.work, timeout=timeout, out=lines.append)
        return rc, "\n".join(lines)

    def logs(self):
        folder = os.path.join(C.state_dir(self.repo), "runs")
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def log_text(self):
        return open(os.path.join(C.state_dir(self.repo), "runs", self.logs()[-1]), encoding="utf-8").read()


class Output(RunCase):
    def test_exit_code_is_kept_and_short_output_is_printed_whole(self):
        rc, shown = self.go(self.script("three.py", "print('alpha')\nprint('beta')\nraise SystemExit(3)\n"))
        self.assertEqual(rc, 3)
        self.assertIn("alpha", shown)
        self.assertIn("beta", shown)
        self.assertNotIn("[RUN]", shown)          # whole output: no header, nothing cut
        self.assertEqual(len(self.logs()), 1)
        self.assertIn("alpha", self.log_text())

    def test_long_output_shows_header_failures_and_tail_and_the_log_holds_everything(self):
        cmd = self.script("long.py", "import sys\nfor i in range(1000):\n    print('line %d' % i)\n"
                                     "    if i == 100: print('FAIL: test_x (m.T.test_x)')\n"
                                     "    if i == 200: print('ValueError: bad input')\n"
                                     "print('the summary')\nsys.exit(1)\n")
        rc, shown = self.go(cmd, tail=10)
        self.assertEqual(rc, 1)
        first = shown.splitlines()[0]
        self.assertTrue(first.startswith("[RUN] exit 1"), first)
        self.assertIn("1003 lines", first)
        log = os.path.join(C.state_dir(self.repo), "runs", self.logs()[-1])
        self.assertIn(os.path.realpath(log).replace("\\", "/"), first.replace("\\", "/"))
        self.assertIn("FAIL: test_x (m.T.test_x)", shown)
        self.assertIn("ValueError: bad input", shown)
        self.assertIn("the summary", shown)
        self.assertIn("line 999", shown)
        self.assertNotIn("line 500", shown)
        self.assertLess(len(shown.splitlines()), 40)
        full = self.log_text()
        self.assertIn("line 500", full)
        self.assertIn("line 0\n", full.replace("\r\n", "\n"))
        e = [x for x in C.events(self.repo) if x["event"] == "run"][-1]
        self.assertEqual((e["rc"], e["lines"]), (1, 1003))
        self.assertEqual(e["shown"], len(shown.splitlines()))

    def test_failure_lines_are_not_repeated(self):
        cmd = self.script("same.py", "for i in range(300):\n    print('ERROR: same thing')\n    print('filler')\n")
        _rc, shown = self.go(cmd, tail=4)
        lines = shown.splitlines()
        self.assertEqual(lines[:-4].count("ERROR: same thing"), 1)

    def test_failure_lines_are_bounded(self):
        cmd = self.script("many.py", "for i in range(500):\n    print('FAIL: t%d (m.T.t%d)' % (i, i))\n    print('filler')\n")
        _rc, shown = self.go(cmd, tail=5)
        self.assertIn("FAIL: t0 (m.T.t0)", shown)                     # in order, from the start
        self.assertLessEqual(len(shown.splitlines()), run.MAX_FAILURE_LINES + 5 + 5)

    def test_tail_comes_from_the_config(self):
        write(self.repo, C.CONFIG, json.dumps({"run_tail_lines": 3}))
        _rc, shown = self.go(self.script("long.py", "for i in range(100):\n    print('line %d' % i)\n"))
        self.assertIn("line 99", shown)
        self.assertIn("line 97", shown)
        self.assertNotIn("line 96", shown)

    def test_old_logs_are_rotated(self):
        folder = os.path.join(C.state_dir(self.repo), "runs")
        os.makedirs(folder)
        for i in range(25):
            write(folder, f"20000101-000000-{i:03d}.log", "old\n")
        self.go(self.script("one.py", "print(1)\n"))
        left = self.logs()
        self.assertEqual(len(left), run.KEEP_LOGS)
        self.assertFalse(left[-1].startswith("20000101"))           # the new log is kept
        self.assertNotIn("20000101-000000-000.log", left)              # the oldest went first

    def test_timeout_exits_124(self):
        rc, shown = self.go(self.script("slow.py", "import time\nprint('started', flush=True)\ntime.sleep(5)\n"), timeout=1)
        self.assertEqual(rc, 124)
        self.assertIn("timed out", shown)

    def test_several_words_are_joined_into_one_command(self):
        write(self.work, "args.py", "import sys\nprint('|'.join(sys.argv[1:]))\n")
        lines = []
        run.run(self.repo, [PY, "args.py", "a b", "c"], cwd=self.work, out=lines.append)
        self.assertIn("a b|c", "\n".join(lines))

    def test_the_cli_keeps_the_exit_code(self):
        write(self.work, "exit5.py", "print('x')\nraise SystemExit(5)\n")
        r = subprocess.run([PY, HOOK, "run", "--repo", self.repo, "--", PY, "exit5.py"], cwd=self.work,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn("x", r.stdout)
        r = subprocess.run([PY, HOOK, "run", "--repo", self.repo, PY, "exit5.py"], cwd=self.work,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 2)                   # no `--`: refused with the usage, nothing run
        self.assertIn("--", r.stderr)


class SpinStillCounts(RunCase):
    def unittest_run(self, fail):
        write(self.work, "test_many.py", MANY)
        if fail:
            write(self.work, "fail.flag", "")
        return self.go(f'"{PY}" -m unittest -v test_many', tail=10)

    def test_a_failing_run_is_still_counted_through_the_trimmed_output(self):
        rc, shown = self.unittest_run(fail=True)
        self.assertEqual(rc, 1)
        self.assertLess(len(shown.splitlines()), 80)
        full = self.log_text()
        self.assertEqual(spin.failing_tests(shown), spin.failing_tests(full))
        self.assertEqual(spin.failing_tests(shown), (["test_many.T.test_fail"], False))
        self.hand()
        cmd = f'python "{HOOK}" run -- python -m unittest -v test_many'
        spin.post({"cwd": self.repo, "agent_id": "t", "tool_input": {"command": cmd}, "tool_response": {"stdout": shown}})
        state = spin.load(spin.locate(self.repo)[1])
        self.assertEqual(state["last"]["n"], 1)

    def test_a_green_run_is_still_green(self):
        rc, shown = self.unittest_run(fail=False)
        self.assertEqual(rc, 0)
        self.assertIn("[RUN]", shown)                  # it was trimmed
        self.assertEqual(spin.failing_tests(shown), ([], True))


def bash(repo, command, **who):
    data = {"cwd": repo, "tool_name": "Bash", "tool_input": {"command": command}}
    data.update(who)
    return paths.guard(data)


class Guard(RepoCase):
    def test_agents_may_run_it_and_it_is_not_gated(self):
        self.assertIn("run", shell_guard.AGENT_COMMANDS)
        self.assertEqual(shell_guard.check_coordinator_commands(f'python "{HOOK}" run -- pytest -q', {})[0], 0)
        self.assertNotIn("run", caller.GATED)
        self.assertFalse(caller.gated("run", ["python", HOOK, "run", "--", "pytest"]))

    def test_a_direct_test_command_is_denied_only_when_the_setting_is_on(self):
        self.hand()
        self.assertEqual(bash(self.repo, "python -m pytest -q", agent_id="t")[0], 0)          # off by default
        write(self.repo, C.CONFIG, json.dumps({"agent_output_via_run": True}))
        rc, msg = bash(self.repo, "python -m pytest -q", agent_id="t")
        self.assertEqual(rc, 2)
        self.assertIn("[SHELL_USE_RUN]", msg)
        self.assertIn("run -- python -m pytest -q", msg)
        self.assertIn("hook.py", msg)
        self.assertEqual(bash(self.repo, f'python "{HOOK}" run -- python -m pytest -q', agent_id="t")[0], 0)
        self.assertEqual(bash(self.repo, f'python "{HOOK}" run -- echo hi && pytest -q', agent_id="t")[0], 2)
        self.assertEqual(bash(self.repo, "git status", agent_id="t")[0], 0)
        self.assertEqual(bash(self.repo, "python -m pytest -q")[0], 0)                           # main session

    def test_a_wrapped_command_is_still_hit_by_agent_commands_denied(self):
        self.hand()
        for on in (False, True):
            write(self.repo, C.CONFIG, json.dumps({"agent_output_via_run": on,
                                                   "agent_commands_denied": [[r"\bcurl\b", "network"]]}))
            rc, msg = bash(self.repo, f'python "{HOOK}" run -- curl https://example.com', agent_id="t")
            self.assertEqual(rc, 2, on)
            self.assertIn("[SHELL_DENIED]", msg)

    def test_the_new_settings_are_type_checked(self):
        self.assertIs(C.DEFAULTS["agent_output_via_run"], False)
        self.assertEqual(C.DEFAULTS["run_tail_lines"], 40)
        write(self.repo, C.CONFIG, json.dumps({"agent_output_via_run": "yes", "run_tail_lines": "40"}))
        bad = {p["path"].rsplit(":", 1)[-1] for p in C.config_problems(self.repo) if p["code"] == "CONFIG-E-TYPE"}
        self.assertEqual(bad, {"agent_output_via_run", "run_tail_lines"})

    def test_only_a_test_runner_in_command_position_is_sent_to_run(self):
        self.hand()
        write(self.repo, C.CONFIG, json.dumps({"agent_output_via_run": True}))
        for cmd in ("grep -rn pytest README.md", "pip install pytest", "git log --grep unittest",
                    "cat tests/test_unittest_x.py", "ls node_modules/jest", "npm install jest",
                    "python -m pip install pytest"):
            self.assertEqual(bash(self.repo, cmd, agent_id="t")[0], 0, cmd)
        for cmd in ("pytest -q", "npm test", "npm run test", "npx jest", "go test ./...", "cargo test",
                    "uv run pytest", "python -m unittest discover -s tests"):
            self.assertEqual(bash(self.repo, cmd, agent_id="t")[0], 2, cmd)

    def test_a_command_with_a_prefix_or_a_cd_is_suggested_whole_and_the_suggestion_passes(self):
        self.hand()
        write(self.repo, C.CONFIG, json.dumps({"agent_output_via_run": True}))
        for cmd in ("FOO=1 pytest -q", "cd tests && python -m pytest", "pytest -q | tail -5"):
            rc, msg = bash(self.repo, cmd, agent_id="t")
            self.assertEqual(rc, 2, cmd)
            self.assertIn(f'run -- "{cmd}"', msg)
            suggested = msg[msg.index("`python") + 1:msg.rindex("`")]
            self.assertEqual(bash(self.repo, suggested, agent_id="t")[0], 0, suggested)


H = HOOK.replace("\\", "/")


class WrappedCommands(RepoCase):
    """What `run` would run is checked as a command in its own right: the guards are not walked past by wrapping."""

    def setUp(self):
        super().setUp()
        self.hand()

    def denied(self, inner, code, **who):
        rc, msg = bash(self.repo, f'python "{H}" run -- {inner}', **(who or {"agent_id": "t"}))
        self.assertEqual(rc, 2, inner)
        self.assertIn(code, msg, inner)

    def test_coordinator_commands_and_guards_inside_run_are_denied(self):
        self.denied(f"python {H} return-check", "SHELL_COORDINATOR_ONLY")
        self.denied(f"python {H} handoff --ticket T-9 --worktree x", "SHELL_COORDINATOR_ONLY")
        self.denied(f"python {H} spin-post", "SHELL_COORDINATOR_ONLY")
        self.denied(f"python {H} lesson add --domain d --text t", "SHELL_COORDINATOR_ONLY")

    def test_run_inside_run_and_the_quoted_form_are_read_too(self):
        self.denied(f"python {H} run -- python {H} return-check", "SHELL_COORDINATOR_ONLY")
        self.denied(f'"python {H} return-check"', "SHELL_COORDINATOR_ONLY")
        self.denied(f"'python {H} verdict --ticket T-1 --accept'", "SHELL_COORDINATOR_ONLY")
        self.denied(f'"python {H} run -- \'python {H} handoff --ticket T-9\'"', "SHELL_COORDINATOR_ONLY")

    def test_links_inside_run_are_denied_in_every_session(self):
        for inner in ("mklink /J data C:/real", "cmd /c mklink /J a b", "cmd //c mklink /J a b", "ln -s ../real data",
                      '"mklink /J data C:/real"'):
            self.denied(inner, "SHELL_LINK", agent_id="t")
            self.denied(inner, "SHELL_LINK", cwd=self.repo)                   # main session too

    def test_a_recursive_delete_of_a_folder_with_a_link_inside_run_is_denied(self):
        from tests.test_shell_guard import make_link
        target = tempfile.mkdtemp(prefix="ip_target_")
        self.addCleanup(shutil.rmtree, target, True)
        holder = os.path.join(self.repo, "holder")
        os.makedirs(holder)
        if not make_link(os.path.join(holder, "data"), target):
            self.skipTest("links cannot be made here")
        self.addCleanup(lambda: subprocess.run(["cmd", "/c", "rmdir", os.path.join(holder, "data")]) if os.name == "nt"
                        else os.unlink(os.path.join(holder, "data")))
        self.denied("rm -rf holder", "SHELL_LINK_DELETE")
        self.denied('"rm -rf holder"', "SHELL_LINK_DELETE")
        os.makedirs(os.path.join(self.repo, "plain"))
        self.assertEqual(bash(self.repo, f'python "{H}" run -- rm -rf plain', agent_id="t")[0], 0)

    def test_ordinary_wrapped_commands_pass(self):
        for inner in ("python -m pytest -q", '"cd tests && python -m unittest"', "npm test"):
            self.assertEqual(bash(self.repo, f'python "{H}" run -- {inner}', agent_id="t")[0], 0, inner)

    def test_run_itself_refuses_a_ironpale_command(self):
        lines = []
        rc = run.run(self.repo, [f'python "{H}" status'], out=lines.append)
        self.assertEqual(rc, 2)
        self.assertIn("[RUN_NESTED]", "\n".join(lines))
        self.assertFalse(os.path.isdir(os.path.join(C.state_dir(self.repo), "runs")))     # nothing was run


class Limits(RunCase):
    def cli(self, *args):
        return subprocess.run([PY, HOOK, "run", "--repo", self.repo, *args], cwd=self.work, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")

    def test_a_tail_below_one_is_refused_on_the_command_line(self):
        write(self.work, "one.py", "print(1)\n")
        for bad in ("0", "-3"):
            r = self.cli("--tail", bad, "--", PY, "one.py")
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("--tail", r.stderr)

    def test_the_tail_is_clamped_so_failures_stay_visible_and_trimming_stays(self):
        cmd = self.script("long.py", "for i in range(1000):\n    print('line %d' % i)\n"
                                     "    if i == 10: print('FAIL: test_x (m.T.test_x)')\n")
        write(self.repo, C.CONFIG, json.dumps({"run_tail_lines": 0}))
        _rc, shown = self.go(cmd)
        self.assertIn("FAIL: test_x (m.T.test_x)", shown)
        self.assertIn("line 999", shown)
        self.assertIn("CONFIG-W-RANGE", [p["code"] for p in C.config_problems(self.repo)])
        _rc, shown = self.go(cmd, tail=100000)
        self.assertTrue(shown.startswith("[RUN] exit"), shown[:80])
        self.assertLessEqual(len(shown.splitlines()), C.RUN_TAIL_RANGE[1] + 10)

    def test_a_timeout_stops_the_whole_process_tree(self):
        import time
        cmd = self.script("ticks.py", "import time\nfor i in range(400):\n    print('tick', i, flush=True)\n"
                                      "    time.sleep(0.05)\n")
        rc, _shown = self.go(cmd, timeout=1)
        self.assertEqual(rc, 124)
        log = os.path.join(C.state_dir(self.repo), "runs", self.logs()[-1])
        size = os.path.getsize(log)
        time.sleep(1.5)
        self.assertEqual(os.path.getsize(log), size)              # nothing is writing to it any more

    def test_long_lines_are_cut_and_short_means_short_in_characters_too(self):
        _rc, shown = self.go(self.script("wide.py", "print('x' * 5000)\nprint('end')\n"))
        self.assertIn("chars cut", shown)
        self.assertLess(max(len(x) for x in shown.splitlines()), run.MAX_LINE_CHARS + 40)
        self.assertIn("end", shown)
        _rc, shown = self.go(self.script("bulk.py", "for i in range(60):\n    print(str(i) + 'y' * 1500)\n"
                                                    "print('FAIL: test_z (m.T.test_z)')\nprint('FAILED (failures=1)')\n"))
        self.assertTrue(shown.startswith("[RUN] exit"), shown[:80])     # 62 lines, but 90,000 characters
        self.assertLessEqual(len(shown), run.MAX_SHOWN_CHARS + 2000)
        self.assertIn("FAILED (failures=1)", shown)
        self.assertEqual(spin.failing_tests(shown)[0], ["m.T.test_z"])


if __name__ == "__main__":
    unittest.main()
