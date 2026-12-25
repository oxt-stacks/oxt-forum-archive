"""Copy the forum's attached files, and the forum's own pictures, into the archive.

    GITHUB_TOKEN=... python3 tools/attachments.py --repo oxt-stacks/oxt-forum-archive
        [--data data] [--delay 1.0] [--max-files 1500] [--max-bytes 1500000000]
        [--clear-only] [--github-output FILE]

Every `download/file.php?id=N` that a post in data/topics names is
downloaded once (as a guest) and stored as an asset of a GitHub release
of this repository, a thousand to a release (`attachments-000`,
`attachments-001`, ...: GitHub allows a thousand assets a release).
Release assets, unlike the Pages site and the git history, have no
total size limit, so the archive can hold every file however much the
forum gathers. data/attachments.json records where each one went.

Every other picture that a post shows from openxtalk.org (`<img
src=...>`: the forum's smilies) is copied the same way into
`pictures-0` ... `pictures-f`, chosen by the hash of its address, and
recorded in data/pictures.json, at most 50 MB each.

A picture that a post shows from another site is never copied. It is
somebody else's, and showing it from their site, as the forum does, is
all that the person who posted it chose. The archive's page shows it
from there too, and a link to anything elsewhere is left as a link.

A file that is not wanted any more (its topic or post was removed from
the forum, or it came from another site) is deleted from the release on
the next run. With --clear-only that is all it does, and it asks the forum
for nothing: the workflow uses it on a day when the forum cannot be read.

Each run copies at most --max-files files and --max-bytes bytes, so the
first runs spread the backlog over a few days instead of one long pull
from the forum. When the forum's host answers in the forum's place
(forum.py) the run stops copying, and with --github-output it sets
refused=yes, so that the workflow lets another machine carry on.
"""

import argparse
import glob
import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from archive import load, save  # noqa: E402
from forum import USER_AGENT, WAITING, Client, Refused, is_html, tell_github  # noqa: E402

PER_RELEASE = 1000
RETRY_MISSING_AFTER = timedelta(days=30)
FILE_LINK = re.compile(r"(?:https?://(?:forums\.openxtalk\.org/|(?:www\.)?openxtalk\.org/forum/))"
                       r"download/file\.php\?id=(\d+)")


IMG_SRC = re.compile(r'<img [^>]*?src="([^"]+)"')
OWN_PICTURE = re.compile(r"https?://(?:(?:forums|www)\.)?openxtalk\.org/", re.IGNORECASE)
MAX_PICTURE = 50_000_000


def tag_for(aid):
    return f"attachments-{aid // PER_RELEASE:03d}"


def asset_name(aid, filename):
    """GitHub keeps only some characters in an asset's name; choose them ourselves."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", filename or "").strip("-.")[:100] or "file"
    return f"{aid}-{stem}"


def _post_html(data):
    for path in glob.glob(os.path.join(data, "topics", "*.json")):
        with open(path, encoding="utf-8") as f:
            topic = json.load(f)
        for p in topic.get("posts", []):
            yield p.get("html", "") + p.get("attachments", "")


def referenced(data):
    """Every attachment id named by a post in data/topics."""
    ids = set()
    for text in _post_html(data):
        ids.update(int(i) for i in FILE_LINK.findall(html.unescape(text)))
    return ids


def referenced_pictures(data):
    """Every picture address on openxtalk.org that a post shows and that is
    not an attachment."""
    urls = set()
    for text in _post_html(data):
        for src in IMG_SRC.findall(text):
            src = html.unescape(src)
            if OWN_PICTURE.match(src) and not FILE_LINK.match(src):
                urls.add(src)
    return urls


def picture_key(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def picture_tag(key):
    return f"pictures-{key[0]}"


def picture_name(key, url):
    tail = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", urllib.parse.unquote(tail)).strip("-.")[:80] or "picture"
    return f"{key[:16]}-{stem}"


def filename_of(headers, aid):
    cd = headers.get("Content-Disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="([^"]+)"', cd)
    return urllib.parse.unquote(m.group(1)) if m else f"file-{aid}"


class Forum:
    """Downloads the forum's attached files and pictures, politely. Both
    raise Refused when the forum's host answers in its place: that says
    nothing about the file."""

    def __init__(self, delay, client=None):
        self.client = client or Client(delay)

    def download(self, aid):
        """(bytes, filename, content type), or None if the forum says it is gone."""
        answer = self.client.get(f"download/file.php?id={aid}")
        if is_html(answer.headers) or answer.status in (404, 410):
            return None  # phpBB's "file not found" or "not allowed" page
        if answer.status != 200:
            raise Refused(answer.url, f"HTTP {answer.status}")
        ctype = answer.headers.get("Content-Type", "application/octet-stream").split(";")[0]
        return answer.body, filename_of(answer.headers, aid), ctype

    def picture(self, url):
        """(bytes, content type) of one of the forum's own pictures, or None."""
        try:
            answer = self.client.get(url, pages_only=False)
        except Refused as e:
            if e.why == WAITING:
                raise
            print(f"  picture not copied, {url}: {e}", file=sys.stderr)
            return None  # one address that does not work must not stop the run
        ctype = answer.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if answer.status != 200 or not ctype.startswith("image/") or ctype == "image/svg+xml":
            return None  # gone, or not a picture (or one that can carry script)
        return None if len(answer.body) > MAX_PICTURE else (answer.body, ctype)


