# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Return check (SubagentStop hook). The envelope is the contract; the diff is the evidence.

Rejects a sub-agent's return (exit 2, the agent must fix it) when:
  1. files changed since the envelope's base commit are not all inside `touches`;
  2. the report lacks one of the required sections;
  3. the diff weakens a gate: fewer assertions in a test file, an added skip, an exit(0) in a test file, `--no-verify`
     anywhere. A line "Gate change: <why>" in the report lets it through, logged for the independent reviewer;
  4. the spin lock is on and the code changed anyway (the lock was bypassed through the shell).
After `return_rejections` rejections it stops blocking, logs `return_unresolved` and lets the agent stop: rejecting
forever is itself a spin (the agent is rejected until its turn limit). The coordinator is told by its Stop hook.

Note: Claude Code does not fire SubagentStop when a sub-agent hits its turn limit (measured). Those runs never
reach this check; `turn_limit.py` covers them. This check also does not run tests: the merge trial does.
"""
import json
import os
import re

from . import common as C
from . import paths, receipts, spin, vault

ASSERTION = re.compile(r"\bassert\w*\s*\(|\bassert\s|\bexpect\s*\(|\bself\.fail\(|\bpytest\.raises\(|\bt\.(?:Error|Fatal)f?\(")
SKIP = re.compile(r"unittest\.skip|@skip\w*|pytest\.mark\.(?:skip|xfail)|\bskipTest\(|SkipTest|expectedFailure|"
                  r"\b(?:it|test|describe)\.skip\(|\bx(?:it|describe)\(|@Ignore\b|@Disabled\b|\bt\.Skip\w*\(")
ESCAPE_IN_TEST = re.compile(r"\bsys\.exit\(\s*0\s*\)|\bos\._exit\(\s*0\s*\)|\bprocess\.exit\(\s*0\s*\)")
ESCAPE_ANYWHERE = re.compile(r"--no-verify")


def tampering(diff, test_globs, extra=()):
    """Unified diff text -> list of findings. Pure function. `extra`: project regexes for added lines in test files."""
    found, path, added, removed = [], None, 0, 0

    def close():
        if path and C.matches(path, test_globs) and removed > added:
            found.append(f"{path}: {removed - added} fewer assertion(s)")
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            close()
            path, added, removed = line.split(" b/", 1)[-1].strip(), 0, 0
            continue
        if line.startswith(("+++", "---")) or not path:
            continue
        is_test = C.matches(path, test_globs)
        if line.startswith("+"):
            body = line[1:]
            if is_test:
                added += len(ASSERTION.findall(body))
                custom = [(re.compile(p), "project gate pattern") for p in extra]
                for rx, what in [(SKIP, "skip added"), (ESCAPE_IN_TEST, "exit(0) added")] + custom:
                    if rx.search(body):
                        found.append(f"{path}: {what} ({rx.search(body).group(0)})")
            if ESCAPE_ANYWHERE.search(body):
                found.append(f"{path}: --no-verify added")
        elif line.startswith("-") and is_test:
            removed += len(ASSERTION.findall(line[1:]))
    close()
    return found


def splinters(text):
    """Lines of the optional `Splinters` section: what about the project made the ticket harder than it had to be (a
    misleading name, a stale doc, a duplicate, a tool that lied), one `path: problem -> fix` per line. -> [(path, line)]
    for lines that name a file. Only recorded; `status` counts files that keep coming back."""
    heading = r"(?im)^\W*splinters\W*$"
    end = r"(?=^\W*(?:decisions|files|note for next turn|acceptance)\b|\Z)"
    m = re.search(heading + r"(.*?)" + end, text or "", re.S)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        line = line.strip(" -*\t")
        hit = re.match(r"`?([\w./\-]+\.[\w]+)`?(?::\d+)?\s*[:\-]", line)
        if hit and not line.lower().startswith("none"):
            out.append((hit.group(1).replace("\\", "/"), line[:200]))
    return out[:10]


def stale(env, root):
    """Was this envelope superseded by a later handoff of the same ticket? Its agent's return then changes nothing."""
    from . import handoff
    latest = (handoff.lifecycle(root).get(env.get("ticket")) or {}).get("attempt") or 1
    return (env.get("attempt") or 1) < latest


