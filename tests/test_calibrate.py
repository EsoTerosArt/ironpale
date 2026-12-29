"""Tests for Judge calibration: thresholds from labelled cases, bands, own tickets, and the disagreement alert."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import tests  # noqa: E402
from ironpale import calibrate, calibration_cases, handoff, judge, return_check, turn_limit  # noqa: E402
from ironpale import common as C  # noqa: E402
from tests.test_ironpale import RepoCase, Session, quiet, write  # noqa: E402
from tests.test_trusted import reviewer_transcript  # noqa: E402

HOME = os.environ["IRONPALE_HOME"]


def sender(score_for):
    """A fake Judge: support comes from `score_for(claim, evidence)`."""
    def send(body, secret, timeout=10.0):
        s = body["state"]
        return {"model": tests.JUDGE_ID, "answers": {"support": {"yesno": score_for(s["claim"], s["evidence"])},
                                                  "weakness": {"choice": "small_sample"}, "harm": {"score": 1.0}}}
    return send


class CalCase(RepoCase):
    def setUp(self):
        super().setUp()
        for name in os.listdir(HOME):
            os.remove(os.path.join(HOME, name))
        open(os.path.join(HOME, "keys.env"), "w").write("TEST_JUDGE_KEY=test-key-value-123\n")
        self.lines = []


class Thresholds(unittest.TestCase):
    def test_two_thresholds_with_a_gap_where_the_errors_are(self):
        strong = [0.30, 0.34, 0.36, 0.40, 0.45, 0.50, 0.22]
        weak = [0.05, 0.08, 0.10, 0.12, 0.15, 0.16, 0.31]
        low, high = calibrate.thresholds(strong, weak)
        self.assertLess(low, high)
        cal = {"low": low, "high": high}
        self.assertEqual(calibrate.band(0.05, cal), "weak")
        self.assertEqual(calibrate.band(0.50, cal), "strong")
        self.assertEqual(calibrate.band((low + high) / 2, cal), "unclear")
        self.assertLess(high, 0.5)                                  # the harsh scale is respected: no cut at 0.5

    def test_perfectly_separable_and_inseparable(self):
        low, high = calibrate.thresholds([0.6, 0.7, 0.8, 0.9, 0.95], [0.1, 0.2, 0.3, 0.35, 0.4])
        self.assertEqual((low, high), (0.401, 0.6))                 # the unobserved interval stays 'unclear'
        cal = {"low": low, "high": high}
        self.assertEqual([calibrate.band(x, cal) for x in (0.4, 0.5, 0.6)], ["weak", "unclear", "strong"])
        mixed = [0.1, 0.5, 0.9, 0.3, 0.7]
        self.assertEqual(calibrate.thresholds(mixed, mixed), (None, None))
        self.assertEqual(calibrate.separation([0.9, 0.8], [0.1, 0.2]), 1.0)
        self.assertEqual(calibrate.separation([0.5], [0.5]), 0.5)

    def test_built_in_set_is_balanced_and_unique(self):
        s, w = calibration_cases.STRONG, calibration_cases.WEAK
        self.assertEqual((len(s), len(w)), (20, 20))
        self.assertEqual(len({c[0] for c in s + w}), 40)
        self.assertTrue(all(c[0].startswith("s") for c in s) and all(c[0].startswith("w") for c in w))
        for _id, claim, evidence, action in s + w:
            judge.sendable(claim), judge.sendable(evidence), judge.sendable(action)     # every case passes the leak gate


class Calibrate(CalCase):
    def test_needs_enough_cases_then_sets_and_reads_back(self):
        self.assertEqual(calibrate.calibrate(self.repo, out=self.lines.append), 3)      # nothing measured yet
        self.assertIsNone(calibrate.load())
        long_evidence = sender(lambda claim, evidence: 0.45 if len(evidence) > 150 else 0.08)
        self.assertEqual(calibrate.calibrate(self.repo, builtin=True, send=long_evidence, out=self.lines.append), 0)
        cal = calibrate.load()
        self.assertEqual((cal["n_strong"], cal["n_weak"], cal["separation"]), (20, 20, 1.0))
        text = "\n".join(self.lines)
        self.assertIn("provisional", text)                                              # only synthetic cases so far
        r = judge.review("c", "e" * 30, "a", self.repo, sender(lambda c, e: 0.45))
        self.assertIn("band strong with a weakness", judge.line(r))                     # the fake Judge names small_sample
        self.assertIn("band strong: the evidence supports the claim (", judge.line(dict(r, weakness="none")))
        self.assertIn("band weak", judge.line(dict(r, support=0.05)))
        self.assertIn("harm if wrong is high", judge.line(dict(r, weakness="none", harm=2.5)))

    def test_calibration_is_dropped_when_the_model_changes(self):
        calibrate.calibrate(self.repo, builtin=True, send=sender(lambda c, e: 0.45 if len(e) > 150 else 0.08), out=quiet)
        self.assertIsNotNone(calibrate.load())
        json.dump({"judge": {"model": "test-9"}}, open(os.path.join(HOME, "config.json"), "w"))
        self.assertIsNone(calibrate.load())

    def test_own_accepted_and_rejected_tickets_become_cases(self):
        write(self.repo, "ironpale.json", json.dumps({"verified_requires_trial": False, "verified_requires_review": False,
                                                       "max_unshipped": 99, "max_open_handoffs": 99}))
        for i in range(4):
            t = f"T-{i}"
            handoff.handoff(self.repo, t, self.repo, ["a.py"], out=quiet)
            C.log_event(self.repo, event="judge", ticket=t, support=0.4 if i < 2 else 0.1)
            handoff.record_return(self.repo, t, "verified", out=quiet)
            handoff.ship(self.repo, t, out=quiet)
            handoff.verdict(self.repo, t, i < 2, "users saw the wrong total", out=quiet)
        C.log_event(self.repo, event="judge", ticket="T-open", support=0.9)             # no human verdict: not a case
        self.assertEqual(calibrate.own_cases(self.repo), ([0.4, 0.4], [0.1, 0.1]))


class Disagreement(CalCase):
    def test_reviewer_says_verified_judge_says_weak_coordinator_is_told_once(self):
        json.dump({"model": tests.JUDGE_ID, "low": 0.2, "high": 0.3, "n_strong": 20, "n_weak": 20, "own_strong": 0,
                   "own_weak": 0, "date": "2026-01-15"}, open(calibrate.path(), "w"))
        write(self.repo, "ironpale.json", json.dumps({"verified_requires_trial": False}))
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        original = judge.http_send
        judge.http_send = sender(lambda c, e: 0.05)
        self.addCleanup(setattr, judge, "http_send", original)
        report = "Ticket: T-1\nClaim: it works\nEvidence: I looked at it\nAction: merge\nVerdict: verified"
        # Gate change: the reviewer comes with its own transcript (no review is recorded without one).
        rc, msgs = return_check.check({"cwd": self.repo, "agent_type": "marshal", "agent_id": "m1", "last_assistant_message":
                                       report, "agent_transcript_path": reviewer_transcript(self, "m1")})
        self.assertEqual(rc, 0)                                      # the reviewer is not overruled ...
        self.assertEqual(handoff.lifecycle(self.repo)["T-1"]["review"], "verified")
        s = Session(self)
        rc, msg = turn_limit.stop({"transcript_path": s.transcript, "cwd": self.repo})
        self.assertEqual(rc, 2)                                      # ... but the coordinator hears about it
        self.assertIn("JUDGE_DISAGREES", msg)
        self.assertEqual(turn_limit.stop({"transcript_path": s.transcript, "cwd": self.repo})[0], 0)
        event = [e for e in C.events(self.repo) if e["event"] == "judge"][-1]
        self.assertEqual((event["band"], event["source"]), ("weak", "review"))


if __name__ == "__main__":
    unittest.main()
