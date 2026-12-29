# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Setting up the Judge on this machine: which model is asked, and its key. A human's commands, never an agent's.

  judge-backend                         show where the Judge is asked now
  judge-backend --use PROVIDER          anthropic | openai | gemini | custom (see judge.PROVIDERS)
                [--model M] [--endpoint URL] [--key-name NAME] [--effort low|medium|high|xhigh|max]
  judge-backend --reset                 back to not set up: nobody is asked
  key --set NAME                        store a key; the value is asked for and not shown (or read from a pipe)
  key --remove NAME                     forget a stored key
  key --list                            the names of the stored keys (never their values)

Both write only to the machine-level directory (`~/.ironpale`, see common.home): the setting in `config.json`, keys in
`keys.env`, which is then restricted to the current user. Nothing is sent anywhere by these commands. The setting is
checked with the same rules the Judge uses (judge.backend) before it is saved, so a setting that would send a key to
the wrong host is never written.
"""
import argparse
import getpass
import json
import os
import re
import sys
import tempfile

from . import common as C
from . import calibrate, judge, vault

FIELDS = ("provider", "endpoint", "model", "key_env", "effort")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _config_path():
    return os.path.join(C.home(), "config.json")


def _write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _load():
    """The machine config as it is on disk -> dict; raises ValueError when it exists but cannot be read."""
    data, problem = C._load_layer(_config_path())
    if problem:
        raise ValueError(problem)
    return data


def show(out=print):
    try:
        b = judge.backend()
    except judge.JudgeError as e:
        out(f"[JUDGE] not set up: {e}")
        return 3
    if b["key_env"] is None:
        key = "no key needed"
    else:
        key = f"key {b['key_env']}: " + ("found" if vault.get(b["key_env"]) else
                                         f"NOT found (store it with `key --set {b['key_env']}`)")
    out(f"[JUDGE] provider {b['provider']} · model {b['model']} · host {b['host']} · {key}")
    if b["wire"] == "anthropic":
        out(f"[JUDGE] effort {b['effort']}" + (" · a refusal is retried on a fallback model (server side)"
                                                if b["model"] in judge.ANTHROPIC_FALLBACK_MODELS and not b["moved"] else ""))
    if calibrate.load() is None:
        out("[JUDGE] this model's scores have no bands yet; `calibrate --builtin` measures them "
            "(40 questions, billed to your key)")
    return 0


def backend_main(argv, out=print):
    ap = argparse.ArgumentParser(prog="ironpale judge-backend", description="Where the Judge is asked (this machine).")
    ap.add_argument("--use", choices=sorted(judge.PROVIDERS))
    ap.add_argument("--model")
    ap.add_argument("--endpoint")
    ap.add_argument("--key-name", dest="key_env")
    ap.add_argument("--effort", choices=judge.EFFORTS)
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args(argv)
    changes = {k: getattr(a, k) for k in ("model", "endpoint", "key_env", "effort") if getattr(a, k)}
    if not (a.use or a.reset or changes):
        return show(out)
    try:
        cfg = _load()
    except ValueError as e:
        out(f"[JUDGE] {_config_path()} cannot be read ({e}); fix or remove it first")
        return 3
    before = dict(cfg.get("judge") or {}) if isinstance(cfg.get("judge"), dict) else {}
    setting = {k: v for k, v in before.items() if k not in FIELDS}      # key_file, forbidden_regex ... are kept
    if not a.reset:
        if not a.use:                                                    # change one field, keep the provider
            setting.update({k: before[k] for k in FIELDS if k in before})
        else:
            setting["provider"] = a.use
        setting.update(changes)
    cfg["judge"] = setting
    old = os.environ.get("IRONPALE_HOME")
    with tempfile.TemporaryDirectory() as trial:                         # check the new setting before saving it
        with open(os.path.join(trial, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        os.environ["IRONPALE_HOME"] = trial
        try:
            if setting.keys() & set(FIELDS):                             # nothing chosen: nothing to check
                judge.backend()
        except judge.JudgeError as e:
            out(f"[JUDGE] not saved: {e}")
            return 3
        finally:
            if old is None:
                os.environ.pop("IRONPALE_HOME", None)
            else:
                os.environ["IRONPALE_HOME"] = old
    _write_atomic(_config_path(), json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    out(f"[JUDGE] saved to {_config_path()}")
    show(out)
    return 0


def _keys_path():
    return os.path.join(C.home(), "keys.env")


def _lines():
    try:
        with open(_keys_path(), encoding="utf-8") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def _store(name, value):
    """Replace or add `name` in the home key file; remove it when value is None."""
    lines = [ln for ln in _lines() if not (ln.strip() and not ln.strip().startswith("#") and "=" in ln
                                           and ln.split("=", 1)[0].strip() == name)]
    if value is not None:
        lines.append(f"{name}={value}")
    _write_atomic(_keys_path(), "\n".join(lines) + ("\n" if lines else ""))


def _ask_value(name):
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass(f"{name} (not shown): ")
    return sys.stdin.readline() if sys.stdin is not None else ""


def key_main(argv, out=print, ask=None):
    ap = argparse.ArgumentParser(prog="ironpale key", description="Store, remove or list keys (values never shown).")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--set", metavar="NAME")
    g.add_argument("--remove", metavar="NAME")
    g.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    if a.list:
        return vault.audit(out)
    name = a.set or a.remove
    if not NAME.fullmatch(name):
        out("[KEY] give the NAME of the key (letters, digits, _), for example OPENAI_API_KEY")
        return 2
    if a.remove:
        _store(name, None)
        out(f"[KEY] {name} removed from {_keys_path()}")
        return 0
    value = (ask or _ask_value)(name).strip()
    if not value or any(c.isspace() for c in value):
        out("[KEY] nothing stored: the value is empty or has spaces in it")
        return 2
    if len(value) < vault.MIN_VALUE:
        out(f"[KEY] nothing stored: a key is at least {vault.MIN_VALUE} characters")
        return 2
    _store(name, value)
    vault.secure(out=lambda *_: None)                 # restrict the folder and the file to this user, quietly
    out(f"[KEY] {name} stored in {_keys_path()} (readable by you only)")
    if os.environ.get(name):
        out(f"[KEY] note: an environment variable {name} is also set, and it is used first")
    return 0
