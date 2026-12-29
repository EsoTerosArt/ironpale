# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Who is running this IronPale command? Established by the runtime, not read from anything the caller writes.

The coordinator's commands (handoff, return, ship, verdict, close, lesson, trial ...) change the ticket record. Run
from a terminal, a person runs them. Run under Claude Code, only the main session may: when its own path guard (a
PreToolUse hook, which knows whether the call comes from a sub-agent) sees such a command, it issues a pass, a small
file sealed with the machine's seal key, good once for that command and ticket for PASS_TTL seconds. The command takes
the pass. A sub-agent's calls never get one, so a script an agent writes and runs finds no pass and is refused, however
the command is spelt.

Limits, stated so nobody leans on them: "under Claude Code" is read from the environment (CLAUDECODE) and the process
tree; a process started outside both (a scheduled task, WMI) looks like a person at a terminal. And a process that can
read the seal key can forge a pass. Both need an agent to set out to cheat, and both close for good only when agents
run as their own OS user."""
import json
import os
import secrets
import subprocess
import sys
import time

from . import common as C
from . import seal

PASS_TTL = 900          # a permission prompt can wait a while; the pass is single-use and names its command and ticket
GATED = {"handoff", "return", "ship", "verdict", "close", "lesson", "trial", "init", "install", "uninstall", "calibrate"}
GATED_FLAGS = {"domains": "--generate", "recover": "--settle", "vault": "--secure"}


def gated(name, words):
    return name in GATED or (name in GATED_FLAGS and GATED_FLAGS[name] in words)


def ticket_of(words):
    for i, w in enumerate(words):
        if w == "--ticket" and i + 1 < len(words):
            return words[i + 1]
        if w.startswith("--ticket="):
            return w.split("=", 1)[1]
    return ""


PREFIX = "pass-"


def _folder():
    return C.home()


def pass_files():
    try:
        return sorted(f for f in os.listdir(_folder()) if f.startswith(PREFIX) and f.endswith(".json"))
    except OSError:
        return []


def _body(name, ticket, expires, nonce):
    return f"{name}|{ticket}|{expires}|{nonce}"


def issue(command, now=None):
    """Main session's PreToolUse: one pass per gated IronPale command in `command`. -> number issued."""
    from .shell_guard import ironpale_calls
    calls = [(name, words) for name, words in ironpale_calls(command, strict=False) if name and gated(name, words)]
    k = seal.key() if calls else None
    if k is None:
        return 0
    n = 0
    for name, words in calls:
        os.makedirs(_folder(), exist_ok=True)
        expires, nonce, ticket = int((now or time.time()) + PASS_TTL), secrets.token_hex(8), ticket_of(words)
        record = {"name": name, "ticket": ticket, "expires": expires, "nonce": nonce,
                  "mac": seal.mac(k, "pass", _body(name, ticket, expires, nonce))}
        with open(os.path.join(_folder(), PREFIX + nonce + ".json"), "w", encoding="utf-8") as f:
            json.dump(record, f)
        n += 1
    return n


def take(name, ticket, now=None):
    """Use up a valid pass for this command and ticket. Expired and forged passes are deleted on the way."""
    k = seal.key(create=False)
    if k is None:
        return False
    now = now or time.time()
    for entry in pass_files():
        path = os.path.join(_folder(), entry)
        try:
            with open(path, encoding="utf-8") as f:
                p = json.load(f)
            good = p["mac"] == seal.mac(k, "pass", _body(p["name"], p["ticket"], p["expires"], p["nonce"]))
        except (OSError, ValueError, KeyError, TypeError):
            good, p = False, {}
        if not good or p.get("expires", 0) < now:
            _remove(path)
            continue
        if p["name"] == name and p["ticket"] == (ticket or ""):
            if _remove(path):                     # whoever removes it first used it
                return True
    return False


def _remove(path):
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def _ps_table(text):
    """`ps -axo pid=,ppid=,comm=` -> {pid: (parent pid, program name)}. macOS prints the program's whole path."""
    rows = (line.split(None, 2) for line in text.splitlines())
    return {int(r[0]): (int(r[1]), r[2].strip().rsplit("/", 1)[-1]) for r in rows
            if len(r) == 3 and r[0].isdigit() and r[1].isdigit()}


def _ancestors():
    """Executable names of this process's ancestors, best effort. [] when they cannot be read."""
    try:
        if os.name == "nt":
            import ctypes
            import ctypes.wintypes as wt

            class Entry(ctypes.Structure):
                _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                            ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                            ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)
            e = Entry()
            e.dwSize = ctypes.sizeof(e)
            procs, ok = {}, k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                procs[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
                ok = k32.Process32NextW(snap, ctypes.byref(e))
            k32.CloseHandle(snap)
        elif not os.path.isdir("/proc"):                       # macOS
            procs = _ps_table(subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True,
                                             errors="replace", timeout=5).stdout)
        else:
            procs = {}
            for pid in filter(str.isdigit, os.listdir("/proc")):
                try:
                    stat = open(f"/proc/{pid}/stat", encoding="utf-8").read()
                    name, rest = stat[stat.index("(") + 1:stat.rindex(")")], stat[stat.rindex(")") + 2:].split()
                    procs[int(pid)] = (int(rest[1]), name)
                except (OSError, ValueError, IndexError):
                    continue
    except Exception:  # noqa: BLE001 — no process table means no answer, not a crash
        return []
    names, pid, seen = [], os.getpid(), set()
    while pid in procs and pid not in seen:
        seen.add(pid)
        pid, name = procs[pid]
        names.append(name)
    return names[1:] if names else []


def under_claude():
    if os.environ.get("CLAUDECODE") == "1" or os.environ.get("CLAUDE_CODE_CHILD_SESSION") == "1":
        return True
    return any(n.lower().startswith("claude") for n in _ancestors())


def guarded(repo):
    """Is this repository one where the main session's path guard issues passes? Only there can a pass be asked for."""
    from . import install
    return "path-guard" in install.installed(repo, "claude") and "path-guard" in C.config(repo)["guards"]


def gate(name, argv, ticket, repo, out=None):
    """CLI entry: -> 0 to go on, 5 when the caller is not established. Sets C.CALLER for the events this command writes."""
    out = out or (lambda m: print(m, file=sys.stderr))
    if not gated(name, argv):
        return 0
    if not under_claude():
        C.CALLER = "human"
        return 0
    if not guarded(repo):
        C.CALLER = "unproven"     # no path guard here to issue passes; recorded as such
        return 0
    if take(name, ticket):
        C.CALLER = "coordinator"
        return 0
    out(f"[CALLER_UNPROVEN] `{name}` changes the ticket record. Under Claude Code only the main session runs it, written "
        f"out plainly so its path guard can see it (`{C.cli()} {name} --ticket ...`), or a person in a "
        f"terminal. A sub-agent, or a script, gets no pass. Nothing was changed.")
    return 5
