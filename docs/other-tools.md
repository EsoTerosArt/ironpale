# Codex, Qoder, Gemini CLI and Devin

IronPale is used daily under Claude Code. Support for these four tools is a preview: it is written from their published documentation and tested with sample input, **not in live sessions**.

```
python path/to/ironpale/ironpale/hook.py install --repo /path/to/repo --tool codex     # .codex/hooks.json
python path/to/ironpale/ironpale/hook.py install --repo /path/to/repo --tool qoder     # .qoder/settings.json
python path/to/ironpale/ironpale/hook.py install --repo /path/to/repo --tool gemini    # .gemini/settings.json
python path/to/ironpale/ironpale/hook.py install --repo /path/to/repo --tool devin     # .devin/hooks.v1.json
```

Each hook command then carries `--tool NAME`, and the tool's own input is turned into the event the guards read (see
`ironpale/tools.py`). What runs there:

| Guard | Claude Code | Codex | Qoder | Gemini CLI | Devin |
|---|---|---|---|---|---|
| path-guard (file set, secret and human-only paths, shell checks) | yes | yes | yes | yes | yes |
| spin-lock, spin-post | yes | yes | yes | yes | yes |
| return-check, turn-limit, ledger, resume-gate | yes | not yet | not yet | not yet | not yet |

- Gemini CLI and Devin (Devin Desktop, the former Windsurf, and Devin CLI) are written from their published hook
  documentation and checked against that contract in the tests. Neither has been run live here yet.
- Gemini CLI: installed under its own event names (`BeforeTool`, `AfterTool`) with a time limit in milliseconds; on
  Windows the command starts with `&`, because Gemini runs hooks through PowerShell. A `read_many_files` call is
  checked once per file it names. Its search tools (`glob`, `grep_search`, `list_directory`) are not guarded.
- Devin: its file tools' path key is not documented, so several common keys are tried; a file call with none of them
  is denied. Devin also imports `.claude/settings.json` by default: with IronPale installed there for Claude Code, turn
  that import off in Devin (`read_config_from.claude`) or a call is checked twice, once under names the Claude Code
  matchers do not know.
- Neither Gemini CLI nor Devin tells a hook whether the main session or a sub-agent made the call. The guards that bind agents
  therefore apply where the place itself says so: in a ticket's own worktree.

- A Codex `apply_patch` call is split into one check per file it names (Add, Update, Delete, Move to); one denied file
  denies the call. A patch that names no file is denied. Relative paths are read from the call's own working folder.
- The hook settings files (`.claude/settings*.json`, `.codex/hooks.json`, `.codex/config.toml`, `.qoder/settings*.json`,
  `.gemini/settings.json`, `.devin/hooks.v1.json`, `.devin/config*.json`)
  are human-only for agents whatever `ironpale.json` says: an agent that could edit them could switch its guards off.
- Codex runs new or changed hooks only after you review and trust them (`/hooks` in Codex). Qoder runs a project's
  hooks only after you trust the project; the Qoder IDE needs a restart.
- Codex and Qoder let a call through when a hook times out or crashes (documented for the Qoder IDE, the stated behaviour for
  Codex's hosted hooks). IronPale's own crashes still answer "deny", but a hook that never answers is a pass there.
- The single-use pass for coordinator commands (`caller.py`) exists under Claude Code only. Under Codex or Qoder a
  coordinator command run by the main session is recorded as a person's.
- The return check, the turn limit and the request ledger read Claude Code's transcripts; their formats in Codex and
  Qoder are not documented, so those guards are not installed there.
- Checked against the vendors' documented hook payloads with sample inputs; not yet run inside a live Codex or Qoder
  session.

---
[Back to the README](../README.md)
