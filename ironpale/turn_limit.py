# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Catches sub-agents that stopped at their turn limit without a report.

Measured in Claude Code with a controlled test: when a sub-agent hits `maxTurns`, the SubagentStop hook does NOT
fire (it fired on a normal finish, never at the limit), so the return check never sees that run and exit code 2 cannot
extend it. The coordinator only gets a "stopped at its N-turn limit ... PARTIAL" note, and in the test it kept resuming the
agent blindly.

The signature on disk costs no model tokens: `subagents/agent-<id>.meta.json` says `finished: true` and the last
assistant message in the transcript is not a normal finish. A normal finish is `end_turn`/`stop_sequence`, or a
`tool_use` whose last tool is `SubagentHandback` (how a background agent delivers its report). At the turn limit the
last message is a `tool_use` of some other tool.

  stop    Stop hook (main session): announces each new report-less agent once (exit 2) and logs a `turn_limit` event.
  resume  PreToolUse(SendMessage): a report-less agent may be resumed once, to ask for its report; a second resume is
          denied, and the ticket should be recorded as blocked.
State lives next to the session transcript, not in the repo.
"""
import glob
import json
import os

from . import common as C

NORMAL_STOP = {"end_turn", "stop_sequence"}
HANDBACK_TOOL = "SubagentHandback"
RESUMES_ALLOWED = 1
CHUNK = 256 * 1024      # only the tail (and, for the prompt, the head) of a transcript is read


def last_assistant(lines):
    """-> (stop_reason, last tool name) of the last assistant message; (None, None) when there is none."""
    last = None
    for line in lines:
        try:
            m = json.loads(line).get("message") or {}
        except ValueError:
            continue
        if m.get("role") == "assistant":
            last = m
    if last is None:
        return None, None
    tools = [c.get("name") for c in last.get("content") or [] if isinstance(c, dict) and c.get("type") == "tool_use"]
    return last.get("stop_reason"), (tools[-1] if tools else None)


def no_report(meta, lines):
    """A finished custom agent whose last message is not a normal finish."""
    if not meta.get("finished") or meta.get("isBuiltIn") is True:
        return False
    stop, tool = last_assistant(lines)
    if stop in NORMAL_STOP:
        return False
    return not (stop == "tool_use" and tool == HANDBACK_TOOL)


def _tail(path):
    with open(path, "rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - CHUNK))
        lines = f.read().decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > CHUNK else lines


def _head(path):
    with open(path, "rb") as f:
        raw = f.read(CHUNK)
    lines = raw.decode("utf-8", errors="replace").splitlines()
    return lines[:-1] if len(raw) == CHUNK else lines


def first_prompt(lines):
    for line in lines:
        try:
            m = json.loads(line).get("message") or {}
        except ValueError:
            continue
        if m.get("role") == "user":
            return json.dumps(m.get("content"), ensure_ascii=False)
    return None


def inspect(meta_path):
    """-> (agent id, record) or None when unreadable."""
    try:
        meta = json.load(open(meta_path, encoding="utf-8"))
        transcript = meta_path[:-len(".meta.json")] + ".jsonl"
        lines = _tail(transcript)
        if last_assistant(lines)[0] is None and os.path.getsize(transcript) > CHUNK:
            lines = open(transcript, encoding="utf-8", errors="replace").read().splitlines()
        stuck = no_report(meta, lines)
        prompt = first_prompt(_head(transcript)) if stuck else None
    except (OSError, ValueError):
        return None
    agent_id = os.path.basename(transcript)[len("agent-"):-len(".jsonl")]
    return agent_id, {"agent": meta.get("agentType"), "transcript": transcript, "no_report": stuck,
                      "finished": bool(meta.get("finished")), "prompt": prompt}


def scan(session, skip=()):
    out = {}
    for meta_path in glob.glob(os.path.join(session, "subagents", "*.meta.json")):
        if os.path.basename(meta_path)[len("agent-"):-len(".meta.json")] in skip:
            continue
        r = inspect(meta_path)
        if r:
            out[r[0]] = r[1]
    return out


def session_dir(transcript_path):
    return transcript_path[:-6] if transcript_path and transcript_path.endswith(".jsonl") else None


def load(session):
    try:
        s = json.load(open(os.path.join(session, "ironpale_turn_limit.json"), encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    return {"announced": [], "resumes": {}, "normal": [], "unresolved": [], **s}


def save(session, state):
    os.makedirs(session, exist_ok=True)     # a session that started no sub-agent has no folder yet
    with open(os.path.join(session, "ironpale_turn_limit.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def ticket_for(prompt, root):
    """The open ticket whose id appears in the agent's first prompt (longest id wins)."""
    if not prompt or not root:
        return None
    ids = {e.get("ticket") for e in C.events(root) if e.get("event") == "handoff" and e.get("ticket")}
    hits = [t for t in ids if t in prompt]
    return max(hits, key=len) if hits else None


