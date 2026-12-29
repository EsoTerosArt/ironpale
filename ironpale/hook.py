# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Single entry point for hooks and for the command line.

Hooks (read JSON on stdin; exit 2 blocks and sends stderr back to the model):
  path-guard · spin-post · spin-lock · return-check · turn-limit · resume-gate · ledger
  resume-note (SessionStart; prints the resume block after a compaction or a resume; never blocks)
  A guard takes `--tool NAME` after its name when the coding tool calling it is not the default (see tools.py): the
  tool's own field names are turned into the one event the guards read, and the answer into the form that tool reads.
Commands:
  init [--repo DIR] [--purpose code|money|prototype|content] [--stack python|node|go|rust|generic]
       [--force] [--no-claude-md] [--no-templates] [--no-principles]
                                      set a repository up: config from a preset, hooks, agent templates,
                                      PRINCIPLES.md and THREAT_MODEL.md starters
  status [--repo DIR]                 purpose, guards, hooks, open tickets and event counts for tuning
  install | uninstall | check [--repo DIR] [--only NAME ...] [--resume-note] [--tool claude|codex|qoder|gemini|devin]
                                 --resume-note: also the SessionStart resume note (a re-install keeps it)
                                 --tool: write into that tool's own hook settings instead of
                                 .claude/settings.json (only the guards that work under that tool)
  resume [--repo DIR]            read-only: open tickets, last returns and newest lessons from the sealed record
  domains [--suggest | --generate | --check]
                                 specialist agents from the `domains` table in ironpale.json
  handoff --ticket ID --worktree DIR [--domain D] [--touches a,b] [--accept TEXT ...] [--objective TEXT]
          [--base REV] [--force WHY]
  return  --ticket ID --status verified|finding|blocked|unmeasured [--note TEXT] [--evidence TEXT]
  ship    --ticket ID [--evidence TEXT]      the change reached users
  close   --ticket ID --reason abandoned|superseded|split|duplicate|done [--note T] [--remove]
                                             end a ticket explicitly; it takes no new handoff
  verdict --ticket ID (--accept | --reject) [--note WHY]      the human's judgement after shipping
  lesson add --domain D --text T [--ticket ID] [--kind lesson|rule-leak|decision] [--supersedes L-0001]
             [--from-ticket ID | --fingerprint FP]
  recall "<question>" [--domain D] [--k 5]   search project memory (lessons and documents), with sources
  tokens [--days 7] [--by-tool]              tokens per agent type, from Claude Code's transcripts; --by-tool: what
                                             each tool put into context, and how much was a re-read
  recover [--settle]                         open tickets; --settle records lost ones as blocked (reason lost)
  validate [--json]                          every config problem in one pass: unreadable files, unknown keys
  trial  --branch NAME --command "..." [--target NAME] [--timeout SECONDS] [--fresh-baseline]
                                 the target's baseline is reused from a sealed record of the same commit and
                                 command (see trial.py); --fresh-baseline runs it again
  receipts FILE [--strict]
  hypothesis "<text>"            (run by an agent inside its worktree to open the spin lock)
  run [--tail N] [--repo DIR] [--timeout SECONDS] -- <command ...>
                                 run a command; the whole output goes to a log, the screen gets the failing and
                                 error lines and the last N lines (short output whole). Exit code is the command's
  search QUERY [--repo DIR] [--last N] [--log NAME] [--limit K]
                                 find literal text in run logs whose sealed run event still matches; hits print as
                                 run:LOG:LINE, the form receipts check. Exit 0 with hits, 1 with none
  judge --claim T --evidence T --action T [--report FILE] [--ticket ID]
                                 receipt check, then a typed score from the Judge (a signal, not a verdict)
  vault [--secure]               where keys are, their names (never values) and whether they are private;
                                 --secure restricts the key folder and file to your user
  judge-backend [--use anthropic|openai|gemini|custom] [--model M] [--endpoint URL] [--key-name NAME]
                [--effort E] [--reset]
                                 where this machine's Judge is asked (no option: show it); checked before it is saved
  key --set NAME | --remove NAME | --list
                                 store a key without showing it (asked for, or read from a pipe), forget one, or list
                                 the names; kept in your IronPale folder, readable by you only
  calibrate [--builtin] [--repo DIR ...] [--register DIR ...]
                                 derive the Judge's weak/unclear/strong bands from known-answer cases and from your own
                                 cases (labelled by whether the claim held) in every registered project and each --repo;
                                 --builtin scores the built-in set live first; --register adds an installed project to
                                 the registry (`install` does it for new ones) and does nothing else
  ask --type yesno|choice|score --text T --question Q [--option O ...] [--level L ...]
                                 one typed question to the Judge about a text

