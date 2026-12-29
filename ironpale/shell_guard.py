# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Shell commands that lose data or step outside an agent's job. Called by the path guard (PreToolUse on Bash/PowerShell).

  links       creating a link (junction, symlink, hard link) is denied in every session, and so is recursively deleting a
              folder that contains one: delete tools follow the link and empty its TARGET. With a junction to
              an untracked data folder in a throwaway worktree, `git worktree remove --force` follows it and deletes the
              real data. `"link_guard": false` switches this off.
  dirty       `git worktree remove --force` on a worktree with uncommitted changes is denied in every session (unsaved
              work would be lost). Part of the link guard switch.
  commands    `agent_commands_denied`: [[regex, why], ...] — commands a bound agent may not run (network, deploy, history
              rewrites ...). The envelope may allow one exact command (`allowed_commands`, full-match regexes written by
              `handoff --allow-command`). Only agents are restricted; the main session is not.
  ironpale   every sub-agent: IronPale's own CLI only for the agent commands (AGENT_COMMANDS). The check is a reader
              of command text that refuses what it cannot account for: every mention of the CLI must be a plain agent
              call or a harmless reference (an argument of a program that only reads files); see
              check_coordinator_commands. The main session is not checked; its passes (caller.py) read the calls.

These read the command text; they do not sandbox the shell. An agent that writes a script file and runs it, or calls
IronPale code from its own Python file, is not stopped by reading text.
"""
import fnmatch
import os
import re
import shlex
import subprocess

# Only in command position, so searching for the words (`grep mklink`, `ln -l`) stays free.
LINK_CREATE = (r"(^|[;&|(]\s*)(cmd(\.exe)?\s+/{1,2}c\s+['\"]?)?mklink\b|(^|[;&|]\s*)ln\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*s"
               r"|New-Item\b[^;|]*-ItemType\s+['\"]?(SymbolicLink|Junction|HardLink)")
SCAN_LIMIT = 20000


def _parts(command):
    for part in re.split(r"&&|\|\||;|\|", command or ""):
        try:
            words = shlex.split(part.replace("\\", "/"), posix=True)     # posix shlex would eat Windows backslashes
        except ValueError:
            continue
        if len(words) > 2 and words[0].lower() in ("cmd", "cmd.exe") and words[1].lower() in ("/c", "//c"):
            words = words[2:]
        if words:
            yield words


def _drive(path):
    """Git Bash `/c/x` -> `c:/x`; Windows Python would read it as C:\\c\\x and find nothing."""
    return re.sub(r"^/([a-zA-Z])/", r"\1:/", path)


def _is_link(p):
    from . import common as C
    return C._is_link(p)


def link_inside(folder, limit=SCAN_LIMIT):
    """The first link under `folder` (not following links), a 'could not be measured' note past `limit` entries, or None.
    A delete that could not be measured is not let through."""
    if _is_link(folder):
        return folder
    seen = 0
    for top, dirs, files in os.walk(folder, followlinks=False):
        for name in dirs + files:
            seen += 1
            p = os.path.join(top, name)
            if _is_link(p):
                return p
            if seen > limit:
                return f"{folder} (not measured: more than {limit} entries)"
        dirs[:] = [d for d in dirs if not _is_link(os.path.join(top, d))]
    return None


def delete_targets(command, cwd):
    """Folders a recursive delete would remove: `git worktree remove`, `rm -r`, `Remove-Item -Recurse`, `rmdir /s`."""
    out = []
    for w in _parts(command):
        cands = []
        if "git" in w and "worktree" in w and "remove" in w:
            cands = w[w.index("remove") + 1:]
        elif w[0] == "rm" and any(t.startswith("-") and "r" in t.lower() for t in w[1:]):
            cands = w[1:]
        elif w[0].lower() in ("remove-item", "rm", "del", "ri") and any(t.lower().startswith("-r") for t in w[1:]):
            cands = w[1:]
        elif w[0].lower() in ("rmdir", "rd") and any(t.lower().lstrip("/") == "s" for t in w[1:]):
            cands = w[1:]
        for t in cands:
            if t.startswith("-") or t.lower().lstrip("/") in ("s", "q"):
                continue
            t = _drive(t)
            p = t if os.path.isabs(t) else os.path.join(cwd, t)
            if os.path.isdir(p):
                out.append(p)
    return out


def dirty_forced_removal(command, cwd):
    """`git worktree remove --force|-f <dir>` on a worktree with uncommitted changes -> (dir, files) or None."""
    for w in _parts(command):
        if "git" not in w or "worktree" not in w or "remove" not in w or not ({"--force", "-f"} & set(w)):
            continue
        base = _drive(os.path.join(cwd, w[w.index("-C") + 1])) if "-C" in w and w.index("-C") + 1 < len(w) else cwd
        targets = [t for t in w[w.index("remove") + 1:] if not t.startswith("-")]
        if not targets:
            continue
        t = _drive(targets[0])
        path = t if os.path.isabs(t) else os.path.join(base, t)
        if not os.path.isdir(path):
            continue
        status = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace").stdout.splitlines()
        files = [s[3:].strip() for s in status if s.strip() and s[3:].strip() != ".claude/settings.local.json"]
        if files:
            return path, files
    return None


def check_links(command, cwd, depth=0):
    """-> (2, message) or (0, '') — every session. A command IronPale's `run` would start is checked the same way."""
    if re.search(LINK_CREATE, command or "", re.I):
        return 2, ("[SHELL_LINK] IronPale project hook: creating a link (junction/symlink) is denied. Delete tools follow "
                   "links and empty the target. If data from elsewhere is needed, use a read-only copy.")
    for folder in delete_targets(command, cwd):
        link = link_inside(folder)
        if link:
            return 2, (f"[SHELL_LINK_DELETE] IronPale project hook: the folder to delete contains a link: {link}. The "
                       f"delete would follow it and empty the target. Remove the link on its own first (`cmd //c rmdir "
                       f"<link>` removes only the link), then the folder.")
    dirty = dirty_forced_removal(command, cwd)
    if dirty:
        return 2, (f"[SHELL_DIRTY_WORKTREE] IronPale project hook: {dirty[0]} has uncommitted changes and cannot be "
                   f"force-removed: {dirty[1][:8]}. Commit or copy them first.")
    return _check_wrapped(check_links, command, depth, cwd)


# IronPale commands that change a ticket's record or the rules: the coordinator's and the human's, never an agent's.
# An agent that could run them could hand itself work, record its own `verified`, ship, accept its own result, plant a
# lesson, produce a green trial with a command of its choosing, or reinstall the hooks. Kept for naming them in
# `agent_commands_allowed`; the check itself works from the other side (AGENT_COMMANDS).
COORDINATOR_COMMANDS = ("handoff", "return", "ship", "verdict", "close", "lesson", "trial", "init", "install", "uninstall",
                        "calibrate", "domains")
# What an agent may run: an allowlist, so a command nobody thought of, or one the check cannot read, is refused rather
# than let through. A command listed with a flag is free only without that flag (it writes with it). The guards
# themselves (`path-guard`, `return-check` ...) are not on the list: run by hand with made-up input, `return-check`
# would record a reviewer's verdict the reviewer never gave.
AGENT_COMMANDS = {"validate": None, "status": None, "check": None, "audit": None, "recall": None, "tokens": None, "judge": None,
                  "ask": None, "receipts": None, "hypothesis": None, "run": None, "search": None, "resume": None,
                  "recover": "--settle",
                  "domains": "--generate", "vault": "--secure"}
