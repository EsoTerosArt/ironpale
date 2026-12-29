"""Decisions rest on the events IronPale sealed. Once sealing began, a line without a valid seal (appended by a shell,
edited, moved, copied) is not read by anything that decides; `audit` still shows it. An agent cannot reach an IronPale
command through a launcher (`cmd /c`, `bash -c`, `powershell -Command`, `env`, a single `&`), and a review is recorded
only from a reviewer transcript Claude Code wrote for that agent."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_ironpale import RepoCase, quiet, write
from ironpale import common as C
from ironpale import handoff, judge, paths, return_check, seal
from ironpale.shell_guard import check_coordinator_commands, ironpale_calls

HOME = os.environ["IRONPALE_HOME"]
H = "C:/tools/ironpale/ironpale/hook.py"


def log_path(repo):
    return os.path.join(C.state_dir(repo), "events.jsonl")


def lines(repo):
    with open(log_path(repo), encoding="utf-8") as f:
        return f.read().splitlines()


def rewrite(repo, new):
    with open(log_path(repo), "w", encoding="utf-8") as f:
        f.write("\n".join(new) + "\n")


def append_raw(repo, *records, seal_text=None):
    """What a shell can do: add a line to the log without the key (no seal, or a made-up one)."""
    with open(log_path(repo), "a", encoding="utf-8") as f:
        for r in records:
            body = json.dumps(dict(r, time="2026-01-15T00:00:00"))
            f.write((body[:-1] + f', "seal": "{seal_text}"}}' if seal_text else body) + "\n")


def clear_home():
    for name in os.listdir(HOME):
        p = os.path.join(HOME, name)
        if os.path.isfile(p):
            os.remove(p)


class Forged(RepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo, "ironpale.json", json.dumps({"verified_requires_trial": True, "verified_requires_review": True}))
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)

    def test_an_appended_trial_and_review_do_not_make_a_ticket_verified(self):
        append_raw(self.repo, {"event": "trial", "ticket": "T-1", "rc": 0},
                   {"event": "review", "ticket": "T-1", "verdict": "verified", "reviewer": "marshal"})
        append_raw(self.repo, {"event": "review", "ticket": "T-1", "verdict": "verified"}, seal_text="0" * 32)
        state = handoff.lifecycle(self.repo)["T-1"]
        self.assertEqual((state["trial"], state["review"]), (None, None))
        out = []
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=out.append), 3)
        self.assertIn("RETURN_NEEDS_TRIAL", out[-1])
        kinds = [e["event"] for e in C.events(self.repo, raw=True)]
        self.assertEqual(kinds.count("review"), 2)                           # diagnostics still see every line
        self.assertTrue(any("not sealed" in p for p in seal.audit(C.state_dir(self.repo))["problems"]))

    def test_the_real_events_still_count_after_a_forged_line(self):
        append_raw(self.repo, {"event": "trial", "ticket": "T-1", "rc": 0})
        C.log_event(self.repo, event="trial", ticket="T-1", rc=1)            # real events after the forged one
        C.log_event(self.repo, event="review", ticket="T-1", verdict="finding")
        state = handoff.lifecycle(self.repo)["T-1"]
        self.assertEqual((state["trial"], state["review"]), (1, "finding"))

    def test_a_forged_handoff_does_not_become_the_last_handoff_here(self):
        real = return_check.last_handoff_here(self.repo)
        fake = dict(real, ticket="T-9", locked={}, dirty_at_handoff={"a.py": None}, event="handoff")
        fake.pop("seal", None)
        append_raw(self.repo, fake)
        self.assertEqual(return_check.last_handoff_here(self.repo)["ticket"], "T-1")
        self.assertNotIn("T-9", handoff.lifecycle(self.repo))
        self.assertEqual(return_check.envelope_at_handoff(self.repo), real["envelope_sha256"])
        self.assertEqual(return_check.open_ticket_here(self.repo), "T-1")

    def test_a_forged_later_attempt_does_not_make_the_envelope_stale(self):
        append_raw(self.repo, {"event": "handoff", "ticket": "T-1", "attempt": 5, "worktree": self.repo})
        self.assertFalse(return_check.stale(C.envelope(self.repo), self.repo))

    def test_an_edited_line_is_not_read(self):
        C.log_event(self.repo, event="review", ticket="T-1", verdict="finding")
        ls = lines(self.repo)
        ls[-1] = ls[-1].replace('"verdict": "finding"', '"verdict": "verified"')
        rewrite(self.repo, ls)
        self.assertIsNone(handoff.lifecycle(self.repo)["T-1"]["review"])
        self.assertIn('"verified"', json.dumps(C.events(self.repo, raw=True)[-1]))

    def test_a_copied_old_review_does_not_carry_into_a_new_attempt(self):
        C.log_event(self.repo, event="review", ticket="T-1", verdict="verified")
        old = lines(self.repo)[-1]
        handoff.record_return(self.repo, "T-1", "finding", out=quiet)
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)          # attempt 2
        with open(log_path(self.repo), "a", encoding="utf-8") as f:
            f.write(old + "\n")                                                 # a real seal, in the wrong place
        self.assertIsNone(handoff.lifecycle(self.repo)["T-1"]["review"])

    def test_verified_is_refused_when_the_log_does_not_reach_its_head(self):
        C.log_event(self.repo, event="trial", ticket="T-1", rc=0)
        C.log_event(self.repo, event="review", ticket="T-1", verdict="verified")
        C.log_event(self.repo, event="note", ticket="T-1")
        rewrite(self.repo, lines(self.repo)[:-1])                              # the end was cut off
        out = []
        self.assertEqual(handoff.record_return(self.repo, "T-1", "verified", out=out.append), 3)
        self.assertIn("RETURN_LOG_BROKEN", out[-1])


class Order(RepoCase):
    def setUp(self):
        super().setUp()
        for i in range(5):
            C.log_event(self.repo, event="note", n=i)

    def test_reordered_lines_are_not_read_and_what_is_read_is_a_real_prefix(self):
        ls = lines(self.repo)
        ls[1], ls[3] = ls[3], ls[1]
        rewrite(self.repo, ls)
        self.assertEqual([e["n"] for e in C.events(self.repo)], [0, 1])
        self.assertEqual([e["n"] for e in C.events(self.repo, raw=True)], [0, 3, 2, 1, 4])
        self.assertTrue(seal.audit(C.state_dir(self.repo))["problems"])

    def test_a_copied_line_is_read_once(self):
        ls = lines(self.repo)
        rewrite(self.repo, ls + [ls[2]])
        self.assertEqual([e["n"] for e in C.events(self.repo)], [0, 1, 2, 3, 4])

    def test_a_fork_from_a_timed_out_lock_keeps_both_branches(self):
        folder = C.state_dir(self.repo)
        head = seal.read_head(folder)
        C.log_event(self.repo, event="note", n=5)
        with open(os.path.join(folder, seal.HEAD), "w", encoding="utf-8") as f:
            json.dump(head, f)                                                  # a second writer read the old head
        C.log_event(self.repo, event="note", n=6)
        C.log_event(self.repo, event="note", n=7)
        self.assertEqual([e["n"] for e in C.events(self.repo)], list(range(8)))

    def test_a_restarted_log_is_read_from_where_it_restarted(self):
        os.remove(log_path(self.repo))                                          # the head is kept
        C.log_event(self.repo, event="note", n=10)
        C.log_event(self.repo, event="note", n=11)
        self.assertEqual([e["n"] for e in C.events(self.repo)], [10, 11])


class Legacy(RepoCase):
    def setUp(self):
        super().setUp()
        clear_home()
        self.addCleanup(clear_home)
        os.makedirs(C.state_dir(self.repo), exist_ok=True)
        rewrite(self.repo, [json.dumps({"event": "old", "n": i}) for i in range(3)])

    def test_without_a_key_every_line_is_read_as_before(self):
        self.assertIsNone(seal.key(create=False))
        append_raw(self.repo, {"event": "old", "n": 3})
        self.assertEqual([e["n"] for e in C.events(self.repo)], [0, 1, 2, 3])

    def test_lines_from_before_sealing_still_count_and_later_unsealed_ones_do_not(self):
        C.log_event(self.repo, event="new", n=10)
        append_raw(self.repo, {"event": "forged", "n": 99})
        C.log_event(self.repo, event="new", n=11)
        self.assertEqual([e["n"] for e in C.events(self.repo)], [0, 1, 2, 10, 11])
        self.assertEqual(seal.audit(C.state_dir(self.repo))["before"], 3)

    def test_a_line_slipped_in_among_the_old_ones_drops_the_old_ones(self):
        C.log_event(self.repo, event="new", n=10)
        rewrite(self.repo, [json.dumps({"event": "forged", "n": 99})] + lines(self.repo))
        self.assertEqual([e["n"] for e in C.events(self.repo)], [10])

    def test_a_lost_key_after_sealing_began_reads_only_the_old_lines(self):
        C.log_event(self.repo, event="new", n=10)
        os.remove(seal.key_path())
        append_raw(self.repo, {"event": "forged", "n": 99})
        self.assertEqual([e["n"] for e in C.events(self.repo)], [0, 1, 2])

    def test_a_broken_head_does_not_turn_forged_lines_into_old_ones(self):
        C.log_event(self.repo, event="new", n=10)
        append_raw(self.repo, {"event": "forged", "n": 99})
        with open(os.path.join(C.state_dir(self.repo), seal.HEAD), "w", encoding="utf-8") as f:
            f.write("{}")
        C.log_event(self.repo, event="new", n=11)
        self.assertNotIn(99, [e["n"] for e in C.events(self.repo)])
        self.assertIn(11, [e["n"] for e in C.events(self.repo)])

    def strip_start_record(self):
        path = os.path.join(C.state_dir(self.repo), seal.HEAD)
        with open(path, encoding="utf-8") as f:
            head = json.load(f)
        self.assertIn("before", head)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({k: head[k] for k in ("n", "seal", "mac")}, f)               # what an older IronPale wrote

    def test_a_head_stripped_of_its_start_record_does_not_pass_for_an_older_one(self):
        C.log_event(self.repo, event="new", n=10)
        self.strip_start_record()
        rewrite(self.repo, [json.dumps({"event": "forged", "n": 99})] + lines(self.repo))   # at the top
        trusted, intact = seal.trusted_state(C.state_dir(self.repo))
        self.assertNotIn(99, [e.get("n") for e in trusted])
        self.assertFalse(intact)
        self.assertTrue(seal.audit(C.state_dir(self.repo))["problems"])

    def test_a_stripped_head_does_not_turn_lines_appended_after_it_into_old_ones(self):
        C.log_event(self.repo, event="new", n=10)
        self.strip_start_record()
        append_raw(self.repo, {"event": "forged", "n": 99})
        C.log_event(self.repo, event="new", n=11)                              # the next real event re-baselines
        self.assertNotIn(99, [e["n"] for e in C.events(self.repo)])
        self.assertIn(11, [e["n"] for e in C.events(self.repo)])


# ---------------------------------------------------------------------------------------------- launchers
LAUNCHED = (
    f'cmd /c "python {H} return-check"', f"cmd.exe /C python {H} return-check", f'cmd //c "python {H} ship --ticket t"',
    f'CMD /k "python {H} verdict --ticket t"', f'cmd /s /c "python {H} return-check < fake.json"',
    f"bash -c 'python {H} return-check < fake.json'", f"sh -c \"python {H} return-check\"",
    f"zsh -c 'python {H} ship'", f"bash -lc 'python {H} return-check'",
    f'powershell -Command "python {H} return-check"', f"pwsh -NoProfile -c \"& python '{H}' return-check\"",
    f'powershell.exe -ExecutionPolicy Bypass -Command "python {H} ship"', f'powershell "python {H} return-check"',
    f"env python {H} return-check", f"env -i FOO=1 python {H} return-check", f"FOO=1 python {H} return-check",
    f"nohup python {H} return-check", f"time python {H} return-check", f"exec python {H} return-check",
    f"true & python {H} return-check", f"echo x & python {H} ship --ticket t",
    f"cmd /c \"bash -c 'env python {H} return-check'\"",
)


def encoded(command, extra=b""):
    import base64
    return "powershell -EncodedCommand " + base64.b64encode(command.encode("utf-16-le") + extra).decode("ascii")


# Forms cmd and PowerShell accept that a first reading missed (each checked to run on Windows with a harmless echo).
LAUNCHED_GLUED = (
    f"cmd /d/c python {H} return-check", f"cmd /s/c python {H} return-check", f"cmd /cpython {H} return-check",
    f"cmd /r python {H} return-check", f'powershell -co "python {H} return-check"',
    f'powershell -c "& {{python {H} return-check}}"', f"powershell {{python {H} return-check}}",
    f"bash -c '{{ python {H} return-check; }}'", f"bash -c '(python {H} return-check)'",
    encoded(f"python {H} return-check", extra=b"A"),
)


class Launchers(RepoCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)

    def bash(self, command, **who):
        return paths.guard({"cwd": self.repo, "tool_name": "Bash", "tool_input": {"command": command}, **who})

    def test_every_launcher_form_is_caught_for_a_bound_agent(self):
        for c in LAUNCHED + (encoded(f"python {H} return-check"),):
            rc, msg = self.bash(c, agent_id="a1")
            self.assertEqual(rc, 2, c)
            self.assertIn("SHELL_COORDINATOR_ONLY", msg, c)

    def test_glued_switches_blocks_and_an_odd_encoded_byte_are_caught_too(self):
        for c in LAUNCHED_GLUED:
            rc, msg = self.bash(c, agent_id="a1")
            self.assertEqual(rc, 2, c)
            self.assertIn("SHELL_COORDINATOR_ONLY", msg, c)

    def test_an_encoded_command_that_cannot_be_read_is_refused(self):
        rc, msg = self.bash("powershell -EncodedCommand not*base64!", agent_id="a1")
        self.assertEqual(rc, 2)
        self.assertIn("cannot read", msg)

    def test_the_main_session_is_not_refused(self):
        from ironpale import caller
        self.addCleanup(lambda: [os.remove(os.path.join(HOME, n)) for n in caller.pass_files()])
        for c in LAUNCHED:
            self.assertEqual(self.bash(c)[0], 0, c)

    def test_reading_commands_behind_a_launcher_stay_free(self):
        for c in (f'cmd /c "python {H} status"', f"bash -c 'python {H} recall price'", f"env python {H} audit",
                  f'powershell -Command "& python {H} status"', "cmd /c dir", "bash -c 'ls -la'",
                  "python a.py 2>&1", f"python {H} status 2>&1 | tail -5", "echo a & echo b"):
            self.assertEqual(check_coordinator_commands(c, {})[0], 0, c)

    def test_the_call_operator_and_double_ampersand_are_read_as_before(self):
        self.assertEqual([n for n, _ in ironpale_calls(f"& python {H} status")], ["status"])
        self.assertEqual([n for n, _ in ironpale_calls(f"python {H} status && python {H} ship")], ["status", "ship"])
        self.assertEqual([n for n, _ in ironpale_calls(f'cmd /c "python {H} status & python {H} ship"')],
                         ["status", "ship"])


# ---------------------------------------------------------------------------------------- review provenance
def opened(path):
    """A transcript line: the agent's Read of `path`."""
    return {"message": {"role": "assistant", "content": [{"type": "tool_use", "name": "Read", "input": {"file_path": path}}]}}


