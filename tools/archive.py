"""Bring data/ up to date with the forum.

    python3 tools/archive.py [--data data] [--delay 1.0] [--refresh 60] [--limit N]

What it reads, as a guest (so only what anyone can read without an
account is archived):

1. The board index and every forum's topic list, page by page. That is
   about 150 small pages, and it tells us each topic's newest post.
2. Every topic whose newest post or reply count differs from what
   data/ holds, page by page (20 posts a page).
3. The `--refresh` topics checked longest ago, even when nothing looks
   new, so that edited posts are caught: 250 a day re-reads the whole
   forum about once a week.

A topic the forum says is gone (deleted, or moved where guests cannot
read) is removed from the archive: a moderator removed it for a reason.
Nothing is removed because a fetch failed; a failed run changes nothing
it did not finish reading.

Requests are spaced `--delay` seconds apart and say who is asking.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phpbb  # noqa: E402

BASE = "https://openxtalk.org/forum/"
USER_AGENT = "oxt-forum-archive/1.0 (+https://github.com/oxt-stacks/oxt-forum-archive)"


class Refused(Exception):
    """The forum's server refused the archiver itself (not a missing page)."""


def refusal(url, code, headers, body):
    """Say what refused us, so a block can be told from a broken page."""
    who = headers.get("Server", "?") if headers else "?"
    text = phpbb.text_of(body)[:300]
    return Refused(f"{url}: HTTP {code} from server {who!r}: {text!r}")


class Gone(Exception):
    """The forum answered that the page does not exist (for a guest)."""


class Fetcher:
    def __init__(self, delay):
        self.delay = delay
        self._last = 0.0
        self.count = 0

    def get(self, path):
        url = BASE + path
        for attempt in range(5):
            wait = self._last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.count += 1
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    page = r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")
                if e.code in (403, 404) and phpbb.is_missing_topic(body):
                    raise Gone(url)
                if e.code in (401, 403):
                    raise refusal(url, e.code, e.headers, body) from None
                if e.code < 500 and e.code != 429:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                print(f"  retry {attempt + 1} {url}: {e}", file=sys.stderr)
            else:
                if phpbb.is_missing_topic(page):
                    raise Gone(url)
                return page
            time.sleep(10 * (attempt + 1))
        raise RuntimeError(f"giving up on {url}")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def crawl_forums(fetch):
    """Every forum a guest can see, and every topic listed in each."""
    index = phpbb.parse_index(fetch.get("index.php"), BASE)
    order = [c["id"] for c in index["categories"]] + [f["id"] for f in index["forums"]]
    described = {f["id"]: f for f in index["forums"]}
    forums, listed = {}, {}
    queue = list(dict.fromkeys(order))
    while queue:
        fid = queue.pop(0)
        if fid in forums:
            continue
        try:
            page = phpbb.parse_forum(fetch.get(f"viewforum.php?f={fid}"), BASE)
        except Gone:
            continue
        info = {"id": fid, "name": page["name"], "parents": page["parents"],
                "description": described.get(fid, {}).get("description", ""),
                "subforums": [s["id"] for s in page["subforums"]], "order": len(forums)}
        for s in page["subforums"]:
            described.setdefault(s["id"], s)
            if s["id"] not in forums:
                queue.append(s["id"])
        topics = list(page["topics"])
        step = page["step"]
        if step:
            for start in range(step, page["topic_total"], step):
                more = phpbb.parse_forum(fetch.get(f"viewforum.php?f={fid}&start={start}"), BASE)
                if not more["topics"]:
                    break
                topics += more["topics"]
        for t in topics:
            if t["moved"]:
                continue  # the shadow of a moved topic; it is listed where it lives
            # Global announcements appear in every forum; the topic page says where they live.
            listed.setdefault(t["id"], t)
        info["topic_count"] = sum(1 for t in topics if not t["moved"])
        forums[fid] = info
        print(f"forum {fid} {info['name']!r}: {info['topic_count']} topics", file=sys.stderr)
    return forums, listed


def fetch_topic(fetch, tid):
    first = phpbb.parse_topic(fetch.get(f"viewtopic.php?t={tid}"), BASE)
    posts = list(first["posts"])
    step = first["step"]
    if step:
        for start in range(step, first["post_total"], step):
            more = phpbb.parse_topic(fetch.get(f"viewtopic.php?t={tid}&start={start}"), BASE)
            if not more["posts"]:
                break
            posts += more["posts"]
    seen, unique = set(), []
    for p in posts:
        if p["id"] not in seen:
            seen.add(p["id"])
            unique.append(p)
    return {"id": tid, "title": first["title"], "forum": first["forum"], "posts": unique}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default="data")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--refresh", type=int, default=250, help="unchanged topics to re-read per run")
    ap.add_argument("--limit", type=int, default=0, help="read at most this many topics (testing)")
    args = ap.parse_args()
    run(args.data, Fetcher(args.delay), args.refresh, args.limit)


def run(data, fetch, refresh=60, limit=0, now=None):
    now = now or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    state = load(os.path.join(data, "state.json"), {"topics": {}})
    known = state["topics"]

    forums, listed = crawl_forums(fetch)
    if not forums or not listed:
        raise SystemExit("the forum listed no forums or no topics; refusing to change the archive")

    save(os.path.join(data, "forums.json"), {str(k): v for k, v in forums.items()})

    changed = [tid for tid, t in listed.items()
               if str(tid) not in known
               or known[str(tid)].get("last_post") != t["last_post"]
               or known[str(tid)].get("replies") != t["replies"]]
    stale = sorted((tid for tid in listed if tid not in changed),
                   key=lambda tid: known[str(tid)].get("checked", ""))[:refresh]
    # Topics we hold that no forum lists any more: ask each once whether it is gone.
    unlisted = [int(tid) for tid in known if int(tid) not in listed]
    todo = list(dict.fromkeys(sorted(changed) + stale + unlisted))
    if limit:
        todo = todo[:limit]
    print(f"{len(listed)} topics listed: {len(changed)} new or changed, {len(stale)} refreshed, "
          f"{len(unlisted)} unlisted", file=sys.stderr)

    removed = updated = 0
    for n, tid in enumerate(todo, 1):
        path = os.path.join(data, "topics", f"{tid}.json")
        try:
            topic = fetch_topic(fetch, tid)
        except Gone:
            if os.path.exists(path):
                os.remove(path)
                removed += 1
            known.pop(str(tid), None)
            continue
        if not topic["posts"]:
            print(f"  topic {tid}: no posts read; left as it was", file=sys.stderr)
            continue
        old = load(path, None)
        if old != topic:
            save(path, topic)
            updated += 1
        lt = listed.get(tid, {})
        known[str(tid)] = {"last_post": lt.get("last_post", max(p["id"] for p in topic["posts"])),
                           "replies": lt.get("replies", len(topic["posts"]) - 1),
                           "checked": now}
        if n % 50 == 0:
            print(f"  {n}/{len(todo)} topics read", file=sys.stderr)
            save(os.path.join(data, "state.json"), state)

    state["updated"] = now
    save(os.path.join(data, "state.json"), state)
    print(f"done: {updated} topics written, {removed} removed, {fetch.count} requests", file=sys.stderr)
    return {"updated": updated, "removed": removed, "read": len(todo)}


if __name__ == "__main__":
    main()