_PYTHON = re.compile(r"^(?:.*/)?(?:python[0-9.]*|py)(?:\.exe)?$", re.I)
_TEST_MODULES = ("unittest", "pytest", "py_compile")     # `python -m` these reads IronPale's files, it does not run them
_PY_VALUED = ("-X", "-W", "--check-hash-based-pycs")     # interpreter options whose value is the next word
_PROGRAMS = ("ironpale", "ironpale.exe", "ironpale.cmd")
# How the agent is told to write an IronPale call.
_CLI_FORM = "python <hook.py>"


def _is_program(word):
    """Does this word name IronPale's CLI file: `.../hook.py`, or a program called ironpale at any path?"""
    low = word.lower().replace("\\", "/")
    return low.endswith("hook.py") or low.rsplit("/", 1)[-1] in _PROGRAMS


def _cli_at(words):
    """Index of the word that runs the IronPale CLI in one shell command, or None. Only in command position: run
    directly, or by a Python interpreter after its own options (`python -I -B .../hook.py`, `python -m ironpale.hook`),
    so `grep hook.py README.md` or `cat .../hook.py` stay free."""
    def cli(w, prev):
        low = w.lower()
        return (low.endswith("hook.py") or (prev == "-m" and low in ("ironpale.hook", "ironpale/hook", "ironpale"))
                or (prev is None and low.rsplit("/", 1)[-1] in _PROGRAMS))
    if cli(words[0], None):
        return 0
    if not _PYTHON.match(words[0]):
        return None
    for i in range(1, len(words)):
        if words[i - 1] in _PY_VALUED:
            continue                                   # `python -X utf8 .../hook.py`: the option's value
        if cli(words[i], words[i - 1]):
            return i
        if words[i - 1] == "-m" and words[i].lower() in _TEST_MODULES:
            return None                                # `python -m pytest tests/test_hook.py`: a test run
        if not words[i].startswith("-") and words[i - 1] != "-m":
            return None                                # python ran something else first (a script, -c code)
    return None


_ASSIGN = re.compile(r"""(?:^|[;&|\n]\s*)\$?([A-Za-z_]\w*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s;&|]+))""")


def _expand(text):
    """Variables set to the IronPale CLI in the same command (`H="python .../hook.py"; $H return ...`,
    `$h = '.../hook.py'; & python $h verdict`) are written out where they are used, the way the shell would.
    -> (text, names of the variables expanded)."""
    names = {}
    for m in _ASSIGN.finditer(text):
        value = next(g for g in m.groups()[1:] if g is not None)
        if "hook.py" in value.lower() or "ironpale.hook" in value.lower() or any(
                _is_program(w) for w in value.split()):
            names[m.group(1).lower()] = value
    for name, value in names.items():
        text = re.sub(r"\$\{?" + re.escape(name) + r"\}?(?![\w=]|\s*=[^=])", lambda _m: value, text, flags=re.I)
    return text, set(names)


