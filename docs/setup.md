# Setting a repository up

One copy of IronPale serves every project on a machine. A repository only holds what differs for it.

## One copy, every project

Keep one copy of IronPale on the machine. Each repository holds only what differs for that kind of work: its
`ironpale.json`, its hooks (which point at the shared copy) and its agent definitions. Improving the shared copy
improves every project at once; a mistake in it also reaches every project, so run the tests before changing it.

Settings are layered, most specific last: built-in defaults, then `~/.ironpale/config.json` (your own defaults for
every repository), then the repository's `ironpale.json`.

## Set a repository up

```
python path/to/ironpale/ironpale/hook.py init --repo /path/to/repo --purpose code
python path/to/ironpale/ironpale/hook.py status --repo /path/to/repo
```

`init` writes `ironpale.json` from a preset, installs the hooks, copies the agent templates, adds `PRINCIPLES.md`
and `THREAT_MODEL.md` starters to the repository root, and adds a short workflow block to `CLAUDE.md`. It is safe to
repeat: it keeps an existing config (unless `--force`), never overwrites an agent file or a principles file, and only
rewrites its own marked block in `CLAUDE.md`.

### Principles and threat model

`PRINCIPLES.md` says what the project is for and how changes are made; `THREAT_MODEL.md` lists what is worth
protecting, who could cause harm, what stops each threat today and what does not. Fill them in. The builder reads them
before it starts and writes a `Principle exception:` line instead of breaking one quietly; the reviewer checks every
change against both (axes 1 and 5) and names the principle or defence a change breaks. `status` shows which of the two
the repository has. They are read by agents, not enforced by a hook: a principle that must never break also gets a
guard, a test or a `ironpale.json` entry. `--no-principles` leaves them out. IronPale's own are at the root of this
repository.

### Permission modes

The guards are hooks that run before a call, so the tool's permission mode does not switch them off: in auto mode,
where a second model approves calls, a call the path guard denies is still denied. Checked in Claude
Code's auto mode: a sub-agent's Read and `cat` of `.env` and its Write to `ironpale.json` were denied, and
an ordinary edit was allowed. The main session is not restricted in any mode (a person is there).

| `--purpose` | For | What changes |
|---|---|---|
| `code` | product code with tests | everything on, defaults |
| `money` | payments, crypto, production | one open ticket, one hypothesis, deploy/mainnet/migration paths reserved for humans, more secret patterns |
| `prototype` | throwaway exploration | only the cheap guards: paths, turn limit, request ledger |
| `content` | writing, design, video, research | no spin breaker (no tests); file set, report and requests still checked |

`--stack python|node|go|rust|generic` sets what counts as a test and a test command; it is detected when omitted.
Presets are starting points: edit `ironpale.json` to fit the job.
`status` shows what is on, what is open, and the event counts you tune thresholds from.

`install`, `uninstall` and `check` manage the hooks alone. Hook commands use absolute paths, so run `install` again on
a new machine.

Builder agents need to be allowed to run one command, to open the spin lock:
`Bash(python */ironpale/hook.py hypothesis *)`. To run tests through `run`, allow
`Bash(python */ironpale/hook.py run *)` too. On macOS and Linux write `python3` in both.

---
[Back to the README](../README.md)