def reviewer_transcript(case, agent_id, *records):
    """The transcript Claude Code would write for sub-agent `agent_id` (`agent-<id>.jsonl`), under a Claude projects
    folder made for this test (IRONPALE_CLAUDE_PROJECTS, put back after it). `records` are its lines. Shared by the
    tests whose reviewer must now come with its own transcript to be recorded."""
    folder = getattr(case, "_claude_projects", None)
    if folder is None:
        folder = case._claude_projects = tempfile.mkdtemp(prefix="ip_projects_")
        case.addCleanup(shutil.rmtree, folder, True)
        patcher = mock.patch.dict(os.environ, {"IRONPALE_CLAUDE_PROJECTS": folder})
        patcher.start()
        case.addCleanup(patcher.stop)
    path = os.path.join(folder, "session", "subagents", f"agent-{agent_id}.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in records or ({"isSidechain": True, "agentId": agent_id},):
            f.write(json.dumps(r) + "\n")
    return path


def report(ticket="T-1", verdict="verified"):
    return (f"I reviewed it.\n\nTicket: {ticket}\nClaim: it works\nEvidence: ran the tests 3 times; all passed\n"
            f"Action: merge\nVerdict: {verdict}")


class Provenance(RepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo, "ironpale.json", json.dumps({"verified_requires_trial": False}))
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        self.projects = tempfile.mkdtemp(prefix="ip_projects_")
        self.addCleanup(shutil.rmtree, self.projects, True)
        patcher = mock.patch.dict(os.environ, {"IRONPALE_CLAUDE_PROJECTS": self.projects})
        patcher.start()
        self.addCleanup(patcher.stop)

    def transcript(self, folder, name, agent=None):
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"isSidechain": True, **({"agentId": agent} if agent else {}),
                                "message": {"role": "user", "content": "review T-1"}}) + "\n")
        return path

    def review(self, path=None, agent="m1", key="agent_transcript_path"):
        data = {"cwd": self.repo, "agent_type": "marshal", "agent_id": agent, "last_assistant_message": report()}
        if path:
            data[key] = path
        with mock.patch.object(judge, "key", return_value=None):
            rc, msgs = return_check.check(data)
        return rc, "\n".join(msgs)

    def recorded(self):
        return [e for e in C.events(self.repo) if e.get("event") == "review"]

    def test_a_piped_review_without_a_transcript_is_not_recorded(self):
        rc, text = self.review()
        self.assertEqual(rc, 0)
        self.assertIn("REVIEW_UNPROVEN", text)
        self.assertEqual(self.recorded(), [])

    def test_a_transcript_outside_the_projects_folder_is_not_enough(self):
        rc, text = self.review(self.transcript(self.repo, "agent-m1.jsonl", agent="m1"))
        self.assertIn("REVIEW_UNPROVEN", text)
        self.assertEqual(self.recorded(), [])

    def test_a_transcript_of_another_agent_is_not_enough(self):
        rc, text = self.review(self.transcript(os.path.join(self.projects, "p", "s", "subagents"), "agent-x9.jsonl",
                                               agent="x9"))
        self.assertIn("REVIEW_UNPROVEN", text)
        rc, text = self.review(os.path.join(self.projects, "p", "nothing.jsonl"))
        self.assertIn("REVIEW_UNPROVEN", text)
        self.assertEqual(self.recorded(), [])

    def test_a_path_that_climbs_out_of_the_projects_folder_is_not_enough(self):
        outside = self.transcript(tempfile.mkdtemp(prefix="ip_out_"), "agent-m1.jsonl", agent="m1")
        climbing = os.path.join(self.projects, "..", os.path.relpath(outside, os.path.dirname(self.projects)))
        rc, text = self.review(climbing)
        self.assertIn("REVIEW_UNPROVEN", text)
        shutil.rmtree(os.path.dirname(outside), True)

    def test_the_reviewers_own_transcript_records_the_review(self):
        rc, text = self.review(self.transcript(os.path.join(self.projects, "p", "s", "subagents"), "agent-m1.jsonl"))
        self.assertEqual(rc, 0, text)
        self.assertIn("T-1 · verified recorded", text)
        rc, text = self.review(self.transcript(os.path.join(self.projects, "p"), "main.jsonl", agent="m2"), agent="m2",
                               key="transcript_path")                               # named inside, not by file name
        self.assertIn("T-1 · verified recorded", text)
        self.assertEqual([e["agent_id"] for e in self.recorded()], ["m1", "m2"])

    def test_a_role_reviewer_needs_its_own_transcript_too(self):
        write(self.repo, "ironpale.json", json.dumps({
            "verified_requires_trial": False, "agent_return": {
                "agents": "checker", "status_regex": "(?i)STATUS\\W*(ok|finding)", "receipts": False,
                "review": {"agents": ["checker"], "status_map": {"ok": "verified", "finding": "finding"}}}}))
        os.remove(os.path.join(self.repo, C.ENVELOPE))
        data = {"cwd": self.repo, "agent_type": "checker", "agent_id": "e1", "last_assistant_message": "Ticket: T-1\nSTATUS: ok"}
        rc, msgs = return_check.check(data)
        self.assertEqual(rc, 0)
        self.assertIn("REVIEW_UNPROVEN", "\n".join(msgs))
        self.assertEqual(self.recorded(), [])
        data["agent_transcript_path"] = self.transcript(os.path.join(self.projects, "p"), "agent-e1.jsonl")
        rc, msgs = return_check.check(data)
        self.assertIn("[REVIEW] T-1 · verified recorded from checker", "\n".join(msgs))


