"""Tests for the uptime check (check_forum.py). No network: the pages
are the real guest pages in fixtures/ and small made-up failures."""

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import check_forum  # noqa: E402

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


class Check(unittest.TestCase):
    def run_check(self, answers):
        calls = []

        def fetch(url):
            calls.append(url)
            return answers[url].pop(0)

        up, lines = check_forum.check(BASE, fetch=fetch, tries=3, wait=0, sleep=lambda s: None)
        return up, lines, calls

    def test_up(self):
        up, lines, calls = self.run_check({
            BASE + "index.php": [(200, INDEX)],
            BASE + "viewtopic.php?t=1665": [(200, TOPIC)],
        })
        self.assertTrue(up)
        self.assertEqual(len(calls), 2)

    def test_one_bad_try_is_not_an_outage(self):
        up, lines, _ = self.run_check({
            BASE + "index.php": [(200, BOT_PAGE), (200, INDEX)],
            BASE + "viewtopic.php?t=1665": [(525, ""), (200, TOPIC)],
        })
        self.assertTrue(up)
        self.assertIn("try 2", lines[0])

    def test_down_after_every_try(self):
        up, lines, calls = self.run_check({
            BASE + "index.php": [(200, INDEX)],
            BASE + "viewtopic.php?t=1665": [(525, "")] * 3,
        })
        self.assertFalse(up)
        self.assertEqual(len(calls), 4)
        self.assertIn("topic: DOWN, HTTP 525 (3 tries)", lines[1])

    def test_github_output(self):
        orig = check_forum.check
        check_forum.check = lambda base: (False, ["index: DOWN, HTTP 500 (3 tries) x"])
        try:
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, "out")
                self.assertEqual(check_forum.main(["--github-output", out]), 1)
                with open(out, encoding="utf-8") as f:
                    text = f.read()
        finally:
            check_forum.check = orig
        self.assertIn("up=no\n", text)
        self.assertIn("reason=index: DOWN, HTTP 500", text)


if __name__ == "__main__":
    unittest.main()
