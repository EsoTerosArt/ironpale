# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Merge trial. Runs a ticket's check command on a throwaway merge and blames the branch only for NEW failures.

Endless regression loops mostly come from an agent trying to fix failures it did not cause. The trial merges the branch
into a temporary copy of the target, runs the command there, and if it fails runs the same command on the target alone.
Only tests that fail after the merge and pass on the target count against the branch.

Baseline reuse. Each baseline run is logged as a sealed `trial_baseline` event: the target commit, the sha256 of the
exact command text, the exit code, the failing test ids (at most MAX_FAILING; `complete` says whether all fit) and
whether it was measured at all. A later trial of the same target commit with the same command reads that event through
the trusted reader (`C.events`, never the raw log) and does not run the command on the target again. Never reused: a
different commit or command, an event the seal does not vouch for (forged, edited, moved), a baseline that timed out
or could not be read, a record cut short, or `fresh_baseline` (`--fresh-baseline`). And never to EXCUSE a failure: when
any test failing after the merge is on the recorded list, the baseline is run now. A recorded failure could have been
an environment glitch, and declaring a real break pre-existing on its word would be a false green. So a reused baseline
can only call more failures new than a fresh one would (at worst a false red, which the re-run below then checks),
never fewer. The merged runs are never skipped.

When the merged run shows NEW failures, the merged state is run once more (the merge is redone, the tree cleaned). Only
failures that repeat count against the branch (RED, exit 3). If none repeat they are flaky: the result is UNMEASURED
(exit 4), not green, because a result that does not repeat proves nothing either way. Flaky names go in the trial event
as `flaky`. A green first run, a conflict and failures that all pre-exist are never re-run.

