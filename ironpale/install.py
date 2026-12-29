# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Installs the hooks into a repository's settings for a coding tool: `.claude/settings.json` by default,
`.codex/hooks.json` with `--tool codex`, `.qoder/settings.json` with `--tool qoder`, `.gemini/settings.json` with
`--tool gemini`, `.devin/hooks.v1.json` with `--tool devin` (see tools.py). Idempotent; leaves
every other hook untouched. A hook written for another tool carries `--tool NAME` after its name.

Hook commands use the absolute path of the interpreter and of `hook.py`, because agent worktrees do not contain a
virtual environment and a relative path silently fails there. On a new machine, run `install` again.

`install` also records the repository in `<home>/projects.json`, the registry `calibrate` reads its own cases from
(the Judge's thresholds are machine-wide, so the cases behind them come from every project on the machine).
"""
import json
import os
import re
import sys
import tempfile

from . import common as C
from . import tools

HOOK = C.program()
MARK = "ironpale/hook.py"
# An IronPale hook command: `.../ironpale/hook.py NAME`, or a program called ironpale (a wrapper of your own).
OURS = re.compile(r'ironpale/hook\.py|(?:^|[/"])ironpale(?:\.exe)?"?\s+[a-z]', re.I)


def ours(cmd):
    return bool(OURS.search((cmd or "").replace("\\", "/")))


HOOKS = [  # (event, matcher or None, hook name, timeout seconds, status message)
    ("PreToolUse", "Read|Edit|Write|NotebookEdit|MultiEdit|Bash|PowerShell|Agent|Task", "path-guard", 15, "ironpale: path guard"),
    ("PreToolUse", "Edit|Write|NotebookEdit|MultiEdit", "spin-lock", 15, "ironpale: spin lock"),
    ("PreToolUse", "SendMessage", "resume-gate", 15, "ironpale: resume gate"),
    ("PostToolUse", "Bash|PowerShell", "spin-post", 30, "ironpale: spin fingerprint"),
    ("SubagentStop", None, "return-check", 60, "ironpale: return check"),
    ("Stop", None, "turn-limit", 30, "ironpale: turn-limit scan"),
    ("Stop", None, "ledger", 30, "ironpale: request ledger"),
]
# Hooks that inform and never guard. Not in the `guards` list and not installed by default: `install --resume-note`
# (or `--only resume-note`) adds one, and a later plain `install` keeps it. `check` does not ask for them, so an
# install made before one existed is not broken.
NOTES = [
    ("SessionStart", None, "resume-note", 15, "ironpale: resume note"),
]
NOTE_NAMES = tuple(n[2] for n in NOTES)


def command(name, python=None, tool=tools.DEFAULT, windows=None):
    extra = "" if tool == tools.DEFAULT else f" --tool {tool}"
    # PowerShell reads a quoted program at the start of a line as a string, not a call: it needs `&` in front.
    call = "& " if (tools.install_spec(tool)["shell"] == "powershell"
                    and (os.name == "nt" if windows is None else windows)) else ""
    return f'{call}"{(python or sys.executable).replace(chr(92), "/")}" -I -B "{HOOK}" {name}{extra}'


NAME_AFTER_HOOK = re.compile(r'(?:hook\.py|(?:^|[/"])ironpale(?:\.exe)?)"?\s+([\w-]+)', re.I)


def hook_name(cmd):
    """The hook an IronPale command runs: the word after `hook.py` or the executable (a `--tool NAME` may follow it)."""
    m = NAME_AFTER_HOOK.search((cmd or "").replace("\\", "/"))
    return m.group(1) if m else ""


def strip(settings):
    """Remove every IronPale hook; drop groups left empty. Returns the number removed."""
    removed = 0
    hooks = settings.get("hooks") or {}
    for event in list(hooks):
        groups = []
        for group in hooks[event]:
            keep = [h for h in group.get("hooks") or [] if not ours(h.get("command"))]
            removed += len(group.get("hooks") or []) - len(keep)
            if keep:
                groups.append(dict(group, hooks=keep))
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    return removed


def _names(settings):
    return {hook_name(h.get("command"))
            for groups in (settings.get("hooks") or {}).values() for group in groups for h in group.get("hooks") or []
            if ours(h.get("command"))}


def merge(settings, python=None, only=None, resume_note=False, tool=tools.DEFAULT):
    """Pure: returns settings with the IronPale hooks installed exactly once. `only`: just these names. Otherwise every
    guard, plus the notes asked for (`resume_note`) or already installed. Only hooks that work under `tool` are written,
    with that tool's matchers."""
    spec = tools.install_spec(tool)
    s = json.loads(json.dumps(settings or {}))
    s.setdefault("hooks", {})
    notes = ({"resume-note"} if resume_note else set()) | (_names(s) & set(NOTE_NAMES))
    strip(s)
    s.setdefault("hooks", {})
    supported = set(spec["hooks"]) | (set(NOTE_NAMES) if tool == tools.DEFAULT else set())
    for event, matcher, name, timeout, status in HOOKS + NOTES:
        if (only and name not in only) or (not only and name in NOTE_NAMES and name not in notes):
            continue
        if name not in supported:
            continue
        matcher = spec["matchers"].get(name, matcher)
        entry = {"type": "command", "command": command(name, python, tool),
                 "timeout": timeout * 1000 if spec["timeout_ms"] else timeout}
        entry.update({key: status for key in spec["label_keys"]})
        group = {"hooks": [entry]}
        if matcher:
            group = {"matcher": matcher, **group}
        s["hooks"].setdefault(spec["events"].get(event, event), []).append(group)
    return s


def settings_path(repo, tool=tools.DEFAULT):
    return os.path.join(repo, *tools.install_spec(tool)["settings"].split("/"))


def read(repo, tool=tools.DEFAULT):
    """The tool's settings, always as {"hooks": {...}, ...}: a file that is the hooks object itself is wrapped."""
    try:
        data = json.load(open(settings_path(repo, tool), encoding="utf-8"))
    except OSError:
        return {}
    return {"hooks": data} if tools.install_spec(tool)["bare"] else data


def write(repo, settings, tool=tools.DEFAULT):
    if tools.install_spec(tool)["bare"]:
        settings = settings.get("hooks") or {}
    os.makedirs(os.path.dirname(settings_path(repo, tool)), exist_ok=True)
    with open(settings_path(repo, tool), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(settings, ensure_ascii=False, indent=2) + "\n")


def registry_path():
    return os.path.join(C.home(), "projects.json")


def _git_common(path):
    """The git common dir of `path` (shared by a checkout and all its worktrees), or None outside git."""
    if not os.path.isdir(path) or not C.is_git(path):
        return None
    return os.path.realpath(C.git_dir(path, common=True))


def log_key(path):
    """Identity of a project: where its event log lives. A main checkout and its worktrees share one log (in the git
    common dir), so they are one project. Outside git, the directory itself."""
    return os.path.normcase(_git_common(path) or os.path.realpath(path))


def main_checkout(path):
    """The main checkout of a worktree (the folder holding the shared `.git`); `path` itself otherwise."""
    common = _git_common(path)
    if common and os.path.basename(common).lower() == ".git":
        return os.path.dirname(common)
    return path


def projects():
    """Registered repositories, as stored (normalised absolute paths). A missing or unreadable file is an empty list."""
    try:
        with open(registry_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    items = data.get("projects") if isinstance(data, dict) else None
    return [p for p in items if isinstance(p, str)] if isinstance(items, list) else []


def register(repo):
    """Add `repo`'s project (its main checkout, for a worktree) to the registry once. -> True when it was new.
    A corrupt registry is replaced. The write is atomic: a temp file in the same folder, then `os.replace`."""
    path = os.path.normpath(os.path.abspath(main_checkout(os.path.abspath(repo))))
    known = projects()
    if any(log_key(p) == log_key(path) for p in known):
        return False
    folder = os.path.dirname(registry_path())
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="projects.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"projects": known + [path]}, ensure_ascii=False, indent=1) + "\n")
        os.replace(tmp, registry_path())
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return True


def install(repo, only=None, out=print, resume_note=False, tool=tools.DEFAULT):
    spec = tools.install_spec(tool)
    if tool != tools.DEFAULT:
        skipped = sorted(set(only or [n[2] for n in HOOKS]) - set(spec["hooks"]))
        if skipped:
            out(f"[INSTALL] not under {tools.spec(tool)['label']} yet: {', '.join(skipped)}")
    merged = merge(read(repo, tool), only=only, resume_note=resume_note, tool=tool)
    write(repo, merged, tool)
    out(f"[INSTALL] {len(_names(merged))} hook(s) written to {settings_path(repo, tool)}")
    if spec["note"]:
        out(f"[INSTALL] {spec['note']}")
    try:
        register(repo)
    except OSError as e:
        out(f"[INSTALL] could not record the project in {registry_path()} ({e}); `calibrate --register` adds it later")
    return 0


def uninstall(repo, out=print, tool=tools.DEFAULT):
    s = read(repo, tool)
    n = strip(s)
    if not s.get("hooks"):
        s.pop("hooks", None)
    write(repo, s, tool)
    out(f"[UNINSTALL] {n} hook(s) removed from {settings_path(repo, tool)}")
    return 0


def installed(repo, tool=None):
    """Names of the IronPale hooks installed in this repository whose interpreter and script both exist: for `tool`,
    or (None) for any tool IronPale can install into."""
    names = set()
    for t in ([tool] if tool else [n for n in tools.TOOLS if (tools.TOOLS[n].get("install") or {}).get("settings")]):
        for groups in (read(repo, t).get("hooks") or {}).values():
            for group in groups:
                for h in group.get("hooks") or []:
                    cmd = (h.get("command") or "").replace("\\", "/")
                    if ours(cmd) and all(os.path.exists(part) for part in cmd.split('"')[1::2]):
                        names.add(hook_name(cmd))
    return names


def check(repo, out=print, tool=tools.DEFAULT):
    """Every installed IronPale hook must point at an interpreter and a script that exist."""
    missing, count = [], 0
    for event, groups in (read(repo, tool).get("hooks") or {}).items():
        for group in groups:
            for h in group.get("hooks") or []:
                cmd = (h.get("command") or "").replace("\\", "/")
                if not ours(cmd):
                    continue
                count += 1
                for part in cmd.split('"')[1::2]:
                    if not os.path.exists(part):
                        missing.append(f"{event}: {part}")
    for m in missing:
        out(f"[CHECK] MISSING {m}")
    out(f"[CHECK] {count} hook(s) installed, {len(missing)} broken path(s)")
    return 4 if missing or not count else 0
