"""Tests for asking the forum (forum.py). A small server on this machine
stands in for the forum's host: as the real one does, it judges each
connection once and answers every request on it the same way."""

import http.client
import http.server
import os
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import forum  # noqa: E402

PAGE = '<html><body id="phpbb">OpenXTalk Forums %s</body></html>'
# As the host sent it on 2026-12-25, without its pictures and scripts.
WAITING = ('<!DOCTYPE html><html lang="en"><head><script>setTimeout(function(){ window.location.reload(); }, 5000)'
           '</script><title>One moment, please...</title></head><body>'
           '<h1>Please wait while your request is being verified...</h1></body></html>')
FORBIDDEN = "<html><head><title>403 Forbidden</title></head><body><h1>403 Forbidden</h1><hr>nginx/1.31.9</body></html>"


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "cloudflare", ""

    def setup(self):
        super().setup()
        self.server.connections += 1
        self.verdict = self.server.verdicts.pop(0) if self.server.verdicts else self.server.otherwise

    def do_GET(self):
        self.server.asked.append(self.path)
        status, kind, body, extra = 200, "text/html; charset=UTF-8", PAGE % self.path, {}
        if self.verdict == "waiting":
            body = WAITING
        elif self.verdict == "forbidden":
            status, body = 403, FORBIDDEN
        elif self.path in self.server.pages:
            status, kind, body, extra = self.server.pages[self.path]
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        for name, value in extra.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)
        if self.verdict == "closes":
            self.close_connection = True  # without having said so

    def log_message(self, *args):
        pass


class AskTheForum(unittest.TestCase):
    def setUp(self):
        self.host = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host.verdicts, self.host.otherwise = [], "forum"
        self.host.pages, self.host.asked, self.host.connections = {}, [], 0
        threading.Thread(target=self.host.serve_forever, args=(0.01,), daemon=True).start()
        self.slept, self.names = [], []

        def connect(netloc):
            self.names.append(netloc)
            return http.client.HTTPConnection("127.0.0.1", self.host.server_port, timeout=10)

        self.client = forum.Client(0, connect=connect, sleep=self.slept.append)
        self.addCleanup(self.host.server_close)
        self.addCleanup(self.host.shutdown)
        self.addCleanup(self.client.close)

    def test_one_connection_serves_every_request(self):
        for i in range(4):
            self.assertIn(f"viewtopic.php?t={i}", self.client.get(f"viewtopic.php?t={i}").body.decode())
        self.assertEqual((self.host.connections, self.client.count, self.slept), (1, 4, []))
        self.assertEqual(self.host.asked[0], "/forum/viewtopic.php?t=0")

    def test_the_waiting_page_is_asked_past_on_a_new_connection(self):
        self.host.verdicts = ["waiting", "waiting", "waiting", "forum"]
        self.assertIn("index.php", self.client.get("index.php").body.decode())
        self.assertEqual((self.host.connections, self.slept), (4, [5, 5, 5]))
        # The connection that reached the forum is the one that is kept.
        self.client.get("viewforum.php?f=2")
        self.client.get("viewforum.php?f=3")
        self.assertEqual((self.host.connections, self.client.waiting), (4, 3))

    def test_nothing_but_the_waiting_page(self):
        self.host.otherwise = "waiting"
        with self.assertRaises(forum.Refused) as e:
            self.client.get("index.php")
        self.assertEqual(e.exception.why, forum.WAITING)
        self.assertEqual(self.host.connections, forum.Client.WAITING_TRIES)
        self.assertIn("index.php: the host's waiting page: 40 times", str(e.exception))

    def test_a_block_says_who_and_why(self):
        # The second run on GitHub got a bare "HTTP Error 403" for index.php.
        self.host.otherwise = "forbidden"
        with self.assertRaises(forum.Refused) as e:
            self.client.get("index.php")
        self.assertEqual(e.exception.why, "HTTP 403, and not from the forum")
        self.assertIn("server 'cloudflare", str(e.exception))
        self.assertIn("403 Forbidden nginx/1.31.9", str(e.exception))
        self.assertEqual((self.host.connections, self.slept), (5, [10, 20, 30, 40]))

    def test_a_connection_closed_in_the_meantime_is_no_failure(self):
        self.host.verdicts = ["closes", "closes"]
        for i in range(3):
            self.assertEqual(self.client.get(f"viewtopic.php?t={i}").status, 200)
        self.assertEqual((self.host.connections, self.slept), (3, []))

    def test_nothing_answers(self):
        self.host.shutdown()
        self.host.server_close()
        with self.assertRaises(forum.Refused) as e:
            self.client.get("index.php")
        self.assertEqual(e.exception.why, "ConnectionRefusedError")
        self.assertEqual(self.slept, [10, 20, 30, 40])

    def test_the_forums_own_no_is_an_answer(self):
        self.host.pages = {"/forum/viewtopic.php?t=9": (404, "text/html", PAGE % "The requested topic does not exist.", {})}
        self.assertEqual(self.client.get("viewtopic.php?t=9").status, 404)
        self.assertEqual(self.host.connections, 1)

    def test_a_disabled_board_is_not_an_answer(self):
        self.host.pages = {"/forum/index.php": (503, "text/html", PAGE % "Sorry, the board is unavailable.", {})}
        with self.assertRaises(forum.Refused) as e:
            self.client.get("index.php")
        self.assertIn("HTTP 503", str(e.exception))

    def test_files_and_pictures(self):
        self.host.pages = {
            "/forum/download/file.php?id=1": (200, "image/png", b"\x89PNG <title>One moment, please", {}),
            "/images/gone.png": (404, "text/html", "<html>Page not found</html>", {}),
            "/forum/old.php": (302, "text/html", "", {"Location": "/forum/new.php"}),
        }
        self.assertEqual(self.client.get("download/file.php?id=1").body[:4], b"\x89PNG")
        gone = self.client.get("http://www.openxtalk.org/images/gone.png", pages_only=False)
        self.assertEqual(gone.status, 404)  # the site's own page, not the forum's
        self.assertIn("/forum/new.php", self.client.get("old.php").body.decode())
        self.assertIn("/forum/a%20b.png?x=1&y=%C3%A9", self.client.get("a b.png?x=1&y=\u00e9").body.decode())
        self.assertEqual(self.names, ["openxtalk.org", "www.openxtalk.org"])
        self.assertEqual(self.slept, [])

    def test_a_post_may_quote_the_waiting_page(self):
        page = PAGE % "<code>&lt;title&gt;</code><title>One moment, please...</title>"
        self.assertIsNone(forum.not_the_forum(200, {"Content-Type": "text/html"}, page.encode()))

    def test_anybody_elses_page_is_not_the_forums(self):
        page = b"<html><style>a{}</style><script>b()</script><b>Fatal error</b>: memory</html>"
        self.assertEqual(forum.not_the_forum(200, {"Content-Type": "text/html"}, page),
                         "HTTP 200, and not from the forum")
        self.assertEqual(forum.words_of(page), "'Fatal error : memory'")


class TellGithub(unittest.TestCase):
    def test_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "out")
            forum.tell_github(path, due="yes", why="two\nlines")
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "due=yes\nwhy=two lines\n")
        forum.tell_github(None, due="yes")  # not in a workflow: nothing to tell


if __name__ == "__main__":
    unittest.main()
