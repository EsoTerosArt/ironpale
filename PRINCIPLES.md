# Principles

The rules IronPale is built by. Builders read this file before they start, and the reviewer checks every change
against it.

## Product

- Who it serves: a person who runs several coding agents and needs their work to stay inside the lines without
  watching every call.
- What it must always do: a guard that runs before a call denies what it must deny, on every supported tool, in every
  permission mode (auto mode and bypass included), with or without a network.
- What it will not do: persuade an agent instead of locking it; send a stored key to a model; let an agent record its
  own verdict or approve its own work.

## Design

- Standard library only. No dependency is added; the Judge speaks plain HTTP to each provider.
- Guards lock; they do not persuade. An agent can ignore advice, not a refused call.
- Fail closed. A guard that cannot read its input or its config denies; it never guesses an allow.
- One copy serves every project. What differs per project lives in that project's `ironpale.json`.
- IronPale's own words. Terms come from [the vocabulary table](docs/vocabulary.md), never from another product.
- Nothing private in the repository: no project names, personal paths or people's names in code, docs or tests.
- A measurement is reported as measured. `unmeasured` is a status, never rounded up to green.

## When principles conflict

Locking before convenience, correct before fast, and a user's keys before any feature.

When a change has to break a principle, the ticket says so in a line starting `Principle exception:` with the reason,
and a human accepts it.
