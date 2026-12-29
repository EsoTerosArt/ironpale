# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Run a command and show an agent only what it needs from the output: the failures and the end.

Shell output is often the largest share of what tools put into an agent's context.
A test run that prints 3,000 lines costs the agent its context; it needs the failing tests and the summary, not the
passes. `hook.py run -- <command>` runs the command, keeps the whole output in a log under the state dir, and prints:

  short output  (at most 2 x tail lines and MAX_SHOWN_CHARS characters)    the output as it is
  long output   a header `[RUN] exit <rc> · <n> lines · full output: <log>`, the failing-test and error lines that
                come before the tail (at most MAX_FAILURE_LINES, each once, in order), then the last `tail` lines

Every shown line is cut at MAX_LINE_CHARS, and long output at MAX_SHOWN_CHARS in all (the end of the tail and the
failing lines are kept first). The tail is 1 to 400 lines (common.RUN_TAIL_RANGE). The exit code is the command's;
on a timeout the whole process tree is stopped and the exit code is 124. The tail keeps the runner's summary line, so
the spin breaker still counts failures and greens from what was printed. Only the newest KEEP_LOGS logs are kept.

`run` does not run IronPale's own commands (RUN_NESTED): the guards read what `run` would start as a command of its
own, and this is the second lock on the same door.
"""
import hashlib
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time

from . import common as C
from .spin import failing_tests

KEEP_LOGS = 20
MAX_FAILURE_LINES = 60
MAX_LINE_CHARS = 2000
MAX_SHOWN_CHARS = 40000
TIMEOUT_RC = 124
# Lines that look like an error or a traceback, besides the failing-test lines the spin breaker reads.
ERROR_LINE = re.compile(r"^\s*(?:Traceback \(most recent call last\)|File \"[^\"]+\", line \d+|(?:FAILED|FAIL|ERROR)\b"
                        r"|[\w.]*(?:Error|Exception|Failure)\b:|panic:)|\berror(?:\[\w+\])?:")


def command_text(words):
    """One word is the command as written; several are joined the way this platform's shell reads them."""
    if len(words) == 1:
        return words[0]
    return subprocess.list2cmdline(words) if os.name == "nt" else shlex.join(words)


def failure_lines(lines, extra=(), limit=MAX_FAILURE_LINES):
    """Failing-test lines and error lines, each text once, in order. Failing-test lines are kept first when there are
    more than `limit`, so what the spin breaker counts survives the cut. -> (lines, how many were left out)."""
    tests, errors, seen = [], [], set()
    for i, line in enumerate(lines):
        if not line.strip() or line in seen:
            continue
        if failing_tests(line, extra)[0]:
            tests.append(i)
        elif ERROR_LINE.search(line):
            errors.append(i)
        else:
            continue
        seen.add(line)
    keep = sorted(tests[:limit] + errors[:max(0, limit - len(tests))])
    return [lines[i] for i in keep], len(tests) + len(errors) - len(keep)


def cut(line):
    return line if len(line) <= MAX_LINE_CHARS else f"{line[:MAX_LINE_CHARS]} … ({len(line) - MAX_LINE_CHARS} chars cut)"


def tail_lines(value):
    """The tail, clamped to RUN_TAIL_RANGE: 0 would hide every failure, 100000 would undo the trimming."""
    lo, hi = C.RUN_TAIL_RANGE
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return C.DEFAULTS["run_tail_lines"]


def view(lines, rc, tail, log, extra=()):
    """-> the lines to show for this output."""
    shown = [cut(x) for x in lines]
    if len(lines) <= 2 * tail and sum(len(x) + 1 for x in shown) <= MAX_SHOWN_CHARS:
        return shown
    out = [f"[RUN] exit {rc} · {len(lines)} lines · full output: {log}"]
    budget = MAX_SHOWN_CHARS - 400
    found, left_out = failure_lines(lines[:-tail], extra)
    kept, used = [], 0
    for line in map(cut, found):              # failing lines take at most half the room, in order
        if used + len(line) + 1 > budget // 2:
            break
        kept.append(line)
        used += len(line) + 1
    left_out += len(found) - len(kept)
    last = []
    for line in reversed(shown[-tail:]):      # the end first: it holds the summary
        if last and used + len(line) + 1 > budget:
            break
        last.insert(0, line)
        used += len(line) + 1
    if kept:
        out.append(f"[RUN] failing and error lines before the last {tail}"
                   + (f" ({left_out} more in the log)" if left_out else "") + ":")
        out += kept
    out.append(f"[RUN] last {len(last)} lines" + (f" (of {tail}; cut at {MAX_SHOWN_CHARS} characters)"
                                                  if len(last) < min(tail, len(lines)) else "") + ":")
    return out + last


