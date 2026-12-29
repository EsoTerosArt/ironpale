"""Parallel test runner: each test module in its own process, several at once.

    python tests/fast.py [-j N] [--timeout SECONDS] [MODULE ...]        (or: python -m tests.fast ...)

Every module gets its own IRONPALE_HOME (so its own seal key and machine config), its own IRONPALE_CLAUDE_PROJECTS
and its own temp folder, all made fresh for the run and removed after it, so modules cannot see each other's state.
Exit 0 only when every module passed, at least one test ran, and every module ran as many tests as discovery finds in
it. A module that fails, crashes, times out, cannot be imported or runs no tests fails the run; its whole output is
printed after the summary, in unittest's own form (`FAIL: test_x (module.Class.test_x)`), so a trial reads the test
ids from it. The plain `python -m unittest discover -s tests -t .` runs the same tests in one process.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

DEFAULT_JOBS_CAP = 12
RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
# Counts the tests discovery finds, per module, in a process of its own (importing test modules has side effects).
COUNT = r'''import collections, json, sys, unittest
start, top = sys.argv[1], sys.argv[2]
counts = collections.Counter()
def walk(s):
    for t in s:
        if isinstance(t, unittest.TestSuite):
            walk(t)
        elif type(t).__name__ == "_FailedTest":
            counts["<import error> " + t._testMethodName] += 1
        else:
            counts[type(t).__module__] += 1
walk(unittest.defaultTestLoader.discover(start, top_level_dir=top))
print("COUNTS " + json.dumps(counts))
'''


def default_jobs():
    return max(1, min(os.cpu_count() or 2, DEFAULT_JOBS_CAP))


def modules(root, start):
    folder = os.path.join(root, start)
    prefix = start.replace("/", ".").replace("\\", ".").strip(".")
    names = [f[:-3] for f in os.listdir(folder) if f.startswith("test") and f.endswith(".py")]
    # Biggest first: the long modules start at once, the short ones fill in around them.
    names.sort(key=lambda n: -os.path.getsize(os.path.join(folder, n + ".py")))
    return [f"{prefix}.{n}" for n in names]


def _env(base, name):
    """A fresh home, projects folder and temp folder for one process. Values are never printed."""
    folders = {k: os.path.join(base, name, k) for k in ("home", "projects", "tmp")}
    for f in folders.values():
        os.makedirs(f)
    env = dict(os.environ)
    env.update(IRONPALE_HOME=folders["home"], IRONPALE_CLAUDE_PROJECTS=folders["projects"], TEMP=folders["tmp"],
               TMP=folders["tmp"], TMPDIR=folders["tmp"], PYTHONIOENCODING="utf-8")
    return env


def _stop(proc):
    from ironpale.run import _stop_tree
    _stop_tree(proc)


def _run(args, cwd, env, log, timeout):
    """-> (exit code or None when it timed out, output, seconds)."""
    t0 = time.time()
    with open(log, "wb") as f:
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT,
                                **({} if os.name == "nt" else {"start_new_session": True}))
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop(proc)
            rc = None
    with open(log, "rb") as f:
        text = f.read().decode("utf-8", errors="replace")
    return rc, text, time.time() - t0


def run_module(module, root, base, timeout):
    env = _env(base, module)
    rc, text, secs = _run([sys.executable, "-m", "unittest", module], root, env,
                          os.path.join(base, module, "output.log"), timeout)
    m = RAN.findall(text)
    ran = int(m[-1]) if m else None
    if rc is None:
        status = f"timed out after {timeout}s"
    elif ran is None:
        status = f"crashed (exit {rc}, no test summary)"
    elif ran == 0:
        status = "ran no tests"
    elif rc != 0:
        status = "failed"
    else:
        status = "ok"
    return {"module": module, "status": status, "ran": ran or 0, "secs": secs, "output": text}


def count_tests(root, start, base, timeout):
    """-> ({module: tests discovery finds}, problem or None)."""
    env = _env(base, "_discovery")
    rc, text, _ = _run([sys.executable, "-c", COUNT, start, root], root, env, os.path.join(base, "count.log"), timeout)
    line = next((ln for ln in text.splitlines() if ln.startswith("COUNTS ")), None)
    if rc != 0 or line is None:
        return {}, f"test discovery did not finish (exit {rc}):\n{text[-4000:]}"
    return json.loads(line[len("COUNTS "):]), None


def main(argv=None, out=print):
    ap = argparse.ArgumentParser(prog="tests/fast.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("modules", nargs="*", help="test modules to run (default: every test*.py under --start)")
    ap.add_argument("-j", "--jobs", type=int, default=default_jobs(),
                    help=f"modules run at once (default: CPU count, at most {DEFAULT_JOBS_CAP})")
    ap.add_argument("--timeout", type=int, default=900, help="seconds one module may take (default 900)")
    ap.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
    ap.add_argument("--start", default="tests", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.jobs < 1:
        out("[FAST] -j must be at least 1")
        return 2
    root = os.path.realpath(a.root)          # discovery refuses a root reached through a link (macOS temp folders)
    names = a.modules or modules(root, a.start)
    if not names:
        out(f"[FAST] no test modules under {a.start}: nothing was tested")
        return 1
    base = tempfile.mkdtemp(prefix="ip_fast_")
    t0 = time.time()
    lock = threading.Lock()

    def one(name):
        r = run_module(name, root, base, a.timeout)
        with lock:
            out(f"  {r['status']:<36} {r['secs']:7.1f}s  {r['ran']:4d} tests  {name}")
        return r

    try:
        out(f"[FAST] {len(names)} modules, {min(a.jobs, len(names))} at a time")
        with ThreadPoolExecutor(max_workers=min(a.jobs, len(names)) + 1) as pool:
            counted = pool.submit(count_tests, root, a.start, base, a.timeout)
            with ThreadPoolExecutor(max_workers=min(a.jobs, len(names))) as runners:
                results = list(runners.map(one, names))
            counts, problem = counted.result()
    finally:
        shutil.rmtree(base, ignore_errors=True)
    bad = [r for r in results if r["status"] != "ok"]
    for r in results:
        want = counts.get(r["module"])
        if r["status"] == "ok" and want is not None and r["ran"] < want:
            r["status"] = f"ran {r['ran']} of the {want} tests it has"
            bad.append(r)
            out(f"  {r['status']:<36} {r['secs']:7.1f}s  {r['ran']:4d} tests  {r['module']}")
    import_errors = sorted(k for k in counts if k.startswith("<import error>")) if not a.modules else []
    total = sum(r["ran"] for r in results)
    found = sum(n for k, n in counts.items() if not k.startswith("<"))
    for r in bad:
        out("")
        out(f"======== output of {r['module']} ({r['status']}) ========")
        out(r["output"].rstrip())
    if problem:
        out("")
        out(f"[FAST] {problem}")
    secs = time.time() - t0
    out("")
    out(f"[FAST] {total} tests run in {len(results)} modules in {secs:.1f}s" +
        ("" if a.modules or problem else f" (discovery finds {found})"))
    if bad or import_errors or total == 0 or (problem and not a.modules):
        names_bad = [r["module"] for r in bad] + import_errors
        out(f"[FAST] not green: {', '.join(names_bad) or 'no tests ran'}")
        return 1
    if not a.modules and total < found:
        out(f"[FAST] not green: {total} tests ran but discovery finds {found}")
        return 1
    out("OK")
    return 0


if __name__ == "__main__":
    from ironpale import common as C
    C.utf8()
    sys.exit(main())
