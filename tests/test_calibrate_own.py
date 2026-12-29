"""Tests for own-case labelling (did the claim hold?), the project registry, calibrating across projects, and honest
bands when the Judge does not separate the user's own cases."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import tests  # noqa: E402
from ironpale import calibrate, hook, install, judge, project  # noqa: E402
from ironpale import common as C  # noqa: E402
from tests.test_ironpale import RepoCase, make_repo, quiet, sh  # noqa: E402

HOME = os.environ["IRONPALE_HOME"]


def ev(repo, **record):
    C.log_event(repo, **record)


def settle(repo, ticket, accepted):
    ev(repo, event="return", ticket=ticket, status="verified")
    ev(repo, event="ship", ticket=ticket)
    ev(repo, event="verdict", ticket=ticket, accepted=accepted)


def reviewed(repo, ticket, verdict, support, handoff=True):
    """One review of `ticket` with the Judge's score of it, logged the way return_check logs them."""
    if handoff:
        ev(repo, event="handoff", ticket=ticket, attempt=1)
    ev(repo, event="review", ticket=ticket, verdict=verdict, reviewer="marshal")
    ev(repo, event="judge", ticket=ticket, source="review", support=support)


def stored_builtin(strong=0.45, weak=0.08):
    """Built-in scores as `calibrate --builtin` stores them, so calibrate needs no Judge."""
    scores = {f"s{i:02d}": strong for i in range(20)}
    scores.update({f"w{i:02d}": weak for i in range(20)})
    json.dump({"model": tests.JUDGE_ID, "builtin": scores}, open(calibrate.path(), "w"))


def own(repo, strong, weak):
    """Builder claims (no source) on tickets a human accepted (strong) or rejected (weak)."""
    for i, s in enumerate(strong):
        ev(repo, event="handoff", ticket=f"S-{i}")
        ev(repo, event="judge", ticket=f"S-{i}", support=s)
        settle(repo, f"S-{i}", True)
    for i, s in enumerate(weak):
        ev(repo, event="handoff", ticket=f"W-{i}")
        ev(repo, event="judge", ticket=f"W-{i}", support=s)
        settle(repo, f"W-{i}", False)


class Home(RepoCase):
    def setUp(self):
        super().setUp()
        for name in os.listdir(HOME):
            if os.path.isfile(os.path.join(HOME, name)):
                os.remove(os.path.join(HOME, name))


class Labels(Home):
    def test_a_claim_is_labelled_by_whether_it_held(self):
        r = self.repo
        reviewed(r, "A", "verified", 0.60)                    # verified, accepted -> strong
        settle(r, "A", True)
        reviewed(r, "B", "verified", 0.10)                    # verified, rejected -> weak
        settle(r, "B", False)
        reviewed(r, "C", "finding", 0.55)                     # finding, then a new attempt -> the finding held: strong
        ev(r, event="handoff", ticket="C", attempt=2)
        settle(r, "C", True)
        reviewed(r, "D", "finding", 0.20)                     # finding nobody acted on -> unsettled, left out
        settle(r, "D", True)
        ev(r, event="handoff", ticket="E")                    # builder claims: the ticket's verdict decides
        ev(r, event="judge", ticket="E", support=0.70)
        settle(r, "E", True)
        ev(r, event="handoff", ticket="F")
        ev(r, event="judge", ticket="F", support=0.05)
        settle(r, "F", False)
        ev(r, event="handoff", ticket="G")                    # review score with no review before it -> unpaired
        ev(r, event="judge", ticket="G", source="review", support=0.9)
        settle(r, "G", True)
        reviewed(r, "H", "verified", 0.8)                     # verified, ticket still open -> unsettled
        reviewed(r, "K", "blocked", 0.3)                      # neither verified nor finding
        settle(r, "K", False)
        ev(r, event="handoff", ticket="I")                    # nearest preceding review counts, not the first one
        ev(r, event="review", ticket="I", verdict="finding")
        ev(r, event="review", ticket="X", verdict="finding")  # another ticket's review in between is not a pair
        ev(r, event="review", ticket="I", verdict="verified")
        ev(r, event="judge", ticket="I", source="review", support=0.65)
        settle(r, "I", True)
        ev(r, event="judge", ticket="L", support=0.5)         # never handed off, no verdict
        ev(r, event="judge", ticket="E", not_connected="timeout")
        ev(r, event="handoff", ticket="M")                    # a builder claim on a ticket not yet judged by a human
        ev(r, event="judge", ticket="M", support=0.4)
        self.assertEqual(calibrate.own_cases(r), ([0.60, 0.55, 0.70, 0.65], [0.10, 0.05]))
        strong, weak, left = calibrate.own_cases(r, detail=True)
        self.assertEqual(left, {"finding_not_followed": 1, "unpaired": 1, "verified_unsettled": 1, "other_verdict": 1,
                                "claim_unsettled": 2, "no_score": 1})

    def test_a_finding_followed_by_a_new_attempt_on_a_rejected_ticket_still_held(self):
        reviewed(self.repo, "C", "finding", 0.3)
        ev(self.repo, event="handoff", ticket="C", attempt=2)
        settle(self.repo, "C", False)
        self.assertEqual(calibrate.own_cases(self.repo), ([0.3], []))


