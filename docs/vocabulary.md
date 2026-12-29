# Vocabulary

The words IronPale uses in its messages, events and reports, and what each one means.

| Word | Meaning |
|---|---|
| **fence** | What an agent may change: the file set (`touches`) of its ticket. |
| **envelope** | `.ironpale_envelope.json`: the ticket, its objective, acceptance items, base commit, fence and attempt. Written by `handoff` only. |
| **guard** | A hook that checks or locks, without spending tokens: path guard, spin lock, return check, turn-limit scan, resume gate, request ledger. |
| **coordinator** | The main session. It splits, hands off, records and ships; it does not write product code. |
| **domain** | A specialist area: its paths, its role, its knowledge file. Every file has at most one domain. |
| **marshal** | The independent reviewer. Builds nothing; re-measures; its verdict is read from its own report. |
| **Judge** | A typed second opinion on a claim, with calibrated bands. A signal, never a verdict. |
| **trial** | The ticket's check run on a throwaway merge and on the target, so only new failures count. |
| **flaky** | A new failure in a trial that does not repeat when the merge is run again. It makes the trial unmeasured, never green. |
| **locked files** | The files matching `locked_paths` and `human_only_paths`, recorded by git blob id in the envelope at handoff. A return may not change, delete or add one. |
| **run** | `hook.py run -- <command>`: the command's whole output goes to a log; the screen gets the failing lines and the end. |
| **lesson** | One line a human adds to a domain's knowledge file; never edited, only superseded. |
| **anchored guards** | A domain's `requires_guards`: the guards it cannot be handed off without. |
| **floor** | The guards a purpose keeps on whatever `guards` says (money: all of them). |
| **attempt** | The number of a ticket's handoff. Only the latest attempt's return counts. |
| **lost** | An open ticket nobody works on any more (worktree gone or idle past `lost_after_hours`). |
| **close** | The explicit end of a ticket before or instead of a verdict. A closed ticket takes no new handoff. |
| **splinter** | A small defect in the project that got in an agent's way (a stale doc, a misleading name, a command that lies). Reported under `Splinters`; `status` shows files that several tickets name. |
| **origin** | Who wrote an event: `cli` or `hook:<name>`, taken from how the process started, never from what an agent writes. |
| **seal** | The HMAC every event carries, chained to the one before and keyed by the machine's seal key. `hook.py audit` replays the chain; a changed, removed, inserted or unsealed line breaks it. |
| **pass** | A single-use, sealed permission the main session's path guard issues when it sees a coordinator command. Under Claude Code the command runs only with one; a sub-agent's calls never get one. |
| **caller** | Who ran a coordinator command: `human` (a terminal), `coordinator` (with a pass) or `unproven` (no path guard in that repository to issue one). |
| **reason** | Why something ended or failed, as a code (`turn_limit`, `spin`, `rejection_cap`, `lost`, `guard_error`, `config_unreadable`, `green`, `conflict`, `new_failures`, `unmeasured`, `needs_input` ...). Readers treat an unknown code as opaque. |

---
[Back to the README](../README.md)
