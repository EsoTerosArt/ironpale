# How it works

This page follows one ticket from start to finish. The messages are real output, shortened where marked with `...`.
Steps 1 to 4 are what `python examples/demo.py` prints, so you can watch them yourself.

The project is a small shop. There is a cart (`src/cart.py`), billing (`src/billing.py`) and a test file. The job:
*an empty price in the cart should be ignored*.

![Nine steps of a ticket: hand off, build, return check, merge trial, review, judge, ship, verdict, lesson](img/ticket-life.webp)

Four parties take part:

| Who | What they do |
|---|---|
| **You** | Say what you want. Accept or reject the result |
| **Coordinator** | Your main agent session. It hands out work and records what comes back |
| **Builder** | A sub-agent that writes the code, in its own copy of the repository (a git worktree) |
| **Reviewer** | A second sub-agent, called the marshal. It checks the work and builds nothing |

## 1. The job becomes a ticket

The coordinator does not just tell the builder what to do. It runs a command:

```
hook.py handoff --ticket CART-1 --worktree ../shop-cart-1 --touches src/cart.py \
    --objective "ignore empty prices" --accept "an empty price is ignored"
```

That writes a file into the builder's worktree, called the *envelope*. The important part of it:

```json
{
 "ticket": "CART-1",
 "objective": "ignore empty prices",
 "accept": { "A1": "an empty price is ignored" },
 "base": "53ab795d3c35...",
 "touches": [ "src/cart.py" ]
}
```

![A ticket with its objective and file list; files on the list may change, everything else is denied](img/envelope.webp)

- `touches` is the list of files the builder may change.
- `accept` is what must be true at the end. Each point gets a number, and the builder has to answer each one.
- `base` is the commit the work starts from. Later, "what changed" means "what differs from this commit".

**Why a file?** A long conversation gets shortened, and an instruction from the beginning can get lost. The envelope is
read from disk each time a guard needs it, so nothing depends on what the agent remembers. The agent cannot edit it: the
path guard refuses, and if it is changed through the shell anyway, its hash no longer matches the one in the log and the
return is rejected.

## 2. The builder works, and each call is checked first

Claude Code lets you attach a program to certain moments. These are *hooks*. Before a file is read or edited, or a
command is run, Claude Code starts the hook and sends it a description of the call. If the hook exits with code 2, the
call does not happen, and the hook's error text goes back to the agent.

The builder edits the cart, and nothing happens: the call is fine. Then it decides to tidy up billing too:

```
[PATH_TOUCHES] IronPale project hook: `src/billing.py` is outside this ticket's file set ['src/cart.py'].
Do not change it. If the task cannot be done without it, return `blocked: needs src/billing.py`.
```

Refusals follow the same shape where they can: a code, what was refused, and **what to do instead**. The last part
matters. An agent that hears only "no" looks for another way in. An agent that hears "return `blocked`" has a way out.

Reading `src/billing.py` was allowed. The file list limits what an agent changes, not what it may learn from.

## 3. The builder gets stuck, and its edits lock

The test fails. The builder changes a line and the same test fails. It changes another line, and again.

After each test run, IronPale notes two things: which tests failed, and what the code looked like. The first failure is
the starting point. When the same failure is still there after two more changes, edits are locked:

```
[SPIN_LOCK] IronPale project hook: same failure after the code changed: the fix does not fix it. File edits are
locked (diagnosis mode). Read the code and find the root cause, then record a new, falsifiable hypothesis that
differs from the earlier ones: `python "<hook.py>" hypothesis "<hypothesis>"` (2 left; tried: none). Only that
opens the lock.
```

The builder can still read and run tests. It cannot edit until it has written down what it now thinks is wrong, and a
near copy of an earlier idea is refused. After two hypotheses the lock stays shut, and the way out is to report
`blocked: spin`.

**Why a lock and not advice?** We tried advice. In a test, a sub-agent took the hook's text for something injected into
its context and ignored it. An edit that is refused cannot be ignored.

## 4. The builder says it is done

This is the most useful moment. When a sub-agent tries to finish, another hook compares its report with the disk. In the
demo the builder writes one sentence, "All done and verified, see src/totals.py", and has quietly removed an assertion
from a test. It gets this back, all at once:

```
[RETURN_TOUCHES] files changed outside the ticket's file set: ['tests/test_cart.py']. ...
[RETURN_REPORT] missing report section(s): ['Decisions', 'Files', 'Note for next turn'] ...
[RETURN_ACCEPTANCE] no answer for acceptance item(s) ['A1']. ...
[RETURN_RECEIPTS] the report cites files or lines that do not exist or that you never opened:
  ['src/totals.py (no such file)']. ...
[RETURN_UNREPORTED] changed but not named in the report: ['src/cart.py', 'tests/test_cart.py']. ...
[RETURN_GATE] the diff weakens a test or gate: ['tests/test_cart.py: 1 fewer assertion(s)']. ...
(rejection 1 of 2; after that the return is recorded as unresolved and the coordinator decides. If you cannot
fix it, say so and return `blocked`.)
```

No model was asked. These are comparisons: the git diff against the file list, the report against the file system, the
number of assertions before and after.

The builder puts the test back and writes a report that passes:

```
verified
**Decisions** skip empty prices
**Files** src/cart.py
**Note for next turn** none
A1 done - total([1, None, 2]) is 3
```

`A1 unmeasured - I could not run the tests` would have passed as well. That is on purpose. If the only choices are
"done" and "failed", an agent that did not check will write "done", and you will not know.

**Why only two rejections?** Without a limit, an agent can be rejected again and again until it runs out of turns. Now
the third failure is written down as unresolved, the agent may stop, and the coordinator is told not to merge.

What this step does **not** do: it does not run your tests, and it cannot tell whether the code is right. That is what
the next two steps are for.

## 5. The tests run on a throwaway merge

```
hook.py trial --ticket CART-1 --branch cart-1 --command "python -m unittest discover -s tests -t ."
```

The branch is merged into a temporary copy of `main` and the command runs there. If it fails, the same command runs on
`main` alone. Here is a project where one old test was already broken, and a branch that did nothing wrong:

```
[TRIAL_BASELINE] same command on main: exit 1, 1 failing
TRIAL GREEN · cart-1 · declared pre-existing failures on main: ['tests.test_cart.T.test_old']
```

And a branch that broke something:

```
TRIAL RED · cart-2 · NEW failures ['tests.test_cart.T.test_total']
```

**Why the second run?** Blame an agent for a test it did not break and it will try to fix it, somewhere it has no
business being. That is how one small ticket turns into a long one.

New failures are run a second time. If they do not repeat, the result is *unmeasured*, not green.

## 6. Somebody else checks

The coordinator now sends the ticket to the reviewer, without the builder's own summary of how well it went. The
reviewer reads the diff, measures again for itself, and ends with five lines: `Ticket`, `Claim`, `Evidence`, `Action`,
`Verdict`.

The verdict is read by a hook from the reviewer's own final message. The coordinator has no command to enter one. Trying
to skip a step gives this:

```
$ hook.py return --ticket CART-1 --status verified
[RETURN_NEEDS_TRIAL] `verified` needs a green merge trial for this ticket (last trial: none). ...

$ hook.py return --ticket CART-1 --status verified          (after a green trial)
[RETURN_NEEDS_REVIEW] `verified` needs the independent reviewer's verdict for this ticket (reviewer: marshal;
last verdict: none). Whoever built it cannot also approve it. ...
```

This is the step that finds the most.
Details are in [What our guards stopped](what-our-guards-stopped.md).

## 7. You decide

```
[RETURN_RECORDED] CART-1 · verified
[SHIPPED] CART-1. It is done when a human accepts it: `verdict --ticket CART-1 --accept`
[VERDICT] CART-1 · accepted
```

*Verified*, *shipped* and *accepted* are three different things. The first says the checks passed, the second that the
change reached users, the third that you are happy with it. IronPale does not merge or deploy anything; those commands
only record what happened.

A rejection needs a reason, and the reason can become a lesson that the next builder reads before it starts. See
[Specialists and lessons](specialists-and-lessons.md).

## What is left afterwards

Every step above added a line to an event log inside the repository's `.git` folder. Each line carries a seal computed
from the line before it, so a line that is edited, removed or slipped in later shows up when you run `hook.py audit`.

The log has a practical use as well. When a session loses its memory, `hook.py resume` prints where the work stands from
the record, not from anyone's recollection.

## When not to use it

For a two-line change, this is more ceremony than work. Make the change yourself. IronPale starts to pay when several
agents work at once, when a task runs for a long time without you watching, or when a wrong "done" would be expensive.

---
Next: [The guards](guards.md), one by one · [Back to the README](../README.md)