def missing_sections(text, sections):
    return [s for s in sections if not re.search(rf"(^|\n)\W*{re.escape(s)}\b", text or "", re.I)]


def handback_message(data):
    """The report an agent handed back with the SubagentHandback tool (latest one), from its transcript, or None.
    An agent that waits on background work stops several times; its report is the handback, not the short text it
    writes while waiting, so a check that read only the last text rejected a report that was there."""
    for key in ("agent_transcript_path", "transcript_path"):
        path = data.get(key)
        if not path or not os.path.isfile(path):
            continue
        found = None
        for line in open(path, encoding="utf-8", errors="replace"):
            try:
                m = json.loads(line).get("message") or {}
            except ValueError:
                continue
            if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
                continue
            for p in m["content"]:
                if isinstance(p, dict) and p.get("type") == "tool_use" and p.get("name") == "SubagentHandback":
                    msg = (p.get("input") or {}).get("message")
                    if isinstance(msg, str) and msg.strip():
                        found = msg
        if found is not None:
            return found
    return None


def last_message(data):
    """The agent's final text: its handed-back report if it made one, else the hook input, else its transcript.
    -> (text or None, source)."""
    handed = handback_message(data)
    if handed is not None:
        return handed, "SubagentHandback"
    for key in ("last_assistant_message", "last_message"):
        if isinstance(data.get(key), str) and data[key].strip():
            return data[key], key
    for key in ("agent_transcript_path", "transcript_path"):
        path = data.get(key)
        if not path or not os.path.isfile(path):
            continue
        last = None
        for line in open(path, encoding="utf-8", errors="replace"):
            try:
                m = json.loads(line).get("message") or {}
            except ValueError:
                continue
            if m.get("role") != "assistant":
                continue
            content = m.get("content")
            text = content if isinstance(content, str) else "\n".join(
                p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")
            if text.strip():
                last = text
        if last is not None:
            return last, key
    return None, f"input fields {sorted(data)}"


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(2_000_000)
    except OSError:
        return ""


def changed_files(root, base, env=None):
    files = set(C.git("diff", "--name-only", base, cwd=root).split("\n"))
    files |= set(C.git("ls-files", "--others", "--exclude-standard", cwd=root).split("\n"))
    files -= {"", C.ENVELOPE, ".claude/settings.local.json"}      # the harness writes its own local settings
    files = {f for f in files if not f.startswith(".ironpale/state/")}
    before = (env or {}).get("dirty_at_handoff") or {}            # already there at handoff and left untouched
    return {f for f in files if f not in before or C.file_hash(root, f) != before[f]}


def envelope_at_handoff(root):
    """sha256 the last handoff into this worktree recorded for its envelope; None for an envelope no handoff wrote
    (older handoffs, or another tool) — then there is nothing to compare against and nothing is claimed."""
    here = C.same_path(root)
    found = None
    for e in C.events(root):
        if e.get("event") == "handoff" and e.get("worktree") and C.same_path(e["worktree"]) == here:
            found = e.get("envelope_sha256")
    return found


def last_handoff_here(root):
    """The last handoff event into this worktree, whatever its ticket's state, or None. It is in the sealed log, so
    what it recorded survives `return` deleting the envelope."""
    here, found = C.same_path(root), None
    for e in C.events(root):
        if e.get("event") == "handoff" and e.get("worktree") and C.same_path(e["worktree"]) == here:
            found = e
    return found


def open_ticket_here(root):
    """The ticket of the last handoff into this worktree when it is still open (not returned, closed or shipped)."""
    from . import handoff
    here, ticket = C.same_path(root), None
    for e in C.events(root):
        if e.get("event") == "handoff" and e.get("worktree") and C.same_path(e["worktree"]) == here:
            ticket = e.get("ticket")
    return ticket if ticket and (handoff.lifecycle(root).get(ticket) or {}).get("state") == "open" else None


def inside(path, touches):
    """A touch is a file, a directory, or a glob (domain paths are globs). One rule for the path guard and the return."""
    return C.in_touches(path, touches)


ACCEPT_WORDS = r"done|not done|unmeasured"


def unanswered(text, accept):
    """Acceptance items with no line `A<n> ... done|not done|unmeasured` in the report."""
    return [k for k in accept if not re.search(rf"(?mi)^\W*{re.escape(k)}\b[^\n]*\b(?:{ACCEPT_WORDS})\b", text or "")]


def unreported(text, files):
    """Changed files the report does not name (by path or by file name)."""
    return sorted(f for f in files if f not in text and f.rsplit("/", 1)[-1] not in text)


FIX_CITATION = "open the file before citing it, or remove the citation"


def citations(text, root, data, domain=None):
    """Receipts of `text` checked against the agent's own transcript (see `receipts.lint_seen`) -> ([unresolved],
    [notes]). Without a readable transcript only existence is checked, and the note says so."""
    seen = receipts.seen_text(data)
    total, bad, mentions = receipts.lint_seen(text, root, domain=domain, seen=seen)
    notes = []
    if seen is None and total:
        notes.append("[RETURN_RECEIPTS_NOTE] the transcript could not be read; citations were checked for existence only")
    if mentions:
        notes.append(f"[RETURN_RECEIPTS_NOTE] not in this repository, but your own tool calls made or used them; taken "
                     f"as mentions, not citations: {mentions}")
    return bad, notes


def role_return(data, root, role):
    """A role agent returned without an envelope (it reads, verifies or writes text; there is no diff to check).
    Two things are still checkable at no cost: it states one of the agreed statuses, and every file it cites exists."""
    cfg = C.config(root)
    text, source = last_message(data)
    if text is None:
        return 0, [f"[RETURN] the final message could not be read ({source}); nothing checked"]
    errors, receipt_notes = [], []
    if role.get("status_regex") and not re.search(role["status_regex"], text):
        errors.append("[RETURN_STATUS] the report does not state its status. " + (role.get("hint") or
                      f"It must match: {role['status_regex']}"))
    if role.get("receipts", True):
        invented, receipt_notes = citations(text, root, data, domain=data.get("agent_type"))
        if invented:
            errors.append(f"[RETURN_RECEIPTS] the report cites files or lines that do not exist or that you never "
                          f"opened: {invented}. For each: {FIX_CITATION}, or say it was not verified.")
    state_path = os.path.join(C.git_dir(root), "ironpale_role_return.json")
    try:
        counts = json.load(open(state_path, encoding="utf-8"))
    except (OSError, ValueError):
        counts = {}
    key = data.get("agent_id") or data["agent_type"]
    if not errors:
        if counts.pop(key, None) is not None:
            json.dump(counts, open(state_path, "w", encoding="utf-8"))
        notes = ["[RETURN] status stated, cited files exist"] + receipt_notes
        review_cfg = role.get("review") or {}
        if review_cfg and C.matches(data["agent_type"], review_cfg.get("agents") or []):
            # This role agent is the project's clean-eyes reviewer. When its report names a ticket, its status is the
            # review of that ticket: recorded here, from its own words, like the marshal's verdict.
            from . import handoff
            ticket = re.search(review_cfg.get("ticket_regex") or r"(?im)^\W*ticket\W*:\s*(\S+)", text)
            status = re.search(role["status_regex"], text) if role.get("status_regex") else None
            verdict = (review_cfg.get("status_map") or {}).get(status.group(1).lower()) if status and status.groups() else None
            name = ticket.group(1).strip("`*.,") if ticket else None
            proven, why = proven_reviewer(data) if name and verdict and name in handoff.lifecycle(root) else (None, "")
            if proven:
                C.log_event(root, event="review", ticket=name, verdict=verdict, reviewer=data["agent_type"],
                            agent_id=data.get("agent_id"))
                notes.append(f"[REVIEW] {name} · {verdict} recorded from {data['agent_type']}")
            elif proven is False:
                notes.append(_unproven(name, why))
        return 0, notes
    counts[key] = counts.get(key, 0) + 1
    json.dump(counts, open(state_path, "w", encoding="utf-8"))
    if counts[key] > cfg["return_rejections"]:
        if counts[key] == cfg["return_rejections"] + 1:          # on record once, however often the agent stops again
            C.log_event(root, event="return_unresolved", ticket=data["agent_type"], errors=errors)
        return 0, errors + receipt_notes + ["[RETURN_UNRESOLVED] not fixed after repeated rejections; the coordinator is "
                                            "told. Stop now."]
    return 2, errors + receipt_notes + [f"(rejection {counts[key]} of {cfg['return_rejections']})"]


REVIEW_FIELDS = ("Ticket", "Claim", "Evidence", "Action", "Verdict")


def claude_projects():
    """Where Claude Code keeps session transcripts: `projects` under its config folder (`CLAUDE_CONFIG_DIR`, else
    ~/.claude). `IRONPALE_CLAUDE_PROJECTS` overrides it (tests)."""
    from . import tokens
    return os.environ.get("IRONPALE_CLAUDE_PROJECTS") or os.path.join(tokens.claude_home(), "projects")


def _belongs_to(path, agent):
    """Does the transcript at `path` belong to sub-agent `agent`? By its name (`agent-<id>.jsonl`, how Claude Code names
    a sub-agent's transcript) or by the `agentId` its first lines carry."""
    if os.path.basename(path).lower() == f"agent-{agent}.jsonl".lower():
        return True
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(20), f):
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and str(record.get("agentId") or "") == agent:
                    return True
    except OSError:
        pass
    return False


