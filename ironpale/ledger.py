# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Request ledger (Stop hook, main session). The mechanical answer to "sorry, I missed that".

When several requests arrive in one turn, especially messages sent while work is in progress, one of them tends to be
dropped silently. This hook counts the user requests since the last pass: normal messages and queued ones
(`attachment` of type `queued_command`). If there are at least `ledger_min_requests`, the final message must contain a
"Request ledger" heading with one line per request (done / deferred: why / not done: why); otherwise the turn does not
end (exit 2, once) and the requests are listed.

It checks that every request is accounted for, not that the account is true. The first time it sees a session it does
not count history: it reads only the tail of the transcript and starts from the last turn.
"""
import json
import os
import re

from . import common as C

HEADING = re.compile(r"request ledger", re.I)
ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)]|\|(?!\s*-))", re.M)
FIRST_READ = 4 * 1024 * 1024


def _text(content):
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")


def is_request(text):
    t = (text or "").strip()
    return bool(t) and not t.startswith("<") and "<task-notification>" not in t


def _user_text(record):
    """Text of a real user message, or None (tool results and meta lines are not requests)."""
    m = record.get("message") or {}
    if record.get("type") != "user" or m.get("role") != "user" or record.get("isMeta"):
        return None
    content = m.get("content")
    if isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content):
        return None
    return _text(content)


def scan(lines):
    """Transcript lines -> (requests in order, de-duplicated; last assistant text)."""
    requests, seen, last = [], set(), None
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        text = _user_text(d)
        if text is None and d.get("type") == "attachment" and (d.get("attachment") or {}).get("type") == "queued_command":
            text = _text((d.get("attachment") or {}).get("prompt"))
        if text is None:
            m = d.get("message") or {}
            if m.get("role") == "assistant" and _text(m.get("content")).strip():
                last = _text(m.get("content"))
            continue
        if is_request(text):
            key = re.sub(r"\s+", " ", text.strip().lower())
            if key not in seen:
                seen.add(key)
                requests.append(text.strip())
    return requests, last


def starts_turn(line):
    try:
        return is_request(_user_text(json.loads(line)))
    except ValueError:
        return False


def turn_lines(path, state_path):
    """-> (lines of this turn or None, new offset)."""
    size = os.path.getsize(path)
    try:
        offset = json.load(open(state_path, encoding="utf-8")).get("offset")
    except (OSError, ValueError):
        offset = None
    with open(path, "rb") as f:
        if isinstance(offset, int) and 0 <= offset <= size:
            f.seek(offset)
            return f.read().decode("utf-8", errors="replace").splitlines(), f.tell()
        start = max(0, size - FIRST_READ)
        f.seek(start)
        lines = f.read().decode("utf-8", errors="replace").splitlines()
        end = f.tell()
    if start:
        lines = lines[1:]
    for i in range(len(lines) - 1, -1, -1):
        if starts_turn(lines[i]):
            return lines[i:], end
    return (lines if not start else None), end


def complete(last, n):
    m = HEADING.search(last or "")
    return bool(m) and len(ITEM.findall(last[m.start():])) >= n


def stop(data):
    path = data.get("transcript_path")
    if not path or not os.path.isfile(path):
        return 0, ""
    root = C.toplevel(data.get("cwd") or os.getcwd())
    minimum = C.config(root)["ledger_min_requests"] if root else C.DEFAULTS["ledger_min_requests"]
    state_path = (path[:-6] if path.endswith(".jsonl") else path) + "_ironpale_ledger.json"
    lines, offset = turn_lines(path, state_path)
    requests, last = scan(lines or [])
    if isinstance(data.get("last_assistant_message"), str):     # the transcript may not hold the final message yet
        last = data["last_assistant_message"]
    if len(requests) < minimum or complete(last, len(requests)) or data.get("stop_hook_active"):
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"offset": offset}, f)
        return 0, ""
    listing = "\n".join(f"{i}. {r[:90]}{'…' if len(r) > 90 else ''}" for i, r in enumerate(requests, 1))
    return 2, (f"[REQUEST_LEDGER] {len(requests)} user requests arrived in this turn and the final message does not "
               f"account for all of them:\n{listing}\nAdd a \"Request ledger\" heading to your final message with ONE line "
               f"per request: done / deferred: <why> / not done: <why>. No request may be dropped silently.")
