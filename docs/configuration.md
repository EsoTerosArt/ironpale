# Configuration

Everything here is optional: the defaults work. In the examples `hook.py` is short for `python path/to/ironpale/ironpale/hook.py`.

Optional `ironpale.json` in the repository root. Defaults are in `ironpale/common.py`.

```json
{
  "test_globs": ["tests/*", "*/tests/*", "test_*.py", "*.test.*"],
  "test_command_regex": "pytest|npm test",
  "report_sections": ["Decisions", "Files", "Note for next turn"],
  "return_rejections": 2,
  "max_open_handoffs": 2,
  "hypotheses_per_worktree": 2,
  "spin": {"same_failure_changed_code": 2, "no_progress": 3, "same_code_reruns": 4},
  "ledger_min_requests": 2,
  "target": "main",
  "guards": ["path-guard", "spin-post", "spin-lock", "return-check", "turn-limit", "resume-gate", "ledger"],
  "secret_paths": [".env", "*.pem", "*.key"],
  "human_only_paths": ["deploy/*", ".github/workflows/*"],
  "extra_failing_regex": ["^CASE (\\S+): BROKEN"],
  "extra_tamper_regex": ["TOLERANCE\\s*="],
  "judge": {"forbidden_regex": ["customer-\\d+"]}
}
```

- **A config that cannot be read is not the project's config.** If `ironpale.json` (or `~/.ironpale/config.json`)
  exists but is not a JSON object, its settings are not in force: sub-agents are denied, no ticket is handed off (not
  even with `--force`), and the coordinator is told once at Stop. The main session keeps working so it can fix the
  file. `hook.py validate [--json]` lists every problem in one pass, including unknown keys (a misspelt
  `human_only_paths` protects nothing). Keys starting with `x-` or `_` are notes and are never reported.
- `handoff`, `return`, `ship`, `verdict` and `recover` hold a lock on the shared state, so two sessions cannot both
  pass a limit check before either has recorded its ticket (exit 4 when the lock stays busy).
- `guards`: remove a name to switch that guard off in this repository, without reinstalling hooks.
- `secret_paths`: agents may neither read nor write. `human_only_paths`: agents may read, not write. Both hold whatever
  the envelope says, and the return check re-checks the diff.
- `locked_paths`: files a ticket's agent must leave as they are. At handoff the files matching `locked_paths` and
  `human_only_paths` are recorded by git blob id in the envelope (tracked ones as they are in the base commit). A return
  that changes, deletes or adds such a file is rejected (`RETURN_LOCKED`); so is a link put under those globs. The map is
  also kept in the sealed handoff event, and the next handoff into the same worktree, for any ticket, compares with it:
  a locked file that changed, appeared or went missing since is refused (`HANDOFF_LOCKED_DIRTY`; `HANDOFF_LOCKED_UNKNOWN`
  when an older handoff left nothing to compare with) unless `--force "<reason>"`, which is logged. Two consequences: an
  uncommitted edit to a tracked file here (the config, `.claude/settings.json`, agent files) refuses a handoff until it
  is committed; a human's own change to an ignored locked file needs `--force`.
- `agent_output_via_run` (off): when on, a bound agent's test command is denied (`SHELL_USE_RUN`) unless it runs
  through `hook.py run -- <command>`; the message gives the exact command (the whole command as one quoted word when it
  has several parts or starts with `X=1`). Only the program in command position is matched against
  `test_command_regex` (`pytest`, `python -m unittest`, `npx jest`, `npm run test`, `go test` ...), so `grep pytest`
  or `pip install pytest` pass. Limit: a runner hidden behind an option with a value (`python -X utf8 -m pytest`) or a
  script is not recognised. `agent_commands_denied` still applies to the command inside `run`. `run_tail_lines` (40):
  how many of the last lines `run` shows (1 to 400).
- `extra_failing_regex`: how your own test runner prints a failing test (one capture group, the test id).
- `extra_tamper_regex`: project-specific ways to bend a gate, such as loosening a tolerance in a test file.
- `agent_commands_denied`: `[[regex, why], ...]`, shell commands a bound agent may not run (network, deploy, history
  rewrites). Empty by default. `handoff --allow-command "<full-match regex>"` lets one ticket run one exact command.