# ------------------------------------------------------------------------------------------- snapshot cap
class SnapshotCap(RepoCase):
    def test_a_huge_snapshot_is_not_sealed_into_the_handoff(self):
        os.makedirs(os.path.join(self.repo, "junk"))
        for i in range(handoff.DIRTY_CAP + 1):
            with open(os.path.join(self.repo, "junk", f"f{i}.txt"), "w", encoding="utf-8") as f:
                f.write("x")
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)
        e = return_check.last_handoff_here(self.repo)
        self.assertNotIn("dirty_at_handoff", e)
        self.assertTrue(e["dirty_at_handoff_capped"])
        self.assertEqual(len(C.envelope(self.repo)["dirty_at_handoff"]), handoff.DIRTY_CAP + 1)
        self.assertEqual(handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet), 0)    # falls back to the envelope
        self.assertEqual(len(C.envelope(self.repo)["dirty_at_handoff"]), handoff.DIRTY_CAP + 1)

    def test_a_small_snapshot_is_still_sealed(self):
        write(self.repo, "notes.txt", "x")
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        e = return_check.last_handoff_here(self.repo)
        self.assertIn("notes.txt", e["dirty_at_handoff"])
        self.assertNotIn("dirty_at_handoff_capped", e)


class ClosedHandles(RepoCase):
    def test_reading_the_envelope_and_the_log_leaves_no_file_open(self):
        import gc
        import warnings
        handoff.handoff(self.repo, "T-1", self.repo, ["a.py"], out=quiet)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            for _ in range(3):
                C.envelope(self.repo), C.envelope_digest(self.repo), C.events(self.repo), C.events(self.repo, raw=True)
            gc.collect()
        self.assertEqual([str(w.message) for w in caught if issubclass(w.category, ResourceWarning)], [])


if __name__ == "__main__":
    unittest.main()