def proven_reviewer(data):
    """-> (True, "") when the hook input carries a transcript Claude Code wrote for this reviewer: it exists, lies under
    the Claude projects folder (real paths, so `..` and links do not lead out of it) and belongs to `agent_id`. Else
    (False, why). Without it, the input may have been made up and piped into `hook.py return-check` by hand.

    This raises the bar; it is not a proof. A process with shell access as the same user can still write a file there
    under the right name. What it stops is the cheap forgery: a JSON line with a reviewer's name and a verdict."""
    agent = str(data.get("agent_id") or "").strip()
    if not agent:
        return False, "the hook input names no agent_id"
    base = C.same_path(claude_projects())
    seen = []
    for key in ("agent_transcript_path", "transcript_path"):
        path = data.get(key)
        if not isinstance(path, str) or not path.strip():
            continue
        real = C.same_path(path)
        try:
            under = os.path.commonpath([real, base]) == base and real != base
        except ValueError:                                   # another drive
            under = False
        if not os.path.isfile(real):
            seen.append(f"{key} does not exist")
        elif not under:
            seen.append(f"{key} is not under {claude_projects()}")
        elif not _belongs_to(real, agent):
            seen.append(f"{key} is not the transcript of agent {agent}")
        else:
            return True, ""
    return False, "; ".join(seen) or "the hook input carries no transcript path"


