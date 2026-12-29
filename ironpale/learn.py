# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Learning loop: a mistake becomes an entry the specialist reads at the start of its next ticket.

  lesson add --domain D --text "..." [--ticket T] [--kind lesson|rule-leak|decision]
             [--supersedes L-0003] [--from-ticket T | --fingerprint FP]

An entry is one line in the domain's knowledge file:

    - [L-0007 · 2026-01-15 · PAY-12 · rule-leak · fp:9a1c...] Unsigned is not approved: check signatures >= 3 ...

Rules that keep this memory honest and cheap:
  - Entries are appended by this command only. Agents cannot write the knowledge directory (it is a human-only path),
    so an agent cannot plant a "lesson" (memory poisoning) or rewrite one.
  - Entries are never edited. To change one, add a new entry that `--supersedes` it; the old one stays in the file as
    history and stops being served. Rewriting a whole memory file is how detail gets lost.
  - A lesson that cites a file must cite one that exists (receipt check), and may not contain a stored key value.
  - One line, capped in length. A lesson is a rule to apply, not a story.
  - `--from-ticket` attaches the failure fingerprint of that ticket's last spin, so the next agent that hits the exact
    same failure is shown this lesson by the spin breaker, at no token cost.
"""
import os
import re
import time

from . import common as C
from . import domains, receipts, vault

KINDS = ("lesson", "rule-leak", "decision")
ENTRY = re.compile(r"^- \[(L-\d{4}) · (\d{4}-\d{2}-\d{2}) · ([^\]·]*?) · ([a-z-]+)(?: · fp:([0-9a-f]+))?"
                   r"(?: · supersedes (L-\d{4}))?\] (.*)$")
SHARED = "shared"         # lessons that belong to no single domain


def names(cfg):
    return sorted(set(domains.table(cfg)) | set(cfg.get("lesson_groups") or [])) + [SHARED]


def read(repo, domain, cfg=None):
    cfg = cfg or C.config(repo)
    path = domains.knowledge_path(repo, domain, cfg)
    out = []
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return out
    for number, line in enumerate(lines, 1):
        m = ENTRY.match(line)
        if m:
            out.append({"id": m.group(1), "date": m.group(2), "ticket": m.group(3).strip(), "kind": m.group(4),
                        "fp": m.group(5), "supersedes": m.group(6), "text": m.group(7), "domain": domain,
                        "source": f"{os.path.relpath(path, repo).replace(os.sep, '/')}:{number}"})
    return out


def entries(repo, domain=None, active_only=True):
    cfg = C.config(repo)
    found = [e for d in ([domain] if domain else names(cfg)) for e in read(repo, d, cfg)]
    if active_only:
        replaced = {e["supersedes"] for e in read_all(repo, cfg) if e["supersedes"]}
        found = [e for e in found if e["id"] not in replaced]
    return found


def read_all(repo, cfg=None):
    cfg = cfg or C.config(repo)
    return [e for d in names(cfg) for e in read(repo, d, cfg)]


def last_fingerprint(repo, ticket):
    for e in reversed(C.events(repo)):
        if e.get("event") == "spin" and e.get("ticket") == ticket and e.get("fp"):
            return e["fp"]
    return None


def add(repo, domain, text, ticket="", kind="lesson", fingerprint=None, supersedes=None, from_ticket=None, out=print):
    cfg = C.config(repo)
    text = " ".join((text or "").split())
    if domain not in names(cfg):
        out(f"[LESSON] unknown domain `{domain}`; known: {names(cfg)}")
        return 3
    if kind not in KINDS:
        out(f"[LESSON] kind must be one of {KINDS}")
        return 3
    if not 20 <= len(text) <= cfg["lesson_max_chars"]:
        out(f"[LESSON] a lesson is one rule in 20 to {cfg['lesson_max_chars']} characters (this one has {len(text)})")
        return 3
    if vault.contains_secret(text):
        out("[LESSON] the text contains a stored key value; not written")
        return 3
    total, bad = receipts.lint(text, repo)
    if bad:
        out(f"[LESSON] it cites something that does not exist in the repository: {bad}. Fix the reference; memory must "
            f"not hold invented facts.")
        return 3
    everything = read_all(repo, cfg)
    if supersedes and supersedes not in {e["id"] for e in everything}:
        out(f"[LESSON] {supersedes} does not exist, so it cannot be superseded")
        return 3
    if from_ticket and not fingerprint:
        fingerprint = last_fingerprint(repo, from_ticket)
        ticket = ticket or from_ticket
    number = max([int(e["id"][2:]) for e in everything] or [0]) + 1
    head = f"L-{number:04d} · {time.strftime('%Y-%m-%d')} · {ticket or '-'} · {kind}"
    head += (f" · fp:{fingerprint}" if fingerprint else "") + (f" · supersedes {supersedes}" if supersedes else "")
    path = domains.knowledge_path(repo, domain, cfg)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        if new:
            f.write(domains.KNOWLEDGE_HEADER.format(name=domain))
        f.write(f"- [{head}] {text}\n")
    C.log_event(repo, event="lesson", ticket=ticket or None, domain=domain, kind=kind, id=f"L-{number:04d}")
    out(f"[LESSON] L-{number:04d} added to {domain}" + (f" · linked to failure {fingerprint}" if fingerprint else ""))
    size = os.path.getsize(path)
    if size > cfg["knowledge_budget_bytes"]:
        out(f"[LESSON] note: {domain}'s knowledge file is now {size} bytes, over the {cfg['knowledge_budget_bytes']} "
            f"budget. Supersede or retire old entries.")
    return 0
