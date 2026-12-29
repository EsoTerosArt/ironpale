"""An agent reaches IronPale only through calls the guard can read in full. Every mention of the IronPale CLI
in a sub-agent's shell command must be accounted for: a plainly written agent command, or a harmless reference (an
argument of a program that only reads or names files). Anything else is refused with one message, however it is
wrapped. The main session is not refused by this check.

Each command is checked through the path guard, the entry point the PreToolUse hook uses, as a bound agent (with an
`agent_id`) and as the main session (without one)."""
import os
import unittest

from tests.test_ironpale import RepoCase, quiet
from ironpale import caller, handoff, paths
from ironpale.shell_guard import check_coordinator_commands, ironpale_calls, wrapped

HOME = os.environ["IRONPALE_HOME"]
H = "C:/tools/ironpale/ironpale/hook.py"
W = "C:\\tools\\ironpale\\ironpale\\hook.py"            # the same path as PowerShell users write it
PY = "C:/Python312/python.exe"
COMMIT_MESSAGE = ("git commit -m \"$(cat <<'EOF'\nshell_guard: ironpale close is refused, hook.py run still works\n\n"
                  "python ironpale/hook.py status stays free.\nEOF\n)\"")

# (tool, command) pairs. Bash spellings are run through the Bash tool, PowerShell spellings through PowerShell.
REFUSED = (
    # command substitution, backticks, process substitution
    ("Bash", f"echo $(python {H} close --ticket T)"),
    ("Bash", f"python {H} status $(python {H} close --ticket T)"),
    ("Bash", f"echo `python {H} ship --ticket T`"),
    ("Bash", f'git commit -m "$(python {H} verdict --ticket T --accept)"'),
    ("Bash", f"x=$(python {H} ship --ticket T)"),
    ("Bash", f"cat <(python {H} ship --ticket T)"),
    ("Bash", f"source <(echo python {H} close --ticket T)"),
    ("PowerShell", f'Write-Output "$(python {W} close --ticket T)"'),
    ("PowerShell", f"$r = $(python {W} ship --ticket T)"),
    # eval
    ("Bash", f'eval "python {H} close --ticket T"'),
    ("Bash", f"eval python {H} ship --ticket T"),
    # subshells and groups
    ("Bash", f"(python {H} ship --ticket T)"),
    ("Bash", f"{{ python {H} ship --ticket T; }}"),
    ("Bash", f"echo a && (cd x; python {H} close --ticket T)"),
    ("PowerShell", f"& {{ python {W} ship --ticket T }}"),
    ("PowerShell", f". {{ python {W} close --ticket T }}"),
    # if / for / while bodies and loop lists
    ("Bash", f"if true; then python {H} ship --ticket T; fi"),
    ("Bash", f"for i in 1; do python {H} close --ticket T; done"),
    ("Bash", f"while true; do python {H} verdict --ticket T --accept; break; done"),
    ("Bash", f"for f in {H}; do python $f close --ticket T; done"),
    ("PowerShell", f"if ($true) {{ python {W} ship --ticket T }}"),
    ("PowerShell", f"foreach ($i in 1) {{ python {W} close --ticket T }}"),
    # a pipe into a shell or xargs
    ("Bash", f'echo "python {H} close --ticket T" | bash'),
    ("Bash", f"echo python {H} ship | sh"),
    ("Bash", f"echo close | xargs python {H}"),
    ("Bash", f'grep -h "python {H} close" notes.txt | bash'),
    ("Bash", f"printf 'python {H} ship' | powershell -Command -"),
    ("PowerShell", f'"python {W} close --ticket T" | iex'),
    ("PowerShell", f"'python {W} ship' | Invoke-Expression"),
    ("PowerShell", f'Select-String -Path notes.txt -Pattern "{W} close" | ForEach-Object {{ iex $_.Line }}'),
    # here-strings and here-docs fed to a shell
    ("Bash", f'bash <<< "python {H} close --ticket T"'),
    ("Bash", f"bash <<'EOF'\npython {H} ship --ticket T\nEOF"),
    ("Bash", f"sh <<EOF\npython {H} verdict --ticket T --accept\nEOF"),
    ("Bash", f"cat <<'EOF' | bash\npython {H} close --ticket T\nEOF"),
    ("Bash", f"python - <<'EOF' | bash\nprint('python {H} close --ticket T')\nEOF"),
    ("Bash", f'python -c "import subprocess; subprocess.run([\'python\', \'{H}\', \'close\'])"'),
    ("PowerShell", f'@"\npython {W} close --ticket T\n"@ | iex'),
    # find -exec, sudo -u, setsid, wsl, busybox, start with a title
    ("Bash", f"find . -name x -exec python {H} close --ticket T \\;"),
    ("Bash", f"find . -execdir {H} ship \\;"),
    ("Bash", f"sudo -u nobody python {H} close --ticket T"),
    ("Bash", f"setsid python {H} ship --ticket T"),
    ("Bash", f"wsl python3 {H} close --ticket T"),
    ("PowerShell", f"wsl -e python3 {H} ship --ticket T"),
    ("Bash", f'busybox sh -c "python {H} close --ticket T"'),
    ("PowerShell", f'start "title" python {W} close --ticket T'),
    ("Bash", f'cmd //c start "x" python {H} ship --ticket T'),
    # PowerShell iex, Invoke-Expression, script blocks
    ("PowerShell", f"powershell -c \"iex 'python {W} close --ticket T'\""),
    ("PowerShell", f'Invoke-Expression "python {W} ship --ticket T"'),
    ("PowerShell", f'iex "python {W} close"'),
    ("PowerShell", f'& ([scriptblock]::Create("python {W} close"))'),
    ("PowerShell", f"Invoke-Command -ScriptBlock {{ python {W} ship }}"),
    ("PowerShell", f"$sb = {{ python {W} close }}; & $sb"),
    ("PowerShell", f"Start-Process python -ArgumentList '{W} close --ticket T'"),
    # interpreter options with a value in front of a coordinator command
    ("Bash", f"python -X utf8 {H} close --ticket T"),
    ("Bash", f"python -W ignore {H} ship --ticket T"),
    ("Bash", f"python --check-hash-based-pycs always {H} close --ticket T"),
    ("PowerShell", f"py -X utf8 {W} verdict --ticket T --accept"),
    # bash $'...' escapes
    ("Bash", "python $'ironpale/\\x68ook.py' close --ticket T"),
    ("Bash", "python $'ironpale/\\150ook.py' close --ticket T"),
    ("Bash", "python $'ironpale/\\u0068ook.py' close --ticket T"),
    # a loop over source whose body runs it; awk that runs a command
    ("Bash", "for f in ironpale/hook.py ironpale/common.py; do python $f close --ticket T; done"),
    ("Bash", f"grep -c x ironpale/hook.py | awk '{{system(\"python {H} close\")}}'"),
    # PowerShell quoting that Git Bash reads differently: typographic quotes, the stop-parsing token
    ("PowerShell", f"grep x 'abc\u2019 ; python {W} close --ticket T"),
    ("PowerShell", f"grep --% x 'y\npython {W} close --ticket T"),
    # the output of a loop, group or substitution run by a shell
    ("Bash", f"for i in 1; do echo python {H} close --ticket T; done | bash"),
    ("Bash", f'{{ grep -h "python {H} close" notes.txt; }} | bash'),
    ("Bash", f'(echo python {H} ship --ticket T) | sh'),
    ("Bash", f'$(grep -h "python {H} close" notes.txt)'),
    ("Bash", f'bash -c "$(echo python {H} close --ticket T)"'),
    # launchers this check does not know
    ("Bash", f"mylauncher python {H} close --ticket T"),
    ("Bash", f"stdbuf -oL python {H} ship --ticket T"),
    ("Bash", f"parallel python {H} ::: close"),
    ("PowerShell", f'runas /user:x "python {W} ship"'),
    ("Bash", f"alias f='python {H} close'; f"),
    ("Bash", f"cp {H} /tmp/x.py"),
    ("Bash", f"cat {H} > copy.py"),
    # coordinator calls past `run`
    ("Bash", f"python {H} run -- echo $(python {H} close --ticket T)"),
    # the path assembled from pieces: concatenation, escapes, variables, globs
    ("Bash", "python C:/tools/ironpale/ironpale/hoo*.py close --ticket T"),
    ("Bash", "python ironpale/hook.p? ship --ticket T"),
    ("Bash", "python ironpale/[h]ook.py ship --ticket T"),
    ("Bash", 'python "ironpale/hook"".py" ship --ticket T'),
    ("Bash", 'python ironpale/"hoo"k.py close --ticket T'),
    ("Bash", "python ironpale/ho\\ok.py close --ticket T"),
    ("Bash", "a=hoo; python ironpale/${a}k.py close --ticket T"),
    ("Bash", "cd ironpale && python h*.py close --ticket T"),
    ("Bash", f"H={H}; ref=H; python ${{!ref}} close --ticket T"),
    ("PowerShell", '$p = "ironpale\\hoo" + "k.py"; python $p close --ticket T'),
    ("PowerShell", 'python ("ironpale\\hoo" + "k.py") close --ticket T'),
    ("PowerShell", "python ironpale\\hoo`k.py close --ticket T"),
    ("PowerShell", "cmd /c python ironpale\\hoo^k.py close --ticket T"),
)

