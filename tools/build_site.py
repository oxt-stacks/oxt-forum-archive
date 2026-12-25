"""Write the archive's static site from data/.

    python3 tools/build_site.py [--data data] [--out site]

Pages:
  index.html          every forum, by category, with counts
  latest.html         the newest posts across the board
  f/<forum>.html      a forum's topics, newest activity first (paged)
  t/<topic>.html      a topic's posts, oldest first (paged)
  search.json         topic titles, for the search box on the index

Every word from the forum is escaped here, and every post body is
cleaned again on the way out (`phpbb.clean_html`), so a hand-edited
data file cannot put script on a page either. Links between posts on
the forum are pointed at the archive's own pages where it holds them;
files attached on the forum are pointed at their copies
(tools/attachments.py), and a picture from another site is shown from
there; each page names its original with rel=canonical, so search
engines keep sending people to the forum itself while it is up.
"""

import argparse
import glob
import html
import json
import os
import re
import shutil
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attachments  # noqa: E402
import phpbb  # noqa: E402

FORUM = "https://openxtalk.org/forum/"
REPO = "https://github.com/oxt-stacks/oxt-forum-archive"
TOPICS_PER_PAGE = 50
POSTS_PER_PAGE = 50
LATEST = 100

esc = html.escape

CSS = """
:root{--bg:#fff;--fg:#1d1f23;--mute:#5d6470;--line:#d9dde3;--card:#f5f7fa;--link:#0b5cad;--quote:#eef1f5}
@media (prefers-color-scheme:dark){:root{--bg:#16181c;--fg:#e4e6ea;--mute:#9aa1ad;--line:#2e333b;--card:#1e2126;--link:#7ab4f5;--quote:#23272e}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:var(--link)}
header,main,footer{max-width:960px;margin:0 auto;padding:0 16px}
header{padding-top:16px;border-bottom:1px solid var(--line)}
header .site{font-weight:600;text-decoration:none;color:var(--fg)}
nav.crumbs{color:var(--mute);font-size:14px;margin:6px 0 12px}
h1{font-size:1.5rem;margin:16px 0 4px}
h2{font-size:1.15rem;margin:24px 0 8px}
.meta,.mute{color:var(--mute);font-size:14px}
ul.list{list-style:none;padding:0;margin:0}
ul.list li{padding:10px 0;border-bottom:1px solid var(--line)}
ul.list .title{font-weight:600}
article.post{border:1px solid var(--line);border-radius:8px;margin:14px 0;background:var(--card)}
article.post>.head{padding:8px 14px;border-bottom:1px solid var(--line);font-size:14px;color:var(--mute);display:flex;flex-wrap:wrap;gap:4px 12px}
article.post>.head strong{color:var(--fg)}
article.post>.body{padding:10px 14px;overflow-wrap:anywhere}
.body img{max-width:100%;height:auto}
.body blockquote{margin:8px 0;padding:6px 12px;background:var(--quote);border-left:3px solid var(--line)}
.body pre{background:var(--quote);padding:8px;overflow:auto;font-size:14px}
.body .codebox>p{margin:0;font-size:12px;color:var(--mute)}
.notice{font-size:13px;color:var(--mute);padding:0 14px 8px}
.attach{padding:0 14px 10px;font-size:14px}
.pages{margin:16px 0;display:flex;gap:6px;flex-wrap:wrap}
.pages a,.pages span{padding:2px 9px;border:1px solid var(--line);border-radius:6px;text-decoration:none}
.pages span{background:var(--card)}
input[type=search]{width:100%;padding:8px 10px;font:inherit;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg)}
footer{border-top:1px solid var(--line);margin-top:32px;padding:16px;color:var(--mute);font-size:14px}
"""

