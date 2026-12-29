# "Done, all verified": what guards on AI coding agents catch, and what they get wrong

*Esoteros*

![The agent said done, all verified. Then a second agent, one that builds nothing, checked the work and found something](img/article-cover.webp)

An AI coding agent finishes its task and says "done, all verified". Is it true?

We put guards around ours and read what happened. When a second agent, one that builds nothing and only checks, reviewed the finished work, it often came back with a finding instead of a sign-off.

So we made IronPale. This article explains what it is, how a task moves through it, how to install it, and where it still gets things wrong.

## The problem

If you let agents write code, you have probably met these four:

- **Drift.** You ask for a fix in the cart. The agent also "improves" billing.
- **Loops.** A test fails. The agent changes a line. The same test fails. And again.
- **Confident reports.** "All verified", with a reference to a file that does not exist.
- **Bent tests.** The test passes now, because the line that checked the result is gone.

The usual answer is a longer prompt: only touch these files, do not weaken tests, be honest. It helps, until the agent is deep in a task and the instruction has faded.

## The idea: a rule instead of a request

IronPale is a harness for AI coding agents: a set of small programs that run on the hooks of your coding tool. A hook is a program the tool starts at certain moments, for example just before a file is edited. If the hook says no, the edit does not happen, and the agent is told why.

A prompt asks an agent to behave. A hook runs whether the agent agrees or not.

![A prompt lives in the model's context and fades; a hook runs on your machine before the action](img/prompt-vs-hook.webp)

It is plain Python with no other packages and no account. The guards themselves do not ask a model anything, so they cost no tokens. They bind sub-agents only. Your own session stays free, apart from a few checks against losing data.

## One task, from start to finish

![Nine steps of a ticket: hand off, build, return check, merge trial, review, judge, ship, verdict, lesson](img/ticket-life.webp)

**1. The task becomes a ticket.** You say what you want in plain words. Your main session writes it down as a small file, the envelope: the goal, the files that may change, and the points that must be true at the end. The agent can read its envelope but not edit it.

![A ticket with its objective and file list; files on the list may change, everything else is denied](img/envelope.webp)

**2. The agent works, and its calls are checked first.** If it tries to change a file that is not on the list, it gets this:

```
[PATH_TOUCHES] `src/billing.py` is outside this ticket's file set ['src/cart.py'].
Do not change it. If the task cannot be done without it, return `blocked: needs src/billing.py`.
```

The second line matters. An agent that hears only "no" looks for another way in. An agent that hears what to do instead has a way out.

**3. If it goes in circles, its edits lock.** When the same failure is still there after two more changes, the agent can read and run tests, but not edit. To open the lock it has to write down a new idea of what is wrong.

**4. "Done" is compared with the disk.** Did files change that are not on the list? Does every cited file exist, and did the agent open it? Is every point answered? Did a test lose an assertion? If something does not fit, the work goes back with the reasons, at most twice. After that the agent may stop, the return is recorded as unresolved, and your main session is told not to merge.

![An agent weakens a test and says all tests pass; IronPale's return check sends it back](img/cover.webp)

**5. The tests run on a throwaway merge.** If something fails, the same command also runs without the change. Only new failures count, so the agent is not blamed for a test that was already broken.

**6. A second agent reviews.** It builds nothing. It reads the change, measures again for itself, and gives a verdict. The agent that wrote the code cannot approve it.

![Receipts, merge trial, reviewer and judge stand between an agent's done and verified](img/verified.webp)

**7. You decide.** IronPale does not merge or deploy anything. It records what happened, and a person says yes or no.

**8. A mistake can become a lesson.** If you save it as one line, the next agent that works in that area reads it before it starts. Agents cannot write or change lessons themselves.

![A mistake is caught, written down as a lesson, and read by the next agent on that area](img/lesson.webp)

## The guards

![Five guards: path guard, spin breaker, return check, receipt check, merge trial](img/guards.webp)

Those are the main five. Three smaller ones close gaps we ran into:

- **Turn-limit scan.** Finds agents that ran out of turns and never sent a report.
- **Resume gate.** Such an agent may be resumed once, to ask for its report. Not forever.
- **Request ledger.** You asked for three things in one turn? All three need an answer.

There is also the **Judge**, a second opinion from a model you choose. It is optional and off until you set it up. It gives a signal, never a verdict, and it is the only part that uses the network.

## What it stopped

**Folder links.** Agents like to link to another copy's dependencies instead of installing them. It looks harmless. But a clean-up that follows such a link empties the folder on the other side, and that data is gone. So links are refused.

**Reports that do not match the disk.** A file that is cited but does not exist, a changed file nobody mentions, a point left unanswered. This is the check that speaks up most often. Sometimes it is only a missing heading, and that can be a nuisance.

**Secret files.** Reading `.env` is refused, through the file tools and through the shell.

## What it got wrong

A good part of the early refusals were mistakes. Here is the most common kind:

```js
if (e.key === 'Enter') save();
```

![The code e.key was denied and is now allowed; the command cat server.key is still denied](img/wrong-stop.webp)

One rule says agents may not touch `*.key` files, because those hold private keys. The guard read `e.key` and saw a key file. Agents working on web pages were turned away for handling a key press.

The rule now looks at where the word stands. Code, search patterns and commands that deliberately leave `.env` out are let through. `cat server.key` is still refused.

Some wrong stops will remain, and that is a choice: where a guard cannot tell, it refuses.

![Unreadable input, broken config or a crashing guard all lead to a denied call; the event log is chained](img/fail-closed.webp)

## What never fired

Two parts have not been needed so far.

- **Refusing a write outside the task's file list.** It works in the tests. In daily use we have not seen it needed.
- **The lock for an agent stuck on the same error.** It works in the tests. Where we used it most, it never fired.

Maybe agents drift less than we feared once the file list is written down. Maybe the tasks were too small. We do not know.

## What you can do today

You do not need our tool to start. Pick one of these and try it on your next task:

- **Ask a second agent to check.** Open a new one, give it the task and the change, and let it only look. If you try one thing, try this.
- **Tell your agent that "not measured" is a good answer.** You will find out what still needs a look.
- **Ask for proof you can look up.** A file and a line are easy to check. "All good" is not.
- **When you say no, say what to do instead.** It gives the agent a way forward.
- **Write down what gets stopped, and why.** You will quickly see which of your rules help and which get in the way.

## If you want it done for you

You can use IronPale for this. See it work first. The demo runs in a temporary folder and touches none of your files. You need Python 3.10 or newer and git:

```
git clone https://github.com/EsoTerosArt/ironpale
cd ironpale
python examples/demo.py
```

Do you like it? Go to your own project (a git repository) and switch it on for Claude Code:

```
python path/to/ironpale/ironpale/hook.py init --purpose code
```

Restart Claude Code. On macOS and Linux, write `python3` instead of `python`.

Now you can just say what you want: "Hand this off as a ticket: an empty price in the cart should be ignored. Only `src/cart.py` and its test may change." For a two-line fix, you can skip the ticket and just make the fix.

## Good to know

- It helps your agents stay on the task. It is not a security product, so keep real secrets out of the project folder.
- It can see that a question was answered, not whether the answer is right. Your own eyes still matter.
- It is made for Claude Code. You can also try it with Codex, Qoder, Gemini CLI and Devin, but that support is new and not tested in live use yet.
- It has not been tried on a Mac yet. If you have one, you could be the first to tell us how it goes.

## Now it is your turn

It is free and open source (MIT). Use it, change it, take the parts you need; just keep the licence file with it. If something does not work for you, or you know a better way, please tell us.

---
[Back to the README](../README.md)