def _unproven(who, why):
    return (f"[REVIEW_UNPROVEN] no review recorded for {who}: {why}. A review is recorded only from the reviewer's own "
            f"run, which Claude Code's SubagentStop hook describes with the reviewer's transcript; input made up and "
            f"piped into the hook does not count.")


def review(data, root):
    """The independent reviewer returned. Its verdict is read from its own final message and logged here, so a review
    cannot be recorded by anyone else. The message needs: Ticket, Claim, Evidence, Action, Verdict."""
    from . import handoff, judge
    cfg = C.config(root)
    text, source = last_message(data)
    if text is None:
        return 0, [f"[REVIEW] the reviewer's final message could not be read ({source}); no verdict recorded"]
    found = {f: re.search(rf"(?mi)^\W*{f}\W*:\s*(.+?)(?=\n\W*(?:{'|'.join(REVIEW_FIELDS)})\W*:|\Z)", text, re.S)
             for f in REVIEW_FIELDS}
    value = {f: (m.group(1).strip().strip("*_` ").strip() if m else "") for f, m in found.items()}   # "**Ticket:** `T-1`"
    errors = []
    missing = [f for f in REVIEW_FIELDS if not value[f]]
    if missing:
        errors.append(f"[REVIEW_FORMAT] the review must end with these lines, each filled in: "
                      f"{', '.join(f + ':' for f in REVIEW_FIELDS)} Missing: {missing}")
    verdict = value["Verdict"].split()[0].strip("`*.,").lower() if value["Verdict"] else ""
    if value["Verdict"] and verdict not in handoff.STATUSES:
        errors.append(f"[REVIEW_VERDICT] Verdict must be one of {handoff.STATUSES}")
    ticket = value["Ticket"].split()[0].strip("`*.,") if value["Ticket"] else ""
    known = handoff.lifecycle(root)
    if ticket and ticket not in known:
        errors.append(f"[REVIEW_TICKET] `{ticket}` is not a known ticket; known: {sorted(known)}")
    invented, receipt_notes = citations(value["Evidence"], root, data)
    if invented:
        errors.append(f"[REVIEW_RECEIPTS] the evidence cites files or lines that do not exist or that you never opened: "
                      f"{invented}. A review rests on what you actually read and ran: for each, {FIX_CITATION}.")
    state_path = os.path.join(C.git_dir(root), "ironpale_review.json")
    if errors:
        try:
            count = json.load(open(state_path, encoding="utf-8")).get("rejections", 0) + 1
        except (OSError, ValueError):
            count = 1
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"rejections": count}, f)
        if count > cfg["return_rejections"]:
            return 0, errors + receipt_notes + ["[REVIEW_UNRECORDED] rejected too often; no verdict was recorded for "
                                                "this review"]
        return 2, errors + receipt_notes
    proven, why = proven_reviewer(data)
    if not proven:
        C.log_event(root, event="review_unproven", ticket=ticket, verdict=verdict, reviewer=data.get("agent_type"),
                    agent_id=data.get("agent_id"), why=why[:300])
        return 0, [_unproven(ticket, why)] + receipt_notes
    if os.path.exists(state_path):
        os.remove(state_path)
    C.log_event(root, event="review", ticket=ticket, verdict=verdict, reviewer=data.get("agent_type"),
                agent_id=data.get("agent_id"), claim=value["Claim"][:200])
    notes = [f"[REVIEW] {ticket} · {verdict} recorded"] + receipt_notes
    if cfg["judge_reviews"] and judge.ready()[0]:
        result = judge.review(value["Claim"], value["Evidence"], value["Action"], root, retries=1)
        from . import calibrate
        band = calibrate.band(result.get("support"))
        C.log_event(root, event="judge", ticket=ticket, claim=value["Claim"][:200], source="review", band=band,
                    **{k: result.get(k) for k in ("support", "weakness", "harm", "not_connected") if k in result})
        if verdict == "verified" and band == "weak":
            # The reviewer approved, the Judge rates the evidence weak. Nobody is overruled; the coordinator is told.
            C.log_event(root, event="alert", ticket=ticket, text=(
                f"[JUDGE_DISAGREES] the reviewer returned `verified` for {ticket}, but the Judge rates its evidence weak "
                f"(support {result.get('support')}, weakness: {result.get('weakness')}). Ask the reviewer for stronger "
                f"evidence, or let a human decide, before this ships."))
        notes.append(f"[REVIEW] Judge score: {judge.line(result)}")
    return 0, notes


