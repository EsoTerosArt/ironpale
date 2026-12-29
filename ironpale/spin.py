# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Spin breaker. Catches an agent that keeps trying to pass the same failing gate, without spending model tokens.

Active only inside a handed-off worktree (one with a task envelope). After each test run it fingerprints the set of
failing tests and the code state (diff against the envelope's base commit, so intermediate commits do not change it).

  T1  same failure, changed code, N times in a row      "the fix does not fix"
  T2  failing count has not improved over N attempts    (only runs with changed code count as attempts)
  T3  the code returned to a state already tried        oscillation
  T5  the same code was run N times                     re-running without changing anything

On a trigger, file edits are locked (PreToolUse denies Edit/Write). The lock opens only when the agent records a new,
different hypothesis. After the configured number of hypotheses the lock is permanent for that worktree: the agent must
return `blocked: spin`. A clean restart means a new worktree, which the coordinator decides.

Hooks cannot persuade an agent (in testing, a sub-agent treated a hook's instructions as injected text and ignored
them), so this guard locks instead of asking. A shell can still write files where there is no sandbox; the return check
catches code that changed while the lock was on.
"""
import difflib
import hashlib
import json
import os
import re
import sys

from . import common as C

FAILING = [
    re.compile(r"^(?:FAIL|ERROR): (\S+) \(([^)]+)\)", re.M),          # unittest: "FAIL: test_a (mod.Class.test_a)"
    re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)", re.M),                 # pytest
    re.compile(r"^--- FAIL: (\S+)", re.M),                             # go test
    re.compile(r"^test (\S+) \.\.\. FAILED", re.M),                    # cargo test
    re.compile(r"^\s*[✕×] (.+?)(?: \(\d+ ?m?s\))?$", re.M),            # jest / vitest
]
GREEN = [re.compile(p, re.M) for p in (r"^OK\b", r"\b\d+ passed\b", r"^ok\s+\S+", r"^test result: ok", r"^Tests:.*\bpassed\b")]
RED_HINT = re.compile(r"\bfailed\b|\bFAILED\b|^FAIL\b", re.M)
EXCEPTION = re.compile(r"^(\w+(?:Error|Exception|Failure)):", re.M)
REASON = {"T1": "same failure after the code changed: the fix does not fix it",
          "T2": "the number of failing tests has not gone down over several attempts",
          "T3": "the code went back to a state that was already tried (oscillation)",
          "T5": "the same code was run again without any change"}


def failing_tests(output, extra=()):
    """Test output -> (sorted failing ids, is_green). ([], False) means it could not be measured.
    `extra`: project regexes (config `extra_failing_regex`), each with one capture group for the test id."""
    ids = set()
    for pattern in extra:
        ids.update(m.strip() for m in re.findall(pattern, output, re.M))
    for name, where in FAILING[0].findall(output):
        ids.add(where if where.endswith("." + name) else f"{where}.{name}")
    for rx in FAILING[1:]:
        ids.update(m.strip() for m in rx.findall(output))
    green = not ids and any(rx.search(output) for rx in GREEN) and not RED_HINT.search(output)
    return sorted(ids), green


def failure_fingerprint(ids, output):
    exc = EXCEPTION.search(output)
    return hashlib.sha1(("|".join(ids) + "#" + (exc.group(1) if exc else "")).encode("utf-8")).hexdigest()[:16]


def tree_fingerprint(root):
    """Content fingerprint of the working tree, relative to the envelope's base commit."""
    env = C.envelope(root) or {}
    h = hashlib.sha1(C.git("diff", env.get("base") or "HEAD", cwd=root).encode("utf-8"))
    for f in sorted(C.git("ls-files", "--others", "--exclude-standard", cwd=root).split("\n")):
        if f and f != C.ENVELOPE:
            h.update(f.encode("utf-8") + C.git("hash-object", f, cwd=root).strip().encode("utf-8"))
    return h.hexdigest()[:16]


def empty_state():
    return {"last": None, "t1": 0, "t2": 0, "t5": 0, "best": None, "trees": [], "lock": None, "hypotheses": []}


def update(state, fingerprint, n_failing, tree, green, limits):
    """Pure state transition -> (new state, trigger or None)."""
    s = json.loads(json.dumps(state))
    if green:
        s.update(last=None, t1=0, t2=0, t5=0, best=None, trees=[])
        return s, None
    last = s["last"]
    changed = not last or last["tree"] != tree
    if last and last["fp"] == fingerprint:
        if changed:
            s["t1"], s["t5"] = s["t1"] + 1, 0
        else:
            s["t5"] += 1
    else:
        s["t1"], s["t5"] = 0, 0
    if s["best"] is None or n_failing < s["best"]:
        s["best"], s["t2"] = n_failing, 0
    elif changed:
        s["t2"] += 1
    oscillated = tree in s["trees"][:-1] and changed
    if tree not in s["trees"]:
        s["trees"].append(tree)
    trigger = None
    if s["t1"] >= limits["same_failure_changed_code"]:
        trigger = "T1"
    elif oscillated:
        trigger = "T3"
    elif s["t2"] >= limits["no_progress"]:
        trigger = "T2"
    elif s["t5"] + 1 >= limits["same_code_reruns"]:
        trigger = "T5"
    s["last"] = {"fp": fingerprint, "tree": tree, "n": n_failing}
    return s, trigger


def locate(cwd):
    """-> (worktree root, state file) or (None, None) when this is not a handed-off worktree."""
    root = C.toplevel(cwd)
    if not root or C.envelope(root) is None:
        return None, None
    return root, os.path.join(C.git_dir(root), "ironpale_spin.json")


def load(path):
    try:
        return {**empty_state(), **json.load(open(path, encoding="utf-8"))}
    except (OSError, ValueError):
        return empty_state()


def save(path, state):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def known_lessons(root, state):
    """Lessons recorded for this exact failure (same fingerprint). An exact lookup: no search, no tokens."""
    if not root or not state.get("last"):
        return ""
    from . import memory
    found = memory.by_fingerprint(root, state["last"]["fp"])
    if not found:
        return ""
    return " This exact failure was seen before; start from what was learned then: " + " | ".join(
        f"{e['id']} ({e['source']}): {e['text']}" for e in found[:3])


def lock_message(state, allowed, root=None):
    reason = REASON.get(state["lock"], state["lock"])
    left = allowed - len(state["hypotheses"])
    cli = C.cli()
    if left <= 0:
        return (f"[SPIN_BLOCKED] IronPale project hook: {reason}. {allowed} hypotheses were tried; file edits stay "
                f"locked in this worktree. Do not try again. Return `blocked: spin` with the three report sections, "
                f"the hypotheses you tried and the last failing test. An honest blocked return is never penalised.")
    tried = "; ".join(state["hypotheses"]) or "none"
    return (f"[SPIN_LOCK] IronPale project hook: {reason}. File edits are locked (diagnosis mode). Read the code and "
            f"find the root cause, then record a new, falsifiable hypothesis that differs from the earlier ones: "
            f"`{cli} hypothesis \"<hypothesis>\"` ({left} left; tried: {tried}). Only that opens the lock."
            + known_lessons(root, state))


def post(data):
    """PostToolUse (Bash/PowerShell)."""
    command = (data.get("tool_input") or {}).get("command") or ""
    root, path = locate(data.get("cwd") or os.getcwd())
    if not root or not C.bound(C.envelope(root), data, root):
        return 0, ""
    cfg = C.config(root)
    if not re.search(cfg["test_command_regex"], command):
        return 0, ""
    resp = data.get("tool_response") or {}
    output = (resp.get("stdout") or "") + "\n" + (resp.get("stderr") or "") if isinstance(resp, dict) else str(resp)
    ids, green = failing_tests(output, cfg["extra_failing_regex"])
    if not ids and not green:
        return 0, ""          # unmeasured: counters do not move
    state = load(path)
    state, trigger = update(state, failure_fingerprint(ids, output), len(ids), tree_fingerprint(root), green, cfg["spin"])
    if trigger and not state["lock"]:
        state["lock"] = trigger
        C.log_event(root, event="spin", ticket=(C.envelope(root) or {}).get("ticket"), trigger=trigger, failing=ids[:10],
                    hypotheses=len(state["hypotheses"]), fp=state["last"]["fp"])
    save(path, state)
    return (2, lock_message(state, cfg["hypotheses_per_worktree"], root)) if state["lock"] else (0, "")


def lock(data):
    """PreToolUse (Edit/Write): deny while locked."""
    root, path = locate(data.get("cwd") or os.getcwd())
    if not root or not C.bound(C.envelope(root), data, root):
        return 0, ""
    state = load(path)
    return (2, lock_message(state, C.config(root)["hypotheses_per_worktree"], root)) if state["lock"] else (0, "")


def differs(new, old):
    norm = lambda t: re.sub(r"\s+", " ", t.lower()).strip()  # noqa: E731
    return all(difflib.SequenceMatcher(None, norm(new), norm(o)).ratio() < 0.8 for o in old)


def hypothesis(text, cwd):
    root, path = locate(cwd)
    if not root:
        return 3, "[SPIN] not a handed-off worktree (no envelope)"
    state, allowed = load(path), C.config(root)["hypotheses_per_worktree"]
    if not state["lock"]:
        return 0, "[SPIN] no lock; no hypothesis needed"
    if len(state["hypotheses"]) >= allowed:
        return 3, lock_message(state, allowed)
    if len(text.strip()) < 20:
        return 3, "[SPIN_HYPOTHESIS_REJECTED] too short: say what breaks, why, and what observation would prove it wrong"
    if not differs(text, state["hypotheses"]):
        return 3, "[SPIN_HYPOTHESIS_REJECTED] nearly the same as an earlier one: propose a different root cause"
    state["hypotheses"].append(text.strip())
    state.update(lock=None, t1=0, t2=0, t5=0, best=None)
    save(path, state)
    C.log_event(root, event="spin_hypothesis", ticket=(C.envelope(root) or {}).get("ticket"),
                number=len(state["hypotheses"]), text=text.strip()[:300])
    return 0, f"[SPIN] hypothesis {len(state['hypotheses'])}/{allowed} recorded; edits unlocked"


def bypassed(root):
    """Used by the return check: the lock is on but the code differs from the last measured state."""
    _r, path = locate(root)
    if not path or not os.path.exists(path):
        return False
    state = load(path)
    return bool(state["lock"] and state["last"] and tree_fingerprint(root) != state["last"]["tree"])


def main(argv):
    if argv and argv[0] == "hypothesis":
        rc, msg = hypothesis(" ".join(argv[1:]), os.getcwd())
        print(msg, file=sys.stderr if rc else sys.stdout)
        return rc
    return 0
