# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Vault: where API keys live and how they are kept from leaking. One place for every project.

Keys are lines `NAME=value` in `<home>/keys.env` (home is `~/.ironpale`, see common.home). Any service's key can live
there; `get("OPENAI_API_KEY")` is how code reads one. Nothing here ever prints or logs a value.

Protections, each enforced in code elsewhere and listed here so they can be audited together:
  - file permissions: `secure()` makes the home directory and key file readable by the current user only;
  - the Judge sends a key only to the endpoint that key belongs to (a provider's key never goes to another
    endpoint), over HTTPS unless the endpoint is this machine, and does not follow redirects (judge.backend, http_send);
  - no text containing a stored value is ever sent to a model (judge.sendable);
  - a return whose diff contains a stored value is rejected, so a key cannot be committed by an agent (return_check);
  - agents are denied reading the key file through Read, and through shell commands that name it (paths.guard);
  - commands run by the merge trial do not inherit key environment variables (trial.run).
What this cannot stop: a process running as you can read the file. Keep the machine account itself safe, and rotate a
key if it may have been exposed.
"""
import os
import re
import stat
import subprocess
import sys

from . import common as C

MIN_VALUE = 8            # shorter values are not treated as secrets (too many false matches)
KEY_NAME = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)


def key_files():
    """Key file locations, most specific first: a pointer in the machine config (optional), then the home key file."""
    pointer = (C.machine_config().get("judge") or {}).get("key_file")
    return [p for p in (pointer, os.path.join(C.home(), "keys.env")) if p]


def _read(path):
    out = {}
    try:
        for line in open(path, encoding="utf-8").read().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, value = line.split("=", 1)
                out[name.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def get(name):
    """Environment first, then the key files. -> value or None."""
    value = os.environ.get(name)
    if value and value.strip():
        return value.strip()
    for path in key_files():
        value = _read(path).get(name)
        if value:
            return value
    return None


def values():
    """Every stored secret value (for leak checks). Never returned to a caller that prints."""
    from . import seal
    found = set()
    for path in key_files() + [seal.key_path()]:          # the seal key must not leak through a diff either
        found.update(v for v in _read(path).values() if len(v) >= MIN_VALUE)
    for name, value in os.environ.items():
        if KEY_NAME.search(name) and len(value.strip()) >= MIN_VALUE:
            found.add(value.strip())
    return found


def forms(value):
    """The ways a value commonly appears when it is not written out raw: URL-encoded (as in a query string or a form),
    JSON-escaped (inside a JSON string), base64 and base64url (with and without padding), and an HTTP basic-auth header
    for `<user>:<value>` (only the part after the user name is fixed, so the value is tried after a colon at each of the
    three base64 alignments).

    What this cannot catch, and is listed so nobody relies on it: a value split across lines or strings, hex or other
    encodings, encryption, a value base64-encoded as part of a longer text at an alignment other than those tried, and
    any transformation by code at run time."""
    import base64
    import json as _json
    import urllib.parse
    out = {value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value), _json.dumps(value)[1:-1]}
    raw = value.encode("utf-8")
    for enc in (base64.b64encode, base64.urlsafe_b64encode):
        out.add(enc(raw).decode("ascii"))
        out.add(enc(raw).decode("ascii").rstrip("="))
    for pad in (b":", b"x:", b"xx:"):            # basic auth: base64("user:" + value), user length unknown
        enc = base64.b64encode(pad + raw).decode("ascii").rstrip("=")
        skip = {1: 2, 2: 3, 3: 4}[len(pad)]       # the leading characters that still depend on the user name
        out.add(enc[skip:-2] if len(enc) > skip + 8 else enc)
    return {f for f in out if len(f) >= MIN_VALUE}


def contains_secret(text):
    """Does `text` contain a stored key value, raw or in one of the common encodings (see `forms`)?"""
    text = text or ""
    return any(f in text for v in values() for f in forms(v))


def clean_env(env=None):
    """A copy of the environment without key-like variables, for running untrusted or project commands."""
    return {k: v for k, v in (env or os.environ).items() if not KEY_NAME.search(k)}


def is_private(path):
    """True when only the current user can read the file. On Windows this reads the ACL through icacls."""
    if not os.path.exists(path):
        return None
    if os.name != "nt":
        return not (os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    r = subprocess.run(["icacls", path], capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        return None
    entries = re.findall(r"([^\s:\\]+\\[^:\n]+|[A-Za-z ]+):\(", r.stdout.replace(path, ""))
    user = (os.environ.get("USERNAME") or "").lower()
    allowed = {user, "system", "administrators"}
    return all(e.split("\\")[-1].strip().lower() in allowed for e in entries)


def secure(out=print):
    """Create the home directory and restrict it and the key file to the current user. Idempotent."""
    home = C.home()
    os.makedirs(home, exist_ok=True)
    key_file = os.path.join(home, "keys.env")
    targets = [home] + ([key_file] if os.path.exists(key_file) else [])
    for path in targets:
        if os.name == "nt":
            user = os.environ.get("USERNAME")
            grant = f"{user}:(OI)(CI)F" if os.path.isdir(path) else f"{user}:F"
            r = subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", grant], capture_output=True, text=True, errors="replace")
            ok = r.returncode == 0
        else:
            os.chmod(path, 0o700 if os.path.isdir(path) else 0o600)
            ok = True
        out(f"[SECURE] {'restricted to you' if ok else 'COULD NOT restrict'}: {path}")
    return audit(out)


def audit(out=print):
    """Report on key safety without changing anything. Exit 0 when nothing needs attention."""
    problems = 0
    for path in key_files():
        if not os.path.exists(path):
            continue
        private = is_private(path)
        names = sorted(_read(path))
        out(f"[VAULT] {path} · keys: {names} · private: {'yes' if private else 'NO' if private is False else 'unknown'}")
        problems += private is False
        root = C.toplevel(os.path.dirname(os.path.abspath(path)))
        if root:
            rel = C.below(path, root) or os.path.abspath(path)
            tracked = C.git("ls-files", "--", rel, cwd=root).strip()
            ignored = C.git_ok("check-ignore", "-q", rel, cwd=root).returncode == 0
            if tracked:
                out(f"[VAULT] DANGER: {rel} is TRACKED by git in {root}. Remove it from the repository and rotate the key.")
                problems += 1
            elif not ignored:
                out(f"[VAULT] WARNING: {rel} is inside the git repository {root} and is not ignored; it could be committed.")
                problems += 1
    in_env = sorted(n for n in os.environ if KEY_NAME.search(n))
    if in_env:
        out(f"[VAULT] note: key-like environment variables are set and are inherited by every process you start: {in_env}")
    if not any(os.path.exists(p) for p in key_files()) and not in_env:
        out(f"[VAULT] no key file yet: put NAME=value lines in {os.path.join(C.home(), 'keys.env')}")
    return 4 if problems else 0


if __name__ == "__main__":
    sys.exit(audit())
