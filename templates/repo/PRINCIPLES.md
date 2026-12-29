# Principles

The rules this project is built by. Agents read this file before they decide anything, and the reviewer checks every
change against it. Keep it short: a principle nobody can check is a wish.

A principle that must never break belongs in a guard, a test or `ironpale.json` as well. This file explains why;
the guard enforces it.

## Product

What the product is for, and what it refuses to become. One line each.

- Who it serves: <the user, in one sentence>
- What it must always do: <the promise a user relies on>
- What it will not do: <a feature or shortcut that is out, and why>

## Design

How changes are made here.

- <for example: no new dependency without a reason in the ticket>
- <for example: one way to do a thing; remove the old way in the same change>
- <for example: errors say what happened and what to do next>

## When principles conflict

Say which one wins, for example "correct before fast" or "a user's data before a feature".

- <the order>

When a change has to break a principle, the ticket says so in a line starting `Principle exception:` with the reason,
and a human accepts it.
