# Specialists and lessons

Optional. You can use every guard with one general builder agent. In the examples `hook.py` is short for `python path/to/ironpale/ironpale/hook.py`.

## Specialists (domains)

One agent that knows everything starts every task with a long context, which costs more and is less reliable. IronPale
uses small specialists instead, one per area of the project, each with its own files and its own knowledge.

Declare them in `ironpale.json`, then generate:

```json
"domains": {
  "payments": {"paths": ["src/pay/*", "tests/pay/*"], "role": "decides whether a refund is due"},
  "web":      {"paths": ["web/*"], "role": "the checkout page", "model": "haiku", "max_turns": 25}
}
```
```
hook.py domains --suggest     # a starting table from your top-level folders
hook.py domains --generate    # write .claude/agents/<name>.md and the knowledge files
hook.py domains --check       # two owners for one file, files nobody owns, knowledge over budget
```

- A domain can be anchored to guards it cannot work without:
  `"requires_guards": [{"guard": "return-check", "reason": "money moves on a return"}]`. While one of them is switched
  off or not installed, the domain is not handed off, not even with `--force`. The handoff writes them into the
  envelope, and they keep running in that worktree for the life of the ticket, even if `guards` drops them later.
  `validate` warns about a requirement with no reason.
- A domain may not take the name of an IronPale role (`builder`, `coordinator`, the reviewer) or of a Claude Code
  built-in agent type (`general-purpose`, `Explore`, `Plan` ...).
- Every file has at most one owner, and only the owner's agent changes it. A handoff whose files belong to two
  domains is refused: split the ticket.
- Agents are generated from the table, never hand-copied. A hand-written agent file (no marker) is never overwritten.
- Each specialist skips the project-wide `CLAUDE.md` and reads its own knowledge file instead (budget: about 6k tokens).
- You, in the main session, are the coordinator: you decide, split and hand off; you do not write product code.

## Learning and memory

![A mistake is caught, written down as a lesson, and read by the next agent on that area](img/lesson.webp)

```
hook.py lesson add --domain payments --ticket PAY-12 --kind rule-leak --text "Unsigned is not approved: ..."
hook.py recall "how many signatures before a payout?" --domain payments
```

- A lesson is one line appended to the domain's knowledge file; the specialist reads it at the start of its next ticket.
- Lessons are never edited. A new one `--supersedes` an old one, which stays as history and stops being served.
- Agents cannot write the knowledge files (they are human-only paths), so an agent cannot plant or rewrite a lesson.
- A lesson that cites a file must cite one that exists, and may not contain a key.
- `--from-ticket` links a lesson to the failure that ticket was stuck on. The next agent that hits the exact same
  failure is shown the lesson by the spin breaker, at no token cost.
- `recall` searches lessons and the documents in `memory_sources`, locally, and prints the source of every hit. A hit
  that cites a file which no longer exists is marked STALE.

---
[Back to the README](../README.md)
