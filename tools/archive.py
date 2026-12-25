"""Bring data/ up to date with the forum.

    python3 tools/archive.py [--data data] [--delay 1.0] [--refresh 60] [--limit N]
    python3 tools/archive.py --due 20 [--data data]

What it reads, as a guest (so only what anyone can read without an
account is archived):

1. The board index and every forum's topic list, page by page. That is
   about 130 small pages, and it tells us each topic's newest post and
   how many posts it has.
2. Every topic whose newest post or reply count differs from what
   data/ holds, or of which data/ holds fewer posts than that, page by
   page (20 posts a page).
3. The `--refresh` topics checked longest ago, even when nothing looks
   new, so that edited posts are caught: 250 a day re-reads the whole
   forum about once a week.
4. Every topic that data/ holds or the forum's sitemap names, but that no
   forum lists.

A topic the forum says is gone (deleted, or moved where guests cannot
read) is removed from the archive: a moderator removed it for a reason.
Nothing is removed because a fetch failed; a failed run changes nothing
it did not finish reading, and no topic is replaced by a shorter copy
than the forum says it is. At the end it says whether anything is missing.

Requests are spaced `--delay` seconds apart and say who is asking
(forum.py). When the forum cannot be read from this machine it stops, and
what it read until then is kept.

With --due HOURS it reads nothing, and says whether the last copy that
was whole is older than that.
"""

import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phpbb  # noqa: E402
from forum import BASE, Client, Refused, tell_github, words_of  # noqa: E402


class Gone(Exception):
    """The forum answered that the page does not exist (for a guest)."""


class Fetcher:
    """The forum's pages, as text."""

    def __init__(self, delay, client=None):
        self.client = client or Client(delay)

    @property
    def count(self):
        return self.client.count

    def get(self, path):
        answer = self.client.get(path)
        page = answer.body.decode("utf-8", "replace")
        if phpbb.is_missing(page):
            raise Gone(answer.url)
        if answer.status != 200:
            raise Refused(answer.url, f"HTTP {answer.status}", words_of(answer.body))
        return page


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
                topics += phpbb.parse_forum(fetch.get(f"viewforum.php?f={fid}&start={start}"), BASE)["topics"]
        for t in topics:
            if t["moved"]:
                continue  # the shadow of a moved topic; it is listed where it lives
            # Global announcements appear in every forum; the topic page says where they live.
            listed.setdefault(t["id"], t)
        info["topic_count"] = sum(1 for t in topics if not t["moved"])
        forums[fid] = info
        print(f"forum {fid} {info['name']!r}: {info['topic_count']} topics", file=sys.stderr)
    return forums, listed


def sitemap_topics(fetch):
    """The topics that the forum's sitemap names: a second list of all that a
    guest can read, made in another way than the forum's own pages are."""
    try:
        text = fetch.get("app.php/sitemap.xml")
    except (Gone, Refused) as e:
        print(f"no sitemap to compare with: {e}", file=sys.stderr)
        return set()
    return {int(t) for t in re.findall(r"<loc>[^<]*viewtopic\.php\?(?:[^<]*(?:&amp;|&))?t=(\d+)", text)}


def fetch_topic(fetch, tid):
    """(the topic, how many posts the forum says it has)"""
    first = phpbb.parse_topic(fetch.get(f"viewtopic.php?t={tid}"), BASE)
    posts = list(first["posts"])
    step = first["step"]
    if step:
        for start in range(step, first["post_total"], step):
            posts += phpbb.parse_topic(fetch.get(f"viewtopic.php?t={tid}&start={start}"), BASE)["posts"]
    seen, unique = set(), []
    for p in posts:
        if p["id"] not in seen:
            seen.add(p["id"])
            unique.append(p)
    return {"id": tid, "title": first["title"], "forum": first["forum"], "posts": unique}, first["post_total"]


def posts_held(data):
    """{topic id: how many of its posts data/ holds}"""
    return {int(os.path.basename(path)[:-len(".json")]): len(load(path, {}).get("posts", []))
            for path in glob.glob(os.path.join(data, "topics", "*.json"))}