- `agent_commands_allowed`: a sub-agent (reviewers included) may run only these IronPale commands: `validate`,
  `status`, `check`, `audit`, `recall`, `search`, `tokens`, `judge`, `ask`, `receipts`, `hypothesis`, `run`, `resume`,
  and `recover`, `domains`, `vault`
  without their writing flags (`--settle`, `--generate`, `--secure`). Everything else is refused: the coordinator's
  commands (`handoff`, `return`, `ship`, `verdict`, `close`, `lesson`, `trial` ...), the guards run by hand (fed made-up
  input, `return-check` would record a review nobody gave), and any call the check cannot read: a quoted or variable
  subcommand, the CLI path kept in a variable, IronPale run as `python -c` code. Name a command here to let agents run
  it anyway. The check does not list the ways to hide a call. It finds every mention of the CLI in the command text
  (a word ending in `hook.py`, `ironpale.hook`, `-m ironpale`, the `ironpale` program; also after variables are
  written out, `-EncodedCommand` is decoded, and quotes, escapes, `+` joins and globs such as `hoo*.py` are put
  together) and refuses any mention it cannot account for. A mention is accounted for when it is an agent command
  written plainly (`python <hook.py> <subcommand> ...`, alone, chained with `&&` `;` `|`, or behind `cmd /c`,
  `bash -c`, `powershell -Command`, `env` ...), or a harmless reference: an argument of a program that only reads or
  names files (grep, rg, findstr, cat, type, head, tail, ls, dir, diff, `sed -n`, git diff/log/show/blame/status/grep/
  add/commit, Get-Content, Select-String, Get-ChildItem, Test-Path, `python -m unittest`/`pytest`/`py_compile`), with no
  `$(...)` or redirection into a file in that command and its output piped only into other readers. So `$(...)`,
  backticks, eval, loop bodies, a pipe or here-doc into a shell, `find -exec`, `sudo -u`, `wsl`, `start "title"`, iex
  and launchers the check does not know are refused, with one message that says how to write the call plainly. The
  text is read both as Git Bash and as PowerShell would read it; both must account for every mention. The main
  session is not checked. A here-doc or here-string fed to a program that is not a shell (`python -`, `cat > file`,
  `git commit -F -`, Set-Content ...) is that program's input and is not read; fed to a shell it is. Limit: this
  reads command text, it is not a sandbox. An agent that writes a script file and runs it, or calls IronPale code
  from its own Python file or from a here-doc fed to an interpreter, is not stopped by reading text; nor is a path
  read from a file, a listing or another program's output. Nothing yet tells an event written that way from the coordinator's
  own.
- `min_accept` (1): the fewest acceptance items a handoff takes. 0 switches the rule off.
- **Sealed log and passes** (no setting). The first event creates `~/.ironpale/seal.key`, a key file the guards keep
  tools away from. Every event is sealed with it, and `status` shows whether the chain holds (`hook.py audit` lists
  every break). Under Claude Code, in a repository whose path guard is on, the coordinator's commands (`handoff`,
  `return`, `ship`, `verdict`, `close`, `lesson`, `trial`, `init`, `install`, `uninstall`, `calibrate`, and `domains
  --generate`, `recover --settle`, `vault --secure`) run only with a pass the main session's own path guard issued for
  that command and ticket (good once, for 15 minutes). So a script an agent writes finds no pass and is refused (exit
  5, `[CALLER_UNPROVEN]`). Written plainly or through a variable set in the same command (`H="python .../hook.py"; $H
  return ...`), the main session's commands get their pass. From a terminal, nothing changes. Limits: a process
  started outside Claude Code's process tree with its environment cleared looks like a terminal, and a process that
  reads the seal key could forge a seal or a pass. Both take deliberate cheating, and both close only when agents run
  as their own OS user.
- `lost_after_hours` (12): `recover` marks an open ticket LOST when its worktree is gone or nothing in it changed for
  this long; `recover --settle` records it as `blocked` with reason `lost`, which frees its handoff slot.
- `denied_agent_types`: sub-agent types nobody starts in this repository (`""` is the default type).
- `link_guard` (on): in every session, no link (junction/symlink) is created, no folder holding one is deleted
  recursively, and no worktree with uncommitted changes is force-removed. Delete tools follow links and empty the target.
- `agent_write_outside`: `"temp"` (default) lets a bound agent write outside the repository only under the temp folder.
- `judge_label`: the label of the Judge line appended to a report.

---
[Back to the README](../README.md)
