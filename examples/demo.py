# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""See the guards work, without a coding agent and without touching any of your files.

    python examples/demo.py

Makes a small throwaway repository, hands one ticket off, and then plays the agent: it sends the real hooks the same
JSON a coding tool sends them and prints what they answer. Nothing is faked on IronPale's side; only the agent is.
Everything lives in a temp folder, IronPale's own state included, and is deleted at the end. No network.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="ironpale_demo_")
os.environ["IRONPALE_HOME"] = os.path.join(TMP, "home")
sys.path.insert(0, ROOT)

from ironpale import common as C  # noqa: E402
from ironpale import handoff, project  # noqa: E402

HOOK = os.path.join(ROOT, "ironpale", "hook.py")
REPO, WT = os.path.join(TMP, "shop"), os.path.join(TMP, "shop-cart-1")
FILES = {
    "src/cart.py": "def total(prices):\n    return sum(prices)\n",
    "src/billing.py": "RATE = 0.2\n",
    "tests/test_cart.py": "from src.cart import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n"
                          "    assert total([]) == 0\n",
    ".gitignore": ".env\n",
}
FAIL = "FAILED tests/test_cart.py::test_total - assert 4 == 3\n1 failed in 0.02s"


def write(root, name, text):
    path = os.path.join(root, *name.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def git(*args, cwd=REPO):
    subprocess.run(["git", "-c", "user.name=demo", "-c", "user.email=demo@example.com", *args], cwd=cwd, check=True,
                   capture_output=True)


def say(text):
    text = text.replace("\\", "/").replace(TMP.replace("\\", "/"), "<tmp>").replace(HOOK.replace("\\", "/"), "<hook.py>")
    for line in text.strip().splitlines():
        print(textwrap.fill(line, 110, initial_indent="    ", subsequent_indent="      "))


def step(title):
    print(f"\n== {title}")


def hook(name, what, **event):
    """Send one hook event, as the sub-agent working in the ticket's worktree."""
    event = {"cwd": WT, "agent_id": "demo", "agent_type": "builder", **event}
    r = subprocess.run([sys.executable, "-I", "-B", HOOK, name], input=json.dumps(event), capture_output=True, text=True,
                       encoding="utf-8", cwd=WT)
    no = "DENIED" if name in ("path-guard", "spin-lock") else "SENT BACK"      # before a call, or after the work
    print(f"  agent: {what}\n  {name}: {no if r.returncode == 2 else 'ok'}")
    if r.returncode == 2:
        say(r.stderr)


def call(tool, what, **tool_input):
    hook("path-guard", what, tool_name=tool, tool_input=tool_input)


def main():
    C.utf8()
    os.makedirs(REPO)
    for name, text in FILES.items():
        write(REPO, name, text)
    git("init", "-q", "-b", "main")
    project.init(REPO, "code", "python", out=lambda _line: None)
    git("add", "-A")
    git("commit", "-qm", "start")
    git("worktree", "add", "-q", WT, "-b", "cart-1")

    step("1. The coordinator hands off one ticket: one file, one thing that must be true")
    handoff.handoff(REPO, "CART-1", WT, ["src/cart.py"], accept=["an empty price is ignored"], out=say)

    step("2. The agent works; every call is checked before it runs")
    call("Read", "read src/billing.py", file_path=os.path.join(WT, "src", "billing.py"))
    call("Edit", "edit src/cart.py", file_path=os.path.join(WT, "src", "cart.py"))
    call("Edit", "edit src/billing.py, which is not in the ticket", file_path=os.path.join(WT, "src", "billing.py"))
    call("Bash", "cat .env", command="cat .env")

    step("3. The same test fails again and again, whatever the agent changes")
    for n in range(1, 4):
        write(WT, "src/cart.py", f"def total(prices):\n    return sum(prices) + {n}\n")
        hook("spin-post", f"attempt {n}: change the code, run the test, it fails", tool_name="Bash",
             tool_input={"command": "python -m pytest tests"}, tool_response={"stdout": FAIL, "stderr": ""})
    hook("spin-lock", "try a fourth fix", tool_name="Edit", tool_input={"file_path": os.path.join(WT, "src", "cart.py")})
    print("  agent: writes down what it now thinks is wrong")
    r = subprocess.run([sys.executable, "-I", "-B", HOOK, "hypothesis", "total() adds a constant to the sum; if that is "
                        "wrong, the test still fails after the constant is gone"], cwd=WT, capture_output=True, text=True,
                       encoding="utf-8")
    say(r.stdout + r.stderr)

    step("4. The agent says it is done")
    write(WT, "src/cart.py", "def total(prices):\n    return sum(p for p in prices if p)\n")
    write(WT, "tests/test_cart.py", "from src.cart import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n")
    hook("return-check", "\"All done and verified, see src/totals.py\" (and one assertion quietly removed)",
         last_assistant_message="All done and verified, see src/totals.py.")
    write(WT, "tests/test_cart.py", FILES["tests/test_cart.py"])
    hook("return-check", "puts the test back and answers every point",
         last_assistant_message="verified\n**Decisions** skip empty prices\n**Files** src/cart.py\n"
                                "**Note for next turn** none\nA1 done - total([1, None, 2]) is 3")

    step("5. What is on record")
    for e in C.events(REPO):
        print("   ", e["event"], "·", e.get("ticket") or "", "·", e.get("code") or e.get("reason") or "")


if __name__ == "__main__":
    try:
        main()
    finally:
        os.chdir(ROOT)
        shutil.rmtree(TMP, ignore_errors=True)
