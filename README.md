<h1 align="center"><img src="web/logo.svg" width="260" alt="slayarr" /></h1>

<p align="center"><b>Your IPTV playlist, Plex, Jellyfin and Emby behind one search box.</b><br />Type a team or a title and it plays.</p>

<p align="center"><img src=".github/slayarr.webp" width="720" alt="Typing departed on a TV with a remote takes 39 clicks. In slayarr, tapping MOVIES, typing parted and tapping The Departed takes 8 taps, and it's playing on the TV." /></p>

<p align="center">
  <img src=".github/search.webp" width="31%" alt="On an iPhone, typing brakingbad in the TV tab finds Breaking Bad." />
  <img src=".github/sports.webp" width="31%" alt="The SPORTS tab: today's games with scores, odds and the channels each one is on." />
  <img src=".github/player.webp" width="31%" alt="The player: Predators at Lightning, with the win chances and betting numbers under the video." />
</p>

<p align="center"><a href="INSTALL.md"><b>Install it</b></a> · <a href="https://slayarr.com">slayarr.com</a> · <a href="https://slayarr.com/docs/">Docs</a></p>

## What's in here

- **indexer/**: syncs the provider's catalog and guide, serves the app and its API (`/idx/`).
- **remux/**: ffmpeg sidecar (`/remux/`). It copies video, converts audio to AAC, and serves
  MPEG-TS, fMP4 or HLS. It uses an NVIDIA GPU only when video has to be re-encoded.
- **web/**: the app (`/tv/`) and the player (`/tv/player/`). Plain files, no build step.
- **gateway/**: Caddy. One port in front of everything, optionally with HTTPS.

## Requirements

It's light: the cost is the video streams themselves, so it comes down to how many people
watch at once and your upload speed.

| | Minimum | Comfortable |
| --- | --- | --- |
| CPU | 2 cores, x86-64 or ARM64 | 4+ cores, or an NVIDIA GPU with NVENC |
| RAM | 1 GB | 2–4 GB (big catalogs, several viewers) |
| Disk | 5 GB free | 20+ GB free |
| Upload | 10 Mbps (1–2 viewers) | about 10 Mbps per viewer at once |
| Software | Linux, Docker Compose v2 | same |

- **The indexer** uses about 550 MB of RAM with a big catalog (about 30,000 channels and
  80,000 movies and shows, Plex included), less with smaller ones, and close to no CPU.
- **Each stream** costs a few percent of a core when the video is copied, which is the usual
  case. Re-encoding video (only for what a device can't play, such as 4K HEVC in a
  non-Apple browser) takes 3–4 CPU cores per 1080p stream, or next to nothing on an NVIDIA
  GPU. A Raspberry Pi 4/5 or a small VPS is fine for one or two viewers, but it can't
  re-encode in real time.
- **Bandwidth** decides how many can watch: every stream comes into the box and goes back
  out at full bitrate (typical TV 3–8 Mbps, movies up to 20+, 4K far more).
- **Disk:** while a movie plays, the part already watched stays in the sidecar's `/tmp`
  until 10 minutes after the last request, up to a few GB per stream. Keep it on disk,
  not a RAM tmpfs.
- **Your provider** usually caps simultaneous connections per account, often a tighter
  limit than your hardware.
- **A VPN on the server** has to leave the tunnel's traffic alone (split tunneling), or
  every stream slows to a crawl.
- **Cloudflare Tunnel** is the easy way in from outside, but Cloudflare restricts video on its
  Free, Pro and Business plans ([docs/tunnel.md](docs/tunnel.md)). Keep home viewing out of it
  with [Home traffic routing](docs/home-video.md), or use a direct port with HTTPS
  (`SITE_ADDRESS=tv.example.com`).

## Quick start

**The short way is one container: [INSTALL.md](INSTALL.md)** (Docker, Unraid, a NAS, a Cloudflare
Tunnel). What follows builds it from this repository, each part in its own container.

Needs Docker with Compose v2 on Linux (the services use host networking).

```bash
git clone https://github.com/criticalvideo/slayarr && cd slayarr
cp .env.example .env      # nothing to fill in to start
docker compose up -d --build
```

Open `http://<server>:8080/tv/` from a computer or phone at home. A new server is nobody's: the
first one to open it on its home network becomes its owner and chooses their key, and the page asks the rest (your
playlist, Plex, Jellyfin or Emby; your city for local stations; the apps). From anywhere else it
asks for the setup code in the log first (`docker compose logs indexer`). The first catalog sync
takes a minute or two. Then `/users add <name>` makes a key and an invite link for each person
who should use it.

Setting `ADMIN_KEY` in `.env` works as before, in place of becoming the owner in the browser:
open the app and type `/key <ADMIN_KEY>`. An owner who lost their key
gives the server a new one: `docker compose exec indexer owner-key "a new key"`.

## Reaching it

Everything goes through the gateway, so you only expose one thing:

| Setup | `.env` | Notes |
| --- | --- | --- |
| LAN only | `SITE_ADDRESS=:8080` (default) | `http://server:8080/tv/`. Without HTTPS the offline cache is off |
| Cloudflare Tunnel, run here | `COMPOSE_PROFILES=tunnel`, `TUNNEL_TOKEN=...` | In the Cloudflare dashboard, point the tunnel's public hostname at `http://localhost:8080` |
| Home traffic routing, around the tunnel | `HOME_PORT` (8443) | Settings › Your server › Home traffic routing: [docs/home-video.md](docs/home-video.md) |
| Cloudflare Tunnel you already run | nothing | Point one hostname (or a path rule for `^/(tv\|idx\|remux)`) at `http://localhost:8080` |
| Your own domain, HTTPS | `SITE_ADDRESS=tv.example.com` | DNS must point at the server, with ports 80/443 open; Caddy gets the certificate |
| Behind your own reverse proxy | `SITE_ADDRESS=:8080` | Proxy everything to `:8080`, and keep the `Host` header and streaming (no buffering) |

## Sign-in

`AUTH` applies to the app, the catalog and the sidecar:

- `key` (the default): the app asks once for a key.
  - `ADMIN_KEY` is yours alone. It also unlocks the admin commands below.
  - `/users add mom` makes a key for one person and shows its invite link once (the key rides
    after `#`, so it never reaches a server log). `/users reset mom` replaces it,
    `/users revoke mom` cuts them off, and `/users` lists everyone with when they were last seen.
  - `APP_KEY` is an optional shared key for everyone who has it (changing it signs them all out).
  - Anyone signed in with a user key can `/invite` their own devices.
- `basic`: the browser asks for a login from `BASIC_AUTH` (`me:pw,mom:pw2`). `ADMIN_KEY` still
  works through `/key`.
- `none`: open. Use it only when something in front (Cloudflare Access, a VPN) already requires a login.

Play links carry a play pass (`p=`) instead of a key: shared links, Chromecast and AirPlay
work without signing in, but only while the key that made the link is valid. Revoking or
resetting a key, or changing `APP_KEY`, stops its links. Deleting `link_secret` in the
indexer's data volume stops every link at once. Only the sidecar can turn a play link into the
provider's address (it contains your provider password). Other sources (any HLS/DASH/MKV URL
pasted into the player) need a key or login.

### Admin

| Command | |
| --- | --- |
| `/users`, `/users add\|reset\|revoke <name>` | Keys for each person |
| `/admin`, `/admin <feature> on\|off` | Switch a feature off or on for everyone |
| `/sessions`, `/sessions stop <id>` | Who is streaming what right now: device, IP, bandwidth, the provider's connections in use; refreshes every 5 s until you type |
| `/usage`, `/usage week\|month` | The provider's connections in use over time, and by weekday and hour |
| `/logs`, `/logs <n>\|clear` | What the players recorded: switch on Record in the player's Debug panel (log tab), and every player on that device sends its log here for 12 hours, next episodes and reloads included |

`/sessions` counts what goes through the sidecar (every play from the app). The provider's
connections it can't explain (Dispatcharr, a direct link, another app) show as one extra line.

`/usage` (`day`, `week` or `month`) is the history: the indexer asks the provider how many
connections are in use once a minute and keeps 180 days (`usage.log` in the data volume). One
chart shows each stretch's peak against your limit, slayarr's streams and the others apart; a
weekday-by-hour grid over the last 8 weeks shows the busy hours and marks the ones that hit the limit.

Features, each on unless `.env` sets it to `0` (then the admin can't turn it back on):

| Feature | `.env` | What it is |
| --- | --- | --- |
| `kalshi` | `FEATURE_KALSHI` | Advanced odds analytics: Kalshi win chances in the player |
| `server_audio` | `FEATURE_SERVER_AUDIO` | Boost, leveler, EQ and clear voice done by the sidecar (iPhone, AirPlay, Chromecast) |
| `catchup` | `FEATURE_CATCHUP` | Rewind channels that keep an archive |
| `list` | `FEATURE_LIST` | Watch lists: save titles for later |
| `skips` | `FEATURE_SKIPS` | Skip intro / Skip credits for episodes |
| `skips_listen` | `FEATURE_SKIPS_LISTEN` | ...for episodes TheIntroDB doesn't know: listen to parts of them |

## Sports leagues

`SPORTS_LEAGUES` sets which leagues the SPORTS tab can offer at all, and `SPORTS_DEFAULT`
which of those someone sees before picking their own (default `nfl,ncaaf,nba,ncaab,nhl,mlb`).
Picks made under **+ leagues** are saved with your key, so they follow you to every device
(everyone on the shared key shares one set).

## Sports feed

The schedules, scores, odds and Kalshi chances come from the **sports feed**, the
only part of slayarr that asks the public sources (ESPN, lightsouts.com, supermotocross.com,
Kalshi, and TheSportsDB for boxing). UFC, PFL and boxing cards show as their prelims and main
card, and searching any fighter on the card finds it. When a source changes or drops a league,
it's fixed once in the feed, and every server and app reading it carries on. Every server reads
the central one, `https://sports.slayarr.com`, by default; `SPORTS_FEED` points at another
(`off`: no sports tab). The feed isn't part of the server and its code isn't in this repo: it
runs on its own. Schedules are free; live scores, odds and Kalshi are Premium, free for now: the owner turns it on in Settings › slayarr Premium.

## Sports streams

A game's streams are the provider's event channels named for it ("Browns at Titans") and the
channels whose TV guide lists it near its start: the local CBS carrying your regional NFL game,
the race on NBC when the only event streams are onboard cameras. With hundreds of locals listing
the same game, **your home market's** come first: `/market` picks it on each device (a state,
then a city), or set `SPORTS_MARKET` (`IA`, `Des Moines`, or `IA, Des Moines`) for everyone.

## Sports odds

The SPORTS tab shows ESPN's line and moneyline on each game ("-305 ML +245", soccer
"+135 D+265 +190"); tap a live game's line for the live one. A game opened from there shows
them under the title in the player too (a pill at the top in fullscreen), where a tap does the
same. Streams run behind, so a live line can give the score away: `/odds off` (or Settings ›
Odds in the player, key O) hides them on that device.

**Advanced analytics** (feature `kalshi`): under the line, the player charts each team's win
chance minute by minute from [Kalshi](https://kalshi.com)'s game markets (its public API, no
account): up is the home team, down the away team (soccer: a line each, the draw is the rest),
with the 50% line and the start marked. It says the chance now and the favourite's at the start;
hover or drag along the chart for any minute. It refreshes every 30 seconds while the player is
on screen and playing. Games are matched to markets by date and team names (most leagues are
listed a week or two ahead, college basketball 2-5 days). The indexer shares one cache between
viewers and stays under 2 requests a second to Kalshi. Per device: `/odds analytics on|off`
or Settings › Odds › Advanced analytics; for everyone: `/admin kalshi off`, or
`FEATURE_KALSHI=0` in `.env` to keep it off.

## Audio: boost, leveler, EQ, clear voice

Settings › Audio in the player. On a computer the browser does it (instantly, with Web Audio).
Safari, iPhone and AirPlay can't process HLS sound in the page, so there (and on a TV you cast to)
the sidecar does it (feature `server_audio`): boost in steps (+3/+6/+9 dB), the same leveler and
EQ, and **Clear voice** (centre channel up, surrounds down; shown for tracks with more than two
channels, also on a computer). Changes apply when you close Settings: the video restarts where
it was (live restarts live). Trade-off: while any of it is on, that stream's sound is stereo AAC
(Dolby passthrough and 5.1 to a receiver are given up, and `AUDIO_CHANNELS` doesn't apply);
everything off plays exactly as before. It costs about 3% of a CPU core per stream. For everyone:
`/admin server_audio off` (the controls then say so), or `FEATURE_SERVER_AUDIO=0` in `.env`.

## Rewind (catch-up)

Channels whose provider keeps an archive are marked ↺ (feature `catchup`). Press and hold one ›
**Rewind…**: 15 min, 30 min or 1 hour ago, or any hour back to about a day and a half (a
provider's "2 days" really reaches about 32 hours). It plays like a movie from there up to now,
so you can scrub forward; at the end, tap the channel again for live. On the SPORTS tab, a game
that's on or finished lately on a channel with an archive (ESPN, FS1, SEC Network…) gets
**↺ from the start**. No guide needed. One rewind per channel at a time: the provider ends the
older one when someone else rewinds the same channel. For everyone: `/admin catchup off`, or
`FEATURE_CATCHUP=0` in `.env`.

## Gaps in live video

Providers sometimes stop sending a live channel for a while, or drop the connection. Apple's
player on an AirPlay TV gives up about 13 seconds after it runs out, and that used to end the
cast. Now the sidecar writes a live channel's playlist itself, and when the provider stops
sending, the player or TV is handed a card in its place:

```
Lightning @ Canadiens

Your provider stopped sending video.
Waiting for it · 0:14
```

When the video comes back, the game carries on after the card; a dropped connection is opened
again by the sidecar. After 3 minutes with nothing, a last card says it gave up and the stream
ends. A cast from the server is then left stopped on the remote ("Your provider stopped sending
it. Play tries again.") instead of being started over. A TV gets the card as soon as it's
about to run out, because a TV quits: one the server plays on, and one a phone handed its
channel to over AirPlay or Chromecast. A phone or a computer playing for itself only stalls
and carries on, so there the card waits until the provider has sent nothing for 15 seconds:
a channel that comes in fits and starts shows a spinner for a moment at most, never the card. Live Chromecast casts from the server get it
too (they now play the sidecar's live HLS). It's for live channels played through the sidecar
(a browser on an iPhone, the apps with a server, AirPlay, Chromecast and Roku from the server),
not the apps on their own. On unless turned off, per device: Settings › Fill gaps in live video,
or `/gaps off` (it then stalls as before).

## Watch list

Everyone with a key gets their own list (feature `list`), kept on the server so it follows
them to every device. Save a name, a note or a link (a YouTube clip's title is looked up); a
name that's in the catalog links straight to the movie or show, one that isn't waits there and
links itself once it shows up. The API, for shortcuts and scripts:
`GET /idx/list?add=<text>` with the key in `X-Key` (`&fmt=text` answers with a sentence).
For everyone: `/admin list off`, or `FEATURE_LIST=0` in `.env`.

## Watch together

Under any movie, episode or rewind, **Watch together** starts a party and shares its link
(feature `together`). Whoever opens it gives a name and joins at the same spot; from then on
play, pause and skips from anyone happen for everyone, and when someone's stream is loading the
others wait for them. Small drift is fixed by playing a few percent faster or slower, so nobody
sees a jump. Reactions (😂 🔥 …) float up on everyone's screen. The link works like any shared
link (its play pass is the way in), and parties survive a server restart: the players make the
room again. Set `DISCORD_WEBHOOK` and a party can be posted to a Discord channel, with a poster
and a join link; the post keeps up with who's watching. Live channels aren't synced (live is
already the same for everyone). For everyone: `/admin together off`, or `FEATURE_TOGETHER=0`.

## Skip intro, skip credits

While an episode's intro, recap or end credits play, a **Skip intro** / **Skip recap** /
**Skip credits** button shows (**Next episode** when the credits run to the end); tick **Skip
intros and credits** under the episode to have it done by itself. Where the times come from,
cheapest first:

1. **[TheIntroDB](https://theintrodb.org)**, community timestamps looked up by the show's TMDB
   id (the provider gives one for every show). Free, no key, and nothing from the provider.
   They're for someone's copy of the episode, so they can be a second or two off yours.
2. **Plex's own markers**, for Plex episodes (on servers that detect intros and credits).
3. **Listening**, for provider episodes the database doesn't know. Episodes of a season share a
   theme song and credits music, so the sidecar fingerprints the audio of an episode's first 4
   and last 3 minutes (Chromaprint, built into ffmpeg) and finds the stretch that sounds the
   same in a neighbouring episode. This downloads those minutes from the provider (video too:
   it's interleaved), so it only happens while two connections are free, one episode at a time,
   at most `SKIPS_LISTEN_PER_DAY` (20) episodes a day, and each episode only once.

Playing an episode also looks up the next one, so its markers are usually ready when autoplay
gets there. Results are kept in `skips.json` (and fingerprints in `fp/`) in the data directory.
For everyone: `/admin skips off` (all of it) or `/admin skips_listen off` (the database and Plex
only), or `FEATURE_SKIPS=0` / `FEATURE_SKIPS_LISTEN=0`.

## AI assistant (MCP)

The server exposes a built-in MCP endpoint at `https://<your-server>/mcp` (OAuth 2.1 + `Authorization: Bearer <key>`) so Claude, ChatGPT, Grok or Claude Code can search your library, check live games, manage your watch list, create share links, and cast to your TVs. It starts admin-only (`mcp_users` off) until you turn on **Let everyone on this server use it** in Settings › **AI assistant** (or `/admin mcp_users on`). Full setup, including the public HTTPS (port 443) requirement for cloud/voice assistants, is in [docs/mcp.md](docs/mcp.md).

## Casting from the server & Auto Casting

Enable `COMPOSE_PROFILES=cast` (or `--network host` in the one-image container) so the server itself casts to AirPlay, Chromecast, and Roku TVs on your home network, advances episodes on its own, and can be controlled from any device. **Auto Casting** (**Settings › Auto Cast Sports** or `/autocast`) automatically puts your favorite teams or the best live game on a chosen TV without interrupting anything already playing. Setup, waking, volume, and testing details are in [docs/casting.md](docs/casting.md).

## Optional extras

- **Dispatcharr on the same host:** set `DISPATCHARR_URL=http://127.0.0.1:9191`. Its UI and
  `/proxy/vod/...` links are then served on this same site, and the player can remux them.
  To give the app its own hostname on the same gateway, set `APP_HOST=tv.example.com` (its `/`
  opens the app), and list Dispatcharr's hostname in `ALLOWED_HOSTS` so its links still play.
- **Plex:** set `PLEX_TOKEN` (and `PLEX_URL` if Plex runs on this machine). The movies and
  shows on your server and on every server shared with you appear in MOVIES and TV with a
  PLEX badge, right after the provider's copies, and play through the sidecar. Tokens stay on
  the server: posters go through the indexer.
- **NVIDIA GPU:** set `COMPOSE_FILE=docker-compose.yml:compose.gpu.yml`. Needs the NVIDIA
  Container Toolkit. Without it, re-encoding falls back to x264 on the CPU, which is only
  used when the video codec can't be copied.

## Updating

With the one image, pull the new one and start it again (INSTALL.md). From a checkout,
`git pull && docker compose up -d --build`. Changes in `web/` go live on the pull alone.

## Troubleshooting

- `docker compose logs -f indexer remux gateway`
- `curl -s localhost:8080/idx/health` shows catalog counts and auth mode (no secrets).
- `curl -s 'localhost:8080/idx/config?key=…'` shows who a key signs in as and which features are on.
- "too many streams" or a channel that won't start: `/sessions` shows the provider's connections
  used out of its limit, and `/sessions stop <id>` frees one a closed phone left behind.
- Parser report for a search term:
  `docker compose exec indexer python3 report.py /data nhl`

## License

AGPL-3.0: see `LICENSE`. Run it, change it, share it; if you hand out or host a changed version,
its source has to be open too.

The image also carries other people's programs, each under its own license:
[FFmpeg](https://ffmpeg.org) (GPL-3.0, [BtbN's build and its source](https://github.com/BtbN/FFmpeg-Builds)),
[Caddy](https://github.com/caddyserver/caddy) and
[cloudflared](https://github.com/cloudflare/cloudflared) (Apache-2.0),
[lancert](https://github.com/lucor/lancert-cli) (MIT), and Python on Debian.
