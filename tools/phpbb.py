"""Read the pages of a phpBB 3 board (prosilver style) into plain data.

Every function here takes the HTML of one page and returns dicts and
lists; nothing here touches the network, so the tests can feed it saved
pages. The forum is the OpenXTalk board, but nothing is specific to it
beyond the prosilver markup.

Post bodies are kept as HTML, cleaned by `clean_html`: only an allowlist
of tags and attributes survives, so a post can never carry script into
the archive's pages, whatever the board let through.
"""

import html
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

# --------------------------------------------------------------------------
# Small helpers


def strip_sid(url):
    """Drop phpBB's session id from a link, which differs on every fetch."""
    url = re.sub(r"([?&])sid=[0-9a-f]{32}(&amp;|&)?", lambda m: m.group(1) if m.group(2) else "", url)
    return url.rstrip("?&")


def query_int(url, key):
    q = parse_qs(urlsplit(html.unescape(url)).query)
    try:
        return int(q[key][0])
    except (KeyError, ValueError, IndexError):
        return None


def text_of(fragment):
    """The visible text of a small HTML fragment, whitespace squeezed."""
    t = re.sub(r"<!--.*?-->", " ", fragment, flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def pagination(page, word):
    """(how many `word` there are in all, how many a page holds) as the first
    page of a list says it. The second is None when one page holds them all,
    and both are when the page says nothing.

    Counting the rows on a page would be wrong: a forum's announcements are
    shown on every page on top of its own topics. phpBB says the number in
    its page-jump box, but it draws that box only when there are more pages
    than it shows links to, which is seven here. For two to six pages the
    links themselves say it: the lowest is the second page's. (Until
    2026-12-25 only the box was read, so the archive held the first page of
    every topic and forum list that had two to six.)"""
    for block in subtrees(page, "div", cls="pagination"):
        m = re.match(r"\s*([\d,]+)\s+" + word, block)
        if not m:
            continue  # the page links of one topic in a forum's list
        jump = re.search(r'data-per-page="(\d+)"', block)
        starts = [int(jump.group(1))] if jump else [
            int(s) for s in re.findall(r"[?&;]start=(\d+)", block)]
        return int(m.group(1).replace(",", "")), min((s for s in starts if s > 0), default=None)
    return None, None


# --------------------------------------------------------------------------
# Subtree extraction: phpBB nests divs, so a regex cannot find where a
# post's content ends. This walks the tags and counts depth.

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr"}


class _Subtrees(HTMLParser):
    """Collects the raw source of every element matching `want(tag, attrs)`."""

    def __init__(self, want):
        super().__init__(convert_charrefs=False)
        self.want = want
        self.found = []
        self._stack = []  # (tag, start offset, collecting?)
        self._src = ""

    def feed_all(self, src):
        self._src = src
        self._lines = [0]
        for line in src.splitlines(keepends=True):
            self._lines.append(self._lines[-1] + len(line))
        self.feed(src)
        self.close()
        return self.found

    def _offset(self):
        line, col = self.getpos()
        return self._lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        start = self._offset()
        end_of_tag = start + len(self.get_starttag_text() or "")
        self._stack.append((tag, end_of_tag, self.want(tag, dict(attrs))))

    def handle_endtag(self, tag):
        # Close up to the matching open tag (tolerates unclosed <p> etc.).
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                here = self._offset()
                for t, begin, collect in self._stack[i:][::-1]:
                    if collect and t == tag:
                        self.found.append(self._src[begin:here])
                del self._stack[i:]
                return


def subtrees(src, tag, cls=None, id_prefix=None):
    def want(t, attrs):
        if t != tag:
            return False
        if cls and cls not in (attrs.get("class") or "").split():
            return False
        if id_prefix and not (attrs.get("id") or "").startswith(id_prefix):
            return False
        return True
    found = _Subtrees(want).feed_all(src)
    return found


# --------------------------------------------------------------------------
# Cleaning post HTML

ALLOWED = {
    "a": {"href", "title", "class"},
    "abbr": {"title"}, "b": set(), "blockquote": {"class"}, "br": set(),
    "cite": set(), "code": set(), "dd": {"class"}, "del": set(),
    "div": {"class"}, "dl": {"class"}, "dt": {"class"}, "em": {"class"},
    "h1": set(), "h2": set(), "h3": set(), "h4": set(), "h5": set(), "h6": set(),
    "hr": set(), "i": set(), "img": {"src", "alt", "title", "class", "width", "height"},
    "li": set(), "ol": {"start"}, "p": set(), "pre": set(), "s": set(),
    "small": set(), "span": {"class", "style"}, "strike": set(),
    "strong": {"class"}, "sub": set(), "sup": set(), "table": set(),
    "tbody": set(), "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"},
    "thead": set(), "tr": set(), "u": set(), "ul": set(),
}
# Whose content is dropped along with the tag.
DROP_WITH_CONTENT = {"script", "style", "iframe", "object", "embed", "form",
                     "noscript", "template", "svg", "math", "button", "select",
                     "textarea", "head", "title"}