def log_lines(data):
    """A run log's lines, as `run` counts them and as `search` and receipts number them (from 1). A line ends at a
    newline only, the way an editor and ordinary file citations count: a lone carriage return (a progress bar), a form
    feed or U+2028 inside the output does not start a new line."""
    lines = data.decode("utf-8", errors="replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _logs(folder):
    return sorted(f for f in os.listdir(folder) if f.endswith(".log"))


def rotate(folder, keep=KEEP_LOGS):
    for name in _logs(folder)[:-keep]:
        try:
            os.remove(os.path.join(folder, name))
        except OSError:
            pass


def _stop_tree(proc):
    """Stop the shell and everything it started: killing the shell alone leaves its children running (Windows)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def run(repo, words, tail=None, cwd=None, timeout=1800, out=print):
    """Run `words` (see `command_text`) with the shell in `cwd`, log all of it, print what an agent needs."""
    from .shell_guard import ironpale_calls
    text = command_text(words)
    if ironpale_calls(text, strict=False):
        out(f"[RUN_NESTED] `run` does not run IronPale commands: `{text[:160]}`. Run that command directly, where "
            f"the guards read it.")
        return 2
    root = C.toplevel(os.path.abspath(repo or "."))
    cfg = C.config(root or os.path.abspath(repo or "."))
    tail = tail_lines(cfg["run_tail_lines"] if tail is None else tail)
    folder = os.path.join(C.state_dir(root) if root else os.path.join(tempfile.gettempdir(), "ironpale"), "runs")
    os.makedirs(folder, exist_ok=True)
    stem, n = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}", 1
    while True:                                # a log is never written over: its name and sha256 are sealed
        log = os.path.join(folder, f"{stem}{'' if n == 1 else f'x{n}'}.log")
        try:
            f = open(log, "xb")
            break
        except FileExistsError:
            n += 1
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    timed_out = False
    with f:                 # straight to the file: the log holds what ran even if this is killed
        proc = subprocess.Popen(text, shell=True, cwd=cwd or os.getcwd(), env=env, stdout=f, stderr=subprocess.STDOUT,
                                **({} if os.name == "nt" else {"start_new_session": True}))
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop_tree(proc)
            rc, timed_out = TIMEOUT_RC, True
    rotate(folder)
    with open(log, "rb") as f:                 # the file is closed: this is the log as written, and what is sealed
        data = f.read()
    lines = log_lines(data)
    shown = ([f"[RUN] timed out after {timeout}s; the command and what it started were stopped · full output so far: "
              f"{log}"] if timed_out else []) + view(lines, rc, tail, log, cfg["extra_failing_regex"])
    for line in shown:
        out(line)
    if root:
        C.log_event(root, event="run", rc=rc, lines=len(lines), shown=len(shown), log=os.path.basename(log),
                    sha256=hashlib.sha256(data).hexdigest(), command=text[:300])
    return rc


USAGE = "usage: hook.py run [--tail N] [--repo DIR] [--timeout SECONDS] -- <command ...>"


def main(argv):
    """`run [--tail N] [--repo R] [--timeout S] -- <command...>`. The `--` is required: everything after it is the
    command, so its own options are never read as IronPale's."""
    import argparse
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        print(f"[RUN] {USAGE}", file=sys.stderr)
        return 2
    i = argv.index("--")
    ap = argparse.ArgumentParser(prog="hook.py run", usage=USAGE)
    ap.add_argument("--tail", type=int)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--timeout", type=int, default=1800)
    a = ap.parse_args(argv[:i])
    if a.tail is not None and a.tail < C.RUN_TAIL_RANGE[0]:
        print(f"[RUN] --tail must be at least {C.RUN_TAIL_RANGE[0]}: the end of the output holds the summary and the "
              f"failures. {USAGE}", file=sys.stderr)
        return 2
    return run(a.repo, argv[i + 1:], a.tail, timeout=a.timeout)
