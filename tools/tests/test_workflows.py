"""Tests for the scripts inside the workflows that matter most when
something is wrong, so are seldom run: the alarms of watch.yml. They run
with bash and a stand-in for GitHub's `gh`."""

import os
import re
import subprocess
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOWS = os.path.join(os.path.dirname(os.path.dirname(HERE)), ".github", "workflows")

GH = """#!/bin/bash
case "$2 $*" in
  list*"The forum is down"*) echo "$DOWN_ISSUE";;
  list*"The forum's archive is behind"*) echo "$LATE_ISSUE";;
  create*) { echo "create $6"; cat body.md; } >> "$SAID";;
  close*) echo "close $3 $7" >> "$SAID";;
esac
"""


def workflow(name):
    with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as f:
        return f.read()


def script(text, step):
    """The `run: |` block of the step of that name."""
    m = re.search(r"- name: " + re.escape(step) + r"\n.*?\n( +)run: \|\n((?:\1  .*\n|\n)+)", text, re.S)
    return textwrap.dedent(m.group(2))


class Alarms(unittest.TestCase):
    def tell(self, **env):
        with tempfile.TemporaryDirectory() as d:
            said = os.path.join(d, "said")
            open(said, "w").close()
            with open(os.path.join(d, "gh"), "w", encoding="utf-8") as f:
                f.write(GH)
            os.chmod(os.path.join(d, "gh"), 0o755)
            done = subprocess.run(
                ["bash", "-e", "-c", script(workflow("watch.yml"), "Open, or close, the issues")], cwd=d,
                env={"PATH": d + os.pathsep + os.environ["PATH"], "SAID": said, "GITHUB_SERVER_URL": "https://github.com",
                     "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7", "REASON": "", "DOWN_ISSUE": "", "LATE_ISSUE": "",
                     **env}, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.stderr, "")
            with open(said, encoding="utf-8") as f:
                return done.returncode, f.read()

    def test_nothing_to_say(self):
        self.assertEqual(self.tell(UP="yes", LATE="no"), (0, ""))
        # Still wrong, and said already.
        self.assertEqual(self.tell(UP="no", LATE="yes", DOWN_ISSUE="6", LATE_ISSUE="9"), (1, ""))

    def test_the_forum_goes_down(self):
        status, said = self.tell(UP="no", LATE="no", REASON="index: DOWN, HTTP 503 (5 tries)")
        self.assertEqual(status, 1)
        self.assertTrue(said.startswith("create The forum is down\n"), said)
        self.assertIn("index: DOWN, HTTP 503 (5 tries)\n", said)
        self.assertNotIn("behind", said)
        self.assertIn("the check did not finish", self.tell(UP="", LATE="no")[1])

    def test_the_archive_falls_behind(self):
        status, said = self.tell(UP="yes", LATE="yes")
        self.assertEqual(status, 0)
        self.assertTrue(said.startswith("create The forum's archive is behind\n"), said)
        self.assertIn("more than two days old", said)

    def test_all_is_well_again(self):
        status, said = self.tell(UP="yes", LATE="no", DOWN_ISSUE="6", LATE_ISSUE="9")
        self.assertEqual(status, 0)
        self.assertRegex(said, r"\Aclose 6 The forum is answering again .*\nclose 9 The archive is up to date again .*\n\Z")


class AnotherMachine(unittest.TestCase):
    def test_each_carries_on_from_the_one_before(self):
        text = workflow("archive.yml")
        for n, before in ((2, "archive"), (3, "archive-2"), (4, "archive-3")):
            job = re.search(rf"\n  archive-{n}:\n(.*?)\n\n", text, re.S).group(1)
            self.assertIn(f"needs: {before}\n", job)
            self.assertIn(f"if: needs.{before}.outputs.refused == 'yes'\n", job)
            self.assertIn("steps: *steps", job)


if __name__ == "__main__":
    unittest.main()
