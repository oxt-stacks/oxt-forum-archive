"""Tests for the reader (phpbb.py), the crawler (archive.py) and the site
builder (build_site.py).

The fixtures/ pages are real pages of the forum as a guest saw them on
2026-12-21. The crawler's tests serve small made-up boards through a
fake fetcher, so they never touch the network.
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import archive  # noqa: E402
import attachments  # noqa: E402
import build_site  # noqa: E402
import phpbb  # noqa: E402
from forum import WAITING, Answer  # noqa: E402

BASE = "https://openxtalk.org/forum/"


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f)


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


class ReadRealPages(unittest.TestCase):
    def test_index_lists_forums_and_categories(self):
        i = phpbb.parse_index(fixture("index.html"), BASE)
        ids = [f["id"] for f in i["forums"]]
        self.assertIn(2, ids)
        self.assertEqual(i["forums"][ids.index(2)]["name"], "OpenXTalk Discussion")
        self.assertIn(47, [c["id"] for c in i["categories"]])

    def test_forum_page(self):
        f = phpbb.parse_forum(fixture("viewforum-2.html"), BASE)
        self.assertEqual((f["id"], f["name"], f["parents"]), (2, "OpenXTalk Discussion", [47]))
        self.assertEqual(f["step"], 20)
        self.assertEqual(f["topic_total"], 634)
        self.assertIn(11, [s["id"] for s in f["subforums"]])
        few = phpbb.parse_forum(fixture("viewforum-3.html"), BASE)  # three pages, so no page-jump box
        self.assertEqual((few["name"], few["topic_total"], few["step"], len(few["topics"])),
                         ("OpenXTalk Planning", 60, 20, 20))
        t = {t["id"]: t for t in f["topics"]}[2254]
        self.assertEqual((t["title"], t["last_post"], t["replies"]), ("New Users Incoming", 27447, 5))

    def test_topic_pages(self):
        one = phpbb.parse_topic(fixture("viewtopic-2254.html"), BASE)
        self.assertEqual((one["id"], one["forum"], one["post_total"], one["step"]), (2254, 2, 6, None))
        self.assertEqual(len(one["posts"]), 6)
        first = one["posts"][0]
        self.assertEqual((first["id"], first["author"], first["author_id"]), (26211, "OpenXTalk", 2))
        self.assertEqual(first["time"], "2026-11-10T00:40:23+00:00")
        self.assertIn("Welcome to our newest members!", first["html"])
        many = phpbb.parse_topic(fixture("viewtopic-1665.html"), BASE)
        self.assertEqual((many["post_total"], many["step"], len(many["posts"])), (126, 20, 20))
        # Nothing that changes on every visit: session ids, view counts.
        self.assertIn("Viewed 146115 times", fixture("viewtopic-1665.html"))
        self.assertIn("download/file.php?id=8409", json.dumps(many))
        self.assertNotIn("Viewed", json.dumps([one, many]))
        self.assertNotIn("sid=", json.dumps([one, many]))


    def test_page_links_say_how_many_a_page_holds(self):
        self.assertEqual(phpbb.pagination(page_links(93, "posts", "viewtopic.php?t=667"), "posts?"), (93, 20))
        self.assertEqual(phpbb.pagination('<div class="pagination"> 6 posts &bull; Page 1 of 1</div>', "posts?"),
                         (6, None))
        # In a forum's list a long topic has page links of its own.
        row = '<div class="pagination"><ul><li><a href="./viewtopic.php?t=5&amp;start=20">2</a></li></ul></div>'
        self.assertEqual(phpbb.pagination(row + '<div class="pagination"> 1 topic </div>' + row, "topics?"), (1, None))
        self.assertEqual(phpbb.pagination(row, "topics?"), (None, None))

    def test_only_phpbbs_own_message_says_a_topic_is_gone(self):
        words = "The requested topic does not exist."
        gone = ('<div class="panel" id="message"><div class="inner"><h2 class="message-title">Information</h2>'
                f'<p>{words}</p></div></div>')
        self.assertTrue(phpbb.is_missing(gone))
        self.assertEqual(phpbb.message(gone), words)
        self.assertFalse(phpbb.is_missing(topic_page(5, 1, [(1, f"It says: {words} What now?")])))


class CleanHtml(unittest.TestCase):
    def clean(self, s):
        return phpbb.clean_html(s, BASE)

    def test_script_and_handlers_go(self):
        out = self.clean('<p onclick="x()">hi<script>alert(1)</script></p><img src=x onerror=alert(1)>'
                         '<iframe src="https://evil"></iframe><style>body{}</style>')
        self.assertEqual(out, '<p>hi</p><img src="https://openxtalk.org/forum/x">')

    def test_bad_urls_go(self):
        out = self.clean('<a href="javascript:alert(1)">a</a><a href=" JaVaScRiPt:alert(1)">b</a>'
                         '<a href="data:text/html,x">c</a><img src="vbscript:x">')
        self.assertNotIn("script:", out.lower())
        self.assertNotIn("data:", out)
        self.assertEqual(out, "<a>a</a><a>b</a><a>c</a><img>")

    def test_relative_links_become_absolute_without_sid(self):
        out = self.clean('<a href="./viewtopic.php?t=5&amp;sid=0123456789abcdef0123456789abcdef">t</a>')
        self.assertEqual(out, '<a href="https://openxtalk.org/forum/viewtopic.php?t=5" rel="nofollow ugc noopener">t</a>')

    def test_only_plain_styles(self):
        self.assertEqual(self.clean('<span style="color: #AA0000">r</span>'), '<span style="color: #AA0000">r</span>')
        self.assertEqual(self.clean('<span style="background:url(javascript:x)">r</span>'), "<span>r</span>")

    def test_text_is_escaped_and_tags_closed(self):
        self.assertEqual(self.clean("<b>1 &lt; 2 &amp; <i>x"), "<b>1 &lt; 2 &amp; <i>x</i></b>")
        self.assertEqual(self.clean("<code>&lt;script&gt;</code>"), "<code>&lt;script&gt;</code>")


# ---------------------------------------------------------------------------
# A made-up board, in just enough prosilver markup for the reader.

def page_links(total, word, address, step=20):
    """The first page's links to the others, as the forum draws them for two to
    six pages (2026-12-25, viewtopic.php?t=667): without the page-jump box."""
    rest = [f'<li><a class="button" href="./{address}&amp;start={s}" role="button">{s // step + 1}</a></li>'
            for s in range(step, total, step)]
    return (f'<div class="pagination"> {total} {word} <ul><li class="active"><span>1</span></li>{"".join(rest)}'
            f'<li class="arrow next"><a class="button button-icon-only" href="./{address}&amp;start={step}" '
            'rel="next" role="button"><span class="sr-only">Next</span></a></li></ul></div>')


def board_index(forums):
    rows = "".join(f'<li class="row"><dl><dt><div class="list-inner">'
                   f'<a href="./viewforum.php?f={f}" class="forumtitle">Forum {f}</a><br />About {f}'
                   f'<div class="responsive-show"></div></div></dt></dl></li>' for f in forums)
    return f'<ul class="topiclist forums">{rows}</ul>'


def forum_page(f, topics):
    rows = "".join(f'<li class="row bg1"><dl><dt><div class="list-inner">'
                   f'<a href="./viewtopic.php?t={t}" class="topictitle">Topic {t}</a>'
                   f'<a href="./viewtopic.php?p={last}#p{last}">last</a></div></dt>'
                   f'<dd class="posts">{replies} <dfn>Replies</dfn></dd></dl></li>'
                   for t, (last, replies) in topics.items())
    return (f'<span class="crumb" data-forum-id="{f}"><a href="#"><span itemprop="name">Forum {f}</span></a></span>'
            f'<h2 class="forum-title"><a href="./viewforum.php?f={f}">Forum {f}</a></h2>'
            f'<div class="pagination">{len(topics)} topics</div><ul class="topiclist topics">{rows}</ul>')


def topic_page(t, f, posts):
    body = "".join(f'<div id="p{p}" class="post has-profile"><div class="inner"><div class="postbody">'
                   f'<div id="post_content{p}"><h3><a href="#p{p}">Re: Topic {t}</a></h3>'
                   f'<p class="author"><a href="./memberlist.php?mode=viewprofile&amp;u=7" class="username">ann</a>'
                   f' <time datetime="2026-12-0{1 + i % 9}T10:00:00+00:00">x</time></p>'
                   f'<div class="content">{text}</div></div></div></div></div>'
                   for i, (p, text) in enumerate(posts))
    return (f'<span class="crumb" data-forum-id="{f}"><a href="#"><span itemprop="name">Forum {f}</span></a></span>'
            f'<h2 class="topic-title"><a href="./viewtopic.php?t={t}">Topic {t}</a></h2>'
            f'<div class="pagination">{len(posts)} posts</div>{body}')


class FakeFetch:
    def __init__(self, pages):
        self.pages = pages
        self.asked = []
        self.count = 0

    def get(self, path):
        self.asked.append(path)
        self.count += 1
        page = self.pages.get(path)
        if page is None:
            raise archive.Gone(path)
        if isinstance(page, Exception):
            raise page
        return page


class Crawl(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def board(self, topics, extra=None):
        pages = {"index.php": board_index([1]), "viewforum.php?f=1": forum_page(1, topics)}
        for t, (last, replies) in topics.items():
            pages[f"viewtopic.php?t={t}"] = topic_page(t, 1, [(last - replies + i, f"post {last - replies + i}")
                                                             for i in range(replies + 1)])
        pages.update(extra or {})
        return FakeFetch(pages)

    def topic_file(self, t):
        return os.path.join(self.dir, "topics", f"{t}.json")

    def test_first_run_reads_everything(self):
        r = archive.run(self.dir, self.board({10: (101, 1), 11: (110, 0)}), now="A")
        self.assertEqual(r["updated"], 2)
        t = read_json(self.topic_file(10))
        self.assertEqual([p["id"] for p in t["posts"]], [100, 101])

    def test_next_run_reads_only_what_changed(self):
        archive.run(self.dir, self.board({10: (101, 1), 11: (110, 0)}), now="A")
        fetch = self.board({10: (102, 2), 11: (110, 0)})
        archive.run(self.dir, fetch, refresh=0, now="B")
        self.assertIn("viewtopic.php?t=10", fetch.asked)
        self.assertNotIn("viewtopic.php?t=11", fetch.asked)
        self.assertEqual(len(read_json(self.topic_file(10))["posts"]), 3)

    def test_refresh_rereads_the_stalest(self):
        archive.run(self.dir, self.board({10: (101, 1), 11: (110, 0)}), now="A")
        fetch = self.board({10: (101, 1), 11: (110, 0)})
        archive.run(self.dir, fetch, refresh=1, now="B")
        self.assertEqual([a for a in fetch.asked if a.startswith("viewtopic")], ["viewtopic.php?t=10"])

    def test_a_deleted_topic_leaves_the_archive(self):
        archive.run(self.dir, self.board({10: (101, 1), 11: (110, 0)}), now="A")
        fetch = self.board({10: (101, 1)})
        del fetch.pages["viewtopic.php?t=10"]  # still listed, but the topic page says it is gone
        fetch.pages["viewtopic.php?t=10"] = None
        r = archive.run(self.dir, fetch, refresh=0, now="B")
        self.assertFalse(os.path.exists(self.topic_file(11)))  # unlisted and gone
        self.assertTrue(os.path.exists(self.topic_file(10)))   # unchanged, so not even asked
        self.assertEqual(r["removed"], 1)

    def test_a_failed_fetch_changes_nothing(self):
        archive.run(self.dir, self.board({10: (101, 1)}), now="A")
        with open(self.topic_file(10)) as f:
            before = f.read()
        fetch = self.board({10: (102, 2)}, {"viewtopic.php?t=10": RuntimeError("network down")})
        with self.assertRaises(RuntimeError):
            archive.run(self.dir, fetch, refresh=0, now="B")
        with open(self.topic_file(10)) as f:
            self.assertEqual(f.read(), before)

    def test_an_empty_board_is_refused(self):
        fetch = FakeFetch({"index.php": "<html>maintenance</html>"})
        with self.assertRaises(SystemExit):
            archive.run(self.dir, fetch, now="A")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "state.json")))

    def test_paged_topics_are_read_by_step(self):
        listing = forum_page(1, {12: (145, 45)})
        first = topic_page(12, 1, [(100 + i, "x") for i in range(20)]).replace(
            '<div class="pagination">20 posts</div>',
            '<div class="pagination">46 posts <input data-per-page="20"></div>')
        rest = {f"viewtopic.php?t=12&start={s}": topic_page(12, 1, [(100 + i, "x") for i in range(s, min(s + 20, 46))])
                for s in (20, 40)}
        fetch = FakeFetch({"index.php": board_index([1]), "viewforum.php?f=1": listing,
                           "viewtopic.php?t=12": first, **rest})
        archive.run(self.dir, fetch, now="A")
        self.assertEqual(len(read_json(self.topic_file(12))["posts"]), 46)

    def paged_topic(self, t, count, step=20):
        """The pages of a topic too long for one page and too short for a page-jump box."""
        pages = {}
        for s in range(0, count, step):
            page = topic_page(t, 1, [(100 + i, f"post {100 + i}") for i in range(s, min(s + step, count))])
            links = page_links(count, "posts", f"viewtopic.php?t={t}", step)
            page = page.replace(f'<div class="pagination">{min(step, count - s)} posts</div>', links)
            pages[f"viewtopic.php?t={t}" + (f"&start={s}" if s else "")] = page
        return pages

    def test_a_topic_of_a_few_pages_is_read_to_its_end(self):
        fetch = FakeFetch({"index.php": board_index([1]), "viewforum.php?f=1": forum_page(1, {12: (145, 45)}),
                           **self.paged_topic(12, 46)})
        r = archive.run(self.dir, fetch, now="A")
        self.assertEqual([p["id"] for p in read_json(self.topic_file(12))["posts"]], list(range(100, 146)))
        self.assertEqual(r["missing"], "")

    def test_a_forum_list_of_a_few_pages_is_read_to_its_end(self):
        topics = {t: (1000 + t, 0) for t in range(1, 46)}
        fetch = self.board(topics)
        for s in (0, 20, 40):
            page = forum_page(1, {t: topics[t] for t in range(s + 1, min(s + 21, 46))})
            page = page.replace(f'<div class="pagination">{min(20, 45 - s)} topics</div>',
                                page_links(45, "topics", "viewforum.php?f=1"))
            fetch.pages["viewforum.php?f=1" + (f"&start={s}" if s else "")] = page
        archive.run(self.dir, fetch, now="A")
        self.assertEqual(len(os.listdir(os.path.join(self.dir, "topics"))), 45)
        self.assertEqual(read_json(os.path.join(self.dir, "forums.json"))["1"]["topic_count"], 45)

    def test_a_copy_that_was_cut_short_is_read_again(self):
        # As the archive's first runs left it: the first page, noted as all there is.
        fetch = FakeFetch({"index.php": board_index([1]), "viewforum.php?f=1": forum_page(1, {12: (145, 45)}),
                           **self.paged_topic(12, 46)})
        archive.run(self.dir, fetch, now="A")
        cut = read_json(self.topic_file(12))
        cut["posts"] = cut["posts"][:20]
        write_json(self.topic_file(12), cut)
        archive.run(self.dir, fetch, refresh=0, now="B")
        self.assertEqual(len(read_json(self.topic_file(12))["posts"]), 46)

    def test_a_topic_that_only_the_sitemap_names_is_read(self):
        fetch = self.board({10: (101, 1), 11: (110, 0)}, {"viewforum.php?f=1": forum_page(1, {10: (101, 1)}),
                           "app.php/sitemap.xml": "<urlset><url><loc>https://openxtalk.org/forum/viewtopic.php?t=10</loc>"
                           "</url><url><loc>https://openxtalk.org/forum/viewtopic.php?f=1&amp;t=11</loc></url></urlset>"})
        r = archive.run(self.dir, fetch, now="A")
        self.assertTrue(os.path.exists(self.topic_file(11)))
        self.assertEqual(r["missing"], "")

    def test_a_copy_that_is_not_whole_says_so(self):
        pages = self.paged_topic(12, 46)
        fetch = FakeFetch({"index.php": board_index([1]), "viewforum.php?f=1": forum_page(1, {12: (145, 45)}), **pages})
        archive.run(self.dir, fetch, now="A")
        with open(self.topic_file(12), encoding="utf-8") as f:
            whole = f.read()
        # The forum has a new post, but the page it is on cannot be made out.
        fetch.pages["viewforum.php?f=1"] = forum_page(1, {12: (146, 46)})
        fetch.pages["viewtopic.php?t=12&start=40"] = "<html>markup of some later year</html>"
        r = archive.run(self.dir, fetch, refresh=0, now="B")
        self.assertEqual(r["missing"], "topics not read in full: 1, such as 12")
        self.assertEqual(read_json(os.path.join(self.dir, "state.json"))["updated"], "A")  # so a new one is due
        with open(self.topic_file(12), encoding="utf-8") as f:
            self.assertEqual(f.read(), whole)  # not swapped for the shorter copy
        # A new topic of the same kind is kept as far as it goes, and read again the next time.
        os.remove(self.topic_file(12))
        archive.run(self.dir, fetch, refresh=0, now="C")
        self.assertEqual(len(read_json(self.topic_file(12))["posts"]), 40)
        fetch.pages.update(pages)
        self.assertEqual(archive.run(self.dir, fetch, refresh=0, now="D")["missing"], "")
        self.assertEqual(read_json(os.path.join(self.dir, "state.json"))["updated"], "D")
        self.assertEqual(len(read_json(self.topic_file(12))["posts"]), 46)

    def test_a_refusal_keeps_what_was_read(self):
        fetch = self.board({10: (101, 1), 11: (110, 0)}, {"viewtopic.php?t=11": archive.Refused("u", WAITING)})
        with self.assertRaises(archive.Refused):
            archive.run(self.dir, fetch, now="A")
        state = read_json(os.path.join(self.dir, "state.json"))
        self.assertEqual((sorted(state["topics"]), state.get("updated")), (["10"], None))
        fetch = self.board({10: (101, 1), 11: (110, 0)})
        archive.run(self.dir, fetch, refresh=0, now="B")  # on another machine
        self.assertNotIn("viewtopic.php?t=10", fetch.asked)
        self.assertTrue(os.path.exists(self.topic_file(11)))


class Fetching(unittest.TestCase):
    def answer(self, status, page):
        client = mock.Mock(count=1)
        client.get.return_value = archive_answer(status, page)
        return archive.Fetcher(0, client=client)

    def test_pages_and_missing_pages(self):
        self.assertEqual(self.answer(200, "<html>page</html>").get("index.php"), "<html>page</html>")
        gone = ('<div class="panel" id="message"><h2 class="message-title">Information</h2>'
                '<p>The forum you selected does not exist.</p></div>')
        with self.assertRaises(archive.Gone):
            self.answer(404, gone).get("viewforum.php?f=9")

    def test_another_no_of_the_forums_is_not_a_missing_page(self):
        banned = ('<div class="panel" id="message"><h2 class="message-title">Information</h2>'
                  '<p>You have been permanently banned from this board.</p></div>')
        with self.assertRaises(archive.Refused) as e:
            self.answer(403, banned).get("viewtopic.php?t=9")
        self.assertIn("permanently banned", str(e.exception))


def archive_answer(status, page):
    return Answer("https://openxtalk.org/forum/x", status, {"Content-Type": "text/html"}, page.encode())


class Main(unittest.TestCase):
    """What the workflow is told."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.out = os.path.join(self.dir, "out")

    def told(self, *args):
        open(self.out, "w").close()
        status = archive.main(["--data", self.dir, "--github-output", self.out, *args])
        with open(self.out, encoding="utf-8") as f:
            return status, f.read()

    def test_due(self):
        self.assertEqual(self.told("--due", "20"), (0, "due=yes\n"))  # no copy yet
        for hours, due in ((19, "no"), (21, "yes")):
            updated = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
            write_json(os.path.join(self.dir, "state.json"), {"topics": {}, "updated": updated})
            self.assertEqual(self.told("--due", "20"), (0, f"due={due}\n"))

    def test_how_a_run_went(self):
        with mock.patch.object(archive, "run", return_value={"missing": ""}):
            self.assertEqual(self.told(), (0, ""))
        with mock.patch.object(archive, "run", return_value={"missing": "topics without a copy: 2, such as 5"}):
            self.assertEqual(self.told(), (0, "missing=topics without a copy: 2, such as 5\n"))
            self.assertEqual(archive.main(["--data", self.dir]), 1)
        with mock.patch.object(archive, "run", side_effect=archive.Refused("u", "HTTP 403")):
            self.assertEqual(self.told(), (0, "refused=yes\n"))
            self.assertEqual(archive.main(["--data", self.dir]), 1)