SAFE_STYLE = re.compile(r"^\s*(color:\s*#[0-9a-fA-F]{3,6}|font-size:\s*\d{1,3}%|"
                        r"text-decoration:\s*underline)\s*;?\s*$")


def safe_url(url, base):
    """An absolute http(s) URL, or None. Relative links resolve on `base`."""
    url = html.unescape(url or "").strip()
    if not url or url.startswith("#"):
        return None
    absolute = urljoin(base, url)
    if urlsplit(absolute).scheme not in ("http", "https"):
        return None
    return strip_sid(absolute)


class _Cleaner(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.out = []
        self.open = []
        self.dropping = 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_WITH_CONTENT:
            if tag not in VOID:
                self.dropping += 1
            return
        if self.dropping or tag not in ALLOWED:
            return
        kept = []
        for name, value in attrs:
            if name not in ALLOWED[tag] or value is None:
                continue
            if name in ("href", "src"):
                value = safe_url(value, self.base)
                if value is None:
                    continue
            elif name == "style" and not SAFE_STYLE.match(value):
                continue
            elif name in ("width", "height", "colspan", "rowspan", "start") and not value.isdigit():
                continue
            kept.append(f' {name}="{html.escape(value, quote=True)}"')
        if tag == "a" and any(k.startswith(" href=") for k in kept):
            kept.append(' rel="nofollow ugc noopener"')
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.open and self.open[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in DROP_WITH_CONTENT:
            self.dropping = max(0, self.dropping - 1)
            return
        if self.dropping or tag not in ALLOWED or tag in VOID or tag not in self.open:
            return
        while self.open:
            t = self.open.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.dropping:
            self.out.append(html.escape(data, quote=False))

    def result(self):
        self.close()
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out)


def clean_html(fragment, base):
    c = _Cleaner(base)
    c.feed(fragment)
    return c.result().strip()


# --------------------------------------------------------------------------
# Pages

def _breadcrumb_forums(page):
    """[(forum id, name)] from the breadcrumbs, board index excluded."""
    return [(int(f), html.unescape(n)) for f, n in re.findall(
        r'data-forum-id="(\d+)"><a[^>]*><span itemprop="name">(.*?)</span>', page)]


def parse_index(page, base):
    """Top-level forums in board order, with descriptions."""
    forums = []
    for row in subtrees(page, "li", cls="row"):
        m = re.search(r'<a href="([^"]*viewforum\.php[^"]*)" class="forumtitle">(.*?)</a>(.*?)'
                      r'(?:<br />&vdash;|<div class="responsive-show"|</div>)', row, re.S)
        if not m:
            continue
        forums.append({"id": query_int(m.group(1), "f"), "name": text_of(m.group(2)),
                       "description": clean_html(m.group(3), base)})
    # Categories: the headers of the forum lists ("Start Here" etc.).
    cats = []
    for m in re.finditer(r'<div class="list-inner"><a href="([^"]*viewforum\.php[^"]*)">(.*?)</a>', page):
        cats.append({"id": query_int(m.group(1), "f"), "name": text_of(m.group(2))})
    return {"forums": forums, "categories": cats}


def parse_forum(page, base):
    """One page of a forum's topic list, and its subforums."""
    crumbs = _breadcrumb_forums(page)
    title = re.search(r'<h2 class="forum-title"><a href="([^"]*)">(.*?)</a></h2>', page, re.S)
    total, step = pagination(page, "topics?")
    out = {
        "id": query_int(title.group(1), "f") if title else None,
        "name": text_of(title.group(2)) if title else None,
        "parents": [f for f, _ in crumbs[:-1]],
        "subforums": [],
        "topics": [],
        "topic_total": total or 0,
        "step": step,
    }
    for row in subtrees(page, "li", cls="row"):
        sub = re.search(r'<a href="([^"]*viewforum\.php[^"]*)" class="forumtitle">(.*?)</a>(.*?)'
                        r'(?:<br />&vdash;|<div class="responsive-show"|</div>)', row, re.S)
        if sub:
            out["subforums"].append({"id": query_int(sub.group(1), "f"), "name": text_of(sub.group(2)),
                                     "description": clean_html(sub.group(3), base)})
            continue
        t = re.search(r'<a href="([^"]*viewtopic\.php\?t=[^"]*)" class="topictitle">(.*?)</a>', row, re.S)
        if not t:
            continue
        last = re.findall(r'viewtopic\.php\?p=(\d+)', row)
        replies = re.search(r'<dd class="posts">\s*(\d+)', row)
        out["topics"].append({
            "id": query_int(t.group(1), "t"),
            "title": text_of(t.group(2)),
            "last_post": int(last[-1]) if last else None,
            "replies": int(replies.group(1)) if replies else None,
            "moved": "topic_moved" in row,
        })
    return out


VIEW_COUNT = re.compile(r"\s*Viewed [\d,]+ times?")


def drop_view_counts(fragment):
    """phpBB prints how often each attachment was viewed; that number
    changes on every visit and would make every re-read look like an edit."""
    return VIEW_COUNT.sub("", fragment)


def parse_topic(page, base):
    """One page of a topic: its forum, title, total and posts."""
    crumbs = _breadcrumb_forums(page)
    title = re.search(r'<h2 class="topic-title"><a href="([^"]*)">(.*?)</a></h2>', page, re.S)
    total, step = pagination(page, "posts?")
    posts = []
    for block in subtrees(page, "div", cls="post", id_prefix="p"):
        pid = re.search(r'<div id="post_content(\d+)"', block) or re.search(r'id="profile(\d+)"', block)
        if not pid:
            continue
        author = re.search(r'<p class="author">.*?</p>', block, re.S)
        author = author.group(0) if author else ""
        who = re.search(r'<a href="([^"]*memberlist\.php\?mode=viewprofile[^"]*)"[^>]*class="username[^"]*">(.*?)</a>', author, re.S)
        guest = re.search(r'<span class="username[^"]*">(.*?)</span>', author, re.S)
        when = re.search(r'<time datetime="([^"]+)"', author)
        subject = re.search(r'<h3[^>]*>\s*<a[^>]*>(.*?)</a>', block, re.S)
        content = subtrees(block, "div", cls="content")
        notices = [text_of(n) for n in subtrees(block, "div", cls="notice")]
        attach = subtrees(block, "dl", cls="attachbox")
        posts.append({
            "id": int(pid.group(1)),
            "subject": text_of(subject.group(1)) if subject else "",
            "author": text_of(who.group(2)) if who else (text_of(guest.group(1)) if guest else "Guest"),
            "author_id": query_int(who.group(1), "u") if who else None,
            "time": when.group(1) if when else None,
            "html": drop_view_counts(clean_html(content[0], base)) if content else "",
            "attachments": drop_view_counts(clean_html("".join(f'<dl class="attachbox">{a}</dl>' for a in attach), base)) if attach else "",
            "notices": notices,
        })
    return {
        "id": query_int(title.group(1), "t") if title else None,
        "title": text_of(title.group(2)) if title else None,
        "forum": crumbs[-1][0] if crumbs else None,
        "post_total": total or len(posts),
        "step": step,
        "posts": posts,
    }


def message(page):
    """What phpBB says when it has no page to show, or None. (Only there: a
    post can say the same words.)"""
    m = re.search(r'<div class="panel" id="message">.*?<h2 class="message-title">.*?</h2>(.*?)</div>', page, re.S)
    return text_of(m.group(1)) if m else None


def is_missing(page):
    """phpBB's own words for a topic, post or forum that is gone (or not for guests)."""
    return bool(re.search(r"The requested topic does not exist|The requested post does not exist|"
                          r"You are not authorised to read this forum|"
                          r"The requested forum does not exist|The forum you selected does not exist",
                          message(page) or ""))
