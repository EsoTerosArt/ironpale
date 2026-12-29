# What was measured, and what is not covered

Measured with Claude Code while building IronPale. For experience from daily use, see [What our guards stopped](what-our-guards-stopped.md).

- `SubagentStop` does **not** fire when a sub-agent hits `maxTurns`. The return check never sees those runs, which is
  why the turn-limit scan exists.
- `PostToolUse` hooks run inside sub-agents and receive `agent_id`, `cwd` and the command output.
- Without a rejection cap, the return check rejected an agent again and again until it ran out of turns. With the cap, the
  same task ended after one rejection: the agent reverted the file and returned cleanly.
- A generated specialist, given only "your ticket is in the envelope", read its knowledge file, applied the lesson in
  it, cited the lesson by file and line in the code it wrote, answered both acceptance items and passed the return
  check on the first try.
- A reviewer agent, given a ticket with a planted bug (a threshold lowered from 3 to 2), ran the tests itself and
  returned `finding`. The hook recorded that verdict and the Judge's score, and `verified` stayed refused.
- Judge calibration (one hosted model, 20 strong and 20 weak known-answer cases; other models will differ): strong cases scored 0.27 to 0.65, weak
  cases 0.05 to 0.21, and all 400 pairs were ordered correctly. Thresholds: weak below 0.211, strong from 0.27. These
  cases are clear-cut and synthetic; a borderline case (a small sample with an untested part) scored 0.27 to 0.28,
  right on the threshold, which is why a named weakness downgrades the band.
- Running the merged code and the baseline in one directory can load stale Python bytecode and make a real break look
  pre-existing. The trial disables bytecode and cleans the copy before the baseline run.

## Limits

- The spin thresholds are engineering guesses. Tune them from `events.jsonl` (`spin`, `spin_hypothesis` events).
- Where there is no shell sandbox (it depends on the coding tool and the system), an agent can write files through the shell while the edit lock is
  on. The return check catches that after the fact.
- The tamper check is a heuristic on the diff. It does not catch code written only to satisfy the tested cases. Use an
  independent reviewer and mutation tests for that.
- The receipt linter checks files and lines, not symbols or package names.
- The request ledger checks that each request has a line, not that the line is true.
- The test suite passes on Windows and on Linux. It has not been run on a Mac yet; what differs there (no `/proc`, temp
  folders behind links, file names without letter case) has tests of its own. The hooks rely on Claude Code's transcript layout, which can change.

---
[Back to the README](../README.md)