SEARCH_JS = """
(function(){
  var box=document.getElementById('q'),out=document.getElementById('hits'),all=null;
  function show(){
    var q=box.value.trim().toLowerCase();out.textContent='';
    if(!q||!all)return;
    var words=q.split(/\\s+/),n=0;
    for(var i=0;i<all.length&&n<100;i++){
      var t=all[i],s=t[1].toLowerCase(),ok=true;
      for(var w=0;w<words.length;w++)if(s.indexOf(words[w])<0){ok=false;break}
      if(!ok)continue;n++;
      var li=document.createElement('li'),a=document.createElement('a');
      a.href='t/'+t[0]+'.html';a.className='title';a.textContent=t[1];li.appendChild(a);
      var m=document.createElement('div');m.className='meta';m.textContent=t[2]+' \\u00b7 '+t[3];li.appendChild(m);
      out.appendChild(li);
    }
    if(!n){var li=document.createElement('li');li.className='mute';li.textContent='No topic title has those words.';out.appendChild(li)}
  }
  box.addEventListener('input',function(){
    if(all){show();return}
    fetch('search.json').then(function(r){return r.json()}).then(function(d){all=d;show()});
  });
})();
"""


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def when(iso):
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    return f"{d:%b} {d.day}, {d.year} {d:%H:%M} UTC"


def page(title, root, body, canonical=None, crumbs=()):
    trail = " &rsaquo; ".join([f'<a href="{root}index.html">Forum archive</a>'] +
                              [f'<a href="{root}{h}">{esc(n)}</a>' if h else esc(n) for n, h in crumbs])
    canon = f'<link rel="canonical" href="{esc(canonical)}">' if canonical else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; img-src * data:; media-src *; style-src 'self' 'unsafe-inline'; script-src 'self'; base-uri 'none'; form-action 'none'">
