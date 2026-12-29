# Contributing

## The most useful thing you can send: a wrong stop

IronPale refused something it should have allowed? Open an issue with:

1. The message it printed, such as `[PATH_SECRET] ... names a secret path (e.key)`.
2. The command or the file path it refused. **Take out keys, names and private paths first.**
3. What the agent was trying to do, in one line.

The opposite counts too: something it let through that it should have stopped. If that could put someone's keys at risk,
do not write the details in a public issue; open one that only asks for a private way to reach us.

## Changing the code

- Standard library only.
- A guard that cannot read its input denies the call. Do not turn that into a guess.
- Every rule gets two tests: the call that must be stopped, and its closest neighbour that must pass. Most of our own
  mistakes were missing neighbours.
- No names, paths or data from real projects in code, tests or docs.
- [PRINCIPLES.md](PRINCIPLES.md) and [THREAT_MODEL.md](THREAT_MODEL.md) are what a change is checked against.
  [Architecture](docs/architecture.md) shows where things are.

## Running the tests

```
python tests/fast.py                      # everything, in parallel: about a minute
python tests/fast.py tests.test_core      # one module
```

The tests use temporary folders and never reach the network.

## Licence of contributions

What you send in is covered by the same [MIT License](LICENSE) as the rest. You keep the copyright on your work.
