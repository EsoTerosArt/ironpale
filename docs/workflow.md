# The ticket workflow

Every command a ticket passes through, in order. For the same story told slowly, see [How it works](how-it-works.md). In the examples `hook.py` is short for `python path/to/ironpale/ironpale/hook.py`.

1. **Hand off.** The coordinator creates a worktree for the agent and writes the envelope:
   ```
   hook.py handoff --ticket PAY-12 --worktree ../wt/pay-12 --domain payments \
       --objective "reject unsigned refunds" --accept "0-1 signatures are rejected" --accept "boundary is tested"
   ```
   The envelope (`.ironpale_envelope.json`) holds the ticket id, the objective, the acceptance items, the base commit,
   the domain and the file set (the domain's paths unless `--touches` narrows them). A tool writes it; an agent never does.
2. **Build.** The agent works in its worktree. If it loops on a failing test, its edits lock and it must record a new
   hypothesis: `hook.py hypothesis "<what breaks, why, what would prove it wrong>"`. After two hypotheses the lock is
   permanent and the agent returns `blocked: spin`.
3. **Return.** When the agent stops, the return check runs. A violation sends the agent back to fix it, at most twice;
   after that the return is logged as unresolved and the coordinator is told not to merge it.
4. **Trial.** Before merging, run the ticket's check on a throwaway merge:
   ```
   hook.py trial --ticket PAY-12 --branch pay-12 --command "python -m pytest tests/pay"
   ```
   Exit 0 green, 1 conflict, 3 red (new failures), 4 unmeasured. "Unmeasured" is never treated as green.
   New failures are re-run once: the merge is redone on a clean tree and the command runs again. Only failures that
   repeat count against the branch; the ones that do not are flaky and are named in the trial event (`flaky`). If none
   repeat, the result is unmeasured, never green. A re-run that cannot be made or read is unmeasured too.
   **Baseline reuse.** When the merged run fails, the command also runs on the target, and that baseline is logged as
   a sealed `trial_baseline` event (target commit, sha256 of the exact command, exit code, failing test ids). A later
   trial of the same commit with the same command reads it from the trusted event log and prints
   `baseline reused from <time>` instead of running the command on the target again. It is not reused for another
   commit or command, from a line the seal does not vouch for, when that baseline timed out or could not be read, or
   with `--fresh-baseline`. A recorded failure never excuses a failure now: if a test failing after the merge is on
   the recorded list, the baseline runs again. The merged runs are never skipped.
5. **Record.** `hook.py return --ticket PAY-12 --status verified|finding|blocked|unmeasured`. `hook.py recover` lists
   tickets that were handed off and never came back.
6. **Close (when needed).** `hook.py close --ticket PAY-12 --reason abandoned|superseded|split|duplicate|done
   [--note ...] [--remove]` ends a ticket explicitly. Closing twice writes nothing; `--remove` never forces away
   uncommitted work.
7. **Ship and judge.** `hook.py ship --ticket PAY-12`, then the human's `hook.py verdict --ticket PAY-12 --accept` or
   `--reject --note "<why>"`. A rejection should become a lesson.

## Writing a ticket that can be finished

The guards hold an agent to its ticket, so a vague ticket gives them little to hold on to.

| Part | Vague | Something you can check |
|---|---|---|
| `--objective` | "improve the cart" | "an empty price no longer breaks the total" |
| `--accept` | "works well" | "`total([1, None, 2])` is 3" |
| `--accept` | "faster" | "the report opens in under one second on the test data" |
| `--touches` | the whole `src` folder | the two files the change needs |

Say what must be true at the end, not each step on the way: the steps are the agent's job. If you cannot think of a
check, the task is probably not ready to hand off, or it is small enough to do yourself.

## The report

Reports start with the result in one line, contain three sections, **Decisions**, **Files**, **Note for next turn**,
name every changed file, and answer every acceptance item. An optional **Splinters** section
lists what in the project got in the way, `path: problem -> smallest fix`; it is recorded, and `status` shows files
that several tickets name.

---
[Back to the README](../README.md)