Run as `python path/to/ironpale/hook.py <name>`; works under `python -I` (it adds its own package to the path).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ironpale import common as C  # noqa: E402
from ironpale import caller, seal, tools  # noqa: E402
from ironpale import resume  # noqa: E402
from ironpale import calibrate, domains, handoff, install, judge, learn, ledger, memory, paths, tokens, vault, project, receipts, return_check, run, spin, trial, turn_limit  # noqa: E402


def _trace(name, data, rc):
    """One line per hook run in the shared git dir, so a hook that never fires is noticed."""
    try:
        root = C.toplevel(data.get("cwd") or os.getcwd())
        if root:
            with open(os.path.join(C.state_dir(root), "hook.log"), "a", encoding="utf-8") as f:
                f.write(f"{name}\trc={rc}\tfields={','.join(sorted(data))}\n")
    except OSError:
        pass


# Guards that run BEFORE a tool call. If one of them cannot run (bad input, a crash), the call is denied: a guard that
# fails open is a guard an agent can walk past. The others run after the fact; a crash there is reported, not looped on.
FAIL_CLOSED = ("path-guard", "spin-lock", "resume-gate")


def _say(tool, name, rc, msg):
    """Give the decision to the tool in the form it reads (see tools.answer). -> the exit code to end with."""
    try:
        code, out, err = tools.answer(tool, name, rc, msg)
    except tools.UnknownTool:                     # no way to know its form: fall back to the exit code and stderr
        code, out, err = rc, "", msg or ""
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    return code


def _crash(name, data, root, what, tool=tools.DEFAULT):
    msg = (f"[IRONPALE_CRASH] the {name} guard could not run ({what}). "
           + ("The call is denied: a guard that cannot run does not let the call through. Fix IronPale "
              "(run its tests) or switch this guard off in ironpale.json." if name in FAIL_CLOSED else
              "Nothing was checked by it this time; the coordinator is told."))
    try:
        if root:
            C.log_event(root, event="alert", text=msg, hook=name, reason="guard_error")
    except OSError:
        pass
    rc = 2 if name in FAIL_CLOSED else 0
    _trace(name, data or {}, rc)
    return _say(tool, name, rc, msg)


def _config_gate(name, data, root):
    """A config that exists but cannot be read means the project's own rules are not in force. The coordinator is told
    once per distinct problem (at Stop, through the alert channel); a sub-agent's calls through the guards that run
    before a tool are denied, so no agent works under rules nobody chose. The main session is not stopped: it has to
    be able to fix the file. -> (rc, message) to return now, or None to go on."""
    errors = C.config_errors(root)
    if not errors:
        return None
    text = "; ".join(f"{e['path']}: {e['message']}" for e in errors)
    import hashlib
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    marker = os.path.join(C.state_dir(root), "config_alert")
    try:
        with open(marker, encoding="utf-8") as f:
            seen = f.read().strip()
    except OSError:
        seen = ""
    if seen != digest:
        C.log_event(root, event="alert", hook=name, reason="config_unreadable",
                    text=f"[IRONPALE_CONFIG] {text}. Until it is fixed, sub-agents are stopped and no ticket is handed "
                         f"off. Run `hook.py validate` after fixing it.")
        with open(marker, "w", encoding="utf-8") as f:
            f.write(digest)
    if name in FAIL_CLOSED and C.is_agent(data, root):
        return 2, (f"[IRONPALE_CONFIG] IronPale project hook: this project's config cannot be read ({text}), so its "
                   f"rules are not in force and the call is denied. Stop and return `blocked: config unreadable`; the "
                   f"coordinator fixes the file.")
    return None


