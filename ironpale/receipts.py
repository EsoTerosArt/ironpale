# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Receipt linter. Resolves the file and line references in a claim against the repo, before any model judges it.

A judge model only reads text, so it cannot see that a cited file or line does not exist. This check costs no tokens.
Only paths with a directory part count as references: a bare file name cannot be resolved and would be noise.
Symbols and package names are not checked yet.
"""
import json
import os
import re

from . import common as C

# The file name may hold several dots (release.12345.json, app.config.ts, Cart.rounding.test.js): take them all,
# however long each part is, or the name is cut short and a real file is reported missing (for example
# `Cart.rounding...` was read as `Cart.roundin`).
REFERENCE = re.compile(r"(?<![\w/\\.-])((?:[A-Za-z]:[\\/])?(?:[\w.-]+[\\/])+[\w-]+(?:\.[\w-]*[A-Za-z0-9])+)(?::(\d+))?")


# A line of a log `run` kept: `run:<log>:<line>`, the form `search` prints. The name is taken with any folder part or
# `..` in it, so such a citation is refused rather than read as a path.
RUN_CITE = re.compile(r"(?<![\w/\\.-])run:([\w.\\/-]+):(\d{1,9})")


# `sed/str.replace` in a report is two names with a slash between them, not a file.
_CODE_NAMES = {"str", "bytes", "list", "dict", "os", "re", "sys", "json", "math", "np", "pd", "array", "object", "string",
               "promise", "console", "window", "document", "process"}
_FILE_ENDINGS = {"py", "js", "ts", "jsx", "tsx", "mjs", "cjs", "json", "jsonl", "md", "txt", "css", "html", "yml", "yaml",
                 "toml", "go", "rs", "java", "sol", "sh", "ps1", "sql", "c", "h", "cpp", "cs", "rb", "php", "vue", "svg",
                 "csv", "lock", "log", "swift", "kt"}


def _code_name(path, line, roots):
    """Is `path` a mention of code (`sed/str.replace`)? Only a relative one with no line number, whose folder exists
    nowhere here and whose last part is a well-known code name with something that is no file ending."""
    folder, _, last = path.replace("\\", "/").rpartition("/")
    stem, _, member = last.partition(".")
    return (not line and not os.path.isabs(path) and stem.lower() in _CODE_NAMES and member.isidentifier()
            and member.lower() not in _FILE_ENDINGS
            and not any(os.path.isdir(os.path.join(r, folder.split("/")[0])) for r in roots))


def _lint_runs(text, root, hay):
    """-> (number of run citations, [unresolved], text with them blanked out for the path check). Each is resolved
    against the state dir's runs folder and the sealed run event that recorded the log (see `search.check_log`)."""
    found = RUN_CITE.findall(text or "")
    if not found:
        return 0, [], text
    from . import search
    sealed, folder, checked, bad = None, None, {}, []
    for name, line in found:
        cited = f"run:{name}:{line}"
        if not search.valid_name(name):
            bad.append(cited + " (not a run log name)")
            continue
        if name not in checked:
            if sealed is None:
                sealed, folder = search.sealed_runs(root), search.runs_folder(root)
            checked[name] = search.check_log(root, name, sealed, folder)
        problem, lines = checked[name]
        if problem:
            bad.append(f"{cited} ({problem})")
        elif hay is not None and not _appears(_norm(f"run:{name}"), hay):
            bad.append(cited + " (cited but never opened)")
        elif not 1 <= int(line) <= len(lines):
            bad.append(f"{cited} (log has {len(lines)} lines)")
    return len(found), bad, RUN_CITE.sub(lambda m: " " * len(m.group(0)), text)


def domain_bases(cfg, domain, roots):
    """Folders a domain's agent works from: each folder of its path patterns and the folders above it, under each root.
    An agent cites a file the way its own repository names it (`public/index.html`), which a project that owns
    `shop/web/*` through `linked_roots` would otherwise call missing."""
    d = (cfg.get("domains") or {}).get(domain) if domain else None
    patterns = (d.get("paths") or []) if isinstance(d, dict) else []
    out = []
    for pattern in patterns:
        keep = []
        for part in re.split(r"[\\/]", pattern):
            if not part or re.search(r"[*?\[]", part):
                break
            keep.append(part)
        for i in range(len(keep), 0, -1):
            for r in roots:
                base = os.path.join(r, *keep[:i])
                if base not in out and os.path.isdir(base):
                    out.append(base)
    return out


SEEN_CAP = 20_000_000         # characters of transcript text kept; past it the transcript counts as unreadable
PIECE_CAP = 1_000_000         # one tool input or result (a whole file read back) is cut here


