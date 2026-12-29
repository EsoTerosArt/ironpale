# Evidence, long output and lost sessions

How a report is held to what is on disk, and how IronPale keeps long output out of an agent's context. In the examples `hook.py` is short for `python path/to/ironpale/ironpale/hook.py`.

## Goal, evidence, cost

- **Goal.** A ticket carries acceptance items (`--accept`, shown to the agent as A1, A2 ...): at least `min_accept`
  (1) of them, or it is not handed off (`--force` passes, and is logged). The return is rejected until every item has
  an explicit answer: done, not done or unmeasured.
- **Receipts.** A file the report cites must exist. It is looked up in the repository, in `linked_roots`, and in the
  folders the ticket's domain owns (and the folders above them), so an agent working for a project that owns
  `shop/web/*` through `linked_roots` may cite `public/index.html` the way its own repository names it.
- **Done means it reached a user.** `return` -> `ship` -> `verdict`. Verified work that has not shipped counts as
  unshipped, and past `max_unshipped` no new ticket is handed off.
- **Independent review.** Whoever built a change cannot approve it. The reviewer agent (`marshal`) builds nothing and
  re-measures; its verdict is read from its own report by the return hook, so a review cannot be recorded by anyone
  else. `return --status verified` is refused without the reviewer's `verified`. If the Judge is
  set up, it scores each review too, and the score is logged.
- **Evidence.** `return --status verified` is refused without a green merge trial for that ticket. A report that cites
  a file or line that does not exist is rejected, and so is a changed file the report does not name.
- **Cost.** `hook.py tokens` shows tokens and cache share per agent type from Claude Code's own transcripts.
  `hook.py tokens --by-tool` shows what each tool put into sub-agents' context and how much of it was a re-read of
  a file the same run had already read.
  `domains --check` warns when a knowledge file outgrows its budget.
- **Output.** `hook.py run [--tail N] -- <command>` runs a command and keeps its whole output in a log under the state
  dir (the newest 20 are kept). Output up to twice the tail and 40,000 characters is printed whole. Longer output is
  printed as a header `[RUN] exit <rc> · <n> lines · full output: <log>`, the failing-test and error lines before the
  tail (at most 60, each once, in order) and the last `run_tail_lines` (40) lines, which hold the runner's summary, so
  the spin breaker still counts failures and greens. Every shown line is cut at 2,000 characters and the whole at
  40,000; the end of the tail and the failing lines are kept first. The tail is 1 to 400 lines: `--tail` below 1 is
  refused, a config value outside the range is clamped and `validate` warns (`CONFIG-W-RANGE`). The exit code is the
  command's; on a timeout (`--timeout`, 1800 s) the command and everything it started are stopped and the exit code is
  124. Agents may run it; it is not a coordinator command.
- **Search.** `hook.py search QUERY [--last N] [--log NAME] [--limit K]` finds QUERY, as literal text with case
  ignored, in the newest N (20) run logs or in one named log, and prints each hit as `run:<log>:<line>  <text>` (text
  cut at 300 characters; at most K hits, 20 by default, and about 8,000 characters in all, saying when hits were cut),
  newest run first. Exit 0 with hits, 1 with none, 2 on a usage error. Every `run` seals the log's name, its sha256 as
  written and its line count into its `run` event; a log is searched only when a sealed event names it and its sha256
  still matches, otherwise it is named as `[SEARCH_SKIPPED] <log>: <reason>` and not read. A report cites a line as
  `run:<log>:<line>`; receipts resolve it against the state dir and reject it when the log is missing, the line is out
  of range, the name has a folder part or `..`, no sealed event names the log, or the log changed since the run; at a
  return it must also appear as `run:<log>` in the agent's own tool results (search output), or it was cited but never
  opened. There is no index: the logs are read and hashed for that check anyway, so the verified lines are scanned and a
  search writes nothing an agent could edit to hide a line. A run's command is sealed with it and shown with its hits,
  since `run` will log the output of any command, a `cat` of a made-up file included. Lines are numbered by newlines,
  as an editor numbers them. "Opened" is as weak here as for files: naming `run:<log>` in a command counts. Agents may
  run it.
- **Wrapping hides nothing.** What `run` would start (the words after `run [options] --`, or the one quoted word) is
  checked by the link guard and the coordinator-only check as a command of its own, also when `run` is nested. `run`
  itself refuses a command that calls IronPale (`RUN_NESTED`, exit 2). Limit: like the rest of the shell guard this
  reads command text; a script file the wrapped command runs is not read.

## Context: large files and lost sessions

- **Read limit** (`agent_read_limit_kb`, 0 = off; off unless you set it). When set, a sub-agent's Read of a whole file
  larger than that many KB is refused by the path guard (`PATH_READ_LIMIT`, exit 2). The message gives the file's size
  and the ways in: Read with `offset` and `limit`, Grep for the lines needed, or, for a run log, `hook.py search`. Never
  refused: the main session, a Read that already has `offset` or `limit`, a file at or under the limit, a file that does
  not exist, images, PDFs and notebooks (Read handles those itself), and the ticket's envelope. Every earlier path rule
  still comes first. Limit: a shell command (`cat`, `type`) can still print a whole file.
- **Resume** (`hook.py resume [--repo DIR]`, read-only, agents may run it). Prints at most 2,000 characters on where the
  work stands: open tickets (handed off, not shipped or closed) with state, attempt, worktree and the current attempt's
  last trial and review; the last returns with status, reason and note; the newest lessons. It is a summary of
  IronPale's sealed events for this project, not of the conversation: what was said or decided in the session and
  never recorded is not in it. Only events the seal vouches for are read, so a line appended around IronPale does not
  appear; when the log is not intact the block says so and points to `hook.py audit`. Every value is kept on one line
  (line breaks and control characters escaped) and cut short. A lesson's text comes from its knowledge file; the
  lesson itself must be in the sealed log.
- **Resume note** (SessionStart hook `resume-note`). Claude Code adds what a SessionStart hook prints to the context.
  After a compaction or a resumed session (`source` `compact` or `resume`) the hook prints the resume block; on a fresh
  start, after `/clear`, on input it cannot read or outside a repository it prints nothing. It always exits 0. It is
  not a guard and is not installed by default: `hook.py install --resume-note` adds it (a later plain `install` keeps
  it; `--only resume-note` installs it alone). `check` does not ask for it, so an install made before it existed is
  not reported broken.

---
[Back to the README](../README.md)