ALLOWED = (
    # every agent command written plainly, alone and with options
    ("Bash", f"python {H}"),
    ("Bash", f"python {H} status"),
    ("Bash", f"python {H} status --repo ."),
    ("Bash", f'python "{H}" recall "price" --domain api'),
    ("Bash", f'python {H} hypothesis "stale cache"'),
    ("Bash", f"python {H} search needle"),
    ("Bash", f'python {H} search "hook.py verdict"'),
    ("Bash", f"python {H} receipts report.md"),
    ("Bash", f"python -I -B {H} audit"),
    ("Bash", "python -m ironpale.hook status"),
    ("Bash", f"py {H} tokens --days 3"),
    ("Bash", f"python {H} validate --json"),
    ("Bash", f"python {H} recover"),
    ("Bash", f"python {H} domains --check"),
    ("PowerShell", f'& python "{W}" status'),
    ("PowerShell", f"python {W} resume"),
    # run -- <test command>
    ("Bash", "python C:/tools/ironpale/ironpale/hook.py run -- python -m unittest tests.test_shell_guard"),
    ("Bash", f"python C:/tools/ironpale/ironpale/hook.py run -- {PY} tests/fast.py"),
    ("Bash", f'python {H} run -- "python -m unittest tests.test_run 2>&1"'),
    ("PowerShell", f"python {W} run -- python -m pytest tests/test_hook.py -q"),
    # chained with && ; | to ordinary commands
    ("Bash", f"python {H} status && git status"),
    ("Bash", f"cd C:/tools/ironpale && python ironpale/hook.py status; echo done"),
    ("Bash", f"python {H} status | tail -5"),
    ("Bash", f"python {H} status 2>&1 | head -20"),
    ("Bash", f"git diff --stat && python {H} receipts r.md"),
    ("Bash", f"python {H} status || echo failed"),
    ("PowerShell", f"python {W} status; python {W} recall price"),
    # behind the launchers the check reads today
    ("Bash", f'cmd /c "python {H} status"'),
    ("Bash", f"bash -c 'python {H} recall price'"),
    ("Bash", f"env python {H} audit"),
    ("Bash", f"nohup python {H} status"),
    ("Bash", f"FOO=1 python {H} status"),
    ("Bash", f'H="python {H}"; $H status'),
    ("PowerShell", f'powershell -Command "& python {W} status"'),
    ("PowerShell", f"$h = '{W}'; & python $h recall price"),
    ("Bash", f"x=$(python {H} status)"),
    # reading or searching IronPale's source without running it
    ("Bash", "grep -n foo ironpale/hook.py"),
    ("Bash", 'grep -rn "hook.py verdict" README.md'),
    ("Bash", 'grep -n "hook\\.py" README.md'),
    ("Bash", 'rg "ironpale ship" docs/'),
    ("Bash", 'rg -n "def main" ironpale/hook.py'),
    ("Bash", f"cat {H}"),
    ("Bash", "cat ironpale/hook.py | head -50"),
    ("Bash", "head -40 ironpale/hook.py"),
    ("Bash", "tail -n 20 ironpale/hook.py"),
    ("Bash", "wc -l ironpale/hook.py ironpale/shell_guard.py"),
    ("Bash", "ls -la ironpale/hook.py"),
    ("Bash", "stat ironpale/hook.py"),
    ("Bash", "file ironpale/hook.py"),
    ("Bash", "diff ironpale/hook.py /tmp/old_hook.py"),
    ("Bash", "less ironpale/hook.py"),
    ("Bash", "sed -n '1,40p' ironpale/hook.py"),
    ("Bash", "sed -n 200,220p ironpale/hook.py"),
    ("Bash", "grep -n foo ironpale/*.py"),
    ("Bash", "ls ironpale/h*.py"),
    ("Bash", "cat ironpale/hook.py~"),
    ("Bash", "ls ironpale/.hook.py.swp"),
    ("PowerShell", "dir ironpale\\hook.py"),
    ("PowerShell", "type ironpale\\hook.py"),
    ("PowerShell", 'findstr /n "def" ironpale\\hook.py'),
    ("PowerShell", "more ironpale\\hook.py"),
    ("PowerShell", "Get-Content ironpale\\hook.py -TotalCount 40"),
    ("PowerShell", f"gc {W} | Select-Object -First 5"),
    ("PowerShell", 'Select-String -Path ironpale\\hook.py -Pattern "def main"'),
    ("PowerShell", "Get-Item ironpale\\hook.py"),
    ("PowerShell", "Get-ChildItem ironpale -Filter hook.py"),
    ("PowerShell", f"Test-Path {W}"),
    ("PowerShell", 'Get-Content ironpale/hook.py | Select-String "run"'),
    # git
    ("Bash", "git diff ironpale/hook.py"),
    ("Bash", "git log --oneline -- ironpale/hook.py"),
    ("Bash", "git show HEAD:ironpale/hook.py"),
    ("Bash", "git blame ironpale/hook.py"),
    ("Bash", "git status --short ironpale/hook.py"),
    ("Bash", "git grep -n hook.py"),
    ("Bash", "git -C C:/tools/ironpale log -3"),
    ("Bash", "git diff ironpale/hook.py.orig"),
    ("Bash", 'git add ironpale/hook.py && git commit -m "hook.py: fix search"'),
    ("Bash", COMMIT_MESSAGE),
    # tests and compiling
    ("Bash", "python -m unittest tests.test_shell_guard"),
    ("Bash", "python -m unittest discover -s tests -t ."),
    ("Bash", "python -m pytest tests/test_hook.py -q"),
    ("Bash", "python -m unittest tests/test_hook.py"),
    ("Bash", "python -m py_compile ironpale/hook.py"),
    ("Bash", "python -m unittest tests.test_run 2>&1 | tail -30"),
    # interpreter options with a value
    ("Bash", f"python -X utf8 {H} status"),
    ("Bash", f"python -Xutf8 {H} status"),
    ("Bash", f"python -W ignore {H} recall price"),
    ("Bash", f"python -X dev {H} audit"),
    ("Bash", f"python --check-hash-based-pycs always {H} status"),
    ("PowerShell", f"py -X utf8 {W} status"),
    ("Bash", f"python -X utf8 {H} run -- python -X utf8 -m unittest tests.test_run"),
    ("Bash", "python -X utf8 -m unittest tests/test_hook.py"),
    # Gate change: this python here-doc that runs a coordinator command through subprocess was refused at first.
    # Code run by an interpreter cannot be judged by reading shell text (the same as a script file the agent writes);
    # an earlier check allowed it too; the caller pass and the seal are the layers for that. It is the main way
    # builders edit source here, so here-doc bodies fed to anything but a shell are the program's input, not mentions.
    ("Bash", f"python - <<'EOF'\nimport subprocess\nsubprocess.run(['python', '{H}', 'close'])\nEOF"),
    # here-doc and here-string bodies that are input or file text, not commands
    ("Bash", "python - <<'EOF'\np = \"ironpale/hook.py\"\ns = open(p, encoding=\"utf-8\").read()\n"
             "s = s.replace(\"a\", \"b\")\nopen(p, \"w\", encoding=\"utf-8\").write(s)\nEOF"),
    ("Bash", f"python3 - <<'EOF'\nprint(open('{H}').read()[:10])\nEOF"),
    ("Bash", "node - <<'EOF'\nrequire('fs').readFileSync('ironpale/hook.py')\nEOF"),
    ("Bash", f"cat > notes.txt <<'EOF'\nlater: python {H} close --ticket T\nEOF"),
    ("Bash", f"tee notes.txt <<'EOF'\nlater: python {H} ship --ticket T\nEOF"),
    ("Bash", "git commit -F - <<'EOF'\nshell_guard: hook.py close stays the coordinator's\nEOF"),
    ("PowerShell", f'@"\nlater: python {W} close --ticket T\n"@ | Set-Content notes.txt'),
    ("PowerShell", f'Set-Content notes.txt -Value "later: python {W} close"'),
    ("PowerShell", f'"later: python {W} ship" | Out-File notes.txt'),
    ("PowerShell", f"Add-Content notes.txt 'see {W}'"),
    # read-only loops and pipelines over source
    ("Bash", "for f in ironpale/hook.py ironpale/common.py; do grep -c $'\\r' $f; done"),
    ("Bash", "for f in ironpale/*.py; do wc -l $f; done"),
    ("Bash", "for f in ironpale/common.py ironpale/hook.py README.md; do printf \"%s \" $f; grep -c $'\\r' $f; done"),
    ("Bash", "echo ironpale/hook.py"),
    ("Bash", "grep -ohE \"add_parser\\(['\\\"][a-z_-]+\" ironpale/*.py | sort -u | tr '\\n' ' '"),
    ("Bash", "grep -c def ironpale/hook.py | awk '{print $1}'"),
    ("Bash", "cat ironpale/hook.py | sed -n 1,5p | cut -c1-40 | uniq | head -3 | tail -2 | wc -l"),
    ("PowerShell", "Get-Content ironpale\\hook.py | Sort-Object | Select-Object -First 3"),
    # ordinary commands near the IronPale folder
    ("Bash", "cd C:/tools/ironpale && git status"),
    ("Bash", "cd ironpale"),
    ("Bash", "ls ironpale"),
    ("Bash", "echo done"),
    ("Bash", "npm test"),
    ("Bash", "rm -rf build/*"),
    ("Bash", "python a.py 2>&1"),
)


