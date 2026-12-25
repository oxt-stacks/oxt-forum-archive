"""Tests for the uptime check (check_forum.py). No network: the pages
are the real guest pages in fixtures/ and small made-up failures."""

import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import check_forum  # noqa: E402
from forum import Answer, Refused  # noqa: E402

BASE = "https://openxtalk.org/forum/"


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


INDEX = fixture("index.html")
TOPIC = fixture("viewtopic-1665.html")
BOT_PAGE = "<html><title>One moment, please...</title>Please wait while your request is being verified...</html>"
CF_ERROR = '<html><div id="cf-error-details">Error 525</div></html>'


class Judge(unittest.TestCase):
    def test_real_pages_pass(self):
        self.assertIsNone(check_forum.judge(200, INDEX))
        self.assertIsNone(check_forum.judge(200, TOPIC))

    def test_failures_named(self):
        self.assertEqual(check_forum.judge(503, ""), "HTTP 503")
        self.assertIn("One moment", check_forum.judge(200, BOT_PAGE))
        self.assertIn("cf-error-details", check_forum.judge(200, CF_ERROR))
        self.assertIn("not a forum page", check_forum.judge(200, "<html>hello</html>"))
        self.assertIn("General Error", check_forum.judge(200, '<html><title>General Error</title><div id="phpbb">OpenXTalk Forums'))


class FakeClient:
    """Answers as forum.Client does: with the forum's answer, or Refused."""
    base = BASE

    def __init__(self, answers):
        self.answers = answers
        self.count = 0

    def get(self, path):
        tries, answer = self.answers[path]
        self.count += tries
        if isinstance(answer, Exception):
            raise answer
        return Answer(BASE + path, 200, {}, answer.encode())


class Check(unittest.TestCase):
    def test_up(self):
        up, lines = check_forum.check(FakeClient({"index.php": (1, INDEX), "viewtopic.php?t=1665": (4, TOPIC)}))
        self.assertTrue(up)
        self.assertRegex(lines[0], r"^index: up \(\d+ ms, try 1\)$")
        self.assertRegex(lines[1], r"^topic: up \(\d+ ms, try 4\)$")

    def test_down_after_every_try(self):
        said = Refused("u", "HTTP 403, and not from the forum", "whatever a page @somebody wrote")
        up, lines = check_forum.check(FakeClient({"index.php": (1, INDEX), "viewtopic.php?t=1665": (5, said)}))
        self.assertFalse(up)
        self.assertEqual(lines[1], "topic: DOWN, HTTP 403, and not from the forum (5 tries) "
                                   "https://openxtalk.org/forum/viewtopic.php?t=1665")

    def test_a_page_that_is_not_as_expected(self):
        up, lines = check_forum.check(FakeClient({"index.php": (1, "<html><title>General Error</title>")}))
        self.assertFalse(up)
        self.assertIn("index: DOWN, served", lines[0])

    def test_github_output(self):
        down = "index: DOWN, HTTP 500 (5 tries) x"
        with tempfile.TemporaryDirectory() as d, mock.patch.object(check_forum, "check") as check:
            for up, text in ((False, "up=no\nreason=%s\n" % down), (True, "up=yes\nreason=up\n")):
                check.return_value = (up, [down if not up else "index: up (9 ms, try 1)"])
                out = os.path.join(d, str(up))
                self.assertEqual(check_forum.main(["--github-output", out]), 0 if up else 1)
                with open(out, encoding="utf-8") as f:
                    self.assertEqual(f.read(), text)


if __name__ == "__main__":
    unittest.main()