# Programs that run the rest of their words as a command of its own (`nohup python ...`); their options are skipped.
_PREFIXES = {"nohup", "time", "exec", "command", "builtin", "nice", "timeout", "call", "start", "sudo", "xargs"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
_POWERSHELL = {"powershell", "pwsh"}
# PowerShell options that take a value (so the value is not read as the command).
_PS_VALUED = ("executionpolicy", "windowstyle", "workingdirectory", "version", "configurationname", "outputformat",
              "inputformat", "psconsolefile", "settingsfile", "custompipename")
MAX_LAUNCH_DEPTH = 4


def _program(word):
    return re.sub(r"\.(exe|cmd|bat|com)$", "", word.replace("\\", "/").rsplit("/", 1)[-1].lower())


UNREADABLE = object()       # `unwrap`'s inner command when a launcher runs something this check cannot read


def _decoded(text):
    """An `-EncodedCommand` as PowerShell reads it: a trailing odd byte is dropped and a bad character is replaced,
    not a reason to read nothing. UNREADABLE when it is not base64 at all."""
    import base64
    import binascii
    try:
        raw = base64.b64decode(re.sub(r"\s+", "", text), validate=True)
    except (binascii.Error, ValueError):
        return UNREADABLE
    return raw[:len(raw) - len(raw) % 2].decode("utf-16-le", errors="replace")


def _rest(words):
    """The command text a launcher runs, from the words after its switch. The first word is taken as written (it is the
    whole command when quoted: `bash -c 'a; b'`); the others are quoted again, so a path with a space stays one word."""
    return (words[0] + " " + shlex.join(words[1:])).strip() if words else ""


def unwrap(words):
    """One shell command's words with launchers taken off -> (words, inner). `inner` is the command text a shell
    starter runs (`cmd /c ...`, `bash -c ...`, `powershell -Command ...`), to be read as a command of its own; else
    None, and `words` has prefixes (`env [VAR=x ...]`, `nohup`, `time`, `exec`, `FOO=1`) taken off."""
    while words:
        prog = _program(words[0])
        if _ENV.match(words[0]) and len(words) > 1:
            words = words[1:]                                       # `FOO=1 python ...`
        elif prog == "env":
            rest = list(words[1:])
            while rest and (rest[0].startswith("-") or _ENV.match(rest[0])):
                w = rest.pop(0)
                if w in ("-S", "--split-string") or w.startswith("--split-string="):
                    return [], _rest(([w.split("=", 1)[1]] if "=" in w else []) + rest)
                if w in ("-u", "--unset", "-C", "--chdir") and rest:
                    rest.pop(0)
            words = rest
        elif prog in _PREFIXES:
            rest = list(words[1:])
            while rest and (rest[0].startswith("-") or rest[0] == "" or (prog == "start" and rest[0].startswith("/"))
                            or (prog in ("nice", "timeout") and re.fullmatch(r"[\d.]+[smhd]?", rest[0]))):
                rest.pop(0)
            words = rest
        elif prog == "cmd":
            # cmd's switches may be glued (`/d/c`, `/s/c`) and the command may follow the switch directly (`/cpython`);
            # /c, /k and /r run what follows. No other cmd switch starts with c, k or r.
            for i in range(1, len(words)):
                w = words[i]
                if not w.startswith("/"):
                    break
                m = re.search(r"/[ckrCKR]", w)
                if m:
                    glued = w[m.end():]
                    return [], _rest(([glued] if glued else []) + words[i + 1:])
            return words, None
        elif prog in _SHELLS:
            i = 1
            while i < len(words):
                w = words[i]
                if w in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
                    i += 2
                    continue
                if w.startswith("-") and not w.startswith("--") and "c" in w[1:]:
                    return [], _rest(words[i + 1:])
                if not w.startswith(("-", "+")):
                    break                                           # a script file: not read here
                i += 1
            return words, None
        elif prog in _POWERSHELL:
            i = 1
            while i < len(words):
                w = words[i].lower()
                opt = w.lstrip("-/")
                if not w.startswith(("-", "/")):
                    return [], _rest(words[i:])                     # no option: the rest is the command
                if opt == "c" or (len(opt) >= 2 and "command".startswith(opt)):     # `-co` is -Command to PowerShell
                    return [], _rest(words[i + 1:])
                if opt in ("e", "ec") or (len(opt) >= 2 and "encodedcommand".startswith(opt)):
                    return [], _decoded(words[i + 1]) if i + 1 < len(words) else ""
                if opt == "f" or (len(opt) >= 2 and "file".startswith(opt)):
                    return words, None                              # a script file: not read here
                valued = opt in ("ep", "ex", "w", "wd", "v", "o", "of", "if") or (
                    len(opt) >= 2 and any(name.startswith(opt) for name in _PS_VALUED))
                i += 2 if valued else 1
            return words, None
        else:
            return words, None
    return words, None


def ironpale_calls(command, strict=True, depth=0):
    """The IronPale subcommands a shell command runs -> [(name or None, words)]. None means it calls IronPale in a way
    this check cannot read: a quoted or variable subcommand it cannot resolve, the CLI path kept in a variable it
    cannot follow, or IronPale run as code (`python -c ...`, runpy). `strict` (the agent check) reads a whole command
    that mixes IronPale with Python code as unreadable; the main session's pass reads the plain calls in it anyway.
    A command started through a launcher (`cmd /c`, `bash -c`, `powershell -Command`, `env`, `nohup` ...) or after a
    single `&` is read the same way, up to MAX_LAUNCH_DEPTH launchers deep."""
    text = re.sub(r"`\r?\n|\\\r?\n", " ", command or "")          # PowerShell and shell line continuations
    text, assigned = _expand(text)
    out = []
    # An agent may read its own envelope from Python; the envelope's name is not a call to the CLI.
    low = text.lower().replace(".ironpale_envelope.json", "")
    python = r"(?:^|[\s/'\"&;(])(?:python[0-9.]*|py)(?:\.exe)?['\"]?\s+"
    if strict and ("ironpale" in low or "hook.py" in low) and (re.search(python + r"(?:-\S+\s+)*-c\b", low) or (
            re.search(python, low) and re.search(r"\brunpy\b|\bimportlib\b", low))):
        return [(None, [])]                    # IronPale run as code: split on `;` the code would be misread
    # Blocks and groups run what is inside them as commands: `powershell -c "& {python ...}"`, `{ a; }`, `(a)`, `$(a)`.
    # Read their insides as commands; a quoted word keeps its brackets' place as a space and stays one word.
    text = re.sub(r"[{}()]", " ", text)
    # A single `&` ends a command too (cmd: one after the other; sh: in the background). Not `2>&1`, `&>` or `&&`; a
    # PowerShell call operator in front (`& python ...`) leaves an empty part before it.
    for part in re.split(r"&&|\|\||;|\||\r?\n|(?<![&>])&(?![&>])", text):
        m = re.match(r"\s*\$?([A-Za-z_]\w*)\s*=", part)
        if m and m.group(1).lower() in assigned:
            continue                                                  # the assignment itself; its uses are expanded
        try:
            words = shlex.split(part.replace("\\", "/"), posix=True)
        except ValueError:
            words = [w.strip("'\"") for w in part.replace("\\", "/").split()]
        while words and words[0] in ("&", "."):                     # PowerShell call operators (only in front: a
            words = words[1:]                                         # `.` later is an argument, `rm -rf .`)
        if not words:
            continue
        if "=" in words[1:2] and any(_is_program(w) for w in words):
            out.append((None, words))                                 # `$h = '.../hook.py'`: run later from a variable
            continue
        whole = words
        words, inner = unwrap(words)
        if inner is UNREADABLE:
            out.append((None, whole))                                  # a launcher runs what cannot be read: refused
            continue
        if inner is not None:
            if depth < MAX_LAUNCH_DEPTH:
                out.extend(ironpale_calls(inner, strict, depth + 1))
            elif "ironpale" in inner.lower() or "hook.py" in inner.lower():
                out.append((None, [inner]))                           # launchers nested past reading: refused
            continue
        while words and words[0] in ("&", "."):
            words = words[1:]
        if not words:
            continue
        i = _cli_at(words)
        if i is None:
            continue
        if "=" in words[i]:                                           # `$h = '.../hook.py'` / `H=.../hook.py`
            out.append((None, words))
            continue
        rest = words[i + 1:]
        name = rest[0].lower() if rest else ""
        out.append((name if re.fullmatch(r"[a-z][a-z-]*", name or "x") else None, words))
    return out


# ------------------------------------------------------------------------------------------------ completeness rule
# For an agent, every mention of the IronPale CLI in the command text must be accounted for (see
# check_coordinator_commands). A mention: a word ending in hook.py, the module (`ironpale.hook`, `-m ironpale`), the
# program (`ironpale.exe`, `ironpale <subcommand>`), also with quotes, escapes, `+` joins or variables taken out, and
# a glob that picks hook.py (`hoo*.py`, `hook.p?`, `ironpale/*.py`).
_CLI_NAMES = sorted(set(COORDINATOR_COMMANDS) | set(AGENT_COMMANDS) | {
    "check", "resume-note", "path-guard", "spin-post", "spin-lock", "return-check", "turn-limit",
    "resume-gate", "ledger", "judge-backend", "key"}, key=len, reverse=True)
_MENTION = re.compile(r"hook\.py(?!\w)|ironpale[./\\]hook(?!\w)|-m\s*['\"]?(ironpale)(?![\w-])"
                      r"|(?<![\w.-])(ironpale)\.(?:exe|cmd|bat)(?!\w)"
                      r"|(?<![\w.-])(ironpale)['\"]?\s+['\"]?(?:" + "|".join(map(re.escape, _CLI_NAMES)) + r")(?![\w-])",
                      re.I)
_GENERIC = ("x", "x.py", "zzzz.py", "zzzzzzzzzz.py")          # a glob these match names any file, not hook.py
# Programs that only read or name files and cannot run them: a mention in their arguments is a harmless reference.
_READERS = {"grep", "egrep", "fgrep", "findstr", "cat", "type", "head", "tail", "less", "more", "wc", "ls", "dir", "stat",
            "file", "diff", "get-content", "gc", "select-string", "sls", "get-item", "gi", "get-childitem", "gci",
            "test-path"}
_FILTERS = {"sort", "uniq", "cut", "tr", "nl", "column", "select-object", "select", "sort-object", "measure-object",
            "measure", "format-table", "ft", "format-list", "fl", "out-string", "out-host", "out-null"}
_ECHOES = {"echo", "printf", "write-output", "write-host"}    # print their words: harmless at top level only
_WRITERS = {"set-content", "out-file", "add-content", "tee", "tee-object"}   # write text to a file, run nothing
# Programs that run text they are given as commands: a here-doc or here-string fed to a command naming one of these is
# read as commands. Fed to anything else (`python -`, `cat > file`, `git commit -F -`) it is the program's input, like
# a script file the agent writes, which reading shell text does not judge.
_SHELLISH = _SHELLS | _POWERSHELL | {"cmd", "iex", "invoke-expression", "invoke-command", "icm", "xargs", "eval",
                                     "source", ".", "wsl", "busybox", "parallel", "su", "script"}
_GIT_READS = {"diff", "log", "show", "blame", "annotate", "status", "grep", "ls-files", "ls-tree", "rev-parse", "shortlog",
              "describe", "cat-file", "whatchanged", "reflog", "add", "commit", "rm", "mv", "restore", "checkout", "stash"}
_SED_PRINT = re.compile(r"^(?:(?:\d+|\$|/[^/]*/)(?:,(?:\d+|\$|/[^/]*/|\+\d+))?)?p$")
_KEYWORDS = {"!", "if", "then", "else", "elif", "elseif", "do", "while", "until", "&", "."}
_NULL = {"/dev/null", "nul", "nul:", "$null"}
MAX_NEST = 40


def _names_cli(word):
    """Does this word (or quoted string) mention the IronPale CLI, as written or as the shell would assemble it?"""
    if not word:
        return False
    for v in {word.replace("\\", "/"), re.sub(r"[\\`^+'\"]|\$\{[^}]*\}|\$\w+", "", word)}:
        if _MENTION.search(v):
            return True
        for token in v.split():
            path = token.rstrip("/")
            comp = path.rsplit("/", 1)[-1].lower()
            if re.search(r"[*?\[]", comp) and fnmatch.fnmatchcase("hook.py", comp) and (
                    "ironpale" in path.lower() or not any(fnmatch.fnmatchcase(g, comp) for g in _GENERIC)):
                return True
    return False


def _ansi_escape(s, j):
    """The escape at s[j] inside bash's `$'...'` (`\\x68`, `\\150`, `\\u0068`, `\\n` ...) -> (its character, the index after)."""
    e = s[j + 1]
    for lead, digits, base in (("x", 2, 16), ("u", 4, 16), ("U", 8, 16)):
        if e == lead:
            m = re.match(r"[0-9a-fA-F]{1,%d}" % digits, s[j + 2:])
            return (chr(min(int(m.group(), base), 0x10FFFF)), j + 2 + len(m.group())) if m else (e, j + 2)
    m = re.match(r"[0-7]{1,3}", s[j + 1:])
    if m:
        return chr(int(m.group(), 8)), j + 1 + len(m.group())
    return {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "v": "\v"}.get(e, e), j + 2


class _Word:
    __slots__ = ("text", "start", "end", "quoted")

    def __init__(self, text, start, end, quoted):
        self.text, self.start, self.end, self.quoted = text, start, end, quoted


class _Cmd:
    """One simple command: its words (a nested command's place is "\\x00" for `$(...)` and backticks, "\\x01" for a
    group or block), the here-doc or here-string text fed to it, the files it redirects from or to, whether it holds a
    nested command, whether its output goes to a file, the command it pipes into, and how deeply it is nested."""

    def __init__(self, depth=0):
        self.words, self.data, self.files, self.subst, self.redirect, self.pipe_to = [], [], [], False, False, None
        self.depth = depth


class _Text:
    """A command text read into simple commands the way one shell reads it: `sh` (Git Bash: backslash escapes,
    backticks run a command) or `ps` (PowerShell: the backtick escapes, a backslash is a path separator). Nested
    commands (`$(...)`, backticks, `( )`, `{ }`, `<( )`, unquoted here-doc bodies) become commands of their own; every
    word keeps where it stands in the text. Comments are kept as spans that run nothing."""

    def __init__(self, s, mode):
        self.s, self.ps = s, mode == "ps"
        self.sq, self.dqs = ("'\u2018\u2019\u201a\u201b", '"\u201c\u201d\u201e') if self.ps else ("'", '"')
        self.cmds, self.comments, self.deep, self.unclosed = [], [], False, False
        self.seq(0, None, 0)

    def seq(self, i, close, depth):
        """Read commands from s[i:] up to the bracket or backtick `close` -> the index after it."""
        s, n, ps = self.s, len(self.s), self.ps
        if depth > MAX_NEST:
            self.deep = True
            return n
        st = {"cmd": _Cmd(depth), "w": None, "start": i, "q": False, "target": None, "pend": []}
        self.cmds.append(st["cmd"])

        def add(text, at, quoted=False):
            if st["w"] is None:
                st["w"], st["start"], st["q"] = [], at, False
            st["w"].append(text)
            st["q"] = st["q"] or quoted

        def end_word(at):
            if st["w"] is None:
                return
            w, target = _Word("".join(st["w"]), st["start"], at, st["q"]), st["target"]
            st["w"], st["target"] = None, None
            if target == "here":
                st["cmd"].data.append(w)
                return
            if target == "out" and w.text.lower() not in _NULL:
                st["cmd"].redirect = True
            (st["cmd"].files if target else st["cmd"].words).append(w)

        def end_cmd(at, pipe=False):
            end_word(at)
            new = _Cmd(depth)
            self.cmds.append(new)
            if pipe:
                st["cmd"].pipe_to = new
            st["cmd"] = new

        while i < n:
            c = s[i]
            if (c == "#" and st["w"] is None) or (ps and s.startswith("<#", i)):
                j = s.find("#>", i + 2) if c == "<" else s.find("\n", i)
                j = n if j < 0 else j + (2 if c == "<" else 0)
                self.comments.append((i, j))
                i = j
            elif close and c == close:
                end_cmd(i)
                return i + 1
            elif c in " \t\r":
                end_word(i)
                i += 1
            elif c == "\n":
                end_cmd(i)
                i = self.heredocs(i + 1, st["pend"], depth)
                st["pend"] = []
            elif ps and st["w"] is None and s.startswith("--%", i) and s[i + 3:i + 4] in ("", " ", "\t", "\n"):
                j = min(x for x in (s.find("\n", i), s.find("|", i), n) if x >= 0)
                add(s[i + 3:j], i, True)                            # PowerShell's stop-parsing token: the rest of
                end_word(j)                                         # the line is passed on as written
                i = j
            elif c in self.sq or (c == "$" and not ps and s.startswith("$'", i)):
                ansi, j, chars = c == "$", i + (2 if c == "$" else 1), []
                while j < n and (s[j] not in self.sq or (ps and s[j + 1:j + 2] and s[j + 1] in self.sq)):
                    if ansi and s[j] == "\\" and j + 1 < n:
                        ch, j = _ansi_escape(s, j)
                        chars.append(ch)
                    elif ps and s[j] in self.sq:
                        chars.append("'")                           # a doubled quote is one quote
                        j += 2
                    else:
                        chars.append(s[j])
                        j += 1
                self.unclosed = self.unclosed or j >= n
                add("".join(chars), i, True)
                i = j + 1
            elif ps and c == "@" and s.startswith(("@'", '@"'), i) and s[i + 2:i + 3] in ("\n", "\r"):
                q = s[i + 1]
                end = s.find("\n" + q + "@", i + 2)
                self.unclosed = self.unclosed or end < 0
                end = n if end < 0 else end
                text = self.dq(i + 2, st["cmd"], depth, end)[0] if q == '"' else s[i + 2:end]
                add(text, i, True)
                i = end + 3
            elif c in self.dqs:
                text, j = self.dq(i + 1, st["cmd"], depth)
                add(text, i, True)
                i = j + 1
            elif c == "\\" and not ps:
                if s.startswith(("\\\n", "\\\r\n"), i):
                    i += 2 if s[i + 1] == "\n" else 3
                    continue
                add(s[i + 1:i + 2], i)
                i += 2
            elif c == "`":
                if ps:
                    if s.startswith(("`\n", "`\r\n"), i):
                        i += 2 if s[i + 1] == "\n" else 3
                        continue
                    add(s[i + 1:i + 2], i)
                    i += 2
                    continue
                st["cmd"].subst = True
                add("\x00", i)
                i = self.seq(i + 1, "`", depth + 1)
            elif s.startswith("$(", i) or c == "(" or (c == "{" and st["w"] is None):
                st["cmd"].subst = True
                add("\x00" if c == "$" else "\x01", i)
                i = self.seq(i + (2 if c == "$" else 1), "}" if c == "{" else ")", depth + 1)
            elif s.startswith("${", i):
                j = s.find("}", i)
                j = n - 1 if j < 0 else j
                add(s[i:j + 1], i)
                i = j + 1
            elif c == ";" or c == ")":
                end_cmd(i)
                i += 1
            elif c == "|":
                double = s.startswith("||", i)
                end_cmd(i, pipe=not double)
                i += 2 if double or s.startswith("|&", i) else 1
            elif c == "&" and not s.startswith("&>", i):
                end_cmd(i)
                i += 2 if s.startswith("&&", i) else 1
            elif c in "<>&":
                i = self.redirect(i, st, end_word, add, depth)
            else:
                add(c, i)
                i += 1
        end_cmd(n)
        return n

    def redirect(self, i, st, end_word, add, depth):
        """A redirection at s[i] (`>`, `>>`, `2>&1`, `&>`, `<`, `<<<`, `<<EOF`, `<(...)`) -> the index after it."""
        s, n = self.s, len(self.s)
        fd = "".join(st["w"]) if st["w"] is not None and not st["q"] and "".join(st["w"]).isdigit() else None
        if fd is not None:
            st["w"] = None
        else:
            end_word(i)
        if s.startswith(("<(", ">("), i):
            st["cmd"].subst = True
            add("\x00", i)
            return self.seq(i + 2, ")", depth + 1)
        if s.startswith("<<<", i):
            st["target"] = "here"
            return i + 3
        if s.startswith("<<", i):
            j = i + 2
            strip = s.startswith("-", j)
            j += strip
            while j < n and s[j] in " \t":
                j += 1
            chars, quoted = [], False
            while j < n and s[j] not in " \t\r\n;|&<>()":
                if s[j] in "'\"":
                    e = s.find(s[j], j + 1)
                    e = n if e < 0 else e
                    chars.append(s[j + 1:e])
                    quoted, j = True, e + 1
                elif s[j] == "\\":
                    chars.append(s[j + 1:j + 2])
                    quoted, j = True, j + 2
                else:
                    chars.append(s[j])
                    j += 1
            st["pend"].append(("".join(chars), strip, not quoted, st["cmd"]))
            return j
        if s[i] == "&" or s[i] == ">":
            j = i + (1 if s[i] == ">" else 2)
            j += s[j:j + 1] in (">", "|")
            if s[j:j + 1] == "&":
                k = j + 1
                while k < n and (s[k].isdigit() or s[k] == "-"):
                    k += 1
                if k > j + 1:
                    return k                                 # `2>&1`: a copy of another descriptor
                j += 1
            st["target"] = "out" if fd in (None, "1") else "err"
            return j
        st["target"] = "in"
        return i + 1 + (s[i + 1:i + 2] in ("&", ">"))

    def heredocs(self, i, pend, depth):
        """The bodies of the here-docs opened on the line just ended, from s[i:] -> the index after the last one."""
        s, n = self.s, len(self.s)
        for delim, strip, expand, cmd in pend:
            j, end, after = i, n, n
            while j < n:
                e = s.find("\n", j)
                line_end = n if e < 0 else e
                line = s[j:line_end].rstrip("\r")
                if (line.lstrip("\t") if strip else line) == delim:
                    end, after = j, min(line_end + 1, n)
                    break
                j = line_end + 1
            text = self.dq(i, cmd, depth, end)[0] if expand else s[i:end]
            cmd.data.append(_Word(text, i, end, True))
            i = after
        return i

    def dq(self, i, cmd, depth, end=None):
        """Double-quoted text from s[i:] to its closing quote, or to `end` -> (text, index of the end). `$(...)` and
        (in sh) backticks inside it run commands of their own."""
        s, ps = self.s, self.ps
        limit, out = len(s) if end is None else end, []
        while i < limit:
            c = s[i]
            if end is None and c in self.dqs:
                if ps and s[i + 1:i + 2] and s[i + 1] in self.dqs:
                    out.append('"')
                    i += 2
                    continue
                return "".join(out), i
            if (not ps and c == "\\" and s[i + 1:i + 2] in ('"', "\\", "$", "`", "\n")) or (ps and c == "`"):
                out.append("" if s[i + 1:i + 2] == "\n" else s[i + 1:i + 2])
                i += 2
            elif s.startswith("$(", i) or (not ps and c == "`"):
                cmd.subst = True
                out.append("\x00")
                i = self.seq(i + (1 if c == "`" else 2), "`" if c == "`" else ")", depth + 1)
            elif s.startswith("${", i):
                e = s.find("}", i)
                e = limit - 1 if e < 0 else e
                out.append(s[i:e + 1])
                i = e + 1
            else:
                out.append(c)
                i += 1
        self.unclosed = self.unclosed or end is None
        return "".join(out), limit


_FOR = re.compile(r"(?:^|[;&|\n({]\s*)for\s+([A-Za-z_]\w*)\s+in\s+([^;&|\n]*)")


def _settings(text):
    """Variables the command sets -> (match, name, value): `H=...`, `$h = ...`, and a bash `for f in a b` loop, whose
    variable stands for the first item that mentions the CLI (else the first item)."""
    for m in _ASSIGN.finditer(text):
        yield m, m.group(1).lower(), next(g for g in m.groups()[1:] if g is not None)
    for m in _FOR.finditer(text):
        items = m.group(2).split()
        if items:
            yield m, m.group(1).lower(), next((i for i in items if _names_cli(i)), items[0])


def _expand_check(text):
    """`_expand` for every variable the command sets, so a path assembled in variables is read too. A value with a quote
    or backtick is not written in (it would move the quotes). -> (text, names of variables holding a mention of the
    CLI whose every use is a plain `$name`, which `_expand` wrote out where it is used)."""
    original, cli, risky = text, set(), set()
    for _ in range(3):
        names = {}
        for m, name, value in _settings(text):
            unsafe = re.search(r"['\"`\x00\x01]|\$\(", value)             # would move quotes or add a command
            if _names_cli(value):
                cli.add(name)
                if unsafe:
                    risky.add(name)                                 # not written in, so its uses cannot be read
            if not unsafe:
                names[name] = value
        new = text
        for name, value in names.items():
            new = re.sub(r"\$\{" + re.escape(name) + r"\}|\$" + re.escape(name) + r"(?![\w=]|\s*=[^=])",
                         lambda _m: value, new, flags=re.I)
        if new == text or len(new) > 200000:
            break
        text = new
    bare = list(original)
    for m, _name, _value in _settings(original):                   # the names being set are not references
        bare[m.start(1):m.end(1)] = " " * (m.end(1) - m.start(1))
    bare = "".join(bare)
    ok = {name for name in cli - risky
          if not re.search(r"(?<![\w$])(?<!\$\{)" + re.escape(name) + r"(?!\w)", bare, re.I)}
    return text, ok


def _git_reads(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-c" or args[i].startswith(("--config-env", "--exec-path")):
            return False                                            # `-c alias.x=!...` runs a command
        i += 2 if args[i] in ("-C", "--git-dir", "--work-tree", "--namespace") else 1
    if i >= len(args) or args[i] not in _GIT_READS:
        return False
    return not (args[i] == "grep" and any(a.startswith(("-O", "--open-files-in-pager")) for a in args[i + 1:]))


def _sed_reads(args):
    scripts, quiet, i = [], False, 0
    while i < len(args):
        a = args[i]
        if a in ("-n", "--quiet", "--silent"):
            quiet = True
        elif a == "-e" and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 1
        elif a.startswith("-") and a not in ("-E", "-r", "--regexp-extended", "-s", "-u", "-z"):
            return False                                            # -i edits, -f reads a script file
        elif not scripts:
            scripts.append(a)
        i += 1
    return quiet and bool(scripts) and all(_SED_PRINT.match(p.replace(" ", "")) for s in scripts
                                           for p in s.split(";") if p.strip())


def _reads(words):
    """Does this command only read or name files (a harmless reference to the CLI)?"""
    prog, args = _program(words[0]), words[1:]
    if prog in _READERS:
        return True
    if prog == "rg":
        return not any(a == "--pre" or a.startswith("--pre=") for a in args)
    if prog == "find":
        return not any(a.lstrip("-").lower() in ("exec", "execdir", "ok", "okdir", "delete", "fprint", "fprint0",
                                                   "fprintf", "fls") for a in args)
    if prog == "sed":
        return _sed_reads(args)
    if prog == "git":
        return _git_reads(args)
    if _PYTHON.match(words[0]):
        i = 1
        while i < len(words) and words[i].startswith("-") and words[i] not in ("-m", "-c"):
            i += 2 if words[i] in _PY_VALUED else 1
        if words[i:i + 1] != ["-m"] or i + 1 >= len(words) or words[i + 1].lower() not in _TEST_MODULES:
            return False
        return words[i + 1].lower() == "py_compile" or all("test" in w.lower() for w in words[i + 2:] if _names_cli(w))
    return False


def _awk_filters(words):
    return _program(words[0]) in ("awk", "gawk") and not any(
        a == "-f" or re.search(r"system|getline|\|", a) for a in words[1:])


def _sinks_safe(cmd):
    """Is this command's output piped only into readers, filters and writers (nothing that runs it)?"""
    sink = cmd.pipe_to
    while sink is not None:
        sw = [w.text.replace("\\", "/") for w in sink.words]
        if sw and not (_reads(sw) or _program(sw[0]) in _FILTERS | _WRITERS or _awk_filters(sw)):
            return False
        sink = sink.pipe_to
    return True


def _command_ok(cmd, cfg, ok_names, depth, blocks_run=False):
    """Is every mention of the CLI in this one command accounted for? -> (ok, the mention). `blocks_run`: the text runs
    the output of a loop, group or `$(...)` (`done | bash`, `{ ...; } | sh`, `$(...)` in command position), so no
    reference inside it counts as harmless."""
    raw = [w.text for w in cmd.words]
    body_runs = bool({_program(w) for w in raw} & _SHELLISH) or not _sinks_safe(cmd)
    data = [w.text for w in (cmd.data if body_runs else []) + cmd.files]
    glued = re.sub(r"\s+\+\s+", "", " ".join(raw)).split(" ") if "+" in raw else []
    named = [w for w in raw + data + glued if _names_cli(w)]
    words = [w.replace("\\", "/") for w in raw]
    if not named and not _MENTION.search(" ".join(words + data)):
        return True, ""
    seen = (named or [" ".join(raw + data)])[0]
    k = 0
    while k < len(words) and words[k] in _KEYWORDS:
        k += 1
    words, first = words[k:], cmd.words[k:]
    if not words:
        return False, seen
    if words[0] == "for" and words[2:3] == ["in"]:                 # a loop list: its variable was written out
        return not any(_names_cli(w) for w in words[3:]) or words[1].lower() in ok_names, seen
    if len(words) == 1 and first[0].quoted and cmd.pipe_to and not cmd.subst and _sinks_safe(cmd):
        return True, seen                                           # PowerShell `@"..."@ | Set-Content f`: text
    if all(_ENV.match(w) for w in words):                           # `H=...`: setting variables, running nothing
        return all(not _names_cli(w.split("=", 1)[1]) or w.split("=", 1)[0].lower() in ok_names for w in words), seen
    m = re.match(r"^\$([A-Za-z_][\w:]*)(=.*)?$", words[0], re.S)
    if m and (m.group(2) is not None or words[1:2] == ["="]):      # PowerShell `$h = ...`
        v = 2 if m.group(2) is None else 1
        if m.group(2) in (None, "=") and len(words) > v and not first[v].quoted and re.match(r"[A-Za-z]", words[v]):
            words = words[v:]                                       # `$out = python .../hook.py status` runs it
        else:
            values = ([m.group(2)[1:]] if m.group(2) else []) + words[v:]
            return not any(_names_cli(w) for w in values + glued) or m.group(1).lower() in ok_names, seen
    rest, inner = unwrap(words)
    if inner is UNREADABLE or any(_names_cli(d) for d in data) and inner is not None:
        return False, seen
    if inner is not None:                       # a launcher: what it runs is read as a command of its own
        if depth >= MAX_LAUNCH_DEPTH or any(w.replace("\\", "/") not in inner for w in named):
            return False, seen
        bad = _unaccounted(inner, cfg, depth + 1)
        return bad is None, bad or seen
    stripped = words[:len(words) - len(rest)]
    if not rest or any(_names_cli(w) for w in stripped):
        return False, seen
    i = _cli_at(rest)
    if i is not None:                           # (a) a plain call: only an agent command, read in full
        name = rest[i + 1].lower() if len(rest) > i + 1 else ""
        flag = AGENT_COMMANDS.get(name)
        allowed = (name == "" or (name in AGENT_COMMANDS and (flag is None or flag not in rest))
                   or name in set(cfg.get("agent_commands_allowed") or []))
        if not allowed or any(_program(w) == "xargs" for w in stripped):     # xargs adds words of its own
            return False, seen
        if name == "run" and "--" in rest[i + 2:]:
            after = rest[rest.index("--", i + 2) + 1:]
            if after and depth >= MAX_RUN_DEPTH:
                return False, seen
            bad = _unaccounted(after[0] if len(after) == 1 else shlex.join(after), cfg, depth + 1) if after else None
            return bad is None, bad or seen
        return True, seen
    # (b) a harmless reference: a program that only reads or names files (or writes text to one), nothing run or
    # redirected into a file in the same command, and its output piped only into readers, filters and writers.
    if blocks_run or cmd.subst or not ((_reads(rest) or (_program(rest[0]) in _ECHOES and cmd.depth == 0))
                                       and not cmd.redirect or _program(rest[0]) in _WRITERS):
        return False, seen
    return _sinks_safe(cmd), seen


def _runs_block(cmd):
    """Does this command run the output of a loop, group or block (`done | bash`), or of `$(...)` (in command
    position)?"""
    words = [w.text for w in cmd.words if w.text not in _KEYWORDS]
    if words and words[0].startswith("\x00"):
        return True
    return bool(words) and cmd.pipe_to is not None and not _sinks_safe(cmd) and (
        words[0] in ("done", "fi", "esac") or all(w == "\x01" for w in words))


def _unaccounted(command, cfg, depth=0):
    """The first mention of the IronPale CLI in `command` that is neither a plain agent call nor a harmless reference,
    read the way Git Bash and the way PowerShell read it (both must account for it) -> its text, or None."""
    text, ok_names = _expand_check(command or "")
    for mode in ("sh", "ps"):
        t = _Text(text, mode)
        if mode == "ps" and t.unclosed:
            continue        # PowerShell parses the whole text first: with a quote left open it runs none of it
        if t.deep:
            return text[:80] if _names_cli(text) else None
        spans = [(a, b, True) for a, b in t.comments]
        blocks_run = any(_runs_block(cmd) for cmd in t.cmds)
        for cmd in t.cmds:
            ok, seen = _command_ok(cmd, cfg, ok_names, depth, blocks_run)
            if not ok:
                return seen
            spans += [(w.start, w.end, ok) for w in cmd.words + cmd.data + cmd.files]
        for m in _MENTION.finditer(text):           # every mention in the text sits in a word read above
            p = m.start(m.lastindex) if m.lastindex else m.start()
            cover = [x for x in spans if x[0] <= p < x[1]]
            if not cover or not min(cover, key=lambda x: x[1] - x[0])[2]:
                return text[max(0, p - 30):p + 40]
    return None


def check_coordinator_commands(command, cfg, depth=0):
    """-> (2, message) or (0, '') — for every sub-agent, bound or not (a reviewer is not bound by the builder's envelope,
    and must not record a verdict either). Only AGENT_COMMANDS pass; `agent_commands_allowed` adds commands a project
    lets its agents run. What `run` would start is read as a command of its own, so wrapping hides nothing.

    On top of the calls `ironpale_calls` reads, a completeness rule: every mention of the CLI in the text (after the
    variable expansion and `-EncodedCommand` decoding above) must be accounted for, as (a) a plain call of an agent
    command, read in full (in command position, alone or behind a launcher `unwrap` reads), or (b) a harmless
    reference, an argument of a program that only reads or names files (`_reads`: grep, rg, cat, Get-Content, git diff
    ..., `python -m unittest`), with no `$(...)`, backtick, group, or output into a file in that command and its output
    piped into nothing but readers. Anything else is refused, whatever wraps it: `$(...)`, eval, a loop body, a pipe or
    here-doc into a shell, find -exec, sudo -u, an unknown launcher, an iex. A path to hook.py assembled from pieces
    (quotes, escapes, `+`, variables set in the same command, a glob such as `hoo*.py`) counts as a mention.

    Text fed to a program that is not a shell (a here-doc or here-string into `python -`, `node -`, `cat > file`,
    `tee`, `git commit -F -`, Set-Content ...) is that program's input, not a mention: code an interpreter runs cannot
    be judged by reading shell text, the same as a script file. Fed to a shell or a launcher (bash, cmd, powershell,
    iex, xargs, eval ...), or piped from there into one, it is read as commands. `python -c` code naming IronPale
    stays refused (the strict rule in `ironpale_calls`).

    This reads command text; it is not a sandbox. Where it stops: an agent that writes a script file and runs it, or
    calls IronPale code from its own Python file or a here-doc fed to an interpreter, is not stopped (the caller pass
    and the seal are the layers for that); nor is a path read from a file, a listing or
    another program's output, built by string functions or arithmetic, or encoded other than with -EncodedCommand. A
    glob that matches any file (`*.py`) counts only in a folder named ironpale. Nothing yet tells an event written
    that way from the coordinator's own."""
    allowed = set(cfg.get("agent_commands_allowed") or [])
    for name, words in ironpale_calls(command):
        if name == "":
            continue                                   # the CLI with no subcommand prints its help
        if name in AGENT_COMMANDS and (AGENT_COMMANDS[name] is None or AGENT_COMMANDS[name] not in words):
            continue
        if name in allowed:
            continue
        what = f"`{name}`" if name else "an IronPale command this check cannot read (a variable or code)"
        return 2, (f"[SHELL_COORDINATOR_ONLY] IronPale project hook: {what} is the coordinator's or a human's, not an "
                   f"agent's. An agent may run: {', '.join(sorted(AGENT_COMMANDS))} (written out plainly). Put what you "
                   f"found in your report; the coordinator records it. (A project can allow a command with "
                   f"`agent_commands_allowed` in ironpale.json.)")
    seen = _unaccounted(command, cfg)
    if seen is not None:
        seen = re.sub(r"\s+", " ", re.sub(r"[\x00\x01]", "", seen).replace("`", "'")).strip()[:100]
        return 2, (f"[SHELL_COORDINATOR_ONLY] IronPale project hook: this command names the IronPale CLI where this "
                   f"check cannot account for it (`{seen}`). Write the IronPale call plainly as `{_CLI_FORM} "
                   f"<subcommand> ...`, one of the agent commands ({', '.join(sorted(AGENT_COMMANDS))}), with nothing "
                   f"wrapped around it. Reading IronPale's files (grep, cat, git diff, Get-Content ...) stays free.")
    return _check_wrapped(check_coordinator_commands, command, depth, cfg)


MAX_RUN_DEPTH = 4


def wrapped(command):
    """The commands IronPale's `run` would start, read from `command`: what follows `run [options] --`. One word is
    the command as written (`run -- "rm -rf x"`); several are joined."""
    out = []
    for name, words in ironpale_calls(command, strict=False):
        i = _cli_at(words) if name == "run" else None
        rest = words[i + 2:] if i is not None else []
        if "--" in rest:
            inner = rest[rest.index("--") + 1:]
            if inner:
                out.append(inner[0] if len(inner) == 1 else shlex.join(inner))
    return out


def _check_wrapped(check, command, depth, arg):
    """Run `check` on every command `run` would start, and on what those would start in turn."""
    inner = wrapped(command)
    if inner and depth >= MAX_RUN_DEPTH:
        return 2, (f"[SHELL_RUN_NESTED] IronPale project hook: `run` is nested more than {MAX_RUN_DEPTH} deep; this "
                   f"check cannot read it. Run the command directly.")
    for text in inner:
        rc, msg = check(text, arg, depth + 1)
        if rc:
            return rc, msg
    return 0, ""


def check_commands(command, cfg, env):
    """-> (2, message) or (0, '') — only for an agent bound by an envelope."""
    allowed = (env or {}).get("allowed_commands") or []
    if any(re.fullmatch(a, command or "") for a in allowed):
        return 0, ""
    for pattern, why in cfg.get("agent_commands_denied") or []:
        if re.search(pattern, command or ""):          # the whole text, so a command wrapped in `run` is hit too
            return 2, (f"[SHELL_DENIED] IronPale project hook: {why}. This command is the coordinator's or a human's, "
                       f"not an agent's: `{(command or '')[:160]}`. If the ticket needs it, return `blocked: needs <what>`.")
    if cfg.get("agent_output_via_run") and cfg.get("test_command_regex"):
        parts = split_commands(command)
        for part in parts:
            head, prefixed = runner(_words(part))
            if head and re.search(cfg["test_command_regex"], head) and not _via_run(part):
                use = _quoted(command.strip()) if (len(parts) > 1 or prefixed) else part
                return 2, (f"[SHELL_USE_RUN] IronPale project hook: in this project tests run through IronPale's "
                           f"`run`, which keeps the whole output in a log and shows you the failing lines and the end. "
                           f"Run: `{'python' if os.name == 'nt' else 'python3'} \"{HOOK}\" run -- {use}`")
    return 0, ""


HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook.py").replace("\\", "/")
# Programs that start another one named after them (`npx jest`, `npm run test`, `python -m pytest`, `go test`), and the
# words between (`run`, `exec`) that do not name it yet.
LAUNCHERS = {"npx", "npm", "pnpm", "yarn", "bun", "bunx", "uv", "poetry", "pipenv", "go", "cargo", "dotnet", "deno", "node"}
_SUBWORDS = {"run", "exec", "x", "dlx"}
_ENV = re.compile(r"^[A-Za-z_]\w*=")


def split_commands(command):
    """`command` cut into single commands at `&&`, `||`, `;`, `|` and line ends that are outside quotes."""
    parts, cur, quote, i, s = [], "", None, 0, command or ""
    while i < len(s):
        c = s[i]
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        elif s.startswith(("&&", "||"), i) or c in ";|\n":
            parts.append(cur)
            cur, i = "", i + (2 if s.startswith(("&&", "||"), i) else 1)
            continue
        cur += c
        i += 1
    parts.append(cur)
    return [p.strip() for p in parts if p.strip()]


def _words(part):
    try:
        return shlex.split(part.replace("\\", "/"), posix=True)
    except ValueError:
        return [w.strip("'\"") for w in part.replace("\\", "/").split()]


def runner(words):
    """Which program one command runs, in command position only, so `grep pytest`, `pip install pytest` and
    `cat tests/test_unittest.py` are not test runs. -> (`python -m pytest` / `npm run test` / `jest` ..., whether
    environment assignments came first)."""
    i = 0
    while i < len(words) and (_ENV.match(words[i]) or words[i] in ("&", ".")):
        i += 1
    prefixed = any(_ENV.match(w) for w in words[:i])
    if i >= len(words):
        return "", prefixed
    first = re.sub(r"\.(exe|cmd|bat)$", "", words[i].rsplit("/", 1)[-1].lower())
    head = [first]
    if first in LAUNCHERS or _PYTHON.match(first):
        rest = iter(words[i + 1:])
        for w in rest:
            head.append(w)
            if w == "-m":
                head.append(next(rest, ""))
                break
            if not w.startswith("-") and w.lower() not in _SUBWORDS:
                break
    return " ".join(head), prefixed


def _quoted(text):
    return f'"{text}"' if '"' not in text else f"'{text}'" if "'" not in text else text


def _via_run(part):
    """Is this one shell command an IronPale `run` call (the test command is its argument)?"""
    calls = ironpale_calls(part, strict=False)
    return bool(calls) and all(name == "run" for name, _words in calls)


# ------------------------------------------------------------------------------------------- words that are not files
# The secret check reads command text, and code in that text has words shaped like key files: `e.key` in JavaScript,
# `process\\.env` in a search pattern. Many wrong stops were such words. A word is let through
# only where it cannot be a file name; whatever is unclear stays a file.
_EXCLUDED = re.compile(r"""(?<!\S)(?:(?:\\?!|-not)\s+-i?name\s+|--exclude(?:=|\s+))"""
                       r"""(?:'[^'\s]*'|"[^"\s]*"|[^\s'";&|<>()`$]+)(?=[\s;&|)]|$)""")
_PROPERTY = re.compile(r"(?:^|[^\w.$-])(?:[A-Za-z_]\w*(?:\??\.[A-Za-z_]\w*|\[\w*\])*)?\??\.[A-Za-z]+$")
_ESCAPED_ENV = re.compile(r"\\\.env")
_CODE = re.compile(r"[(){}\[\];=<>!&|?:]")
_RUNS_COMMANDS = re.compile(r"\bos\.(?:system|exec|spawn|popen)|subprocess|child_process|popen|execsync|execfile|\bspawn", re.I)
_SEARCHERS = {"grep", "egrep", "fgrep", "rg", "ag", "findstr", "select-string", "sls"}
_SEARCH_VALUED = {"-a", "-b", "-c", "-m", "-g", "-t", "--include", "--exclude", "--exclude-dir", "--glob", "--type",
                  "--max-count", "--context", "-path", "-literalpath"}


def without_exclusions(command):
    """The command without the names it tells a program to leave out (`find ! -name X`, `--exclude X`)."""
    return _EXCLUDED.sub(" ", command or "")


def _pattern_words(words):
    """The words of one command that are a search program's pattern, so not files -> set of ids."""
    texts = [w.text for w in words]
    if len(texts) > 1 and _program(texts[0]) == "git" and texts[1] == "grep":
        words, texts = words[1:], texts[1:]
    if not texts or _program(texts[0]) not in _SEARCHERS:
        return set()
    windows, found, first, i = _program(texts[0]) == "findstr", set(), None, 1
    while i < len(words):
        t = texts[i].lower()
        if t in ("-e", "--regexp", "-pattern"):
            if i + 1 < len(words):
                found.add(id(words[i + 1]))
            i += 2
        elif t.startswith("--file") or re.fullmatch(r"-[a-z]*f", texts[i]):
            return set()                                    # the patterns come from a file: every word may be one
        elif t in _SEARCH_VALUED and not (t in ("-a", "-b", "-c", "-t") and not (
                i + 1 < len(words) and (texts[i + 1].isdigit() or t == "-t"))):
            i += 2
        elif t.startswith("-") or (windows and t.startswith("/")):
            i += 1
        else:
            first = first or words[i]
            i += 1
    return found or ({id(first)} if first else set())


def not_a_file(command, token, globs, split, ps=False):
    """Is `token`, which looks like a secret path, certainly not a file name in this command? Two cases only:
      a property (`e.key`, `cfg.pem`) that matches nothing but `*.ext` globs and stands inside code (a quoted program,
      a here-doc) or in a search pattern;
      an escaped `\\.env` in a search pattern.
    Every place the token stands is looked at; one place where it could be a file, a command run by another shell, or
    text that cannot be read, and the answer is no."""
    slim = lambda t: re.sub(r"\\+", r"\\", t)  # noqa: E731
    token = slim(token)
    escaped = bool(_ESCAPED_ENV.search(token))
    if not escaped:
        if re.search(r"[/\\~$]", token) or not _PROPERTY.search(token):
            return False
        hits = [g for g in globs if fnmatch.fnmatchcase(token.lower(), g.lower())]
        if not hits or not all(re.fullmatch(r"\*\.\w+", g) for g in hits):
            return False
    if _RUNS_COMMANDS.search(command):
        return False
    text = _Text(command, "ps" if ps else "sh")
    if text.deep or text.unclosed:
        return False
    quoted_alone = re.compile("['\"`]" + re.escape(token) + "['\"`]")
    seen = False
    for cmd in text.cmds:
        if any(_program(w.text) in _SHELLISH - {".", "source", "script"} or _program(w.text) == "ssh" for w in cmd.words):
            return False
        patterns = _pattern_words(cmd.words)
        for w in cmd.words + cmd.files + cmd.data:
            body = slim(w.text)
            if token not in [slim(t) for t in split(body)]:
                continue
            seen = True
            if id(w) in patterns:
                continue
            if escaped or quoted_alone.search(body) or not (w.quoted or w in cmd.data):
                return False
            lines = [x for x in body.splitlines() if token in split(x)]
            if not lines or not all(re.search(r"[\s(]", x.strip()) and _CODE.search(x) for x in lines):
                return False
    return seen
