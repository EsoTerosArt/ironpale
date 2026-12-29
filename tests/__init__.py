"""Tests never read the real machine-level config or key: point IRONPALE_HOME at a throwaway directory first."""
import sys
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__))))
import os
import tempfile

os.environ.setdefault("IRONPALE_HOME", tempfile.mkdtemp(prefix="ip_home_"))
for _name in ("TEST_JUDGE_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_name, None)          # a key set on this machine must not reach a test


def _no_network(body, secret, timeout=10.0):
    raise AssertionError("a test tried to reach the Judge over the network; pass a fake `send` instead")


import ironpale.judge as _judge  # noqa: E402

REAL_HTTP_SEND = _judge.http_send      # for tests of the function itself, run against a fake opener (no network)
_judge.http_send = _no_network

# The Judge ships with no provider chosen. Tests of everything around it get a stand-in that is already chosen.
JUDGE_ENDPOINT, JUDGE_MODEL = "https://judge.test/v1/ask", "test-1"
JUDGE_ID = JUDGE_MODEL + "@judge.test"          # what calibration is kept under
SHIPPED_PROVIDER = _judge.DEFAULT_PROVIDER
_judge.PROVIDERS["stand-in"] = {"wire": "typed", "endpoint": JUDGE_ENDPOINT, "model": JUDGE_MODEL, "key_env": "TEST_JUDGE_KEY"}
_judge.DEFAULT_PROVIDER = "stand-in"

# Most tests hand tickets off to exercise something else; they predate `min_accept`. Its own tests (test_fixes) put
# the shipped default back.
import ironpale.common as _common  # noqa: E402

SHIPPED_MIN_ACCEPT = _common.DEFAULTS["min_accept"]
_common.DEFAULTS["min_accept"] = 0

# Tests must not write into whatever repository they are run from (hooks fall back to the current directory).
os.chdir(os.environ["IRONPALE_HOME"])
