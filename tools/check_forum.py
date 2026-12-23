"""Is the forum up? Used by watch.yml every 15 minutes.

A check passes when the forum's index and one topic both come back as
real forum pages: HTTP 200, the forum's own markup, and not a host's
"please wait" bot page or a Cloudflare error page. A page that fails is
tried again (three tries, 20 seconds apart), because one dropped request
is not an outage.

Prints one line per page and exits 0 when the forum is up, 1 when it is
down. With --github-output it also writes `up=yes|no` and a one-line
`reason` for the workflow.
"""

import argparse
import sys
import time
import urllib.error
import urllib.request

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


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:  # timeouts, refused connections, TLS errors
        return "no answer (%s)" % e.__class__.__name__, ""


def check(base, fetch=fetch, tries=3, wait=20, sleep=time.sleep):
    """Return (up, lines). A page is down only if every try fails."""
    lines, up = [], True
    for name, path in PAGES:
        url = base + path
        why = None
        for attempt in range(1, tries + 1):
            started = time.monotonic()
            status, body = fetch(url)
            why = judge(status, body)
            ms = int((time.monotonic() - started) * 1000)
            if why is None:
                lines.append("%s: up (%d ms, try %d)" % (name, ms, attempt))
                break
            if attempt < tries:
                sleep(wait)
        if why is not None:
            up = False
            lines.append("%s: DOWN, %s (%d tries) %s" % (name, why, tries, url))
    return up, lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="https://openxtalk.org/forum/")
    ap.add_argument("--github-output")
    args = ap.parse_args(argv)
    up, lines = check(args.base)
    for line in lines:
        print(line)
    if args.github_output:
        reason = "; ".join(l for l in lines if "DOWN" in l) or "up"
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write("up=%s\n" % ("yes" if up else "no"))
            f.write("reason=%s\n" % reason.replace("\n", " "))
    return 0 if up else 1


if __name__ == "__main__":
    sys.exit(main())