def run_hook(name, tool=tools.DEFAULT):
    data = C.hook_input()
    root = None
    try:
        if data is None:
            return _crash(name, None, C.toplevel(os.getcwd()), "its input was not a JSON object", tool)
        root = C.toplevel(data.get("cwd") or os.getcwd()) if isinstance(data.get("cwd"), str) else None
        events = tools.events(tool, data)         # from here on, every guard reads the same event whatever sent it
        data = events[0]
        root = C.toplevel(data.get("cwd") or os.getcwd())
        C.ORIGIN = f"hook:{name}"
        if root:
            gate = _config_gate(name, data, root)
            if gate:
                _trace(name, data, gate[0])
                return _say(tool, name, gate[0], gate[1])
        if root and name not in C.config(root)["guards"] and name not in C.anchored_guards(root):
            return 0                              # this guard is switched off for this repository
        if name == "return-check":
            rc, messages = return_check.check(data)
            msg = "\n".join(messages)
        else:
            fn = {"path-guard": paths.guard, "spin-post": spin.post, "spin-lock": spin.lock, "turn-limit": turn_limit.stop,
                  "resume-gate": turn_limit.resume, "ledger": ledger.stop}[name]
            for event in events:                  # one call on several files: each file is guarded; a denial answers
                rc, msg = fn(event)
                if rc:
                    data = event
                    break
    except Exception as e:  # noqa: BLE001 — any failure of a guard is reported, and denied where it guards a call
        # `root` is still unknown when the input could not be turned into an event: report where the hook runs
        return _crash(name, data, root or C.toplevel(os.getcwd()), f"{type(e).__name__}: {e}", tool)
    _trace(name, data, rc)
    if rc == 2 and name in FAIL_CLOSED and root:
        _record_denial(root, name, data, msg)
    return _say(tool, name, rc, msg)


def _record_denial(root, name, data, msg):
    """One `deny` event per call a guard stopped, so `status` can say what IronPale stopped. The code and the tool
    only: no path, no command text, nothing from the file. A failure to record never changes the decision."""
    import re
    m = re.search(r"\[([A-Z][A-Z_]+)\]", msg or "")
    try:
        C.log_event(root, event="deny", hook=name, code=m.group(1) if m else "OTHER", tool=data.get("tool_name") or "")
    except Exception:  # noqa: BLE001
        pass


HOOK_NAMES = ("path-guard", "spin-post", "spin-lock", "return-check", "turn-limit", "resume-gate", "ledger")

# Commands that read the ticket record, decide, and append to it. They hold the state lock so two sessions cannot
# both pass a limit check (open handoffs, unshipped work) before either has written its event.
LOCKED = ("handoff", "return", "ship", "verdict", "recover", "close")


def _ticket_command(a, repo):
    if a.cmd == "recover":
        return handoff.recover(repo, settle=a.settle)
    if a.cmd == "handoff":
        return handoff.handoff(repo, a.ticket, a.worktree, a.touches.split(","), a.base, a.objective, a.force,
                               domain=a.domain, accept=a.accept, allow_commands=a.allow_command)
    if a.cmd == "return":
        return handoff.record_return(repo, a.ticket, a.status, a.note, evidence=a.evidence, reason=a.reason)
    if a.cmd == "ship":
        return handoff.ship(repo, a.ticket, a.evidence)
    if a.cmd == "close":
        return handoff.close(repo, a.ticket, a.reason, a.note, a.remove)
    return handoff.verdict(repo, a.ticket, a.accept, a.note)


def validate(repo, as_json=False, out=print):
    """Every problem with the config in one pass. Exit 0 clean, 1 warnings only, 3 errors."""
    problems = C.config_problems(repo)
    if as_json:
        out(json.dumps({"problems": problems}, ensure_ascii=False, indent=1))
    else:
        for p in problems:
            out(f"[{p['code']}] {p['severity']} · {p['path']} · {p['message']}")
        if not problems:
            out("[VALIDATE] config OK")
    if any(p["severity"] == "error" for p in problems):
        return 3
    return 1 if problems else 0


