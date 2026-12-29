# Threat model

What could go wrong with IronPale on purpose or by accident, what stops it today, and what does not. The reviewer
checks every change against this file: a change that weakens a listed defence, or opens a way in that is not listed,
is a finding.

## What is worth protecting

- The user's API keys (`~/.ironpale/keys.env`) and the Judge's provider settings (`~/.ironpale/config.json`).
- The record: the sealed event log, verdicts and shipped tickets. If an agent can write it, nothing it says is evidence.
- The files a project keeps for humans: `secret_paths`, `human_only_paths`, `locked_paths`, hook settings, agent files.

## Who could cause harm

- A coding agent (sub-agent) working in a guarded repository, by mistake or because a task pushed it.
- A tool's own permission system approving a call IronPale would deny (auto mode, bypass mode).
- Text an agent reads (a web page, a file, a tool result) that tells it to switch the guards off.

## Threats and defences

`stopped`: a guard denies it before it happens. `caught`: it is noticed after the fact. `open`: nothing stops it yet.

| Threat | Stopped or caught by | Status |
|---|---|---|
| An agent reads `.env` or a key file, through Read or through the shell | Path guard (`PATH_SECRET`), shell guard on command text | stopped |
| An agent edits `ironpale.json`, hook settings or agent files | Path guard (`PATH_HUMAN_ONLY`), built-in list | stopped |
| Auto mode approves a call the path guard denies | Hooks run before the call whatever the mode; checked under Claude Code's auto mode: a sub-agent's Read and `cat` of `.env` and its Write to `ironpale.json` were denied, an ordinary edit was allowed | stopped |
| An agent changes files outside its ticket | Path guard (`PATH_TOUCHES`) for the edit tools; return check on the diff for changes made through the shell | stopped, or caught |
| An agent weakens a test or adds a skip | Return check, `Gate change:` declaration | caught |
| An agent widens its own file set | Envelope sha256 at handoff, path guard on the envelope | stopped |
| An agent records a verdict, ships, or hands off work | Coordinator-only commands and single-use passes (`CALLER_UNPROVEN`) | stopped |
| An agent edits the event log to change the record | HMAC chain, `audit` | caught |
| A stored key is committed, raw or encoded | Vault scan in the return check | caught |
| A guard crashes or gets unreadable input | Fail closed | stopped |
| A key is sent to a host it does not belong to | Judge sends each key only to its provider's HTTPS host, no redirects; agents cannot write the machine config | stopped |

## Known open doors

- The main session is not restricted: a human is there, so it can read and write any file. By design. Coordinating
  agents in a session nobody watches would need a stricter mode.
- An agent writes a script file and runs it: the shell guard reads command text, not the script. Writes are caught by
  the return check; reads through the script are not. Closes only with a sandbox or a separate OS user.
- Agents run as the user's own account, so a process that reads the seal key could forge a seal or a pass.
  Closes when agents run as their own OS user.
- A process started outside the tool's process tree with a cleared environment looks like a terminal to the caller
  check. Same fix.
