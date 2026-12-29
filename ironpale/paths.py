# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Path guard (PreToolUse on Read/Edit/Write). Some paths belong to humans, whatever the envelope says.

  secret_paths      agents may neither read nor write (env files, keys)
  human_only_paths  agents may read but not write (deploy config, release workflows, migrations ...)
  agent_read_limit_kb  agents may not Read a whole file larger than this; they take a part (0 = off)

Applies to sub-agents and to any handed-off worktree; the main session, where a human is present, is not restricted.
A shell command can still read or write these files where there is no sandbox. Writes are caught again by the return
check (it looks at the diff); reads through the shell are not caught. Keep real secrets out of the working tree.
"""
import os
import re
import tempfile

from . import common as C
from . import shell_guard, vault


def relative(path, root, linked=()):
    """Path relative to the project root, or to the linked root that contains it."""
    for base in (root, *linked):
        rel = C.below(path, base)
        if rel is not None:
            return rel
    return os.path.abspath(path).replace("\\", "/")


def violations(files, cfg):
    """Changed files that no agent may change -> sorted list. Used by the return check."""
    return sorted(f for f in files if C.matches(f, cfg["secret_paths"]) or C.matches(f, cfg["human_only_paths"]))


def _is_key_file(path):
    from . import seal
    full = C.same_path(path)
    return any(full == C.same_path(k) for k in vault.key_files() + [seal.key_path()])


def _is_machine_config(path):
    return C.same_path(path) == C.same_path(os.path.join(C.home(), "config.json"))


def shell_tokens(command):
    return [t for t in re.split(r"[\s'\"=<>|;&()`,]+", command or "") if t]


def guard_shell(data, root, is_agent):
    """Shell commands that name a secret file. Best effort: it reads the command text, it does not sandbox the shell."""
    command = (data.get("tool_input") or {}).get("command") or ""
    tokens = shell_tokens(command)
    for token in tokens:
        candidate = os.path.expandvars(os.path.expanduser(token))
        if _is_key_file(candidate) or _is_key_file(os.path.join(data.get("cwd") or os.getcwd(), candidate)):
            return 2, ("[PATH_KEY_FILE] IronPale project hook: this command names the key file. Nothing needs to read it "
                       "directly; tools read keys at run time. Use `hook.py vault` to see which keys exist (names only).")
    cfg = C.config(root) if root else C.config(data.get("cwd") or os.getcwd())
    if cfg.get("link_guard", True):        # every session: these lose data whoever runs them
        rc, msg = shell_guard.check_links(command, data.get("cwd") or os.getcwd())
        if rc:
            return rc, msg
    if is_agent:
        rc, msg = shell_guard.check_coordinator_commands(command, cfg)
        if rc:
            return rc, msg
    else:
        try:                                   # the main session's coordinator commands get a pass (see caller.py)
            from . import caller
            caller.issue(command)
        except Exception:  # noqa: BLE001 — a pass that could not be written makes the command refuse, not this guard
            pass
    if is_agent and root:
        env = C.envelope(root)
        if env is not None and C.bound(env, data, root):
            rc, msg = shell_guard.check_commands(command, cfg, env)
            if rc:
                return rc, msg
    if is_agent and root:
        secret = C.config(root)["secret_paths"]
        linked = C.config(root)["linked_roots"]
        clean = lambda t: re.sub(r"^(?:\./)+", "", t.replace("\\", "/"))  # noqa: E731 — drop "./" only, keep ".env"
        inside = lambda t: relative(t, root, linked) if os.path.isabs(t) else clean(t)  # noqa: E731
        ps = data.get("tool_name") == "PowerShell"
        named = shell_tokens(shell_guard.without_exclusions(command))      # `find . ! -name .env` keeps away from it
        hit = next((t for t in named if (C.matches(clean(t), secret) or C.matches(inside(t), secret))
                    and not shell_guard.not_a_file(command, t, secret, shell_tokens, ps)), None)
        if hit:
            return 2, (f"[PATH_SECRET] IronPale project hook: this command names a secret path (`{hit}`). Agents may not "
                       f"read or write it. If the task needs it, return `blocked: needs a human for {hit}`.")
    return 0, ""


# The files where a coding tool reads its hooks (see tools.py `install`), and their local and config siblings.
HOOK_SETTINGS = frozenset({".claude/settings.json", ".claude/settings.local.json", ".codex/hooks.json",
                           ".codex/config.toml", ".qoder/settings.json", ".qoder/settings.local.json",
                           ".gemini/settings.json", ".devin/hooks.v1.json", ".devin/config.json",
                           ".devin/config.local.json"})


def guard(data):
    tool_input = data.get("tool_input") or {}
    root = C.toplevel(data.get("cwd") or os.getcwd())
    is_agent = C.is_agent(data, root)
    if data.get("tool_name") in ("Agent", "Task"):
        kind = (tool_input.get("subagent_type") or "").strip()
        denied = C.config(root or data.get("cwd") or os.getcwd()).get("denied_agent_types") or []
        if any(kind == d or (d and C.matches(kind, [d])) for d in denied):
            return 2, (f"[AGENT_TYPE] IronPale project hook: agents of type `{kind or '(default)'}` are not started in "
                       f"this project. Hand the work to the specialist that owns the files, or to a narrow read-only "
                       f"agent.")
        return 0, ""
    if "command" in tool_input:
        return guard_shell(data, root, is_agent)
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not path:
        return 0, ""
    if _is_key_file(path):                  # nobody reads the key file through a tool, the main session included
        return 2, ("[PATH_KEY_FILE] IronPale project hook: this is the key file. Tools read keys at run time; it is not "
                   "opened through Read or Edit. Use `hook.py vault` to see which keys exist (names only).")
    if is_agent and data.get("tool_name") != "Read" and _is_machine_config(path):
        # Built in: the machine config says where the Judge is asked and which key it gets; only a human changes it.
        return 2, ("[PATH_HUMAN_ONLY] IronPale project hook: this is IronPale's machine config; only a human changes "
                   "it (`judge-backend`). Return `blocked: needs a human for the machine config`.")
    if not root or not is_agent:
        return 0, ""
    cfg = C.config(root)
    rel = relative(path, root, cfg["linked_roots"])
    if data.get("tool_name") != "Read" and rel.lower() in HOOK_SETTINGS:
        # Built in, not configurable: an agent that could edit the coding tool's hook settings could switch its guards off.
        return 2, (f"[PATH_HUMAN_ONLY] IronPale project hook: `{rel}` holds the coding tool's hook settings; only a human "
                   f"changes it. Describe the change you need in your report and return `blocked: needs a human for {rel}`.")
    if data.get("tool_name") != "Read" and rel.rsplit("/", 1)[-1].lower() == C.ENVELOPE:
        # Built in, not configurable: an agent that could edit its envelope could widen its own file set.
        return 2, (f"[PATH_ENVELOPE] IronPale project hook: `{rel}` is the ticket's envelope. Only the handoff tool "
                   f"writes it; you may read it. If the file set is wrong, return `blocked: needs <file>`.")
    env = C.envelope(root) if data.get("tool_name") != "Read" else None
    if env is not None and os.path.isabs(rel) and C.bound(env, data, root) and cfg.get("agent_write_outside") == "temp":
        temp = C.same_path(tempfile.gettempdir())
        try:
            under_temp = os.path.commonpath([C.same_path(path), temp]) == temp
        except ValueError:                  # another drive on Windows
            under_temp = False
        if not under_temp:
            return 2, (f"[PATH_OUTSIDE] IronPale project hook: `{path}` is outside the repository and outside the temp "
                       f"folder. A ticket's agent writes only its file set, and scratch files only under the temp folder.")
    if env is not None and not os.path.isabs(rel) and C.bound(env, data, root) and not C.in_touches(rel, env.get("touches") or []):
        # Checked before the write, not only on return: a file the ticket does not own is never changed in the first place.
        return 2, (f"[PATH_TOUCHES] IronPale project hook: `{rel}` is outside this ticket's file set "
                   f"{env.get('touches')}. Do not change it. If the task cannot be done without it, return "
                   f"`blocked: needs {rel}`.")
    if C.matches(rel, cfg["secret_paths"]):
        return 2, (f"[PATH_SECRET] IronPale project hook: `{rel}` is a secret path. Agents may not read or write it. "
                   f"If the task needs a value from it, return `blocked: needs a human for {rel}`.")
    if data.get("tool_name") != "Read" and C.matches(rel, cfg["human_only_paths"]):
        return 2, (f"[PATH_HUMAN_ONLY] IronPale project hook: `{rel}` may only be changed by a human. Describe the change "
                   f"you need in your report and return `blocked: needs a human for {rel}`.")
    if data.get("tool_name") == "Read":
        return read_limit(path, rel, tool_input, data, cfg)
    return 0, ""


# Read shows these itself (as images or pages, in its own size), so a byte count says nothing about the context cost.
READ_OWN_FORMATS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff", ".pdf", ".ipynb")


def read_limit(path, rel, tool_input, data, cfg):
    """A sub-agent's Read of a whole file over `agent_read_limit_kb` (0 = off). Called only for agents, after every
    other rule has let the Read through. A Read with `offset` or `limit` already takes a part; a missing file is left
    to Read to report; the envelope is the agent's contract and is always read whole."""
    try:
        limit_kb = float(cfg.get("agent_read_limit_kb") or 0)
    except (TypeError, ValueError):
        return 0, ""
    if limit_kb <= 0 or tool_input.get("offset") is not None or tool_input.get("limit") is not None:
        return 0, ""
    name = rel.rsplit("/", 1)[-1]
    if name == C.ENVELOPE or name.lower().endswith(READ_OWN_FORMATS):
        return 0, ""
    full = path if os.path.isabs(path) else os.path.join(data.get("cwd") or os.getcwd(), path)
    try:
        size = os.path.getsize(full) if os.path.isfile(full) else 0
    except OSError:
        return 0, ""
    if size <= limit_kb * 1024:
        return 0, ""
    return 2, (f"[PATH_READ_LIMIT] IronPale project hook: `{rel}` is {size} bytes ({size / 1024:.0f} KB), over this "
               f"project's limit of {limit_kb:g} KB for a whole-file Read by an agent (agent_read_limit_kb). Take only "
               f"the part you need: Read with offset and limit (a line range), Grep for the lines you are after, or, if "
               f"it is a run log, hook.py search over it.")