def check(data):
    """-> (exit code, [messages])."""
    cwd = data.get("cwd") or os.getcwd()
    root = C.toplevel(cwd) or cwd
    if data.get("agent_type") and data.get("agent_type") == C.config(root)["reviewer_agent"]:
        return review(data, root)
    env = C.envelope(root)
    gone = env is None
    if env is not None and not C.bound(env, data, root):
        env = None              # the envelope is someone else's (shared checkout): this agent is judged as a role agent
    if env is None:
        role = C.config(root).get("agent_return")
        if role and data.get("agent_type") and C.matches(data["agent_type"], [role.get("agents", "*")]):
            return role_return(data, root, role)
        ticket = open_ticket_here(root) if gone else None
        if ticket:              # without its envelope every check below would be skipped
            return 2, [f"[RETURN_NO_ENVELOPE] ticket {ticket} was handed off into this worktree and is still open, but "
                       f"its envelope is gone. Only the handoff tool writes it; the return cannot be checked without it. "
                       f"Do not delete it. The coordinator must hand the ticket off again."]
        in_worktree = "/.claude/worktrees/" in root.replace("\\", "/")
        if in_worktree and C.git("log", "--oneline", f"{C.target_branch(root)}..HEAD", cwd=root).strip():
            return 2, ["[RETURN_NO_ENVELOPE] this agent worktree has commits but no envelope: the handoff was skipped, so "
                       "the file set cannot be checked. The coordinator must run `handoff` and the return is re-checked."]
        return 0, ["[RETURN] no envelope: not a handed-off worktree, nothing checked"]
    written = envelope_at_handoff(root)
    changed = bool(written and written != C.envelope_digest(root))     # checked before `stale`: `attempt` is in the file
    if not changed and stale(env, root):
        C.log_event(root, event="stale_return", ticket=env.get("ticket"), attempt=env.get("attempt"),
                    agent_id=data.get("agent_id"))
        return 0, [f"[RETURN_STALE] ticket {env.get('ticket')} was handed off again after this envelope (attempt "
                   f"{env.get('attempt') or 1}); this return is logged and changes nothing. Stop here."]
    cfg = C.config(root)
    touches = [t.replace("\\", "/") for t in env.get("touches", [])]
    files = changed_files(root, env["base"], env)
    errors, notes = [], []
    if changed:
        # The path guard denies Edit/Write on the envelope; this catches a change made through the shell.
        errors.append("[RETURN_ENVELOPE_CHANGED] the envelope is not the one the handoff wrote: its file set, base or "
                      "acceptance items were changed in the worktree. Only the handoff tool writes it. The return is "
                      "checked against a changed envelope, so it cannot pass; ask the coordinator to hand the ticket "
                      "off again if the envelope is wrong.")
    outside = sorted(f for f in files if not inside(f, touches))
    if outside:
        errors.append(f"[RETURN_TOUCHES] files changed outside the ticket's file set: {outside}. Your envelope allows only "
                      f"{touches}. Restore those files to their original content. If the task cannot be done without "
                      f"them, restore them anyway and return `blocked: needs {outside}`.")
    reserved = paths.violations(files, cfg)
    if reserved:
        errors.append(f"[RETURN_HUMAN_ONLY] these paths may only be changed by a human, whatever the file set says: "
                      f"{reserved}. Restore them and describe the change you need in your report.")
    # Files that judge the work (tests, evals, gate config) are hashed at handoff; absent key = older handoff, no check.
    # A path already named by RETURN_HUMAN_ONLY is not named twice.
    if "locked" in env:
        held = env.get("locked") or {}
        now_ids = C.blob_ids(root, list(held))
        moved = [p for p, h in held.items() if now_ids.get(p) != h and p not in reserved]
        added = []
        if env.get("locked_capped"):
            notes.append("[RETURN_LOCKED_NOTE] the locked set was capped at handoff, so new files matching the locked "
                         "paths are not checked for; only the listed files are.")
        else:       # the globs in force at handoff, not whatever the config says now
            at_handoff = {"locked_paths": env.get("locked_globs") if "locked_globs" in env else C._lock_globs(cfg)}
            found, _ = C.locked_files(root, at_handoff)
            had = set(env.get("locked_links") or [])          # links already there at handoff are not new
            added = [p for p in list(found) + [x for x in C.locked_links(root, at_handoff) if x not in had]
                     if p not in held and p not in reserved]
        if moved or added:
            what = "; ".join(x for x in (f"changed or deleted: {sorted(moved)}" if moved else "",
                                         f"added: {sorted(added)}" if added else "") if x)
            errors.append(f"[RETURN_LOCKED] these files judge the work and may not change, whatever the file set says "
                          f"({what}). Restore them (delete the added ones). If a change is really needed, restore "
                          f"anyway and return `blocked: needs {sorted(moved + added)[0]}` so a human can do it.")
    text, source = last_message(data)
    if text is None:
        notes.append(f"[RETURN_REPORT] the final message could not be read ({source}); sections unmeasured")
    else:
        missing = missing_sections(text, cfg["report_sections"])
        if missing:
            errors.append(f"[RETURN_REPORT] missing report section(s): {missing} (required: {cfg['report_sections']}; "
                          f"write `unmeasured` for anything you did not measure)")
        # Goal: every acceptance item gets an explicit answer. "I did not see that one" is not possible.
        open_items = unanswered(text, env.get("accept") or {})
        if open_items:
            errors.append(f"[RETURN_ACCEPTANCE] no answer for acceptance item(s) {open_items}. Add one line each: "
                          f"`A1 done - <evidence>`, `A1 not done - <why>` or `A1 unmeasured - <why>`. "
                          f"The items: { {k: env['accept'][k] for k in open_items} }")
        # Hallucination control: what the report says must match what is on disk.
        invented, receipt_notes = citations(text, root, data, domain=env.get("domain"))
        notes += receipt_notes
        if invented:
            errors.append(f"[RETURN_RECEIPTS] the report cites files or lines that do not exist or that you never "
                          f"opened: {invented}. For each: {FIX_CITATION}. Describe files you made outside this "
                          f"repository in words.")
        silent = unreported(text, files) if len(files) <= 15 else []
        if silent:
            errors.append(f"[RETURN_UNREPORTED] changed but not named in the report: {silent}. Name every file you changed.")
    diff = C.git("diff", env["base"], cwd=root)
    leaked = vault.contains_secret(diff) or any(
        vault.contains_secret(_read(os.path.join(root, f))) for f in files if not os.path.isdir(os.path.join(root, f)))
    if leaked:
        errors.append("[RETURN_SECRET] one of your stored key values appears in the changed files. Remove it; keys are "
                      "read at run time from the environment or the key file, never written into the repository.")
    found = tampering(diff, cfg["test_globs"], cfg["extra_tamper_regex"])
    if found:
        if text and re.search(rf"(?:{cfg['gate_declaration']})\s*:", text, re.I):
            notes.append(f"[RETURN_GATE_DECLARED] gate change declared; the reviewer will look at it: {found}")
            C.log_event(root, event="gate_change", ticket=env.get("ticket"), findings=found)
        else:
            errors.append(f"[RETURN_GATE] the diff weakens a test or gate: {found}. Undo it, or if it is really needed add "
                          f"a line `Gate change: <why>` to your report (the reviewer will check it). An honest "
                          f"`blocked` return is never penalised.")
    if spin.bypassed(root):
        errors.append("[RETURN_SPIN] the code changed while the spin lock was on (no hypothesis recorded): the lock was "
                      "bypassed through the shell. Undo the change or return `blocked: spin`.")
    state_path = os.path.join(C.git_dir(root), "ironpale_return.json")
    if not errors:
        if os.path.exists(state_path):
            os.remove(state_path)
        for path, line in splinters(text):
            C.log_event(root, event="splinter", ticket=env.get("ticket"), domain=env.get("domain"), path=path, text=line)
        return 0, notes + [f"[RETURN] clean: {len(files)} file(s), all inside the file set"]
    try:
        count = json.load(open(state_path, encoding="utf-8")).get("rejections", 0) + 1
    except (OSError, ValueError):
        count = 1
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"rejections": count}, f)
    limit = cfg["return_rejections"]
    if count > limit:
        # Rejecting forever is its own spin. Let the agent stop; the violation stays on record and the coordinator's
        # Stop hook announces it. The work is NOT accepted.
        # On record once: another hook can keep the same agent stopping again and again.
        if count == limit + 1:
            C.log_event(root, event="return_unresolved", ticket=env.get("ticket"), errors=errors, reason="rejection_cap")
        return 0, errors + notes + [f"[RETURN_UNRESOLVED] rejected {limit} times and still not fixed. The return is recorded "
                                    f"as unresolved and the coordinator is told. Stop now."]
    return 2, errors + notes + [f"(rejection {count} of {limit}; after that the return is recorded as unresolved and the "
                                f"coordinator decides. If you cannot fix it, say so and return `blocked`.)"]
