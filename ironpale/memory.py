# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Project memory: local, read-only, pulled on demand. No network, no model, no dependencies.

  recall "<question>" [--domain D] [--k 5]

It searches two kinds of text and always says where each hit comes from:
  - lessons and decisions in the knowledge files (only entries that have not been superseded);
  - paragraphs of the documents named by `memory_sources` in ironpale.json (for example `docs/*.md`).

Why pull instead of preload: a specialist starts with a small core (its own knowledge file) and asks for the rest when
a ticket needs it. That keeps every call short, and short focused context is also more reliable than long context.

Hallucination control: a hit is text someone wrote, not a verified fact. Each hit shows its source as `path:line`, and a
hit that cites a file which no longer exists is marked STALE so it is not trusted blindly.

Ranking is BM25 over words; lessons of the asking domain rank higher. `by_fingerprint` is an exact lookup used by the
spin breaker: a lesson recorded for a failure is shown to the next agent that hits the same failure.
"""
import math
import os
import re

from . import common as C
from . import learn, receipts

WORD = re.compile(r"\w{2,}", re.UNICODE)
PARAGRAPH_MAX = 1200
SHOW_MAX = 400


def words(text):
    return [w.lower() for w in WORD.findall(text or "")]


def documents(repo, cfg):
    """-> list of {"text", "source", "domain", "kind"}."""
    docs = [{"text": e["text"], "source": f"{e['source']} ({e['id']} · {e['kind']} · {e['date']})", "domain": e["domain"],
             "kind": e["kind"]} for e in learn.entries(repo)]
    files = [f for f in C.files(repo, cfg) if C.matches(f, cfg["memory_sources"])]
    for f in files:
        try:
            lines = open(os.path.join(repo, f), encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        start, block, header = 1, [], None

        def flush():
            if block:
                docs.append({"text": " ".join(block)[:PARAGRAPH_MAX], "source": f"{f}:{start}", "domain": None, "kind": "doc"})
                block.clear()
        for number, line in enumerate(lines + [""], 1):
            text = line.strip()
            if text.startswith("|"):
                # A table row is its own entry: decision boards and task lists are tables, and a whole table kept as
                # one paragraph is cut off and buries the row you are looking for. The header row gives it context.
                flush()
                if set(text) <= set("|-: "):
                    continue
                if header is None:
                    header = text
                    continue
                docs.append({"text": f"{header} {text}"[:PARAGRAPH_MAX], "source": f"{f}:{number}", "domain": None, "kind": "doc"})
                continue
            header = None
            if text:
                if not block:
                    start = number
                block.append(text)
            else:
                flush()
    return docs


def recall(repo, query, domain=None, k=5):
    """-> [(score, doc, stale)] best first. Empty when nothing shares a word with the query."""
    cfg = C.config(repo)
    docs = documents(repo, cfg)
    q = set(words(query))
    if not docs or not q:
        return []
    tokens = [words(d["text"]) for d in docs]
    avg = sum(len(t) for t in tokens) / len(tokens) or 1.0
    df = {w: sum(1 for t in tokens if w in t) for w in q}
    hits = []
    for d, t in zip(docs, tokens):
        score = 0.0
        for w in q:
            tf = t.count(w)
            if tf:
                idf = math.log(1 + (len(docs) - df[w] + 0.5) / (df[w] + 0.5))
                score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * len(t) / avg))
        if score > 0:
            if domain and d["domain"] == domain:
                score *= 1.5
            hits.append((score, d))
    hits.sort(key=lambda h: -h[0])
    return [(round(s, 2), d, bool(receipts.lint(d["text"], repo)[1])) for s, d in hits[:k]]


def by_fingerprint(repo, fingerprint):
    return [e for e in learn.entries(repo) if fingerprint and e.get("fp") == fingerprint]


def show(repo, query, domain=None, k=5, out=print):
    hits = recall(repo, query, domain, k)
    if not hits:
        out("[RECALL] nothing in project memory matches. That is an answer too: do not invent one; read the code or "
            "write `unmeasured`.")
        return 0
    for score, d, stale in hits:
        text = d["text"] if len(d["text"]) <= SHOW_MAX else d["text"][:SHOW_MAX] + "…"
        out(f"- {text}\n  source: {d['source']}" + ("  · STALE: cites a file that no longer exists" if stale else ""))
    out("[RECALL] these are notes people wrote, not verified facts. Check the code before relying on one, and cite the "
        "file you read.")
    return 0