class FakeForumFiles:
    def __init__(self, files, pictures=None):
        self.files = files
        self.pictures = pictures or {}
        self.asked = []

    def download(self, aid):
        self.asked.append(aid)
        got = self.files.get(aid)
        if isinstance(got, Exception):
            raise got
        return got

    def picture(self, url):
        self.asked.append(url)
        return self.pictures.get(url)


class FakeReleases:
    def __init__(self):
        self.assets = {}
        self.next = 1

    def upload(self, tag, name, body, ctype):
        self.next += 1
        self.assets[self.next] = (tag, name, body, ctype)
        return {"asset_id": self.next, "url": f"https://github.com/o/r/releases/download/{tag}/{name}"}

    def delete(self, asset_id):
        del self.assets[asset_id]


class Attachments(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        os.makedirs(os.path.join(self.dir, "topics"))

    def topic(self, tid, html):
        write_json(os.path.join(self.dir, "topics", f"{tid}.json"),
                   {"id": tid, "posts": [{"id": 1, "html": html, "attachments": ""}]})

    def held(self):
        return read_json(os.path.join(self.dir, "attachments.json"))

    def test_names(self):
        self.assertEqual(attachments.tag_for(999), "attachments-000")
        self.assertEqual(attachments.tag_for(12464), "attachments-012")
        self.assertEqual(attachments.asset_name(7, "Screen Shot 1.png"), "7-Screen-Shot-1.png")
        self.assertEqual(attachments.asset_name(7, "../../x"), "7-x")
        self.assertEqual(attachments.asset_name(7, ""), "7-file")

    def test_copies_each_named_file_once(self):
        self.topic(1, '<img src="https://openxtalk.org/forum/download/file.php?id=34">'
                      '<a href="https://openxtalk.org/forum/download/file.php?id=34&amp;mode=view">big</a>'
                      '<a href="https://forums.openxtalk.org/download/file.php?id=1203">zip</a>')
        forum = FakeForumFiles({34: (b"png", "a.png", "image/png"), 1203: (b"zip!", "s.zip", "application/zip")})
        rel = FakeReleases()
        attachments.run(self.dir, forum, rel)
        held = self.held()
        self.assertEqual(sorted(held), ["1203", "34"])
        self.assertEqual(held["1203"]["url"], "https://github.com/o/r/releases/download/attachments-001/1203-s.zip")
        self.assertEqual(held["34"]["size"], 3)
        attachments.run(self.dir, forum, rel)
        self.assertEqual(forum.asked, [34, 1203])  # not again

    def test_removed_topic_takes_its_files(self):
        self.topic(1, '<img src="https://openxtalk.org/forum/download/file.php?id=34">')
        rel = FakeReleases()
        attachments.run(self.dir, FakeForumFiles({34: (b"png", "a.png", "image/png")}), rel)
        self.assertEqual(len(rel.assets), 1)
        os.remove(os.path.join(self.dir, "topics", "1.json"))
        attachments.run(self.dir, FakeForumFiles({}), rel)
        self.assertEqual(rel.assets, {})
        self.assertEqual(self.held(), {})

    def test_missing_files_are_retried_after_a_month(self):
        self.topic(1, '<a href="https://openxtalk.org/forum/download/file.php?id=5">x</a>')
        forum = FakeForumFiles({})
        day = datetime(2026, 12, 1, tzinfo=timezone.utc)
        attachments.run(self.dir, forum, FakeReleases(), now=day)
        self.assertIn("missing", self.held()["5"])
        attachments.run(self.dir, forum, FakeReleases(), now=day + timedelta(days=2))
        attachments.run(self.dir, forum, FakeReleases(), now=day + timedelta(days=31))
        self.assertEqual(forum.asked, [5, 5])

    def test_a_refusal_says_nothing_about_a_file(self):
        self.topic(1, '<a href="https://openxtalk.org/forum/download/file.php?id=5">x</a>'
                      '<a href="https://openxtalk.org/forum/download/file.php?id=6">y</a>'
                      '<img src="https://openxtalk.org/forum/images/smilies/a.gif">')
        files = {5: (b"5", "5.zip", "application/zip"), 6: archive.Refused("u", WAITING)}
        forum = FakeForumFiles(files)
        r = attachments.run(self.dir, forum, FakeReleases())
        self.assertEqual((r["refused"], r["copied"], r["left"], sorted(self.held())), (True, 1, 1, ["5"]))
        self.assertEqual(forum.asked, [5, 6])  # and it stops there
        r = attachments.run(self.dir, FakeForumFiles({6: (b"6", "6.zip", "application/zip")}), FakeReleases())
        self.assertEqual((r["refused"], r["copied"], r["left"]), (False, 1, 0))

    def test_what_the_forum_answers_for_a_file(self):
        def ask(what, *args, **answer):
            client = mock.Mock()
            client.get.side_effect = [answer["raises"]] if "raises" in answer else [mock.Mock(
                url="u", status=answer["status"], headers=answer["headers"], body=b"bytes")]
            return getattr(attachments.Forum(0, client=client), what)(*args)

        png = {"Content-Type": "image/png", "Content-Disposition": "inline; filename*=UTF-8''a%20b.png"}
        html = {"Content-Type": "text/html; charset=UTF-8"}
        self.assertEqual(ask("download", 5, status=200, headers=png), (b"bytes", "a b.png", "image/png"))
        self.assertIsNone(ask("download", 5, status=404, headers=html))
        self.assertIsNone(ask("download", 5, status=200, headers=html))
        with self.assertRaises(archive.Refused):
            ask("download", 5, status=206, headers=png)
        self.assertEqual(ask("picture", "https://openxtalk.org/a.png", status=200, headers=png), (b"bytes", "image/png"))
        self.assertIsNone(ask("picture", "https://openxtalk.org/a.png", status=404, headers=html))
        # A dead address is that picture's trouble; the host's waiting page is not.
        dead, waiting = archive.Refused("u", "gaierror"), archive.Refused("u", WAITING)
        self.assertIsNone(ask("picture", "https://forums.openxtalk.org/a.png", raises=dead))
        with self.assertRaises(archive.Refused):
            ask("picture", "https://openxtalk.org/a.png", raises=waiting)

    def test_the_forums_own_pictures_are_copied(self):
        smile = "https://openxtalk.org/forum/images/smilies/icon_e_smile.gif"
        own = "https://www.openxtalk.org/forum/a b.png?x=1&y=2"
        self.topic(1, f'<img class="smilies" src="{smile}" alt=":)">'
                      '<img src="https://www.openxtalk.org/forum/a b.png?x=1&amp;y=2">'
                      '<img src="https://openxtalk.org/forum/download/file.php?id=34">'
                      '<a href="https://openxtalk.org/big.zip">not a picture, left as a link</a>')
        forum = FakeForumFiles({34: (b"png", "a.png", "image/png")},
                               {smile: (b"gif", "image/gif"), own: (b"png", "image/png")})
        rel = FakeReleases()
        r = attachments.run(self.dir, forum, rel)
        self.assertEqual((r["copied"], r["pictures"]), (1, 2))
        pics = read_json(os.path.join(self.dir, "pictures.json"))
        self.assertEqual(sorted(pics), sorted([smile, own]))
        key = attachments.picture_key(own)
        self.assertEqual(pics[own]["url"], f"https://github.com/o/r/releases/download/pictures-{key[0]}/{key[:16]}-a-b.png")
        self.assertNotIn("https://openxtalk.org/big.zip", forum.asked)
        # Gone with its post.
        self.topic(1, f'<img class="smilies" src="{smile}">')
        attachments.run(self.dir, forum, rel)
        self.assertEqual(sorted(read_json(os.path.join(self.dir, "pictures.json"))), [smile])
        self.assertEqual(len(rel.assets), 1)

    def test_pictures_on_other_sites_are_never_copied(self):
        others = ["https://example.org/pics/a.png", "http://example.org/b.jpg",
                  "https://openxtalk.org.example.org/c.png", "https://notopenxtalk.org/d.png",
                  "https://example.org/openxtalk.org/e.png", "https://example.org/?https://openxtalk.org/f.png"]
        self.topic(1, "".join(f'<img src="{url}">' for url in others))
        forum = FakeForumFiles({}, {url: (b"png", "image/png") for url in others})
        rel = FakeReleases()
        r = attachments.run(self.dir, forum, rel)
        self.assertEqual((r["pictures"], r["pictures_left"]), (0, 0))
        self.assertEqual(forum.asked, [])
        self.assertEqual(rel.assets, {})
        self.assertEqual(read_json(os.path.join(self.dir, "pictures.json")), {})

    def test_copies_from_other_sites_are_removed(self):
        # The archive copied them until December 2026.
        smile = "https://openxtalk.org/forum/images/smilies/icon_e_smile.gif"
        far, gone = "https://example.org/a.png", "https://example.org/gone.png"
        self.topic(1, f'<img src="{smile}"><img src="{far}"><img src="{gone}">')
        rel = FakeReleases()
        write_json(os.path.join(self.dir, "pictures.json"), {
            smile: {"type": "image/gif", "size": 3, **rel.upload("pictures-0", "smile.gif", b"gif", "image/gif")},
            far: {"type": "image/png", "size": 3, **rel.upload("pictures-1", "a.png", b"png", "image/png")},
            gone: {"missing": "2026-12-20T00:00:00+00:00"}})
        r = attachments.run(self.dir, FakeForumFiles({}), rel)
        self.assertEqual(r["removed"], 2)
        self.assertEqual([a[1] for a in rel.assets.values()], ["smile.gif"])
        self.assertEqual(sorted(read_json(os.path.join(self.dir, "pictures.json"))), [smile])

    def test_clearing_needs_no_forum(self):
        # What a day does when the forum cannot be read: nothing is asked of
        # the forum, and everything that is still wanted stays, due or not.
        smile = "https://openxtalk.org/forum/images/smilies/icon_e_smile.gif"
        new, far = "https://openxtalk.org/forum/new.png", "https://example.org/a.png"
        self.topic(1, f'<img src="{smile}"><img src="{new}"><img src="{far}">'
                      '<img src="https://openxtalk.org/forum/download/file.php?id=34">'
                      '<a href="https://openxtalk.org/forum/download/file.php?id=35">not copied yet</a>')
        rel = FakeReleases()
        kept = {"name": "a.png", "type": "image/png", "size": 3, **rel.upload("attachments-000", "34-a.png", b"png", "image/png")}
        write_json(os.path.join(self.dir, "attachments.json"), {
            "9": {"name": "old.zip", "type": "application/zip", "size": 3,
                  **rel.upload("attachments-000", "9-old.zip", b"zip", "application/zip")},
            "34": kept})
        own = {"type": "image/gif", "size": 3, **rel.upload("pictures-0", "smile.gif", b"gif", "image/gif")}
        write_json(os.path.join(self.dir, "pictures.json"), {
            far: {"type": "image/png", "size": 3, **rel.upload("pictures-1", "a.png", b"png", "image/png")},
            "https://example.org/gone.png": {"missing": "2026-12-20T00:00:00+00:00"},
            smile: own})
        self.assertEqual(attachments.clear(self.dir, rel), 3)
        self.assertEqual(sorted(a[1] for a in rel.assets.values()), ["34-a.png", "smile.gif"])
        self.assertEqual(self.held(), {"34": kept})
        self.assertEqual(read_json(os.path.join(self.dir, "pictures.json")), {smile: own})
        self.assertEqual(attachments.clear(self.dir, rel), 0)

    def test_clear_only_asks_the_forum_nothing(self):
        far = "https://example.org/a.png"
        self.topic(1, f'<img src="{far}">')
        rel = FakeReleases()
        write_json(os.path.join(self.dir, "pictures.json"), {
            far: {"type": "image/png", "size": 3, **rel.upload("pictures-1", "a.png", b"png", "image/png")}})
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}), \
                mock.patch.object(attachments, "Releases", return_value=rel) as made, \
                mock.patch.object(attachments, "Forum", side_effect=AssertionError("the forum was asked")), \
                mock.patch.object(sys, "argv", ["attachments.py", "--repo", "o/r", "--data", self.dir, "--clear-only"]), \
                mock.patch.object(sys, "stderr", io.StringIO()) as said:
            attachments.main()
        made.assert_called_once_with("o/r", "t")
        self.assertEqual(rel.assets, {})
        self.assertEqual(said.getvalue(), "1 removed\n")

    def test_github_rate_limit_ends_the_run_cleanly(self):
        # The first full run died here: GitHub refused upload 3,882 with
        # 403 "secondary rate limit" and the step failed.
        self.topic(1, "".join(f'<a href="https://openxtalk.org/forum/download/file.php?id={i}">x</a>' for i in range(5)))
        forum = FakeForumFiles({i: (b"x", "f", "text/plain") for i in range(5)})

        class Limited(FakeReleases):
            def upload(self, tag, name, body, ctype):
                if len(self.assets) == 2:
                    raise attachments.RateLimited(name)
                return super().upload(tag, name, body, ctype)
        r = attachments.run(self.dir, forum, Limited())
        self.assertEqual((r["copied"], r["left"], r["limited"]), (2, 3, True))
        self.assertEqual(sorted(self.held()), ["0", "1"])  # the third is not marked missing

    def test_rate_limit_answers(self):
        import io
        import urllib.error

        def err(code, body=b"", **headers):
            return urllib.error.HTTPError("u", code, "x", headers, io.BytesIO(body))
        self.assertIsNone(attachments.rate_limit_wait(err(404), 0))
        self.assertIsNone(attachments.rate_limit_wait(err(403, b"Resource not accessible by integration"), 0))
        self.assertEqual(attachments.rate_limit_wait(err(403, b"You have exceeded a secondary rate limit"), 1), 120)
        self.assertEqual(attachments.rate_limit_wait(err(429, **{"Retry-After": "30"}), 0), 35)

        rel = attachments.Releases("o/r", "t")
        waits = []
        rel.sleep = waits.append
        calls = []

        def fake_open(req, timeout):
            calls.append(req.full_url)
            raise err(403, b"secondary rate limit", **{"Retry-After": "1"})
        real = attachments.urllib.request.urlopen
        attachments.urllib.request.urlopen = fake_open
        try:
            with self.assertRaises(attachments.RateLimited):
                rel._call("GET", "https://api.github.com/x")
        finally:
            attachments.urllib.request.urlopen = real
        self.assertEqual((len(calls), waits), (6, [6] * 6))
        rel.sleep = waits.append
        attachments.urllib.request.urlopen = lambda req, timeout: (_ for _ in ()).throw(
            err(403, b"rate limit", **{"Retry-After": "3600"}))
        try:
            with self.assertRaises(attachments.RateLimited):  # too long to wait in this run
                rel._call("GET", "https://api.github.com/x")
        finally:
            attachments.urllib.request.urlopen = real

    def fake_api(self, answers):
        """Releases whose HTTP calls are answered, in order, from `answers`."""
        import io
        import urllib.error
        rel = attachments.Releases("o/r", "t")
        rel._ids["attachments-000"] = 9
        rel.sleep = lambda s: None
        calls = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(req, timeout):
            calls.append((req.get_method(), req.full_url))
            a = answers.pop(0)
            if isinstance(a, int):
                raise urllib.error.HTTPError(req.full_url, a, "x", {}, io.BytesIO(b"{}"))
            if isinstance(a, Exception):
                raise a
            return Resp(json.dumps(a).encode() if a is not None else b"")
        real = attachments.urllib.request.urlopen
        attachments.urllib.request.urlopen = fake_open
        self.addCleanup(setattr, attachments.urllib.request, "urlopen", real)
        return rel, calls

    def test_a_half_sent_asset_is_sent_again(self):
        # The second full run stopped on 422: the first run had died in the
        # middle of uploading that file, leaving a broken asset of its name.
        import http.client
        rel, calls = self.fake_api([
            422,
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            [{"id": 5, "name": "7-a.png", "state": "starter", "size": 0}],
            None,
            {"id": 6, "browser_download_url": "https://github.com/o/r/releases/download/attachments-000/7-a.png"}])
        got = rel.upload("attachments-000", "7-a.png", b"png", "image/png")
        self.assertEqual(got["asset_id"], 6)
        self.assertEqual([c[0] for c in calls], ["POST", "GET", "GET", "DELETE", "POST"])

    def test_a_whole_existing_asset_is_kept(self):
        rel, calls = self.fake_api([
            422, [{"id": 5, "name": "7-a.png", "state": "uploaded", "size": 3,
                   "browser_download_url": "https://github.com/x"}]])
        self.assertEqual(rel.upload("attachments-000", "7-a.png", b"png", "image/png")["asset_id"], 5)
        self.assertEqual(len(calls), 2)

    def test_a_run_stops_at_its_limits(self):
        self.topic(1, "".join(f'<a href="https://openxtalk.org/forum/download/file.php?id={i}">x</a>' for i in range(10)))
        forum = FakeForumFiles({i: (b"x" * 100, "f", "text/plain") for i in range(10)})
        r = attachments.run(self.dir, forum, FakeReleases(), max_files=3)
        self.assertEqual((r["copied"], r["left"]), (3, 7))
        r = attachments.run(self.dir, forum, FakeReleases(), max_bytes=250)
        self.assertEqual((r["copied"], r["left"]), (3, 4))


