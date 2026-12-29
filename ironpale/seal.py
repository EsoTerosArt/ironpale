# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Sealed event log. Every event IronPale writes carries a seal: an HMAC of the previous event's seal and this event's
text, keyed by a machine secret that only IronPale reads (`~/.ironpale/seal.key`, a key file the guards keep tools
away from). `hook.py audit` replays the chain. An event changed, removed, inserted or written around IronPale breaks it,
and so does cutting lines off the end (the head file holds the last seal and the count, sealed too).

Readers that decide something read only what the seal vouches for (`records`, behind `common.events`): once sealing
began, a line without a valid seal (appended by a shell, edited, moved, copied) is passed over; lines from before
sealing began still count. `audit` reads every line and reports them.

What it does not do: stop a process that can read the seal key from writing a well-sealed false event. The key is a
file of the same user the agents run as; until agents run under their own account (an OS boundary), the seal makes
tampering visible and deliberate, not impossible."""
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from . import common as C

HEAD = "seal.head"
LOCK = "events.lock"
KEY_NAME = "IRONPALE_SEAL_KEY"
_SUFFIX = re.compile(r', "seal": "([0-9a-f]{32})"\}$')


def key_path():
    return os.path.join(C.home(), "seal.key")


def key(create=True):
    """The machine's seal key as bytes, made on first use. None when it can neither be read nor made."""
    path = key_path()
    for _ in range(2):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    name, _sep, value = line.strip().partition("=")
                    if name == KEY_NAME and len(value) >= 32:
                        return value.encode("ascii")
            return None                                   # a file without a usable key is not overwritten
        except OSError:
            pass
        if not create:
            return None
        try:
            os.makedirs(C.home(), exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue                                      # another process made it first: read theirs
        except OSError:
            return None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"# IronPale seal key: signs the event log. Never share it, never commit it.\n"
                    f"{KEY_NAME}={secrets.token_hex(32)}\n")
    return None


