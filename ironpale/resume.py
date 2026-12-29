# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Where the work stands, from the sealed record: for a session that lost its context (a compaction, a resumed session).

  hook.py resume [--repo R]    print the block
  resume-note                  SessionStart hook: prints the same block after a compaction or a resume, nothing else

The block is built from the event log as the seal vouches for it (`seal.trusted_state`), so a line appended around
IronPale does not appear in it. It summarizes IronPale's events for this project, not the conversation: what was
said and decided in the session is not in it. It holds, newest first:

  - open tickets (handed off, not yet shipped or closed): state, attempt, worktree, and the last trial and review of
    the current attempt;
  - the last few returns: ticket, status, reason, note;
  - the newest lessons: id, group, kind, ticket and the start of the text. The lesson event is sealed; its text comes
    from the knowledge file, which only `lesson add` writes (agents cannot: it is a human-only path).

Every value is forced onto one line (line breaks and control characters escaped) and cut, so text inside an event
cannot start a line of its own; the whole block is at most MAX_CHARS characters. Reading writes nothing.
"""
import os
import sys
import unicodedata

from . import common as C
from . import seal

MAX_CHARS = 2000
VALUE_CHARS = 120
SHORT_CHARS = 60
OPEN_SHOWN = 6
RETURNS_SHOWN = 5
LESSONS_SHOWN = 3
ENDED = ("shipped", "closed", "accepted", "rejected")
NOTE_SOURCES = ("compact", "resume")         # SessionStart sources after which the context lost the work's state
_NAMED = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def one_line(value, cut=VALUE_CHARS, keep_end=False):
    """`value` as text on one line: line breaks, control, format and separator characters escaped; then cut to `cut`
    characters (from the front with `keep_end`, for paths whose end is what tells them apart)."""
    text = "-" if value is None or value == "" else str(value)
    out = []
    for ch in text:
        if ch in _NAMED:
            out.append(_NAMED[ch])
        elif unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"):
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    s = "".join(out)
    if len(s) <= cut:
        return s
    return "..." + s[-(cut - 3):] if keep_end else s[:cut - 3] + "..."


def _folder(root):
    """The state folder, without creating it (reading must not leave a folder behind)."""
    if C.is_git(root):
        return os.path.join(C.git_dir(root, common=True), "ironpale")
    return os.path.join(root, ".ironpale", "state")


def _trusted(root):
    folder = _folder(root)
    if not os.path.isdir(folder):
        return [], True
    return seal.trusted_state(folder)


def summarize(records):
    """-> (tickets not yet shipped or closed, newest handoff first; returns, newest first; lesson events, newest first)."""
    tickets, returns, lessons = {}, [], []
    for e in records:
        kind, t = e.get("event"), e.get("ticket")
        if kind == "lesson" and e.get("id"):
            lessons.append(e)
        if kind == "return" and t:
            returns.append(e)
        if not t:
            continue
        key = str(t)
        if kind == "handoff":
            tickets.pop(key, None)                 # re-insert: dict order is then the order of the last handoff
            tickets[key] = {"ticket": t, "state": "open", "attempt": e.get("attempt") or 1,
                            "worktree": e.get("worktree"), "trial": None, "review": None}
            continue
        cur = tickets.get(key)
        if cur is None:
            continue
        if kind == "trial":
            cur["trial"] = f"rc {e.get('rc')}" + (f" {e['reason']}" if e.get("reason") else "")
        elif kind == "review":
            cur["review"] = e.get("verdict")
        elif kind == "return":
            cur["state"] = "unshipped" if e.get("status") == "verified" else f"returned {e.get('status')}"
        elif kind == "ship":
            cur["state"] = "shipped"
        elif kind == "verdict":
            cur["state"] = "accepted" if e.get("accepted") else "rejected"
        elif kind == "close":
            cur["state"] = "closed"
    still = [v for v in reversed(list(tickets.values())) if v["state"] not in ENDED]
    return still, list(reversed(returns)), list(reversed(lessons))


def _lesson_texts(root):
    """{(group, id): text} from the knowledge files; empty when they cannot be read."""
    try:
        from . import learn
        return {(e["domain"], e["id"]): e["text"] for e in learn.read_all(root)}
    except Exception:  # noqa: BLE001 — the text is a courtesy; the sealed event is shown without it
        return {}


class _Fit:
    """Lines joined by newlines, never more than MAX_CHARS characters in all."""

    def __init__(self):
        self.lines = []

    def size_with(self, line):
        return sum(len(x) + 1 for x in self.lines) + len(line)

    def add(self, line):
        if self.size_with(line) > MAX_CHARS:
            return False
        self.lines.append(line)
        return True

    def section(self, title, items, shown):
        if not self.add(title):
            return
        if not items:
            self.add("  none")
            return
        for n, line in enumerate(items[:shown]):
            if not self.add(line):
                self.add(f"  (+{len(items) - n} more not shown)")
                return
        if len(items) > shown:
            self.add(f"  (+{len(items) - shown} more not shown)")

    def text(self):
        return "\n".join(self.lines)


def block(root):
    """The resume block for the project at `root` (at most MAX_CHARS characters, every line one line)."""
    records, intact = _trusted(root)
    still, returns, lessons = summarize(records)
    warning = ("[RESUME] WARNING: the event log is not intact (cut short, or a line was changed or removed); only what "
               "the seal still vouches for is shown. Run `hook.py audit`.")
    fit = _Fit()
    if not (still or returns or lessons):
        fit.add("[RESUME] Nothing in IronPale's sealed record of this project yet: no tickets, returns or lessons.")
        if not intact:
            fit.add(warning)
        return fit.text()
    fit.add("[RESUME] IronPale's sealed record of this project: a summary of logged events, not of the conversation.")
    if not intact:
        fit.add(warning)
    v = one_line
    fit.section("open tickets (handed off, not shipped or closed), newest first:", [
        f"  {v(t['ticket'], SHORT_CHARS)} · {v(t['state'], SHORT_CHARS)} · attempt {v(t['attempt'], 12)} · worktree "
        f"{v(str(t['worktree'] or '').replace(chr(92), '/'), keep_end=True)} · trial {v(t['trial'], SHORT_CHARS)} · "
        f"review {v(t['review'], SHORT_CHARS)}" for t in still], OPEN_SHOWN)
    fit.section("last returns, newest first:", [
        f"  {v(e.get('ticket'), SHORT_CHARS)} · {v(e.get('status'), SHORT_CHARS)} · reason {v(e.get('reason'), SHORT_CHARS)}"
        f" · note {v(e.get('note'))}" for e in returns], RETURNS_SHOWN)
    texts = _lesson_texts(root) if lessons else {}
    fit.section("newest lessons (text from the knowledge file):", [
        f"  {v(e.get('id'), 20)} · {v(e.get('domain'), SHORT_CHARS)} · {v(e.get('kind'), 20)} · "
        f"{v(e.get('ticket'), SHORT_CHARS)} · {v(texts.get((e.get('domain'), e.get('id'))))}"
        for e in lessons], LESSONS_SHOWN)
    return fit.text()


def show(root, out=print):
    out(block(root))
    return 0


def note():
    """SessionStart hook. After a compaction or a resume, print the block (Claude Code adds it to the context); on any
    other source, on input it cannot read, outside a repository, or on any failure: nothing. Always exit 0: a note
    that cannot be made must not stop a session from starting."""
    try:
        data = C.hook_input()
        if not isinstance(data, dict) or data.get("source") not in NOTE_SOURCES:
            return 0
        root = C.toplevel(data.get("cwd") or os.getcwd())
        if not root:
            return 0
        text = block(root)
    except Exception:  # noqa: BLE001 — see above
        return 0
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass
    return 0