def stop(data, session=None):
    session = session or session_dir(data.get("transcript_path"))
    if not session or data.get("stop_hook_active"):
        return 0, ""
    state = load(session)
    found = scan(session, skip=set(state["normal"]) | set(state["announced"]))
    done = [a for a, v in found.items() if v["finished"] and not v["no_report"]]
    new = [(a, v) for a, v in sorted(found.items()) if v["no_report"]]
    state["normal"].extend(done)
    root = C.toplevel(data.get("cwd") or os.getcwd())
    # returns the agent could not fix (return check gave up rejecting): tell the coordinator once
    pending = [e for e in (C.events(root) if root else []) if e.get("event") in ("return_unresolved", "alert")
               and f"{e.get('ticket')}@{e.get('time')}" not in state["unresolved"]]
    alerts = []
    for e in pending:
        state["unresolved"].append(f"{e.get('ticket')}@{e.get('time')}")
        if e.get("event") == "alert":
            alerts.append(e.get("text") or "")
            continue
        alerts.append(f"[RETURN_UNRESOLVED] ticket {e.get('ticket')} came back with violations its agent did not fix: "
                      f"{e.get('errors')}. Do not merge it. Fix the envelope and hand it off again, or record it as blocked.")
    if not new:
        if done or pending:
            save(session, state)
        return (2, "\n".join(alerts)) if alerts else (0, "")
    rows = []
    for agent_id, v in new:
        ticket = ticket_for(v["prompt"], root)
        if root:
            C.log_event(root, event="turn_limit", ticket=ticket, agent_id=agent_id, agent=v["agent"], reason="turn_limit")
        rows.append(f"- {v['agent']} (agentId {agent_id}) · ticket: {ticket or 'not found'}")
        state["announced"].append(agent_id)
    save(session, state)
    return 2, ("".join(a + "\n" for a in alerts) +
               "[TURN_LIMIT] These sub-agents stopped at their turn limit WITHOUT a report (SubagentStop does not fire in "
               "that case, so the return check did not run):\n" + "\n".join(rows) +
               "\nDo not resume blindly. Either (1) send ONE message asking only for the report sections (no new work), "
               "or (2) record the ticket as blocked: `return --ticket <id> --status blocked --note \"turn limit\"`. "
               "A second resume is denied by the hook.")


def resume(data, session=None):
    session = session or session_dir(data.get("transcript_path"))
    target = ((data.get("tool_input") or {}).get("to") or "").strip()
    if not session or not target:
        return 0, ""
    state = load(session)
    if target not in state["announced"]:
        return 0, ""
    r = inspect(os.path.join(session, "subagents", f"agent-{target}.meta.json"))
    if r and not r[1]["no_report"]:          # it finished normally after the first resume
        return 0, ""
    used = state["resumes"].get(target, 0)
    if used >= RESUMES_ALLOWED:
        return 2, (f"[TURN_LIMIT_RESUME_DENIED] {target} stopped at its turn limit without a report and has already been "
                   f"resumed {used} time(s). This is spinning: record the ticket as blocked.")
    state["resumes"][target] = used + 1
    save(session, state)
    return 0, ""
