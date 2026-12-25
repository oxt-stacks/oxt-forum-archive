# OpenXTalk forum archive

A copy of every public post on the [OpenXTalk forum](https://openxtalk.org/forum/),
made once a day and published as plain web pages:
**https://oxt-stacks.github.io/oxt-forum-archive/**

It is there so the community's conversations are never lost, and so they
can be read and searched even when the forum is down. To post or reply,
use the forum itself.

## What is copied

Only what anyone can read without an account: forums open only to
members stay private. Each post keeps its
author, date and words, and every file attached to it is copied too, as
are the forum's own pictures, such as its smilies. Those are kept as
downloads of this repository's [releases](../../releases)
(`attachments-000`, `attachments-001`, ..., a thousand files each, and
`pictures-0` to `pictures-f`), because GitHub limits the size of a Pages
site and of a repository's history but not of its releases.

A picture that a post shows from another site is not copied, because it
belongs to somebody else. The archive's page shows it from that site, as
the forum does, for as long as it is there.

When a topic is removed from the forum, it and its files are removed
from the archive on the next run.

## How it works

Once a day [`archive.yml`](.github/workflows/archive.yml):

1. reads the forum's topic lists and re-reads every topic with a new
   post, plus the 250 topics checked longest ago (so every topic is
   read again about once a week and edits are caught), one page a second;
2. compares what it holds with the lists and with the forum's own
   sitemap, and fails, saying what is missing, when a topic has no copy
   or one with fewer posts than the forum says it has;
3. copies any attached file, and any picture of the forum's own, that it
   does not have yet into the releases (at most 1,500 a day unless a run
   is started by hand with a higher number), and deletes from them what
   it does not want any more (that also on a day when the forum cannot be
   read);
4. commits what changed to [`data/`](data/), one JSON file per topic;
5. builds the pages from `data/` and publishes them on GitHub Pages.

The forum's host sometimes answers in the forum's place, with a page
that says "One moment, please..." or with a bare "403 Forbidden". The
archiver asks again until the forum itself answers, and then stays on
the connection that reached it (`tools/forum.py` says why). When a
machine gets nowhere, the job goes on on another one, four in all. It is
also scheduled four times a day, and stops at once when there is a whole
copy less than 20 hours old.

The `data/` folder is the archive itself: its history shows every
day's changes, and anyone can download it.

## Is the forum up?

[`watch.yml`](.github/workflows/watch.yml) loads the forum's front page
and one topic every 15 minutes (`tools/check_forum.py`). When a page
cannot be had from two machines, or comes back as an error page instead
of the forum, it opens an issue titled **The forum is down**, which
emails everyone watching this repository. It closes the issue when the
forum answers again. It does the same with **The forum's archive is
behind** when the last whole copy is more than two days old. GitHub
sometimes runs scheduled jobs late, so short blips can be missed.

## Working on it

Python 3 standard library only.

```sh
python3 -m unittest discover -s tools/tests       # the tests (no network)
python3 tools/archive.py --data data              # bring data/ up to date (reads the forum)
python3 tools/build_site.py --data data --out site
python3 -m http.server -d site                    # look at it on http://localhost:8000
```

- `tools/forum.py` asks the forum for pages and files, and tells its
  answers from its host's.
- `tools/phpbb.py` reads forum pages into data and cleans post HTML
  against an allowlist.
- `tools/archive.py` decides what to read and writes `data/`.
- `tools/attachments.py` copies attached files and the forum's own
  pictures into the releases and records them in `data/attachments.json`
  and `data/pictures.json`.
- `tools/build_site.py` writes the site. Every word from the forum is
  escaped and every post cleaned again, so nothing a post contains can
  run on the archive's pages.