class Registry(Home):
    def test_add_dedupe_and_tolerate_a_bad_file(self):
        self.assertEqual(install.projects(), [])                                # missing file
        install.register(self.repo)
        install.register(self.repo + os.sep)
        install.register(os.path.join(self.repo, "."))
        install.register(self.repo.replace("\\", "/"))
        self.assertEqual(len(install.projects()), 1)
        self.assertEqual(os.path.normcase(os.path.realpath(install.projects()[0])),
                         os.path.normcase(os.path.realpath(self.repo)))
        open(install.registry_path(), "w").write("{not json")
        self.assertEqual(install.projects(), [])                                # corrupt file: read as empty ...
        install.register(self.repo)                                             # ... and rewritten on the next add
        self.assertEqual(len(install.projects()), 1)

    def test_install_registers_the_repository(self):
        install.install(self.repo, out=quiet)
        self.assertEqual([os.path.normcase(os.path.realpath(p)) for p in install.projects()],
                         [os.path.normcase(os.path.realpath(self.repo))])

    def test_calibrate_register_adds_an_installed_project_without_reinstalling(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hook.main(["calibrate", "--register", self.repo])
        self.assertEqual(rc, 0)
        self.assertEqual(len(install.projects()), 1)
        self.assertIn("registered", buf.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(hook.main(["calibrate", "--register", os.path.join(self.repo, "no-such-dir")]), 3)
        self.assertEqual(len(install.projects()), 1)


class AcrossProjects(Home):
    def setUp(self):
        super().setUp()
        self.other = make_repo()
        self.addCleanup(shutil.rmtree, self.other, True)

    def test_repo_given_twice_reads_both(self):
        stored_builtin()
        own(self.repo, [0.5, 0.6, 0.7], [0.05])
        own(self.other, [0.55], [0.01, 0.02, 0.03])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hook.main(["calibrate", "--repo", self.repo, "--repo", self.other])
        self.assertEqual(rc, 0, buf.getvalue())
        cal = calibrate.load()
        self.assertEqual((cal["own_strong"], cal["own_weak"]), (4, 4))
        lines = [x for x in buf.getvalue().splitlines() if "own cases ·" in x]
        self.assertEqual(len(lines), 2, buf.getvalue())
        self.assertIn("strong 3 · weak 1", "\n".join(lines))
        self.assertIn("strong 1 · weak 3", "\n".join(lines))

    def test_registered_projects_are_read_and_a_single_repo_still_works(self):
        stored_builtin()
        own(self.repo, [0.5], [])
        own(self.other, [], [0.05, 0.06])
        install.register(self.other)
        install.register(os.path.join(self.repo, "gone-away"))                   # no longer exists: skipped
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(hook.main(["calibrate", "--repo", self.repo]), 0)
        cal = calibrate.load()
        self.assertEqual((cal["own_strong"], cal["own_weak"]), (1, 2))
        self.assertNotIn("gone-away", "\n".join(x for x in buf.getvalue().splitlines() if "own cases ·" in x))

    def test_one_project_is_not_counted_twice(self):
        stored_builtin()
        own(self.repo, [0.5], [0.05])
        install.register(self.repo)
        calibrate.calibrate(self.repo, repos=[self.repo], out=quiet)
        self.assertEqual((calibrate.load()["own_strong"], calibrate.load()["own_weak"]), (1, 1))


class HonestBands(Home):
    POOR = {"low": 0.2, "high": 0.3, "own_strong": 6, "own_weak": 6, "own_separation": 0.5}

    def test_poor_own_separation_gives_no_strong_or_weak(self):
        self.assertEqual([calibrate.band(x, self.POOR) for x in (0.05, 0.25, 0.9)], ["unclear"] * 3)
        good = dict(self.POOR, own_separation=0.9)
        self.assertEqual([calibrate.band(x, good) for x in (0.05, 0.25, 0.9)], ["weak", "unclear", "strong"])
        few = dict(self.POOR, own_weak=4)                                       # too few own cases to judge it
        self.assertEqual(calibrate.band(0.9, few), "strong")

    def test_describe_says_so_plainly(self):
        text = calibrate.describe({"support": 0.9, "weakness": "none", "harm": 1}, self.POOR)
        self.assertIn("the Judge does not separate your own cases (50% of pairs ordered right); its score is not used "
                      "for a band", text)
        good = dict(self.POOR, own_separation=0.9)
        self.assertEqual(calibrate.describe({"support": 0.9, "weakness": "none", "harm": 1}, good),
                         "band strong: the evidence supports the claim")
        builtin_only = {"low": 0.2, "high": 0.3, "own_strong": 12, "own_weak": 0}
        self.assertIn("rests on the built-in set only",
                      calibrate.describe({"support": 0.9, "weakness": "none", "harm": 1}, builtin_only))

    def test_calibrate_stores_own_separation_and_the_review_note_uses_it(self):
        stored_builtin()
        own(self.repo, [0.20, 0.21, 0.22, 0.23, 0.24, 0.25], [0.26, 0.27, 0.28, 0.29, 0.30, 0.10])
        lines = []
        self.assertEqual(calibrate.calibrate(self.repo, out=lines.append), 0)
        cal = calibrate.load()
        self.assertLess(cal["own_separation"], 0.70)
        self.assertEqual((cal["own_strong"], cal["own_weak"]), (6, 6))
        self.assertIn("does not separate your own cases", "\n".join(lines))
        r = {"support": 0.9, "weakness": "none", "harm": 1.0, "model": tests.JUDGE_ID, "attempt": 1}
        self.assertIn("band unclear: the Judge does not separate your own cases", judge.line(r))

    def test_status_shows_own_counts_and_separation(self):
        json.dump(dict(self.POOR, model=tests.JUDGE_ID, n_strong=26, n_weak=26, date="2026-01-15"),
                  open(calibrate.path(), "w"))
        lines = []
        project.status(self.repo, out=lines.append)
        line = [x for x in lines if x.startswith("calibration")][0]
        self.assertIn("own strong 6 · weak 6", line)
        self.assertIn("own separation 50%", line)
        self.assertIn("the Judge does not separate your own cases", line)
        json.dump({"model": tests.JUDGE_ID, "low": 0.2, "high": 0.3, "n_strong": 20, "n_weak": 20, "own_strong": 0,
                   "own_weak": 0, "date": "2026-01-15"}, open(calibrate.path(), "w"))
        lines = []
        project.status(self.repo, out=lines.append)
        line = [x for x in lines if x.startswith("calibration")][0]
        self.assertIn("own strong 0 · weak 0", line)
        self.assertIn("built-in set only", line)

def same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class ReviewPairing(Home):
    def test_a_review_score_pairs_with_the_review_of_the_same_claim(self):
        r = self.repo
        ev(r, event="handoff", ticket="P")
        ev(r, event="review", ticket="P", verdict="verified", claim="totals are right")
        ev(r, event="review", ticket="P", verdict="finding", claim="the export drops a row")
        ev(r, event="judge", ticket="P", source="review", claim="totals are right", support=0.6)
        ev(r, event="judge", ticket="P", source="review", claim="the export drops a row", support=0.3)
        ev(r, event="judge", ticket="P", source="review", support=0.2)      # no claim: the nearest review (finding)
        settle(r, "P", True)
        strong, weak, left = calibrate.own_cases(r, detail=True)
        self.assertEqual((strong, weak), ([0.6], []))                      # paired with `verified`, not the finding
        self.assertEqual(left, {"finding_not_followed": 2})


class Worktrees(Home):
    """A main checkout and its worktrees share one event log: they are one project, counted once."""
    def setUp(self):
        super().setUp()
        self.wt = os.path.join(tempfile.mkdtemp(prefix="ip_wt_"), "wt")
        self.addCleanup(shutil.rmtree, os.path.dirname(self.wt), True)
        sh("git", "worktree", "add", "-q", "-b", "side", self.wt, cwd=self.repo)

    def test_main_and_worktree_are_counted_once(self):
        stored_builtin()
        own(self.repo, [0.5, 0.6, 0.7], [0.01, 0.02, 0.03])
        install.register(self.repo)
        lines = []
        self.assertEqual(calibrate.calibrate(self.wt, repos=[self.repo], out=lines.append), 0)
        self.assertEqual((calibrate.load()["own_strong"], calibrate.load()["own_weak"]), (3, 3))
        self.assertEqual(len([x for x in lines if "own cases ·" in x]), 1, lines)

    def test_registering_a_worktree_registers_the_main_checkout_once(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(hook.main(["calibrate", "--register", self.wt]), 0)
        self.assertEqual(len(install.projects()), 1)
        self.assertTrue(same(install.projects()[0], self.repo), install.projects())
        install.register(self.repo)
        install.install(self.wt, out=quiet)
        self.assertEqual(len(install.projects()), 1)

    def test_registry_write_is_atomic(self):
        install.register(self.repo)
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                install.register(os.path.dirname(self.wt))
        self.assertEqual(len(install.projects()), 1)                       # the old registry is intact
        self.assertEqual([f for f in os.listdir(HOME) if f.startswith("projects")], ["projects.json"])


class StoredWhenThresholdsFail(Home):
    def test_poor_own_cases_still_reach_the_stored_calibration(self):
        stored_builtin()
        self.assertEqual(calibrate.calibrate(self.repo, out=quiet), 0)      # built-in only: bands in force
        self.assertEqual(calibrate.band(0.6), "strong")
        own(self.repo, [0.05] * 8, [0.6] * 8)                              # accepted work scores low, rejected high
        lines = []
        self.assertEqual(calibrate.calibrate(self.repo, out=lines.append), 3)   # pooled cases set no thresholds ...
        cal = calibrate.load()
        self.assertEqual((cal["own_strong"], cal["own_weak"], cal["own_separation"]), (8, 8, 0.0))
        self.assertNotEqual(calibrate.band(0.6), "strong")                 # ... and the old bands are not served
        text = calibrate.describe({"support": 0.6, "weakness": "none", "harm": 1})
        self.assertIn("does not separate your own cases (0% of pairs ordered right)", text)
        self.assertNotIn("too few", text)
        self.assertIn("does not separate your own cases", "\n".join(lines))
        status = []
        project.status(self.repo, out=status.append)
        line = [x for x in status if x.startswith("calibration")][0]
        self.assertIn("own strong 8 · weak 8", line)
        self.assertIn("does not separate your own cases", line)


class OneClass(Home):
    """Humans reject almost nothing, so the weak class stays empty; the strong class alone still shows a problem."""
    SAID = "the Judge puts 17% of your accepted work in the weak band; treat 'weak' as a prompt to look, not a verdict"

    def test_accepted_work_in_the_weak_band_is_said(self):
        stored_builtin()
        own(self.repo, [0.07, 0.07] + [0.5] * 10, [])
        lines = []
        self.assertEqual(calibrate.calibrate(self.repo, out=lines.append), 0)
        cal = calibrate.load()
        self.assertEqual(cal["own_strong_below_low"], 0.167)
        self.assertIn("17%", "\n".join(x for x in lines if "under the weak threshold" in x))
        self.assertIn(self.SAID, calibrate.describe({"support": 0.01, "weakness": "none", "harm": 1}))
        status = []
        project.status(self.repo, out=status.append)
        self.assertIn(self.SAID, [x for x in status if x.startswith("calibration")][0])

    def test_not_said_on_few_cases(self):
        stored_builtin()
        own(self.repo, [0.07, 0.07] + [0.5] * 7, [])
        self.assertEqual(calibrate.calibrate(self.repo, out=quiet), 0)
        self.assertNotIn("accepted work", calibrate.describe({"support": 0.01, "weakness": "none", "harm": 1}))

    def test_stored_when_thresholds_fail_too(self):
        stored_builtin()
        calibrate.calibrate(self.repo, out=quiet)                           # low 0.081 from the built-in set
        own(self.repo, [0.05] * 3 + [0.5] * 9, [])
        calibrate.calibrate(self.repo, out=quiet)
        self.assertEqual(calibrate.load()["own_strong_below_low"], 0.25)


if __name__ == "__main__":
    unittest.main()
