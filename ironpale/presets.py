# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Presets: how IronPale is tuned for a kind of work. `init` writes only the overrides into `ironpale.json`.

A project picks a PURPOSE (how much is at stake and whether there are tests) and a STACK (how tests look). Everything
can be changed afterwards by editing `ironpale.json`; presets are starting points, not modes the code branches on.
"""
import os

ALL_GUARDS = ["path-guard", "spin-post", "spin-lock", "return-check", "turn-limit", "resume-gate", "ledger"]

PURPOSES = {
    # Normal product code with tests.
    "code": {},
    # Payments, crypto, production systems: less work in flight, fewer retries, more paths reserved for humans.
    "money": {
        "max_open_handoffs": 1,
        "max_unshipped": 1,
        "hypotheses_per_worktree": 1,
        "human_only_paths_extra": ["deploy/*", "*/deploy/*", ".github/workflows/*", "*mainnet*", "*production*", "*/migrations/*",
                             "migrations/*"],
        # Narrow on purpose: a broad word pattern would also hide ordinary code that agents must read.
        "secret_paths_extra": [".env.mainnet", ".env.staging", ".env.*.local", "*.keystore", "*mnemonic*", "*seed-phrase*",
                               "*seed_phrase*", "wallet.dat", "*private-key*", "*private_key*"],
    },
    # Throwaway exploration: keep the cheap guards, drop the ceremony.
    "prototype": {
        "guards": ["path-guard", "turn-limit", "resume-gate", "ledger"],
        "max_open_handoffs": 3,
        "max_unshipped": 5,
        "verified_requires_trial": False,
        "verified_requires_review": False,
    },
    # Writing, design, video, research: no test suite, so no spin breaker; files and requests still matter.
    "content": {
        "guards": ["path-guard", "return-check", "turn-limit", "resume-gate", "ledger"],
        "test_globs": [],
        "verified_requires_trial": False,
        "memory_sources": ["*.md", "docs/*.md", "notes/*.md"],
    },
}

# Guards a purpose cannot do without. A repository's `guards` list cannot switch them off: they are put back, and
# `validate` says so. Money work without the return check or the spin breaker is the failure the preset exists to stop.
FLOORS = {
    "money": list(ALL_GUARDS),
}

STACKS = {
    "python": {"test_globs": ["test_*.py", "*_test.py", "tests/*", "*/tests/*", "conftest.py"],
               "test_command_regex": r"unittest|pytest|tox|nox|hook\.py['\"]? trial"},
    "node": {"test_globs": ["*.test.*", "*.spec.*", "*/__tests__/*", "__tests__/*", "tests/*", "*/tests/*", "e2e/*"],
             "test_command_regex": r"jest|vitest|mocha|playwright|(npm|pnpm|yarn|bun) (run )?test|hook\.py['\"]? trial"},
    "go": {"test_globs": ["*_test.go"], "test_command_regex": r"go test|hook\.py['\"]? trial"},
    "rust": {"test_globs": ["tests/*", "*/tests/*"], "test_command_regex": r"cargo (test|nextest)|hook\.py['\"]? trial"},
    "generic": {},
}
MARKERS = [("python", ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg")), ("node", ("package.json",)),
           ("go", ("go.mod",)), ("rust", ("Cargo.toml",))]


def detect_stack(repo):
    for stack, files in MARKERS:
        if any(os.path.exists(os.path.join(repo, f)) for f in files):
            return stack
    return "generic"


def build(purpose="code", stack="generic", defaults=None):
    """-> the overrides to write into ironpale.json for this purpose and stack."""
    cfg = {"purpose": purpose, "stack": stack}
    cfg.update(STACKS[stack])
    overrides = dict(PURPOSES[purpose])
    extras = {k[:-len("_extra")]: overrides.pop(k) for k in list(overrides) if k.endswith("_extra")}
    cfg.update(overrides)                      # purpose wins over stack (content has no tests whatever the stack)
    for key, extra in extras.items():          # "_extra" lists are added to the defaults, not put in their place
        cfg[key] = list((defaults or {}).get(key, [])) + extra
    return cfg