def seen_text(data):
    """Everything the agent's own tool calls named or got back, from its transcript: the string values of every
    `tool_use` input (recursively) and the text of every `tool_result`. None when no transcript can be read, or it is
    larger than SEEN_CAP (then nothing can be claimed about what was not opened). The SubagentHandback input is the
    report itself, and the prompt is someone else's text: neither shows that a file was opened."""
    for key in ("agent_transcript_path", "transcript_path"):
        path = data.get(key)
        if not path or not os.path.isfile(path):
            continue
        parts, size = [], 0

        def add(value):
            nonlocal size
            if isinstance(value, str):
                parts.append(value[:PIECE_CAP])
                size += min(len(value), PIECE_CAP)
            elif isinstance(value, dict):
                for v in value.values():
                    add(v)
            elif isinstance(value, list):
                for v in value:
                    add(v)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        m = json.loads(line).get("message") or {}
                    except (ValueError, AttributeError):
                        continue
                    content = m.get("content") if isinstance(m, dict) else None
                    for p in content if isinstance(content, list) else []:
                        if not isinstance(p, dict):
                            continue
                        if p.get("type") == "tool_use" and p.get("name") != "SubagentHandback":
                            add(p.get("input"))
                        elif p.get("type") == "tool_result":
                            c = p.get("content")
                            add([b.get("text") for b in c if isinstance(b, dict)] if isinstance(c, list) else c)
                    if size > SEEN_CAP:
                        return None
        except OSError:
            continue
        return "\n".join(parts)
    return None


def _norm(s):
    s = re.sub(r"/{2,}", "/", s.replace("\\", "/"))     # a Python repr doubles backslashes
    return s.lower() if os.name == "nt" else s


def _appears(needle, hay):
    """`needle` in `hay` as a whole path: not the tail of a longer name (`xsrc/a.py`) nor the head of one (`a.pyc`)."""
    start = hay.find(needle)
    while start != -1:
        end = start + len(needle)
        if (start == 0 or not re.match(r"[\w.-]", hay[start - 1])) and (end == len(hay) or not re.match(r"\w", hay[end])):
            return True
        start = hay.find(needle, start + 1)
    return False


def _seen(path, full, roots, hay):
    """Was the cited `path` (resolved to `full`) named in the agent's own tool calls? As written, relative to a root,
    or as its folder and file name."""
    names = {_norm(path)}
    for p in (path, full):
        for r in roots if os.path.isabs(p) else ():
            rel = C.below(p, r)
            if rel is not None:
                names.add(_norm(rel))
    parts = [x for x in _norm(path).split("/") if x]
    if len(parts) >= 2:
        names.add("/".join(parts[-2:]))
    for n in list(names):           # run as a module: `python -m unittest tests.test_pay`
        if n.endswith(".py") and "/" in n:
            names.add(n[:-3].replace("/", "."))
    return any(_appears(n, hay) for n in names if n)


def lint_seen(text, root, domain=None, seen=None):
    """-> (number of references, [unresolved], [mentions]). Reads the file system, changes nothing. With `domain`, a
    path is also looked up from the folders that domain owns (see `domain_bases`).
    With `seen` (the text of `seen_text`): an existing file that never appears there was cited but never opened, and
    is unresolved; a missing path that does appear there (the agent wrote it, ran it, or a tool printed it) is a
    mention, not an invented citation. Without it, only existence is checked.
    A run citation `run:<log>:<line>` is checked against the log `run` kept and its sealed run event (`_lint_runs`);
    with `seen`, it must appear there as `run:<log>` (in `search` output, say)."""
    mentions = []
    from . import common
    cfg = common.config(root)
    roots = [root, *cfg["linked_roots"]]
    roots = roots + [b for b in domain_bases(cfg, domain, roots) if b not in roots]
    hay = _norm(seen) if seen is not None else None
    total, bad, text = _lint_runs(text, root, hay)
    for path, line in REFERENCE.findall(text or ""):
        if re.fullmatch(r"(?:\d+[\\/])+\d+\.\d+", path) or "://" in path:
            continue
        first = re.split(r"[\\/]", path)[0]
        if "." in first.strip(".") and not first.startswith(".") and not os.path.isabs(path) \
                and not any(os.path.isdir(os.path.join(r, first)) for r in roots):
            continue          # a host name such as example.com/img/a.png, not a file in this project
        if _code_name(path, line, roots):
            continue
        if first == "..." and not line and hay is not None and _appears(_norm(path).rsplit("/", 1)[-1], hay):
            total += 1        # a path shortened with `...`, whose file the agent did handle: a mention
            if path not in mentions:
                mentions.append(path)
            continue
        total += 1
        cited = path + (f":{line}" if line else "")
        full = path if os.path.isabs(path) else next(
            (os.path.join(r, path) for r in roots if os.path.isfile(os.path.join(r, path))), os.path.join(root, path))
        if not os.path.isfile(full):
            # A missing path the agent made or ran is a mention; but a line of a file that does not exist is a claim.
            if hay is not None and not line and _seen(path, full, roots, hay):
                if cited not in mentions:
                    mentions.append(cited)
            else:
                bad.append(cited + " (no such file)")
            continue
        if hay is not None and not _seen(path, full, roots, hay):
            bad.append(cited + " (cited but never opened)")
            continue
        if line:
            with open(full, encoding="utf-8", errors="replace") as f:
                n = sum(1 for _ in f)
            if not 1 <= int(line) <= n:
                bad.append(f"{path}:{line} (file has {n} lines)")
    return total, bad, mentions


def lint(text, root, domain=None, seen=None):
    """-> (number of references, [unresolved]). See `lint_seen`; mentions are not returned here."""
    total, bad, _mentions = lint_seen(text, root, domain=domain, seen=seen)
    return total, bad


def summary(total, bad):
    return f"Receipts: {total} reference(s), {len(bad)} unresolved" + (f": {bad}" if bad else "")
