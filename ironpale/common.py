# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Shared helpers: git, configuration, the task envelope and the append-only event log."""
import fnmatch
import json
import os
import re
import subprocess
import sys
import time

ENVELOPE = ".ironpale_envelope.json"
CONFIG = "ironpale.json"

DEFAULTS = {
    # Which guards run in this repository. Remove a name to switch that guard off without reinstalling hooks.
    "guards": ["path-guard", "spin-post", "spin-lock", "return-check", "turn-limit", "resume-gate", "ledger"],
    # Agents may neither read nor write these; and may read but not write these. See paths.py.
    "secret_paths": [".env", ".env.local", ".env.production", "*.pem", "*.key", "*id_rsa*", "*.keystore", "keys.env"],
    # Shell commands a bound agent may not run: [[regex, why], ...]. Empty by default; a project lists its own (network,
    # deploy, history rewrites ...). An envelope may allow one exact command (`handoff --allow-command`). See shell_guard.py.
    "agent_commands_denied": [],
    # IronPale's own coordinator commands (handoff, return, ship, verdict, lesson, trial, init, install, uninstall,
    # calibrate, domains --generate) are denied to every sub-agent. Name one here to let agents run it anyway.
    "agent_commands_allowed": [],
    # Sub-agent types nobody starts in this project (every session), e.g. a general-purpose agent that owns no files.
    # "" is the type used when none is named.
    "denied_agent_types": [],
    # Every session: no links (junction/symlink) are created, no folder holding one is deleted recursively, no worktree
    # with uncommitted changes is force-removed. Delete tools follow links and empty the target.
    "link_guard": True,
    # Where a bound agent may write outside the repository: "temp" (only the temp folder) or "anywhere".
    "agent_write_outside": "temp",
    # The label of the Judge line appended to a report (a project may have its own name for the score).
    "judge_label": "Judge score",
    # The knowledge files, the config and the agent definitions are changed by people only: an agent that could edit
    # them could plant a "lesson" or switch its own guards off.
    "human_only_paths": [".ironpale/knowledge/*", "ironpale.json", ".claude/settings.json", ".claude/agents/*"],
    # Gate and eval files: hashed at handoff (with human_only_paths), a return that changes or deletes one is rejected,
    # whatever the ticket's file set says. Found by walking the tree, so gitignored files count. Same globs as above.
    "locked_paths": [],
    # Specialist agents: {name: {"paths": [...], "role": "...", "model": "...", "max_turns": N}}. See domains.py.
    "domains": {},
    "builder_model": "sonnet",
    # A project can supply its own agent template (its language, its laws, its report format). Same placeholders as
    # the built-in one: {name} {role} {paths} {model} {turns} {mark} {knowledge} {hook} {cli} {sections}.
    "agent_template": None,
    "builder_max_turns": 40,
    "knowledge_dir": ".ironpale/knowledge",
    "knowledge_budget_bytes": 24000,     # about 6k tokens: what a specialist reads at the start of every ticket
    "lesson_max_chars": 600,
    "memory_sources": ["docs/*.md", "docs/*/*.md"],
    # Other folders the same session works in (a second repo next to this one). Reports may cite files there and
    # the secret / human-only patterns are applied to paths inside them, relative to that folder.
    "linked_roots": [],
    # A verified ticket that has not reached users yet counts as unshipped; no new handoff past this many.
    "max_unshipped": 2,
    # `return --status verified` needs a green merge trial for the ticket (off for work without tests).
    "verified_requires_trial": True,
    # ... and the independent reviewer's own verdict. The reviewer is the agent with this name; its verdict is read
    # from its final message by the return hook, so the coordinator cannot record a review that did not happen.
    "verified_requires_review": True,
    "reviewer_agent": "marshal",
    "judge_reviews": True,          # score each review's claim/evidence/action with the Judge (logged, never blocking)
    # Project-specific patterns, added to the built-in ones.
    "extra_failing_regex": [],      # one capture group = the failing test id
    "extra_tamper_regex": [],       # an added line matching one of these in a test file is a gate change
    # Project patterns the Judge must never be sent (added to the built-in leak gate). Endpoint and key are NOT here.
    "judge": {"forbidden_regex": []},
    "exclude_paths": [],            # without git: folders and files that are not part of the project
    # Agents that return without an envelope (role agents that read, verify or write text). When set:
    # {"agents": "glob on agent name", "status_regex": "...", "receipts": true, "hint": "text shown on rejection"}.
    "agent_return": None,
    "lesson_groups": [],            # extra names lessons can be filed under, besides domains and "shared"
    "gate_declaration": r"gate change",
    # Files that count as tests or gates. fnmatch patterns on repo-relative paths ("*" also matches "/").
    "test_globs": ["test_*.py", "*/test_*.py", "*_test.py", "*_test.go", "tests/*", "*/tests/*", "*/__tests__/*",
                   "*.test.*", "*.spec.*", "conftest.py", "*/conftest.py"],
    # A shell command matching this is treated as a test run by the spin breaker.
    "test_command_regex": r"unittest|pytest|jest|vitest|go test|cargo test|npm (run )?test|hook\.py['\"]? trial|ironpale trial",
    # Every sub-agent return must contain these section headings.
    "report_sections": ["Decisions", "Files", "Note for next turn"],
    # After this many rejections the return check stops blocking: the return is logged as unresolved and the
    # coordinator is told. Without a cap an agent can be rejected until it runs out of turns.
    "return_rejections": 2,
    "max_open_handoffs": 2,
    "max_handoffs_per_ticket": 3,
    # A handoff needs at least this many acceptance items: the stated end of the ticket. 0 switches the rule off.
    "min_accept": 1,
    # `recover` calls an open ticket lost when nothing in its worktree changed for this many hours (or the worktree is
    # gone); `recover --settle` then records it as blocked with reason lost, freeing its handoff slot.
    "lost_after_hours": 12,   # handing the same ticket off again and again is spinning one level up
    "hypotheses_per_worktree": 2,
    # Spin breaker thresholds. They are engineering guesses; tune them from your own event log.
    "spin": {"same_failure_changed_code": 2, "no_progress": 3, "same_code_reruns": 4},
    "ledger_min_requests": 2,
    "target": None,            # integration branch; detected (main, then master) when null
    # A bound agent's test command (one matching `test_command_regex`) must go through `hook.py run -- <command>`,
    # which logs the whole output and shows the failing lines and the tail. Off by default. See run.py.
    "agent_output_via_run": False,
    "run_tail_lines": 40,      # how many of the last lines `run` shows; output up to twice this is shown whole
    # A sub-agent's Read of a whole file larger than this many KB is refused, with the ways in (offset and limit, Grep,
    # `search` for a run log). 0 = off. The main session, images, PDFs and notebooks are never refused. See paths.py.
    "agent_read_limit_kb": 0,
}
# `run` shows at least one line of the end (it holds the summary) and at most this many (more would undo the trimming).
RUN_TAIL_RANGE = (1, 400)