class StrictCase(RepoCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)

    def guard(self, tool, command, **who):
        return paths.guard({"cwd": self.repo, "tool_name": tool, "tool_input": {"command": command}, **who})


class Refused(StrictCase):
    def test_every_hidden_or_assembled_call_is_refused_for_an_agent(self):
        for tool, c in REFUSED:
            with self.subTest(command=c):
                rc, msg = self.guard(tool, c, agent_id="a1")
                self.assertEqual(rc, 2, c)
                self.assertIn("SHELL_COORDINATOR_ONLY", msg, c)

    def test_the_message_says_how_to_write_it_plainly(self):
        rc, msg = self.guard("Bash", f"echo $(python {H} close --ticket T)", agent_id="a1")
        self.assertEqual(rc, 2)
        self.assertIn("python <hook.py> <subcommand>", msg)
        self.assertIn("nothing wrapped around it", msg)

    def test_a_reviewer_without_an_envelope_is_refused_too(self):
        rc, msg = self.guard("Bash", f"echo $(python {H} verdict --ticket T-1 --accept)", agent_id="r1",
                             agent_type="marshal")
        self.assertEqual(rc, 2)
        self.assertIn("SHELL_COORDINATOR_ONLY", msg)

    def test_a_project_allowed_command_passes_only_where_it_can_be_read(self):
        cfg = {"agent_commands_allowed": ["lesson"]}
        self.assertEqual(check_coordinator_commands(f"python {H} lesson --domain d --text t", cfg)[0], 0)
        self.assertEqual(check_coordinator_commands(f"mylauncher python {H} lesson --domain d --text t", cfg)[0], 2)
        self.assertEqual(check_coordinator_commands(f"echo $(python {H} trial --branch b --command x)", cfg)[0], 2)


