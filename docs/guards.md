# The guards

One section per guard: the problem it is for, what it checks, what it says, and where it is weak. The code is short, and
each section links to its file.

| Guard | Runs | Applies to | Can it stop a call? |
|---|---|---|---|
| [Path guard](#path-guard) | before a read, edit or command | sub-agents, with a few rules for everyone | yes |
| [Spin breaker](#spin-breaker) | after test runs, before edits | the ticket's agent | yes |
| [Return check](#return-check) | when a sub-agent finishes | sub-agents | sends the agent back |
| [Turn-limit scan](#turn-limit-scan-and-resume-gate) | when the main session stops | main session | sends it back once |
| [Resume gate](#turn-limit-scan-and-resume-gate) | before an agent is resumed | main session | yes |
| [Request ledger](#request-ledger) | when the main session stops | main session | sends it back once |
| [Merge trial](#merge-trial) | when you run it | a branch | a command, not a hook |

Two rules hold for all of them:

- **A guard that breaks says no.** If a guard that runs before a call crashes or cannot read its input, the call is
  denied with `[IRONPALE_CRASH]`. Otherwise an agent could get past a guard by confusing it.
- **You can switch each one off** by removing its name from `guards` in `ironpale.json`.

---

## Path guard

Code: [`paths.py`](../ironpale/paths.py), [`shell_guard.py`](../ironpale/shell_guard.py)

**The problem.** An agent changes files nobody asked it to change, or reads files it should never see.

**What it checks.** It runs before each read, edit and shell command, and asks in turn:

| Question | Code if the answer is bad |
|---|---|
| Is this file in the ticket's list? (writes only) | `PATH_TOUCHES` |
| Is it a secret file, such as `.env` or `*.pem`? | `PATH_SECRET` |
| Is it a file only people change, such as `ironpale.json` or the hook settings? (writes only) | `PATH_HUMAN_ONLY` |
| Is it the ticket's own envelope? (writes only) | `PATH_ENVELOPE` |
| Is it outside the repository and outside the temp folder? (writes only) | `PATH_OUTSIDE` |
| Is it IronPale's key file? | `PATH_KEY_FILE` |
| Does the command create a folder link, or delete a folder that contains one? | `SHELL_LINK`, `SHELL_LINK_DELETE` |
| Does it force-remove a worktree with unsaved work? | `SHELL_DIRTY_WORKTREE` |
| Is it a command your project forbids, or one only the coordinator may run? | `SHELL_DENIED`, `SHELL_COORDINATOR_ONLY` |

The link rules, the unsaved-work rule and the key-file rule also apply to your own session. They are there because
this loses data: when a throwaway worktree contains a link to a real folder, removing the worktree follows the link and
deletes what is in that folder.

**Where it is weak.** For shell commands it reads text. It sees `cat .env`. It does not see an agent write a script that
opens `.env` and then run the script. Writes made that way are found later by the return check, reads are not. So keep
real secrets out of the folder.

It also makes mistakes in the other direction. The rule for `*.key` once refused JavaScript containing `e.key`, and the
rule for `.env` refused `grep` commands that were *excluding* `.env`. Both are fixed, and both are tests now
([`test_false_stops.py`](../tests/test_false_stops.py)). There will be others; please
[report them](../CONTRIBUTING.md).

## Spin breaker

Code: [`spin.py`](../ironpale/spin.py). It is two hooks: `spin-post` counts after a test run, `spin-lock` refuses edits.

**The problem.** The test fails, the agent changes something, the test fails the same way, and this goes on until the
budget is gone.

**What it checks.** After each test run it makes a fingerprint of the failing tests and one of the code. It locks edits
when it sees one of these:

| Pattern | Default |
|---|---|
| The same failure, though the code changed | 2 times after the first failure |
| The number of failing tests does not go down | 3 attempts |
| The code goes back to a state that was already tried | at once |
| The same code is run again without any change | the 4th run |

To unlock, the agent records a new hypothesis. It needs at least 20 characters and has to differ from the earlier ones.
Two are allowed; after that the lock stays on for that worktree.

If somebody saved a lesson for exactly this failure before, the lock message quotes it.

**Where it is weak.** It has to recognise your test output. Python, pytest, Go, Rust, Jest and Vitest are built in;
anything else needs `extra_failing_regex` in the configuration. Output it does not recognise counts as "not measured"
and moves no counter. The defaults are engineering guesses, not measured optimums. We can show that
the lock works in tests, not that you will need it.

## Return check

Code: [`return_check.py`](../ironpale/return_check.py), [`receipts.py`](../ironpale/receipts.py)

**The problem.** The agent says "done, all verified", and it is not.

**What it checks.** The report and the git diff, side by side:

| Question | Code |
|---|---|
| Did files change that are not in the ticket? | `RETURN_TOUCHES` |
| Did files change that only people may change, or that judge the work? | `RETURN_HUMAN_ONLY`, `RETURN_LOCKED` |
| Does the report have its three sections? | `RETURN_REPORT` |
| Is there an answer for every acceptance point? | `RETURN_ACCEPTANCE` |
| Does every file and line it cites exist, and did the agent open it? | `RETURN_RECEIPTS` |
| Is every changed file named? | `RETURN_UNREPORTED` |
| Are there fewer assertions, new skips, an early exit in a test, or `--no-verify`? | `RETURN_GATE` |
| Is one of your stored keys in the changes? | `RETURN_SECRET` |
| Did the code change while the spin lock was on? | `RETURN_SPIN` |
| Is the envelope still the one that was handed out? | `RETURN_ENVELOPE_CHANGED` |

Sometimes a test really should lose an assertion. A line `Gate change: <why>` in the report lets it through, and it is
logged for the reviewer.

After two rejections the agent may stop. The return is recorded as unresolved, and the coordinator is told not to merge.

**Where it is weak.** It checks that every point was *answered*, not that the answer is *true*. "A1 done" with a real
file next to it passes. Bending a test without removing an assertion, say by comparing to the wrong number, passes too.
The reviewer is there for that. It can also be a nuisance: a return can be sent back only because a heading is missing.

## Turn-limit scan and resume gate

Code: [`turn_limit.py`](../ironpale/turn_limit.py)

**The problem.** A sub-agent runs out of turns in the middle of its work. In the Claude Code versions we
tested, the hook for "a sub-agent finished" does not run in that case, so the return check never sees it. In our test
the coordinator kept resuming the agent without knowing what had been done.

**What it checks.** When the main session stops, the scan looks at the transcripts of its sub-agents for ones that ended
without a report, and says so once: `[TURN_LIMIT] These sub-agents stopped at their turn limit WITHOUT a report ...`.
The resume gate then allows one more message to such an agent, to ask for its report. A second one is refused with
`[TURN_LIMIT_RESUME_DENIED]`.

**Where it is weak.** It reads files that belong to Claude Code, and their format may change without notice.

## Request ledger

Code: [`ledger.py`](../ironpale/ledger.py)

**The problem.** You ask for one thing, then send two more messages while the agent is working. It answers two of the
three and does not mention the other.

**What it checks.** It counts your messages in the turn. If there were two or more, the final answer needs a "Request
ledger" heading with one line per request: done, deferred and why, or not done and why.

**Where it is weak.** It counts lines; it does not check that they are true. If you use short messages a lot ("yes",
"go on"), it can feel fussy. Raise `ledger_min_requests` or switch it off.

## Merge trial

Code: [`trial.py`](../ironpale/trial.py)

**The problem.** Tests fail after a change, and nobody knows whether the change broke them or they were broken before.

**What it does.** It merges the branch into a temporary copy, runs your command, and if that fails runs the same command
on the target branch. Only new failures count against the branch.

| Exit code | Meaning |
|---|---|
| 0 | green, perhaps with old failures listed |
| 1 | the merge has a conflict |
| 3 | red: new failures, and they repeated |
| 4 | not measured; never treated as green |

**Where it is weak.** It is as good as the command you give it. With no tests, it has nothing to tell you.

---
[How it works](how-it-works.md) · [Every setting](configuration.md) · [Back to the README](../README.md)