def program():
    """IronPale's own program, `hook.py`, with forward slashes."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook.py").replace("\\", "/")


def cli():
    """How IronPale is run, as text for messages and generated instructions. macOS has no plain `python`."""
    return f'{"python" if os.name == "nt" else "python3"} "{program()}"'


def same_path(path):
    """One spelling per place on disk, to compare paths by: links followed (on macOS /tmp and the temp folder are links)
    and, where the file system ignores case (Windows, macOS), case folded. For comparing only, never for opening."""
    real = os.path.normcase(os.path.realpath(path))
    return real.lower() if sys.platform == "darwin" else real


def below(path, base):
    """`path` relative to `base` with forward slashes, or None when it lies outside. As written first; when that says
    outside, by asking the disk, because the same file can be reached through a link or in another letter case."""
    full = os.path.abspath(path)
    try:
        rel = os.path.relpath(full, base).replace("\\", "/")
        if rel != ".." and not rel.startswith("../"):
            return rel
    except ValueError:                      # another drive on Windows
        pass
    head, rest = os.path.realpath(full), []
    while True:
        try:
            if os.path.samefile(head, base):
                return "/".join(reversed(rest)) or "."
        except OSError:                     # not there (yet): look at the folder above
            pass
        parent, name = os.path.split(head)
        if parent == head:
            return None
        rest.append(name)
        head = parent


def utf8():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def git_ok(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def toplevel(cwd):
    """The project root: the git top level, or, for a project that is not a git repository, the nearest directory
    above `cwd` that holds a `ironpale.json`. None when neither exists. The git answer is the cached one of
    `_git_info`, spelled as git spells it (callers store and compare this string). Inside a `.git` folder or a bare
    repository git has no top level, so the walk answers there, though `is_git` says yes."""
    top = _git_info(cwd)[1]
    if top:
        return top
    d = os.path.abspath(cwd)
    while True:
        if os.path.isfile(os.path.join(d, CONFIG)):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


_GIT_DIRS = {}


def _git_mark(d):
    """Where git's repository search would stop: the nearest `.git` at or above `d` as a real path (so a link pointed
    elsewhere reads differently, and a top reached through a link reads as the same), with whether that folder holds a
    HEAD or, for a worktree or submodule, the text of its `.git` file. None when there is no `.git` up the tree."""
    while True:
        p = os.path.join(d, ".git")
        if os.path.isdir(p):
            return os.path.realpath(p), os.path.isfile(os.path.join(p, "HEAD"))
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    return os.path.realpath(p), f.read()
            except OSError:
                return os.path.realpath(p), None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _git_info(root):
    """((git dir, common git dir) as absolute paths or None outside git, git's top level or None) of `root`. A hook
    asks for these many times, and each git start costs tens of ms on Windows, so one `git rev-parse` answers all and
    is kept per absolute root (so a relative root never borrows the answer of another cwd). `--show-toplevel` comes
    last: inside `.git` or in a bare repository it fails after the folders are printed, which keeps those "git, no top".
    The answer is kept with the `.git` entry it came from (`_git_mark`) and reused only while the root exists, that
    entry reads the same and the folders still exist: a folder that becomes a repository, a repository deleted and made
    again, a repository made below, or a worktree put where a checkout was are asked again. Asked from below the top,
    the top's own answer is kept too (the prefix git prints rebases relative folders onto it), so `toplevel` followed by
    `state_dir` of it is one git start; it is checked against the top's own `.git` entry when read. A "no" is kept only
    while there is no `.git` up the tree at all, since a `.git` git refused may be half made. GIT_DIR, core.worktree
    and the like changing mid-process are not watched."""
    here = os.path.abspath(root)
    key, mark = os.path.normcase(here), _git_mark(here)
    hit = _GIT_DIRS.get(key)
    if (hit and hit[0] == mark and os.path.isdir(here)
            and (hit[1] is None or all(os.path.isdir(p) for p in hit[1]))):
        return hit[1:]
    out = [ln.strip() for ln in git("rev-parse", "--git-dir", "--git-common-dir", "--show-toplevel", "--show-prefix",
                                    cwd=here).split("\n")]
    dirs = tuple(os.path.normpath(os.path.join(here, p)) for p in out[:2]) if len(out) >= 3 and all(out[:2]) else None
    top = out[2] if dirs and len(out) >= 5 and out[2] else None
    if (dirs is None) == (mark is None):
        _GIT_DIRS[key] = (mark, dirs, top)
        if top and os.path.normcase(os.path.abspath(top)) != key:
            _GIT_DIRS[os.path.normcase(os.path.abspath(top))] = (
                mark, tuple(os.path.normpath(os.path.join(top, out[3], p)) for p in out[:2]), top)
    else:
        _GIT_DIRS.pop(key, None)
    return dirs, top


def _git_dirs(root):
    return _git_info(root)[0]


def is_git(root):
    return _git_dirs(root) is not None


def _plain_state(root):
    d = os.path.join(root, ".ironpale", "state")
    os.makedirs(d, exist_ok=True)
    return d


def git_dir(root, common=False):
    """Where per-checkout state lives. Without git: `<root>/.ironpale/state`."""
    dirs = _git_dirs(root)
    return dirs[1 if common else 0] if dirs else _plain_state(root)


def state_dir(root):
    """Shared by the main checkout and all its worktrees; never tracked, so guards do not dirty the repo.
    Without git: `<root>/.ironpale/state`. Made again on every call, so a removed folder never comes back missing."""
    dirs = _git_dirs(root)
    if not dirs:
        return _plain_state(root)
    d = os.path.join(dirs[1], "ironpale")
    os.makedirs(d, exist_ok=True)
    return d


PRUNE = {"node_modules", ".git", ".next", "__pycache__", ".venv", "venv", "dist", "build", "out", "cache", "artifacts",
         "target", ".ironpale"}


def files(root, cfg=None):
    """Project files as repo-relative paths: what git tracks, or, without git, a walk that skips dependency and
    build folders and anything matching `exclude_paths`."""
    listed = [f for f in git("ls-files", cwd=root).split("\n") if f]
    if listed:
        return listed
    exclude = (cfg or {}).get("exclude_paths") or []
    out = []
    for folder, dirs, names in os.walk(root):
        rel = os.path.relpath(folder, root).replace("\\", "/")
        rel = "" if rel == "." else rel + "/"
        dirs[:] = [d for d in dirs if d not in PRUNE and not matches(rel + d, exclude) and not matches(rel + d + "/x", exclude)]
        out.extend(rel + n for n in names if not matches(rel + n, exclude))
        if len(out) > 100000:
            break
    return out


def home():
    """Machine-level IronPale directory: your own defaults for every repository, and where the Judge key is found."""
    return os.environ.get("IRONPALE_HOME") or os.path.join(os.path.expanduser("~"), ".ironpale")


def _load_layer(path):
    """-> (settings, problem). A missing file is no problem and no settings. A file that exists but cannot be read as a
    JSON object is a problem: the layer is skipped, and whoever reads the config is told (see `config_problems`)."""
    if not os.path.exists(path):
        return {}, None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return {}, f"{type(e).__name__}: {e}"
    if not isinstance(data, dict):
        return {}, f"the top level is a {type(data).__name__}, not an object"
    return data, None


def machine_config():
    return _load_layer(os.path.join(home(), "config.json"))[0]


def _overlay(cfg, layer):
    for key, value in layer.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value


def config(root):
    """Defaults, then your machine-level config, then the repository's `ironpale.json` (most specific wins).

    A layer that exists but cannot be read is skipped here, so the result is never looser than the defaults (every
    guard on). It is still not what the project asked for: callers that let work start check `config_problems` first."""
    cfg = json.loads(json.dumps(DEFAULTS))
    _overlay(cfg, machine_config())
    _overlay(cfg, _load_layer(os.path.join(root, CONFIG))[0])
    floor = _floor(cfg)
    if floor and isinstance(cfg.get("guards"), list):
        cfg["guards"] = list(cfg["guards"]) + [g for g in floor if g not in cfg["guards"]]
    return cfg


def _floor(cfg):
    from . import presets
    return presets.FLOORS.get(cfg.get("purpose")) or []


# Top-level keys a config may hold besides those in DEFAULTS: written by `init`, or read by name elsewhere.
KNOWN_KEYS = {"purpose", "stack", "standard", "notes"}
# Agent types Claude Code ships with. A domain must not take one of these names (compared lower-case).
CLAUDE_AGENT_TYPES = {"general-purpose", "explore", "plan", "statusline-setup", "claude-code-guide", "output-style-setup"}


def config_problems(root):
    """-> [{"code", "severity", "message", "path"}] for the machine-level config and the repository's `ironpale.json`.

    error   the file exists but cannot be read. Its settings (extra secret paths, human-only paths, domains ...) are
            not in force, so a bound agent is stopped and no ticket is handed off until it is fixed.
    warning a key IronPale does not know. It changes nothing, which is the danger: a misspelt `human_only_paths`
            protects nothing. Keys starting with `x-` or `_` (notes, such as `_note`) are yours and never reported."""
    import difflib
    known = set(DEFAULTS) | KNOWN_KEYS
    out = []

    def add(code, path, message):
        out.append({"code": code, "severity": "error" if code.startswith("CONFIG-E") else "warning", "path": path,
                    "message": message})

    readable = True
    for label, path in (("machine", os.path.join(home(), "config.json")), ("repo", os.path.join(root, CONFIG))):
        data, problem = _load_layer(path)
        if problem:
            readable = False
            add("CONFIG-E-CONFIG-PARSE", path, f"{label} config cannot be read ({problem}); its settings are NOT in force")
            continue
        for key in sorted(k for k in data if k not in known and not k.startswith(("x-", "_"))):
            near = difflib.get_close_matches(key, known, n=1)
            add("CONFIG-W-UNKNOWN-KEY", f"{path}:{key}", f"unknown key `{key}` in the {label} config changes nothing"
                + (f"; did you mean `{near[0]}`?" if near else ""))
        for key, value in data.items():
            want = DEFAULTS.get(key)
            if want is None or value is None:
                continue
            kinds = (int, float) if type(want) in (int, float) else (type(want),)
            if not isinstance(value, kinds) or (isinstance(value, bool) != isinstance(want, bool)):
                add("CONFIG-E-TYPE", f"{path}:{key}", f"`{key}` must be {type(want).__name__}, not {type(value).__name__}; "
                    f"a wrong type can turn a rule into nonsense (a string `guards` matches by substring)")
    if not readable or any(p["code"] == "CONFIG-E-TYPE" for p in out):
        return out
    from . import presets
    cfg, repo_path = config(root), os.path.join(root, CONFIG)
    repo_layer = _load_layer(repo_path)[0]
    for g in cfg["guards"]:
        if g not in presets.ALL_GUARDS:
            add("CONFIG-W-UNKNOWN-GUARD", f"{repo_path}:guards", f"`{g}` is not a guard ({', '.join(presets.ALL_GUARDS)})")
    floor = _floor(cfg)
    dropped = [g for g in floor if isinstance(repo_layer.get("guards"), list) and g not in repo_layer["guards"]]
    if dropped:
        add("CONFIG-W-FLOOR", f"{repo_path}:guards", f"purpose `{cfg.get('purpose')}` keeps {dropped} on; the `guards` list "
            f"cannot switch them off")
    repo_judge = repo_layer.get("judge") if isinstance(repo_layer.get("judge"), dict) else {}
    ignored = sorted(k for k in repo_judge if k in ("provider", "endpoint", "model", "key_env", "key_file", "effort"))
    if ignored:
        add("CONFIG-W-JUDGE-REPO", f"{repo_path}:judge", f"{ignored} in a repository's config change nothing: where the "
            f"Judge is asked, its model and its key are set only in {os.path.join(home(), 'config.json')}, so a cloned "
            f"repository cannot redirect your claims or your key")
    lo, hi = RUN_TAIL_RANGE
    if not lo <= cfg["run_tail_lines"] <= hi:
        add("CONFIG-W-RANGE", f"{repo_path}:run_tail_lines", f"`run_tail_lines` {cfg['run_tail_lines']} is outside "
            f"{lo}..{hi}; `run` uses {lo if cfg['run_tail_lines'] < lo else hi}")
    patterns = [("extra_failing_regex", p) for p in cfg["extra_failing_regex"]] + \
               [("extra_tamper_regex", p) for p in cfg["extra_tamper_regex"]] + \
               [("judge.forbidden_regex", p) for p in (cfg.get("judge") or {}).get("forbidden_regex") or []] + \
               [("test_command_regex", cfg["test_command_regex"]), ("gate_declaration", cfg["gate_declaration"])] + \
               [("agent_commands_denied", (p or [""])[0]) for p in cfg["agent_commands_denied"]]
    for key, pattern in patterns:
        try:
            re.compile(pattern)
        except (re.error, TypeError) as e:
            add("CONFIG-E-BAD-REGEX", f"{repo_path}:{key}", f"`{pattern}` does not compile ({e}); the guard that uses it "
                f"would crash on every call")
    from .shell_guard import COORDINATOR_COMMANDS
    for c in cfg["agent_commands_allowed"]:
        if c not in COORDINATOR_COMMANDS:
            add("CONFIG-W-UNKNOWN-COMMAND", f"{repo_path}:agent_commands_allowed", f"`{c}` is not a coordinator command "
                f"({', '.join(COORDINATOR_COMMANDS)})")
    reserved = {"builder", "coordinator", cfg.get("reviewer_agent") or "marshal"}
    for name, d in (cfg.get("domains") or {}).items():
        where = f"{repo_path}:domains.{name}"
        if name.lower() in CLAUDE_AGENT_TYPES:
            add("CONFIG-E-RESERVED", where, f"domain `{name}` has the name of a Claude Code built-in agent type; a ticket "
                f"for it could start the built-in agent instead of the generated one")
        elif name in reserved:
            add("CONFIG-E-RESERVED", where, f"domain `{name}` takes a name IronPale uses for a role ({sorted(reserved)}); "
                f"its generated agent would replace that role's")
        elif "/" in name or "\\" in name or not name.strip():
            add("CONFIG-E-NAME", where, f"domain name `{name}` cannot be a file name")
        if not isinstance(d, dict) or not d.get("paths"):
            add("CONFIG-E-DOMAIN", where, "a domain needs a `paths` list: the files it owns")
            continue
        for g in required_guards(d):
            if g["guard"] not in presets.ALL_GUARDS:
                add("CONFIG-E-UNKNOWN-GUARD", where, f"requires_guards names `{g['guard']}`, which is not a guard")
            elif not g["reason"]:
                add("CONFIG-W-NO-REASON", where, f"requires_guards `{g['guard']}` has no reason; the refusal a person "
                    f"meets when it is off should say why the domain needs it: {{\"guard\": ..., \"reason\": ...}}")
    return out


def required_guards(domain):
    """A domain's `requires_guards` as [{"guard", "reason"}]; plain names are accepted for brevity."""
    out = []
    for g in (domain or {}).get("requires_guards") or []:
        if isinstance(g, str):
            out.append({"guard": g, "reason": ""})
        elif isinstance(g, dict) and g.get("guard"):
            out.append({"guard": g["guard"], "reason": g.get("reason") or ""})
    return out


def config_errors(root):
    return [p for p in config_problems(root) if p["severity"] == "error"]


def envelope(root):
    try:
        with open(os.path.join(root, ENVELOPE), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def anchored_guards(root):
    """Guards the ticket in this worktree was handed off with because its domain cannot work without them. They keep
    running for the life of the ticket even if `guards` in ironpale.json drops them later (only a handoff writes the
    envelope; an agent cannot change it)."""
    env = envelope(root)
    names = (env or {}).get("guards_required") if isinstance(env, dict) else None
    return [g for g in names if isinstance(g, str)] if isinstance(names, list) else []


def linked_worktree(root):
    """True in a git worktree created for one agent (its git dir differs from the shared one)."""
    a, b = git("rev-parse", "--git-dir", cwd=root).strip(), git("rev-parse", "--git-common-dir", cwd=root).strip()
    return bool(a) and same_path(os.path.join(root, a)) != same_path(os.path.join(root, b))


def in_touches(path, touches):
    """A touch is a file, a directory, or a glob (domain paths are globs)."""
    path = path.replace("\\", "/")
    return any(path == t or path.startswith(t.rstrip("*").rstrip("/") + "/") or matches(path, [t])
               for t in (x.replace("\\", "/") for x in touches))


def main_session_visiting(data, root):
    """Is this the main session, standing in a ticket's worktree it was not started in? It `cd`s there to look at the
    work or record the return, and must not be taken for the ticket's agent. Both things Claude Code itself says must
    agree: the session's transcript is filed under another project folder, and CLAUDE_PROJECT_DIR (where it was started) lies outside this worktree. If either is
    missing or names this worktree, the answer is no and the guards apply."""
    if data.get("agent_id") or data.get("agent_type"):
        return False
    start, transcript = os.environ.get("CLAUDE_PROJECT_DIR"), data.get("transcript_path")
    if not start or not isinstance(transcript, str) or not os.path.isfile(transcript):
        return False
    from . import return_check
    same = same_path
    folder = os.path.dirname(same(transcript))
    if os.path.dirname(folder) != same(return_check.claude_projects()):
        return False
    here = same(root)
    slugs = {re.sub(r"[^a-z0-9]", "-", p.lower()) for p in (here, os.path.abspath(root))}
    name = os.path.basename(folder).lower()
    if any(name == s or name.startswith(s + "-") for s in slugs):
        return False
    start = same(start)
    return start != here and not start.startswith(here + os.sep)


def is_agent(data, root):
    """Was this hook triggered by a sub-agent rather than the main session? From the hook input only (its `agent_id`)
    or from where it runs (a worktree made for one agent, with an envelope). Never from anything the agent writes."""
    return bool(data.get("agent_id") or (root and envelope(root) is not None and linked_worktree(root)
                                         and not main_session_visiting(data, root)))


def bound(env, data, root):
    """Does this envelope bind whoever triggered the hook? In a worktree made for one agent, yes. In a shared checkout
    (single-writer projects) only the agent the ticket was handed to: reviewers and the coordinator work in the
    same folder and must not be judged, or locked, by someone else's envelope."""
    if env is None:
        return False
    if linked_worktree(root):
        return not main_session_visiting(data, root)
    agent = data.get("agent_type")
    cfg = config(root)
    reviewers = [cfg.get("reviewer_agent")] + list(((cfg.get("agent_return") or {}).get("review") or {}).get("agents") or [])
    if agent and agent in reviewers:
        return False            # whoever reviews the ticket is not the one the envelope was handed to
    if env.get("domain"):
        return agent == env["domain"]
    return bool(data.get("agent_id") or agent)


def target_branch(root, cfg=None):
    cfg = cfg or config(root)
    if cfg.get("target"):
        return cfg["target"]
    for name in ("main", "master"):
        if git_ok("rev-parse", "--verify", "-q", name, cwd=root).returncode == 0:
            return name
    return "HEAD"


def file_hash(root, path):
    """Content hash of a file in the working tree; None when it does not exist."""
    import hashlib
    try:
        with open(os.path.join(root, path), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return None


def snapshot(root):
    """Paths that are modified or untracked right now -> their content hash. Taken at handoff, so work that was
    already in the tree is not counted against the agent unless the agent changes it."""
    out = {}
    listing = git("-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=all", cwd=root)
    for line in listing.split("\n"):
        if len(line) < 4:
            continue
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path == ENVELOPE or path.startswith(".ironpale/state/"):
            continue
        out[path] = file_hash(root, path)
    return out


LOCKED_CAP = 500
_LOCK_SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__"}
_LOCK_SKIP_PATHS = {".ironpale/state", ".claude/worktrees"}     # state of this checkout, other agents' worktrees


def file_sha256(root, path):
    """sha256 of a file's bytes; None when it does not exist."""
    import hashlib
    try:
        with open(os.path.join(root, path), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def blob_ids(root, paths):
    """-> {path: id} for the files that exist: the git blob id `git hash-object` gives them, with the same line-ending
    and attribute filters git applies when it stores them (so a checkout with core.autocrlf compares equal to the
    committed blob). Outside a git repository: sha256 of the bytes."""
    paths = [p for p in paths if os.path.isfile(os.path.join(root, p))]
    if not paths:
        return {}
    r = subprocess.run(["git", "hash-object", "--stdin-paths"], cwd=root, capture_output=True,
                       input=("\n".join(paths) + "\n").encode("utf-8"))
    ids = r.stdout.decode("ascii", "replace").split()
    if r.returncode == 0 and len(ids) == len(paths):
        return dict(zip(paths, ids))
    return {p: file_sha256(root, p) for p in paths if file_sha256(root, p)}


def _is_link(path):
    """A symlink, or a Windows junction. Asked of the file itself, because `os.path.isjunction` is new in Python 3.12."""
    try:
        return os.path.islink(path) or getattr(os.lstat(path), "st_reparse_tag", 0) == 0xA0000003      # a mount point
    except OSError:
        return False


def _lock_globs(cfg):
    return list(cfg.get("locked_paths") or []) + list(cfg.get("human_only_paths") or [])


def _scan(root, globs, cap):
    """-> (paths, capped, links): the regular files under `root` matching `globs`, and the links (symlinks, junctions)
    that match them. Links are never followed: they could lead out of the worktree, yet Python imports through them."""
    paths, links = [], []
    if not globs:
        return paths, False, links
    for dirpath, dirs, names in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        keep = []
        for d in sorted(dirs):
            if d in _LOCK_SKIP_DIRS or rel_dir + d in _LOCK_SKIP_PATHS:
                continue
            if _is_link(os.path.join(dirpath, d)):
                if matches(rel_dir + d, globs):
                    links.append(rel_dir + d)
                continue
            keep.append(d)
        dirs[:] = keep
        for name in sorted(names):
            rel = rel_dir + name
            if rel == ENVELOPE or not matches(rel, globs):
                continue
            if _is_link(os.path.join(dirpath, name)):
                links.append(rel)
            elif len(paths) >= cap:
                return paths, True, links
            else:
                paths.append(rel)
    return paths, False, links


def locked_files(root, cfg, cap=None):
    """-> ({relpath: blob id}, capped) for the files under `root` that match `locked_paths` or `human_only_paths`.
    Walks the tree instead of asking git, so gitignored files are found too; stops at `cap` files."""
    paths, capped, _ = _scan(root, _lock_globs(cfg), LOCKED_CAP if cap is None else cap)
    return blob_ids(root, paths), capped


def locked_links(root, cfg):
    """Links (symlinks, junctions) whose path matches the locked globs."""
    return _scan(root, _lock_globs(cfg), 1 << 30)[2]


def _lock_skipped(path):
    parts = path.split("/")
    return any(p in _LOCK_SKIP_DIRS for p in parts[:-1]) or any(path.startswith(s + "/") for s in _LOCK_SKIP_PATHS)


def locked_baseline(root, cfg, base, prev=None):
    """-> (ids, capped, dirty): what the worktree is judged against, as git blob ids.
    A file tracked at `base` is compared with its blob at `base`; one that already differs (or is gone) is `dirty`.
    Any other file (ignored, untracked) is compared with `prev`, the locked map of the envelope still in force in this
    worktree, when there is one: a file that differs, was added, or went missing is `dirty` too. With no `prev`, such
    files are taken as they are. A forced handoff hashes the current files whatever is dirty."""
    files, capped = locked_files(root, cfg)
    globs = _lock_globs(cfg)
    tracked = {}
    for line in git("ls-tree", "-r", base, cwd=root).split(chr(10)):
        meta, _, path = line.partition(chr(9))
        parts = meta.split()
        if path and len(parts) == 3 and parts[0] != "120000" and matches(path, globs) and not _lock_skipped(path):
            tracked[path] = parts[2]
    dirty = []
    for path in sorted(set(files) | set(tracked) | set(prev or {})):
        if capped and path not in files:
            continue                    # beyond the cap: not locked (the handoff says so)
        if path in tracked:
            was = tracked[path]
        elif prev is not None:
            was = prev.get(path)        # None: the file was added since
        else:
            continue
        if was != files.get(path):
            dirty.append(path)
    return files, capped, dirty


def matches(path, globs):
    # Letter case never counts, on any system: `.ENV` is `.env` on Windows and macOS, and one rule for all is safer.
    path = path.replace("\\", "/").lower()
    name = path.rsplit("/", 1)[-1]          # a pattern without a slash also matches the file name alone
    return any(fnmatch.fnmatchcase(path, g) or ("/" not in g and fnmatch.fnmatchcase(name, g))
               for g in (x.replace("\\", "/").lower() for x in globs))


class Busy(Exception):
    """Another IronPale command holds the state lock."""


class state_lock:
    """Exclusive lock on the shared state, so a limit check and the event that follows it are one step: two
    coordinator sessions cannot both see "one slot left" and both hand off. Not reentrant on purpose: a nested
    acquire in the same process raises at once instead of waiting on itself. A lock left by a dead process is
    taken over after `stale` seconds."""
    _held = set()

    def __init__(self, root, wait=10.0, stale=60.0):
        self.path = os.path.join(state_dir(root), "state.lock")
        self.wait, self.stale = wait, stale

    def __enter__(self):
        if self.path in state_lock._held:
            raise Busy(f"the state lock is already held by this process ({self.path})")
        deadline = time.time() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, str(os.getpid()).encode())
                finally:
                    os.close(fd)
                state_lock._held.add(self.path)
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.remove(self.path)
                        continue
                except OSError:
                    continue
                if time.time() > deadline:
                    raise Busy(f"another IronPale command holds {self.path}; try again, or delete the file if no "
                               f"IronPale command is running")
                time.sleep(0.05)

    def __exit__(self, *exc):
        state_lock._held.discard(self.path)
        try:
            os.remove(self.path)
        except OSError:
            pass
        return False


# Who writes events in this process: "cli" for a command a person or the coordinator ran, "hook:<name>" inside a guard.
# Set by the entry point from how the process was started, never from anything an agent writes.
ORIGIN = "cli"
# Who ran the command, once `caller.gate` has established it: "human" (not under Claude Code) or "coordinator" (the
# main session, proven by a pass its own guard issued). None when it was not asked (read-only commands, guards).
CALLER = None

# Why something ended or failed, on events that carry `reason`. Readers treat a code they do not know as opaque.
REASONS = ("turn_limit", "spin", "rejection_cap", "no_report", "lost", "guard_error", "config_unreadable",
           "green", "conflict", "new_failures", "unmeasured", "timeout", "needs_input")


def log_event(root, **record):
    """Append one event, sealed (see `seal`). A single write of one line, so parallel hooks never interleave inside a
    line. `caller` says who ran the command that wrote it, when that was established (see `caller`)."""
    record.setdefault("origin", ORIGIN)
    if CALLER:
        record.setdefault("caller", CALLER)
    record["time"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    from . import seal
    seal.append(state_dir(root), record)


def events(root, raw=False):
    """The event log as records: by default only those the seal vouches for (see `seal.records`). Once sealing began, a
    line written around IronPale, edited, moved or copied is not returned, so nothing that decides (a ticket's state,
    the last handoff, a trial or a review) rests on it. `raw=True`: every line that parses, for audit and diagnostics."""
    from . import seal
    return seal.records(state_dir(root), trusted=not raw)


def hook_input():
    """-> the hook's JSON input; None when it cannot be read as a JSON object (the caller decides how to fail)."""
    try:
        data = json.loads(sys.stdin.read() or "{}") if not sys.stdin.isatty() else {}
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def envelope_digest(root):
    """sha256 of the envelope file as written, or None when there is none. Recorded at handoff, re-checked on return."""
    import hashlib
    try:
        with open(os.path.join(root, ENVELOPE), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None