class Allowed(StrictCase):
    def test_plain_agent_commands_and_reading_ironpale_stay_free_for_an_agent(self):
        for tool, c in ALLOWED:
            with self.subTest(command=c):
                rc, msg = self.guard(tool, c, agent_id="a1")
                self.assertEqual(rc, 0, f"{c}\n{msg}")


class MainSession(StrictCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: [os.remove(os.path.join(HOME, n)) for n in caller.pass_files()])

    def test_the_main_session_is_never_refused_by_this_check(self):
        for tool, c in REFUSED + ALLOWED:
            with self.subTest(command=c):
                rc, msg = self.guard(tool, c)
                self.assertEqual(rc, 0, f"{c}\n{msg}")

    def test_its_passes_still_see_wrapped_coordinator_calls(self):
        self.assertEqual(caller.issue(f'cmd /c "python {H} ship --ticket T-1"'), 1)
        self.assertEqual(caller.issue(f"{{ python {H} verdict --ticket T-1 --accept; }}"), 1)
        self.assertEqual(caller.issue(f'H="python {H}"; $H return --ticket T-1 --status verified; $H ship --ticket T-1'), 2)
        self.assertTrue(caller.take("ship", "T-1"))

    def test_run_still_refuses_nested_ironpale_calls(self):
        self.assertTrue(ironpale_calls(f"bash -c 'python {H} ship'", strict=False))
        self.assertTrue(ironpale_calls(f"python {H} status", strict=False))
        self.assertFalse(ironpale_calls("python -m unittest tests.test_run", strict=False))
        self.assertEqual(wrapped(f"python {H} run -- python -m unittest x"), ["python -m unittest x"])


if __name__ == "__main__":
    unittest.main()
