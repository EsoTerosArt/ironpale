# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""The coding tools IronPale can run under, and the one event shape its guards read.

A guard never asks which tool called it. Every tool has its own field names, its own names for the same actions and
its own way of taking "no" for an answer. An entry in `TOOLS` turns that tool's hook input into the neutral event,
and IronPale's decision into the answer that tool understands. Adding a tool is adding an entry, not touching a guard.

The neutral event uses the names IronPale was first written against:
  cwd, session_id, transcript_path, tool_name, tool_input, tool_response, agent_id, agent_type,
  stop_hook_active, last_assistant_message
Inside `tool_input` the guards read `command` (a shell command), `file_path` / `notebook_path`, `offset`, `limit`,
`subagent_type` and `to`. Neutral tool names the guards tell apart: `Read`, `Agent` / `Task` (start a sub-agent);
anything carrying a `command` is treated as a shell call whatever it is called.

An entry may have:
  label        the tool's name, for messages
  fields       {neutral name: dotted path in the tool's input}, for fields the tool names or nests differently
  tool_names   {the tool's name for an action: neutral name}
  input_fields {the tool's name for a key inside its tool input: neutral name}
  answer       fn(hook, rc, message) -> (exit code, stdout text, stderr text), for a tool that does not read
               "exit 2 and the reason on stderr" as a denial
  split        fn(neutral event) -> [neutral events], for one call that acts on several files (each is guarded on
               its own, and the first denial answers for the call); raises ValueError when it cannot tell
  install      where and how `install --tool NAME` writes the hooks: `settings` (path inside the repository),
               `hooks` (the hook names that work under the tool), `matchers` ({hook name: matcher}, else the
               default's), `note` (what the user still has to do in the tool itself), `events` ({IronPale's event
               name: the tool's}), `timeout_ms` (the tool counts a hook's time limit in milliseconds), `shell`
               ("powershell": on Windows the tool runs a hook through PowerShell, which needs `&` before a quoted
               program), `bare` (the settings file is the hooks object itself, with no `hooks` key around it),
               `label_keys` (the keys a hook's label is written under; none when the tool has no such key)

What is not translated is passed through untouched, so a guard still sees everything the tool sent.
The tool is named on the hook's command line (`hook.py path-guard --tool NAME`), which `install` writes; it is never
read from the event, because the event is written by the side being guarded.
"""

import os
import re
import shlex

DEFAULT = "claude"

# Codex edits files with `apply_patch`; the patch text is in `tool_input.command`. These lines name the files it touches.
PATCH_FILE = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): *(.+?) *$", re.M)


def patch_files(text):
    """[(action, path)] named by an apply_patch text, in order. Add -> Write, every other change -> Edit."""
    return [("Write" if kind in ("Add File", "Move to") else "Edit", path.strip().strip('"'))
            for kind, path in PATCH_FILE.findall(text or "")]


def _codex_split(event):
    tool_input = event.get("tool_input")
    if isinstance(event.get("tool_response"), dict):
        resp = event["tool_response"]
        if "stdout" not in resp and "stderr" not in resp:          # Codex names its shell output differently
            text = next((resp[k] for k in ("output", "aggregated_output", "formatted_output")
                         if isinstance(resp.get(k), str)), None)
            if text is not None:
                event = dict(event, tool_response={"stdout": text, "stderr": ""})
    if not isinstance(tool_input, dict):
        return [event]
    command = tool_input.get("command")
    if event.get("tool_name") != "apply_patch":
        if isinstance(command, list):                               # an argv list is guarded as the line it runs
            event = dict(event, tool_input=dict(tool_input, command=shlex.join(str(w) for w in command)))
        return [event]
    text = command if isinstance(command, str) else tool_input.get("patch") or tool_input.get("input")
    files = patch_files(text if isinstance(text, str) else "")
    if not files:
        raise ValueError("an apply_patch call that names no file it changes")
    return [dict(event, tool_name=action, tool_input={"file_path": path, "patch": text}) for action, path in files]


def _shell_output(event, text_keys, error_key=None):
    """A tool's own shape for what a shell call printed, as the `stdout` / `stderr` the guards read."""
    resp = event.get("tool_response")
    if not isinstance(resp, dict) or "stdout" in resp or "stderr" in resp:
        return event
    text = next((resp[k] for k in text_keys if isinstance(resp.get(k), str)), None)
    error = resp.get(error_key) if error_key else None
    if text is None and not isinstance(error, str):
        return event
    return dict(event, tool_response={"stdout": text or "", "stderr": error if isinstance(error, str) else ""})


def _gemini_split(event):
    """Gemini CLI: `read_many_files` names its files in `include`; each is guarded as a read of its own."""
    event = _shell_output(event, ("llmContent", "returnDisplay"), "error")
    tool_input = event.get("tool_input")
    if event.get("tool_name") != "read_many_files" or not isinstance(tool_input, dict):
        return [event]
    include = tool_input.get("include")
    names = [include] if isinstance(include, str) else include
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        raise ValueError("a read_many_files call that names no file")
    return [dict(event, tool_name="Read", tool_input={"file_path": n}) for n in names]


# Devin does not document the key its file tools carry the path in. These are tried in order; a file call with none
# of them cannot be read, and the guard that runs before it then denies.
DEVIN_PATH_KEYS = ("file_path", "path", "filepath", "file", "filename", "target_file", "notebook_path")


def _devin_split(event):
    event = _shell_output(event, ("output",), "error")
    tool_input = event.get("tool_input")
    name = event.get("tool_name")
    if name == "apply_patch":
        return _codex_split(event)
    if name not in ("Read", "Write", "Edit") or not isinstance(tool_input, dict):
        return [event]
    path = next((tool_input[k] for k in DEVIN_PATH_KEYS if isinstance(tool_input.get(k), str) and tool_input[k]), None)
    if path is None:
        raise ValueError(f"a {name} call whose file could not be found in its input")
    return [dict(event, tool_input=dict(tool_input, file_path=path))]


CLAUDE_HOOKS = ("path-guard", "spin-lock", "resume-gate", "spin-post", "return-check", "turn-limit", "ledger")

TOOLS = {
    "claude": {                              # nothing to translate: the neutral shape is this tool's own
        "label": "Claude Code",
        "install": {"settings": ".claude/settings.json", "hooks": CLAUDE_HOOKS},
    },
    # Qoder CLI speaks Claude Code's hook format (Bash/Read/Write/Edit, `tool_input.command` / `file_path`, exit 2
    # denies). The Qoder IDE may name actions by its own names; those are mapped. Guards that read a Claude Code
    # transcript (return-check, turn-limit, ledger) are not installed: Qoder's transcript format is not documented.
    "qoder": {
        "label": "Qoder",
        "tool_names": {"run_in_terminal": "Bash", "read_file": "Read", "create_file": "Write", "search_replace": "Edit"},
        "input_fields": {"file_content": "content"},
        "install": {"settings": ".qoder/settings.json", "hooks": ("path-guard", "spin-lock", "spin-post"),
                    "matchers": {"path-guard": "Read|Edit|Write|MultiEdit|Bash|Agent|Task|run_in_terminal|read_file|"
                                               "create_file|search_replace",
                                 "spin-lock": "Edit|Write|MultiEdit|create_file|search_replace",
                                 "spin-post": "Bash|run_in_terminal"},
                    "note": "Qoder runs a project's hooks only after you trust the project; the IDE needs a restart."},
    },
    # Codex CLI: `Bash` carries a shell command string; `apply_patch` carries a patch in `command`, which is split
    # into one Edit/Write event per file it names. Exit 2 with the reason on stderr denies.
    "codex": {
        "label": "Codex",
        "split": _codex_split,
        "install": {"settings": ".codex/hooks.json", "hooks": ("path-guard", "spin-lock", "spin-post"),
                    "matchers": {"path-guard": "Bash|apply_patch", "spin-lock": "apply_patch", "spin-post": "Bash"},
                    "note": "Codex runs new or changed hooks only after you review and trust them: run /hooks in "
                            "Codex. Project hooks load only in a trusted project."},
    },
    # Gemini CLI: its own event names (BeforeTool / AfterTool) and tool names; a time limit in milliseconds; on
    # Windows it runs a hook through PowerShell. Exit 2 with the reason on stderr denies. Its search tools
    # (`glob`, `grep_search`, `list_directory`) carry no file to guard and are not matched.
    "gemini": {
        "label": "Gemini CLI",
        "tool_names": {"run_shell_command": "Bash", "read_file": "Read", "write_file": "Write", "replace": "Edit"},
        "split": _gemini_split,
        "install": {"settings": ".gemini/settings.json", "hooks": ("path-guard", "spin-lock", "spin-post"),
                    "events": {"PreToolUse": "BeforeTool", "PostToolUse": "AfterTool"},
                    "timeout_ms": True, "shell": "powershell", "label_keys": ("description",),
                    "matchers": {"path-guard": "^(run_shell_command|read_file|read_many_files|write_file|replace)$",
                                 "spin-lock": "^(write_file|replace)$", "spin-post": "^run_shell_command$"},
                    "note": "Gemini CLI runs a project's hooks only in a trusted folder, and warns once about new or "
                            "changed hooks. Its hooks cannot tell a sub-agent from the main session, so the guards "
                            "that bind agents apply in a ticket's own worktree."},
    },
    # Devin (Devin Desktop, the former Windsurf, and Devin CLI): Claude Code's event names, its own tool names, and
    # a settings file that is the hooks object itself. Exit 2 with the reason on stderr denies. The key a file tool
    # carries its path in is not documented: see DEVIN_PATH_KEYS.
    "devin": {
        "label": "Devin",
        "tool_names": {"exec": "Bash", "read": "Read", "write": "Write", "edit": "Edit"},
        "split": _devin_split,
        "install": {"settings": ".devin/hooks.v1.json", "hooks": ("path-guard", "spin-lock", "spin-post"),
                    "bare": True, "label_keys": (),
                    "matchers": {"path-guard": "^(exec|read|write|edit|apply_patch|run_subagent)$",
                                 "spin-lock": "^(write|edit|apply_patch)$", "spin-post": "^exec$"},
                    "note": "Devin runs hooks only in a trusted workspace (not in Restricted Mode); /hooks lists what "
                            "it loaded. Its hooks cannot tell a sub-agent from the main session, so the guards that "
                            "bind agents apply in a ticket's own worktree. Devin also reads `.claude/settings.json`: "
                            "if IronPale is installed there for Claude Code too, turn that import off in Devin "
                            "(`read_config_from.claude`) so a call is not guarded twice under the wrong names."},
    },
}


class UnknownTool(Exception):
    pass


def spec(tool):
    try:
        return TOOLS[DEFAULT if tool is None else tool]     # only "not named" is the default; an empty name is refused
    except (KeyError, TypeError):
        raise UnknownTool(f"`{tool}` is not a tool IronPale knows ({', '.join(sorted(TOOLS))})") from None


def from_argv(argv):
    """The tool named by `--tool NAME` (or `--tool=NAME`) among a hook's arguments; the default when there is none.
    A `--tool` with no name after it is returned as an empty string, which `spec` refuses."""
    for i, word in enumerate(argv):
        if word == "--tool":
            return argv[i + 1] if i + 1 < len(argv) else ""
        if word.startswith("--tool="):
            return word[len("--tool="):]
    return DEFAULT


def _dig(data, path):
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def neutral(tool, data):
    """The tool's hook input as the neutral event. A copy: the input itself is not changed."""
    s = spec(tool)
    out = dict(data)
    for name, source in (s.get("fields") or {}).items():
        value = _dig(data, source)
        if value is not None:
            out[name] = value
    names = s.get("tool_names") or {}
    if out.get("tool_name") in names:
        out["tool_name"] = names[out["tool_name"]]
    renames = s.get("input_fields") or {}
    if renames and isinstance(out.get("tool_input"), dict):
        out["tool_input"] = {renames.get(k, k): v for k, v in out["tool_input"].items()}
    return out


def events(tool, data):
    """The tool's hook input as one or more neutral events: one per file when a single call changes several.
    -> a non-empty list. Raises ValueError when the call cannot be read (the guard that runs before it then denies)."""
    event = neutral(tool, data)
    split = spec(tool).get("split")
    out = split(event) if split else [event]
    if not out:
        raise ValueError("the call could not be turned into an event")
    if tool not in (None, DEFAULT):
        out = [_anchored(e) for e in out]
    return out


def _anchored(event):
    """A relative file path made absolute against the event's own `cwd` (Codex patches name files relative to it).
    Left as it is, it would be resolved against wherever the hook process happens to run."""
    tool_input, cwd = event.get("tool_input"), event.get("cwd")
    if not isinstance(tool_input, dict) or not isinstance(cwd, str) or not cwd:
        return event
    changed = {k: os.path.join(cwd, tool_input[k]) for k in ("file_path", "notebook_path")
               if isinstance(tool_input.get(k), str) and tool_input[k] and not os.path.isabs(tool_input[k])}
    return dict(event, tool_input=dict(tool_input, **changed)) if changed else event


def install_spec(tool):
    """-> {"settings", "hooks", "matchers", "note"} for `install --tool NAME`; the default's matchers where unnamed."""
    s = dict(spec(tool).get("install") or {})
    if not s.get("settings"):
        raise UnknownTool(f"IronPale cannot install its hooks into `{tool}` yet")
    s.setdefault("hooks", CLAUDE_HOOKS)
    s.setdefault("matchers", {})
    s.setdefault("note", "")
    s.setdefault("events", {})
    s.setdefault("timeout_ms", False)
    s.setdefault("shell", "")
    s.setdefault("bare", False)
    s.setdefault("label_keys", ("statusMessage",))
    return s


def answer(tool, hook, rc, message):
    """IronPale's decision in the form the tool reads -> (exit code, stdout text, stderr text).
    `rc` 2 denies (or, for a guard that runs when work stops, sends the agent back); 0 lets it through."""
    custom = spec(tool).get("answer")
    if custom:
        return custom(hook, rc, message or "")
    return rc, "", message or ""
