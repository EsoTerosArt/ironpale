# Architecture

For people who want to read or change the code. It is plain Python, standard library only, with no background process:
each hook is a program that starts, decides and exits.

## The path of one call

```mermaid
sequenceDiagram
    participant T as Coding tool
    participant H as hook.py
    participant A as tools.py
    participant G as guard
    participant L as event log
    T->>H: JSON on stdin, before the call
    H->>A: translate this tool's fields
    A-->>H: one neutral event (or several)
    H->>G: may this happen?
    G-->>H: (0, "") or (2, reason)
    H->>L: if denied: which guard, which code
    H-->>T: the answer, in this tool's form
```

A guard is a function that takes an event and returns an exit code and a message. `0` lets the call through. `2` refuses
it, or for the hooks that run afterwards, sends the agent back.

## Five decisions that shape the code

![Unreadable input, broken config or a crashing guard all lead to a denied call; the event log is chained](img/fail-closed.webp)

**1. A guard that cannot run says no.** `path-guard`, `spin-lock` and `resume-gate` run before a call. If one of them
crashes, `run_hook` in `hook.py` denies the call. The others run after the fact; there a crash is reported and does not
block, because blocking would trap the agent in a loop.

**2. Who is asking comes from the runtime, not from the agent.** `is_agent` in `common.py` looks at the `agent_id` the
tool sends, and at whether the call comes from a worktree with an envelope. Nothing the agent writes can change the
answer. The coordinator's commands go a step further: the main session's own path guard issues a pass for them that works
once (`caller.py`).

**3. The guards do not know which tool is running.** Each coding tool names things its own way. An entry in `tools.py`
turns that tool's input into one neutral event and turns the answer back.

**4. State lives with the thing it describes.** The envelope is in the worktree. Spin counters are in that worktree's own
git folder, so a new worktree starts clean. The event log is in the shared git folder, so every worktree sees the same
one. Keys and the seal are in `~/.ironpale`, outside every repository.

**5. The log is evidence, so it is sealed.** Each line carries an HMAC of the line before it and of its own text.
Anything that decides something reads the log through `common.events`, which skips lines without a valid seal. This makes
tampering visible. It does not make it impossible: agents run as the same user, and that user can read the key. See the
[threat model](../THREAT_MODEL.md).

## Where things are

| File in `ironpale/` | What is in it |
|---|---|
| `hook.py` | The entry point: every hook and every command |
| `common.py` | Defaults, configuration, git helpers, envelope, who is bound by what |
| `tools.py` | One entry per coding tool |
| **Guards** | |
| `paths.py`, `shell_guard.py` | Path guard: files, and shell commands |
| `spin.py` | Loop detection and the edit lock |
| `return_check.py`, `receipts.py` | The report against the disk; whether cited files exist |
| `turn_limit.py`, `ledger.py` | Agents that never reported; requests nobody answered |
| **The ticket** | |
| `handoff.py` | Handoff, return, ship, verdict, close, recover |
| `trial.py` | The throwaway merge |
| `caller.py` | One-time passes for the coordinator's commands |
| `seal.py`, `resume.py` | The sealed log; "where were we" |
| **Specialists and memory** | |
| `domains.py` | One agent per area, generated from a table |
| `learn.py`, `memory.py` | Adding lessons and finding them |
| **Setting up** | |
| `project.py`, `presets.py`, `install.py` | `init`, `status`, presets, writing the hooks |
| **Context** | |
| `run.py`, `search.py`, `tokens.py` | Short test output, searching full logs, token counts |
| **Optional Judge** | |
| `judge.py`, `judge_setup.py`, `calibrate.py`, `calibration_cases.py` | Asking a model for a second opinion |
| `vault.py` | Where keys live and how leaks are caught |

Good places to start reading: `spin.py`, because `update()` is one function without side effects that contains the whole
idea, and then `paths.py`.

## How to add a rule to a guard

1. Write the test for the call that must be stopped.
2. Write the test for its **closest neighbour that must pass**. For `*.key` that is `e.key` in JavaScript. We skipped
   this step more than once, and it caused most of our wrong stops.
3. Write the rule.
4. In the message, say what was refused and what to do instead.
5. If the rule closes something listed in [THREAT_MODEL.md](../THREAT_MODEL.md), update that file.

## How to add a coding tool

Add an entry to `TOOLS` in `tools.py`. Its docstring lists the fields. You need to know:

- what the tool sends to a hook before a call, and what it calls its actions;
- how the tool wants to hear "no". Some read exit code 2, others want JSON on stdout;
- where its hook settings live;
- what it does when a hook crashes or takes too long. If it lets the call through, write that in
  [Other tools](other-tools.md).

If the tool sends something the entry cannot understand, raise `ValueError`. The call is then denied, which is better
than guessing. Install only the guards that can work: the return check, for example, needs a transcript it can read.

## The tests

`python tests/fast.py` runs everything in parallel. The tests build real git repositories in temporary folders and run
the real hooks against them, because most of what goes wrong here is about paths, worktrees and quoting. They do not use
the network, and they never touch `~/.ironpale`.

---
[The guards](guards.md) · [Contributing](../CONTRIBUTING.md) · [Back to the README](../README.md)