def hours_since(updated, now=None):
    """How long ago the last whole copy was made; None if there is none."""
    if not updated:
        return None
    return ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(updated)) / timedelta(hours=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default="data")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--refresh", type=int, default=250, help="unchanged topics to re-read per run")
    ap.add_argument("--limit", type=int, default=0, help="read at most this many topics (testing)")
    ap.add_argument("--due", type=float, metavar="HOURS",
                    help="only say whether the last whole copy is older than this")
    ap.add_argument("--github-output", help="a workflow step's output file: sets due=yes|no with --due, else "
                    "refused=yes when the forum could not be read from here, and missing=<what> when the copy "
                    "is not whole")
    args = ap.parse_args(argv)
    if args.due is not None:
        age = hours_since(load(os.path.join(args.data, "state.json"), {}).get("updated"))
        due = age is None or age > args.due
        print("there is no copy yet" if age is None else f"the last whole copy was made {age:.1f} hours ago")
        tell_github(args.github_output, due="yes" if due else "no")
        return 0
    fetch = Fetcher(args.delay)
    try:
        missing = run(args.data, fetch, args.refresh, args.limit)["missing"]
    except Refused as e:
        print(f"the forum cannot be read from this machine: {e}", file=sys.stderr)
        tell_github(args.github_output, refused="yes")
        return 0 if args.github_output else 1  # the workflow then tries another machine
    finally:
        print(f"{fetch.count} requests, {fetch.client.waiting} answered with the host's waiting page",
              file=sys.stderr)
    if missing and not args.limit:
        tell_github(args.github_output, missing=missing)
        return 0 if args.github_output else 1
    return 0


def run(data, fetch, refresh=60, limit=0, now=None):
    now = now or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    state = load(os.path.join(data, "state.json"), {"topics": {}})
    known = state["topics"]

    forums, listed = crawl_forums(fetch)
    if not forums or not listed:
        raise SystemExit("the forum listed no forums or no topics; refusing to change the archive")

    save(os.path.join(data, "forums.json"), {str(k): v for k, v in forums.items()})

    held = posts_held(data)
    changed = [tid for tid, t in listed.items()
               if str(tid) not in known
               or known[str(tid)].get("last_post") != t["last_post"]
               or known[str(tid)].get("replies") != t["replies"]
               or held.get(tid, 0) <= (t["replies"] or 0)]
    stale = sorted((tid for tid in listed if tid not in changed),
                   key=lambda tid: known[str(tid)].get("checked", ""))[:refresh]
    # Topics we hold, or the sitemap names, that no forum lists: ask each once whether it is gone.
    sitemap = sitemap_topics(fetch)
    unlisted = sorted(({int(tid) for tid in known} | sitemap) - set(listed))
    todo = list(dict.fromkeys(sorted(changed) + stale + unlisted))
    if limit:
        todo = todo[:limit]
    print(f"{len(listed)} topics listed, {len(sitemap)} in the sitemap: {len(changed)} new or changed, "
          f"{len(stale)} refreshed, {len(unlisted)} unlisted", file=sys.stderr)

    gone, short = set(), {}
    updated = removed = 0
    try:
        for n, tid in enumerate(todo, 1):
            path = os.path.join(data, "topics", f"{tid}.json")
            try:
                topic, total = fetch_topic(fetch, tid)
            except Gone:
                gone.add(tid)
                if os.path.exists(path):
                    os.remove(path)
                    removed += 1
                known.pop(str(tid), None)
                continue
            read = len(topic["posts"])
            if read < total or not read:
                short[tid] = (read, total)
                print(f"  topic {tid}: only {read} of {total} posts read", file=sys.stderr)
                if read <= held.get(tid, 0):
                    continue  # left as it was, and read again next time
            old = load(path, None)
            if old != topic:
                save(path, topic)
                updated += 1
            if tid not in short:
                lt = listed.get(tid, {})
                known[str(tid)] = {"last_post": lt.get("last_post", max(p["id"] for p in topic["posts"])),
                                   "replies": lt.get("replies", read - 1),
                                   "checked": now}
            if n % 50 == 0:
                print(f"  {n}/{len(todo)} topics read", file=sys.stderr)
                save(os.path.join(data, "state.json"), state)
    finally:
        # Every topic read until here is whole: another machine, or the next
        # run, carries on from it.
        save(os.path.join(data, "state.json"), state)

    held = posts_held(data)
    absent = sorted((set(listed) | sitemap) - gone - set(held))
    missing = []
    if absent:
        missing.append(f"topics without a copy: {len(absent)}, such as {absent[0]}")
    if short:
        missing.append(f"topics not read in full: {len(short)}, such as {min(short)}")
    missing = "; ".join(missing)
    if not missing:
        state["updated"] = now  # the last time that the archive was whole
        save(os.path.join(data, "state.json"), state)
    print(f"done: {updated} topics written, {removed} removed, {fetch.count} requests", file=sys.stderr)
    print(f"the archive holds {len(held)} topics with {sum(held.values())} posts; "
          + (f"MISSING: {missing}" if missing else "nothing that the forum lists is missing"), file=sys.stderr)
    return {"updated": updated, "removed": removed, "read": len(todo), "missing": missing}


if __name__ == "__main__":
    sys.exit(main())
