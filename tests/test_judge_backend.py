"""The Judge can be asked somewhere other than its provider's own host, and the move cannot leak a key or be made by a
repository.

Each refusal comes with the setting that must work, so a change that simply refuses every other endpoint fails too.
No test reaches the network: the real sender is run against a fake opener that records what would have been sent.
"""
import json
import os
import urllib.request
from unittest import mock

import tests
from tests.test_project import HOME, Clean, machine, reply
from tests.test_ironpale import quiet, write
from ironpale import calibrate, judge, project

OTHER = {"endpoint": "https://judge.example.org/v1/ask", "model": "open-1", "key_env": "OTHER_JUDGE_KEY"}
LOCAL = {"endpoint": "http://127.0.0.1:8080/v1/ask", "model": "local-1"}
KEYS = "TEST_JUDGE_KEY=builtin-key-value-1\nOTHER_JUDGE_KEY=other-key-value-22\n"


class FakeOpener:
    """Stands in for the connection: records the request, answers like a Judge."""

    def __init__(self):
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(reply()).encode("utf-8")
        return Response()


class Backend(Clean):
    def setUp(self):
        super().setUp()
        open(os.path.join(HOME, "keys.env"), "w").write(KEYS)
        self.sent = []

    def send(self, body, secret, timeout=10.0):
        self.sent.append((body, secret))
        return reply()

    def wire(self):
        """Run the real sender against a fake opener -> the one request it would have made."""
        opener = FakeOpener()
        with mock.patch.object(urllib.request, "build_opener", return_value=opener):
            r = judge.review("the fix works", "3 of 3 runs passed", "merge", self.repo, tests.REAL_HTTP_SEND)
        return r, opener.requests

    def test_with_no_setting_nothing_changes(self):
        b = judge.backend()
        self.assertEqual((b["endpoint"], b["model"], b["key_env"]),
                         (tests.JUDGE_ENDPOINT, tests.JUDGE_MODEL, "TEST_JUDGE_KEY"))
        self.assertEqual(judge.model_id(), tests.JUDGE_ID)
        self.assertEqual(judge.ready(), (True, None))
        r, requests = self.wire()
        self.assertEqual(r["support"], 0.8)
        self.assertEqual(requests[0].full_url, tests.JUDGE_ENDPOINT)
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer builtin-key-value-1")

    def test_another_path_on_the_builtin_host_is_still_the_builtin_service(self):
        newer = tests.JUDGE_ENDPOINT.rsplit("/", 1)[0] + "/systemtwo"
        machine({"judge": {"endpoint": newer}})
        r, requests = self.wire()
        self.assertEqual((requests[0].full_url, requests[0].get_header("Authorization")),
                         (newer, "Bearer builtin-key-value-1"))
        machine({"judge": {"endpoint": newer.replace("https://", "http://")}})          # ...but never over plain http
        self.assertIn("ENDPOINT_NOT_HTTPS", self.wire()[0]["not_connected"])

    def test_another_endpoint_gets_its_own_key_and_model_and_never_the_builtin_key(self):
        machine({"judge": OTHER})
        r, requests = self.wire()
        self.assertEqual(r["support"], 0.8)
        req = requests[0]
        self.assertEqual(req.full_url, OTHER["endpoint"])
        self.assertEqual(req.get_header("Authorization"), "Bearer other-key-value-22")
        self.assertEqual(json.loads(req.data)["model"], "open-1")
        self.assertNotIn("builtin-key-value-1", str(req.headers) + req.data.decode("utf-8"))

    def test_the_builtin_key_is_refused_for_another_endpoint(self):
        machine({"judge": dict(OTHER, key_env="TEST_JUDGE_KEY")})
        r, requests = self.wire()
        self.assertIn("KEY_MISMATCH", r["not_connected"])
        self.assertEqual(requests, [])                                       # nothing left the machine
        self.assertIsNone(judge.key())

    def test_another_endpoint_must_name_its_key_and_its_model(self):
        machine({"judge": {"endpoint": OTHER["endpoint"], "model": "open-1"}})
        self.assertIn("NO_KEY_NAME", self.wire()[0]["not_connected"])
        machine({"judge": {"endpoint": OTHER["endpoint"], "key_env": "OTHER_JUDGE_KEY"}})
        r, requests = self.wire()
        self.assertIn("NO_MODEL", r["not_connected"])
        self.assertEqual(requests, [])
        machine({"judge": dict(OTHER, key_env="NOT_STORED_KEY")})
        self.assertIn("NO_KEY: set NOT_STORED_KEY", self.wire()[0]["not_connected"])

    def test_a_key_value_written_where_the_key_name_belongs_is_refused_and_not_echoed(self):
        machine({"judge": dict(OTHER, key_env="sk-live-0123456789abcdef")})
        ok, why = judge.ready()
        self.assertFalse(ok)
        self.assertIn("BAD_KEY_NAME", why)
        self.assertNotIn("0123456789abcdef", why)

    def test_plain_http_is_for_this_machine_only_and_a_login_in_the_url_is_refused(self):
        for bad in ("http://judge.example.org/v1/ask", "ftp://judge.example.org/x", "judge.example.org",
                    "https://user:pass@judge.example.org/v1/ask", "https:///v1/ask", 42):
            machine({"judge": dict(OTHER, endpoint=bad)})
            r, requests = self.wire()
            self.assertIn("ENDPOINT", r["not_connected"], bad)
            self.assertEqual(requests, [], bad)

    def test_a_server_on_this_machine_may_need_no_key(self):
        machine({"judge": LOCAL})
        self.assertEqual(judge.ready(), (True, None))
        r, requests = self.wire()
        self.assertEqual(r["support"], 0.8)
        self.assertEqual(requests[0].full_url, LOCAL["endpoint"])
        self.assertIsNone(requests[0].get_header("Authorization"))            # no key is sent, the built-in one least of all
        machine({"judge": dict(LOCAL, key_env="OTHER_JUDGE_KEY")})            # ...and one is sent when it is named
        self.assertEqual(self.wire()[1][0].get_header("Authorization"), "Bearer other-key-value-22")

    def test_a_repository_cannot_move_the_judge(self):
        write(self.repo, "ironpale.json", json.dumps({"judge": OTHER}))
        r, requests = self.wire()
        self.assertEqual(requests[0].full_url, tests.JUDGE_ENDPOINT)
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer builtin-key-value-1")

    def test_validate_says_a_repository_setting_is_ignored(self):
        from ironpale import common as C
        write(self.repo, "ironpale.json", json.dumps({"judge": {"forbidden_regex": ["x"]}}))
        self.assertEqual(C.config_problems(self.repo), [])                   # the one judge key a repository may set
        write(self.repo, "ironpale.json", json.dumps({"judge": OTHER}))
        problems = C.config_problems(self.repo)
        self.assertEqual([p["code"] for p in problems], ["CONFIG-W-JUDGE-REPO"])
        self.assertIn("endpoint", problems[0]["message"])

    def test_the_sender_checks_the_setting_itself(self):
        # Even called directly with a key in hand, the sender does not open a connection the setting forbids.
        machine({"judge": dict(OTHER, endpoint="http://judge.example.org/v1/ask")})
        opener = FakeOpener()
        with mock.patch.object(urllib.request, "build_opener", return_value=opener), self.assertRaises(ValueError):
            tests.REAL_HTTP_SEND({"model": "m"}, "some-key")
        self.assertEqual(opener.requests, [])

    def test_bands_measured_on_one_model_are_not_used_for_another(self):
        json.dump({"model": tests.JUDGE_ID, "low": 0.2, "high": 0.3, "n_strong": 20, "n_weak": 20},
                  open(calibrate.path(), "w"))
        self.assertIsNotNone(calibrate.load())
        machine({"judge": OTHER})
        self.assertEqual(judge.model_id(), "open-1@judge.example.org")
        self.assertIsNone(calibrate.load())                                  # a different model: its scale is unknown
        machine({"judge": dict(OTHER, model=tests.JUDGE_MODEL)})                   # the same NAME on another server is
        self.assertIsNone(calibrate.load())                                  # still another model
        machine({"judge": dict(OTHER, key_env="TEST_JUDGE_KEY")})               # a refused setting has no bands either
        self.assertIsNone(calibrate.load())
        self.assertEqual(calibrate.calibrate(self.repo, out=quiet), 3)

    def test_status_says_where_the_judge_is(self):
        self.assertEqual(project.judge_line(), f"key found · model {tests.JUDGE_MODEL} · judge.test")
        machine({"judge": OTHER})
        self.assertIn("model open-1 · judge.example.org", project.judge_line())
        machine({"judge": LOCAL})
        self.assertIn("no key needed · model local-1", project.judge_line())
        machine({"judge": dict(OTHER, key_env="NOT_STORED_KEY")})
        self.assertIn("key NOT found (set NOT_STORED_KEY", project.judge_line())
        machine({"judge": dict(OTHER, key_env="TEST_JUDGE_KEY")})
        self.assertIn("NOT set up (KEY_MISMATCH", project.judge_line())
        for text in (project.judge_line(),):
            self.assertNotIn("key-value", text)                              # a key's value is never shown


if __name__ == "__main__":
    import unittest
    unittest.main()