Exit codes: 0 green (possibly with declared pre-existing failures) · 1 merge conflict · 3 red · 4 unmeasured.
The target branch, the branch under trial and the working tree are never changed.
"""
import hashlib
import os
import subprocess
import tempfile

from . import common as C
from . import vault
from .spin import failing_tests

# A baseline record keeps at most this many failing test ids; a longer list is recorded cut short and never reused.
MAX_FAILING = 500
MAX_ID = 300


def run(command, cwd, timeout):
    # No bytecode: the merged run and the baseline run share one directory, and a stale .pyc (same size, same second)
    # made the baseline load the BRANCH's code, so a real break looked pre-existing (false green; caught by a test).
    # Project commands do not inherit key-like environment variables (a test must not be able to read your keys).
    env = {**vault.clean_env(), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        r = subprocess.run(command, cwd=cwd, shell=True, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, timeout=timeout)
        return r.stdout + "\n" + r.stderr, r.returncode
    except subprocess.TimeoutExpired:
        return "", None


def command_digest(command):
    return hashlib.sha256(command.encode("utf-8")).hexdigest()


def record_baseline(repo, commit, command, rc, failing, measured, timed_out=False):
    """Log the baseline just run on the target as a sealed `trial_baseline` event (see the module doc)."""
    failing = sorted(failing)
    complete = len(failing) <= MAX_FAILING and all(len(t) <= MAX_ID for t in failing)
    kept = [t[:MAX_ID] for t in failing[:MAX_FAILING]]
    C.log_event(repo, event="trial_baseline", commit=commit, command_sha256=command_digest(command), rc=rc,
                failing=kept, complete=complete, measured=bool(measured), timed_out=bool(timed_out))


def recorded_baseline(repo, commit, command):
    """The last trusted, measured, complete baseline of this commit and command -> (failing set, time), else None.
    Only the trusted reader, and only a sealed line: the reader passes over any line the seal does not vouch for, and
    a line with no seal at all (a log written before sealing began, or with no key) is never enough to skip a run."""
    digest = command_digest(command)
    for e in reversed(C.events(repo)):
        if e.get("event") != "trial_baseline" or e.get("commit") != commit or e.get("command_sha256") != digest:
            continue
        failing, rc = e.get("failing"), e.get("rc")
        if (not isinstance(e.get("seal"), str) or e.get("measured") is not True or e.get("complete") is not True or e.get("timed_out") is not False
                or not isinstance(rc, int) or isinstance(rc, bool) or not isinstance(failing, list)
                or not all(isinstance(t, str) for t in failing) or (rc != 0 and not failing)):
            return None                  # the latest record for this commit and command decides; it is not usable
        return set(failing), str(e.get("time") or "?")
    return None


TRIAL_REASONS = {0: "green", 1: "conflict", 3: "new_failures", 4: "unmeasured"}


def trial(repo, branch, command, target=None, timeout=1800, out=print, ticket=None, fresh_baseline=False):
    """Run the trial and, when a ticket is named, log the result: `return --status verified` relies on it.
    `fresh_baseline`: run the command on the target even when a recorded baseline could be reused."""
    rc, flaky = _trial(repo, branch, command, target, timeout, out, fresh_baseline)
    extra = {"flaky": flaky} if flaky else {}
    C.log_event(repo, event="trial", ticket=ticket, branch=branch, rc=rc, reason=TRIAL_REASONS.get(rc, "unknown"), **extra)
    return rc


def _second_merged_run(command, branch, tmp, timeout, extra):
    """Run the merged state again (the baseline run undid the merge). -> set of failing tests, or a str saying why not."""
    C.git_ok("merge", "--abort", cwd=tmp)
    C.git_ok("clean", "-fdxq", cwd=tmp)
    if C.git("status", "--porcelain", "--untracked-files=no", cwd=tmp).strip():
        return "the tree was not clean after the baseline run"
    if C.git_ok("merge", "--no-commit", "--no-ff", branch, cwd=tmp).returncode != 0:
        return "the merge could not be redone"
    output, rc = run(command, tmp, timeout)
    if rc is None:
        return f"command timed out after {timeout}s"
    failing = failing_tests(output, extra)[0]
    if rc != 0 and not failing:
        return f"re-run could not be read (exit {rc}, no failing test identified)"
    return set(failing)


def _trial(repo, branch, command, target=None, timeout=1800, out=print, fresh_baseline=False):
    target = target or C.target_branch(repo)
    tmp = tempfile.mkdtemp(prefix="ironpale_trial_")
    os.rmdir(tmp)
    if C.git_ok("worktree", "add", "--detach", tmp, target, cwd=repo).returncode != 0:
        out(f"TRIAL UNMEASURED · could not create a temporary copy of {target}")
        return 4, []
    try:
        if C.git_ok("merge", "--no-commit", "--no-ff", branch, cwd=tmp).returncode != 0:
            conflicted = C.git("diff", "--name-only", "--diff-filter=U", cwd=tmp).split()
            out(f"TRIAL CONFLICT · {branch} · {conflicted} (command not run)")
            return 1, []
        output, rc = run(command, tmp, timeout)
        if rc == 0:
            out(f"TRIAL GREEN · {branch}")
            return 0, []
        if rc is None:
            out(f"TRIAL UNMEASURED · {branch} · command timed out after {timeout}s")
            return 4, []
        extra = C.config(repo)["extra_failing_regex"]
        failing, _green = failing_tests(output, extra)
        if not failing:
            out(f"TRIAL UNMEASURED · {branch} · command failed (exit {rc}) but no failing test could be identified")
            return 4, []
        sha = C.git("rev-parse", "HEAD", cwd=tmp).strip()       # the commit of the copy the merge sits on
        recorded = None if fresh_baseline else recorded_baseline(repo, sha, command)
        if recorded and recorded[0] & set(failing):
            out(f"[TRIAL_BASELINE] the recorded baseline of {target} lists failures seen here too; run again, a "
                f"recorded failure never excuses one now")
            recorded = None
        if recorded:
            before = recorded[0]
            out(f"[TRIAL_BASELINE] baseline reused from {recorded[1]} (sealed trial_baseline, {target} {sha[:12]}, "
                f"same command): {len(before)} failing" + (" (cached clean); not re-run" if not before else
                                                           ", none of them failing here; not re-run"))
        else:
            C.git_ok("merge", "--abort", cwd=tmp)
            C.git_ok("clean", "-fdxq", cwd=tmp)      # drop build output and caches the merged run left behind
            if C.git("status", "--porcelain", "--untracked-files=no", cwd=tmp).strip():
                out("TRIAL UNMEASURED · the merge could not be undone, so the baseline cannot be measured")
                return 4, []
            base_output, base_rc = run(command, tmp, timeout)
            if base_rc is None:
                record_baseline(repo, sha, command, None, [], measured=False, timed_out=True)
                out(f"TRIAL UNMEASURED · {branch} · the baseline on {target} timed out after {timeout}s")
                return 4, []
            before = set(failing_tests(base_output, extra)[0])
            if base_rc != 0 and not before:
                record_baseline(repo, sha, command, base_rc, [], measured=False)
                out(f"TRIAL UNMEASURED · the command also fails on {target} (exit {base_rc}) and its failures could not "
                    f"be identified")
                return 4, []
            record_baseline(repo, sha, command, base_rc, before, measured=True)
            out(f"[TRIAL_BASELINE] same command on {target}: exit {base_rc}, {len(before)} failing")
        new = sorted(set(failing) - before)
        old = sorted(set(failing) & before)
        if new:
            again = _second_merged_run(command, branch, tmp, timeout, extra)
            if isinstance(again, str):
                out(f"TRIAL UNMEASURED · {branch} · new failures {new} could not be re-run to check them: {again}")
                return 4, []
            steady = [t for t in new if t in again]
            flaky = [t for t in new if t not in again]
            if not steady:
                out(f"TRIAL UNMEASURED · {branch} · new failures did not repeat on a second run (flaky): {flaky}")
                return 4, flaky
            out(f"TRIAL RED · {branch} · NEW failures {steady}" + (f" · also failing on {target} (not this branch): {old}" if old else "")
                + (f" · did not repeat on a second run (flaky): {flaky}" if flaky else ""))
            return 3, flaky
        out(f"TRIAL GREEN · {branch} · declared pre-existing failures on {target}: {old}")
        return 0, []
    finally:
        C.git_ok("merge", "--abort", cwd=tmp)
        C.git_ok("worktree", "remove", "--force", tmp, cwd=repo)
        C.git_ok("worktree", "prune", cwd=repo)
