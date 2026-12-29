# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Search the logs `run` kept, so an agent finds the lines it needs without reading long output whole.

`hook.py search QUERY [--repo R] [--last N] [--log NAME] [--limit K]` looks for QUERY as literal text (case ignored)
in the newest N run logs (DEFAULT_LAST) or in one named log, and prints each hit as `run:<log>:<line>  <text>`, newest
run first. That form is also how a report cites the line; receipts check it (see `receipts.lint_seen`).

A log is searched only when a sealed `run` event (the trusted reader, `C.events`) names it and the log's sha256 still
matches the one the event recorded. A log with no such event, or changed since the run, is not searched and is named
(`[SEARCH_SKIPPED]`), so nothing written around `run` ends up in what an agent cites.

There is no index. Every search reads and hashes each log anyway (that is the check above), so scanning the verified
lines costs little more, and an index kept in the state dir would be one more file an agent could edit to hide a
line from a reviewer. A search therefore writes nothing, and "no hits" is always an answer about the sealed logs themselves.
"""
import hashlib
import os
import re
import sys

from . import common as C
from .run import log_lines

DEFAULT_LAST = 20
DEFAULT_LIMIT = 20
MAX_HIT_CHARS = 300
MAX_CHARS = 8000
MAX_QUERY = 500
_NAME = re.compile(r"[\w][\w.-]*")


def valid_name(name):
    """A run log's file name: no folder part, no `..`."""
    return bool(name) and _NAME.fullmatch(name) is not None and ".." not in name


def runs_folder(root):
    return os.path.join(C.state_dir(root), "runs")


def sealed_runs(root):
    """-> {log name: (position, sealed run event)} from the trusted event log; the last event naming a log wins."""
    out = {}
    for i, e in enumerate(C.events(root)):
        if e.get("event") == "run" and isinstance(e.get("log"), str) and isinstance(e.get("sha256"), str):
            out[e["log"]] = (i, e)
    return out


def check_log(root, name, sealed=None, folder=None):
    """-> (problem, lines). `problem` is None when the log matches its sealed run event, else a short reason.
    `sealed` and `folder` save reading the event log and asking git again for each log."""
    if not valid_name(name):
        return "not a run log name", None
    try:
        with open(os.path.join(folder or runs_folder(root), name), "rb") as f:
            data = f.read()
    except OSError:
        return "no such run log", None
    sealed = sealed_runs(root) if sealed is None else sealed
    if name not in sealed:
        return "no sealed run event names it", None
    if hashlib.sha256(data).hexdigest() != sealed[name][1]["sha256"]:
        return "changed since the run", None
    return None, log_lines(data)


def _fold(text):
    return text.lower()


def _scan(lines, query):
    q = _fold(query)
    return [i for i, text in enumerate(lines, 1) if q in _fold(text)]


_BREAKS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")


def _one_line(text):
    """`text` as one printed line: a line break or control character in it (a command with a newline, a carriage
    return inside a log line) is written as an escape, so it cannot start a line that looks like a hit or a header."""
    return _BREAKS.sub(lambda m: m.group().encode("unicode_escape").decode("ascii"), text)


def _cut(text):
    text = _one_line(text.rstrip("\r"))
    return text if len(text) <= MAX_HIT_CHARS else text[:MAX_HIT_CHARS] + "…"


def search(repo, query, last=DEFAULT_LAST, log=None, limit=DEFAULT_LIMIT, out=print):
    """-> exit code: 0 with hits, 1 with none, 2 on a usage error. Reads logs and the event log; writes nothing."""
    if not query:
        out("[SEARCH] give the text to look for")
        return 2
    if len(query) > MAX_QUERY:
        out(f"[SEARCH] the text to look for is longer than {MAX_QUERY} characters; search for a part of it")
        return 2
    if log is not None and not valid_name(log):
        out(f"[SEARCH] `{log}` is not a run log name (a file name under the state dir's runs folder, no folders, "
            f"no `..`)")
        return 2
    root = C.toplevel(os.path.abspath(repo or "."))
    if not root:
        out("[SEARCH] not inside a repository: run logs live in its state dir")
        return 2
    folder = runs_folder(root)
    on_disk = sorted(f for f in os.listdir(folder) if f.endswith(".log")) if os.path.isdir(folder) else []
    names = [log] if log is not None else on_disk[-last:]
    sealed = sealed_runs(root)
    usable, notes = [], []
    for name in names:
        problem, lines = check_log(root, name, sealed, folder)
        if problem:
            notes.append(f"[SEARCH_SKIPPED] {name}: {problem}")
        else:
            usable.append((sealed[name][0], name, lines))
    usable.sort(reverse=True)                              # newest run first, by its sealed event
    hits = []
    for _pos, name, lines in usable:
        hits += [(name, n, lines[n - 1]) for n in _scan(lines, query)]
    for note in notes:
        out(note)
    if not hits:
        out(f"[SEARCH] no hits for {query!r} in {len(usable)} log(s)")
        return 1
    shown, used = [], 0
    for name, n, text in hits[:limit]:
        line = f"run:{name}:{n}  {_cut(text)}"
        if shown and used + len(line) + 1 > MAX_CHARS:
            break
        shown.append(line)
        used += len(line) + 1
    out(f"[SEARCH] {len(hits)} hit(s) for {query!r} in {len(usable)} log(s), newest run first")
    said = set()
    for (name, _n, _text), line in zip(hits, shown):
        if name not in said:                               # what produced this log, from its sealed event
            said.add(name)
            out(f"[SEARCH] {name} is the output of: {_one_line(str(sealed[name][1].get('command') or '(not recorded)'))[:200]}")
        out(line)
    if len(shown) < len(hits):
        why = f"--limit {limit}" if len(shown) == limit else f"{MAX_CHARS} characters"
        out(f"[SEARCH] {len(hits) - len(shown)} more hit(s) not shown (cut at {why}); narrow the query, or use --log "
            f"or --limit")
    return 0


USAGE = "usage: hook.py search QUERY [--repo DIR] [--last N] [--log NAME] [--limit K]"


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="hook.py search", usage=USAGE)
    ap.add_argument("query")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--last", type=int, default=DEFAULT_LAST)
    ap.add_argument("--log")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 2
    if a.last < 1 or a.limit < 1:
        print(f"[SEARCH] --last and --limit must be at least 1. {USAGE}", file=sys.stderr)
        return 2
    return search(a.repo, a.query, last=a.last, log=a.log, limit=a.limit)