class Build(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        data = os.path.join(self.dir, "data")
        os.makedirs(os.path.join(data, "topics"))
        forums = {"1": {"id": 1, "name": "Cat <b>", "parents": [], "subforums": [2], "order": 0, "description": ""},
                  "2": {"id": 2, "name": "Talk", "parents": [1], "subforums": [], "order": 1,
                        "description": "<script>x</script>About"}}
        write_json(os.path.join(data, "forums.json"), forums)
        write_json(os.path.join(data, "state.json"), {"topics": {}, "updated": "2026-12-21T02:00:00+00:00"})
        hostile = ('<a href="https://openxtalk.org/forum/viewtopic.php?p=501#p501">see</a>'
                   '<a href="https://forums.openxtalk.org/viewtopic.php?t=6">six</a>'
                   '<img src="x" onerror="alert(1)"><script>alert(2)</script>'
                   '<a href="javascript:alert(3)">j</a>'
                   '<img src="https://openxtalk.org/forum/download/file.php?id=34" class="postimage">'
                   '<img src="https://openxtalk.org/forum/download/file.php?id=35">'
                   '<img src="https://openxtalk.org/forum/a.png?x=1&amp;y=2">'
                   '<a href="https://openxtalk.org/forum/a.png?x=1&amp;y=2">l</a>'
                   '<img src="https://example.org/a.png?x=1&amp;y=2"><a href="https://example.org/a.png?x=1&amp;y=2">l</a>')
        write_json(os.path.join(data, "attachments.json"), {
            "34": {"url": "https://github.com/o/r/releases/download/attachments-000/34-a.png"},
            "35": {"missing": "2026-12-01T00:00:00+00:00"},
            "36": {"url": "javascript:alert(5)"}})
        write_json(os.path.join(data, "pictures.json"), {
            "https://openxtalk.org/forum/a.png?x=1&y=2": {"url": "https://github.com/o/r/releases/download/pictures-a/a.png"},
            "https://example.org/a.png?x=1&y=2": {"url": "https://github.com/o/r/releases/download/pictures-b/a.png"}})
        topics = {5: [(500, "hello"), (501, hostile)], 6: [(600 + i, f"n{i}") for i in range(51)]}
        for t, posts in topics.items():
            write_json(os.path.join(data, "topics", f"{t}.json"), {"id": t, "title": f"T{t} </title><script>alert(4)</script>", "forum": 2,
                       "posts": [{"id": p, "subject": "", "author": "<i>ann</i>", "author_id": 7,
                                  "time": "2026-12-01T10:00:00+00:00", "html": h, "attachments": "",
                                  "notices": []} for p, h in posts]})
        self.out = os.path.join(self.dir, "site")
        build_site.Site(data, self.out).build()

    def read(self, name):
        with open(os.path.join(self.out, name), encoding="utf-8") as f:
            return f.read()

    def test_pages_exist(self):
        for name in ("index.html", "latest.html", "f/1.html", "f/2.html", "t/5.html", "t/6.html",
                     "t/6-2.html", "search.json", "style.css", "search.js", ".nojekyll"):
            self.assertTrue(os.path.exists(os.path.join(self.out, name)), name)
        self.assertFalse(os.path.exists(os.path.join(self.out, "t/5-2.html")))

    def test_nothing_from_the_forum_runs(self):
        for name in ("index.html", "latest.html", "f/1.html", "f/2.html", "t/5.html"):
            page = self.read(name)
            self.assertNotIn("<script>alert", page, name)  # only ever shown as text
            self.assertNotIn(" onerror=", page, name)
            self.assertNotIn("javascript:", page, name)
            self.assertNotIn("<b>", page, name)
            self.assertNotIn("<i>ann", page, name)
            # Our own script tag is the only one, and only on the index.
            self.assertEqual(page.count("<script"), 1 if name == "index.html" else 0, name)
            self.assertIn("script-src 'self'; base-uri", page)
            # Inline styles only for the colours a post may keep (phpbb.SAFE_STYLE);
            # the CSP lets them through so coloured words keep their colour.
            self.assertIn("style-src 'self' 'unsafe-inline';", page)

    def test_forum_links_point_into_the_archive(self):
        page = self.read("t/5.html")
        self.assertIn('href="../t/5.html#p501"', page)
        self.assertIn('href="../t/6.html"', page)
        self.assertIn('<link rel="canonical" href="https://openxtalk.org/forum/viewtopic.php?t=5">', page)

    def test_copied_files_are_used(self):
        page = self.read("t/5.html")
        self.assertIn('<img src="https://github.com/o/r/releases/download/attachments-000/34-a.png" class="postimage">', page)
        self.assertIn('<img src="https://openxtalk.org/forum/download/file.php?id=35">', page)  # not copied yet
        self.assertIn('<img src="https://github.com/o/r/releases/download/pictures-a/a.png">', page)
        self.assertIn('<a href="https://openxtalk.org/forum/a.png?x=1&amp;y=2"', page)  # a link stays a link

    def test_pictures_on_other_sites_are_shown_from_there(self):
        page = self.read("t/5.html")
        # (even where a copy was made before the archive stopped copying them)
        self.assertIn('<img src="https://example.org/a.png?x=1&amp;y=2">', page)
        self.assertNotIn("pictures-b", page)
        self.assertIn('<a href="https://example.org/a.png?x=1&amp;y=2"', page)
        self.assertIn("img-src *", page)

    def test_index_says_when(self):
        self.assertIn("posts, last copied Dec 21, 2026 02:00 UTC.", self.read("index.html"))

    def test_search_index(self):
        rows = read_json(os.path.join(self.out, "search.json"))
        self.assertEqual(sorted(r[0] for r in rows), [5, 6])
        self.assertEqual(rows[0][2], "Talk")


if __name__ == "__main__":
    unittest.main()