def mac(k, prev, body):
    return hmac.new(k, (prev + "\n" + body).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _head_mac(k, n, last, start=None):
    """The head's own seal. A head that records where the chain starts is sealed with that record, under a label of its
    own: taking the record off does not leave an older IronPale's head (which would let older lines in), but a head
    no key sealed."""
    if start is None:
        return mac(k, "head", f"{n}:{last}")
    return mac(k, "head2", f"{n}:{last}:{start['start']}:{start['before']}:{start['legacy']}")


_START_FIELDS = ("start", "before", "legacy")


def _start_of(head):
    """The start record as the head states it (unchecked), or None when the head has none."""
    if not any(f in head for f in _START_FIELDS):
        return None
    return {"start": str(head.get("start") or ""), "before": head.get("before"), "legacy": str(head.get("legacy") or "")}


def read_head(folder):
    try:
        with open(os.path.join(folder, HEAD), encoding="utf-8") as f:
            head = json.load(f)
        return head if isinstance(head, dict) else None
    except (OSError, ValueError):
        return None


class _Lock:
    """Short exclusive lock around read-head / append / write-head, so parallel hooks extend one chain. A lock left by
    a dead process is taken over after `stale` seconds; past `wait` the event is written anyway (an event is never
    lost to a lock), and `audit` will show the fork."""

    def __init__(self, folder, wait=3.0, stale=10.0):
        self.path, self.wait, self.stale, self.fd = os.path.join(folder, LOCK), wait, stale, None

    def __enter__(self):
        end = time.time() + self.wait
        while True:
            try:
                self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                return self
            except (FileExistsError, PermissionError):   # Windows: a lock file being deleted gives PermissionError
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.remove(self.path)
                        continue
                except OSError:
                    pass
                if time.time() > end:
                    return self
                time.sleep(0.005)
            except OSError:
                return self                              # no lock to be had here: write the event anyway

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
            try:
                os.remove(self.path)
            except OSError:
                pass


def append(folder, record):
    """Write one event line, sealed when the key is available. Never raises for want of a key."""
    path = os.path.join(folder, "events.jsonl")
    body = json.dumps(record, ensure_ascii=False)
    k = key()
    if k is None:
        _write(path, body + "\n")
        return
    with _Lock(folder):
        head = read_head(folder) or {}
        prev, n = str(head.get("seal") or ""), int(head.get("n") or 0)
        start = _chain_start(k, path, head, prev)
        seal = mac(k, prev, body)
        _write(path, body[:-1] + f', "seal": "{seal}"}}\n')
        tmp = os.path.join(folder, f"{HEAD}.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"n": n + 1, "seal": seal, "mac": _head_mac(k, n + 1, seal, start), **start}, f)
        for _ in range(200):                      # Windows refuses the replace while a reader has the head open
            try:
                os.replace(tmp, os.path.join(folder, HEAD))
                break
            except PermissionError:
                time.sleep(0.01)


def _lines(path):
    """The log's lines. Split on newlines only: an event's text may hold U+2028 and the like, which `splitlines` would
    cut, breaking the line (and the chain behind it) for every reader. A byte that is not UTF-8 is replaced: its line no
    longer matches its seal, so it is passed over and `audit` names it, instead of stopping every reader."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _digest(lines):
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:32]


def _head_ok(k, head):
    if not head:
        return False
    start = _start_of(head)
    if start is not None and not isinstance(start["before"], int):
        return False
    return hmac.compare_digest(str(head.get("mac")), _head_mac(k, head.get("n"), head.get("seal"), start))


def _start_ok(k, head):
    """The head's record of where the verified chain starts, when it is there and sealed. -> dict or None."""
    if not _head_ok(k, head):
        return None
    return _start_of(head)


def _chain_start(k, path, head, prev):
    """Where the chain in this log file starts, kept in the head next to the last seal: the seal its first sealed line
    follows (`start`), how many older lines come before it (`before`) and their digest (`legacy`, "" when they cannot
    be vouched for). Carried over from the head while the file grows; taken anew when the file starts over (deleted,
    emptied: the head keeps its last seal, so the new first line follows that), when sealing begins, and when the head
    has no such record yet (written by an older IronPale), or one this key did not seal."""
    def made(start, before, legacy):
        return {"start": start, "before": before, "legacy": legacy}
    kept = _start_ok(k, head)
    try:
        empty = os.path.getsize(path) == 0
    except OSError:
        empty = True
    if empty:
        return made(prev, 0, _digest([]))
    if kept:
        return kept
    lines = _lines(path)
    if _head_ok(k, head) or not any(_SUFFIX.search(line) for line in lines):
        # Sealing begins here, or the head was written by an older IronPale (one with a start record is sealed with
        # it, so a head stripped of it is not taken for an older one): what is in the log now was read as it stood
        # until today, and still is. Only what comes after must be sealed.
        return made(prev, len(lines), _digest(lines))
    # Sealed lines and no head this key sealed (a head removed or changed, a lost key): nothing before can be checked,
    # and taking it as old would let a line written around IronPale in. Only what follows counts.
    return made(prev, len(lines), "")


RECENT = 8      # a line may follow any of the last few trusted seals: two writers past a timed-out lock fork the chain


def _verified(k, head, lines):
    """-> (records, intact). See `records` and `trusted_state`."""
    known = _start_ok(k, head)
    if known:
        before = known["before"]
        old = lines[:before] if known["legacy"] and hmac.compare_digest(_digest(lines[:before]), known["legacy"]) else []
        rest, seals = lines[before:], [known["start"]]
    else:                   # no record of the start (a log never sealed, an older head): as `audit` reads it
        first = next((i for i, line in enumerate(lines) if _SUFFIX.search(line)), len(lines))
        old = lines[:first] if _head_ok(k, head) or first == len(lines) else []
        rest, seals = lines[first:], [""]
    out = _parse_all(old)
    seen = set()
    for line in rest:
        m = _SUFFIX.search(line)
        if not m or m.group(1) in seen:
            continue                                   # unsealed after sealing began, or a copy of a line already read
        body = line[:m.start()] + "}"
        if any(hmac.compare_digest(mac(k, p, body), m.group(1)) for p in reversed(seals[-RECENT:])):
            seen.add(m.group(1))
            seals.append(m.group(1))
            out.extend(_parse_all([line]))
    if not head:
        intact = not any(_SUFFIX.search(line) for line in lines)
    else:
        intact = _head_ok(k, head) and str(head.get("seal")) in seen
    return out, intact


def records(folder, trusted=True):
    """The event log as records. `trusted=False`: every line that parses (audit, diagnostics).

    Trusted (what every reader that decides something uses): without a seal key and with no sign that sealing began,
    every line, as before sealing existed. Once it began, lines from before it count (as long as they are the ones the
    head recorded), and after it a line counts only if its seal is valid and follows a line already counted: one
    appended without the key, edited, moved or copied is passed over, and the lines IronPale wrote after it still
    count (they follow the last good seal). What is read is therefore always a run of real events in their real order,
    possibly cut short. Without the key once sealing began, only the lines from before it."""
    if not trusted:
        return _parse_all(_lines(os.path.join(folder, "events.jsonl")))
    return trusted_state(folder)[0]


def _parse_all(lines):
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def trusted_state(folder):
    """-> (trusted records, intact). `intact`: the trusted run reaches the last event the head recorded; False when
    events were cut off the end, or one was changed or removed and those after it are no longer read."""
    k = key(create=False)
    head = read_head(folder)            # before the lines: a line written meanwhile then follows the head it read
    lines = _lines(os.path.join(folder, "events.jsonl"))
    if k is None:
        first = next((i for i, line in enumerate(lines) if _SUFFIX.search(line)), len(lines))
        if head is None and first == len(lines):
            return _parse_all(lines), True
        return _parse_all(lines[:first]), False           # sealing began and the key is gone: nothing after it is checked
    return _verified(k, head, lines)


def _write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def audit(folder):
    """Replay the chain. -> {"sealed", "before", "problems": [str]}. Lines from before sealing began are counted, not
    judged; after the first sealed line every line must be sealed and follow the one before it."""
    k = key(create=False)
    out = {"sealed": 0, "before": 0, "problems": []}
    lines = _lines(os.path.join(folder, "events.jsonl"))
    if k is None:
        if any(_SUFFIX.search(line) for line in lines) or read_head(folder):
            out["problems"].append(f"no seal key at {key_path()}: sealed events cannot be checked (a missing key is "
                                   f"itself a sign of tampering, or of a new machine)")
        out["before"] = sum(1 for line in lines if not _SUFFIX.search(line))
        return out
    prev, started = "", False
    for i, line in enumerate(lines, 1):
        m = _SUFFIX.search(line)
        if not m:
            if started:
                out["problems"].append(f"line {i}: not sealed (written around IronPale, or edited)")
            else:
                out["before"] += 1
            continue
        started = True
        body = line[:m.start()] + "}"
        if mac(k, prev, body) != m.group(1):
            out["problems"].append(f"line {i}: the seal does not match (this line, or one before it, was changed, "
                                   f"removed or inserted)")
        prev = m.group(1)
        out["sealed"] += 1
    head = read_head(folder)
    if head is None:
        if started:
            out["problems"].append("the head file is missing: lines may have been cut off the end")
    elif not _head_ok(k, head):
        out["problems"].append("the head file was changed")
    elif head.get("n") != out["sealed"] or head.get("seal") != prev:
        out["problems"].append(f"the head says {head.get('n')} sealed event(s) ending in {str(head.get('seal'))[:8]}; "
                               f"the log has {out['sealed']} ending in {prev[:8] or '-'}: lines were cut off or added "
                               f"at the end")
    return out


def report(root, out=print):
    """`hook.py audit`: exit 0 when the chain holds, 3 when it does not."""
    r = audit(C.state_dir(root))
    for p in r["problems"]:
        out(f"[AUDIT_BROKEN] {p}")
    if not r["problems"]:
        out(f"[AUDIT] {r['sealed']} sealed event(s), chain intact" +
            (f"; {r['before']} older line(s) from before sealing began" if r["before"] else ""))
    return 3 if r["problems"] else 0