<title>{esc(title)} - OpenXTalk forum archive</title>{canon}
<link rel="stylesheet" href="{root}style.css"></head>
<body><header><a class="site" href="{root}index.html">OpenXTalk forum archive</a>
<nav class="crumbs">{trail}</nav></header>
<main>
{body}
</main>
<footer>A copy of the public posts on the <a href="{FORUM}">OpenXTalk forum</a>, made once a day.
To post or reply, use the forum. <a href="{REPO}">How this archive is made</a>.</footer>
</body></html>
"""


def pager(root, base, n, total):
    if total <= 1:
        return ""
    links = []
    for i in range(1, total + 1):
        name = f"{base}.html" if i == 1 else f"{base}-{i}.html"
        links.append(f"<span>{i}</span>" if i == n else f'<a href="{root}{name}">{i}</a>')
    return f'<nav class="pages">{"".join(links)}</nav>'


class Site:
    def __init__(self, data, out):
        self.out = out
        self.forums = {int(k): v for k, v in load(os.path.join(data, "forums.json")).items()}
        state = load(os.path.join(data, "state.json"))
        self.updated = state.get("updated", "")
        files = os.path.join(data, "attachments.json")
        self.files = {int(k): v["url"] for k, v in (load(files) if os.path.exists(files) else {}).items()
                      if v.get("url", "").startswith("https://github.com/")}
        pics = os.path.join(data, "pictures.json")
        self.pictures = {k: v["url"] for k, v in (load(pics) if os.path.exists(pics) else {}).items()
                         if v.get("url", "").startswith("https://github.com/") and attachments.OWN_PICTURE.match(k)}
        self.topics = {}
        for path in glob.glob(os.path.join(data, "topics", "*.json")):
            t = load(path)
            if t.get("posts"):
                self.topics[int(t["id"])] = t
        self.post_page = {}  # post id -> (topic id, page number)
        for tid, t in self.topics.items():
            for i, p in enumerate(t["posts"]):
                self.post_page[p["id"]] = (tid, i // POSTS_PER_PAGE + 1)
        self.by_forum = {}
        for t in self.topics.values():
            self.by_forum.setdefault(t.get("forum"), []).append(t)
        for ts in self.by_forum.values():
            ts.sort(key=lambda t: t["posts"][-1].get("time") or "", reverse=True)

    # Links -------------------------------------------------------------

    def topic_href(self, root, tid, n=1, anchor=""):
        return f"{root}t/{tid}{'' if n == 1 else f'-{n}'}.html{anchor}"

    def local_link(self, url, root):
        """The archive's page or copied file for a forum link, or None."""
        f = attachments.FILE_LINK.match(url)
        if f:
            return self.files.get(int(f.group(1)))
        m = re.match(r"https?://(?:forums\.openxtalk\.org/|(?:www\.)?openxtalk\.org/forum/)(viewtopic|viewforum)\.php\?(.*)$", url)
        if not m:
            return None
        u = html.unescape(url)
        if m.group(1) == "viewforum":
            f = phpbb.query_int(u, "f")
            return f"{root}f/{f}.html" if f in self.forums else None
        p = phpbb.query_int(u, "p")
        if p and p in self.post_page:
            tid, n = self.post_page[p]
            return self.topic_href(root, tid, n, f"#p{p}")
        t = phpbb.query_int(u, "t")
        if t and t in self.topics:
            return self.topic_href(root, t)
        return None

    def body(self, fragment, root):
        clean = phpbb.clean_html(fragment, FORUM)
        clean = clean.replace("<a>Select all</a>", "")

        def swap(m):
            url = html.unescape(m.group(2))
            local = self.pictures.get(url) if m.group(1) == "src" else None
            local = local or self.local_link(url, root)
            return f'{m.group(1)}="{esc(local)}"' if local else m.group(0)
        return re.sub(r'(?<= )(href|src)="([^"]*)"', swap, clean)

    # Pages -------------------------------------------------------------

    def write(self, name, text):
        path = os.path.join(self.out, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def forum_crumbs(self, fid, last_linked=True):
        chain = [p for p in self.forums.get(fid, {}).get("parents", []) if p in self.forums]
        crumbs = [(self.forums[p]["name"], f"f/{p}.html") for p in chain]
        if fid in self.forums:
            crumbs.append((self.forums[fid]["name"], f"f/{fid}.html" if last_linked else None))
        return crumbs

    def counts(self, fid):
        """Topics and posts in a forum and its subforums."""
        ts = self.by_forum.get(fid, [])
        topics, posts = len(ts), sum(len(t["posts"]) for t in ts)
        for s in self.forums.get(fid, {}).get("subforums", []):
            a, b = self.counts(s)
            topics, posts = topics + a, posts + b
        return topics, posts

    def forum_items(self, ids, root):
        items = []
        for fid in ids:
            f = self.forums.get(fid)
            if not f:
                continue
            topics, posts = self.counts(fid)
            desc = phpbb.text_of(f.get("description", ""))
            items.append(f'<li><a class="title" href="{root}f/{fid}.html">{esc(f["name"])}</a>'
                         + (f'<div>{esc(desc)}</div>' if desc else "")
                         + f'<div class="meta">{topics} topics &middot; {posts} posts</div></li>')
        return "".join(items)

    def index(self):
        roots = sorted((f for f in self.forums.values() if not f.get("parents")), key=lambda f: f["order"])
        parts = []
        total_posts = sum(len(t["posts"]) for t in self.topics.values())
        copied = f", last copied {esc(when(self.updated))}" if self.updated else ""
        parts.append(f"<h1>OpenXTalk forum archive</h1><p class=\"mute\">{len(self.topics)} topics and "
                     f"{total_posts} posts{copied}. "
                     f'<a href="latest.html">Newest posts</a></p>')
        parts.append('<input type="search" id="q" placeholder="Find a topic by its title" aria-label="Find a topic">'
                     '<ul class="list" id="hits"></ul>')
        for f in roots:
            if f.get("subforums") and not self.by_forum.get(f["id"]):
                parts.append(f'<h2><a href="f/{f["id"]}.html">{esc(f["name"])}</a></h2>'
                             f'<ul class="list">{self.forum_items(f["subforums"], "")}</ul>')
            else:
                parts.append(f'<ul class="list">{self.forum_items([f["id"]], "")}</ul>')
        self.write("index.html", page("Forum archive", "", "\n".join(parts) +
                                      '<script src="search.js"></script>', canonical=FORUM + "index.php"))

    def forum_pages(self):
        for fid, f in self.forums.items():
            ts = self.by_forum.get(fid, [])
            pages = max(1, -(-len(ts) // TOPICS_PER_PAGE))
            for n in range(1, pages + 1):
                body = [f"<h1>{esc(f['name'])}</h1>"]
                if n == 1 and f.get("subforums"):
                    body.append(f'<h2>Subforums</h2><ul class="list">{self.forum_items(f["subforums"], "../")}</ul>')
                if ts:
                    body.append("<h2>Topics</h2>" if f.get("subforums") else "")
                    rows = []
                    for t in ts[(n - 1) * TOPICS_PER_PAGE:n * TOPICS_PER_PAGE]:
                        first, last = t["posts"][0], t["posts"][-1]
                        rows.append(f'<li><a class="title" href="../t/{t["id"]}.html">{esc(t["title"] or "")}</a>'
                                    f'<div class="meta">by {esc(first["author"])} &middot; {len(t["posts"]) - 1} replies'
                                    f' &middot; last post {esc(when(last.get("time")))} by {esc(last["author"])}</div></li>')
                    body.append(f'<ul class="list">{"".join(rows)}</ul>')
                    body.append(pager("../", f"f/{fid}", n, pages))
                name = f"f/{fid}.html" if n == 1 else f"f/{fid}-{n}.html"
                self.write(name, page(f["name"], "../", "\n".join(body),
                                      canonical=f"{FORUM}viewforum.php?f={fid}" + (f"&start={(n - 1) * 20}" if n > 1 else ""),
                                      crumbs=self.forum_crumbs(fid, last_linked=False)[:-1] + [(f["name"], None)]))

    def post_html(self, p, root, link_topic=None):
        head = [f"<strong>{esc(p['author'])}</strong>", esc(when(p.get("time")))]
        if link_topic:
            head.append(f'in <a href="{self.topic_href(root, *self.post_page[p["id"]], anchor="#p" + str(p["id"]))}">'
                        f'{esc(link_topic)}</a>')
        else:
            head.append(f'<a href="#p{p["id"]}">#{p["id"]}</a>')
        head.append(f'<a href="{FORUM}viewtopic.php?p={p["id"]}#p{p["id"]}">on the forum</a>')
        notices = "".join(f'<div class="notice">{esc(n)}</div>' for n in p.get("notices", []))
        attach = f'<div class="attach">{self.body(p["attachments"], root)}</div>' if p.get("attachments") else ""
        return (f'<article class="post" id="p{p["id"]}"><div class="head">{" ".join(head)}</div>'
                f'<div class="body">{self.body(p.get("html", ""), root)}</div>{attach}{notices}</article>')

    def topic_pages(self):
        for tid, t in self.topics.items():
            posts = t["posts"]
            pages = max(1, -(-len(posts) // POSTS_PER_PAGE))
            crumbs = self.forum_crumbs(t.get("forum"))
            for n in range(1, pages + 1):
                chunk = posts[(n - 1) * POSTS_PER_PAGE:n * POSTS_PER_PAGE]
                body = [f"<h1>{esc(t['title'] or '')}</h1>",
                        f'<p class="meta">{len(posts)} posts &middot; <a href="{FORUM}viewtopic.php?t={tid}">'
                        f"Read it on the forum</a></p>",
                        pager("../", f"t/{tid}", n, pages)]
                body += [self.post_html(p, "../") for p in chunk]
                body.append(pager("../", f"t/{tid}", n, pages))
                name = f"t/{tid}.html" if n == 1 else f"t/{tid}-{n}.html"
                self.write(name, page(t["title"] or f"Topic {tid}", "../", "\n".join(body),
                                      canonical=f"{FORUM}viewtopic.php?t={tid}" + (f"&start={(n - 1) * 20}" if n > 1 else ""),
                                      crumbs=crumbs + [(t["title"] or "", None)]))

    def latest(self):
        everything = [(p, t) for t in self.topics.values() for p in t["posts"]]
        everything.sort(key=lambda pt: (pt[0].get("time") or "", pt[0]["id"]), reverse=True)
        body = ["<h1>Newest posts</h1>"] + [self.post_html(p, "", link_topic=t["title"]) for p, t in everything[:LATEST]]
        self.write("latest.html", page("Newest posts", "", "\n".join(body), crumbs=[("Newest posts", None)]))

    def search(self):
        rows = []
        for t in sorted(self.topics.values(), key=lambda t: t["posts"][-1].get("time") or "", reverse=True):
            forum = self.forums.get(t.get("forum"), {}).get("name", "")
            rows.append([t["id"], t["title"] or "", forum, when(t["posts"][-1].get("time"))[:12]])
        self.write("search.json", json.dumps(rows, ensure_ascii=False, separators=(",", ":")))

    def build(self):
        if os.path.isdir(self.out):
            shutil.rmtree(self.out)
        os.makedirs(self.out)
        self.write("style.css", CSS.lstrip())
        self.write("search.js", SEARCH_JS.lstrip())
        self.write(".nojekyll", "")
        self.index()
        self.forum_pages()
        self.topic_pages()
        self.latest()
        self.search()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="site")
    args = ap.parse_args()
    site = Site(args.data, args.out)
    if not site.topics:
        sys.exit("no topics in the data; refusing to build an empty archive")
    site.build()
    print(f"built {len(site.topics)} topics into {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
