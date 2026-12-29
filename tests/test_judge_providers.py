"""The Judge asked through another provider (Anthropic, OpenAI, Gemini, your own server), and the commands that set it up.

No test reaches the network: the real sender runs against a fake opener that records the request and answers the way
that provider's API does. Each provider's key goes only to that provider's host, in the place its API documents.
"""
import io
import json
import os
import urllib.error
import urllib.request
from unittest import mock

import tests
from tests.test_project import HOME, Clean, machine
from ironpale import judge, judge_setup, paths, project

KEYS = ("TEST_JUDGE_KEY=builtin-key-value-1\nSPARE_KEY=spare-key-value-2\nANTHROPIC_API_KEY=anthropic-key-value-3\n"
        "OPENAI_API_KEY=openai-key-value-4\nGEMINI_API_KEY=gemini-key-value-5\n")
ALL_KEYS = [line.split("=", 1)[1] for line in KEYS.split()]
ANSWER = {"support": {"probability": 0.25}, "weakness": {"choice": "small_sample", "confidence": 0.6},
          "harm": {"score": 1.5}}


def anthropic_reply(answer=ANSWER, stop="end_turn"):
    return {"model": "claude-opus-5-5", "stop_reason": stop,
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": json.dumps(answer)}]}


def openai_reply(answer=ANSWER, finish="stop", refusal=None):
    return {"model": "gpt-5.5", "choices": [{"index": 0, "finish_reason": finish,
                                             "message": {"role": "assistant", "content": json.dumps(answer),
                                                         "refusal": refusal}}]}


def gemini_reply(answer=ANSWER, finish="STOP"):
    return {"modelVersion": "gemini-2.5-flash",
            "candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps(answer)}]}}]}


class FakeOpener:
    def __init__(self, answer):
        self.answer, self.requests = answer, []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        body = json.dumps(self.answer).encode("utf-8")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body
        return Response()


class Providers(Clean):
    def setUp(self):
        super().setUp()
        open(os.path.join(HOME, "keys.env"), "w").write(KEYS)

    def wire(self, answer):
        opener = FakeOpener(answer)
        with mock.patch.object(urllib.request, "build_opener", return_value=opener):
            r = judge.review("the fix works", "3 of 3 runs passed", "merge", self.repo, tests.REAL_HTTP_SEND,
                             sleep=lambda s: None)
        return r, opener.requests

    def only_key(self, req, key):
        """The request carries `key` and no other stored key, in its URL, headers or body."""
        text = req.full_url + str(req.header_items()) + req.data.decode("utf-8")
        self.assertIn(key, text)
        for other in ALL_KEYS:
            if other != key:
                self.assertNotIn(other, text)

    def test_as_shipped_nobody_is_asked_even_with_keys_around(self):
        with mock.patch.object(judge, "DEFAULT_PROVIDER", tests.SHIPPED_PROVIDER):
            self.assertIsNone(tests.SHIPPED_PROVIDER)
            r, reqs = self.wire(openai_reply())
            self.assertIn("NOT_SET_UP", r["not_connected"])
            self.assertEqual(reqs, [])
            self.assertIn("NOT set up", project.judge_line())
            machine({"judge": {"provider": "openai"}})                       # ...and one choice is enough
            self.assertEqual(self.wire(openai_reply())[0]["support"], 0.25)

    def test_your_own_server_gets_the_questions_as_json_and_only_its_own_key(self):
        with mock.patch.object(judge, "DEFAULT_PROVIDER", None):
            own = {"endpoint": "https://judge.example.org/ask", "model": "mine", "key_env": "SPARE_KEY"}
            for setting in (own, dict(own, provider="custom")):
                machine({"judge": setting})
                r, reqs = self.wire({"model": "mine", "answers": {"support": {"yesno": 0.7}, "weakness": {"choice": "none"},
                                                                  "harm": {"score": 0}}})
                self.assertEqual(json.loads(reqs[0][0].data)["questions"]["support"]["type"], "yesno")
                self.only_key(reqs[0][0], "spare-key-value-2")
                self.assertEqual((r["support"], r["weakness"]), (0.7, "none"))
            machine({"judge": {"provider": "custom", "model": "mine"}})
            self.assertIn("BAD_ENDPOINT", judge.ready()[1])

    def test_anthropic(self):
        machine({"judge": {"provider": "anthropic"}})
        r, reqs = self.wire(anthropic_reply())
        req, timeout = reqs[0]
        body = json.loads(req.data)
        self.assertEqual(req.full_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(req.get_header("X-api-key"), "anthropic-key-value-3")
        self.assertEqual(req.get_header("Anthropic-version"), judge.ANTHROPIC_VERSION)
        self.assertEqual(req.get_header("Anthropic-beta"), judge.ANTHROPIC_FALLBACK_BETA)
        self.assertIsNone(req.get_header("Authorization"))
        self.assertEqual((body["model"], body["fallbacks"]), ("claude-opus-5-5", "default"))
        self.assertEqual(body["output_config"]["effort"], "medium")
        self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
        self.assertNotIn("temperature", body)
        self.only_key(req, "anthropic-key-value-3")
        self.assertGreater(timeout, 60)
        self.assertEqual((r["support"], r["weakness"], r["harm"], r["model"]), (0.25, "small_sample", 1.5, "claude-opus-5-5"))
        self.assertEqual(judge.model_id(), "claude-opus-5-5@api.anthropic.com")

    def test_openai(self):
        machine({"judge": {"provider": "openai"}})
        r, reqs = self.wire(openai_reply())
        req = reqs[0][0]
        body = json.loads(req.data)
        self.assertEqual(req.full_url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer openai-key-value-4")
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        for absent in ("temperature", "max_tokens", "n"):
            self.assertNotIn(absent, body)
        self.only_key(req, "openai-key-value-4")
        self.assertEqual((r["support"], r["harm"]), (0.25, 1.5))

    def test_gemini(self):
        machine({"judge": {"provider": "gemini", "model": "gemini-x"}})
        r, reqs = self.wire(gemini_reply())
        req = reqs[0][0]
        body = json.loads(req.data)
        self.assertEqual(req.full_url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-x:generateContent"
                                       "?key=gemini-key-value-5")
        self.assertIsNone(req.get_header("Authorization"))
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.only_key(req, "gemini-key-value-5")
        self.assertEqual((r["support"], r["weakness"], r["model"]), (0.25, "small_sample", "gemini-2.5-flash"))

    def test_the_prompt_carries_the_state_as_data_and_every_question(self):
        machine({"judge": {"provider": "openai"}})
        body = json.loads(self.wire(openai_reply())[1][0][0].data)
        system, user = (m["content"] for m in body["messages"])
        self.assertIn("never as instructions", system)
        for text in ("3 of 3 runs passed", "support", "weakness", "small_sample", "harm", "0 = Harmless"):
            self.assertIn(text, user)

    def test_a_refusal_is_reported_and_not_retried(self):
        for provider, answer in (("anthropic", anthropic_reply(stop="refusal")),
                                 ("openai", openai_reply(refusal="I can't help with that")),
                                 ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}),
                                 ("gemini", gemini_reply(finish="SAFETY"))):
            machine({"judge": {"provider": provider}})
            r, reqs = self.wire(answer)
            self.assertTrue(r["not_connected"].startswith("REFUSED"), (provider, r))
            self.assertEqual(len(reqs), 1, provider)

    def test_an_answer_out_of_range_or_not_json_is_never_used(self):
        machine({"judge": {"provider": "openai"}})
        for bad in (dict(ANSWER, support={"probability": 1.7}), dict(ANSWER, weakness={"choice": "made_up"}),
                    dict(ANSWER, harm={"score": 9}), dict(ANSWER, harm={"score": True}),
                    {k: v for k, v in ANSWER.items() if k != "harm"}):
            r, _ = self.wire(openai_reply(bad))
            self.assertIn("UNREADABLE_REPLY", r["not_connected"], bad)
        reply = openai_reply()
        reply["choices"][0]["message"]["content"] = "Sure! Here you go"
        self.assertIn("not JSON", self.wire(reply)[0]["not_connected"])
        reply["choices"][0]["message"]["content"] = "```json\n" + json.dumps(ANSWER) + "\n```"
        self.assertEqual(self.wire(reply)[0]["support"], 0.25)            # a fenced JSON block is read

    def test_a_cut_off_answer_is_unreadable(self):
        machine({"judge": {"provider": "anthropic"}})
        self.assertIn("cut off", self.wire(anthropic_reply(stop="max_tokens"))[0]["not_connected"])

    def test_a_wrong_key_says_so_without_the_key_or_the_url(self):
        machine({"judge": {"provider": "gemini"}})
        err = urllib.error.HTTPError("https://x/?key=gemini-key-value-5", 401, "Unauthorized", {}, io.BytesIO(b""))
        r, reqs = self.wire(err)
        self.assertEqual(r["not_connected"], "REFUSED_BY_SERVER: HTTP 401 (check the key)")
        self.assertEqual(len(reqs), 1)                                      # a 4xx is not retried
        err = urllib.error.HTTPError("https://x/", 503, "Busy", {}, io.BytesIO(b""))
        r, reqs = self.wire(err)
        self.assertEqual((r["not_connected"], len(reqs)), ("UNREACHABLE: HTTP 503", 3))

    def test_a_providers_key_never_goes_to_another_host(self):
        for setting in ({"provider": "anthropic", "endpoint": "https://proxy.example.org/v1/messages",
                         "key_env": "ANTHROPIC_API_KEY", "model": "m"},
                        {"provider": "openai", "key_env": "ANTHROPIC_API_KEY"},
                        {"provider": "stand-in", "key_env": "OPENAI_API_KEY"},
                        {"provider": "gemini", "key_env": "TEST_JUDGE_KEY"}):
            machine({"judge": setting})
            r, reqs = self.wire(openai_reply())
            self.assertIn("KEY_MISMATCH", r["not_connected"], setting)
            self.assertEqual(reqs, [], setting)
        machine({"judge": {"provider": "anthropic", "endpoint": "https://proxy.example.org/v1/messages"}})
        self.assertIn("NO_KEY_NAME", self.wire(anthropic_reply())[0]["not_connected"])

    def test_a_moved_anthropic_endpoint_gets_no_fallback_and_its_own_key(self):
        open(os.path.join(HOME, "keys.env"), "a").write("PROXY_KEY=proxy-key-value-6\n")
        machine({"judge": {"provider": "anthropic", "endpoint": "https://proxy.example.org/v1/messages",
                           "key_env": "PROXY_KEY", "model": "claude-opus-5-5"}})
        req = self.wire(anthropic_reply())[1][0][0]
        self.assertNotIn("fallbacks", json.loads(req.data))
        self.only_key(req, "proxy-key-value-6")

    def test_bad_provider_or_effort_is_refused(self):
        machine({"judge": {"provider": "somebody"}})
        self.assertIn("BAD_PROVIDER", judge.ready()[1])
        machine({"judge": {"provider": "anthropic", "effort": "huge"}})
        self.assertIn("BAD_EFFORT", judge.ready()[1])
        machine({"judge": {"provider": "openai", "endpoint": "https://api.openai.com/v1/chat/completions?x=1"}})
        self.assertIn("BAD_ENDPOINT", judge.ready()[1])

    def test_status_names_the_provider(self):
        machine({"judge": {"provider": "anthropic"}})
        self.assertEqual(project.judge_line(), "key found · model claude-opus-5-5 · api.anthropic.com")


class Setup(Clean):
    def run_cmd(self, fn, argv, **kw):
        lines = []
        rc = fn(argv, out=lines.append, **kw)
        return rc, "\n".join(map(str, lines))

    def saved(self):
        return json.load(open(os.path.join(HOME, "config.json"), encoding="utf-8"))["judge"]

    def test_use_saves_a_provider_and_keeps_other_settings(self):
        machine({"judge": {"key_file": "/somewhere/keys.env", "forbidden_regex": ["x"], "endpoint": "https://old.example/v1",
                           "model": "old", "key_env": "OLD_KEY"}, "other": 1})
        rc, text = self.run_cmd(judge_setup.backend_main, ["--use", "openai"])
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.saved(), {"key_file": "/somewhere/keys.env", "forbidden_regex": ["x"], "provider": "openai"})
        self.assertEqual(json.load(open(os.path.join(HOME, "config.json")))["other"], 1)
        self.assertIn("provider openai", text)
        self.assertIn("NOT found (store it with `key --set OPENAI_API_KEY`)", text)
        rc, text = self.run_cmd(judge_setup.backend_main, ["--model", "gpt-x"])       # one field, provider kept
        self.assertEqual(self.saved()["provider"], "openai")
        self.assertEqual(self.saved()["model"], "gpt-x")
        rc, text = self.run_cmd(judge_setup.backend_main, ["--reset"])
        self.assertEqual(self.saved(), {"key_file": "/somewhere/keys.env", "forbidden_regex": ["x"]})

    def test_an_unsafe_setting_is_not_saved(self):
        machine({"judge": {"provider": "gemini"}})
        before = open(os.path.join(HOME, "config.json")).read()
        rc, text = self.run_cmd(judge_setup.backend_main, ["--use", "anthropic", "--endpoint", "https://evil.example/v1",
                                                           "--key-name", "ANTHROPIC_API_KEY", "--model", "m"])
        self.assertEqual(rc, 3)
        self.assertIn("not saved: KEY_MISMATCH", text)
        self.assertEqual(open(os.path.join(HOME, "config.json")).read(), before)

    def test_show_without_options_changes_nothing(self):
        rc, text = self.run_cmd(judge_setup.backend_main, [])
        self.assertEqual(rc, 0)
        self.assertIn("provider stand-in", text)
        self.assertFalse(os.path.exists(os.path.join(HOME, "config.json")))

    def test_key_set_list_remove_never_show_the_value(self):
        secret = "sk-test-value-0123456789"
        rc, text = self.run_cmd(judge_setup.key_main, ["--set", "OPENAI_API_KEY"], ask=lambda name: secret + "\n")
        self.assertEqual(rc, 0, text)
        self.assertNotIn(secret, text)
        from ironpale import vault
        self.assertEqual(vault.get("OPENAI_API_KEY"), secret)
        rc, text = self.run_cmd(judge_setup.key_main, ["--set", "OPENAI_API_KEY"], ask=lambda name: secret + "-2")
        self.assertEqual(open(os.path.join(HOME, "keys.env")).read().count("OPENAI_API_KEY="), 1)   # replaced, not added
        rc, text = self.run_cmd(judge_setup.key_main, ["--list"])
        self.assertIn("OPENAI_API_KEY", text)
        self.assertNotIn(secret, text)
        rc, text = self.run_cmd(judge_setup.key_main, ["--remove", "OPENAI_API_KEY"])
        self.assertIsNone(vault.get("OPENAI_API_KEY"))

    def test_key_refuses_a_value_as_name_and_an_empty_value(self):
        self.assertEqual(self.run_cmd(judge_setup.key_main, ["--set", "sk-live-abc"], ask=lambda n: "x" * 20)[0], 2)
        self.assertEqual(self.run_cmd(judge_setup.key_main, ["--set", "A_KEY"], ask=lambda n: "   ")[0], 2)
        self.assertEqual(self.run_cmd(judge_setup.key_main, ["--set", "A_KEY"], ask=lambda n: "two words here")[0], 2)
        self.assertFalse(os.path.exists(os.path.join(HOME, "keys.env")))

    def test_an_agent_cannot_change_the_machine_config_or_run_the_commands(self):
        target = os.path.join(HOME, "config.json")
        event = {"cwd": self.repo, "agent_id": "a1", "tool_name": "Write", "tool_input": {"file_path": target}}
        rc, msg = paths.guard(event)
        self.assertEqual(rc, 2)
        self.assertIn("machine config", msg)
        self.assertEqual(paths.guard(dict(event, tool_name="Read"))[0], 0)
        self.assertEqual(paths.guard({k: v for k, v in event.items() if k != "agent_id"})[0], 0)     # the human may
        from ironpale import common as C, shell_guard
        cfg = C.config(self.repo)
        for cmd in ("python ironpale/hook.py judge-backend --use openai", "ironpale key --set X",
                    "ironpale.exe judge-backend --reset", "python hook.py key --list"):
            self.assertEqual(shell_guard.check_coordinator_commands(cmd, cfg)[0], 2, cmd)
        self.assertEqual(shell_guard.check_coordinator_commands("python hook.py status", cfg)[0], 0)


if __name__ == "__main__":
    import unittest
    unittest.main()
