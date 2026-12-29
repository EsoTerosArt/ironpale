"""A bound agent does not pull a huge file whole into its context: with `agent_read_limit_kb` set, a sub-agent's Read of
a whole file over the limit is refused with the ways in. Each refusal comes with the calls that must still pass."""
import json
import os
import subprocess
import sys
import unittest

from tests.test_ironpale import HOOK, RepoCase, write
from ironpale import common as C
from ironpale import paths

LIMIT_KB = 1


class ReadLimit(RepoCase):
    def setUp(self):
        super().setUp()
        write(self.repo, C.CONFIG, json.dumps({"agent_read_limit_kb": LIMIT_KB}))
        self.big = self.sized("big.log", LIMIT_KB * 1024 + 1)

    def sized(self, name, size):
        path = os.path.join(self.repo, name)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        return path

    def read(self, path, agent=True, tool="Read", **extra):
        data = {"cwd": self.repo, "tool_name": tool, "tool_input": dict({"file_path": path}, **extra)}
        if agent:
            data["agent_id"] = "a1"
        return paths.guard(data)

    def test_a_sub_agent_whole_read_over_the_limit_is_refused_with_the_ways_in(self):
        rc, msg = self.read(self.big)
        self.assertEqual(rc, 2)
        self.assertIn("PATH_READ_LIMIT", msg)
        self.assertIn("big.log", msg)
        self.assertIn(str(LIMIT_KB * 1024 + 1), msg)          # the file's size
        for way in ("offset", "limit", "Grep", "hook.py search"):
            self.assertIn(way, msg)

    def test_the_boundary_at_the_limit_passes_one_byte_over_does_not(self):
        at = self.sized("at.txt", LIMIT_KB * 1024)
        self.assertEqual(self.read(at), (0, ""))
        self.assertEqual(self.read(self.sized("over.txt", LIMIT_KB * 1024 + 1))[0], 2)

    def test_the_main_session_is_never_refused(self):
        self.assertEqual(self.read(self.big, agent=False), (0, ""))

    def test_a_read_with_offset_or_limit_is_not_refused(self):
        self.assertEqual(self.read(self.big, offset=1)[0], 0)
        self.assertEqual(self.read(self.big, limit=50)[0], 0)
        self.assertEqual(self.read(self.big, offset=0, limit=10)[0], 0)

    def test_a_missing_file_is_not_refused(self):
        self.assertEqual(self.read(os.path.join(self.repo, "nope.txt")), (0, ""))

    def test_images_pdf_and_notebooks_are_left_to_read(self):
        for name in ("shot.png", "photo.JPG", "photo.jpeg", "anim.gif", "pic.webp", "doc.pdf", "nb.ipynb"):
            self.assertEqual(self.read(self.sized(name, LIMIT_KB * 1024 * 5))[0], 0, name)

    def test_the_envelope_is_never_refused(self):
        write(self.repo, C.ENVELOPE, json.dumps({"ticket": "T-1", "objective": "y" * (LIMIT_KB * 1024 * 3)}))
        self.assertEqual(self.read(os.path.join(self.repo, C.ENVELOPE))[0], 0)

    def test_off_by_default(self):
        write(self.repo, C.CONFIG, "{}")
        self.assertEqual(C.DEFAULTS["agent_read_limit_kb"], 0)
        self.assertEqual(self.read(self.sized("huge.txt", 200 * 1024)), (0, ""))

    def test_writes_are_not_read_limited(self):
        self.assertEqual(self.read(self.big, tool="Edit", old_string="x", new_string="y")[0], 0)

    def test_earlier_rules_keep_their_order(self):
        rc, msg = self.read(self.sized("keys.env", LIMIT_KB * 1024 * 4))
        self.assertEqual(rc, 2)
        self.assertIn("PATH_SECRET", msg)                     # a secret stays a secret, whatever its size

    def test_a_relative_path_is_measured_from_the_working_folder(self):
        self.assertEqual(self.read("big.log")[0], 2)

    def test_the_key_is_known_to_validate(self):
        self.assertEqual([p for p in C.config_problems(self.repo) if "agent_read_limit_kb" in p["path"]], [])

    def test_the_real_entry_point_blocks_with_exit_2(self):
        data = {"cwd": self.repo, "agent_id": "a1", "tool_name": "Read", "tool_input": {"file_path": self.big}}
        r = subprocess.run([sys.executable, "-I", "-B", HOOK, "path-guard"], input=json.dumps(data),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=self.repo)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("PATH_READ_LIMIT", r.stderr)


if __name__ == "__main__":
    unittest.main()
