"""Locked gate/eval files: hashed at handoff (gitignored ones too), a return that changes or deletes one is rejected."""
import json
import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ironpale import common as C  # noqa: E402
from ironpale import handoff, return_check  # noqa: E402
from tests.test_ironpale import RepoCase, make_repo, quiet, sh, write  # noqa: E402

REPORT = "Decisions\nFiles\nNote for next turn"


def make_link(link, target):
    """A directory link (symlink, else a Windows junction) at `link`; False when this platform will not make one."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        return subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True).returncode == 0


class Locked(RepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo, ".gitignore", "evals/\n")
        write(self.repo, "tests/oracle.py", "assert True\n")
        write(self.repo, "tests/other.py", "x = 1\n")
        write(self.repo, "evals/judge.py", "score = 1\n")           # gitignored: git never shows it
        write(self.repo, C.CONFIG, json.dumps({"locked_paths": ["tests/oracle.py", "evals/*"]}))
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "gate", cwd=self.repo)

    def env(self):
        return C.envelope(self.repo)

    def back(self):
        return return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": REPORT})

    def locked_errors(self):
        rc, msgs = self.back()
        return rc, [m for m in msgs if "[RETURN_LOCKED]" in m]

    def test_setting_default_and_validation(self):
        self.assertEqual(C.DEFAULTS["locked_paths"], [])

        def codes(cfg):
            write(self.repo, C.CONFIG, json.dumps(cfg))
            return [p["code"] for p in C.config_problems(self.repo)]
        self.assertEqual(codes({"locked_paths": ["tests/*", "evals/x.py"]}), [])
        self.assertEqual(codes({"locked_paths": "tests/*"}), ["CONFIG-E-TYPE"])

    def test_handoff_records_hashes_including_gitignored(self):
        self.hand(("a.py", "tests"))
        locked = self.env()["locked"]
        self.assertEqual(sorted(locked), ["evals/judge.py", "ironpale.json", "tests/oracle.py"])   # ironpale.json: default human_only; other.py no match
        self.assertEqual(locked["tests/oracle.py"], C.blob_ids(self.repo, ["tests/oracle.py"])["tests/oracle.py"])
        self.assertNotIn("locked_capped", self.env())
        self.assertEqual(self.env()["locked_globs"][:2], ["tests/oracle.py", "evals/*"])    # the globs in force

    def test_human_only_paths_are_locked_too(self):
        write(self.repo, C.CONFIG, json.dumps({"human_only_paths": ["tests/other.py"]}))
        self.hand(("a.py",))
        self.assertEqual(list(self.env()["locked"]), ["tests/other.py"])

    def test_nothing_locked_no_key(self):
        write(self.repo, C.CONFIG, json.dumps({"human_only_paths": []}))
        self.hand(("a.py",))
        self.assertNotIn("locked", C.envelope(self.repo))

    def test_return_passes_when_untouched(self):
        self.hand(("a.py", "tests"))
        self.assertEqual(self.locked_errors(), (self.back()[0], []))

    def test_changed_locked_file_inside_touches_is_rejected(self):
        self.hand(("a.py", "tests"))
        write(self.repo, "tests/oracle.py", "pass\n")
        rc, errs = self.locked_errors()
        self.assertEqual(rc, 2)
        self.assertEqual(len(errs), 1)
        self.assertIn("tests/oracle.py", errs[0])
        self.assertIn("blocked: needs", errs[0])

    def test_deleted_locked_file_is_rejected(self):
        self.hand(("a.py", "tests"))
        os.remove(os.path.join(self.repo, "tests", "oracle.py"))
        self.assertIn("tests/oracle.py", self.locked_errors()[1][0])

    def test_changed_gitignored_locked_file_is_rejected(self):
        self.hand(("a.py",))
        write(self.repo, "evals/judge.py", "score = 100\n")
        rc, errs = self.locked_errors()
        self.assertEqual(rc, 2)
        self.assertIn("evals/judge.py", errs[0])

    def test_envelope_without_locked_is_not_checked(self):
        self.hand(("a.py", "tests"))
        env = self.env()
        del env["locked"]
        path = os.path.join(self.repo, C.ENVELOPE)
        json.dump(env, open(path, "w", encoding="utf-8"))
        write(self.repo, "tests/oracle.py", "pass\n")
        self.assertEqual(self.locked_errors()[1], [])

    def test_cap(self):
        for i in range(12):
            write(self.repo, f"evals/f{i}.txt", str(i))
        files, capped = C.locked_files(self.repo, {"locked_paths": ["evals/*"], "human_only_paths": []}, cap=5)
        self.assertEqual((len(files), capped), (5, True))
        files, capped = C.locked_files(self.repo, {"locked_paths": ["evals/*"], "human_only_paths": []})
        self.assertEqual((len(files), capped), (13, False))

    def test_handoff_notes_a_capped_set(self):
        for i in range(3):
            write(self.repo, f"evals/f{i}.txt", str(i))
        saved, C.LOCKED_CAP = C.LOCKED_CAP, 2
        self.addCleanup(setattr, C, "LOCKED_CAP", saved)
        lines = []
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=lines.append)
        self.assertTrue(self.env()["locked_capped"])
        self.assertEqual(len(self.env()["locked"]), 2)
        self.assertTrue(any("HANDOFF_NOTE" in m and "locked" in m for m in lines))

    # ------------------------------------------------ review findings
    def test_dirty_tracked_locked_file_refuses_handoff_and_force_logs_it(self):
        write(self.repo, "tests/oracle.py", "assert False\n")          # tracked, differs from base
        out = []
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=out.append), 3)
        self.assertTrue(any("HANDOFF_LOCKED_DIRTY" in m and "tests/oracle.py" in m for m in out))
        self.assertIsNone(C.envelope(self.repo))
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet, force="why"), 0)
        self.assertEqual(self.env()["locked"]["tests/oracle.py"], C.blob_ids(self.repo, ["tests/oracle.py"])["tests/oracle.py"])
        last =[e for e in C.events(self.repo) if e.get("event") == "handoff"][-1]
        self.assertEqual(last.get("locked_dirty"), ["tests/oracle.py"])

    def test_tracked_locked_hash_is_the_base_bytes_so_rehandoff_cannot_launder_tamper(self):
        self.hand(("a.py", "tests"))
        good = self.env()["locked"]["tests/oracle.py"]
        write(self.repo, "tests/oracle.py", "pass\n")
        self.assertEqual(self.locked_errors()[0], 2)
        self.assertEqual(self.hand(("a.py", "tests")), 3)                # dirty against base: refused
        self.assertEqual(self.env()["locked"]["tests/oracle.py"], good)

    def rehand(self):
        out = []
        rc = handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=out.append)
        return rc, out

    def test_rehandoff_of_a_tampered_ignored_locked_file_is_refused(self):
        self.hand(("a.py",))
        good = self.env()["locked"]["evals/judge.py"]
        write(self.repo, "evals/judge.py", "score = 100\n")             # tamper, then the coordinator hands off again
        rc, out = self.rehand()
        self.assertEqual(rc, 3)
        self.assertTrue(any("HANDOFF_LOCKED_DIRTY" in m and "evals/judge.py" in m for m in out))
        self.assertEqual(self.env()["locked"]["evals/judge.py"], good)      # the envelope was not rewritten

    def test_rehandoff_after_a_deleted_or_added_ignored_file_is_refused(self):
        self.hand(("a.py",))
        os.remove(os.path.join(self.repo, "evals", "judge.py"))
        self.assertTrue(any("HANDOFF_LOCKED_DIRTY" in m for m in self.rehand()[1]))
        write(self.repo, "evals/judge.py", "score = 1\n")                   # restored: fine again
        self.assertEqual(self.rehand()[0], 0)
        write(self.repo, "evals/conftest.py", "import os\n")                # added
        rc, out = self.rehand()
        self.assertEqual(rc, 3)
        self.assertTrue(any("HANDOFF_LOCKED_DIRTY" in m and "evals/conftest.py" in m for m in out))

    def test_forced_rehandoff_hashes_the_current_files_and_logs_them(self):
        self.hand(("a.py",))
        write(self.repo, "evals/judge.py", "score = 100\n")
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet, force="human edited it"), 0)
        self.assertEqual(self.env()["locked"]["evals/judge.py"], C.blob_ids(self.repo, ["evals/judge.py"])["evals/judge.py"])
        last = [e for e in C.events(self.repo) if e.get("event") == "handoff"][-1]
        self.assertEqual(last.get("locked_dirty"), ["evals/judge.py"])

    def test_rehandoff_compares_with_the_sealed_log_not_the_envelope(self):
        self.hand(("a.py",))
        env = self.env()
        env["locked"]["evals/judge.py"] = "0" * 40                          # an agent rewrites the baseline ...
        json.dump(env, open(os.path.join(self.repo, C.ENVELOPE), "w", encoding="utf-8"))
        write(self.repo, "evals/judge.py", "score = 100\n")                 # ... and tampers the file
        rc, out = self.rehand()
        self.assertEqual(rc, 3)                                             # the log still has the real baseline
        self.assertTrue(any("HANDOFF_LOCKED_DIRTY" in m and "evals/judge.py" in m for m in out))
        os.remove(os.path.join(self.repo, C.ENVELOPE))
        self.assertEqual(self.rehand()[0], 3)                               # deleting the envelope changes nothing
        write(self.repo, "evals/judge.py", "score = 1\n")
        self.assertEqual(self.rehand()[0], 0)                               # restored: the baseline matches again

    def test_an_old_handoff_without_the_map_in_the_log_falls_back_to_an_untrusted_envelope(self):
        self.hand(("a.py",))
        path = os.path.join(C.state_dir(self.repo), "events.jsonl")
        os.remove(path)                                                     # an older log: handoff without the map
        C.log_event(self.repo, event="handoff", ticket="T-1", attempt=1, worktree=os.path.abspath(self.repo),
                    base=self.env()["base"], touches=["a.py"], envelope_sha256="0" * 64)
        rc, out = self.rehand()
        self.assertEqual(rc, 3)
        self.assertTrue(any("HANDOFF_LOCKED_UNKNOWN" in m for m in out))

    def test_a_tampered_ignored_file_after_a_recorded_return_is_refused_at_the_next_handoff(self):
        self.hand(("a.py",))
        write(self.repo, "evals/judge.py", "score = 100\n")                 # tamper; the return is rejected ...
        self.assertEqual(self.locked_errors()[0], 2)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "blocked", out=quiet), 0)   # ... envelope deleted
        out = []
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], out=out.append), 3)
        self.assertTrue(any("HANDOFF_LOCKED_DIRTY" in m and "evals/judge.py" in m for m in out))
        write(self.repo, "evals/conftest.py", "import os\n")                # an added file is refused the same way
        write(self.repo, "evals/judge.py", "score = 1\n")
        out = []
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], out=out.append), 3)
        self.assertTrue(any("evals/conftest.py" in m for m in out))

    def test_a_link_already_there_at_handoff_is_not_added(self):
        outside = os.path.join(os.path.dirname(self.repo), os.path.basename(self.repo) + "_had")
        os.makedirs(outside)
        self.addCleanup(shutil.rmtree, outside, True)
        link = os.path.join(self.repo, "evals", "shared")
        if not make_link(link, outside):
            self.skipTest("cannot create a link on this platform")
        self.addCleanup(lambda: (os.remove if os.path.islink(link) and os.name != "nt" else os.rmdir)(link))
        self.hand(("a.py",))
        self.assertEqual(self.env()["locked_links"], ["evals/shared"])
        self.assertEqual(self.locked_errors()[1], [])                       # untouched: no false "added"
        self.assertEqual(self.rehand()[0], 0)

    def test_a_clean_rehandoff_and_a_handoff_after_the_return_was_recorded_pass(self):
        self.hand(("a.py",))
        self.assertEqual(self.rehand()[0], 0)
        self.assertEqual(handoff.record_return(self.repo, "T-1", "finding", out=quiet), 0)    # envelope removed legitimately
        self.assertEqual(handoff.handoff(self.repo, "T-2", self.repo, ["a.py"], out=quiet), 0)

    def test_a_stale_looking_changed_envelope_does_not_skip_the_checks(self):
        self.hand(("a.py",))
        self.assertEqual(self.rehand()[0], 0)                               # attempt 2
        env = self.env()
        env["attempt"] = 1                                                  # an agent makes its envelope look superseded
        json.dump(env, open(os.path.join(self.repo, C.ENVELOPE), "w", encoding="utf-8"))
        write(self.repo, "evals/judge.py", "score = 100\n")
        rc, msgs = self.back()
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_ENVELOPE_CHANGED" in m for m in msgs))
        self.assertTrue(any("[RETURN_LOCKED]" in m for m in msgs))

    def test_the_globs_recorded_at_handoff_are_the_ones_used_at_return(self):
        self.hand(("a.py",))
        write(self.repo, C.CONFIG, json.dumps({"locked_paths": [], "human_only_paths": []}))     # config loosened later
        write(self.repo, "evals/conftest.py", "import os\n")
        rc, errs = self.locked_errors()
        self.assertEqual(rc, 2)
        self.assertIn("evals/conftest.py", errs[0])

    def test_a_link_under_a_locked_glob_is_reported_as_added(self):
        self.hand(("a.py",))
        outside = os.path.join(os.path.dirname(self.repo), os.path.basename(self.repo) + "_lnk")
        os.makedirs(outside)
        self.addCleanup(shutil.rmtree, outside, True)
        link = os.path.join(self.repo, "evals", "shim")
        if not make_link(link, outside):
            self.skipTest("cannot create a link on this platform; the other tests cover the walk")
        self.addCleanup(lambda: (os.remove if os.path.islink(link) and os.name != "nt" else os.rmdir)(link))
        rc, errs = self.locked_errors()
        self.assertEqual(rc, 2)
        self.assertIn("evals/shim", errs[0])
        self.assertIn("added", errs[0])

    def test_new_file_matching_a_locked_glob_is_rejected_as_added(self):
        self.hand(("a.py",))
        write(self.repo, "evals/conftest.py", "import os\n")
        rc, errs = self.locked_errors()
        self.assertEqual(rc, 2)
        self.assertIn("added", errs[0])
        self.assertIn("evals/conftest.py", errs[0])

    def test_nothing_matched_at_handoff_still_catches_a_file_added_later(self):
        write(self.repo, C.CONFIG, json.dumps({"locked_paths": ["conftest.py"], "human_only_paths": []}))
        sh("git", "commit", "-qam", "cfg", cwd=self.repo)
        self.hand(("a.py",))
        self.assertEqual(self.env()["locked"], {})                       # nothing matched, but the check is on
        write(self.repo, "conftest.py", "import os\n")
        rc, errs = self.locked_errors()
        self.assertEqual(rc, 2)
        self.assertIn("added", errs[0])
        self.assertIn("conftest.py", errs[0])

    def test_added_check_is_skipped_when_capped_and_says_so(self):
        self.hand(("a.py",))
        env = self.env()
        env["locked_capped"] = True
        json.dump(env, open(os.path.join(self.repo, C.ENVELOPE), "w", encoding="utf-8"))
        write(self.repo, "evals/conftest.py", "import os\n")
        rc, msgs = self.back()
        self.assertEqual([m for m in msgs if "[RETURN_LOCKED]" in m], [])
        self.assertTrue(any("RETURN_LOCKED_NOTE" in m for m in msgs))

    def test_walk_skips_the_state_dir_the_worktrees_dir_and_links(self):
        cfg = {"locked_paths": ["*.cfg"], "human_only_paths": []}
        write(self.repo, ".ironpale/state/x.cfg", "1")
        write(self.repo, ".claude/worktrees/other/y.cfg", "1")
        write(self.repo, "keep/z.cfg", "1")
        outside = os.path.join(os.path.dirname(self.repo), os.path.basename(self.repo) + "_out")
        os.makedirs(outside)
        self.addCleanup(shutil.rmtree, outside, True)
        open(os.path.join(outside, "far.cfg"), "w").write("1")
        link = os.path.join(self.repo, "linked")
        link = link if make_link(link, outside) else None
        files, _ = C.locked_files(self.repo, cfg)
        self.assertEqual(sorted(files), ["keep/z.cfg"])
        if link is None:
            self.skipTest("cannot create a link here; state/worktrees skips were checked")
        os.rmdir(link) if os.path.isdir(link) and not os.path.islink(link) else None

    def test_deleted_envelope_of_an_open_ticket_is_rejected(self):
        self.hand(("a.py",))
        os.remove(os.path.join(self.repo, C.ENVELOPE))
        rc, msgs = self.back()
        self.assertEqual(rc, 2)
        self.assertTrue(any("RETURN_NO_ENVELOPE" in m for m in msgs))

    def test_a_file_already_named_human_only_is_not_named_again(self):
        self.hand(("a.py", "tests"))
        cfg = json.load(open(os.path.join(self.repo, C.CONFIG), encoding="utf-8"))
        cfg["x-note"] = "edited"
        write(self.repo, C.CONFIG, json.dumps(cfg))              # human-only by default, and locked
        write(self.repo, "tests/oracle.py", "pass\n")
        rc, msgs = self.back()
        self.assertTrue(any("RETURN_HUMAN_ONLY" in m for m in msgs))
        locked = [m for m in msgs if "[RETURN_LOCKED]" in m]
        self.assertEqual(len(locked), 1)
        self.assertIn("tests/oracle.py", locked[0])
        self.assertNotIn(C.CONFIG, locked[0])


class LineEndings(unittest.TestCase):
    """core.autocrlf=true: the repository stores LF, the working files hold CRLF. Hashes must be git blob ids."""

    def setUp(self):
        self.repo = make_repo()
        self.addCleanup(shutil.rmtree, self.repo, True)
        sh("git", "config", "core.autocrlf", "true", cwd=self.repo)         # the helper forces false
        write(self.repo, C.CONFIG, json.dumps({"locked_paths": ["tests/*", "evals/*"], "human_only_paths": []}))
        write(self.repo, ".gitignore", "evals/\n")
        for name in ("tests/oracle.py", "evals/judge.py"):
            os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
            with open(os.path.join(self.repo, name), "wb") as f:           # several lines, CRLF in the working tree
                f.write(b"line one\r\nline two\r\nline three\r\n")
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "gate", cwd=self.repo)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.repo).stdout.strip(), "")

    def test_a_clean_checkout_is_not_dirty_and_returns_clean(self):
        out = []
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=out.append), 0, out)
        self.assertEqual(sorted(C.envelope(self.repo)["locked"]), ["evals/judge.py", "tests/oracle.py"])
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": REPORT})
        self.assertEqual([m for m in msgs if "[RETURN_LOCKED]" in m], [])
        with open(os.path.join(self.repo, "tests", "oracle.py"), "wb") as f:
            f.write(b"line one\r\nline TWO\r\nline three\r\n")
        rc, msgs = return_check.check({"cwd": self.repo, "agent_id": "t", "last_assistant_message": REPORT})
        self.assertTrue(any("[RETURN_LOCKED]" in m and "tests/oracle.py" in m for m in msgs))


if __name__ == "__main__":
    unittest.main()
