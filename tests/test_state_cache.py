"""The per-process cache behind is_git, git_dir and state_dir: one git start per root, never a stale answer."""
import contextlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from ironpale import common as C  # noqa: E402
from tests.test_ironpale import make_repo, sh  # noqa: E402


def rmtree(path):
    """git leaves its object files read-only, which Windows will not delete as they are."""
    for folder, _, names in os.walk(path):
        for n in names:
            os.chmod(os.path.join(folder, n), stat.S_IWRITE)
    shutil.rmtree(path)


def same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


@contextlib.contextmanager
def git_starts():
    """Counts the git processes IronPale starts inside the block."""
    calls, real = [], subprocess.run

    def run(args, *a, **k):
        if args and os.path.basename(str(args[0])).lower() in ("git", "git.exe"):
            calls.append(list(args))
        return real(args, *a, **k)
    with mock.patch.object(C.subprocess, "run", run):
        yield calls


class StateCache(unittest.TestCase):
    def tmp(self, prefix="ip_cache_"):
        d = tempfile.mkdtemp(prefix=prefix)
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def repo(self):
        d = make_repo()
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def test_one_git_start_per_root(self):
        repo = self.repo()
        with git_starts() as calls:
            first = C.state_dir(repo)
            for _ in range(5):
                self.assertEqual(C.state_dir(repo), first)
                self.assertTrue(C.is_git(repo))
                self.assertTrue(same(C.git_dir(repo), os.path.join(repo, ".git")))
                self.assertTrue(same(C.git_dir(repo, common=True), os.path.join(repo, ".git")))
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(same(first, os.path.join(repo, ".git", "ironpale")))

    def test_plain_folder_keeps_its_own_state_and_is_asked_once(self):
        root = self.tmp()
        with git_starts() as calls:
            for _ in range(5):
                self.assertFalse(C.is_git(root))
                self.assertEqual(C.state_dir(root), os.path.join(root, ".ironpale", "state"))
                self.assertEqual(C.git_dir(root), os.path.join(root, ".ironpale", "state"))
        self.assertTrue(os.path.isdir(os.path.join(root, ".ironpale", "state")))
        if C._git_mark(root) is None:           # a temp folder inside some repository is asked every time, rightly
            self.assertEqual(len(calls), 1, calls)

    def test_folder_that_becomes_a_repository(self):
        root = self.tmp()
        self.assertFalse(C.is_git(root))
        self.assertEqual(C.state_dir(root), os.path.join(root, ".ironpale", "state"))
        sh("git", "init", "-q", root, cwd=root)
        self.assertTrue(C.is_git(root))
        state = C.state_dir(root)
        self.assertTrue(same(state, os.path.join(root, ".git", "ironpale")))
        self.assertTrue(os.path.isdir(state))

    def test_repository_deleted_and_made_again(self):
        root = self.repo()
        old = C.state_dir(root)
        rmtree(os.path.join(root, ".git"))
        self.assertFalse(C.is_git(root))                                   # gone: a plain folder now
        self.assertEqual(C.state_dir(root), os.path.join(root, ".ironpale", "state"))
        sh("git", "init", "-q", root, cwd=root)
        new = C.state_dir(root)
        self.assertTrue(same(new, old))
        self.assertTrue(os.path.isdir(new))

    def test_worktree_replaced_by_a_repository_of_its_own(self):
        main = self.repo()
        wt = os.path.join(self.tmp(), "wt")
        self.assertEqual(sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=main).returncode, 0)
        self.assertTrue(same(C.state_dir(wt), C.state_dir(main)))
        old_git_dir = C.git_dir(wt)
        rmtree(wt)                              # not pruned: the worktree's old git folder still exists in `main`
        self.assertTrue(os.path.isdir(old_git_dir))
        os.makedirs(wt)
        sh("git", "init", "-q", wt, cwd=wt)
        self.assertTrue(same(C.git_dir(wt), os.path.join(wt, ".git")))
        self.assertTrue(same(C.state_dir(wt), os.path.join(wt, ".git", "ironpale")))
        self.assertTrue(os.path.isdir(C.state_dir(wt)))

    def test_worktree_whose_main_checkout_is_gone(self):
        main = self.repo()
        wt = os.path.join(self.tmp(), "wt")
        self.assertEqual(sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=main).returncode, 0)
        self.assertTrue(C.is_git(wt))
        away = main + "_away"
        os.rename(main, away)                   # the worktree's `.git` file still reads the same, but leads nowhere
        try:
            self.assertFalse(C.is_git(wt))
            self.assertEqual(C.state_dir(wt), os.path.join(wt, ".ironpale", "state"))
        finally:
            os.rename(away, main)               # back: the same `.git` file leads to a repository again
        self.assertTrue(C.is_git(wt))
        self.assertTrue(same(C.state_dir(wt), os.path.join(main, ".git", "ironpale")))

    def test_worktree_and_main_checkout(self):
        main = self.repo()
        wt = os.path.join(self.tmp(), "wt")
        self.assertEqual(sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=main).returncode, 0)
        for _ in range(2):                                                 # cold, then from the cache
            self.assertFalse(same(C.git_dir(wt), C.git_dir(main)))
            self.assertTrue(same(C.git_dir(wt, common=True), C.git_dir(main, common=True)))
            self.assertTrue(same(C.state_dir(wt), C.state_dir(main)))
            self.assertTrue(same(C.state_dir(wt), os.path.join(main, ".git", "ironpale")))

    def test_same_root_spelled_differently(self):
        repo = self.repo()
        sub = os.path.join(repo, "pkg", "deep")
        os.makedirs(sub)
        want = C.state_dir(repo)
        spellings = [repo + os.sep, os.path.join(repo, "pkg", ".."), sub]
        if os.name == "nt":
            spellings += [repo.upper(), repo.lower(), repo.replace("\\", "/")]
        for s in spellings:
            self.assertTrue(same(C.state_dir(s), want), s)
            self.assertTrue(same(C.git_dir(s), os.path.join(repo, ".git")), s)
        self.assertTrue(same(C.git_dir(sub, common=True), os.path.join(repo, ".git")))

    def test_relative_root_follows_the_cwd(self):
        a, b = self.tmp(), self.tmp()
        os.makedirs(os.path.join(a, "proj"))
        sh("git", "init", "-q", os.path.join(a, "proj"), cwd=a)
        os.makedirs(os.path.join(b, "proj"))                               # same relative name, not a repository
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(a)
        self.assertTrue(same(C.state_dir("proj"), os.path.join(a, "proj", ".git", "ironpale")))
        self.assertTrue(same(C.git_dir("proj"), os.path.join(a, "proj", ".git")))
        os.chdir(b)
        self.assertFalse(C.is_git("proj"))
        self.assertTrue(same(C.state_dir("proj"), os.path.join(b, "proj", ".ironpale", "state")))
        os.chdir(a)
        self.assertTrue(C.is_git("proj"))
        self.assertTrue(same(C.git_dir("proj"), os.path.join(a, "proj", ".git")))

    def test_state_folder_made_again_after_removal(self):
        repo, plain = self.repo(), self.tmp()
        for root in (repo, plain):
            state = C.state_dir(root)
            rmtree(state)
            with git_starts() as calls:
                self.assertEqual(C.state_dir(root), state)
            self.assertTrue(os.path.isdir(state))
            if root == repo:
                self.assertEqual(calls, [])                                # a cache hit, and still made again


    # toplevel: answered from the same `git rev-parse`, in git's own spelling, exactly as the old uncached call did.

    def old_toplevel(self, cwd):
        """The answer before the cache: git asked every time, else the walk up to a `ironpale.json`."""
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout.strip()
        if top:
            return top
        d = os.path.abspath(cwd)
        while not os.path.isfile(os.path.join(d, C.CONFIG)):
            if os.path.dirname(d) == d:
                return None
            d = os.path.dirname(d)
        return d

    def assert_toplevel(self, cwd):
        """Cold, then from the cache: both the same string as the old answer."""
        want = self.old_toplevel(cwd)
        C._GIT_DIRS.clear()
        self.assertEqual(C.toplevel(cwd), want, cwd)
        self.assertEqual(C.toplevel(cwd), want, cwd)
        return want

    def test_toplevel_and_state_dir_of_it_cost_one_git_start(self):
        repo = self.repo()
        sub = os.path.join(repo, "pkg", "deep")
        os.makedirs(sub)
        for cwd in (repo, sub):
            C._GIT_DIRS.clear()
            with git_starts() as calls:
                top = C.toplevel(cwd)
                state = C.state_dir(top)
                for _ in range(3):
                    self.assertEqual(C.toplevel(cwd), top)
                    self.assertEqual(C.toplevel(top), top)
                    self.assertTrue(C.is_git(top))
                    self.assertTrue(same(C.git_dir(top, common=True), C.git_dir(cwd, common=True)))
            self.assertEqual(len(calls), 1, calls)
            self.assertEqual(top, self.old_toplevel(cwd))
            C._GIT_DIRS.clear()
            self.assertEqual(C.state_dir(top), state)        # the top's answer made from below spells it as a cold ask

    def test_toplevel_same_answer_as_before(self):
        repo = self.repo()
        sub = os.path.join(repo, "pkg")
        os.makedirs(sub)
        wt = os.path.join(self.tmp(), "wt")
        self.assertEqual(sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=repo).returncode, 0)
        os.makedirs(os.path.join(wt, "pkg"))
        bare = os.path.join(self.tmp(), "bare.git")
        self.assertEqual(sh("git", "init", "-q", "--bare", bare, cwd=repo).returncode, 0)
        plain = self.tmp()
        with open(os.path.join(plain, C.CONFIG), "w", encoding="utf-8") as f:
            f.write("{}")
        os.makedirs(os.path.join(plain, "a", "b"))
        for cwd in (repo, sub, wt, os.path.join(wt, "pkg"), plain, os.path.join(plain, "a", "b"), self.tmp()):
            self.assert_toplevel(cwd)
        self.assertNotIn("\\", C.toplevel(sub))                                               # git's slashes
        self.assertEqual(C.toplevel(os.path.join(plain, "a", "b")), plain)                       # the walk's spelling
        # git has no top level inside `.git` or in a bare repository, but they are repositories: walk, and is_git
        for cwd in (os.path.join(repo, ".git"), os.path.join(repo, ".git", "objects"), bare):
            self.assert_toplevel(cwd)
            self.assertTrue(C.is_git(cwd))
        with open(os.path.join(repo, C.CONFIG), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(self.assert_toplevel(os.path.join(repo, ".git", "objects")), repo)

    def test_toplevel_of_a_missing_folder_fails_as_before(self):
        repo = self.repo()
        sub = os.path.join(repo, "pkg")
        os.makedirs(sub)
        missing = os.path.join(repo, "nowhere")
        with self.assertRaises(OSError):
            self.old_toplevel(missing)
        for f in (C.toplevel, C.is_git, C.state_dir):
            with self.assertRaises(OSError):
                f(missing)
        self.assertEqual(C.toplevel(sub), self.old_toplevel(sub))
        os.rmdir(sub)                                   # cached, then gone: the `.git` up the tree still reads the same
        for f in (C.toplevel, C.is_git):
            with self.assertRaises(OSError):
                f(sub)

    def test_toplevel_of_a_folder_that_becomes_a_repository(self):
        root = self.tmp()
        sub = os.path.join(root, "pkg")
        os.makedirs(sub)
        with open(os.path.join(root, C.CONFIG), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(C.toplevel(sub), root)
        sh("git", "init", "-q", root, cwd=root)
        self.assertEqual(C.toplevel(sub), self.old_toplevel(sub))
        if os.name == "nt":
            self.assertNotEqual(C.toplevel(sub), root)   # git's spelling now, forward slashes
        self.assertTrue(same(C.toplevel(sub), root))

    def test_toplevel_of_a_repository_deleted_and_made_again(self):
        root = self.repo()
        sub = os.path.join(root, "pkg")
        os.makedirs(sub)
        before = C.toplevel(sub)
        self.assertEqual(before, self.old_toplevel(sub))
        rmtree(os.path.join(root, ".git"))
        self.assertEqual(C.toplevel(sub), self.old_toplevel(sub))
        with open(os.path.join(root, C.CONFIG), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(C.toplevel(sub), root)
        sh("git", "init", "-q", root, cwd=root)
        self.assertEqual(C.toplevel(sub), before)
        self.assertEqual(C.toplevel(C.toplevel(sub)), before)

    def test_toplevel_with_a_repository_made_below(self):
        repo = self.repo()
        inner = os.path.join(repo, "inner")
        deep = os.path.join(inner, "deep")
        os.makedirs(deep)
        top = C.toplevel(deep)
        self.assertEqual(C.toplevel(inner), top)
        self.assertTrue(same(C.state_dir(inner), os.path.join(repo, ".git", "ironpale")))
        sh("git", "init", "-q", inner, cwd=inner)
        for cwd in (inner, deep):
            self.assertEqual(C.toplevel(cwd), self.old_toplevel(cwd))
            self.assertTrue(same(C.toplevel(cwd), inner))
            self.assertTrue(same(C.state_dir(cwd), os.path.join(inner, ".git", "ironpale")))
        self.assertEqual(C.toplevel(repo), top)

    def junction(self, link, target):
        if os.name != "nt":
            self.skipTest("junctions are a Windows thing")
        r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True)
        if r.returncode or not os.path.isdir(link):
            self.skipTest("cannot make a junction here")
        self.addCleanup(lambda: os.path.isdir(link) and os.rmdir(link))  # removes the link, not the target

    def test_toplevel_through_a_junction(self):
        a, b = self.repo(), self.repo()
        for r in (a, b):
            os.makedirs(os.path.join(r, "pkg"))
        link = os.path.join(self.tmp(), "live")
        self.junction(link, a)
        for cwd in (link, os.path.join(link, "pkg")):
            self.assert_toplevel(cwd)
            C._GIT_DIRS.clear()
            with git_starts() as calls:
                top = C.toplevel(cwd)
                state = C.state_dir(top)
                self.assertEqual(C.toplevel(top), top)
            self.assertEqual(len(calls), 1, calls)
            C._GIT_DIRS.clear()
            self.assertEqual(C.state_dir(top), state)
        self.assertTrue(same(C.toplevel(link), a))
        os.rmdir(link)                                  # the same link spelling, now leading to another repository
        self.junction(link, b)
        for cwd in (link, os.path.join(link, "pkg")):
            self.assertEqual(C.toplevel(cwd), self.old_toplevel(cwd))
            self.assertTrue(same(C.toplevel(cwd), b))

if __name__ == "__main__":
    unittest.main()
