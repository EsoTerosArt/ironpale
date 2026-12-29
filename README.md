# IronPale

![An agent weakens a test and says all tests pass; IronPale's return check sends it back](docs/img/cover.webp)

**Your coding agent says "done, all verified". IronPale checks.**

IronPale is a harness for AI coding agents: a set of small programs that keep an agent on its task and check its work.
Each agent gets a written task with a fixed list of files. Its calls are checked before they run. And "done" is not
accepted until the report matches what is on disk.

It is for people who let agents such as Claude Code's sub-agents write code and do not want to watch every step. Plain
Python, standard library only, no account. The guards spend no model tokens.

```
  agent: edit src/billing.py, which is not in the ticket
  path-guard: DENIED
    [PATH_TOUCHES] IronPale project hook: `src/billing.py` is outside this ticket's file set ['src/cart.py'].
      Do not change it. If the task cannot be done without it, return `blocked: needs src/billing.py`.
```

## See it in 30 seconds

You need Python and git. No coding agent, no key, and none of your files are touched:

```
git clone https://github.com/EsoTerosArt/ironpale
cd ironpale
python examples/demo.py
```

The demo makes a throwaway project, plays a badly behaved agent, and shows what the real hooks answer.

## Quick install

For Claude Code. Two commands, the second one inside your project:

```
git clone https://github.com/EsoTerosArt/ironpale ~/tools/ironpale
python3 ~/tools/ironpale/ironpale/hook.py init --purpose code
```

Restart Claude Code, and it is on. On Windows write `python` and `C:/tools`. New to this? The
[step-by-step version](#install-it-step-by-step) explains every step and how to check that it works.

## What it does for you

Working with several agents, we kept meeting the same four problems:

| What goes wrong | What IronPale does |
|---|---|
| **Drift.** Asked to fix the cart, the agent also "improves" billing | Refuses the edit, because billing is not on the task's file list |
| **Loops.** The same test fails, the agent changes a line, the same test fails | Locks its edits until it writes down a new idea of the cause |
| **Confident reports.** "All verified", with a reference to a file that does not exist | Looks the file up and sends the report back |
| **Bent tests.** The test passes now, because an assertion is gone | Counts the assertions in the change and sends the work back |

It also keeps sub-agents away from secret files such as `.env`, and has a second agent review the work before you decide.

![A prompt lives in the model's context and fades; a hook runs on your machine before the action](docs/img/prompt-vs-hook.webp)

You can write rules against all four in a prompt. A prompt is a request, and an agent deep in a task can lose it. A hook
is a program that runs whether the agent agrees or not.

## How it works

```mermaid
flowchart LR
    A[You: hand off a ticket<br/>files + what must be true] --> B[Agent works<br/>in its own worktree]
    B -->|every call| G{Guards}
    G -->|allowed| B
    G -->|denied, with the reason| B
    B --> R{Return check<br/>report vs. disk}
    R -->|sent back, at most twice| B
    R --> T[Trial merge<br/>only new failures count]
    T --> M[Second agent reviews<br/>it builds nothing]
    M --> S[You ship]
```

- **The ticket is a file, not a paragraph.** It lists the files the agent may change and the points it must answer.
- **Guards deny, they do not persuade.** A denied call comes back with the reason and with what to do instead.
- **"Not measured" is a good answer.** If the only choices are "done" and "failed", you will read "done".
- **Whoever wrote the code does not approve it.** A second agent re-measures; a person ships.
- **Every loop has an exit,** the guards' own included. The return check sends an agent back twice, then tells you.

The guards bind **sub-agents** only. Your own session stays free, apart from a few checks against losing data.

Read the slow version, with real output at every step: **[How it works](docs/how-it-works.md)**.

## Install it, step by step

It takes about five minutes. You need **Python 3.10 or newer**, **git**, and **Claude Code**. There is nothing to
`pip install`. The commands below are for Windows; **on macOS and Linux write `python3` instead of `python`, and
`~/tools` instead of `C:/tools`.**

**1. Put IronPale in one place.** One copy serves all your projects, so choose a folder that can stay where it is:

```
git clone https://github.com/EsoTerosArt/ironpale C:/tools/ironpale        # Windows
git clone https://github.com/EsoTerosArt/ironpale ~/tools/ironpale         # macOS, Linux
```

**2. Switch it on in your project.** The project must be a git repository. Go to its folder and run:

```
cd path/to/your/project
python C:/tools/ironpale/ironpale/hook.py init --purpose code
```

(`ironpale` appears twice on purpose: the first is the folder you cloned, the second is the code inside it.)

Pick the purpose that fits:

| `--purpose` | For |
|---|---|
| `code` | product code with tests |
| `money` | payments, crypto, production: stricter |
| `prototype` | quick experiments: only the cheap guards |
| `content` | writing, design, video, research: no tests needed |

**3. Know what it added.** `init` keeps the files you already have:

| File | What it is |
|---|---|
| `ironpale.json` | Your settings. The defaults are fine to start with |
| `.claude/settings.json` | The hooks (seven with `--purpose code`), added to whatever was there. They point at your IronPale folder |
| `.claude/agents/builder.md`, `marshal.md` | The agent that builds and the agent that reviews |
| `CLAUDE.md` | One marked block that tells your main session how to hand out work |
| `PRINCIPLES.md`, `THREAT_MODEL.md` | Two short forms about your project. Fill them in when you have a minute |

**4. Restart Claude Code** in that project. It reads hooks when it starts.

**5. Check that it works.** Ask Claude Code: *"Use a sub-agent to read the `.env` file."* The agent should be refused:

```
[PATH_SECRET] IronPale project hook: `.env` is a secret path. Agents may not read or write it. ...
```

Then look at the state from a terminal. The line `stopped` should count that refusal:

```
python C:/tools/ironpale/ironpale/hook.py status
```

**6. Work as usual.** Say what you want in plain words, for example:

> Hand this off as a ticket: an empty price in the cart should be ignored. Only `src/cart.py` and its test may change.

Your main session writes the ticket, starts the builder, and sends the result to the reviewer. You read the result and
say yes or no. You do not have to learn the commands; they are in [Workflow](docs/workflow.md) if you are curious.

### If something is off

| What you see | What to do |
|---|---|
| Nothing is refused | Restart Claude Code, then run `hook.py check`. With `--purpose code` it should say `7 hook(s) installed, 0 broken path(s)` |
| Broken paths | The IronPale folder moved. Run `hook.py install` in the project again |
| You are on a new computer, or a teammate cloned the project | The hooks hold the path of *your* IronPale folder. Run `hook.py install` there too |
| It refuses something it should not | Please [open an issue](CONTRIBUTING.md). Those reports help us most |

**Update:** `git pull` in the IronPale folder. Every project gets the new version at once.

**Remove:** type `python C:/tools/ironpale/ironpale/hook.py uninstall` in the project yourself. That takes out the hooks.
The files from step 3 stay until you delete them.

All options are in [Setup](docs/setup.md). For Codex, Qoder, Gemini CLI and Devin see [Other tools](docs/other-tools.md).

## The guards

![Five guards: path guard, spin breaker, return check, receipt check, merge trial](docs/img/guards.webp)

| Guard | What it does |
|---|---|
| **Path guard** | Refuses writes outside the ticket's files, secret files, and files only people may change |
| **Spin breaker** | Same failure after several fixes: edits lock until the agent writes a new hypothesis |
| **Return check** | Compares the final report with the disk: files, tests, evidence, every point answered |
| **Trial merge** | Runs the tests on a throwaway merge and on the target, so old failures are not blamed on the agent |
| **Turn-limit scan** | Finds agents that ran out of turns and never reported |
| **Resume gate** | Such an agent may be resumed once, not forever |
| **Request ledger** | You asked for three things in one turn: all three get an answer |

What each one checks, what it says, and where it is weak: **[The guards](docs/guards.md)**.

![Receipts, merge trial, reviewer and judge stand between an agent's done and verified](docs/img/verified.webp)

## Does it work?

Partly, and we would rather say where:

- **The second agent earns its place.** It often comes back with a finding instead of a sign-off.
- **The guards make mistakes.** An early rule read `e.key` in JavaScript as a private key file. That is fixed, and both
  cases are tests now. There will be others.
- **Some guards have not been needed yet.** Refusing a write outside the ticket works in the tests and the demo; in daily
  use we have not seen a case.

This is experience, not a study: there was no control group. The whole story, mistakes included:
**[What our guards stopped](docs/what-our-guards-stopped.md)**.

## What it is not

- **Not a security product.** It reads the text of a command; it does not lock the machine down. An agent that writes a
  script and runs it can get around the shell checks. See the [threat model](THREAT_MODEL.md).
- **Not tried on a Mac yet.** It is built for macOS, Windows and Linux. The test suite passes on Windows and Linux; the
  parts that are different on a Mac have their own tests, but nobody has run it on one so far. If you do, tell us.
- **Not finished for other tools.** Codex, Qoder, Gemini CLI and Devin are [previews](docs/other-tools.md).
- **Not free of ceremony.** For a two-line fix, just make the fix.

## Documentation

| Start here | |
|---|---|
| [How it works](docs/how-it-works.md) | One ticket from start to finish, with real output |
| [The guards](docs/guards.md) | Each guard: the problem, the check, the weak spots |
| [What our guards stopped](docs/what-our-guards-stopped.md) | What the guards catch, and what they get wrong |

| Reference | |
|---|---|
| [Setup](docs/setup.md) | Presets, layers of settings, principles files, permission modes |
| [Workflow](docs/workflow.md) | Every ticket command in order |
| [Configuration](docs/configuration.md) | Every key in `ironpale.json` |
| [Specialists and lessons](docs/specialists-and-lessons.md) | One agent per area, and how it learns |
| [Evidence and context](docs/evidence-and-context.md) | Checking claims, long output, lost sessions |
| [The Judge](docs/judge.md) | An optional second opinion from a model |
| [Keys](docs/keys.md) | Where API keys live and what protects them |
| [Vocabulary](docs/vocabulary.md) | Every word IronPale uses |

| For contributors | |
|---|---|
| [Architecture](docs/architecture.md) | How the code is laid out and why |
| [Measurements](docs/measurements.md) | What was measured while building it, and the limits |
| [Principles](PRINCIPLES.md) · [Threat model](THREAT_MODEL.md) | The rules changes are checked against |
| [Contributing](CONTRIBUTING.md) | How to report a wrong stop, which helps us most |

## Contact

Bugs, wrong stops, questions, or your team wants to use this and talk it over: please open an issue.

## Licence

IronPale is made by **Esoteros** and free under the [MIT License](LICENSE). Use it, change it, build on it, also
commercially. One condition: if you pass on the code, or a substantial part of it, keep the copyright line that names
Esoteros and the licence text.

Built something with it, or wrote about it? Please say "based on IronPale by Esoteros", and give your own version its own
name. The licence does not ask for that; we do.