class RateLimited(Exception):
    """GitHub asked us to slow down and kept asking; the rest waits for the next run."""


def rate_limit_wait(error, attempt):
    """Seconds to wait if `error` is GitHub's rate limit, else None.

    GitHub limits how fast content may be created (a few hundred uploads
    an hour) and answers 403 or 429 when that is passed, saying how long
    to wait in Retry-After or x-ratelimit-reset."""
    if error.code not in (403, 429):
        return None
    headers = error.headers or {}
    body = ""
    try:
        body = error.read().decode("utf-8", "replace").lower()
    except Exception:  # noqa: BLE001 - the body is only a hint
        pass
    if "rate limit" not in body and not headers.get("Retry-After") and headers.get("x-ratelimit-remaining") != "0":
        return None
    if headers.get("Retry-After", "").isdigit():
        return int(headers["Retry-After"]) + 5
    reset = headers.get("x-ratelimit-reset", "")
    if headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
        return max(int(reset) - time.time(), 0) + 5
    return 60 * 2 ** attempt


class Releases:
    """The GitHub releases that hold the files (REST API, GITHUB_TOKEN)."""

    MAX_WAIT = 20 * 60  # longer than this, and the next day's run carries on

    API = "https://api.github.com"

    def __init__(self, repo, token):
        self.repo, self.token = repo, token
        self._ids = {}

    def _call(self, method, url, body=None, ctype="application/json"):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": USER_AGENT}
        if body is not None:
            headers["Content-Type"] = ctype
        for attempt in range(6):
            req = urllib.request.Request(url, data=body, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    text = r.read()
                    return json.loads(text) if text else None
            except urllib.error.HTTPError as e:
                wait = rate_limit_wait(e, attempt)
                if wait is None:
                    if e.code < 500 or attempt == 5:
                        raise
                    wait = 30 * (attempt + 1)  # GitHub's own hiccup
                if wait > self.MAX_WAIT:
                    raise RateLimited(url) from e
                print(f"  GitHub said {e.code}; waiting {wait:.0f} s", file=sys.stderr)
                self.sleep(wait)
            except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError) as e:
                # The second full run died on "Remote end closed connection
                # without response" from GitHub's API.
                if attempt == 5:
                    raise
                print(f"  GitHub connection failed ({e}); trying again", file=sys.stderr)
                self.sleep(30 * (attempt + 1))
        raise RateLimited(url)

    sleep = staticmethod(time.sleep)

    def release_id(self, tag):
        if tag not in self._ids:
            try:
                rel = self._call("GET", f"{self.API}/repos/{self.repo}/releases/tags/{tag}")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                if tag.startswith("pictures-"):
                    name = f"Forum pictures {tag.rsplit('-', 1)[1]}"
                    body = ("The OpenXTalk forum's own pictures, such as its smilies, kept by the archive. "
                            "data/pictures.json says where each came from.")
                else:
                    first = int(tag.rsplit("-", 1)[1]) * PER_RELEASE
                    name = f"Forum attachments {first} to {first + PER_RELEASE - 1}"
                    body = ("Files attached to posts on the OpenXTalk forum, kept by the archive. "
                            "data/attachments.json lists them.")
                rel = self._call("POST", f"{self.API}/repos/{self.repo}/releases", json.dumps({
                    "tag_name": tag, "name": name, "body": body, "make_latest": "false"}).encode())
            self._ids[tag] = rel["id"]
        return self._ids[tag]

    def upload(self, tag, name, body, ctype):
        rid = self.release_id(tag)
        url = (f"https://uploads.github.com/repos/{self.repo}/releases/{rid}/assets?"
               + urllib.parse.urlencode({"name": name}))
        try:
            a = self._call("POST", url, body, ctype)
        except urllib.error.HTTPError as e:
            if e.code != 422:  # 422: an asset of that name is there already (an interrupted run)
                raise
            a = self.find(rid, name)
            if a.get("state") != "uploaded" or a.get("size") != len(body):
                # Left half-sent by a run that stopped mid-upload: send it again.
                self.delete(a["id"])
                a = self._call("POST", url, body, ctype)
        return {"asset_id": a["id"], "url": a["browser_download_url"]}

    def find(self, rid, name):
        for page in range(1, 12):
            batch = self._call("GET", f"{self.API}/repos/{self.repo}/releases/{rid}/assets?per_page=100&page={page}")
            for a in batch:
                if a["name"] == name:
                    return a
            if len(batch) < 100:
                break
        raise RuntimeError(f"asset {name} neither uploaded nor found")

    def delete(self, asset_id):
        try:
            self._call("DELETE", f"{self.API}/repos/{self.repo}/releases/assets/{asset_id}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise


def clear(data, releases):
    """Delete the files that the archive does not want any more from the
    releases, and their records from data/. What is wanted is read from
    data/ alone, so this can be done on a day when the forum cannot be read."""
    removed = 0
    for name, wanted in (("attachments.json", {str(aid) for aid in referenced(data)}),
                         ("pictures.json", referenced_pictures(data))):
        path = os.path.join(data, name)
        held = load(path, {})
        gone = [key for key in held if key not in wanted]
        for key in gone:
            if held[key].get("asset_id"):
                releases.delete(held[key]["asset_id"])
            del held[key]
        if gone:
            save(path, held)
        removed += len(gone)
    return removed


def run(data, forum, releases, max_files=1500, max_bytes=1_500_000_000, now=None):
    now = now or datetime.now(timezone.utc)
    removed = clear(data, releases)
    path = os.path.join(data, "attachments.json")
    held = {int(k): v for k, v in load(path, {}).items()}
    wanted = referenced(data)

    def store():
        save(path, {str(k): v for k, v in sorted(held.items())})

    def due(aid):
        if aid not in held:
            return True
        missing = held[aid].get("missing")
        return bool(missing) and now - datetime.fromisoformat(missing) > RETRY_MISSING_AFTER

    todo = sorted(a for a in wanted if due(a))
    copied = sent = 0
    limited = refused = False
    for n, aid in enumerate(todo, 1):
        if copied >= max_files or sent >= max_bytes:
            break
        try:
            got = forum.download(aid)
        except Refused as e:
            print(f"the forum cannot be read from this machine: {e}", file=sys.stderr)
            refused = True
            break
        if got is None:
            held[aid] = {"missing": now.replace(microsecond=0).isoformat()}
        else:
            body, filename, ctype = got
            tag = tag_for(aid)
            try:
                stored = releases.upload(tag, asset_name(aid, filename), body, ctype)
            except RateLimited:
                limited = True
                break
            held[aid] = {"name": filename, "type": ctype, "size": len(body), **stored}
            copied += 1
            sent += len(body)
        if n % 50 == 0:
            store()
    store()
    left = len([a for a in wanted if due(a)])
    print(f"attachments: {copied} copied ({sent / 1e6:.1f} MB), {removed} removed, {left} still to copy",
          file=sys.stderr)

    # The forum's own pictures, under what is left of this run's limits.
    ppath = os.path.join(data, "pictures.json")
    pics = load(ppath, {})
    pwanted = referenced_pictures(data)

    def pdue(url):
        if url not in pics:
            return True
        missing = pics[url].get("missing")
        return bool(missing) and now - datetime.fromisoformat(missing) > RETRY_MISSING_AFTER

    pcopied = 0
    for n, url in enumerate(sorted(u for u in pwanted if pdue(u)), 1):
        if copied + pcopied >= max_files or sent >= max_bytes or limited or refused:
            break
        try:
            got = forum.picture(url)
        except Refused as e:
            print(f"the forum cannot be read from this machine: {e}", file=sys.stderr)
            refused = True
            break
        if got is None:
            pics[url] = {"missing": now.replace(microsecond=0).isoformat()}
        else:
            body, ctype = got
            key = picture_key(url)
            try:
                stored = releases.upload(picture_tag(key), picture_name(key, url), body, ctype)
            except RateLimited:
                limited = True
                break
            pics[url] = {"type": ctype, "size": len(body), **stored}
            pcopied += 1
            sent += len(body)
        if n % 50 == 0:
            save(ppath, dict(sorted(pics.items())))
    save(ppath, dict(sorted(pics.items())))
    pleft = len([u for u in pwanted if pdue(u)])
    print(f"pictures: {pcopied} copied, {pleft} still to copy", file=sys.stderr)
    if limited:
        print("GitHub kept asking to slow down; the next run carries on.", file=sys.stderr)
    return {"copied": copied, "removed": removed, "left": left,
            "pictures": pcopied, "pictures_left": pleft, "limited": limited, "refused": refused}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--data", default="data")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--max-files", type=int, default=1500)
    ap.add_argument("--max-bytes", type=int, default=1_500_000_000)
    ap.add_argument("--clear-only", action="store_true",
                    help="only delete what is not wanted any more; asks the forum for nothing")
    ap.add_argument("--github-output", help="a workflow step's output file: sets refused=yes when the "
                    "forum could not be read from here")
    args = ap.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN is not set")
    releases = Releases(args.repo, token)
    if args.clear_only:
        print(f"{clear(args.data, releases)} removed", file=sys.stderr)
    elif run(args.data, Forum(args.delay), releases, args.max_files, args.max_bytes)["refused"]:
        tell_github(args.github_output, refused="yes")


if __name__ == "__main__":
    main()