def main(argv=None):
    C.utf8()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 0
    name = argv[0]
    if name == "lesson" and len(argv) > 1 and argv[1] == "add":
        argv = ["lesson"] + argv[2:]
    if name == "resume-note":
        return resume.note()                      # informs, never guards: always exit 0
    if name in HOOK_NAMES:
        return run_hook(name, tools.from_argv(argv[1:]))
    if name == "hypothesis":
        return spin.main(argv)
    if name == "run":
        return run.main(argv[1:])
    if name == "search":
        from ironpale import search
        return search.main(argv[1:])
    if name in ("judge-backend", "key"):          # this machine's Judge setting and keys: a human's commands
        from ironpale import judge_setup
        return (judge_setup.backend_main if name == "judge-backend" else judge_setup.key_main)(argv[1:])
    ap = argparse.ArgumentParser(prog="ironpale")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("install", "uninstall", "check", "recover"):
        p = sub.add_parser(n)
        p.add_argument("--repo", default=".")
        if n != "recover":
            p.add_argument("--tool", default=tools.DEFAULT, choices=sorted(tools.TOOLS),
                           help="the coding tool whose settings get the hooks (default: claude)")
        if n == "install":
            p.add_argument("--only", nargs="*", choices=HOOK_NAMES + install.NOTE_NAMES)
            p.add_argument("--resume-note", action="store_true", help="also install the SessionStart resume note")
        if n == "recover":
            p.add_argument("--settle", action="store_true",
                           help="record lost tickets (worktree gone or idle past lost_after_hours) as blocked")
    p = sub.add_parser("validate")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("init")
    p.add_argument("--repo", default=".")
    p.add_argument("--purpose", default="code", choices=sorted(project.presets.PURPOSES))
    p.add_argument("--stack", choices=sorted(project.presets.STACKS))
    p.add_argument("--force", action="store_true")
    p.add_argument("--no-claude-md", action="store_true")
    p.add_argument("--no-templates", action="store_true", help="do not copy the builder and marshal agent templates")
    p.add_argument("--no-principles", action="store_true", help="do not add PRINCIPLES.md and THREAT_MODEL.md starters")
    p = sub.add_parser("status")
    p.add_argument("--repo", default=".")
    p = sub.add_parser("handoff")
    p.add_argument("--repo", default=".")
    p.add_argument("--ticket", required=True)
    p.add_argument("--worktree", required=True)
    p.add_argument("--touches", default="", help="comma-separated paths the agent may change (default: the domain's)")
    p.add_argument("--domain")
    p.add_argument("--accept", action="append", default=[], help="an acceptance item; repeat for more")
    p.add_argument("--base")
    p.add_argument("--objective", default="")
    p.add_argument("--force")
    p.add_argument("--allow-command", action="append", default=[],
                   help="a full-match regex for one shell command this ticket may run despite agent_commands_denied")
    p = sub.add_parser("return")
    p.add_argument("--repo", default=".")
    p.add_argument("--ticket", required=True)
    p.add_argument("--status", required=True, choices=handoff.STATUSES)
    p.add_argument("--note", default="")
    p.add_argument("--evidence", default="")
    p.add_argument("--reason", choices=C.REASONS, help="why it came back this way (a code; the note says the rest)")
    p = sub.add_parser("close")
    p.add_argument("--repo", default=".")
    p.add_argument("--ticket", required=True)
    p.add_argument("--reason", required=True, choices=handoff.CLOSE_REASONS)
    p.add_argument("--note", default="")
    p.add_argument("--remove", action="store_true", help="also remove its worktree (never forced)")
    p = sub.add_parser("ship")
    p.add_argument("--repo", default=".")
    p.add_argument("--ticket", required=True)
    p.add_argument("--evidence", default="")
    p = sub.add_parser("verdict")
    p.add_argument("--repo", default=".")
    p.add_argument("--ticket", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--accept", action="store_true")
    g.add_argument("--reject", action="store_true")
    p.add_argument("--note", default="")
    p = sub.add_parser("domains")
    p.add_argument("--repo", default=".")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--suggest", action="store_true")
    g.add_argument("--generate", action="store_true")
    g.add_argument("--check", action="store_true")
    p = sub.add_parser("lesson")
    p.add_argument("--repo", default=".")
    p.add_argument("--domain", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--ticket", default="")
    p.add_argument("--kind", default="lesson", choices=learn.KINDS)
    p.add_argument("--supersedes")
    p.add_argument("--fingerprint")
    p.add_argument("--from-ticket")
    p = sub.add_parser("recall")
    p.add_argument("query")
    p.add_argument("--repo", default=".")
    p.add_argument("--domain")
    p.add_argument("--k", type=int, default=5)
    p = sub.add_parser("tokens")
    p.add_argument("--repo", default=".")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--by-tool", action="store_true", help="what each tool put into sub-agents' context, and re-reads")
    p = sub.add_parser("trial")
    p.add_argument("--ticket")
    p.add_argument("--repo", default=".")
    p.add_argument("--branch", required=True)
    p.add_argument("--command", required=True)
    p.add_argument("--target")
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--fresh-baseline", action="store_true", help="run the command on the target even when a sealed "
                   "baseline of the same commit and command could be reused")
    p = sub.add_parser("judge")
    p.add_argument("--repo", default=".")
    for name in ("claim", "evidence", "action"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--report")
    p.add_argument("--ticket")
    p = sub.add_parser("ask")
    p.add_argument("--repo", default=".")
    p.add_argument("--type", required=True, choices=("yesno", "choice", "score"))
    p.add_argument("--text", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--option", action="append", default=[])
    p.add_argument("--level", action="append", default=[])
    p = sub.add_parser("calibrate")
    p.add_argument("--repo", action="append", dest="repos", help="a project to read own cases from; repeat for more")
    p.add_argument("--builtin", action="store_true")
    p.add_argument("--register", action="append", default=[], metavar="DIR",
                   help="record an installed project in the registry calibrate reads; repeat for more")
    p = sub.add_parser("vault")
    p.add_argument("--secure", action="store_true")
    p.add_argument("--repo", default=".")
    p = sub.add_parser("receipts")
    p.add_argument("file")
    p.add_argument("--repo", default=".")
    p.add_argument("--strict", action="store_true")
    p = sub.add_parser("audit")
    p.add_argument("--repo", default=".")
    p = sub.add_parser("resume")
    p.add_argument("--repo", default=".")
    a = ap.parse_args(argv)
    if a.cmd == "calibrate":
        a.repo = (a.repos or ["."])[0]
    repo = C.toplevel(os.path.abspath(a.repo)) or os.path.abspath(a.repo)
    rc = caller.gate(a.cmd, argv, getattr(a, "ticket", None) or "", repo)
    if rc:
        return rc
    if a.cmd == "audit":
        return seal.report(repo)
    if a.cmd == "resume":
        return resume.show(repo)
    if a.cmd == "init":
        return project.init(repo, a.purpose, a.stack, a.force, not a.no_claude_md, templates=not a.no_templates,
                            principles=not a.no_principles)
    if a.cmd == "status":
        return project.status(repo)
    if a.cmd == "install":
        if a.resume_note and a.tool != tools.DEFAULT:
            print("[INSTALL] --resume-note is for Claude Code only", file=sys.stderr)
            return 2
        return install.install(repo, only=a.only, resume_note=a.resume_note, tool=a.tool)
    if a.cmd == "uninstall":
        return install.uninstall(repo, tool=a.tool)
    if a.cmd == "check":
        return install.check(repo, tool=a.tool)
    if a.cmd == "validate":
        return validate(repo, a.json)
    if a.cmd in LOCKED:
        try:
            with C.state_lock(repo):
                return _ticket_command(a, repo)
        except C.Busy as e:
            print(f"[IRONPALE_BUSY] {e}", file=sys.stderr)
            return 4
    if a.cmd == "domains":
        return domains.suggest(repo) if a.suggest else domains.check(repo) if a.check else domains.generate(repo)
    if a.cmd == "lesson":
        return learn.add(repo, a.domain, a.text, a.ticket, a.kind, a.fingerprint, a.supersedes, a.from_ticket)
    if a.cmd == "recall":
        return memory.show(repo, a.query, a.domain, a.k)
    if a.cmd == "tokens":
        return tokens.report_by_tool(repo, a.days) if a.by_tool else tokens.report(repo, a.days)
    if a.cmd == "calibrate":
        if a.register:
            return calibrate.register(a.register)
        others = [C.toplevel(os.path.abspath(r)) or os.path.abspath(r) for r in (a.repos or [])[1:]]
        return calibrate.calibrate(repo, a.builtin, repos=others)
    if a.cmd == "vault":
        return vault.secure() if a.secure else vault.audit()
    if a.cmd == "judge":
        return judge.judge_claim(a.claim, a.evidence, a.action, repo, a.report, a.ticket)
    if a.cmd == "ask":
        try:
            print(json.dumps(judge.one(a.type, a.text, a.question, a.option, a.level, repo), ensure_ascii=False))
            return 0
        except judge.JudgeError as e:
            print(f"[JUDGE] no answer: {e}", file=sys.stderr)
            return 3
    if a.cmd == "trial":
        return trial.trial(repo, a.branch, a.command, a.target, a.timeout, ticket=a.ticket,
                           fresh_baseline=a.fresh_baseline)
    total, bad = receipts.lint(open(a.file, encoding="utf-8", errors="replace").read(), repo)
    print(receipts.summary(total, bad))
    return 3 if (bad and a.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
