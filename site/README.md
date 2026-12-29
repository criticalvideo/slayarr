# The site: slayarr.com

Plain files, no build step, like `web/`. It publishes itself: a push to
`master` that changes `site/`, `docs/` or `INSTALL.md` runs `.github/workflows/site.yml`, which takes
about half a minute and uses the repo secret `CLOUDFLARE_API_TOKEN` (Cloudflare Pages: Edit).

To look at it before pushing: `cp INSTALL.md docs/*.md site/docs/ && python3 -m http.server 8090 -d site` and open `localhost:8090`
(those copies in `site/docs/` are ignored by git).

## The story

The top of the home page and the three questions under it are acted out by `story.js`. The remote's
clicks are counted, not made up: it walks the on-screen keyboard to each letter.

## Recordings

Each feature on the home page shows a drawing until there's a recording for it. Drop a file in
`media/` with the feature's name and it takes the drawing's place, with no edit to the page:

| File | Feature |
| --- | --- |
| `media/cast.mp4` | Why can't I just cast it? |
| `media/railgun.mp4` | My mom can't work her TV. |
| `media/mcp.mp4` | Why can't I just ask my AI? |
| `media/search.mp4` | 01 Search, tap, watch |
| `media/sports.mp4` | 02 Sports, by team |
| `media/share.mp4` | 03 Send a link. They watch. |
| `media/epgenius.mp4` | 04 EPGenius, built in |

- `.mp4` is tried first, then `.webm`, then `.gif`. MP4 (H.264, no sound needed) is the one to
  make: a GIF of the same clip is ten times the size and looks worse.
- Videos play muted, on a loop, only while they're on screen.
- Any shape works (a phone's tall recording or a wide one): it's shown whole, up to about three
  quarters of the screen's height. Around 1000 pixels on the long side is plenty.
- Keep each under about 5 MB: Cloudflare Pages refuses a file over 25 MB, and phones on mobile
  data load all of them. `ffmpeg -i in.mov -an -vf scale=-2:1000 -crf 28 -movflags +faststart media/search.mp4`
  does it.
- A `media/search.jpg` beside the video is shown until it starts.

## The docs

`docs/` draws `INSTALL.md` and `docs/*.md`, the one copy (the groups in the side list are `GROUPS` in its page), with `md.js` (as much Markdown as those
files use: check the page after adding a new kind of thing to them). `install/` redirects to
`docs/?p=install`.

## Hidden from search engines for now

`_headers` tells Cloudflare Pages to send `X-Robots-Tag: noindex, nofollow` with every page, so
Google and the rest leave the site out. The site still works for anyone with the link. When it's
ready to be found, delete `_headers` and push.
