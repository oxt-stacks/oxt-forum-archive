"""Is the forum up? Used by watch.yml every 15 minutes.

A check passes when the forum's index and one topic both come back as
real forum pages: HTTP 200, the forum's own markup, and not a host's
"please wait" bot page or a Cloudflare error page. A page that fails is
asked for again (forum.py: past the host's waiting page for some minutes,
and five times after any other failure), because one dropped request is
not an outage.

Prints one line per page and exits 0 when the forum is up, 1 when it is
down. With --github-output it also writes `up=yes|no` and a one-line
`reason` for the workflow.
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from forum import BASE, Client, Refused, tell_github  # noqa: E402

USER_AGENT = "oxt-forum-archive uptime check (+https://github.com/oxt-stacks/oxt-forum-archive)"

PAGES = [
    ("index", "index.php"),
    # An old, stable topic: if it ever disappears the check says so by
    # name and the page can be changed here.
    ("topic", "viewtopic.php?t=1665"),
]

# Text that only a real phpBB page of this forum has.
MUST_HAVE = ('id="phpbb"', "OpenXTalk Forums")

# Pages a host or CDN serves in place of the forum.
NOT_THE_FORUM = (
    "One moment, please",
    "Please wait while your request is being verified",
    "cf-error-details",
    "<title>General Error",
    "The board is currently disabled",
)


def judge(status, body):
    """Return None when (status, body) is a real forum page, else why not."""
    if status != 200:
        return "HTTP %s" % status
    for text in NOT_THE_FORUM:
        if text in body:
            return 'served "%s" instead of the forum' % text
    for text in MUST_HAVE:
        if text not in body:
            return "not a forum page (no %s)" % text
    return None


def check(client):
    """Return (up, lines). The first page that is down ends the check."""
    lines = []
    for name, path in PAGES:
        started, before = time.monotonic(), client.count
        try:
            answer = client.get(path)
            why = judge(answer.status, answer.body.decode("utf-8", "replace"))
        except Refused as e:
            why = e.why
        tries = client.count - before
        if why is not None:
            lines.append("%s: DOWN, %s (%d tries) %s" % (name, why, tries, client.base + path))
            return False, lines
        lines.append("%s: up (%d ms, try %d)" % (name, (time.monotonic() - started) * 1000, tries))
    return True, lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--github-output")
    args = ap.parse_args(argv)
    up, lines = check(Client(0, base=args.base, agent=USER_AGENT))
    for line in lines:
        print(line)
    tell_github(args.github_output, up="yes" if up else "no", reason=lines[-1] if not up else "up")
    return 0 if up else 1


if __name__ == "__main__":
    sys.exit(main())
