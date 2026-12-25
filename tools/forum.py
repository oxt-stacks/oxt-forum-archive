"""Ask the forum for its pages and files, and tell its answers from its host's.

The forum's host answers some requests itself, in the forum's place: with
a page that says "One moment, please...", sent as if all were well, or
with a bare "403 Forbidden". It judges by the address that a request
reaches it from. That is one of Cloudflare's, shared by everyone who comes
the same way, and it stays the same while a connection is open: one
connection is given the forum's page every time, the next one the host's
page every time. (Measured on 2026-12-25, when at times two of three new
connections were given the host's page. The archive's daily runs from
2026-12-21 on had all stopped at one or the other.)

So one connection is kept for all requests. When the host answers on it,
it is closed, and the request is made again on a new one after the five
seconds that the host's own page waits before it asks again.
"""

import http.client
import os
import re
import sys
import time
import urllib.request
from collections import namedtuple
from urllib.parse import quote, urljoin, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phpbb  # noqa: E402

BASE = "https://openxtalk.org/forum/"
USER_AGENT = "oxt-forum-archive/1.0 (+https://github.com/oxt-stacks/oxt-forum-archive)"

WAITING = "the host's waiting page"
REDIRECTS = (301, 302, 303, 307, 308)

Answer = namedtuple("Answer", "url status headers body")


class Refused(Exception):
    """The forum did not answer, however often it was asked: its host did, or
    nothing. Another machine, or a later day, may have better luck.

    `why` is in this program's own words. What the answer itself said, which
    can be anybody's words, is only in the message."""

    def __init__(self, url, why, said=""):
        super().__init__(f"{url}: {why}" + (f": {said}" if said else ""))
        self.why = why


def is_html(headers):
    return headers.get("Content-Type", "").lower().startswith("text/html")


def words_of(body):
    """The first words of an HTML page, without its scripts and styles."""
    page = body.decode("utf-8", "replace")
    return repr(phpbb.text_of(re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I))[:300])


def not_the_forum(status, headers, body, pages_only=True):
    """Why this is not the forum's answer, or None if it is.

    Every page of the forum's software says id="phpbb", and it sends no
    attached file as HTML. So any other HTML is somebody else's, whatever
    its status says. With pages_only=False only the waiting page is: a
    picture may be asked for on the site around the forum."""
    forums_page = is_html(headers) and b'id="phpbb"' in body
    if is_html(headers) and b"<title>One moment, please" in body and not forums_page:
        return WAITING
    if status == 429 or status >= 500:
        return f"HTTP {status}"
    if pages_only and not forums_page and (is_html(headers) or status in (401, 403)):
        return f"HTTP {status}, and not from the forum"
    return None


def connect(netloc):
    """A connection to `netloc`, through the proxy that the environment names, if any."""
    proxy = urllib.request.getproxies().get("https")
    if proxy and not urllib.request.proxy_bypass(netloc):
        at = urlsplit(proxy)
        connection = http.client.HTTPSConnection(at.hostname, at.port, timeout=120)
        connection.set_tunnel(netloc)
        return connection
    return http.client.HTTPSConnection(netloc, timeout=120)


class Client:
    WAITING_TRIES, WAITING_PAUSE = 40, 5
    TRIES, PAUSE = 5, 10  # then twice, three times, ... as long

    def __init__(self, delay, base=BASE, agent=USER_AGENT, connect=connect, sleep=time.sleep):
        self.delay, self.base, self.agent = delay, base, agent
        self._connect, self._sleep = connect, sleep
        self._open = {}
        self._last = 0.0
        self.count = 0    # requests made
        self.waiting = 0  # of which the host answered with its waiting page

    def close(self):
        for connection in self._open.values():
            connection.close()
        self._open = {}

    def get(self, path, pages_only=True):
        """The forum's answer to `path` (or to a whole address), whatever it
        says: a page of the forum's own, or a file. Raises Refused when the
        forum itself does not answer."""
        url = urljoin(self.base, path)
        waited = failed = 0
        while True:
            try:
                answer = self._follow(url)
                why = not_the_forum(answer.status, answer.headers, answer.body, pages_only)
                if why is None:
                    return answer
                said = f"server {answer.headers.get('Server', '?')!r} says {words_of(answer.body)}"
            except (OSError, http.client.HTTPException) as e:
                why, said = e.__class__.__name__, str(e)
            self.close()
            if why == WAITING:
                self.waiting += 1
                waited += 1
                if waited == self.WAITING_TRIES:
                    raise Refused(url, WAITING, f"{waited} times")
                self._sleep(self.WAITING_PAUSE)
            else:
                failed += 1
                refused = Refused(url, why, said)
                print(f"  try {failed} of {self.TRIES}, {refused}", file=sys.stderr)
                if failed == self.TRIES:
                    raise refused
                self._sleep(self.PAUSE * failed)

    def _follow(self, url):
        for _ in range(6):
            answer = self._ask(url)
            if answer.status not in REDIRECTS or not answer.headers.get("Location"):
                return answer
            url = urljoin(url, answer.headers["Location"])
        raise http.client.HTTPException("sent from page to page")

    def _ask(self, url):
        wait = self._last + self.delay - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last = time.monotonic()
        self.count += 1
        at = urlsplit(url)  # http is asked as https: the whole site has it
        # As a browser does: a post can name a picture with a space in it.
        target = quote((at.path or "/") + ("?" + at.query if at.query else ""), safe="%/:=&?~+!$,;'@()*[]")
        kept = self._open.get(at.netloc)
        connection = kept or self._open.setdefault(at.netloc, self._connect(at.netloc))
        try:
            connection.request("GET", target, headers={"User-Agent": self.agent})
            r = connection.getresponse()
            return Answer(url, r.status, r.headers, r.read())
        except (OSError, http.client.HTTPException):
            self._open.pop(at.netloc).close()
            if not kept:
                raise
        # A kept connection that the server had closed since: not a failure.
        return self._ask(url)


def tell_github(path, **values):
    """Set a workflow step's outputs, when the workflow gave a file for them."""
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for name, value in values.items():
                f.write("%s=%s\n" % (name, str(value).replace("\n", " ")))
