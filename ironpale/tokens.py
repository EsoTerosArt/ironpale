# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Token accounting per agent type, read from Claude Code's own transcripts. Costs no tokens.

  tokens [--days 7]

For each agent type it shows runs, input tokens (fresh, cache writes, cache reads), output tokens, and the share of
input that came from cache. Use it to see which agent is expensive and whether the cache is working: a low cache share
on an agent that runs often usually means something volatile sits early in its prompt.

Reads only sub-agent transcripts (the main session's transcript can be hundreds of megabytes). The location and layout
of transcripts belong to Claude Code and may change; when nothing is found this says so rather than printing zeros.
"""
import glob
import json
import os
import re
import time


def claude_home():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def project_dir(repo):
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(repo))
    for candidate in (slug, slug[0].lower() + slug[1:], slug[0].upper() + slug[1:]):
        path = os.path.join(claude_home(), "projects", candidate)
        if os.path.isdir(path):
            return path
    return None


def usage(repo, days=7, now=None):
    """-> {agent type: {"runs", "input", "cache_write", "cache_read", "output"}} or None when no transcripts exist."""
    root = project_dir(repo)
    if not root:
        return None
    now = time.time() if now is None else now
    out = {}
    for meta_path in glob.glob(os.path.join(root, "*", "subagents", "*.meta.json")):
        transcript = meta_path[:-len(".meta.json")] + ".jsonl"
        try:
            if now - os.path.getmtime(transcript) > days * 86400:
                continue
            agent = json.load(open(meta_path, encoding="utf-8")).get("agentType") or "?"
            lines = open(transcript, encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        row = out.setdefault(agent, {"runs": 0, "input": 0, "cache_write": 0, "cache_read": 0, "output": 0})
        row["runs"] += 1
        seen = set()
        with lines:
            for line in lines:
                try:
                    m = json.loads(line).get("message") or {}
                except ValueError:
                    continue
                if m.get("role") != "assistant" or m.get("id") in seen:
                    continue
                seen.add(m.get("id"))
                u = m.get("usage") or {}
                row["input"] += u.get("input_tokens") or 0
                row["cache_write"] += u.get("cache_creation_input_tokens") or 0
                row["cache_read"] += u.get("cache_read_input_tokens") or 0
                row["output"] += u.get("output_tokens") or 0
    return out


def _text_len(content):
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(x.get("text") or "") for x in content if isinstance(x, dict))
    return 0


def by_tool(repo, days=7, now=None):
    """-> {tool: {"calls", "chars", "rereads", "reread_chars"}} or None when no transcripts exist.

    What each tool put into sub-agents' context, from the tool results in their transcripts. A re-read is a Read of a
    file the same run had already read with the same offset and limit: its result was in context already, so its size
    is the part a cache of file outlines could save. Sizes are characters; about four make a token."""
    root = project_dir(repo)
    if not root:
        return None
    now = time.time() if now is None else now
    out = {}
    for transcript in glob.glob(os.path.join(root, "*", "subagents", "*.jsonl")):
        try:
            if now - os.path.getmtime(transcript) > days * 86400:
                continue
            lines = open(transcript, encoding="utf-8", errors="replace")
        except OSError:
            continue
        calls, read_keys, seen_reads = {}, {}, set()
        with lines:
            for line in lines:
                try:
                    m = json.loads(line).get("message") or {}
                except ValueError:
                    continue
                content = m.get("content")
                if not isinstance(content, list):
                    continue
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "tool_use":
                        calls[item.get("id")] = item.get("name") or "?"
                        if item.get("name") == "Read":
                            i = item.get("input") or {}
                            read_keys[item.get("id")] = (i.get("file_path"), i.get("offset"), i.get("limit"))
                    elif item.get("type") == "tool_result":
                        tid = item.get("tool_use_id")
                        row = out.setdefault(calls.get(tid, "?"), {"calls": 0, "chars": 0, "rereads": 0, "reread_chars": 0})
                        size = _text_len(item.get("content"))
                        row["calls"] += 1
                        row["chars"] += size
                        key = read_keys.get(tid)
                        if key and key[0]:
                            if key in seen_reads:
                                row["rereads"] += 1
                                row["reread_chars"] += size
                            seen_reads.add(key)
    return out


def report_by_tool(repo, days=7, out=print):
    data = by_tool(repo, days)
    if data is None:
        out(f"[TOKENS] no Claude Code transcripts found for this repository under {claude_home()}")
        return 0
    if not data:
        out(f"[TOKENS] no sub-agent tool results in the last {days} day(s)")
        return 0
    total = sum(r["chars"] for r in data.values()) or 1
    out(f"what tools put into sub-agents' context, last {days} day(s)   (k tok = thousand tokens, estimated as chars/4)")
    out(f"{'tool':22} {'calls':>6} {'k tok':>9} {'share':>6} {'re-reads':>9} {'re-read k tok':>14}")
    for tool, r in sorted(data.items(), key=lambda kv: -kv[1]["chars"]):
        out(f"{tool[:22]:22} {r['calls']:6} {r['chars'] / 4000:9.1f} {100 * r['chars'] / total:5.0f}% "
            f"{r['rereads']:9} {r['reread_chars'] / 4000:14.1f}")
    out("Tool results are first read as fresh input and then re-read from cache on every later turn of the run, so a "
        "large share here costs more than its own size.")
    return 0


def report(repo, days=7, out=print):
    data = usage(repo, days)
    if data is None:
        out(f"[TOKENS] no Claude Code transcripts found for this repository under {claude_home()}")
        return 0
    if not data:
        out(f"[TOKENS] no sub-agent runs in the last {days} day(s)")
        return 0
    total = sum(r["input"] + r["cache_write"] + r["cache_read"] for r in data.values()) or 1
    out(f"sub-agent tokens, last {days} day(s)   (M = million; cache% = share of input read from cache)")
    out(f"{'agent':24} {'runs':>5} {'input M':>9} {'cache%':>7} {'output M':>9} {'share':>6}")
    for agent, r in sorted(data.items(), key=lambda kv: -(kv[1]["input"] + kv[1]["cache_write"] + kv[1]["cache_read"])):
        inp = r["input"] + r["cache_write"] + r["cache_read"]
        out(f"{agent[:24]:24} {r['runs']:5} {inp / 1e6:9.2f} {100 * r['cache_read'] / (inp or 1):6.0f}% "
            f"{r['output'] / 1e6:9.2f} {100 * inp / total:5.0f}%")
    return 0
