# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Handoff: the coordinator's side. Writes the task envelope and keeps the life of a ticket in the event log.

  handoff   write `.ironpale_envelope.json` into the agent's worktree: ticket id, objective, acceptance items, base
            commit, owning domain and the files it may touch. Refused when too much is already open or unshipped, when
            the files belong to more than one domain, or to nobody.
  return    record how a ticket came back: verified | finding | blocked | unmeasured. `verified` is not taken on trust:
            it needs a green merge trial for that ticket, and any evidence it cites must exist.
  ship      record that the change reached users. Until then a verified ticket counts as unshipped.
  verdict   the human's judgement after shipping: accepted, or rejected with a reason (which should become a lesson).
  recover   list tickets that were handed off and never returned.

A ticket is done when it reached a user and a human accepted it, not when the code is ready. Writing more while
finished work sits unshipped is the commonest way to burn tokens for nothing, so the handoff refuses it.
The envelope is written by this tool only, never typed by an agent. State lives in files; the coordinator keeps none.
"""
import json
import os
import time

from . import common as C
from . import domains, receipts

STATUSES = ("verified", "finding", "blocked", "unmeasured")
# The snapshot of paths already modified or untracked at handoff is sealed into the handoff event up to this many
# paths. Past it the event says only `dirty_at_handoff_capped` (every reader reads every line, so
# lines must stay short); a re-handoff of the same ticket then trusts the envelope's copy only if the envelope
# is the one the handoff wrote.
DIRTY_CAP = 500


def lifecycle(root):
    """-> {ticket: {"state", "time", ...}} from the event log. States: open, returned:<status>, unshipped, shipped,
    accepted, rejected."""
    out = {}
    for e in C.events(root):
        t, kind = e.get("ticket"), e.get("event")
        if not t:
            continue
        cur = out.setdefault(t, {"state": None, "turn_limit": None, "trial": None, "review": None})
        if kind == "handoff":
            cur.update(state="open", time=e["time"], worktree=e.get("worktree"), domain=e.get("domain"), turn_limit=None,
                       trial=None, review=None, touches=e.get("touches") or [], attempt=e.get("attempt") or 1)
        elif kind == "turn_limit":
            cur["turn_limit"] = e.get("agent_id")
        elif kind == "trial":
            cur["trial"] = e.get("rc")
        elif kind == "review":
            cur["review"] = e.get("verdict")
        elif kind == "return":
            cur["state"] = "unshipped" if e.get("status") == "verified" else f"returned:{e.get('status')}"
        elif kind == "ship":
            cur["state"] = "shipped"
        elif kind == "verdict":
            cur["state"] = "accepted" if e.get("accepted") else "rejected"
        elif kind == "close":
            cur["state"] = "closed"
    return {t: v for t, v in out.items() if v["state"]}


def open_tickets(root):
    return {t: v for t, v in lifecycle(root).items() if v["state"] == "open"}


def unshipped(root):
    return {t: v for t, v in lifecycle(root).items() if v["state"] == "unshipped"}


def overlap(a, b):
    """Entries of file set `a` that share files with file set `b`. Entries are files, directories or globs, so either
    side may cover the other (`src/pay/*` covers `src/pay/match.py`, and `src/*` covers `src/pay/*`)."""
    return [x for x in a if any(C.in_touches(x, [y]) or C.in_touches(y, [x]) for y in b)]


def resolve_domain(cfg, domain, touches, out):
    """-> (domain or None, touches, ok). With a domain table, every handed-off file must have exactly one owner."""
    table = domains.table(cfg)
    if not table:
        return domain, touches, True
    if domain and domain not in table:
        out(f"[HANDOFF_DOMAIN] unknown domain `{domain}`; known: {sorted(table)}")
        return None, touches, False
    if domain and not touches:
        return domain, list(table[domain].get("paths", [])), True
    per_touch = {t: domains.owners(t, cfg) for t in touches}
    nobody = sorted(t for t, o in per_touch.items() if not o)
    owners = sorted({o for os_ in per_touch.values() for o in os_})
    if nobody:
        out(f"[HANDOFF_UNOWNED] no domain owns {nobody}. Add them to a domain in ironpale.json, or pass --force "
            f"\"<reason>\" for work that belongs to no specialist.")
        return None, touches, False
    if domain:
        foreign = sorted(t for t, o in per_touch.items() if domain not in o)
        if foreign:
            out(f"[HANDOFF_FOREIGN] {foreign} belong to {sorted({x for t in foreign for x in per_touch[t]})}, not to "
                f"`{domain}`. A file is changed only by its owner: open a second ticket for that domain.")
            return None, touches, False
        return domain, touches, True
    if len(owners) > 1:
        out(f"[HANDOFF_SPLIT] these files belong to several domains {owners}. One ticket, one owner: split the ticket "
            f"and link the parts.")
        return None, touches, False
    return owners[0], touches, True


def handoff(repo, ticket, worktree, touches, base=None, objective="", force=None, out=print, domain=None, accept=(),
            allow_commands=()):
    errors = C.config_errors(repo)
    if errors:      # --force does not pass this: the rules the ticket would run under are not the project's
        out("[HANDOFF_CONFIG] the config cannot be read, so the project's rules are not in force: "
            + "; ".join(f"{e['path']}: {e['message']}" for e in errors) + ". Fix it (`hook.py validate`), then hand off.")
        return 3
    cfg = C.config(repo)
    touches = [t.strip().replace("\\", "/") for t in touches if t.strip()]
    if not force:
        domain, touches, ok = resolve_domain(cfg, domain, touches, out)
        if not ok:
            return 3
    if not touches:
        out("[HANDOFF_NO_TOUCHES] the file set is empty; the return could not be checked, so nothing was handed off")
        return 3
    accept = [a.strip() for a in accept if a.strip()]
    if len(accept) < cfg["min_accept"] and not force:
        out(f"[HANDOFF_NO_ACCEPT] {len(accept)} acceptance item(s); this project asks for at least {cfg['min_accept']}. "
            f"An agent with no stated end cannot tell done from not done, and neither can its return check. Add "
            f"--accept \"<what is true when it is done>\" (repeatable), or pass --force \"<reason>\".")
        return 3
    need = C.required_guards((cfg.get("domains") or {}).get(domain)) if domain else []
    if need:            # --force does not pass this either: the domain declared it cannot work without them
        from . import install
        have = install.installed(repo)
        off = [g for g in need if g["guard"] not in cfg["guards"] or g["guard"] not in have]
        if off:
            out(f"[HANDOFF_REQUIRED_GUARD] domain {domain} requires guard(s) that are not running here: "
                + "; ".join(f"{g['guard']} ({'switched off in guards' if g['guard'] not in cfg['guards'] else 'not installed'})"
                            + (f" - {g['reason']}" if g["reason"] else "") for g in off)
                + ". Put them back (`guards` in ironpale.json, `hook.py install`), then hand off.")
            return 3
    still_open = {t: e for t, e in open_tickets(repo).items() if t != ticket}
    waiting = {t: e for t, e in unshipped(repo).items() if t != ticket}
    problem = None
    clash = {t: shared for t, e in still_open.items() for shared in [overlap(touches, e.get("touches") or [])] if shared}
    if clash:
        problem = ("[HANDOFF_OVERLAP] the file set overlaps open ticket(s): "
                   + "; ".join(f"{t} ({', '.join(s[:4])})" for t, s in sorted(clash.items()))
                   + ". Two agents changing the same files produce a merge conflict and blame each other's failures. "
                     "Wait for the other ticket, or narrow --touches")
    elif len(still_open) >= cfg["max_open_handoffs"]:
        problem = (f"[HANDOFF_LIMIT] {len(still_open)} ticket(s) are already open (limit {cfg['max_open_handoffs']}): "
                   f"{sorted(still_open)}. Finish or return one first")
    elif len(waiting) >= cfg["max_unshipped"]:
        problem = (f"[HANDOFF_UNSHIPPED] {len(waiting)} verified ticket(s) have not reached users yet (limit "
                   f"{cfg['max_unshipped']}): {sorted(waiting)}. Ship them before writing more")
    if problem:
        if not force:
            out(problem + ', or pass --force "<reason>" (it is logged).')
            return 3
        out(f"[HANDOFF_FORCED] {force}")
    if (lifecycle(repo).get(ticket) or {}).get("state") == "closed" and not force:
        out(f"[HANDOFF_CLOSED] {ticket} was closed. A closed ticket stays closed so its history reads straight; use a new "
            f"ticket id, or pass --force \"<why it is reopened>\".")
        return 3
    earlier = sum(1 for e in C.events(repo) if e.get("event") == "handoff" and e.get("ticket") == ticket)
    if earlier >= cfg["max_handoffs_per_ticket"] and not force:
        out(f"[HANDOFF_REPEAT] {ticket} has already been handed off {earlier} times. Handing it off again is spinning: "
            f"change the envelope (goal, acceptance, file set) or split the ticket, then pass --force \"<what changed>\".")
        return 3
    from . import return_check
    last = return_check.last_handoff_here(worktree)
    # A re-handoff of the same ticket into the same worktree continues the earlier attempt: its work since the first
    # base is the agent's, committed or not. Taking HEAD and a fresh snapshot would drop it from the return check.
    # The earlier envelope's snapshot is used only if it is the one the handoff wrote; otherwise nothing counts as
    # already there.
    again = bool(last and last.get("ticket") == ticket)
    kept_base = bool(again and not base and last.get("base"))
    if kept_base:
        base = last["base"]
    base = base or C.git("rev-parse", "HEAD", cwd=worktree).strip()
    if not base:
        out(f"[HANDOFF_NO_BASE] {worktree} is not a git worktree")
        return 3
    if again and isinstance(last.get("dirty_at_handoff"), dict):
        dirty_before = dict(last["dirty_at_handoff"])   # from the sealed event: `return` deletes the envelope
    elif again:     # an older handoff that logged no snapshot: its envelope, if it is the one the handoff wrote
        was = C.envelope(worktree)
        trusted = (was and was.get("ticket") == ticket and isinstance(was.get("dirty_at_handoff"), dict)
                   and C.envelope_digest(worktree) == return_check.envelope_at_handoff(worktree))
        dirty_before = dict(was["dirty_at_handoff"]) if trusted else {}
    else:
        dirty_before = C.snapshot(worktree)
    env = {"ticket": ticket, "objective": objective, "accept": {f"A{i}": a for i, a in enumerate(accept, 1)},
           "domain": domain, "base": base, "touches": touches, "status_values": list(STATUSES), "attempt": earlier + 1,
           "report_sections": cfg["report_sections"], "dirty_at_handoff": dirty_before}
    if need:            # anchored for the life of the ticket: the guards run in this worktree whatever `guards` says later
        env["guards_required"] = [g["guard"] for g in need]
    # Locked files are recorded as git blob ids in the envelope AND in the sealed handoff event. A file tracked at
    # `base` is compared with its blob there. Any other one is compared with what the last handoff into this worktree
    # recorded in the log, whatever that ticket's state: `return` deletes the envelope, so comparing only while the
    # ticket was open let a tampered ignored file become the baseline after a recorded return.
    # A last handoff from before the log carried the map falls back to its envelope while its ticket is open; if that
    # envelope is gone or changed, nothing can be trusted.
    prev, prev_links, unknown = None, None, False
    if last and isinstance(last.get("locked"), dict):
        prev, prev_links = last["locked"], set(last.get("locked_links") or [])
    elif return_check.open_ticket_here(worktree):
        was = C.envelope(worktree)
        unknown = was is None or C.envelope_digest(worktree) != return_check.envelope_at_handoff(worktree)
        prev = None if unknown else was.get("locked")
    if unknown and not force:
        out(f"[HANDOFF_LOCKED_UNKNOWN] the envelope of the last handoff into {worktree} is missing or was changed, so the "
            f"locked files it recorded cannot be trusted and nothing can be compared with them. Check what changed "
            f"there, then pass --force \"<reason>\" to take the files as they are (it is logged).")
        return 3
    locked, capped, dirty = C.locked_baseline(worktree, cfg, base, prev)
    links = C.locked_links(worktree, cfg)
    if prev_links is not None:          # a link put under a locked glob since the last handoff is as new as a file
        dirty = sorted(set(dirty) | {x for x in links if x not in prev_links})
    if dirty and not force:
        out(f"[HANDOFF_LOCKED_DIRTY] these files judge the work but are not as they were (tracked files: as at base "
            f"{base[:10]}; others: as the last handoff into this worktree recorded them): {dirty}. Commit or restore them first, or the change would "
            f"become the baseline. Or pass --force \"<reason>\" (it is logged).")
        return 3
    globs = C._lock_globs(cfg)
    if locked or globs:             # {} still turns the added-file check on; the globs are those in force now
        env["locked"], env["locked_globs"] = locked, globs
        if links:
            env["locked_links"] = links     # there at handoff: only links added later count as added
        if capped:
            env["locked_capped"] = True
    allow = [a for a in (allow_commands or ()) if a and a.strip()]
    if allow:
        env["allowed_commands"] = allow     # full-match regexes; logged with the handoff so the exception is visible
    with open(os.path.join(worktree, C.ENVELOPE), "w", encoding="utf-8") as f:
        json.dump(env, f, ensure_ascii=False, indent=1)
    for stale in ("ironpale_spin.json", "ironpale_return.json"):     # a new handoff is a new attempt
        try:
            os.remove(os.path.join(C.git_dir(worktree), stale))
        except OSError:
            pass
    C.log_event(repo, event="handoff", ticket=ticket, attempt=earlier + 1, worktree=os.path.abspath(worktree), base=base,
                touches=touches,
                domain=domain, accept=len(accept), forced=force, envelope_sha256=C.envelope_digest(worktree),
                allowed_commands=allow, **({"locked_dirty": dirty} if dirty else {}),
                **({"locked_unknown": True} if unknown else {}), **({"kept_base": True} if kept_base else {}),
                **({"locked": env["locked"], "locked_links": links} if "locked" in env else {}),
                **({"dirty_at_handoff_capped": True} if len(env["dirty_at_handoff"]) > DIRTY_CAP
                   else {"dirty_at_handoff": env["dirty_at_handoff"]}))
    if kept_base:
        out(f"[HANDOFF_NOTE] {ticket} was handed into this worktree before: its first base {base[:10]} is kept, so all "
            f"work since then counts as this ticket's. If other work was merged in meanwhile, pass --base <commit>.")
    if env["dirty_at_handoff"]:
        out(f"[HANDOFF_NOTE] {len(env['dirty_at_handoff'])} path(s) were already modified or untracked. They are not counted "
            f"against the agent unless it changes them; a clean tree at handoff is still the safer habit.")
    if env.get("locked_capped"):
        out(f"[HANDOFF_NOTE] more than {C.LOCKED_CAP} files match locked_paths / human_only_paths; only the first "
            f"{len(env['locked'])} are locked. Narrow the globs.")
    out(f"[HANDOFF] {ticket} -> {worktree} · domain {domain or '-'} · {len(touches)} path(s) · {len(accept)} acceptance "
        f"item(s) · base {base[:10]}")
    return 0


def record_return(repo, ticket, status, note="", out=print, evidence="", reason=None):
    if status not in STATUSES:
        out(f"[RETURN_STATUS] status must be one of {STATUSES}")
        return 3
    cfg = C.config(repo)
    if status == "verified":
        from . import seal
        if not seal.trusted_state(C.state_dir(repo))[1]:
            out("[RETURN_LOG_BROKEN] the event log does not reach the last event its head recorded: events were cut off "
                "the end, or one was changed or removed and those after it cannot be vouched for. A trial or review "
                "the ticket needs may be among them, or a later handoff. Run `hook.py audit`; `verified` is not "
                "recorded on a broken log.")
            return 3
        total, bad = receipts.lint(evidence + "\n" + note, repo, domain=lifecycle(repo).get(ticket, {}).get("domain"))
        if bad:
            out(f"[RETURN_RECEIPTS] the evidence cites something that does not exist: {bad}. Not recorded as verified.")
            return 3
        last_trial = lifecycle(repo).get(ticket, {}).get("trial")
        if cfg["verified_requires_trial"] and last_trial != 0:
            out(f"[RETURN_NEEDS_TRIAL] `verified` needs a green merge trial for this ticket (last trial: "
                f"{'none' if last_trial is None else 'exit ' + str(last_trial)}). Run `trial --ticket {ticket} ...` first, "
                f"or record `unmeasured`.")
            return 3
        review = lifecycle(repo).get(ticket, {}).get("review")
        if cfg["verified_requires_review"] and review != "verified":
            named = ((cfg.get("agent_return") or {}).get("review") or {}).get("agents") or [cfg["reviewer_agent"]]
            out(f"[RETURN_NEEDS_REVIEW] `verified` needs the independent reviewer's verdict for this ticket (reviewer: "
                f"{', '.join(named)}; last verdict: {review or 'none'}). Whoever built it cannot also approve it. "
                f"Send the ticket to the reviewer and have its report name the ticket.")
            return 3
    C.log_event(repo, event="return", ticket=ticket, status=status, note=note, evidence=evidence[:300],
                **({"reason": reason} if reason else {}))
    for worktree in {repo, lifecycle(repo).get(ticket, {}).get("worktree") or repo}:     # the ticket is closed: its
        env = C.envelope(worktree)                                                       # envelope no longer binds anyone
        if env and env.get("ticket") == ticket:
            os.remove(os.path.join(worktree, C.ENVELOPE))
    out(f"[RETURN_RECORDED] {ticket} · {status}")
    return 0


def ship(repo, ticket, evidence="", out=print):
    state = lifecycle(repo).get(ticket, {}).get("state")
    if state != "unshipped":
        out(f"[SHIP] {ticket} is `{state}`; only a ticket returned as verified can be shipped")
        return 3
    C.log_event(repo, event="ship", ticket=ticket, evidence=evidence[:300])
    out(f"[SHIPPED] {ticket}. It is done when a human accepts it: `verdict --ticket {ticket} --accept`")
    return 0


def verdict(repo, ticket, accepted, note="", out=print):
    state = lifecycle(repo).get(ticket, {}).get("state")
    if state not in ("shipped", "accepted", "rejected"):
        out(f"[VERDICT] {ticket} is `{state}`; a verdict is given on something that shipped")
        return 3
    if not accepted and len(note.strip()) < 10:
        out("[VERDICT] a rejection needs the reason in --note; it is what the next attempt starts from")
        return 3
    C.log_event(repo, event="verdict", ticket=ticket, accepted=bool(accepted), note=note)
    out(f"[VERDICT] {ticket} · {'accepted' if accepted else 'REJECTED: ' + note}")
    if not accepted:
        out(f"Turn the reason into a lesson so it is not repeated: `lesson add --domain <d> --ticket {ticket} --kind "
            f"rule-leak --text \"...\"`")
    return 0


CLOSE_REASONS = ("abandoned", "superseded", "split", "duplicate", "done")


def close(repo, ticket, reason, note="", remove=False, out=print):
    """The one explicit way to end a ticket before (or instead of) a verdict. A return, a turn limit or a lost session
    only change its status; a closed ticket takes no new handoff and its envelope binds nobody. Closing twice changes
    nothing and writes nothing. With `remove`, its worktree is removed too (never with force: uncommitted work stays)."""
    entry = lifecycle(repo).get(ticket)
    if not entry:
        out(f"[CLOSE] no ticket {ticket} in the event log")
        return 2
    if entry["state"] != "closed":
        C.log_event(repo, event="close", ticket=ticket, reason=reason, note=note, previous=entry["state"])
        out(f"[CLOSED] {ticket} · {reason} (was {entry['state']})")
    else:
        out(f"[CLOSE] {ticket} is already closed")
    wt = entry.get("worktree")
    for folder in {repo, wt or repo}:
        env = C.envelope(folder) if os.path.isdir(folder) else None
        if env and env.get("ticket") == ticket:
            os.remove(os.path.join(folder, C.ENVELOPE))
    if remove and wt and os.path.isdir(wt) and C.same_path(wt) != C.same_path(repo):
        r = C.git_ok("worktree", "remove", wt, cwd=repo)
        if r.returncode != 0:
            out(f"[CLOSE] the worktree {wt} was kept: {(r.stderr or r.stdout).strip()[:200]}. Commit or copy its changes, "
                f"then run close again with --remove.")
            return 3
        out(f"[CLOSE] worktree {wt} removed")
    return 0


def _last_activity(worktree):
    """Newest modification time of anything an agent working there would touch: the worktree's files (dependency and
    build folders skipped) and its own git dir (index, HEAD, refs). None when the worktree is gone."""
    if not worktree or not os.path.isdir(worktree):
        return None
    newest = 0.0
    seen = 0
    for top, dirs, names in os.walk(worktree):
        dirs[:] = [d for d in dirs if d not in C.PRUNE]
        for n in names:
            seen += 1
            try:
                newest = max(newest, os.path.getmtime(os.path.join(top, n)))
            except OSError:
                pass
        if seen > 50000:
            break
    gd = C.git_dir(worktree)
    for n in ("index", "HEAD", "ORIG_HEAD", os.path.join("logs", "HEAD")):   # commits, checkouts and staging touch these
        try:
            newest = max(newest, os.path.getmtime(os.path.join(gd, n)))
        except OSError:
            pass
    return newest or None


def lost(repo, now=None):
    """Open tickets nobody is working on any more -> {ticket: why}. A ticket is lost when its worktree is gone, or when
    nothing in the worktree changed for `lost_after_hours`. An open ticket that is lost would otherwise hold a handoff
    slot for ever."""
    now = now or time.time()
    limit = C.config(repo)["lost_after_hours"] * 3600
    out = {}
    for ticket, e in open_tickets(repo).items():
        wt = e.get("worktree")
        if not wt or not os.path.isdir(wt):
            out[ticket] = f"its worktree {wt} no longer exists"
            continue
        last = _last_activity(wt)
        if last is not None and now - last > limit:
            out[ticket] = f"nothing in {wt} changed for {(now - last) / 3600:.0f} h"
    return out


def recover(repo, out=print, settle=False):
    open_ = open_tickets(repo)
    gone = lost(repo)
    for ticket, e in sorted(open_.items()):
        extra = f" · TURN LIMIT (agentId {e['turn_limit']}): stopped without a report" if e.get("turn_limit") else ""
        if ticket in gone:
            extra += f" · LOST: {gone[ticket]}"
        out(f"OPEN · {ticket} · handed off {e['time']} · worktree {e.get('worktree')}{extra}")
    if not open_:
        out("[RECOVER] no handoff is waiting for a return")
        return 0
    if gone and not settle:
        out(f"[RECOVER] {len(gone)} ticket(s) look lost. `recover --settle` records them as blocked (reason "
            f"lost) and frees their handoff slots; their worktrees are left as they are.")
    if settle:
        for ticket, why in sorted(gone.items()):
            C.log_event(repo, event="return", ticket=ticket, status="blocked", reason="lost", note=why,
                        settled_by="recover")
            out(f"[RECOVER_SETTLED] {ticket} · blocked · lost ({why})")
    return 0
