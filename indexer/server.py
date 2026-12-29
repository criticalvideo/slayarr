#!/usr/bin/env python3
"""Catalog indexer for an Xtream Codes provider.

Pulls live channels, movies, series and the XMLTV guide on a schedule, cleans and
merges them (see normalize.py / catalog.py), and serves compact catalogs that the
search app downloads once and searches on the device.

Endpoints (GET, optionally prefixed with /idx). K is any key (the key can also go in an
X-Key header); ADMIN marks admin-only endpoints (ADMIN_KEY):
  /health                          sync status and when this indexer started (no key needed, no secrets)
  /config[?key=K]                  who you are (role, name), the feature switches, and your play
                                   pass (the p= on play links); no key needed. The owner's also has
                                   "one" on the one image (its port inside): settings there are given
                                   to the container, not written in a .env
  /admin/users?key=ADMIN[&add=NAME[&for=TIME] | &guest=TIME | &reset=NAME | &revoke=NAME]
                                   named user keys: list, make (the key is shown once), replace, remove.
                                   for= (90m, 12h, 3d, 2w) makes one that stops working then;
                                   guest= makes guest-xxxx for that long
  /prefs?key=K[&leagues=a,b][&teams=nhl:DAL,nhl:EDM]
                                   settings that follow your key: the sports tab's leagues
                                   (leagues= alone saves none) and favorite teams (teams= alone
                                   clears them; max 64)
  /pass?key=K&kind=KIND&id=ID[&for=TIME]  a share link's play pass: for that title only, and until TIME
                                   from now (without kind and id: for anything, until TIME)
                                   that run out: {pass, expires}
  /owner                           POST {key}: a new owner's key, from the owner or from the server
                                   itself (the owner-key command, for an owner who lost theirs)
  /premium?key=ADMIN               POST: turn Premium on for everyone here, while it's free or once it's
                                   bought (passes.py) -> {premium, offer}. The owner's /config has the offer
  /claim                           POST {code, key}: a new server's first visitor becomes its owner ->
                                   {key}: the admin key, the one they chose (or one made here, shown
                                   this once). From elsewhere than the home network it takes the
                                   setup code in the log too. /config says "claim": "home" | "code" while nobody owns it
  /admin/area?key=ADMIN[&market=CITY][&langs=en,es]
                                   what setup asks: the home market, the languages
                                   ranked first (kept in settings.json, over the .env's)
  /admin/flags?key=ADMIN[&set=NAME&on=0|1]
                                   feature switches for everyone (FEATURE_<NAME>=0 in .env locks one off)
  /admin/sessions?key=ADMIN[&stop=ID]
                                   who is streaming what now (from the sidecar), bandwidth, the
                                   provider's connections used/max; stop= ends a sidecar session
  /admin/debug?key=ADMIN[&on=0|1[&for=TIME]]
                                   debug logging (the play-by-play lines) on for a while, TIME as on
                                   /admin/users (12 h by default), or off: {on, until, env}. It's
                                   DEBUG_LOG in .env until changed, and a restart goes back to it;
                                   local callers get where it stands in /config too
  /admin/log?key=ADMIN[&dev=ID[&since=MS] | &clear=ID]
                                   player recordings (switched on in the player's debug panel, or
                                   by the player itself for 10 minutes when it shows trouble):
                                   the devices, or one device's lines; POST {dev, label, player,
                                   lines: [{t, s, m}]} adds to one
  /admin/homevideo?key=ADMIN       POST {do: status | why | start, ip | off}: Settings › Your server › Home traffic routing (homevideo.py)
  /admin/sources?key=ADMIN         Settings › Sources: the server's sources ({list}: no passwords,
                                   tokens or provider links). POST {do: list | parse | save |
                                   remove | addLogin | removeLogin | plexCode | plexWait |
                                   quickStart | quickWait, ...}
                                   adds, changes or removes one (checked first), the same as the
                                   apps' SourceOps; kept in DATA_DIR/sources.json (sourcesfile.py).
                                   An Xtream Codes save takes epgenius: an EPGenius list's link, or
                                   the list itself ("off" removes it; epgenius.py), and the list says epgenius: true
  /admin/usage?key=ADMIN[&range=day|week|month][&tz=ZONE]
                                   the provider's connections in use over time (sampled each
                                   minute): peaks per bucket, and by weekday and hour
  /catalog/{live,movie,series}?key=K[&have=V]
                                   gzip JSON catalog; 204 if you already have version V. live has
                                   a "pk" field (1: an EPGenius pick) when a playlist has a list
  /now?key=K[&have=V]              on-now/next guide rows for live channels
  /listings?key=K[&have=V]         everything on the guide from now on (up to 72 h), one row per title per
                                   channel: [channel row id, title, keywords, [start, stop, start, stop, ...]];
                                   "same" lists the other channels sharing a channel's guide
  /past?key=K[&have=V]             ended shows on catch-up channels (feature catchup), up to 32 h back (each
                                   channel's archive days, at most); the same shape as /listings
  /series/ID?key=K[&v=N]           seasons and episodes (fetched on demand) of copy N (the best: 0)
  /variants/{live,movie,series}/ID?key=K
                                   the versions behind a row (quality, language, label)
  /play/ok?p=PASS                  200 when a pass is good, 403 when it isn't (the sidecar asks before
                                  letting anyone join a channel that's already open)
  /play/{live,movie}/ID?p=PASS[&v=N], /play/episode/ID?p=PASS&ext=mkv
                                   302 to the provider stream. Only for the remux sidecar (a
                                   direct local caller) with a valid play pass, or with
                                   key=ADMIN: the provider URL contains your password.
  /play/catchup/ID?start=EPOCH&p=PASS[&min=N]
                                   the same for a live channel's recording (feature catchup):
                                   from start up to now (or N minutes, 12 h at most); 404 when
                                   it's outside the channel's archive
  /play/dvr/ID?p=PASS              what a DVR recording is (feature dvr): {id, title, channel,
                                   duration, growing, status}, for the sidecar and its links; never
                                   a path. Local callers or the admin key, and only the owner's pass
  /from/{live,movie,episode,catchup,dvr}/ID?p=PASS[&v=N]
                                   where that play link's video comes from, for the player
                                   to say: {"from": "Plex"}, "IPTV · Trex", "Jellyfin"... (the
                                   copy /play picks; a key works in place of the pass)
  /aliases?key=K[&add=WORD&to=a,b | &remove=WORD]
                                   search aliases ("smx" -> supercross); changing them takes
                                   the admin key when ADMIN_KEY is set
  /art/{live,movie,series}?key=K   logo/poster URL per row (only fetched when the app has /art on)
  /img?u=URL&key=K                 cached image proxy (http images can't load on an https page)
  /sports?key=K[&have=V]           the leagues on the sports tab, with game counts
  /sports/teams?key=K[&lg=nhl]     team leagues' teams for the auto-cast favorites picker:
                                   {teams: {lg: [{id, abbr, name, logo}]}} sorted by name
  /sports/LEAGUE?key=K[&have=V]    that league's games, two days back to a week out: teams, scores,
                                   odds and moneylines (from the sports feed, SPORTS_FEED), and
                                   the live channels showing each one; "channels" (when the
                                   league has some) are its whip-around channels, RedZone and
                                   the like: [{id, name, sub, min, s: [live channel ids]}]
  /odds?g=GAME&key=K               one game's pregame and live line and moneyline, from the feed
                                   when you tap them (kept 20 s): {pre, live, ml, lml}
  /sheet?g=GAME&key=K              what you'd look up before putting a game on, from the feed when
                                   you open it (kept a minute): who starts and who's hurt, where it's
                                   on, where the line opened, how the public bet it, who's picked;
                                   a race's grid and the odds on its drivers (the feed's sheet.py has the
                                   shape). /sports says "sheets": true when the feed has them
  /autocast?key=K                  auto-cast rules for this key: {enabled, teams, rules: [...]}
                                   (feature autocast; guest and timed keys get 403). A rule may set
                                   volume (0-100, null: leave the TV's volume alone) and ticker (true:
                                   the scoreboard whenever the TV is free in its active hours). POST JSON
                                   {op: save | delete | toggle | resume | teams | preview | test, ...};
                                   preview is a dry run ({pick, next, candidates}) that touches no TV;
                                   test casts a live channel now (even with no game or outside active
                                   hours): {ok, result: casting|busy|error, status, channel}
  /dvr?key=K                       recordings for this key (feature dvr; admin sees all):
                                   {recordings: [...], used_bytes, free_bytes, max_bytes, keep_days}
                                   (the last two null: no limit). POST JSON
                                   {op: schedule | stop | delete | keep, ...}: schedule takes {title,
                                   channel_id, start, stop} for an airing or {title, game_id, league,
                                   start, channel_id} (channel_id may be null) for a game; guest and
                                   timed keys get 403
  /kalshi?g=GAME&key=K             Kalshi's win chances for the game, minute by minute (feature
                                   kalshi): {ev, st, t0, a: {tk, p}, h: {tk, p}, tie, pts: [[minutes
                                   since kickoff, home %(, away %)]], u}, or {none: "not listed"}
                                   ({none, retry: true}: the game isn't known yet, ask again)
  /plex/img?p=SERVER:PATH&key=K    a Plex poster or still, fetched with that server's token (never sent to the app)
  /media/img?p=SERVER:ITEM&key=K   a Jellyfin or Emby poster or still, the same way
  /logo/LEAGUE/TEAM                team logo (nfl/nba/nhl/mlb/mls, abbreviation from aliases.json),
                                   from ESPN once, then from disk; no key (they're public)
  /poster/{live,movie,series}/ID   that row's poster or logo, lock-screen size; no key (the
                                   player shows it in Now Playing, also from shared links)
  /sportsimg/NAME                  a sports logo, fighter headshot or fight poster, from the feed's
                                   /img/ (the sports files say "img/NAME"); no key, cached
  /room/ID/events?p=PASS&u=ME&n=NAME[&pos=S&playing=0|1&title=..&art=URL&link=URL][&buffering=1]
                                   watch together (feature together): a server-sent event stream of
                                   the room's state (playing, pos, hold, people) and reactions. pos=
                                   makes the room when it isn't there (a new one, or after a restart)
  /room/ID/act?p=PASS&u=ME&op=play|pause|seek|buffer|ready|react|discord[&t=S][&e=EMOJI]
                                   change it for everyone (discord: post it to DISCORD_WEBHOOK)
  /room/ID/info?p=PASS             who's there and where they are (the join card)
  /spare[?kind=live|movie|series]  {spare: bool}: a provider connection free for a background job
                                   (the sidecar warming the next episode); local callers only
  /lease?drop=ID                   release a play lease immediately (GET or POST, when a feed or
                                   session ends); local callers only
  /conn/live|movie|episode|catchup/ID[?v=N]
                                   {s, max}: the playlist a play link takes a connection on, and how many
                                   it allows at once; {} when it takes none (Plex, Jellyfin, Emby) or the
                                   provider hasn't said. For the cast server on this machine (is there
                                   room beside its casts?); local callers only
  /ticker/data?rule=ID             what the scoreboard of an auto-cast rule shows, for the sidecar that
                                   draws it (remux/ticker.py): {tz, tv_name, leagues, next_game, live,
                                   upcoming, recent, weather, updated, token}, logos as data: URIs.
                                   404 only when there's no such rule (or its key is gone): that stops
                                   the TV. Local callers only
  /tv/...                          the web app and player from WEB_DIR (same site as the APIs)
  /mcp                             POST JSON-RPC 2.0 MCP server for AI assistants (Bearer key or
                                   OAuth oat. token; GET/DELETE 405; feature switches mcp and mcp_users)
  /.well-known/oauth-protected-resource[/*], /.well-known/oauth-authorization-server[/*],
  /.well-known/openid-configuration[/*], /oauth/register, /oauth/authorize, /oauth/token
                                   OAuth 2.1 discovery, CIMD/DCR, authorize page and PKCE tokens

Stdlib only.
"""

import bisect
import datetime as dt
import gzip
import hashlib
import base64
import mimetypes
import io
import ipaddress
import json
import math
import os
import queue
import re
import select
import signal
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import access
import autocast
import catalog
import dvr
import epg
import epgenius
import homevideo
import logos
import mcp
import mediaserver
import oauth
import passes
import plex
import prefs
import sports
import sportsfeed
import devlog
import together
import updates
import skips
import sourcesfile
import usage
import wantlist
import warm
import weather
from normalize import NET_ZONES, TZ_NAMES, Tagger, fold


def env_list(name, default):
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


# The sources (Xtream Codes playlists, Plex, Jellyfin, Emby) aren't here: the admin enters them in
# the app (Settings › Sources) and they're kept in DATA_DIR/sources.json (sourcesfile.py, below).
XTREAM_UA = os.environ.get("XTREAM_UA", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36")
LISTEN = os.environ.get("LISTEN", "127.0.0.1:9193")
APP_KEY = os.environ.get("APP_KEY", "")
# The server owner's key: everything APP_KEY allows, plus /users, /admin and /sessions.
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
# Who may use the catalog and the /tv app:
#   AUTH=key    a key on API calls: APP_KEY (shared), a named key from /users add, or
#               ADMIN_KEY (default; typed once in the app: /key ...)
#   AUTH=basic  a login from BASIC_AUTH="user:pass,user2:pass2" (the browser asks once)
#   AUTH=none   anyone; only when something in front (Cloudflare Access, a proxy) already
#               requires a login
AUTH = os.environ.get("AUTH", "key").lower()
BASIC_AUTH = {u.strip() for u in os.environ.get("BASIC_AUTH", "").split(",") if ":" in u}
WEB_DIR = os.environ.get("WEB_DIR", "/web")
IMG_CACHE_MB = int(os.environ.get("IMG_CACHE_MB", "300"))
# Only needed when the web pages are hosted on a different site than this one.
# The apps' pages: the iPhone app's (apps/ios) are app://local, the Android app's (apps/android)
# https://appassets.androidplatform.net, the host Android keeps for an app's own files. Only web
# views send these; the key is still what lets a caller in.
ALLOWED_ORIGINS = set(env_list("ALLOWED_ORIGINS", "")) | {"app://local", "https://appassets.androidplatform.net"}
# This server's address at home, over https with a certificate browsers trust: at home the player gets
# its video there instead of out through a tunnel and back (homevideo.py). Settings › Your server › Home traffic routing
# gets one from lancert.dev; HOME_URL is one the owner made some other way.
HOME_URL = os.environ.get("HOME_URL", "").strip().rstrip("/")
if HOME_URL and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?", HOME_URL):
    HOME_URL = ""  # said once it's up (main)
LANGS = set(env_list("LANGS", "en"))
EVENT_TZ = os.environ.get("EVENT_TZ", "America/New_York")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
LIVE_EXT = os.environ.get("LIVE_EXT", "ts")
EVERY = {
    "live": int(os.environ.get("LIVE_EVERY", "600")),
    "movie": int(os.environ.get("VOD_EVERY", "3600")),
    "series": int(os.environ.get("SERIES_EVERY", "3600")),
    "epg": int(os.environ.get("EPG_EVERY", "14400")),
}
# Plex: your account's token (from the sources) brings in your server and every server shared with
# you. PLEX_URL: your own server's address from here, if plex.tv's don't reach it.
PLEX_URL = os.environ.get("PLEX_URL", "").rstrip("/")
PLEX_TOKEN = ""  # apply_sources
PLEX_TV = "https://plex.tv/api/v2/resources?includeHttps=1"
EVERY["plex"] = int(os.environ.get("PLEX_EVERY", "3600"))
# Each PLEX_EVERY only what's new is asked for (plex.whats_new); every library is read whole the
# first time and once every PLEX_WHOLE_EVERY (0: every time, as before).
PLEX_WHOLE_EVERY = int(os.environ.get("PLEX_WHOLE_EVERY", "86400"))
# Jellyfin and Emby: "jf0" / "em0" -> {name, url, key} (apply_sources); key is a sign-in or an API key.
MEDIA = {}
EVERY["media"] = int(os.environ.get("MEDIA_EVERY", "3600"))
RETRY_AFTER = 300
# The remux sidecar, asked for its sessions by /admin/sessions.
REMUX_URL = os.environ.get("REMUX_URL", "http://127.0.0.1:9192").rstrip("/")
# The port this indexer listens on: DVR recordings' play links point back here.
INDEXER_PORT = int(LISTEN.rpartition(":")[2] or 9193)
# DVR: limits on the recordings, for whoever wants them. Unset or 0: none (indexer/dvr.py).
DVR_MAX_GB = float(os.environ.get("DVR_MAX_GB") or 0)
DVR_KEEP_DAYS = float(os.environ.get("DVR_KEEP_DAYS") or 0)
# The cast server, asked by /mcp for TVs, room checks and playback.
CAST_URL = os.environ.get("CAST_URL", "http://127.0.0.1:9195").rstrip("/")
# The app's own files: always asked for again (a 304 when nothing changed), so an update shows up
# on the next load. "private" is for Cloudflare: without it, it keeps .js, .css and pictures at
# its edge and tells browsers to keep them 4 hours whatever we say, so a new index.html ran with
# the old engine.js and sheet.js until they ran out.
FRESH = "private, no-cache"
ODDS = {}  # game id -> (fetched at, {"pre", "live", "ml", "lml"}): a tap's live line, for 20 seconds
SHEETS = {}  # game id -> (fetched at, its sheet): an opened game's, for a minute
# Home market: its local stations first when a game is on the guide ("IA", "Des Moines", "IA, Des Moines").
# Each device can set its own with /market.
SPORTS_MARKET = os.environ.get("SPORTS_MARKET", "")
# Leagues the sports tab can show (the app picks among these): all the feed carries, or these.
SPORTS_LEAGUES = env_list("SPORTS_LEAGUES", "")
# The leagues shown to someone who hasn't picked their own (picks follow their key: PREFS).
SPORTS_DEFAULT = env_list("SPORTS_DEFAULT", "") or "nfl ncaaf nba ncaab nhl mlb".split()
# The sports feed every league's games, odds and Kalshi chances come from: ESPN, Kalshi
# and the rest are only ever asked by the feed. "off": no sports tab.
SPORTS_FEED = (os.environ.get("SPORTS_FEED") or "https://sports.slayarr.com").strip().rstrip("/")
# The server's Premium pass, bought once by its owner: live scores, odds and Kalshi for everyone on it.
SPORTS_PASS = os.environ.get("SPORTS_PASS", "").strip()

# Watch together: a Discord channel's webhook URL; parties can be posted there ("Post to Discord").
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
ROOMS = together.Rooms()

RAW_DIR = os.path.join(DATA_DIR, "raw")
# python3 server.py --warm-only: build the catalogs' warm copies (WARM_DIR) from the lists already
# downloaded, then exit: no listening, no scheduler, nothing asked of the provider. A deploy runs it
# with the new image while the old indexer still serves, so the new one starts warm. A new server
# with nothing downloaded has nothing to warm: it says so and leaves the data folder as it was.
WARM_ONLY = __name__ == "__main__" and "--warm-only" in sys.argv[1:]


def _configured():
    """Any source (sources.json's, else the .env's), read without writing anything."""
    try:
        with open(os.path.join(DATA_DIR, "sources.json")) as f:
            return bool(json.load(f))
    except FileNotFoundError:
        return bool(sourcesfile.from_env(os.environ))
    except (OSError, ValueError):
        return False  # there, but unreadable: the indexer itself says what's wrong


if WARM_ONLY and not (_configured() and os.path.isdir(RAW_DIR) and os.listdir(RAW_DIR)):
    print("indexer warm-only: no sources or no lists downloaded yet, nothing to warm", flush=True)
    sys.exit(0)
os.makedirs(RAW_DIR, exist_ok=True)
WARM_DIR = os.path.join(DATA_DIR, "warm")
ALIASES_FILE = os.path.join(DATA_DIR, "user_aliases.json")
IMG_DIR = os.path.join(DATA_DIR, "img")
os.makedirs(IMG_DIR, exist_ok=True)
LOGO_DIR = os.path.join(DATA_DIR, "logos")
os.makedirs(LOGO_DIR, exist_ok=True)
ACCESS = access.Access(DATA_DIR, ADMIN_KEY, APP_KEY, BASIC_AUTH)
OAUTH = oauth.OAuth(DATA_DIR, ACCESS)


def apply_area():
    """What setup asked (/admin/area), over the .env's: the languages ranked first and the
    home market."""
    global LANGS, SPORTS_MARKET
    a = ACCESS.area
    if a.get("langs"):
        LANGS = set(a["langs"])
    if "market" in a:
        SPORTS_MARKET = a["market"]


apply_area()


# The addresses a home network hands out, and this machine itself.
HOME_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
                                               "::1/128", "fc00::/7", "fe80::/10")]


def default_gateway():
    """The address this machine sends everything else through ("" where it can't tell: not Linux).
    A request that comes from it has been passed on by it, and could have started anywhere:
    Docker's own network hands every visitor over that way on a Mac or Windows, and some routers
    do it to what they forward from outside."""
    try:
        with open("/proc/net/route") as f:
            for line in f.read().splitlines()[1:]:
                x = line.split()
                if x[1] == "00000000" and int(x[3], 16) & 2:
                    return str(ipaddress.ip_address(bytes.fromhex(x[2])[::-1]))
    except (OSError, ValueError, IndexError):
        pass
    return ""


GATEWAY = default_gateway()


def lan_address():
    """This machine's address on its own network, for a link a phone at home can open. A guess:
    the address it would reach the internet from (nothing is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
        # Docker Desktop (Mac, Windows) runs this inside its own little machine, whose address
        # (192.168.65.x) nothing in the house can reach: no guess is better than that one.
        # The same for a container on Docker's own network (172.16-31.x, and not the host's): the
        # page then says to open it by the computer's address.
        if ip.startswith("192.168.65.") or (os.path.exists("/.dockerenv") and ipaddress.ip_address(ip) in ipaddress.ip_network("172.16.0.0/12")):
            return ""
        return ip
    except OSError:
        return ""
LISTS = wantlist.Lists(os.path.join(DATA_DIR, "lists.json"))
PREFS = prefs.Prefs(os.path.join(DATA_DIR, "prefs.json"))
# Not for --warm-only, which runs beside the live indexer: these tidy their files as they start.
USAGE = None if WARM_ONLY else usage.Usage(os.path.join(DATA_DIR, "usage.log"))
DEVLOGS = None if WARM_ONLY else devlog.DevLogs(os.path.join(DATA_DIR, "devlogs"))
SKIPS = None if WARM_ONLY else skips.Skips(DATA_DIR, lambda *a: sidecar_fingerprint(*a), lambda: listen_state(), lambda m: log(m),
                    per_day=int(os.environ.get("SKIPS_LISTEN_PER_DAY") or 20))
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")


# p=, key= and the rest only when something else says it's an address or an API call in hand (a
# ? before it, or a word spoken of that way), never in a sentence that just happens to say it.
_SECRETS = re.compile(r"([?&](?:p|key|token|X-Plex-Token|password|username|code|code_verifier|refresh_token|access_token)=)[^&;\s,)\]}\"']+", re.I)
_ENV_SECRET = re.compile(r"\b(PLEX_TOKEN|TIDB_API_KEY|DISCORD_WEBHOOK|SPORTS_PASS|APP_KEY|ADMIN_KEY|BASIC_AUTH|TUNNEL_TOKEN)=(\S+)")
_USERINFO = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
# A value: in quotes (to the end), a word or words (Authorization: Bearer abc), a list ([...]).
_VALUE = r"(?:\"[^\"\\]*(?:\\.[^\"\\]*)*\"|'[^']*'|\[[^\]]*\]|(?:[A-Za-z]+\s+)?[^\s,;&)\]}\"']+)"
_XTREAM_PATH = re.compile(r"/(live|movie|series|timeshift)/[^/\s]+/[^/\s]+/")
# Deliberately specific, so a sentence that merely holds the words keeps its meaning.
_HEADERS = re.compile(r"(\"?(?:X-Key|X-Plex-Token|Authorization|Cookie|Set-Cookie)\"?\s*[:=]\s*)" + _VALUE, re.I)
_OAUTH_PARAMS = re.compile(r"\b(code_verifier|refresh_token|access_token)=[^&\s,;)\]}\"']+", re.I)
_OAUTH_TOK = re.compile(r"\b(?:oat|ort)\.[A-Za-z0-9._-]{10,}|\boac_[A-Za-z0-9_-]{8,}")


def scrub(s):
    """A line fit to keep: no key, play pass, login, provider link or header value in it, however
    it got there (an exception's message, a URL, a dict). Never the password, never the log."""
    s = str(s)
    s = _SECRETS.sub(r"\1…", s)
    s = _OAUTH_PARAMS.sub(r"\1=…", s)
    s = _OAUTH_TOK.sub("…", s)
    s = _ENV_SECRET.sub(r"\1=…", s)
    s = _USERINFO.sub("://…@", s)
    s = _XTREAM_PATH.sub(r"/\1/…/…/", s)
    return _HEADERS.sub(r"\1…", s)


def log(*parts):
    """One line, scrubbed, stamped: 2026-12-13T00:15:46.064Z indexer <message>."""
    now = time.time()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now % 1 * 1000):03d}Z"
    print(stamp, "indexer", *(scrub(p) for p in parts), flush=True)


def dlog(*parts):
    """Debug logging (DEBUG_LOG or /admin/debug): the play-by-play, off unless it's on."""
    if not _debug_on():
        return
    log("D", *parts)


def _debug_on():
    if "ACCESS" in globals():
        return ACCESS.debug_on()
    return (os.environ.get("DEBUG_LOG") or "0").strip().lower() in ("1", "true", "on", "yes")


_said = {}  # (what, error) -> [times seen, when last logged]: an error that comes back again and again


def log_once(what, e):
    """An error that happens every sync or every few seconds (a Plex server that's off) is logged
    the first time, the second, then every fifth, with the count; its traceback only in debug."""
    key = (what, type(e).__name__, scrub(str(e))[:120])
    n = _said.get(key, [0, 0])[0] + 1
    _said[key] = [n, time.time()]
    if len(_said) > 300:  # the quiet ones go
        for k in sorted(_said, key=lambda k: _said[k][1])[:150]:
            del _said[k]
    if n <= 2 or n % 5 == 0:
        log(f"{what}: {type(e).__name__}: {e}" + (f" ({n} times)" if n > 2 else ""))
        if sys.exc_info()[0]:  # caught where it happened: debug has its traceback too
            dlog(f"{what}: traceback: {traceback.format_exc()}")


def now_ts():
    return int(time.time())


# ---------------------------------------------------------------- provider

ALL_KINDS = ("live", "movie", "series")
KIND_MAP = {"episode": "series", "catchup": "live"}
MAX_LOGINS = 10

_conns = {}  # (playlist n, login idx) -> {"at", "v"}
_conns_lock = threading.Lock()
_conns_refreshing = set()  # playlist n currently refreshing in background

_leases = {}  # (playlist n, lease_id) -> {"idx": int, "at": float}
_leases_lock = threading.Lock()
LEASE_GRACE = 15.0


class Login:
    """One account in an Xtream source's login pool (index 0 is the primary)."""

    def __init__(self, url, user, pw, kinds=ALL_KINDS, lid=""):
        self.url = url.rstrip("/")
        self.user = user
        self.pw = pw
        self.kinds = tuple(kinds) if kinds else ALL_KINDS
        self.id = lid


class Source:
    """One IPTV playlist. n 0 is the main one (the first in sources.json): its files and row ids are as they
    always were; the others' raw lists are "s<n>_..." and their channel rows "s<n>_<id>".
    logins[0] is the primary account; logins[1:] are any extra accounts pooled under the same catalog."""

    def __init__(self, n, name, url, user, pw, epgenius="", extra=None):
        self.n, self.name, self.url, self.user, self.pw = n, name, url.rstrip("/"), user, pw
        self.epgenius = epgenius  # an EPGenius list's link (epgenius.py): it holds the password too
        self.logins = [Login(self.url, user, pw, ALL_KINDS)]
        for x in extra or ():
            self.logins.append(Login(x.get("server") or self.url, x.get("user", ""), x.get("pass", ""),
                                     x.get("kinds") or ALL_KINDS, x.get("id", "")))

    def raw(self, name):
        return f"s{self.n}_{name}" if self.n else name


SOURCES = []  # the Xtream Codes playlists, in their order in sources.json (up to 5)
SOURCES_FILE = os.path.join(DATA_DIR, "sources.json")
SYNC_NOW = set()  # kinds the scheduler syncs at once: a source was added, changed or removed


def apply_sources(entries):
    """sources.json's list -> SOURCES, MEDIA and PLEX_TOKEN, changed in place. Returns the kinds to
    sync again: what changed (adding or removing extra pooled logins does not trigger a resync)."""
    global PLEX_TOKEN
    was = ([(s.url, s.user, s.pw) for s in SOURCES], {k: (v["url"], v["key"]) for k, v in MEDIA.items()}, PLEX_TOKEN,
           [s.epgenius for s in SOURCES])
    old_logins = {s.n: [(l.url, l.user) for l in s.logins] for s in SOURCES}
    xs = [e for e in entries if e["kind"] == "xtream"][:5]
    SOURCES[:] = [Source(i, e.get("name") or ("Main" if not i else f"Playlist {i + 1}"), e["server"], e["user"], e.get("pass", ""),
                         e.get("epgenius", ""), e.get("extra")) for i, e in enumerate(xs)]
    new_logins = {s.n: [(l.url, l.user) for l in s.logins] for s in SOURCES}
    if old_logins != new_logins:
        with _conns_lock:
            updated = {}
            for (sn, idx), val in _conns.items():
                ol, nl = old_logins.get(sn), new_logins.get(sn)
                if ol and nl and 0 <= idx < len(ol) and ol[idx] in nl:
                    updated[(sn, nl.index(ol[idx]))] = val
            _conns.clear()
            _conns.update(updated)
        with _leases_lock:
            updated_l = {}
            for (sn, lid), info in _leases.items():
                ol, nl = old_logins.get(sn), new_logins.get(sn)
                idx = info["idx"]
                if ol and nl and 0 <= idx < len(ol) and ol[idx] in nl:
                    updated_l[(sn, lid)] = {**info, "idx": nl.index(ol[idx])}
            _leases.clear()
            _leases.update(updated_l)
    media, count = {}, {"jellyfin": 0, "emby": 0}
    for e in entries:
        if e["kind"] in count:
            sid = f"{'jf' if e['kind'] == 'jellyfin' else 'em'}{count[e['kind']]}"
            count[e["kind"]] += 1
            media[sid] = {"name": e.get("name") or e["kind"].title(), "url": e["server"].rstrip("/"), "key": e.get("token", "")}
    MEDIA.clear()
    MEDIA.update(media)
    PLEX_TOKEN = next((e.get("token", "") for e in entries if e["kind"] == "plex"), "")
    changed = set()
    if was[0] != [(s.url, s.user, s.pw) for s in SOURCES]:
        changed |= {"live", "movie", "series", "epg"}
    if was[1] != {k: (v["url"], v["key"]) for k, v in MEDIA.items()}:
        changed.add("media")
    if was[2] != PLEX_TOKEN:
        changed.add("plex")
    if was[3] != [s.epgenius for s in SOURCES]:
        changed |= {"live", "epg"}
    return changed


apply_sources(sourcesfile.load(SOURCES_FILE, os.environ))


def source(n):
    """A variant's or id's playlist (0 when it doesn't say, or names one that's gone)."""
    if not SOURCES:
        raise LookupError("no Xtream Codes playlist: add one in Settings › Sources")
    return SOURCES[n] if isinstance(n, int) and 0 <= n < len(SOURCES) else SOURCES[0]


def split_source(ident):
    """'s1_123' -> (playlist 1, '123'); '123' -> (the main one, '123')."""
    m = re.fullmatch(r"s(\d)_(.+)", ident or "")
    return (source(int(m[1])), m[2]) if m else (source(0), ident)


def api_url(src=None, login=None, **params):
    if login is None:
        src = src or source(0)
        login = src.logins[0]
    q = {"username": login.user, "password": login.pw, **params}
    return f"{login.url}/player_api.php?{urllib.parse.urlencode(q)}"


def fetch(url, timeout=120, opener=None):
    req = urllib.request.Request(url, headers={"User-Agent": XTREAM_UA, "Accept-Encoding": "gzip"})
    resp = (opener.open if opener else urllib.request.urlopen)(req, timeout=timeout)
    if resp.headers.get("Content-Encoding") == "gzip":
        return gzip.GzipFile(fileobj=resp)
    return resp


def _action_kind(action):
    if not action:
        return None
    if "live" in action:
        return "live"
    if "vod" in action:
        return "movie"
    if "series" in action:
        return "series"
    return None


def _fetch_login(lg, timeout=120, name=None, **params):
    """One login's list (the login check on adding an extra account). name: what to call it in an
    error instead of its username, which a 502 then carries to whoever asked."""
    with fetch(api_url(login=lg, **params), timeout=timeout) as r:
        data = json.load(r)
    # A wrong username/password gets {"user_info": {"auth": 0}} instead of a list.
    if isinstance(data, dict) and str((data.get("user_info") or {}).get("auth")) == "0":
        raise RuntimeError(f"provider rejected the login for {name or 'that source'}")
    return data


def fetch_json(src=None, **params):
    """Try index 0 first; if it fails auth or connection and there are extra logins, fall back to
    the first eligible login that answers."""
    src = src or source(0)
    need = _action_kind(params.get("action"))
    logins = [lg for lg in src.logins if not need or need in lg.kinds] or src.logins[:1]
    last = None
    for lg in logins:
        t0 = time.time()
        try:
            with fetch(api_url(src, login=lg, **params)) as r:
                data = json.load(r)
            dlog(f"sync {src.name} {params.get('action') or 'login'}: answered in {time.time() - t0:.1f}s")
            if isinstance(data, dict) and str((data.get("user_info") or {}).get("auth")) == "0":
                raise RuntimeError(f"provider rejected the login of {src.name}")
            return data
        except Exception as e:
            dlog(f"sync {src.name} {params.get('action') or 'login'}: {type(e).__name__} in {time.time() - t0:.1f}s")
            last = e
    raise last


def _parse_exp(val):
    try:
        t = int(str(val or "").strip())
        return t if t > 0 else 0
    except ValueError:
        return 0


def _fetch_login_conns(src, idx):
    lg = src.logins[idx]
    try:
        with fetch(api_url(src, login=lg), timeout=5) as r:
            ui = json.load(r).get("user_info") or {}
        exp = _parse_exp(ui.get("exp_date"))
        expired = str(ui.get("auth")) == "0" or (exp > 0 and exp < time.time())
        active = int(ui.get("active_cons") or 0)
        mx = 0 if expired else int(ui.get("max_connections") or 0)
        v = {"active": active, "max": mx}
        if expired:
            v["expired"] = True
        return v
    except Exception as e:
        return {"error": type(e).__name__}  # never the message: it can hold the URL


def _login_conns(src, idx, fresh=False):
    """One login's cached count, fetched outside _conns_lock so a slow login never blocks picks."""
    key = (src.n, idx)
    now = time.time()
    with _conns_lock:
        c = _conns.get(key)
        if c and not fresh and now - c["at"] <= 20:
            return c["v"]
    v = _fetch_login_conns(src, idx)
    with _conns_lock:
        _conns[key] = {"at": time.time(), "v": v}
    return v


def _cached_conns(n, idx):
    with _conns_lock:
        c = _conns.get((n, idx))
    return (c or {}).get("v") or {}, (c or {}).get("at") or 0.0


def _refresh_conns_later(src):
    """Refresh src's login counts in the background without blocking play."""
    with _conns_lock:
        if src.n in _conns_refreshing:
            return
        _conns_refreshing.add(src.n)

    def run():
        try:
            provider_conns(fresh=True, src=src)
        finally:
            with _conns_lock:
                _conns_refreshing.discard(src.n)
    threading.Thread(target=run, daemon=True).start()


def provider_conns(fresh=False, src=None):
    """A playlist's connections in use and its limit (player_api user_info, kept 20 s),
    summed across every login in its pool. Only counts leave here: user_info also holds the password."""
    if not src and not SOURCES:
        return {"error": "no playlist"}  # a new server, or one with only Plex: nothing to ask
    src = src or source(0)
    vals = [_login_conns(src, i, fresh=fresh) for i in range(len(src.logins))]
    for lg, v in zip(src.logins, vals):
        if v.get("expired"):
            dlog(f"{src.name}: login s{src.n}#{src.logins.index(lg)} has expired")
        elif "error" in v:  # the provider didn't say: once in a while, a repeating one says so
            log_once(f"{src.name}: connections not known (s{src.n}#{src.logins.index(lg)})", v["error"])
    dlog(f"{src.name}: connections {[v.get('active') if 'active' in v else v.get('error') for v in vals]} of {[v.get('max') for v in vals]}")
    if len(vals) == 1:
        v = vals[0]
        if "error" in v:
            return v
        return {"active": v["active"], "max": v["max"], **({"expired": True} if v.get("expired") else {})}
    good = [v for v in vals if "active" in v]
    if not good:
        return vals[0]
    logins = []
    for lg, v in zip(src.logins, vals):
        if "error" in v:
            logins.append({"user": lg.user, "active": None, "max": None, "expired": False, "error": v["error"]})
        else:
            logins.append({"user": lg.user, "active": v["active"], "max": v["max"], "expired": bool(v.get("expired"))})
    live_good = [v for v in good if not v.get("expired")]
    return {"active": sum(v["active"] for v in live_good), "max": sum(v["max"] for v in live_good), "logins": logins}


def reconcile_leases(active_leases):
    """Drop leases remux no longer reports in /sessions, past a short birth grace.
    Indexer-owned local leases (e.g. Skip Intro fingerprints) are never evicted here."""
    if not isinstance(active_leases, list):
        return
    alive = set(active_leases)
    now = time.time()
    gone = []
    with _leases_lock:
        for k in [k for k, info in _leases.items()
                  if not info.get("local") and k[1] not in alive and now - info["at"] > LEASE_GRACE]:
            gone.append((k, _leases.pop(k)))
    for (sn, lid), info in gone:  # outside the lock: a log line never holds up a pick
        log(f"lease {lid} dropped: the sidecar stopped reporting it (playlist s{sn}, login #{info['idx']})")


def drop_lease(lease_id):
    """Release a lease right away (called on /lease?drop=ID or when a fingerprint finishes)."""
    if not lease_id:
        return
    with _leases_lock:
        gone = [(k, _leases[k]) for k in [k for k in _leases if k[1] == lease_id]]
        for k, _info in gone:
            del _leases[k]
    for (sn, _lid), info in gone:  # outside the lock: a log line never holds up a pick
        log(f"lease {lease_id} dropped (playlist s{sn}, login #{info['idx']})")


def _lease_counts(n, exclude_lease=None):
    """Active lease counts per login index for playlist n (caller holds _leases_lock)."""
    counts = {}
    for (sn, lid), info in _leases.items():
        if sn == n and lid != exclude_lease:
            counts[info["idx"]] = counts.get(info["idx"], 0) + 1
    return counts


def _lease_source(lease):
    """Which playlist n already holds lease, or None."""
    if not lease:
        return None
    with _leases_lock:
        for (sn, lid) in _leases:
            if lid == lease:
                return sn
    return None


def _pool_load(src, kind=None, exclude_lease=None):
    """Aggregate (total_load, total_max, any_known) across eligible non-expired logins of src."""
    want = KIND_MAP.get(kind, kind) if kind else None
    with _leases_lock:
        counts = _lease_counts(src.n, exclude_lease=exclude_lease)
    total_load, total_max, any_known = 0, 0, False
    for i, lg in enumerate(src.logins):
        if want and want not in lg.kinds:
            continue
        v, _ = _cached_conns(src.n, i)
        if v.get("expired") or "active" not in v or (v.get("max") or 0) <= 0:
            continue
        total_load += max(counts.get(i, 0), v["active"])
        total_max += v["max"]
        any_known = True
    return total_load, total_max, any_known


def _login_for(src, kind, lease=None):
    """login_for without taking a lease (or refreshing anything): which one a play line names."""
    if len(src.logins) == 1:
        return 0
    pin = _leases.get((src.n, lease)) if lease else None
    return pin["idx"] if pin and pin["idx"] < len(src.logins) else 0


def login_for(src, kind, lease=None, local=False):
    """Pick the best login in src's pool for this stream kind, without ever blocking on the provider.
    When lease is given, pin it so ffprobe/ffmpeg/reconnects/seeks stay on one account."""
    logins = src.logins
    if len(logins) == 1:
        if lease:
            entry = {"idx": 0, "at": time.time(), **({"local": True} if local else {})}
            with _leases_lock:
                _leases[(src.n, lease)] = entry
        return logins[0]
    want = KIND_MAP.get(kind, kind)
    now = time.time()
    stale = False
    cached = {}
    for i in range(len(logins)):
        v, at = _cached_conns(src.n, i)
        cached[i] = v
        if now - at > 20:
            stale = True
    eligible = [i for i, lg in enumerate(logins) if want in lg.kinds and not cached[i].get("expired")]
    if not eligible:
        eligible = [0]
    with _leases_lock:
        chosen_idx = None
        if lease:
            pin = _leases.get((src.n, lease))
            if pin and pin["idx"] in eligible:
                pin["at"] = now
                if local:
                    pin["local"] = True
                chosen_idx = pin["idx"]
        if chosen_idx is None:
            counts = _lease_counts(src.n, exclude_lease=lease)
            free_cands, full_cands = [], []
            for i in eligible:
                v = cached[i]
                slayarr_active = counts.get(i, 0)
                prov_active = v.get("active", 0) if "active" in v else 0
                mx = v.get("max") if ("max" in v and v["max"] > 0) else 1
                load = max(slayarr_active, prov_active)
                free = max(0, mx - load)
                ratio = load / max(mx, 1)
                if free > 0:
                    free_cands.append((ratio, i))
                else:
                    full_cands.append((0 if slayarr_active == 0 else 1, ratio, i))
            chosen_idx = min(free_cands)[1] if free_cands else min(full_cands)[2]
            if lease:
                _leases[(src.n, lease)] = {"idx": chosen_idx, "at": now, **({"local": True} if local else {})}
    if stale:
        _refresh_conns_later(src)
    return logins[chosen_idx]


def full(n, kind=None, exclude_lease=None):
    """Is playlist n at its connection limit across eligible non-expired logins, by the last count
    and active leases? Never asks: a play link doesn't wait on the provider to pick a copy."""
    src = SOURCES[n] if 0 <= n < len(SOURCES) else None
    if not src:
        return False
    total_load, total_max, any_known = _pool_load(src, kind=kind, exclude_lease=exclude_lease)
    return any_known and total_max > 0 and total_load >= total_max


def pick(variants, kind=None, lease=None):
    """No copy asked for: if lease is already pinned to one of these playlists, stay on it;
    otherwise take the first (fastest_first's order) whose playlist has a connection free,
    so a full playlist doesn't stop a title another one also has."""
    if lease:
        pinned = _lease_source(lease)
        if pinned is not None:
            for v in variants:
                if not (v.get("plex") or v.get("ms")) and v.get("s", 0) == pinned:
                    return v
    if len({v.get("s", 0) for v in variants}) > 1 or any(v.get("plex") or v.get("ms") for v in variants):
        for v in variants:
            if v.get("plex") or v.get("ms") or not full(v.get("s", 0), kind=kind, exclude_lease=lease):
                return v
    return variants[0]


def takes(kind, ident, q):
    """The playlist a play link takes a connection on, and how many that playlist allows at once
    across eligible non-expired logins: {"s": n, "max": M}. {} when it takes none (Plex, Jellyfin,
    Emby), or the provider hasn't said its limit. Never waits on the provider."""
    if kind == "catchup":
        v = next((v for v in STATE.variants.get("live", {}).get(ident) or [] if v.get("archive")), None)
    elif kind == "episode":  # its id says where it's from
        v = None if plex.parse_id(ident) or mediaserver.parse_id(ident) else \
            {"s": int(m[1]) if (m := re.fullmatch(r"s(\d)_.+", ident)) else 0}
    else:
        v = chosen(kind, ident, q)
    if not v or v.get("plex") or v.get("ms"):
        return {}
    n = v.get("s", 0)
    src = SOURCES[n] if 0 <= n < len(SOURCES) else None
    if not src:
        return {}
    want = KIND_MAP.get(kind, kind)
    most = 0
    for i, lg in enumerate(src.logins):
        if want not in lg.kinds:
            continue
        cv, _ = _cached_conns(n, i)
        if cv.get("expired"):
            continue
        m = cv.get("max") or 0
        if m > 0:
            most += m
    return {"s": n, "max": most} if most > 0 else {}


def chosen(kind, ident, q, lease=None):
    """The copy a /play link for a channel or movie plays: v=N, or pick()'s. None if it's unknown."""
    variants = STATE.variants.get(kind, {}).get(ident)
    if not variants:
        return None
    try:
        return variants[min(max(int(q["v"][0]), 0), len(variants) - 1)] if q.get("v") else pick(variants, kind=kind, lease=lease)
    except ValueError:
        return variants[0]


def played_from(kind, ident, q):
    """Where a play link's video comes from, as the player says it under the title: "Plex" (a
    friend's server: "Plex · Mom's"), "Jellyfin", "Emby" (with its name, when it has its own),
    "IPTV" (with the playlist's name when there's more than one). None if it's unknown."""
    if kind == "dvr":
        return "DVR" if DVR and DVR.find(ident) else None
    if kind == "catchup":
        v = next((v for v in STATE.variants.get("live", {}).get(ident) or [] if v.get("archive")), None)
    elif kind == "episode":  # its id says where it's from
        v = {"px": ident} if plex.parse_id(ident) else {"ms": ident} if mediaserver.parse_id(ident) else \
            {"s": int(m[1]) if (m := re.fullmatch(r"s(\d)_.+", ident)) else 0}
    else:
        v = chosen(kind, ident, q)
    if v is None:
        return None
    if v.get("plex") or v.get("px"):  # a Plex movie's copy has both (as play() reads it), an episode px
        px = plex.parse_id(v.get("px") or ident)
        srv = (px and PLEX.get(px[0])) or {}
        return "Plex" if srv.get("owned", True) else f"Plex · {srv.get('name') or 'shared'}"
    if v.get("ms"):
        sid = mediaserver.parse_id(v["ms"])[0]
        kind_name = "Jellyfin" if sid.startswith("jf") else "Emby"
        name = (MEDIA.get(sid) or {}).get("name") or kind_name
        return kind_name if name.lower() == kind_name.lower() else f"{kind_name} · {name}"
    return f"IPTV · {source(v.get('s', 0)).name}" if len(SOURCES) > 1 else "IPTV"


def epgenius_list(value, timeout):
    """An EPGenius list's text: pasted whole (its Manual setup's download, kept as it is) or fetched
    from its link (Google Drive's copy, which EPGenius keeps up to date)."""
    if value.lstrip("\ufeff \n").startswith("#EXTM3U"):
        return value
    with fetch(epgenius.download_url(value), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


EPGENIUS_EVERY = int(os.environ.get("EPGENIUS_EVERY", "14400"))


def sync_epgenius(src):
    """A playlist's EPGenius list: its picks and where its listings are. Read every EPGENIUS_EVERY
    (4 h: EPGenius updates a list a few times a day at most, and Google Drive limits how often a
    shared file is downloaded), and at once when it's changed. One that doesn't answer keeps the
    last; none (or removed): nothing from it."""
    if not src.epgenius:
        return
    of = hashlib.sha1(src.epgenius.encode()).hexdigest()  # which list, without keeping the link twice
    last = load_raw(src.raw("epgenius")) or {}
    if last.get("of") == of and now_ts() - last.get("at", 0) < EPGENIUS_EVERY:
        return
    try:
        tvg, picks = epgenius.read_playlist(epgenius_list(src.epgenius, 60))
        if not picks:
            raise ValueError("it isn't an M3U list of channels")
        save_raw(src.raw("epgenius"), {"tvg": tvg, "picks": picks, "of": of, "at": now_ts()})
        log(f"{src.name}'s EPGenius list: {len(picks)} channels")
    except Exception as e:
        log(f"{src.name}'s EPGenius list: {type(e).__name__}: {e}")


def picks_of(src):
    """{stream id: [listings id, logo]} from a playlist's EPGenius list, or {} without one."""
    return ((load_raw(src.raw("epgenius")) or {}).get("picks") or {}) if src.epgenius else {}


def save_raw(name, data):
    path = os.path.join(RAW_DIR, name + ".json.gz")
    with gzip.open(path + ".tmp", "wt", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


def load_raw(name):
    try:
        with gzip.open(os.path.join(RAW_DIR, name + ".json.gz"), "rt", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, OSError, ValueError):
        return None


def raw_age(name):
    try:
        return now_ts() - int(os.path.getmtime(os.path.join(RAW_DIR, name + ".json.gz")))
    except OSError:
        return None


# ---------------------------------------------------------------- warm catalogs (warm.py)

RAW_NAMES = {"live": ("live_categories", "live_streams"), "movie": ("vod_categories", "vod_streams"),
             "series": ("series_categories", "series")}
# The code and word tables a catalog is made with: a new version of any of them builds anew. (All of
# server.py, not only State.build: simpler than being sure what in it a build touches.)
_HERE = os.path.dirname(os.path.abspath(__file__))
WARM_CODE = hashlib.sha1(b"".join(
    open(os.path.join(_HERE, f), "rb").read() for f in ("server.py", "catalog.py", "normalize.py", "epgenius.py", "epg.py",
                                                         "plex.py", "mediaserver.py", "warm.py", "aliases.json", "rules.json"))).hexdigest()


def _stat(name):
    try:
        st = os.stat(os.path.join(RAW_DIR, name + ".json.gz"))
        return [st.st_ino, st.st_size, st.st_mtime_ns]
    except OSError:
        return None


# What's inside a warm copy: the rows and variants this code reads, and the catalogs the apps read
# (catalog.compact). A copy a different version of the code made is still served at start, while the
# catalog is built again behind it (load_catalogs), but only with the same layout: bump this when any
# of those change shape, or an update serves the new code a copy it can't read.
WARM_LAYOUT = 1


def warm_key(kind, user_aliases, code=None):
    """What a kind's catalog is made from, as a sha1: each raw list it reads (which file, its size and
    when it was written), which source is which (their order, servers and user names, never a
    password or token), the settings and aliases, and the code (code="": all of that but the code)."""
    sources = [[s.n, s.url, s.user, bool(s.epgenius), [[lg.url, lg.user] for lg in s.logins]] for s in SOURCES]
    sources += [[sid, m["url"]] for sid, m in sorted(MEDIA.items())] + [bool(PLEX_TOKEN)]
    names = []
    for src in SOURCES:
        names += [src.raw(n) for n in RAW_NAMES[kind]] + ([src.raw("epgenius")] if kind == "live" and src.epgenius else [])
    names += ["plex_all", "media_all"] if kind != "live" else []
    what = [kind, WARM_CODE if code is None else code, sources, {n: _stat(n) for n in names},
            sorted(LANGS), EVENT_TZ, user_aliases]
    return hashlib.sha1(json.dumps(what, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


WARM_LOCK = threading.Lock()
_GMT = re.compile(r"(?:gmt|utc)\s*([+-])\s*(\d{1,2})", re.I)


def event_zones(names):
    """The time zones a channel list's event slots can be read in (normalize._parse_when): the
    default, the named ones, and any "GMT-1" its names say. An undated "@ 7:00 PM ET" is that day
    in its zone, so a warm live copy is stale once the date in any of them isn't the build's."""
    zones = {EVENT_TZ, *TZ_NAMES.values(), *NET_ZONES.values()}
    for sign, hours in set(_GMT.findall(" ".join(names))):
        if int(hours) <= 14:
            zones.add(f"Etc/GMT{'-' if sign == '+' else '+'}{int(hours)}")
    return sorted(zones)


def local_dates(zones, when):
    """{zone: its date at epoch second when}."""
    return {z: dt.datetime.fromtimestamp(when, ZoneInfo(z)).date().isoformat() for z in zones}


PLEX = {}  # server id -> {name, uri, token, owned}: from the last sync, kept on disk


def plex_url(sid, path, **params):
    srv = PLEX[sid]
    sep = "&" if "?" in path else "?"
    return f"{srv['uri']}{path}{sep}{urllib.parse.urlencode({**params, 'X-Plex-Token': srv['token']})}"


_plex_parts = {}  # (server, rating key) -> (when, the episode's file path on that server)


def plex_part(px):
    """An episode's file path on its Plex server, remembered for 10 minutes. A player reads one
    file with many range requests, each through its play link: asking Plex about the episode
    every time made each slower, and a slow or busy Plex server failed seek after seek."""
    hit = _plex_parts.get(px)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    _, _, part = plex._media((plex_json(px[0], f"/library/metadata/{px[1]}").get("Metadata") or [{}])[0])
    if part:
        if len(_plex_parts) > 500:
            _plex_parts.clear()
        _plex_parts[px] = (time.time(), part)
    return part


def plex_get(url, token=None, timeout=60):
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip", "X-Plex-Client-Identifier": "slayarr"}
    if token:
        headers["X-Plex-Token"] = token
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
        body = r.read()
    return json.loads(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)


def plex_json(sid, path, timeout=60, **params):
    return plex_get(plex_url(sid, path, **params), timeout=timeout).get("MediaContainer") or {}


def media_get(sid, path, **params):
    srv = MEDIA[sid]
    url = f"{srv['url']}{path}?{urllib.parse.urlencode({**params, 'api_key': srv['key']})}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=300) as r:
        body = r.read()
    return json.loads(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)


def media_user(sid):
    """Whose libraries: the user a sign-in token belongs to (/Users/Me), else, for an API key from
    the dashboard (which is nobody), the server's first administrator. Jellyfin and Emby alike."""
    try:
        me = media_get(sid, "/Users/Me")
        if me.get("Id"):
            return me["Id"]
    except (OSError, ValueError):
        pass
    users = media_get(sid, "/Users")
    user = next((u for u in users if (u.get("Policy") or {}).get("IsAdministrator")), users[0] if users else None)
    if not user:
        raise RuntimeError("no users on this server")
    return user["Id"]


def media_sync_server(sid):
    """One Jellyfin or Emby server's movies and shows: [[type, label, slim items], ...]."""
    uid, name = media_user(sid), MEDIA[sid]["name"]
    out = []
    for typ, want, label in (("movie", "Movie", "Movies"), ("show", "Series", "TV")):
        items = media_get(sid, "/Items", UserId=uid, Recursive="true", IncludeItemTypes=want,
                          Fields="DateCreated,MediaSources,ProductionYear").get("Items") or []
        out.append([typ, f"{name} · {label}", [mediaserver.slim(i) for i in items]])
    return out


def media_url(rid, ext):
    """A Jellyfin or Emby file as it is (static=true: no transcoding on their side)."""
    sid, item = mediaserver.parse_id(rid)
    srv = MEDIA[sid]
    return f"{srv['url']}/Videos/{item}/stream.{ext}?{urllib.parse.urlencode({'static': 'true', 'api_key': srv['key']})}"


def media_image(sid, item, size):
    srv = MEDIA[sid]
    return f"{srv['url']}/Items/{item}/Images/Primary?{urllib.parse.urlencode({'maxWidth': size, 'api_key': srv['key']})}"


def plex_sync_server(res, old=None, now=0):
    """One server's movie and show sections, from the first address that answers, and what to
    keep for its next read. old: its last read ({"sections", "read"}): only what's new is asked
    for, and each library is read whole the first time and once a day (plex.libraries)."""
    for uri in plex.connections(res, PLEX_URL):
        try:
            plex_get(uri + "/identity", res["accessToken"], timeout=5)
        except Exception:
            continue
        srv = {"name": res.get("name") or "Plex", "uri": uri, "token": res["accessToken"], "owned": bool(res.get("owned"))}
        sid = plex.server_id(res["clientIdentifier"])
        PLEX[sid] = srv
        out, read, again = plex.libraries(
            plex_json(sid, "/library/sections").get("Directory"), "Plex" if srv["owned"] else srv["name"], old, now, PLEX_WHOLE_EVERY,
            lambda key: plex_json(sid, f"/library/sections/{key}/all", timeout=300).get("Metadata") or [],
            lambda key, start, size: plex_json(sid, f"/library/sections/{key}/all", sort="addedAt:desc",
                                               **{"X-Plex-Container-Start": start, "X-Plex-Container-Size": size}))
        if again:
            log(f"plex {srv['name']}: {', '.join(again)} read whole (its count didn't match, or over {plex.MOST_NEW} new)")
        return sid, srv, out, read
    raise RuntimeError("no address answered")


def stream_url(kind, ident, ext, src=None, lease=None, local=False):
    """The provider's link. An episode id says its own playlist ("s1_123"); a channel's or
    movie's comes from its variant (src)."""
    if src is None:
        src, ident = split_source(str(ident))
    lg = login_for(src, kind, lease=lease, local=local)
    path = {"live": "live", "movie": "movie", "episode": "series"}[kind]
    return f"{lg.url}/{path}/{urllib.parse.quote(lg.user)}/{urllib.parse.quote(lg.pw)}/{ident}.{ext}"


# Catch-up comes as a VOD playlist (exact durations, fast seeks) or one big .ts.
CATCHUP_EXT = "m3u8"
CATCHUP_MAX_MIN = 720  # the provider's cap: 12 hours per request


def timeshift_url(stream_id, start, minutes, tz, src=None, lease=None):
    """The provider's recording of a channel from start (epoch s) for minutes. The panel reads
    the start in its own clock zone, to the minute, as 2026-10-24:19-00 (a colon gives 404)."""
    src = src or source(0)
    lg = login_for(src, "catchup", lease=lease)
    when = dt.datetime.fromtimestamp(start, tz).strftime("%Y-%m-%d:%H-%M")
    return (f"{lg.url}/timeshift/{urllib.parse.quote(lg.user)}/{urllib.parse.quote(lg.pw)}"
            f"/{minutes}/{when}/{stream_id}.{CATCHUP_EXT}")


def catchup_window(start, minutes, days, now):
    """(start, minutes) to ask the provider for, or an error. The archive ends a little behind
    live and its real depth is shorter than advertised (2 days is about 32 hours)."""
    if start > now - 120:
        return "that hasn't been recorded yet"
    if start < now - days * 86400:
        return "that's older than this channel's archive"
    minutes = minutes or int(now - start) // 60  # up to now: scrub forward from there
    return start, min(max(minutes, 1), CATCHUP_MAX_MIN)


_ptz = {}  # playlist n -> {"at", "tz"}


def provider_tz(src=None):
    """The panel's clock zone (player_api server_info.timezone, UTC here), asked once."""
    src = src or source(0)
    t = _ptz.setdefault(src.n, {"at": 0.0, "tz": None})
    if t["tz"] is None and time.time() - t["at"] > 600:
        t["at"] = time.time()
        for lg in src.logins:
            try:
                t0 = time.time()
                with fetch(api_url(src, login=lg), timeout=5) as r:
                    data = json.load(r)
                dlog(f"{src.name}: provider timezone asked, answered in {time.time() - t0:.1f}s")
                if not isinstance(data, dict) or str((data.get("user_info") or {}).get("auth")) == "0":
                    continue
                si = data.get("server_info")
                if not isinstance(si, dict) or not si.get("timezone"):
                    continue
                t["tz"] = ZoneInfo(si["timezone"])
                break
            except Exception as e:
                log(f"provider timezone: {type(e).__name__} (using UTC)")
    return t["tz"] or dt.timezone.utc


def clip_title(url):
    """A YouTube link's title (oEmbed, no key), to match "Bloodsport (1988) - Final Fight" to the
    movie. Other sites aren't fetched: the server only calls hosts it knows."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host not in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"):
        return None
    try:
        with urllib.request.urlopen("https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": url, "format": "json"}), timeout=4) as r:
            return (json.loads(r.read()).get("title") or "").strip() or None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- state

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}          # kind -> rows (server-side, with epg ids)
        self.variants = {}      # kind -> {row id: [variants]}
        self.snapshots = {}     # name -> (version, gzipped json)
        self.search_index = {}  # kind -> (rows, len, [(tf, sc, af, row)])
        self.guide = {}
        self.on_guide = (None, None, None, {})  # matched against (live rows, guide, games): {game id: channel ids}
        self.game_streams = None  # last matched {game id: [live row ids]}, or None before build_sports
        self.game_locals = {}
        self.series_cache = {}  # series id -> (time, payload)
        self.status = {k: {"ok": None, "error": None, "count": 0} for k in ("live", "movie", "series", "epg", "sports", "plex", "media")}
        self.user_aliases = self._load_aliases()
        self.tagger = Tagger(extra_aliases=self.user_aliases)
        # now and listings wait for the guide, read after the server is up (scheduler): made before
        # it, they'd be served empty.
        self.guide_ready = False

    @staticmethod
    def _load_aliases():
        try:
            with open(ALIASES_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return {}

    def save_aliases(self):
        with open(ALIASES_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.user_aliases, f, indent=1, sort_keys=True)
        os.replace(ALIASES_FILE + ".tmp", ALIASES_FILE)
        self.tagger = Tagger(extra_aliases=self.user_aliases)

    def publish(self, name, payload):
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        version = hashlib.sha1(body).hexdigest()[:12]
        payload_v = body[:-1] + f',"v":"{version}","built":{now_ts()}}}'.encode()
        snap = (version, gzip.compress(payload_v, 6))
        with self.lock:
            self.snapshots[name] = snap
        return snap

    # -- builders (from cached raw lists, so restarts are instant)

    def build(self, kind):
        """Each playlist built on its own (its own tags and categories), then movies and shows
        merged with Plex, Jellyfin and Emby; channels listed one playlist after another."""
        t0 = time.time()
        names = RAW_NAMES[kind]
        # Before a list is read: one replaced while this builds makes the warm copy stale, never wrong.
        key, made_from = warm_key(kind, self.user_aliases), warm_key(kind, self.user_aliases, code="")
        lists, count, plex_raw, zones = [], 0, {}, set()
        built_at = now_ts()  # events' times are read against this moment, and the warm copy says its dates
        for src in SOURCES:
            cats, streams = load_raw(src.raw(names[0])), load_raw(src.raw(names[1]))
            if streams is None:
                continue
            count += len(streams)
            if kind == "live":
                streams = epgenius.patch(streams, picks_of(src))
                built = catalog.build_live(cats, streams, self.tagger, LANGS, EVENT_TZ, now=dt.datetime.fromtimestamp(built_at, dt.timezone.utc))
                zones.update(event_zones(s.get("name") or "" for s in streams))
            else:
                built = getattr(catalog, "build_movies" if kind == "movie" else "build_series")(cats, streams, self.tagger, LANGS)
            lists.append((*built, src.n))
        if kind != "live":
            want = "movie" if kind == "movie" else "show"
            plex_raw = load_raw("plex_all") or {}
            for module, raw in ((plex, plex_raw), (mediaserver, load_raw("media_all") or {})):
                for sid, sections in (raw.get("sections") or {}).items():
                    for typ, label, items in sections:
                        if typ == want:
                            lists.append((*module.rows(sid, label, items, kind), 0))
        if not lists:
            return
        rows, variants = catalog.join_live(lists) if kind == "live" else catalog.merge_vod(lists, LANGS)
        payload = catalog.compact(kind, rows)
        if kind == "live":
            epgenius.mark(rows, variants, {str(s.n): picks_of(s) for s in SOURCES})
            payload = epgenius.with_picks(payload, rows)
        with self.lock:
            self.rows[kind], self.variants[kind] = rows, variants
            self.search_index[kind] = (rows, len(rows), mcp.build_search_index(rows))
            if kind == "live":
                self.game_streams = None
        cat = self.publish(kind, payload)
        # Artwork lives in its own snapshot so the app only downloads it with /art on.
        art = self.publish("art:" + kind, {"kind": kind, "rows": [[r["id"], r["img"]] for r in rows if r.get("img")]})
        self.status[kind]["count"] = len(rows)
        dlog(f"built {kind}: {len(rows)} rows from {count} entries in {time.time() - t0:.1f}s")
        self.save_warm(kind, key, made_from, rows, variants, cat, art, plex_raw.get("servers") or {}, built_at,
                       local_dates(zones, built_at) if kind == "live" else None)
        if kind == "live" and self.guide_ready:
            self.build_now()
            self.build_listings()
            self.build_past()

    def save_warm(self, kind, key, made_from, rows, variants, cat, art, plex_servers, built_at, dates=None):
        """Keep what build made (warm.py), for the next start. A copy that can't be written only
        means the next start builds from the raw lists, as it always did."""
        try:
            data = gzip.compress(json.dumps({"rows": rows, "variants": variants, "plex": plex_servers},
                                            separators=(",", ":"), ensure_ascii=False).encode(), 1)
            with WARM_LOCK:
                warm.save(os.path.join(WARM_DIR, kind + ".bin"), key, built_at, [data, cat[1], art[1]],
                          {"v": [cat[0], art[0]], "rows": len(rows), "made_from": made_from, "layout": WARM_LAYOUT,
                           **({"dates": dates} if dates is not None else {})})
        except Exception as e:
            log_once(f"warm copy of {kind}", e)

    def warm_copy(self, kind, life=0, older_code=False):
        """A kind's warm copy (header, parts) if it was made from what's on disk now, else None.
        Channels are kept no longer than their next sync would be (LIVE_EVERY), and only while the
        date in every zone their event slots' times can be read in is the build's (event_zones).
        life: seconds it must still have in it. older_code: also one another version of the code made
        from the same lists and settings, in this layout (WARM_LAYOUT), at any age: to serve while
        it's built again."""
        got = warm.load(os.path.join(WARM_DIR, kind + ".bin"), None if older_code else warm_key(kind, self.user_aliases))
        if not got:
            return None
        head, parts = got
        if older_code and not (head.get("layout") == WARM_LAYOUT and head.get("made_from") == warm_key(kind, self.user_aliases, code="")):
            return None
        built, v = head.get("built"), head.get("v")
        if not (len(parts) == 3 and isinstance(built, int) and isinstance(head.get("rows"), int) and isinstance(v, list)
                and len(v) == 2 and all(isinstance(x, str) and x for x in v) and all(p[:2] == b"\x1f\x8b" for p in parts)):
            return None
        if kind == "live":
            now, dates = now_ts(), head.get("dates")
            if not ((older_code or 0 <= now - built < EVERY["live"] - life) and isinstance(dates, dict) and dates
                    and local_dates(dates, now + life) == dates):
                return None
        return got

    def restore(self, kind, older_code=False):
        """The catalog as last built, from its warm copy: True, or False to build it from the raw
        lists. Rows, variants and snapshots as they were (the same versions: the apps get 204);
        the server-side search index is made when first needed (mcp._get_index). older_code: see
        warm_copy."""
        try:
            got = self.warm_copy(kind, older_code=older_code)
            if not got:
                return False
            head, (data, cat, art) = got
            d = json.loads(gzip.decompress(data))
            rows, variants, servers, versions = d["rows"], d["variants"], d["plex"], head["v"]
            if not (isinstance(rows, list) and len(rows) == head["rows"] and all(isinstance(r, dict) and "id" in r for r in rows)
                    and isinstance(variants, dict) and isinstance(servers, dict)):
                return False
        except Exception:  # anything not as this code wrote it: built anew from the raw lists
            return False
        # Only now, all at once: a copy that fails above leaves nothing of itself behind.
        with self.lock:
            self.rows[kind], self.variants[kind] = rows, variants
            self.snapshots[kind] = (versions[0], cat)
            self.snapshots["art:" + kind] = (versions[1], art)
            if kind == "live":
                self.game_streams = None
        self.status[kind]["count"] = len(rows)
        PLEX.update(servers)
        return True

    def build_now(self):
        live = self.rows.get("live") or []
        rows = epg.now_next(self.guide, live, self.tagger, now_ts())
        self.publish("now", {"kind": "now", "fields": ["id", "now", "ends", "next", "starts", "k"], "rows": rows})

    def build_listings(self):
        """Everything on the guide from now on, searched on the device (/listings). It's a few MB,
        so it changes only with the guide or the channels' guide ids, not every channel sync, and
        "from now on" is to the last six hours: the app skips what's over itself."""
        live = self.rows.get("live") or []
        key = (id(self.guide), hash(tuple((r["id"], r.get("epg")) for r in live if r.get("epg") and not r.get("ev"))))
        since = now_ts() // 21600 * 21600
        if getattr(self, "_listed", None) == (key, since):
            return
        self._listed = (key, since)
        t0 = time.time()
        payload = epg.listings(self.guide, live, since, self.tagger)
        self.publish("listings", payload)
        dlog(f"built listings: {len(payload['rows'])} rows in {time.time() - t0:.1f}s")

    def archive_epg_ids(self):
        """Guide ids of live channels with a catch-up archive (the ones whose guide goes back 32 h)."""
        return {r["epg"] for r in self.rows.get("live") or []
                if r.get("epg") and not r.get("ev") and (r.get("ar") or 0) > 0}

    def build_past(self):
        """Ended shows on catch-up channels for rewind and past search (/past)."""
        live = self.rows.get("live") or []
        t0 = time.time()
        payload = epg.past_listings(self.guide, live, now_ts(), self.tagger)
        self.publish("past", payload)
        dlog(f"built past: {len(payload['rows'])} rows in {time.time() - t0:.1f}s")

    def build_sports(self, leagues):
        """Publish the sports index and each changed league, with every game's streams."""
        by_league = {lg: BOARD.games(lg) for lg in BOARD.leagues()}
        everything = [g for gs in by_league.values() for g in gs]
        live = self.rows.get("live") or []
        streams = {**sports.match([g for g in everything if "r" not in g], live), **sports.match_racing(everything, live),
                   **sports.match_fights(everything, live)}
        # The guide changes only with a new guide, channel list or schedule, not with every score.
        when = frozenset((g["id"], g["t"], g.get("tv")) for g in everything)
        was = self.on_guide
        if not (was[0] is live and was[1] is self.guide and was[2] == when):
            self.on_guide = was = (live, self.guide, when, sports.guide_streams(everything, live, self.guide, SPORTS_MARKET))
        streams, local = sports.with_guide(streams, was[3], live)
        streams.update(sports.network_streams(everything, live, streams))
        with self.lock:
            self.game_streams = streams
            self.game_locals = local
        folded = [fold(r.get("t", "")) for r in live]  # once, not once per league's channel
        for lg in [lg for lg in leagues if lg in by_league]:
            channels = sports.league_channels(lg, by_league[lg], live, folded)
            self.publish("sports:" + lg, {"league": lg, "games": [sports.public(g, streams.get(g["id"], []), local.get(g["id"])) for g in by_league[lg]],
                                          **({"channels": channels} if channels else {})})
        self.publish("sports", {"leagues": [
            [lg, BOARD.label(lg), len(by_league[lg]), sum(g["st"] == "in" for g in by_league[lg])]
            for lg in by_league], "default": [lg for lg in SPORTS_DEFAULT if lg in by_league],
            **({"sheets": True} if BOARD.sheets() else {})})
        self.status["sports"]["count"] = len(everything)

    def fill_epgenius(self, guide, deep_epg=()):
        """Each playlist's EPGenius listings, for its channels the provider has none for. One that
        doesn't answer keeps its last listings."""
        raw_deep = {e[len(epgenius.PREFIX):] for e in (deep_epg or ()) if e.startswith(epgenius.PREFIX)}
        listings = {}
        for src in SOURCES:
            got = load_raw(src.raw("epgenius")) or {}
            if not (src.epgenius and got.get("tvg")):
                continue
            try:
                with fetch(got["tvg"], timeout=300) as r:
                    have = epgenius.read_listings(io.BufferedReader(r) if not hasattr(r, "peek") else r,
                                                  {p[0] for p in got["picks"].values()},
                                                  deep=raw_deep, deep_before=32 * 3600)
                save_raw(src.raw("epgenius_guide"), have)
            except Exception as e:
                log(f"{src.name}'s EPGenius listings: {type(e).__name__}: {e}")
                have = load_raw(src.raw("epgenius_guide")) or {}
            listings[str(src.n)] = have
        if not listings:
            return 0
        added = epgenius.fill(guide, self.rows.get("live") or [], self.variants.get("live") or {},
                              {str(s.n): picks_of(s) for s in SOURCES}, listings)
        dlog(f"EPGenius: listings for {added} channels the provider has none for")
        return added

    def load_guide(self):
        """True if there was a guide on disk to load (an empty one too: a provider without one)."""
        raw = load_raw("guide")
        if raw:
            self.guide = {k: [tuple(p) for p in v] for k, v in raw.items()}
            self.status["epg"]["count"] = sum(len(v) for v in self.guide.values())
        return raw is not None

    # -- provider syncs

    def sync(self, kind):
        lists = {"live": ("live_categories", "live_streams"), "movie": ("vod_categories", "vod_streams"),
                 "series": ("series_categories", "series")}
        if kind in lists:
            cats_name, items_name = lists[kind]
            failed = None
            for src in list(SOURCES):
                # One playlist failing keeps its last lists; the others still update.
                try:
                    cats, items = fetch_json(src, action="get_" + cats_name), fetch_json(src, action="get_" + items_name)
                    # Some panels answer an empty list now and then, with the categories still there: that's
                    # a bad answer, not a provider with nothing in it. Keep the last list (the caller retries).
                    if not items and cats:
                        raise ValueError(f"the provider sent {len(cats)} categories but no {items_name.replace('_', ' ')}")
                    save_raw(src.raw(cats_name), cats)
                    save_raw(src.raw(items_name), items)
                    if kind == "live":
                        sync_epgenius(src)
                except Exception as e:
                    if len(SOURCES) == 1:
                        raise
                    failed = failed or ValueError(f"{src.name}: {e}")
            if failed:
                self.build(kind)
                raise failed
        elif kind == "plex":
            if not PLEX_TOKEN:  # no Plex (or it was removed): nothing from it
                save_raw("plex_all", {"servers": {}, "sections": {}})
                PLEX.clear()
                self.status["plex"].update(count=0, servers={})
                self.build("movie")
                self.build("series")
                return
            # Every server on your account (yours and shared ones). One that doesn't answer
            # keeps its last listing. "read": when each was last read, and read whole, and its
            # libraries' keys (in "sections" order), so the next read asks only for what's new.
            old = load_raw("plex_all") or {}
            got, report = {"servers": {}, "sections": {}, "read": {}}, {}
            for res in plex_get(PLEX_TV, PLEX_TOKEN):
                if "server" not in (res.get("provides") or "") or not res.get("accessToken"):
                    continue
                sid = plex.server_id(res["clientIdentifier"])
                had = (old.get("read") or {}).get(sid)
                try:
                    sid, srv, sections, read = plex_sync_server(res, {"sections": (old.get("sections") or {}).get(sid), "read": had}, int(time.time()))
                    got["servers"][sid], got["sections"][sid], got["read"][sid] = srv, sections, read
                    report[srv["name"]] = sum(len(s[2]) for s in sections)
                except Exception as e:
                    log_once(f"plex {res.get('name')}", e)
                    report[res.get("name") or sid] = f"{type(e).__name__}"
                    if sid in (old.get("servers") or {}):
                        got["servers"][sid], got["sections"][sid] = old["servers"][sid], old["sections"][sid]
                        if had:
                            got["read"][sid] = had
            save_raw("plex_all", got)
            PLEX.update(got["servers"])
            self.status["plex"].update(count=sum(len(s[2]) for v in got["sections"].values() for s in v), servers=report)
            self.build("movie")
            self.build("series")
            return
        elif kind == "media":
            old = load_raw("media_all") or {}
            got, report = {"sections": {}}, {}
            for sid, srv in MEDIA.items():
                try:
                    got["sections"][sid] = media_sync_server(sid)
                    report[srv["name"]] = sum(len(sec[2]) for sec in got["sections"][sid])
                except Exception as e:
                    log_once(srv["name"], e)
                    report[srv["name"]] = type(e).__name__
                    if sid in (old.get("sections") or {}):
                        got["sections"][sid] = old["sections"][sid]
            save_raw("media_all", got)
            self.status["media"].update(count=sum(len(sec[2]) for v in got["sections"].values() for sec in v), servers=report)
            self.build("movie")
            self.build("series")
            return
        elif kind == "epg":
            # Each playlist's guide in turn, only for channels an earlier one doesn't cover: the
            # same channel's listings are kept once, however many playlists carry it.
            wanted = {r["epg"] for r in self.rows.get("live") or [] if r.get("epg")} or None
            deep = self.archive_epg_ids()  # catch-up channels keep 32 h back, the rest 3 h
            guide, failed = {}, None
            for src in list(SOURCES):
                want = None if wanted is None else wanted - set(guide)
                if want is not None and not want and src.n:
                    continue
                got, err = {}, None
                for lg in src.logins:
                    url = f"{lg.url}/xmltv.php?" + urllib.parse.urlencode({"username": lg.user, "password": lg.pw})
                    try:
                        with fetch(url, timeout=600) as r:
                            got = epg.parse(io.BufferedReader(r) if not hasattr(r, "peek") else r, want,
                                            now=now_ts(), deep=deep, deep_before=32 * 3600)
                        err = None
                        break
                    except Exception as e:
                        err = e
                if err is not None:
                    if len(SOURCES) == 1:
                        raise err
                    failed = failed or ValueError(f"{src.name}'s guide: {type(err).__name__}")
                    got = {k: v for k, v in self.guide.items() if want is None or k in want}  # its last listings
                guide.update({k: v for k, v in got.items() if k not in guide})
            self.status["epg"]["epgenius"] = self.fill_epgenius(guide, deep)
            if failed and not guide:  # no provider answered with listings: keep the last good guide
                raise failed
            guide = epg.merge_past(self.guide, guide, deep, now_ts(), deep_before=32 * 3600)
            self.guide = guide
            self.guide_ready = True
            self.status["epg"]["count"] = sum(len(v) for v in guide.values())
            self.build_now()
            self.build_listings()
            self.build_past()
            save_raw("guide", guide)  # serve the new guide even if the disk is full
            if failed:
                raise failed
            return
        self.build(kind)

    def series_info(self, series_id):
        hit = self.series_cache.get(series_id)
        if hit and now_ts() - hit[0] < 1800:
            return hit[1]
        px = plex.parse_id(series_id)
        if px:
            payload = plex.seasons(px[0], plex_json(px[0], f"/library/metadata/{px[1]}/allLeaves").get("Metadata"))
            self.series_cache[series_id] = (now_ts(), payload)
            return payload
        ms = mediaserver.parse_id(series_id)
        if ms:
            eps = media_get(ms[0], f"/Shows/{ms[1]}/Episodes", UserId=media_user(ms[0]), Fields="MediaSources,Overview").get("Items")
            payload = mediaserver.seasons(ms[0], eps)
            self.series_cache[series_id] = (now_ts(), payload)
            return payload
        src, plain = split_source(series_id)
        data = fetch_json(src, action="get_series_info", series_id=plain)
        mark = (lambda i: f"s{src.n}_{i}") if src.n else (lambda i: i)  # an episode id says its playlist
        # A season's poster (else the show's) stands in for episodes without a still.
        show_img = catalog._img(data.get("info") or {}, "cover")
        posters = {str(x.get("season_number")): catalog._img(x, "cover_big", "cover") for x in data.get("seasons") or [] if isinstance(x, dict)}
        seasons = []
        for num, eps in sorted((data.get("episodes") or {}).items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
            # A provider's "episode" that's a picture (.jpg: a placeholder, no video) can't play: left out.
            eps = [e for e in eps if str(e.get("container_extension") or "").lower() not in PICTURES]
            if not eps:
                continue
            # [id, number, title, ext, still ("t:/path" for TMDB), minutes, what it's about]
            seasons.append({"n": int(num) if str(num).isdigit() else num, "img": posters.get(str(num)) or show_img, "eps": [
                [mark(e.get("id")), e.get("episode_num"), e.get("title"), e.get("container_extension") or "mp4",
                 catalog._img(e.get("info") or {}, "movie_image"), _minutes((e.get("info") or {}).get("duration")),
                 _about((e.get("info") or {}).get("plot"))]
                for e in eps]})
        payload = {"seasons": seasons}
        self.series_cache[series_id] = (now_ts(), payload)
        return payload


PICTURES = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}  # episode files that are pictures, not video (as parser.js)

STATE = State()
STARTED = int(time.time())  # /health shows it, so a deploy can be checked by seeing it change
BOARD = sportsfeed.FeedBoard(SPORTS_FEED, SPORTS_LEAGUES, load_raw, save_raw, log)
HOMEVIDEO = homevideo.HomeVideo(DATA_DIR, HOME_URL, os.environ.get("HOME_PORT") or "8443", os.environ.get("SITE_ADDRESS") or ":8080", log=log)
UPDATES = updates.Updates(os.path.join(WEB_DIR, "version.json"))
PREMIUM = passes.Premium(DATA_DIR, SPORTS_FEED, SPORTS_PASS, log=log)
BOARD.token = PREMIUM.token()
AUTOCAST = autocast.AutoCast(DATA_DIR, ACCESS, BOARD, CAST_URL, auth_mode=AUTH, basic_auth=BASIC_AUTH,
                             event_tz=EVENT_TZ, prefs=PREFS, get_streams=lambda: STATE.game_streams,
                             no_room=lambda channel_id: no_room(channel_id), log=log)


def no_room(channel_id):
    """Would playing this channel need a connection its playlist hasn't got (Auto Cast asks: nobody is
    there to choose who gets cut off)? Not when it's already on here: they'd share the one."""
    try:
        src, n = dvr_playlist(channel_id)
        if src is None:
            return False
        provider_conns(src=src)  # the count full() goes by, at most 20 s old
        if not full(n, "live"):
            return False
        return not any((s.get("src") or {}).get("kind") == "live" and (s.get("src") or {}).get("id") == channel_id
                       for s in sidecar_sessions().get("sessions") or [])
    except Exception as e:  # not known: tried, as before
        log(f"autocast: connections: {type(e).__name__}: {e}")
        return False


def dvr_playlist(channel_id, v=None):
    """(playlist Source, number) a channel's recording connects on, from its chosen variant."""
    q = {"v": [str(v)]} if v is not None else {}
    var = chosen("live", str(channel_id), q)
    if not var or var.get("plex") or var.get("ms"):
        return None, None
    n = var.get("s", 0)
    return (SOURCES[n] if 0 <= n < len(SOURCES) else None), n


def internal_play_pass(uid=None):
    """A play pass the sidecar can use to fetch a channel's bytes for a recording: the scheduling
    owner's active identity (admin, shared, named or Basic user), else any active one. Empty on
    a server with AUTH=none."""
    if AUTH == "none":
        return ""
    if uid:
        w = ACCESS.user_by_id(uid)
        if w and w.get("hash"):
            return ACCESS.play_pass(w)
    for uid in ("admin", "app"):
        w = ACCESS.user_by_id(uid)
        if w and w.get("hash"):
            return ACCESS.play_pass(w)
    now = time.time()
    for u in list(ACCESS.users.values()):
        if u.get("expires", now + 1) > now:
            w = ACCESS.user_by_id(u.get("id"))
            if w and w.get("hash"):
                return ACCESS.play_pass(w)
    for b_id in sorted(ACCESS.basic):
        w = ACCESS.user_by_id(b_id)
        if w and w.get("hash"):
            return ACCESS.play_pass(w)
    return ""


DVR = dvr.Dvr(DATA_DIR, ACCESS, BOARD, auth_mode=AUTH, remux_url=REMUX_URL, port=INDEXER_PORT,
              max_bytes=int(DVR_MAX_GB * dvr.GB), keep_days=DVR_KEEP_DAYS,
              get_streams=lambda: STATE.game_streams, get_live=lambda: STATE.rows.get("live") or [],
              provider_conns=provider_conns, full=full, playlist=dvr_playlist,
              internal_pass=internal_play_pass, log=log)
# internal_pass is called with each recording's owner uid (server.py's internal_play_pass
# resolves that identity, including Basic-auth users).


def board_teams(lg="", board=None):
    """Team leagues' teams for the auto-cast favorites picker: {lg: [{id, abbr, name, logo}]}
    sorted by name. The feed's teams part, or the games' teams before that part has loaded.
    Only leagues the feed calls "team" (no racing or fight cards)."""
    b = BOARD if board is None else board
    wanted = [lg] if lg else list(b.leagues())
    out = {}
    for league in wanted:
        if b.kind(league) != "team":
            continue
        part = (getattr(b, "parts", None) or {}).get(league) or {}
        raw = part.get("teams") if isinstance(part, dict) else None
        raw = raw[1] if isinstance(raw, (list, tuple)) and len(raw) > 1 and isinstance(raw[1], dict) else {}
        seen = {}
        for tid, t in (raw or {}).items():
            if isinstance(t, dict) and str(t.get("abbr") or "").strip():
                seen[str(tid)] = t
        if not seen:
            for g in b.games(league):
                for side in ("a", "h"):
                    t = g.get(side) if isinstance(g, dict) else None
                    if isinstance(t, dict) and t.get("id") is not None and str(t.get("abbr") or "").strip():
                        seen.setdefault(str(t["id"]), t)
        teams = [{"id": tid, "abbr": str(t.get("abbr")).strip().upper(), "name": str(t.get("name") or t.get("abbr")),
                  "logo": t.get("logo") or ""} for tid, t in seen.items()]
        teams.sort(key=lambda x: (x["name"].lower(), x["name"]))
        out[league] = teams
    return out


def _about(text):
    """An episode's description, trimmed; None when there's none (or it's not text)."""
    return text.strip()[:1000] or None if isinstance(text, str) else None


def _minutes(duration):
    """'00:24:00' -> 24; None when missing."""
    m = re.fullmatch(r"(\d+):(\d{2}):(\d{2})", str(duration or ""))
    return (int(m[1]) * 60 + int(m[2]) + (int(m[3]) >= 30)) or None if m else None


_img_writes = 0


_logo_lock = threading.Lock()


def logo_url(league, abbr):
    """ESPN logo URL for one of our teams. ESPN's team list is fetched once per league and
    kept on disk (refetched after 30 days, so renamed or rebranded teams catch up)."""
    path = os.path.join(LOGO_DIR, league + ".json")
    with _logo_lock:
        try:
            if time.time() - os.path.getmtime(path) > 30 * 86400:
                raise OSError("stale")
            with open(path, encoding="utf-8") as f:
                urls = json.load(f)
        except (OSError, ValueError):
            req = urllib.request.Request(logos.TEAMS_URL.format(logos.ESPN_LEAGUES[league]),
                                         headers={"User-Agent": XTREAM_UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                urls = logos.match(league, json.load(r))
            with open(path, "w", encoding="utf-8") as f:
                json.dump(urls, f)
    return urls.get(abbr)


def prune_images():
    """Keep the image cache under IMG_CACHE_MB (oldest first), checked every 200 writes."""
    global _img_writes
    _img_writes += 1
    if _img_writes % 200:
        return
    files = [(e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(IMG_DIR) if e.is_file()]
    total, cap = sum(f[1] for f in files), IMG_CACHE_MB * 1024 * 1024
    for _, size, path in sorted(files):
        if total <= cap * 0.8:
            break
        os.remove(path)
        total -= size


def at_home(host):
    """Whether a host's name or address is on the home network or this machine (or can't be told)."""
    try:
        ips = {ipaddress.ip_address(a[4][0].partition("%")[0]) for a in socket.getaddrinfo(host, None)}
    except (OSError, ValueError, UnicodeError):
        return True
    ips = {getattr(ip, "ipv4_mapped", None) or ip for ip in ips}
    return any(ip in net for ip in ips for net in HOME_NETS) or any(not ip.is_global and ip.version == 4 for ip in ips)


_ours = {"at": 0.0, "hosts": set()}


def picture_ok(url):
    """Whether an invited friend may have this picture fetched: anything out on the internet, and at
    home only from where the catalog's own pictures are (a playlist server in the house), so a key
    can't be used to look around the owner's network."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if not at_home(host):
        return True
    if time.time() - _ours["at"] > 300:
        imgs = [r.get("img") or "" for rows in list(STATE.rows.values()) for r in rows or []]
        _ours.update(at=time.time(), hosts={(urllib.parse.urlsplit(u).hostname or "").lower() for u in imgs if u.startswith("http")})
    return host in _ours["hosts"]


class HomeRedirects(urllib.request.HTTPRedirectHandler):
    """A picture on the internet doesn't lead back into the house."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not at_home(urllib.parse.urlsplit(req.full_url).hostname or "") and not picture_ok(newurl):
            raise urllib.error.HTTPError(newurl, 403, "led home", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


PICTURE_OPENER = urllib.request.build_opener(HomeRedirects)


def picture(url):
    """(bytes, type) of an image, from the disk cache or fetched into it. Raises when it can't be had."""
    name = os.path.join(IMG_DIR, hashlib.sha1(url.encode()).hexdigest())
    try:
        with open(name, "rb") as f:
            body = f.read()
        with open(name + ".type", encoding="utf-8") as f:
            return body, f.read()
    except OSError:
        pass
    for attempt in (1, 2):  # Plex sometimes fails the first resize of a poster
        try:
            with fetch(url, timeout=10, opener=PICTURE_OPENER) as r:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0]
                body = r.read(3 * 1024 * 1024 + 1)
            break
        except Exception:
            if attempt == 2:
                raise
    if not ctype.startswith("image/") or len(body) > 3 * 1024 * 1024:
        raise TypeError("not an image")
    with open(name, "wb") as f:
        f.write(body)
    with open(name + ".type", "w", encoding="utf-8") as f:
        f.write(ctype)
    prune_images()
    return body, ctype


TICKER_WAIT = 3  # seconds the scoreboard waits for its pictures and weather: the sidecar gives up at 5
_ticker_jobs, _ticker_lock = {}, threading.Lock()


def side_by_side(jobs):
    """{name: function} run at once -> {name: what it gave}, of those done within TICKER_WAIT. A slow
    one runs on and fills its cache for the next minute's scoreboard; asked for again meanwhile, it's
    waited for and not started twice."""
    def run(name, job, box):
        try:
            box["got"] = job()
        except Exception as e:
            dlog(f"scoreboard: {name}: {type(e).__name__}")
        finally:
            with _ticker_lock:
                _ticker_jobs.pop(name, None)
    until, going = time.monotonic() + TICKER_WAIT, {}
    with _ticker_lock:
        for name, job in jobs.items():
            if name not in _ticker_jobs:
                box = {}
                t = threading.Thread(target=run, args=(name, job, box), daemon=True)
                _ticker_jobs[name] = (t, box)
                t.start()
            going[name] = _ticker_jobs[name]
    for t, _ in going.values():
        t.join(max(0.0, until - time.monotonic()))
    return {name: box["got"] for name, (_, box) in going.items() if "got" in box}


def ticker_data(rule, now):
    """What remux/ticker.py draws for a rule."""
    shown = AUTOCAST.ticker_games(rule, now)
    lists = {"next_game": [shown["next_game"]] if shown["next_game"] else [], **{k: shown[k] for k in ("live", "upcoming", "recent")}}

    def logo_at(team):
        u = str(team.get("logo") or "")
        return f"{SPORTS_FEED}/{u}" if u.startswith("img/") else u if u.startswith(("http://", "https://")) else ""
    urls = {logo_at(g[side]) for games in lists.values() for g in games for side in ("a", "h") if side in g} - {""}
    got = side_by_side({"weather": lambda: weather.get(rule.get("city") or SPORTS_MARKET, DATA_DIR),
                        **{u: lambda u=u: picture(u) for u in urls}})

    def team(t):
        out = {k: t[k] for k in ("abbr", "name", "score", "rank", "rec", "color") if t.get(k) is not None}
        body, ctype = got.get(logo_at(t)) or (b"", "")
        if 0 < len(body) < 380_000:  # the drawing takes no bigger
            out["logo"] = f"data:{ctype};base64,{base64.b64encode(body).decode()}"
        return out

    def game(g):
        return ({k: g[k] for k in ("id", "st", "t", "d", "tv", "o", "r") if g.get(k)} | {"lg": BOARD.label(g["id"].split(":")[0])}
                | {side: team(g[side]) for side in ("a", "h") if side in g})
    lists = {k: [game(g) for g in games] for k, games in lists.items()}
    return {"tz": rule.get("tz") or EVENT_TZ, "tv_name": rule.get("tv_name") or "", "leagues": [BOARD.label(lg) for lg in rule["leagues"]],
            **lists, "next_game": lists["next_game"][0] if lists["next_game"] else None,
            "weather": got.get("weather"), "updated": int(now), "token": AUTOCAST.ticker_token(rule["id"])}


def on_now(row, now):
    progs = STATE.guide.get(row.get("epg") or "")
    if not progs or row.get("ev"):
        return None
    i = bisect.bisect_right([p[0] for p in progs], now) - 1
    cur = progs[i] if i >= 0 and progs[i][1] > now else None
    return cur and cur[2] + (f": {cur[3]}" if cur[3] else "")


# range: (how far back, bucket size) in seconds
USAGE_RANGES = {"day": (86400, 600), "week": (7 * 86400, 3600), "month": (30 * 86400, 4 * 3600)}


def describe_sessions(side, conns, now):
    """The sidecar's sessions with names, catalog titles and what's on, plus the provider's
    connections that none of them explain (Dispatcharr, a direct link, another app)."""
    out, used = [], 0
    for x in side.get("sessions") or []:
        src = x.get("src") or {}
        kind, rid = src.get("kind"), src.get("id") or ""
        row, v = None, {}
        if kind in ("live", "movie"):
            row = next((r for r in STATE.rows.get(kind) or [] if r["id"] == rid), None)
            vs = STATE.variants.get(kind, {}).get(rid) or []
            v = vs[min(src.get("v") or 0, len(vs) - 1)] if vs else {}
        elif kind == "catchup":  # a live channel's recording: its first variant with an archive
            row = next((r for r in STATE.rows.get("live") or [] if r["id"] == rid), None)
            v = next((v for v in STATE.variants.get("live", {}).get(rid) or [] if v.get("archive")), {})
        # Plex streams and DVR recordings don't use one of the provider's connections.
        if x.get("alive") and kind and kind != "dvr" and not (v.get("plex") or v.get("ms") or plex.parse_id(rid) or mediaserver.parse_id(rid)):
            used += 1
        title = row and row["t"] + (f" ({row['y']})" if row.get("y") else "") + (" (rewind)" if kind == "catchup" else "")
        if kind == "dvr" and DVR:
            title = (DVR.find(rid) or {}).get("title") or title
        out.append({
            "id": x.get("id"), "who": ACCESS.name_of(x["uid"]) if x.get("uid") else "guest",
            "title": title or x.get("title") or src.get("host") or "?", "kind": kind or "link",
            "now": row and kind == "live" and on_now(row, now) or None, "quality": v.get("quality") or "",
            **{k: x.get(k) for k in ("path", "ip", "ua", "started", "idle", "bytes", "rate", "video", "audio",
                                     "fx", "dur", "alive")}})
    side_info = {"error": side["error"]} if side.get("error") else {"active": side.get("active", 0), "max": side.get("max", 0)}
    return {"streaming": len(out), "sessions": out, "provider": conns, "sidecar": side_info,
            "rate": sum(x["rate"] or 0 for x in out),
            "other": max(0, conns["active"] - used) if "active" in conns else None}


def sidecar_sessions():
    try:
        with urllib.request.urlopen(REMUX_URL + "/sessions", timeout=3) as r:
            data = json.load(r)
        if isinstance(data, dict) and isinstance(data.get("leases"), list):
            reconcile_leases(data["leases"])
        return data
    except (OSError, ValueError):
        return {"error": "sidecar unreachable"}


def sidecar_fingerprint(ep, ext, part, seconds):
    """The sidecar's fingerprint of a provider episode's audio (skips.py). The provider link
    goes to the sidecar on this machine only, and never into a log."""
    lease = f"fp-{ep}-{part}"
    try:
        q = urllib.parse.urlencode({"src": stream_url("episode", ep, ext, lease=lease, local=True), "part": part, "len": seconds})
        with urllib.request.urlopen(f"{REMUX_URL}/fingerprint?{q}", timeout=330) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"sidecar {e.code}: {(json.load(e) or {}).get('error')}") from None
    finally:
        drop_lease(lease)


def spare_connection(src=None, kind="series"):
    """A provider connection free for a background job, with one more still free for watching."""
    if not src and not SOURCES:
        return False
    src = src or source(0)
    conns = provider_conns(src=src)
    if "active" not in conns:
        return False
    total_load, total_max, any_known = _pool_load(src, kind=kind)
    has_cache = any(_cached_conns(src.n, i)[0] for i in range(len(src.logins)))
    if any_known or has_cache:
        return any_known and total_load + 2 <= total_max
    return conns["active"] + 2 <= conns["max"]


def listen_state():
    """Listening to episodes takes a provider connection: only when one stays free for watching."""
    if not ACCESS.on("skips_listen"):
        return "off"
    return "ok" if spare_connection() else "busy"


def plex_markers(ep):
    """A Plex episode's intro and credits markers (its server finds them), or None."""
    sid, key = plex.parse_id(ep)
    m = (plex_json(sid, f"/library/metadata/{key}?includeMarkers=1", timeout=10).get("Metadata") or [{}])[0]
    return skips.plex_parse(m.get("Marker"))


def show_ids(row):
    """A show row's copies as the provider's series ids (or Plex ids), best first; the row id
    when it has none. Row ids are merged ids; the provider wants its own."""
    vs = STATE.variants.get("series", {}).get(row) or []
    return [(f"s{v['s']}_" if v.get("s") else "") + str(v["series_id"]) for v in vs if "series_id" in v] or [row]


def known_show(sid):
    px, ms = plex.parse_id(sid), mediaserver.parse_id(sid)
    return px[0] in PLEX if px else ms[0] in MEDIA if ms else split_source(sid)[1].isdigit()


def skip_jobs(row, ep):
    """skips.py jobs for ep and the episode after it (so its markers are ready when it starts),
    or None for an unknown episode. Plex episodes ask their server; provider episodes ask
    SkipDB and TheIntroDB, then listen against one neighbour (one already listened to, if there is one).
    The episode may be from any of the show's copies (Pick a version), the first one usually."""
    vs = STATE.variants.get("series", {}).get(row)
    tmdb = next((v["tmdb"] for v in vs or [] if v.get("tmdb")), None)
    for sid in filter(known_show, show_ids(row)):
        if mediaserver.parse_id(sid):
            continue  # Jellyfin and Emby: not yet (their intro markers are a plugin's)
        px = plex.parse_id(sid)
        for s in STATE.series_info(sid)["seasons"]:
            eps, ids = s["eps"], [str(e[0]) for e in s["eps"]]
            if ep not in ids:
                continue

            def job(j, near, n=s["n"]):
                e = eps[j]
                if px:
                    return {"ep": ids[j], "src": "plex", "look": lambda: plex_markers(ids[j])}
                return {"ep": ids[j], "ext": e[3], "minutes": e[5], "src": "db",
                        "look": tmdb and (lambda: skips.lookup(tmdb, n, e[1], e[5])) or None,
                        "others": [(ids[k], eps[k][3], eps[k][5]) for k in near if 0 <= k < len(eps)][:1]}
            i = ids.index(ep)
            near = sorted([i + 1, i - 1], key=lambda k: not (0 <= k < len(eps) and SKIPS.has_prints(ids[k])))
            return [job(i, near)] + ([job(i + 1, [i])] if i + 1 < len(eps) else [])
    return None


def usage_step():
    """One minute tick: poll every source's logins, reconcile remux leases, and record usage."""
    conns = provider_conns(fresh=True)
    for src in list(SOURCES)[1:]:
        provider_conns(fresh=True, src=src)  # for pick(): which playlist has room
    side = sidecar_sessions()  # always reconcile leases even when provider_api fails
    if "active" not in conns:
        return  # a gap, not a zero
    other = describe_sessions(side, conns, now_ts())["other"] if not side.get("error") else conns["active"]
    try:
        USAGE.record(time.time(), conns["active"], conns["max"], conns["active"] - other)
    except OSError as e:
        log(f"usage: {e}")


def usage_loop():
    """Once a minute: the provider's connections in use, and how many were slayarr's."""
    while True:
        time.sleep(usage.EVERY - time.time() % usage.EVERY)
        usage_step()


SOURCES_LOCK = threading.Lock()
PLEX_PINS = {}  # Plex code id -> the account token once approved (kept here, never sent to the page)
QUICK = {}  # Jellyfin address -> [Quick Connect secret, its sign-in once approved]


def admin_sources(m):
    """Settings › Sources for the admin: the same {do: ...} the apps answer (SourceOps.swift), on the
    server's own sources. Nothing answered has a password, token or provider link in it."""
    dev = sourcesfile.device(DATA_DIR)
    op, text = m.get("do"), lambda k: str(m.get(k) or "").strip()
    with SOURCES_LOCK:
        entries = sourcesfile.load(SOURCES_FILE, {})
    if op == "list":
        return {"list": sourcesfile.public(entries)}
    if op == "parse":
        got = sourcesfile.parse_link(text("link"))
        if not got:
            raise sourcesfile.Failure("that link has no username and password in it")
        return {"server": got[0], "user": got[1], "pass": got[2]}
    if op == "plexCode":
        pin, code, link = sourcesfile.plex_code(dev)
        return {"id": pin, "code": code, "link": link}
    if op == "plexWait":
        token = sourcesfile.plex_token(dev, m.get("id") or 0)
        if token:
            PLEX_PINS[int(m["id"])] = token
        return {"ready": bool(token)}
    if op == "quickStart":
        server = sourcesfile.address(text("server"))
        secret, code = sourcesfile.quick_start(dev, server)
        QUICK[server] = [secret, None]
        return {"code": code}
    if op == "quickWait":
        server = sourcesfile.address(text("server"))
        if server not in QUICK:
            return {"ready": False}
        got = sourcesfile.quick_token(dev, server, QUICK[server][0])
        if got:
            QUICK[server][1] = got
        return {"ready": bool(got), "who": (got or {}).get("who", "")}
    if op == "remove":
        with SOURCES_LOCK:
            entries = [e for e in sourcesfile.load(SOURCES_FILE, {}) if e["id"] != m.get("n")]
            sourcesfile.save(SOURCES_FILE, entries)
            changed = apply_sources(entries)
            SYNC_NOW.update(changed)
        said = ""
    elif op == "removeLogin":
        with SOURCES_LOCK:
            entries, said = sources_remove_login(sourcesfile.load(SOURCES_FILE, {}), m)
            sourcesfile.save(SOURCES_FILE, entries)
            changed = apply_sources(entries)
            SYNC_NOW.update(changed)
    elif op == "addLogin":
        extra_item, said, seed_ui = sources_add_login(entries, m)
        with SOURCES_LOCK:
            entries = sourcesfile.load(SOURCES_FILE, {})
            parent = next((e for e in entries if e["id"] == m.get("n")), None)
            if not parent or parent.get("kind") != "xtream":
                raise sourcesfile.Failure("that source was removed")
            parent_name = parent.get("name") or "Xtream Codes"
            existing = list(parent.get("extra") or [])
            if 1 + len(existing) >= MAX_LOGINS:
                raise sourcesfile.Failure(f"{MAX_LOGINS} logins per source is the most")
            seen = {(sourcesfile.address(parent.get("server")).lower(), parent.get("user", ""))}
            for x in existing:
                seen.add((sourcesfile.address(x.get("server") or parent.get("server")).lower(), x.get("user", "")))
            if (extra_item["server"].lower(), extra_item["user"]) in seen:
                raise sourcesfile.Failure(f"{extra_item['user']} is already on {parent_name}")
            updated_parent = {**parent, "extra": existing + [extra_item]}
            entries = [updated_parent if e is parent else e for e in entries]
            sourcesfile.save(SOURCES_FILE, entries)
            changed = apply_sources(entries)
            SYNC_NOW.update(changed)
            if isinstance(seed_ui, dict):
                xtreams = [e for e in entries if e["kind"] == "xtream"][:5]
                src_n = next((i for i, e in enumerate(xtreams) if e["id"] == parent["id"]), None)
                if src_n is not None and src_n < len(SOURCES):
                    try:
                        mx = int(seed_ui.get("max_connections") or 0)
                        act = int(seed_ui.get("active_cons") or 0)
                    except (ValueError, TypeError):
                        mx, act = 0, 0
                    if mx > 0:
                        idx = len(SOURCES[src_n].logins) - 1
                        with _conns_lock:
                            _conns[(src_n, idx)] = {"at": time.time(), "v": {"active": act, "max": mx}}
    elif op == "save":
        new_e, is_edit, said = sources_save(entries, m, dev)
        with SOURCES_LOCK:
            entries = sourcesfile.load(SOURCES_FILE, {})
            if is_edit:
                cur = next((x for x in entries if x["id"] == new_e["id"]), None)
                if not cur:
                    raise sourcesfile.Failure("that source was removed")
                if new_e["kind"] == "xtream":
                    extras = _dedup_extras(cur.get("server", ""), new_e["server"], new_e["user"], cur.get("extra"))
                    if extras:
                        new_e["extra"] = extras
                    else:
                        new_e.pop("extra", None)
                entries = [new_e if x is cur else x for x in entries]
            else:
                if new_e["kind"] == "xtream" and len([x for x in entries if x["kind"] == "xtream"]) >= 5:
                    raise sourcesfile.Failure("five Xtream Codes playlists is the most")
                entries = entries + [new_e]
            sourcesfile.save(SOURCES_FILE, entries)
            changed = apply_sources(entries)
            SYNC_NOW.update(changed)
    else:
        raise ValueError("unknown request")
    log(f"sources: {op} ({len(entries)} now){', syncing ' + ', '.join(sorted(changed)) if changed else ''}")
    if op == "save" and changed:
        said += " · reading it now"
    return {"ok": True, "said": said, "list": sourcesfile.public(entries)}


def _norm_name(s):
    return " ".join(str(s or "").lower().split())


def _ep_ids(info):
    if not isinstance(info, dict):
        return set()
    eps_val = info.get("episodes")
    groups = eps_val.values() if isinstance(eps_val, dict) else eps_val if isinstance(eps_val, list) else ()
    return {str(e.get("id")) for eps in groups
            for e in (eps or []) if isinstance(e, dict) and e.get("id") is not None}


def check_login_parity(src, new_login, parent_name):
    """Verify new_login carries the same channel/movie/series IDs as src's cached raw lists.
    Returns the matching kinds list; raises sourcesfile.Failure if live doesn't match."""
    raw_live = load_raw(src.raw("live_streams"))
    raw_movie = load_raw(src.raw("vod_streams"))
    raw_series = load_raw(src.raw("series"))
    mismatch = f"This login has a different channel list than {parent_name} — add it as a separate source instead"

    try:
        new_live = _fetch_login(new_login, timeout=60, name=parent_name, action="get_live_streams")
    except Exception:
        raise sourcesfile.Failure("that server didn't answer while checking channels") from None
    if not isinstance(new_live, list) or not new_live:
        raise sourcesfile.Failure(mismatch)

    # Freshly added source before its first sync: a non-empty live list is all we can check.
    if raw_live is None and raw_movie is None and raw_series is None:
        return list(ALL_KINDS)

    if raw_live:
        old_map = {str(x["stream_id"]): _norm_name(x.get("name")) for x in raw_live if isinstance(x, dict) and x.get("stream_id") is not None}
        new_map = {str(x["stream_id"]): _norm_name(x.get("name")) for x in new_live if isinstance(x, dict) and x.get("stream_id") is not None}
        if not new_map:
            raise sourcesfile.Failure(mismatch)
        if old_map:
            bad = sum(1 for sid, name in old_map.items() if new_map.get(sid) != name)
            if bad / len(old_map) >= 0.01:
                raise sourcesfile.Failure(mismatch)
    kinds = ["live"]

    try:
        new_vod = _fetch_login(new_login, timeout=60, name=parent_name, action="get_vod_streams")
    except Exception:
        new_vod = None
    if isinstance(new_vod, list):
        new_vod_ids = {str(x["stream_id"]) for x in new_vod if isinstance(x, dict) and x.get("stream_id") is not None}
        if raw_movie:
            old_vod_ids = {str(x["stream_id"]) for x in raw_movie if isinstance(x, dict) and x.get("stream_id") is not None}
            if (old_vod_ids and len(old_vod_ids - new_vod_ids) / len(old_vod_ids) < 0.01) or (not old_vod_ids and new_vod_ids):
                kinds.append("movie")
        elif new_vod_ids:
            kinds.append("movie")

    try:
        new_series = _fetch_login(new_login, timeout=60, name=parent_name, action="get_series")
    except Exception:
        new_series = None
    if isinstance(new_series, list):
        new_ser_ids = {str(x["series_id"]) for x in new_series if isinstance(x, dict) and x.get("series_id") is not None}
        if raw_series:
            old_ser_list = [str(x["series_id"]) for x in raw_series if isinstance(x, dict) and x.get("series_id") is not None]
            old_ser_set = set(old_ser_list)
            ids_ok = (len(old_ser_set - new_ser_ids) / len(old_ser_set) < 0.01) if old_ser_set else bool(new_ser_ids)
            candidates = [sid for sid in old_ser_list if sid in new_ser_ids]
        else:
            ids_ok = bool(new_ser_ids)
            candidates = [str(x["series_id"]) for x in new_series if isinstance(x, dict) and x.get("series_id") is not None]
        if ids_ok:
            checked, eps_ok = 0, True
            for sid in candidates[:10]:
                try:
                    a = _ep_ids(fetch_json(src, action="get_series_info", series_id=sid))
                    b = _ep_ids(_fetch_login(new_login, timeout=30, name=parent_name, action="get_series_info", series_id=sid))
                except Exception:
                    eps_ok = False
                    break
                if not a and not b:
                    continue  # don't let empty series vacuously pass
                if a != b:
                    eps_ok = False
                    break
                checked += 1
                if checked >= 3:
                    break
            if eps_ok and (checked > 0 or not candidates):
                kinds.append("series")

    return kinds


def sources_add_login(entries, m):
    """Validate and parity-check an extra pooled login outside SOURCES_LOCK; caller saves under lock."""
    text = lambda k: str(m.get(k) or "").strip()  # noqa: E731
    parent = next((e for e in entries if e["id"] == m.get("n")), None)
    if not parent or parent.get("kind") != "xtream":
        raise sourcesfile.Failure("that isn't an Xtream Codes source")
    parent_name = parent.get("name") or "Xtream Codes"
    server, user, pw = sourcesfile.address(text("server")), text("user"), str(m.get("pass") or "")
    if text("link"):
        got = sourcesfile.parse_link(text("link"))
        if not got:
            raise sourcesfile.Failure("that link has no username and password in it")
        server, user, pw = got
    server = server or sourcesfile.address(parent.get("server"))
    if not (server and user and pw):
        raise sourcesfile.Failure("it needs a username and password")
    existing = list(parent.get("extra") or [])
    if 1 + len(existing) >= MAX_LOGINS:
        raise sourcesfile.Failure(f"{MAX_LOGINS} logins per source is the most")
    seen = {(sourcesfile.address(parent.get("server")).lower(), parent.get("user", ""))}
    for x in existing:
        seen.add((sourcesfile.address(x.get("server") or parent.get("server")).lower(), x.get("user", "")))
    if (server.lower(), user) in seen:
        raise sourcesfile.Failure(f"{user} is already on {parent_name}")
    ui = sourcesfile.check_xtream(server, user, pw)
    if isinstance(ui, dict):
        exp = _parse_exp(ui.get("exp_date"))
        if exp and exp < time.time():
            raise sourcesfile.Failure("that login has expired")
    xtreams = [e for e in entries if e["kind"] == "xtream"][:5]
    src_n = next((i for i, e in enumerate(xtreams) if e["id"] == parent["id"]), None)
    if src_n is None:
        raise sourcesfile.Failure("source not active")
    src = SOURCES[src_n] if src_n < len(SOURCES) else Source(src_n, parent_name, parent["server"], parent["user"], parent.get("pass", ""),
                                                             parent.get("epgenius", ""), existing)
    kinds = check_login_parity(src, Login(server, user, pw), parent_name)
    extra_item = {"id": sourcesfile.new_id(), "server": server, "user": user, "pass": pw, "kinds": kinds}
    return extra_item, f"✓ added {user} ({', '.join(kinds)})", ui if isinstance(ui, dict) else None


def sources_remove_login(entries, m):
    """Remove an extra pooled login from an Xtream source."""
    parent = next((e for e in entries if e["id"] == m.get("n")), None)
    if not parent or parent.get("kind") != "xtream":
        raise sourcesfile.Failure("that isn't an Xtream Codes source")
    lid = str(m.get("loginId") or "").strip()
    existing = list(parent.get("extra") or [])
    gone = next((x for x in existing if x.get("id") == lid), None)
    if not gone:
        raise sourcesfile.Failure("login not found")
    kept = [x for x in existing if x.get("id") != lid]
    updated_parent = dict(parent)
    if kept:
        updated_parent["extra"] = kept
    else:
        updated_parent.pop("extra", None)
    entries = [updated_parent if e is parent else e for e in entries]
    return entries, f"removed {gone.get('user') or 'login'}"


def _dedup_extras(old_server, new_server, new_user, extras):
    """Drop any extra matching the new primary (server, user), and pin blank-server extras to
    old_server if the primary server changed so they don't silently repoint."""
    old_srv = sourcesfile.address(old_server)
    new_srv = sourcesfile.address(new_server)
    primary = (new_srv.lower(), new_user)
    out = []
    for x in extras or ():
        eff = sourcesfile.address(x.get("server") or old_srv)
        if (eff.lower(), x.get("user", "")) == primary:
            continue
        item = dict(x)
        if not item.get("server") and old_srv and old_srv.lower() != new_srv.lower():
            item["server"] = old_srv
        out.append(item)
    return out


def sources_save(entries, m, dev):
    """Validate and build an added (no n) or changed (n) source; caller commits under SOURCES_LOCK."""
    kind, text = m.get("kind"), lambda k: str(m.get(k) or "").strip()
    if kind not in sourcesfile.KINDS:
        raise ValueError("which kind is it?")
    old = next((e for e in entries if e["id"] == m.get("n")), None)
    e = dict(old) if old else {"id": sourcesfile.new_id(), "kind": kind}
    e["name"] = text("name") or e.get("name") or ""
    if kind == "xtream":
        server, user, pw = sourcesfile.address(text("server")), text("user"), str(m.get("pass") or "")
        if text("link"):
            got = sourcesfile.parse_link(text("link"))
            if not got:
                raise sourcesfile.Failure("that link has no username and password in it")
            server, user, pw = got
        pw = pw or (old or {}).get("pass", "")  # left blank: unchanged
        if not (server and user and pw):
            raise sourcesfile.Failure("it needs the server, username and password")
        if len([x for x in entries if x["kind"] == "xtream" and x is not old]) >= 5:
            raise sourcesfile.Failure("five Xtream Codes playlists is the most")
        sourcesfile.check_xtream(server, user, pw)
        e.update(server=server, user=user, **{"pass": pw})
        e["name"] = e["name"] or urllib.parse.urlsplit(server).hostname or "Xtream Codes"
        said = f"✓ {e['name']} signed in"
        if text("epgenius") == "off":
            e.pop("epgenius", None)
        elif text("epgenius"):
            try:
                _, picks = epgenius.read_playlist(epgenius_list(text("epgenius"), 30))
            except Exception:
                raise sourcesfile.Failure("that EPGenius link didn't answer: check it opens") from None
            if not picks:
                raise sourcesfile.Failure("that isn't an EPGenius list (no channels in it)")
            e["epgenius"] = text("epgenius")
            said += f" · EPGenius: {len(picks)} channels"
    elif kind == "plex":
        token = PLEX_PINS.pop(int(m["pin"]), None) if m.get("pin") else None
        token = token or (old or {}).get("token", "")
        if not token:
            raise sourcesfile.Failure("sign in with Plex first")
        sourcesfile.check_plex(token)
        e.update(token=token, name=e["name"] or "Plex")
        said = "✓ Plex signed in"
    else:
        server = sourcesfile.address(text("server"))
        if not server:
            raise sourcesfile.Failure("it needs the server's address")
        if m.get("quick") and (QUICK.get(server) or [None, None])[1]:
            got = QUICK.pop(server)[1]
        elif text("user"):
            got = sourcesfile.password(dev, server, text("user"), str(m.get("pass") or ""))
        elif text("key"):
            got = {"token": text("key"), "user": "", "who": ""}
        elif old and old.get("token") and old.get("server") == server:
            got = {"token": old["token"], "user": old.get("user", ""), "who": old.get("who", "")}
        else:
            raise sourcesfile.Failure("sign in first")
        sourcesfile.check_media(server, got["token"])
        e.update(server=server, token=got["token"], user=got["user"], who=got["who"], name=e["name"] or kind.title())
        said = f"✓ Signed in to {e['name']}" + (f" as {got['who']}" if got["who"] else "")
    return e, bool(old), said


def load_guide():
    """The guide from disk, then now/next and the listings: after the server is up, on the
    scheduler's own thread (before its first sync), so a sync's newer guide is never overwritten.
    Until then /now and /listings say 503 and the apps ask again. With none on disk, they wait for
    the first guide sync (the scheduler's, as soon as it can), unless there's no playlist to have one."""
    t0 = time.time()
    loaded = False
    try:
        loaded = STATE.load_guide()
    except Exception as e:
        log_once("guide from disk", e)
    if loaded or not SOURCES:
        guide_ready()
        log(f"guide ready in {time.time() - t0:.1f}s, {STATE.status['epg']['count']} listings")
    else:
        log("no guide on disk: now/next and the listings wait for the first guide sync")


def guide_ready():
    """now/next and the listings from the guide there is, and kept up from here on."""
    STATE.guide_ready = True
    try:
        STATE.build_now()
        STATE.build_listings()
        STATE.build_past()
    except Exception as e:
        log(f"now/next failed: {e}")


def scheduler():
    """Runs provider syncs one at a time, each on its own interval."""
    load_guide()
    due = {}
    for kind in EVERY:
        name = {"live": "live_streams", "movie": "vod_streams", "series": "series", "epg": "guide", "plex": "plex_all",
                "media": "media_all"}[kind]
        age = raw_age(name)
        due[kind] = 0 if age is None else time.time() + max(0, EVERY[kind] - age)
    if not STATE.guide_ready:  # nothing from disk (a guide file that didn't read): this round
        due["epg"] = 0
    last_now = 0
    last_past, last_past_at = now_ts() // 1800, time.time()
    while True:
        while SYNC_NOW:  # a source was added, changed or removed (Settings › Sources)
            due[SYNC_NOW.pop()] = 0
        for kind in ("live", "movie", "series", "plex", "media", "epg"):  # the guide is the slowest download: last
            if time.time() >= due.get(kind, float("inf")):
                t0 = time.time()
                try:
                    STATE.sync(kind)
                    STATE.status[kind].update(ok=now_ts(), error=None)
                    due[kind] = time.time() + EVERY[kind]
                    log(f"synced {kind} in {time.time() - t0:.1f}s, {STATE.status[kind]['count']} rows")
                except Exception as e:  # keep serving the last good copy
                    STATE.status[kind]["error"] = f"{type(e).__name__}: {e}"
                    due[kind] = time.time() + RETRY_AFTER
                    log_once(f"sync {kind}", e)
        if STATE.guide_ready and time.time() - last_now >= 60:
            last_now = time.time()
            try:
                STATE.build_now()
            except Exception as e:
                log(f"now/next failed: {e}")
        if STATE.guide_ready and (now_ts() // 1800 != last_past or time.time() - last_past_at >= 900):
            last_past, last_past_at = now_ts() // 1800, time.time()
            try:
                STATE.build_past()  # shows that just ended appear without waiting for the next guide sync
            except Exception as e:
                log(f"past listings failed: {e}")
        time.sleep(5)


def sports_loop():
    """Keeps every league's games in step with the sports feed on their own thread, so a slow
    feed never holds up the provider syncs, and rematches them to the channels."""
    matched_with = None     # the live rows and guide the last build matched against
    while True:
        try:
            BOARD.token = PREMIUM.token()
            changed = BOARD.step()
            live = STATE.rows.get("live")
            if not (matched_with and matched_with[0] is live and matched_with[1] is STATE.guide):
                changed, matched_with = set(BOARD.leagues()), (live, STATE.guide)  # new channels or guide: rematch all
            if changed or "sports" not in STATE.snapshots:
                STATE.build_sports(changed)
                STATE.status["sports"].update(ok=now_ts(), error=None)
        except Exception as e:
            STATE.status["sports"]["error"] = f"{type(e).__name__}: {e}"
            log_once("sports", e)
        PREMIUM.step()  # after the games: they don't wait on it
        time.sleep(15)


def autocast_loop():
    """Runs the auto-cast rules on their own thread, so a slow TV wake or play never holds up
    live sports refreshes."""
    autocast.loop(AUTOCAST, log_once=log_once, log=log)


def dvr_loop():
    """Schedules recordings and stops them on their own thread (dvr.py)."""
    dvr.loop(DVR, log_once=log_once, log=log)


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "slayarr-indexer"
    busy = 0  # requests being answered now: stopping waits for these, not for idle keep-alive connections

    def parse_request(self):
        if not super().parse_request():
            return False
        # A request with a body is the last on its connection. Whatever of it isn't read would be taken
        # for the next request, one the gateway never saw: a stranger's, looking like this machine's own.
        if (self.headers.get("Content-Length") or "0").strip() != "0" or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        if STOPPING.is_set():  # a kept-alive connection asking again while stopping: no new work, and closed
            self.send_error(503, "stopping")
            self.close_connection = True
            return False
        with BUSY_LOCK:
            Handler.busy += 1
        self._busy = True
        return True

    def end_headers(self):
        # Said, so the gateway doesn't send the next one down it.
        if getattr(self, "close_connection", False) and not any(h.lower().startswith(b"connection:") for h in self._headers_buffer):
            self.send_header("Connection", "close")
        super().end_headers()

    def handle_one_request(self):
        try:
            super().handle_one_request()
        finally:
            if getattr(self, "_busy", False):
                self._busy = False
                with BUSY_LOCK:
                    Handler.busy -= 1

    def log_message(self, fmt, *args):
        pass

    def cors(self):
        origin = self.headers.get("Origin")
        if origin and (origin in ALLOWED_ORIGINS or origin in HOMEVIDEO.pages):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def send(self, status, body=b"", ctype="application/json", headers=None):
        self.send_response(status)
        self.cors()
        if body:
            self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, obj):
        self.send(status, json.dumps(obj).encode())

    def local(self):
        """The remux sidecar calling directly. Anything forwarded (Cloudflare's Cf-Connecting-Ip,
        Caddy's X-Forwarded-For and X-Slayarr-Gateway) is someone else, even from 127.0.0.1."""
        return self.client_address[0] in ("127.0.0.1", "::1") and not any(
            self.headers.get(h) for h in ("Cf-Connecting-Ip", "X-Forwarded-For", "X-Slayarr-Gateway"))

    def caller(self):
        """Whose guesses these are (Access.who): the address the gateway saw, or the one before it
        when that was a tunnel or proxy in the house. Never a header a stranger could write: what
        they send is only looked at when it came through something at home. The sidecar and the
        cast server pass on who asked them (X-Slayarr-For)."""
        h = self.headers.get
        hops = h("X-Slayarr-For") or "" if self.local() else f"{h('X-Slayarr-Forwarded') or ''},{h('X-Forwarded-For') or ''}"
        hops = [x.strip() for x in hops.split(",") if x.strip()] or [self.client_address[0]]
        ip = None
        for x in hops[:-3:-1]:  # the last, and the one before it
            try:
                ip = ipaddress.ip_address(x)
            except ValueError:
                break
            if not any(ip in net for net in HOME_NETS):
                break
        if ip is None:
            return "?"
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)

    def home(self):
        """Someone on the server's own network, as far as it can tell: a private address that isn't
        the one everything is passed on from (default_gateway), nothing that forwarded it before
        the gateway (through a tunnel or another proxy everyone looks local), and the server
        reached by a home name or address, not a public one."""
        if any(self.headers.get(h) for h in ("Cf-Connecting-Ip", "X-Slayarr-Forwarded", "Forwarded", "X-Real-Ip")):
            return False
        peer = self.client_address[0]
        if peer in ("127.0.0.1", "::1") and self.headers.get("X-Slayarr-Gateway"):
            peer = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()  # who the gateway saw
        host = self.headers.get("Host") or ""
        name = (host[1:].split("]")[0] if host.startswith("[") else host.rsplit(":", 1)[0] if host.count(":") == 1 else host).lower()

        def near(text):
            ip = ipaddress.ip_address(text)
            return any(ip in net for net in HOME_NETS)  # not is_private: that takes in far more
        try:
            # Passed on by Docker or the router, so it could be anyone: Linux shows the gateway's
            # address, Docker Desktop (Mac, Windows) its own 192.168.65.x for every visitor.
            if not near(peer) or peer == GATEWAY or peer.startswith("192.168.65."):
                return False
        except ValueError:
            return False
        try:
            return near(name)
        except ValueError:
            return name == "localhost" or "." not in name or name.endswith((".local", ".lan", ".home.arpa"))

    def claim(self, body):
        """A new server's first visitor becomes its owner."""
        # Not a page of somebody else's, open in a browser at home.
        origin, host = self.headers.get("Origin"), (self.headers.get("Host") or "").lower()
        if origin and origin not in ALLOWED_ORIGINS and urllib.parse.urlsplit(origin).netloc.lower() != host:
            return self.json(403, {"error": "set this server up from its own page"})
        try:
            m = json.loads(body or b"{}")
            code, own = m.get("code"), m.get("key")
        except (ValueError, AttributeError):
            code = own = None
        was = ACCESS.setup_code
        try:
            key = ACCESS.claim(code if isinstance(code, str) else None, self.home(), own if isinstance(own, str) else "")
        except ValueError as e:
            return self.json(400, {"error": "the key: " + str(e)})
        except PermissionError as e:
            return self.json(409, {"error": str(e)})
        except LookupError as e:
            if ACCESS.setup_code != was:
                log(f"too many wrong setup codes. The new one: {ACCESS.setup_code}")
            return self.json(403, {"error": str(e), "code": True})
        log("this server has an owner now (who lost their key? owner-key \"a new key\" on this machine)")
        self.json(200, {"key": key})

    def logged_in(self):
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Basic "):
            return False
        try:
            return base64.b64decode(header[6:]).decode() in BASIC_AUTH
        except ValueError:
            return False

    def _bearer(self):
        header = self.headers.get("Authorization") or ""
        if len(header) > 7 and header[:7].lower() == "bearer ":
            return header[7:].strip()
        return ""

    def who(self, q, allow_query=True, allow_oauth=False, resource=None):
        """{role, id, name, hash} for this request (role admin or user), or None.
        ADMIN_KEY works in every AUTH mode."""
        key = self._bearer() or self.headers.get("X-Key") or ((q.get("key") or [""])[0] if allow_query else "")
        if allow_oauth and key.startswith("oat."):
            found = ACCESS.who_oauth(key, resource=resource, allow_anon=(AUTH == "none"))
            if found:
                dlog(f"{self.command} {self.path.split('?')[0].split('#')[0]} by {ACCESS.name_of(found['id'])} (oauth)")
            return found
        found = ACCESS.who(key, self.caller())
        if found:
            if found["hash"]:
                dlog(f"{self.command} {self.path.split('?')[0].split('#')[0]} by {ACCESS.name_of(found['id'])}")
            return found
        if AUTH == "none":
            return {"role": "user", "id": "anon", "name": "anyone", "hash": ""}
        if AUTH == "basic":
            header = self.headers.get("Authorization") or ""
            try:
                login = base64.b64decode(header[6:]).decode() if header.startswith("Basic ") else ""
            except ValueError:
                login = ""
            return ACCESS.who_basic(login) if login else None
        if ACCESS.unowned() and self.local():
            return {"role": "user", "id": "local", "name": "local", "hash": ""}  # no keys set up: this machine only
        return None

    def authed(self, q):
        return self.who(q) is not None

    def admin(self, q):
        """True for the admin; otherwise answers 403 and returns False."""
        w = self.who(q)
        if w and w["role"] == "admin":
            return True
        self.json(403, {"error": "admin only" if ADMIN_KEY else "set ADMIN_KEY in .env first"})
        return False

    def unauthorized(self, allow_query=True, headers=None):
        if AUTH == "basic":
            return self.send(401, b'{"error": "sign in"}', headers={"WWW-Authenticate": 'Basic realm="tv", charset="UTF-8"', **(headers or {})})
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query) if allow_query else {}
        key = self._bearer() or self.headers.get("X-Key") or (q.get("key") or [""])[0]
        body = json.dumps({"error": "this invite has expired" if ACCESS.expired(key) else
                           "too many wrong keys just now: try again in ten minutes" if key and ACCESS.guessing(self.caller()) else "missing or wrong key",
                           "expired": ACCESS.expired(key)}).encode()
        self.send(401, body, headers=headers)

    def public_origin(self):
        """Scheme + host this request arrived at (for public share links and railgun casts)."""
        host = (self.headers.get("Host") or "127.0.0.1").strip()
        cf = self.headers.get("Cf-Visitor") or ""
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if '"https"' in cf or proto == "https":
            scheme = "https"
        else:
            name = (host[1:].split("]")[0] if host.startswith("[") else host.rsplit(":", 1)[0] if host.count(":") == 1 else host).lower()
            try:
                ip = ipaddress.ip_address(name)
                local = any(ip in net for net in HOME_NETS)
            except ValueError:
                local = name == "localhost" or "." not in name or name.endswith((".local", ".lan", ".home.arpa"))
            scheme = "http" if local else "https"
        return f"{scheme}://{host}"

    @staticmethod
    def _is_mcp(path):
        return (path.rstrip("/") or "/") in ("/mcp", "/idx/mcp")

    def _mcp_origin_ok(self):
        if mcp.origin_allowed(self.headers.get("Origin"), self.public_origin(), ALLOWED_ORIGINS):
            return True
        self.json(403, {"error": "origin not allowed"})
        return False

    def static(self, rel):
        """The web app (WEB_DIR) at /tv/: index.html, player/, etc."""
        if AUTH == "basic" and not self.logged_in():
            return self.unauthorized()
        root = os.path.realpath(WEB_DIR)
        path = os.path.realpath(os.path.join(root, urllib.parse.unquote(rel)))
        if path != root and not path.startswith(root + os.sep):
            return self.json(404, {"error": "not found"})
        if os.path.isdir(path):
            if not self.path.split("?")[0].endswith("/"):
                return self.send(301, headers={"Location": self.path.split("?")[0] + "/" + ("?" + self.path.split("?", 1)[1] if "?" in self.path else "")})
            path = os.path.join(path, "index.html")
        try:
            st = os.stat(path)
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            return self.json(404, {"error": "not found"})
        etag = f'"{int(st.st_mtime)}-{st.st_size}"'
        if path.endswith(os.path.join("player", "index.html")):
            body, etag = self.preview(body), None
        if etag and self.headers.get("If-None-Match") == etag:
            return self.send(304, headers={"ETag": etag, "Cache-Control": FRESH})
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Cache-Control", FRESH)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def preview(self, body):
        """Player page: put the video's title (?title=) and an absolute icon address into the
        HTML, for share sheets and chat apps that read the page without running it."""
        parts = urllib.parse.urlsplit(self.path)
        title = (urllib.parse.parse_qs(parts.query).get("title") or [""])[0].strip()[:200]
        host = self.headers.get("Host") or ""
        local = host.split(":")[0] in ("localhost", "127.0.0.1") or host.split(":")[0].replace(".", "").isdigit()
        base = f"{'http' if local else 'https'}://{host}{parts.path.rsplit('/player/', 1)[0]}/"
        html = body.decode("utf-8")
        html = html.replace('<meta property="og:image" content="../icon-512.png" />', f'<meta property="og:image" content="{base}icon-512.png" />', 1)
        if title:
            t = escape(title, quote=True)
            html = html.replace("<title>slayarr</title>", f"<title>{t} · slayarr</title>", 1)
            html = html.replace('<meta property="og:title" content="slayarr" />', f'<meta property="og:title" content="{t}" />', 1)
        # A watch-together link: say so, with the poster (Discord, iMessage and such show it).
        q = urllib.parse.parse_qs(parts.query)
        if (q.get("room") or [""])[0]:
            art = self.same_site((q.get("art") or [""])[0])
            extra = '<meta property="og:description" content="🍿 Watch together on slayarr: tap to join" />'
            if art:
                extra += f'\n    <meta property="og:image" content="{escape(art, quote=True)}" />'
                html = html.replace(f'<meta property="og:image" content="{base}icon-512.png" />', "", 1)
            html = html.replace('<meta property="og:site_name" content="slayarr" />', '<meta property="og:site_name" content="slayarr" />\n    ' + extra, 1)
        return html.encode("utf-8")

    def do_OPTIONS(self):
        parts = urllib.parse.urlsplit(self.path)
        p = (parts.path[len("/idx"):] if parts.path.startswith("/idx") else parts.path).rstrip("/") or "/"
        self.send_response(204)
        if p.startswith("/.well-known/") or p in ("/oauth/register", "/oauth/token"):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        else:
            self.cors()
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Mcp-Protocol-Version, X-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        parts = urllib.parse.urlsplit(self.path)
        if self._is_mcp(parts.path):
            if not self._mcp_origin_ok():
                return
            return self.send(405, b'{"error": "method not allowed"}', headers={"Allow": "POST, OPTIONS"})
        self.json(404, {"error": "not found"})

    def mcp_post(self, q):
        if not self._mcp_origin_ok():
            self.close_connection = True
            return
        if "key" in q:
            self.close_connection = True
            return self.json(400, {"error": "pass the key in the Authorization: Bearer header, not the URL"})
        origin = self.public_origin()
        w = self.who(q, allow_query=False, allow_oauth=True, resource=f"{origin}/mcp")
        if not w:
            self.close_connection = True
            dlog("POST /mcp -> 401")
            tok = self._bearer() or self.headers.get("X-Key") or ""
            www = f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource/mcp", scope="slayarr offline_access"'
            if tok:
                www += ', error="invalid_token"'
            return self.unauthorized(allow_query=False, headers={"WWW-Authenticate": www})
        if not ACCESS.on("mcp"):
            self.close_connection = True
            return self.json(403, {"error": "MCP is switched off on this server"})
        if w["role"] != "admin" and not ACCESS.on("mcp_users") and not (AUTH == "none" and not ACCESS.admin_hash):
            self.close_connection = True
            return self.json(403, {"error": "MCP is admin-only on this server (/admin mcp_users on to allow others)"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return self.json(400, {"error": "bad Content-Length"})
        if n < 0:
            self.close_connection = True
            return self.json(400, {"error": "bad Content-Length"})
        if n > (1 << 20):
            self.close_connection = True
            return self.json(413, {"error": "too big: 1 MB at most"})
        body = self.rfile.read(n) if n > 0 else b""
        try:
            msg = json.loads(body)
        except ValueError:
            return self.json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        tok = self._bearer() or self.headers.get("X-Key") or ""
        auth_hdr = self.headers.get("Authorization") or ""
        cast_auth = {"X-Key": tok} if tok else ({"Authorization": auth_hdr} if auth_hdr.startswith("Basic ") else {})
        ctx = {
            "who": w,
            "is_guest": bool(ACCESS.expires_of(w)),
            "origin": origin,
            "cast_url": CAST_URL,
            "cast_auth": cast_auth,
            "state": STATE,
            "board": BOARD,
            "access": ACCESS,
            "lists": LISTS,
            "prefs": PREFS,
            "langs": LANGS,
            "event_tz": EVENT_TZ,
            "sports_default": SPORTS_DEFAULT,
            "sports_market": SPORTS_MARKET,
            "show_ids": show_ids,
            "known_show": known_show,
            "clip_title": clip_title,
        }
        try:
            status, resp, hdrs = mcp.handle(msg, ctx)
        except Exception as e:  # noqa: BLE001
            log(f"mcp failed: {type(e).__name__}: {e}")
            dlog(f"mcp traceback: {traceback.format_exc()}")
            req_id = msg.get("id") if isinstance(msg, dict) else None
            return self.json(500, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": "Internal error"}})
        dlog(f"POST /mcp {msg.get('method') if isinstance(msg, dict) else '?'} -> {status} by {w['name']}")
        if resp is None:
            return self.send(status, b"", headers=hdrs)
        self.send(status, json.dumps(resp, ensure_ascii=False).encode(), "application/json", headers=hdrs)

    def oauth_post(self, path):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return self.json(400, {"error": "bad Content-Length"})
        if n < 0:
            self.close_connection = True
            return self.json(400, {"error": "bad Content-Length"})
        if n > 16 * 1024:
            self.close_connection = True
            return self.json(413, {"error": "too big: 16 KB at most"})
        body = self.rfile.read(n) if n > 0 else b""
        origin = self.public_origin()
        if path == "/oauth/register":
            if not ACCESS.on("mcp"):
                dlog("POST /idx/oauth/register -> 403 (disabled)")
                return self.json(403, {"error": "access_denied", "error_description": "MCP is switched off"})
            st, res = OAUTH.register(body)
            dlog(f"POST /idx/oauth/register -> {st}")
            return self.send(st, json.dumps(res).encode(), headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})
        if path == "/oauth/authorize":
            req_origin = self.headers.get("Origin") or ""
            cookie_hdr = self.headers.get("Cookie") or ""
            st, res_body, ctype, hdrs = OAUTH.authorize_post(body, cookie_hdr, origin, auth_mode=AUTH, req_origin=req_origin, addr=self.caller())
            dlog(f"POST /idx/oauth/authorize -> {st} (cookie={'yes' if bool(cookie_hdr) else 'no'}, origin={req_origin or '-'})")
            return self.send(st, res_body, ctype, headers=hdrs)
        st, res = OAUTH.token(body, self.headers.get("Content-Type") or "", origin, auth_mode=AUTH, auth_header=self.headers.get("Authorization") or "")
        dlog(f"POST /idx/oauth/token -> {st}" + (f" ({res.get('error')})" if st != 200 and isinstance(res, dict) else ""))
        return self.send(st, json.dumps(res).encode(),
                         headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store", "Pragma": "no-cache"})

    def do_POST(self):
        """Player recordings (/admin/log: sendBeacon and fetch post them as text/plain), and the
        admin's Settings › Sources (/admin/sources)."""
        parts = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(parts.query)
        if self._is_mcp(parts.path):
            return self.mcp_post(q)
        opath = (parts.path[len("/idx"):] if parts.path.startswith("/idx") else parts.path).rstrip("/") or "/"
        if opath in ("/oauth/register", "/oauth/authorize", "/oauth/token"):
            return self.oauth_post(opath)
        if parts.path not in ("/idx/admin/log", "/admin/log", "/idx/admin/sources", "/admin/sources", "/idx/admin/debug", "/admin/debug",
                              "/idx/admin/homevideo", "/admin/homevideo", "/idx/claim", "/claim", "/idx/owner", "/owner", "/idx/lease", "/lease",
                              "/idx/premium", "/premium", "/idx/autocast", "/autocast", "/idx/dvr", "/dvr"):
            return self.json(404, {"error": "not found"})
        if parts.path.endswith("/debug"):
            self.close_connection = True  # whatever was sent with it isn't read
            return self.admin_debug(q)
        try:
            n = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return self.json(400, {"error": "bad Content-Length"})
        # A megabyte for most; the sources take an EPGenius playlist pasted or picked whole, and a
        # big provider's is a few megabytes (1.1 MB was refused, 2026-11-26).
        most = 16 << 20 if parts.path.endswith("/sources") else 1 << 20
        if n > most:
            return self.json(413, {"error": f"too big: {most >> 20} MB at most"})
        if parts.path.endswith("/sources") and not self.admin(q):  # before 16 MB are read
            self.close_connection = True
            return
        body = self.rfile.read(n)
        if parts.path.endswith("/lease"):
            if not self.local():
                return self.json(403, {"error": "local callers only"})
            drop = (q.get("drop") or [""])[0].strip()
            if not drop and body:
                try:
                    drop = str((json.loads(body) or {}).get("drop") or "").strip()
                except ValueError:
                    drop = ""
            drop_lease(drop)
            return self.json(200, {"ok": True})
        if parts.path in ("/idx/autocast", "/autocast"):
            return self.autocast_post(q, body)
        if parts.path in ("/idx/dvr", "/dvr"):
            return self.dvr_post(q, body)
        if parts.path.endswith("/homevideo"):
            return self.admin(q) and self.admin_homevideo(body)
        if parts.path.endswith("/claim"):
            return self.claim(body)
        if parts.path.endswith("/owner"):
            # A new owner's key: from the owner (Settings), or from the server itself for one who
            # lost theirs (the owner-key command, which only someone on the machine can run).
            if not (self.local() or self.admin(q)):
                return
            try:
                ACCESS.set_owner_key(json.loads(body or b"{}").get("key"))
            except (ValueError, AttributeError) as e:
                return self.json(400, {"error": "the key: " + str(e)})
            except PermissionError as e:
                return self.json(409, {"error": str(e)})
            log("the owner's key was changed")
            return self.json(200, {"ok": True})
        if not self.admin(q):
            return
        if parts.path.endswith("/premium"):
            try:
                PREMIUM.turn_on()
            except Exception as e:  # noqa: BLE001 - whatever it was, the page says to try again
                log(f"premium: couldn't turn it on: {type(e).__name__}: {e}")
                return self.json(502, {"error": "slayarr’s service didn’t answer. Try again in a minute."})
            BOARD.token = PREMIUM.token()
            return self.json(200, {"premium": BOARD.has_premium(), "offer": PREMIUM.shown()})
        if parts.path.endswith("/sources"):
            try:
                m = json.loads(body or b"{}")
            except ValueError:
                return self.json(400, {"error": "bad request"})
            try:
                return self.json(200, admin_sources(m if isinstance(m, dict) else {}))
            except (sourcesfile.Failure, LookupError, ValueError) as e:
                return self.json(200, {"error": str(e)})
        try:
            j = json.loads(body)
            ok = DEVLOGS.add(j.get("dev"), j.get("label"), j.get("player"), j.get("lines") or [])
        except (ValueError, AttributeError, OSError) as e:
            return self.json(400, {"error": type(e).__name__})
        self.json(200 if ok else 400, {"ok": ok})

    def admin_log(self, q):
        if not self.admin(q):
            return
        one = lambda k: (q.get(k) or [""])[0]
        if one("clear"):
            return self.json(200, {"ok": DEVLOGS.clear(one("clear"))})
        if one("dev"):
            got = DEVLOGS.read(one("dev"), int(one("since") or 0) if one("since").isdigit() else 0)
            return self.json(200 if got else 400, got or {"error": "bad device"})
        DEVLOGS.prune()
        self.json(200, {"devices": DEVLOGS.devices()})

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/tv" or parts.path.startswith("/tv/"):
            try:
                return self.static(parts.path[4:])
            except (BrokenPipeError, ConnectionResetError):
                return
        if self._is_mcp(parts.path):
            if not self._mcp_origin_ok():
                return
            return self.send(405, b'{"error": "method not allowed"}', headers={"Allow": "POST, OPTIONS"})
        path = parts.path[len("/idx"):] if parts.path.startswith("/idx") else parts.path
        q = urllib.parse.parse_qs(parts.query)
        try:
            if path in ("", "/", "/health"):
                return self.health()
            p_norm = path.rstrip("/") or "/"
            if p_norm == "/.well-known/oauth-protected-resource" or p_norm.startswith("/.well-known/oauth-protected-resource/"):
                if not ACCESS.on("mcp"):
                    return self.json(404, {"error": "not found"})
                dlog(f"GET {p_norm} -> 200")
                return self.send(200, json.dumps(OAUTH.protected_resource(self.public_origin())).encode(),
                                 headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})
            if (p_norm in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration")
                    or p_norm.startswith(("/.well-known/oauth-authorization-server/", "/.well-known/openid-configuration/"))):
                if not ACCESS.on("mcp"):
                    return self.json(404, {"error": "not found"})
                dlog(f"GET {p_norm} -> 200")
                return self.send(200, json.dumps(OAUTH.authorization_server(self.public_origin())).encode(),
                                 headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})
            if p_norm == "/oauth/authorize":
                st, body, hdrs = OAUTH.authorize_get(q, self.public_origin(), auth_mode=AUTH)
                dlog(f"GET {p_norm} -> {st}")
                return self.send(st, body, "text/html; charset=utf-8", headers=hdrs)
            if path == "/play/ok":
                return self.play_gate(q, (q.get("for") or [""])[0]) and self.json(200, {})
            m = re.fullmatch(r"/play/(live|movie|episode)/([\w-]+)", path)
            if m:
                return self.play(m[1], m[2], q)
            m = re.fullmatch(r"/play/catchup/([\w-]+)", path)
            if m:
                return self.play_gate(q, "catchup/" + m[1]) and self.feature("catchup") and self.catchup(m[1], q)
            m = re.fullmatch(r"/play/dvr/([a-f0-9]{32})", path)
            if m:
                return self.play_dvr(m[1], q)
            m = re.fullmatch(r"/logo/([a-z]+)/([a-z]+)", path)
            if m and m[1] in logos.ESPN_LEAGUES:
                return self.logo(m[1], m[2])
            m = re.fullmatch(r"/poster/(live|movie|series)/([\w-]+)", path)
            if m:
                return self.poster(m[1], m[2])
            m = re.fullmatch(r"/sportsimg/([0-9a-f]{16}\.(?:png|jpg|webp|gif))", path)
            if m and SPORTS_FEED != "off":  # the feed's logos, headshots and posters: public, like it
                return self.img({}, f"{SPORTS_FEED}/img/{m[1]}")
            if path == "/config":
                return self.config(q)
            if path == "/spare":
                # For the sidecar on this machine only (warming the next episode).
                if not self.local():
                    return self.json(403, {"error": "local callers only"})
                k = (q.get("kind") or ["series"])[0]
                return self.json(200, {"spare": spare_connection(kind=k if k in ALL_KINDS else "series")})
            if path == "/lease":
                if not self.local():
                    return self.json(403, {"error": "local callers only"})
                drop_lease((q.get("drop") or [""])[0].strip())
                return self.json(200, {"ok": True})
            m = re.fullmatch(r"/conn/(live|movie|episode|catchup)/([\w-]+)", path)
            if m:  # for the cast server on this machine: is there room beside its casts?
                return self.json(200, takes(m[1], m[2], q)) if self.local() else self.json(403, {"error": "local callers only"})
            if path == "/ticker/data":  # for the sidecar on this machine, which draws the scoreboard
                if not self.local():
                    return self.json(403, {"error": "local callers only"})
                rule = AUTOCAST.ticker_rule((q.get("rule") or [""])[0])
                return self.json(200, ticker_data(rule, time.time())) if rule else self.json(404, {"error": "no such rule"})
            m = re.fullmatch(r"/from/(live|movie|episode|catchup|dvr)/([\w-]+)", path)
            if m:  # a shared link's player has its pass, not a key
                if self.authed(q) or self.pass_ok((q.get("p") or [""])[0], f"{m[1]}/{m[2]}"):
                    self.json(200, {"from": played_from(m[1], m[2], q)})
                return
            m = re.fullmatch(r"/room/([A-Za-z0-9]{10,32})/(events|act|info)", path)
            if m:
                return self.room(m[1], m[2], q)
            m = re.fullmatch(r"/skips/([\w-]+)/([\w-]+)", path)
            if m and self.local():
                if not self.who(q, allow_oauth=True):
                    return self.unauthorized()
                return self.feature("skips") and self.skips(m[1], m[2])
            if not self.authed(q):
                return self.unauthorized()
            if path == "/sports/teams":
                return self.sports_teams(q)
            if path == "/autocast":
                return self.autocast_get(q)
            if path == "/dvr":
                return self.dvr_get(q)
            if path == "/prefs":
                return self.prefs(q)
            if path == "/pass":
                return self.timed_pass(q)
            if path == "/admin/users":
                return self.admin_users(q)
            if path == "/admin/flags":
                return self.admin_flags(q)
            if path == "/admin/debug":
                return self.admin_debug(q)
            if path == "/admin/area":
                return self.admin_area(q)
            if path == "/admin/sessions":
                return self.admin_sessions(q)
            if path == "/admin/usage":
                return self.admin_usage(q)
            if path == "/admin/log":
                return self.admin_log(q)
            if path == "/admin/sources":
                if self.admin(q):
                    self.json(200, admin_sources({"do": "list"}))
                return
            m = re.fullmatch(r"/catalog/(live|movie|series)", path)
            if m or path == "/now":
                return self.snapshot(m[1] if m else "now", q)
            if path == "/sports":
                return self.snapshot("sports", q)
            m = re.fullmatch(r"/sports/([a-z0-9]+)", path)
            if m:
                return self.snapshot("sports:" + m[1], q)
            if path == "/listings":
                return self.snapshot("listings", q)
            if path == "/past":
                return self.feature("catchup") and self.snapshot("past", q)
            m = re.fullmatch(r"/art/(live|movie|series)", path)
            if m:
                return self.snapshot("art:" + m[1], q)
            if path == "/odds":
                return self.odds((q.get("g") or [""])[0])
            if path == "/sheet":
                return self.sheet((q.get("g") or [""])[0])
            if path == "/kalshi":
                return self.feature("kalshi") and self.kalshi((q.get("g") or [""])[0])
            if path == "/img":
                u = (q.get("u") or [""])[0]
                w = ACCESS.who(self.headers.get("X-Key") or (q.get("key") or [""])[0], self.caller())
                if AUTH == "key" and not (w and w["role"] == "admin") and not picture_ok(u):
                    return self.json(403, {"error": "not a picture of this server's"})
                return self.img(q)
            if path == "/plex/img":
                m = re.fullmatch(r"([0-9a-f]{8}):(/library/metadata/\d+/(?:thumb|art)/\d+)", (q.get("p") or [""])[0])
                if not m or m[1] not in PLEX:
                    return self.json(400, {"error": "bad path"})
                return self.img(q, plex_url(m[1], "/photo/:/transcode", width=240, height=240, minSize=1, url=m[2]))
            if path == "/media/img":
                m = re.fullmatch(r"((?:jf|em)\d):([0-9A-Za-z-]+)", (q.get("p") or [""])[0])
                if not m or m[1] not in MEDIA:
                    return self.json(400, {"error": "bad path"})
                return self.img(q, media_image(m[1], m[2], 240))
            m = re.fullmatch(r"/series/([\w-]+)", path)
            if m:
                # v=N: one of the show's copies (Pick a version); the best one by default.
                sids = show_ids(m[1])
                sid = sids[min(max(int((q.get("v") or ["0"])[0] or 0), 0), len(sids) - 1)]
                if not known_show(sid):
                    return self.json(404, {"error": "unknown show"})
                return self.json(200, STATE.series_info(sid))
            m = re.fullmatch(r"/skips/([\w-]+)/([\w-]+)", path)
            if m:
                return self.feature("skips") and self.skips(m[1], m[2])
            m = re.fullmatch(r"/variants/(live|movie|series)/([\w-]+)", path)
            if m:
                vs = STATE.variants.get(m[1], {}).get(m[2]) or []
                # Which playlist, when there's more than one (Plex and the others say in their label).
                return self.json(200, [{**{k: v.get(k) for k in ("quality", "lang", "label")},
                                        **({"from": source(v.get("s", 0)).name} if len(SOURCES) > 1 and not (v.get("plex") or v.get("ms")) else {})}
                                       for v in vs])
            if path == "/aliases":
                return self.aliases(q)
            if path == "/list":
                return self.feature("list") and self.want_list(q)
            return self.json(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log(f"{self.path.split('?')[0]} failed: {type(e).__name__}: {e}")
            dlog(f"{self.path.split('?')[0]} traceback: {traceback.format_exc()}")
            self.json(502, {"error": f"{type(e).__name__}: {e}"})

    def health(self):
        self.json(200, {"ok": bool(SOURCES or PLEX_TOKEN or MEDIA), "status": STATE.status, "auth": AUTH, "started": STARTED,
                        "versions": {k: v[0] for k, v in STATE.snapshots.items()}, "langs": sorted(LANGS)})

    def config(self, q):
        """Who's asking and what's switched on. Never contains a key; a wrong key is a guest."""
        w = self.who(q, allow_oauth=self.local())
        out = {"role": w["role"] if w else "guest", "user": w["name"] if w else None,
               "auth": AUTH, "flags": {f: ACCESS.on_for(f, w and w["id"]) for f in ACCESS.flags()}, "discord": bool(DISCORD_WEBHOOK),
               "premium": BOARD.has_premium(),  # live scores, odds, Kalshi for everyone here
               "sources": [src.name for src in SOURCES]}  # channel ids "s<n>_..." are from sources[n]
        if w and w["hash"]:
            out["pass"] = ACCESS.play_pass(w)
        if w:
            out["prefs"] = PREFS.get(w["id"])
            if HOMEVIDEO.url:
                out["home"] = HOMEVIDEO.url  # not for someone with only a link: their browser would ask to look at their own network
        if w and w["role"] == "user":
            out["expires"] = ACCESS.expires_of(w)
        if BOARD.free():
            out["free"] = BOARD.index["free"]  # Premium is free until then: we're testing
        if w and w["role"] == "admin":
            out["admin"] = ACCESS.flag_detail()
            out["offer"] = PREMIUM.shown()
            out["area"] = {"langs": sorted(LANGS), "market": SPORTS_MARKET}
            out["lan"] = lan_address()
            here = self.public_origin()
            if here.startswith("https://") and not self.home_name(here):
                HOMEVIDEO.page(here)
            out["version"], out["update"] = UPDATES.version, UPDATES.latest  # a newer release, or null
            if os.environ.get("SLAYARR_ONE"):
                out["one"] = os.environ["SLAYARR_ONE"]  # the one image (no .env, no Compose), and its port inside
        if ACCESS.unowned():
            out["claim"] = "home" if self.home() else "code"  # nobody's yet: setup starts by owning it
        if not w and ACCESS.expired(self._bearer() or self.headers.get("X-Key") or (q.get("key") or [""])[0]):
            out["expired"] = True
        if self.local():  # this machine only (the sidecar, the cast server): nobody else learns its state
            state = ACCESS.debug_state()
            out["debug"], out["debug_until"] = state["on"], state["until"]
            out["pages"] = HOMEVIDEO.pages  # whose pages may play from the address at home
        self.json(200, out)

    def home_name(self, origin):
        """Is this origin the server's address at home, not a public one?"""
        return origin == HOMEVIDEO.url or origin.partition("://")[2].split(":")[0].endswith(".lancert.dev")

    def admin_homevideo(self, body):
        """Settings › Your server › Home traffic routing: {do: "status" | "why" | "start", ip | "off"}. Answers how it stands."""
        try:
            m = json.loads(body or b"{}")
            op = m.get("do")
        except (ValueError, AttributeError):
            return self.json(400, {"error": "not JSON"})
        got = HOMEVIDEO.start(str(m.get("ip") or "")) if op == "start" else HOMEVIDEO.off() if op == "off" else HOMEVIDEO.public()
        if op == "why":  # the device couldn't reach it
            got["hidden"] = HOMEVIDEO.hidden()
        if not got["ip"]:  # its best guess: where the owner has it open, or this machine's own
            got["ip"] = homevideo.house_address((self.headers.get("Host") or "").split(":")[0]) or homevideo.house_address(lan_address())
        self.json(200, got)

    def prefs(self, q):
        """Settings that follow your key. ?leagues=nfl,nba saves your sports tab's leagues
        (leagues= with nothing: none). Answers with all of yours."""
        uid = self.who(q)["id"]
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)  # leagues= counts
        if "leagues" in q:
            picks = q["leagues"][0].split(",")
            PREFS.set_leagues(uid, picks, BOARD.leagues() or picks)  # before the feed's first answer: as given
        if "teams" in q:
            PREFS.set_teams(uid, q["teams"][0].split(","))  # teams= alone clears them
        self.json(200, PREFS.get(uid))

    def sports_teams(self, q):
        """Team leagues' teams for the favorite-teams picker (?lg= limits to one league)."""
        lg = (q.get("lg") or [""])[0].strip().lower()
        return self.json(200, {"teams": board_teams(lg)})

    def _autocast_caller(self, q):
        """The key for /autocast (not a guest or timed key); answers 401/403 and returns None
        when it can't be used."""
        w = self.who(q)
        if not w:
            self.unauthorized()
            return None
        if ACCESS.expires_of(w):
            self.json(403, {"error": "auto-cast needs a permanent key (not a guest or timed invite)"})
            return None
        return w

    def autocast_get(self, q):
        w = self._autocast_caller(q)
        if not w or not self.feature("autocast"):
            return
        self.json(200, AUTOCAST.describe(w))

    def autocast_post(self, q, body):
        w = self._autocast_caller(q)
        if not w or not self.feature("autocast"):
            return
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            return self.json(400, {"error": "bad request"})
        try:
            out = AUTOCAST.command(w, msg, self.public_origin())
        except ValueError as e:
            return self.json(400, {"error": str(e)})
        except PermissionError as e:
            return self.json(403, {"error": str(e)})
        except KeyError:
            return self.json(404, {"error": "no such rule"})
        self.json(200, out)

    def _dvr_caller(self, q, write=False):
        """The key for /dvr; guests get 401 and timed keys are refused when changing anything."""
        w = self.who(q)
        if not w:
            self.unauthorized()
            return None
        if write and ACCESS.expires_of(w):
            self.json(403, {"error": "DVR needs a permanent key (not a guest or timed invite)"})
            return None
        return w

    def dvr_get(self, q):
        w = self._dvr_caller(q)
        if not w or not self.feature("dvr", w["id"]):
            return
        self.json(200, DVR.describe(w))

    def dvr_post(self, q, body):
        w = self._dvr_caller(q, write=True)
        if not w or not self.feature("dvr", w["id"]):
            return
        try:
            msg = json.loads(body or b"{}")
        except ValueError:
            return self.json(400, {"error": "bad request"})
        try:
            out = DVR.command(w, msg)
        except ValueError as e:
            return self.json(400, {"error": str(e)})
        except PermissionError as e:
            return self.json(403, {"error": str(e)})
        except KeyError:
            return self.json(404, {"error": "no such recording"})
        except OSError as e:
            return self.json(500, {"error": str(e)})
        self.json(200 if out.get("ok", True) else 502, out)

    def timed_pass(self, q):
        """A share link's play pass: for one title (?kind=movie&id=ID), running out or not (&for=12h)."""
        w = self.who(q)
        if not w["hash"]:
            return self.json(400, {"error": "links don't need a pass on this server"})
        kind, ident, ttl = ((q.get(k) or [""])[0] for k in ("kind", "id", "for"))
        only = f"{kind}/{ident}" if kind or ident else None
        if only and not re.fullmatch(r"(live|movie|episode|catchup|dvr)/[A-Za-z0-9_-]{1,64}", only):
            return self.json(400, {"error": "bad title"})
        try:
            expires = int(time.time()) + access.parse_ttl(ttl) if ttl or not only else None
        except ValueError as e:
            return self.json(400, {"error": str(e)})
        key_ends = ACCESS.expires_of(w)
        if key_ends:
            expires = min(expires or key_ends, key_ends)  # never outlives the key that made it
        self.json(200, {"pass": ACCESS.play_pass(w, expires, only), "expires": expires})

    def skips(self, row, ep):
        """An episode's intro, recap and credits ({intro: [a, b] or null, ..., src}, seconds;
        a credits end of null is the end of the episode), and pending: true while the sidecar
        still has to listen to it (for all of them, or for the intro the database didn't have)."""
        got, jobs = SKIPS.get(ep), None
        if not got or skips.partial(got):
            jobs = skip_jobs(row, ep)
            if jobs is None and not got:
                return self.json(404, {"error": "unknown episode"})
            if jobs:
                got = SKIPS.look(jobs[0])
                for j in jobs:
                    SKIPS.want(j)
        pending = bool(jobs and jobs[0].get("others")) and (not got or skips.partial(got)) and ACCESS.on("skips_listen")
        got = got or {}
        self.json(200, {"pending": pending, **{k: got.get(k) for k in ("intro", "recap", "credits", "src")}})

    def admin_users(self, q):
        if not self.admin(q):
            return
        arg = lambda k: (q.get(k) or [""])[0].strip().lower()  # noqa: E731
        try:
            if arg("guest"):
                name, key = ACCESS.guest(access.parse_ttl(arg("guest")))
                return self.json(200, {"name": name, "key": key, "expires": ACCESS.expires(name)})
            if arg("add"):
                key = ACCESS.add(arg("add"), access.parse_ttl(arg("for")) if arg("for") else None)
                return self.json(200, {"name": arg("add"), "key": key, "expires": ACCESS.expires(arg("add"))})
            if arg("reset"):
                return self.json(200, {"name": arg("reset"), "key": ACCESS.reset(arg("reset"))})
            if arg("revoke"):
                ACCESS.revoke(arg("revoke"))
        except ValueError as e:
            return self.json(400, {"error": str(e)})
        except KeyError as e:
            return self.json(404, {"error": f"no user {e.args[0]}"})
        self.json(200, {"users": ACCESS.listing(), "shared": bool(APP_KEY)})

    def admin_flags(self, q):
        if not self.admin(q):
            return
        name = (q.get("set") or [""])[0]
        if name:
            try:
                ACCESS.set_flag(name, (q.get("on") or ["1"])[0] not in access.OFF)
            except KeyError:
                return self.json(404, {"error": f"no feature {name}", "features": sorted(access.FLAGS)})
            except PermissionError as e:
                return self.json(409, {"error": str(e)})
            log(f"admin: feature {name} {'on' if ACCESS.on(name) else 'off'}")
        self.json(200, ACCESS.flag_detail())

    def admin_debug(self, q):
        """Debug logging on for a while (for=), or on at once with no end, or off; and where it is."""
        if not self.admin(q):
            return
        if "on" in q:
            on = (q["on"][0] or "").strip().lower() not in access.OFF
            try:
                secs = access.parse_ttl((q.get("for") or ["12h"])[0]) if on and q.get("for") else None
            except ValueError as e:
                return self.json(400, {"error": str(e)})
            ACCESS.set_debug(on, secs)
            if on:
                log(f"admin: debug logging on (until {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(ACCESS.debug_until))})")
            else:
                log("admin: debug logging off")
        self.json(200, ACCESS.debug_state())

    def admin_area(self, q):
        """What setup asks. Languages change the catalogs, so they're built again
        (from what's already downloaded); the market is used at the next guide match."""
        if not self.admin(q):
            return
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)  # market= clears it
        changes = {}
        if "market" in q:
            changes["market"] = q["market"][0].strip()[:80]
        if "langs" in q:
            langs = [x for x in re.split(r"[\s,]+", q["langs"][0].lower()) if re.fullmatch(r"[a-z]{2,3}", x)][:8]
            if langs:
                changes["langs"] = langs
        if changes:
            was = set(LANGS)
            ACCESS.set_area(**changes)
            apply_area()
            log(f"admin: area {changes}")
            STATE.on_guide = (None, None, None, {})  # the market: matched again
            if was != set(LANGS):
                def again():
                    for kind in ("live", "movie", "series"):
                        try:
                            STATE.build(kind)
                        except Exception as e:
                            log(f"build of {kind} failed: {e}")
                threading.Thread(target=again, daemon=True).start()
        self.json(200, {"langs": sorted(LANGS), "market": SPORTS_MARKET})

    def admin_sessions(self, q):
        if not self.admin(q):
            return
        stop = (q.get("stop") or [""])[0]
        if stop:
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,8}", stop):
                return self.json(400, {"error": "bad session id"})
            try:
                urllib.request.urlopen(f"{REMUX_URL}/sessions?stop={stop}", timeout=5).close()
            except urllib.error.HTTPError as e:
                return self.json(404 if e.code == 404 else 502, {"error": "no such session" if e.code == 404 else "sidecar error"})
            except OSError:
                return self.json(502, {"error": "sidecar unreachable"})
            log(f"admin: stopped session {stop}")
            return self.json(200, {"ok": True})
        self.json(200, describe_sessions(sidecar_sessions(), provider_conns(), now_ts()))

    def admin_usage(self, q):
        if not self.admin(q):
            return
        rng = (q.get("range") or ["day"])[0]
        if rng not in USAGE_RANGES:
            return self.json(400, {"error": "range: day, week or month"})
        try:
            tz = ZoneInfo((q.get("tz") or [EVENT_TZ])[0])
        except (ValueError, KeyError):  # ZoneInfoNotFoundError is a KeyError
            tz = ZoneInfo(EVENT_TZ)
        span, step = USAGE_RANGES[rng]
        end = (now_ts() // 60 + 1) * 60
        self.json(200, {"range": rng, "step": step, "every": usage.EVERY, "since": USAGE.first(),
                        "now": provider_conns(), "series": USAGE.series(end - span, end, step, tz),
                        "week": USAGE.week(end - 8 * 7 * 86400, end, tz), "weeks": 8})

    def feature(self, name, uid=None):
        """True if a feature is on (for this key); otherwise answers 403 and returns False."""
        if ACCESS.on_for(name, uid):
            return True
        self.json(403, {"error": "feature off", "flag": name})
        return False

    def snapshot(self, name, q):
        snap = STATE.snapshots.get(name)
        if not snap:
            return self.json(503, {"error": f"{name} not built yet", "status": STATE.status})
        version, body = snap
        if (q.get("have") or [""])[0] == version:
            return self.send(204)
        if "gzip" in (self.headers.get("Accept-Encoding") or ""):
            return self.send(200, body, headers={"Content-Encoding": "gzip"})
        self.send(200, gzip.decompress(body))

    def play_gate(self, q, what):
        """True if this caller may have a provider URL; otherwise answers 403 and returns False."""
        w = ACCESS.who(self.headers.get("X-Key") or (q.get("key") or [""])[0], self.caller())
        if w and w["role"] == "admin":  # the admin key also works from anywhere (VLC and such)
            return True
        if not self.local():
            self.json(403, {"error": "play links are only resolved for the sidecar"})
            return False
        if AUTH != "none" and not self.pass_ok((q.get("p") or [""])[0], what):
            return False
        return True

    def pass_ok(self, p, what):
        """True for a good play pass; otherwise answers 403 (saying when it ran out) and returns False."""
        uid, state = ACCESS.pass_state(p, what)
        if uid:
            return True
        self.json(403, {"error": "this link has expired", "expired": True} if state == "expired"
                  else {"error": "this link's key was revoked or changed (or it has no pass)"})
        return False

    def catchup(self, ident, q):
        """302 to a live channel's recording from start= (epoch s) up to now, or min= minutes."""
        vs = [v for v in STATE.variants.get("live", {}).get(ident) or [] if v.get("archive")]
        if not vs:
            return self.json(404, {"error": "no archive for this channel"})
        try:
            start, minutes = int((q.get("start") or [""])[0]), int((q.get("min") or ["0"])[0])
        except ValueError:
            return self.json(400, {"error": "start must be a time (epoch seconds)"})
        got = catchup_window(start, minutes, vs[0]["archive"], time.time())
        if isinstance(got, str):
            return self.json(404, {"error": got})
        src = source(vs[0].get("s", 0))
        lease = (q.get("lease") or [None])[0] or None
        url = timeshift_url(vs[0]["stream_id"], *got, provider_tz(src), src, lease=lease)
        dlog(f"catchup {ident}: playlist s{src.n}#{_login_for(src, 'catchup', lease=lease)}, {got[1]} min, 302")
        self.send(302, headers={"Location": url})

    def play_dvr(self, rec_id, q):
        """Whether this pass may play a recording (for the sidecar and its links): its title,
        channel, length and status, never a path."""
        if not self.play_gate(q, "dvr/" + rec_id):
            return
        w = ACCESS.who(self.headers.get("X-Key") or (q.get("key") or [""])[0], self.caller())
        uid = "admin" if w and w["role"] == "admin" else ACCESS.pass_state((q.get("p") or [""])[0], "dvr/" + rec_id)[0]
        if not self.feature("dvr", uid):
            return
        rec = DVR.find(rec_id)
        if not rec:
            return self.json(404, {"error": "no such recording"})
        if AUTH != "none" and uid not in (rec.get("uid"), "admin"):
            return self.json(403, {"error": "not your recording"})
        self.json(200, DVR.about(rec))

    def play(self, kind, ident, q):
        """One line per play the sidecar asks for (refused ones included), never the link itself."""
        where = f"{kind} {ident}" + (f" (lease {q['lease'][0]})" if q.get("lease") else "")
        if not self.play_gate(q, f"{kind}/{ident}"):
            return log(f"play {where}: refused")
        lease = (q.get("lease") or [None])[0] or None
        px = plex.parse_id(ident)
        if px and px[0] not in PLEX:
            log(f"play {where}: refused, 404 unknown Plex server")
            return self.json(404, {"error": "unknown Plex server"})
        if kind == "episode" and px:
            part = plex_part(px)
            if not part:
                log(f"play {where}: refused, 404 unknown episode")
                return self.json(404, {"error": "unknown episode"})
            log(f"play {where}: Plex, 302")
            return self.send(302, headers={"Location": plex_url(px[0], part)})
        ext = re.sub(r"[^a-z0-9]", "", (q.get("ext") or ["mp4"])[0].lower()) or "mp4"
        ms = mediaserver.parse_id(ident)
        if kind == "episode" and ms:
            if ms[0] not in MEDIA:
                log(f"play {where}: refused, 404 unknown server")
                return self.json(404, {"error": "unknown server"})
            log(f"play {where}: Jellyfin or Emby, 302")
            return self.send(302, headers={"Location": media_url(ident, ext)})
        if kind == "episode":
            if not split_source(ident)[1].isdigit():
                log(f"play {where}: refused, 400 bad episode id")
                return self.json(400, {"error": "bad episode id"})
            src, _ = split_source(ident)
            dlog(f"play {where}: playlist s{src.n}#{_login_for(src, 'episode', lease=lease)}, 302")
            return self.send(302, headers={"Location": stream_url("episode", ident, ext, lease=lease)})
        v = chosen(kind, ident, q, lease=lease)
        if not v:
            log(f"play {where}: refused, 404 unknown (catalog changed?)")
            return self.json(404, {"error": "unknown id (catalog changed?)"})
        pinned = bool(lease) and next((_lease_source(lease) == vv.get("s", 0) for vv in STATE.variants.get(kind, {}).get(ident) or []), False)
        if v.get("plex"):
            px = plex.parse_id(v.get("px") or ident)
            if not px or px[0] not in PLEX:
                log(f"play {where}: refused, 404 unknown Plex server")
                return self.json(404, {"error": "unknown Plex server"})
            url, who = plex_url(px[0], v["plex"]), "Plex"
        elif v.get("ms"):
            if mediaserver.parse_id(v["ms"])[0] not in MEDIA:
                log(f"play {where}: refused, 404 unknown server")
                return self.json(404, {"error": "unknown server"})
            url, who = media_url(v["ms"], v.get("ext") or "mp4"), "Jellyfin or Emby"
        else:
            src = source(v.get("s", 0))
            who = f"playlist s{src.n}#{_login_for(src, KIND_MAP.get(kind, kind), lease=lease)}"
            if kind == "live":
                url = stream_url("live", v["stream_id"], LIVE_EXT, src, lease=lease)
            else:
                url = stream_url("movie", v["stream_id"], v.get("ext") or "mp4", src, lease=lease)
        dlog(f"play {where}: {who}, {'pinned' if pinned else 'new lease' if lease else 'no lease'}"
             f"{', full fallback' if not (v.get('plex') or v.get('ms')) and full(v.get('s', 0), kind=KIND_MAP.get(kind, kind), exclude_lease=lease) else ''}, 302")
        self.send(302, headers={"Location": url})

    def odds(self, gid):
        """One game's pregame and live lines and moneylines, fetched when you tap the odds."""
        if not re.fullmatch(r"[a-z0-9]+:\d+", gid):
            return self.json(400, {"error": "bad game"})
        hit = ODDS.get(gid)
        if not hit or time.time() - hit[0] > 20:
            try:
                hit = (time.time(), BOARD.odds(gid))
            except urllib.error.HTTPError as e:
                if e.code == 402:
                    return self.json(402, {"error": "live odds are Premium: Settings › slayarr Premium"})
                log(f"odds {gid}: {type(e).__name__}: {e}")
                return self.json(502, {"error": "no odds right now"})
            except Exception as e:
                log(f"odds {gid}: {type(e).__name__}: {e}")
                return self.json(502, {"error": "no odds right now"})
            if hit[1] is None:
                return self.json(400, {"error": "no odds for this league"})
            ODDS[gid] = hit
            for k in [k for k, v in ODDS.items() if time.time() - v[0] > 600]:
                del ODDS[k]
        return self.json(200, hit[1])

    def sheet(self, gid):
        """A game's sheet, fetched when you open the game (the feed keeps it fresh: this copy is
        so everyone here opening the same game is one request). The feed's thin first answer (the
        game's page still on the way) is passed through and never kept: the page asks again shortly."""
        if not re.fullmatch(r"[a-z0-9]+:\d+", gid):
            return self.json(400, {"error": "bad game"})
        if not BOARD.has_premium():  # before the cache: a sheet cached under a pass that ran out is not served
            return self.json(402, {"error": "game sheets are Premium: Settings › slayarr Premium"})
        hit = SHEETS.get(gid)
        if not hit or time.time() - hit[0] > 60:
            try:
                hit = (time.time(), BOARD.sheet(gid))
            except urllib.error.HTTPError as e:
                if e.code == 402:
                    return self.json(402, {"error": "game sheets are Premium: Settings › slayarr Premium"})
                log(f"sheet {gid}: {type(e).__name__}: {e}")
                return self.json(502, {"error": "nothing on this game right now"})
            except Exception as e:
                log(f"sheet {gid}: {type(e).__name__}: {e}")
                return self.json(502, {"error": "nothing on this game right now"})
            if hit[1] is None:
                return self.json(404, {"error": "nothing on this game"})
            if isinstance(hit[1], dict) and hit[1].get("pending"):
                # A thin sheet (the feed is still fetching the game's page): passed through and never
                # kept, so the page's quiet re-fetch reaches the feed and comes back whole.
                return self.send(200, json.dumps(hit[1]).encode(), headers={"Cache-Control": "no-store"})
            SHEETS[gid] = hit
            for k in [k for k, v in SHEETS.items() if time.time() - v[0] > 600]:
                del SHEETS[k]
        return self.json(200, hit[1])

    def kalshi(self, gid):
        """Kalshi's win chances for a game, from the feed (which keeps the caches and the rate limit)."""
        if not re.fullmatch(r"[a-z0-9]+:\d+", gid):
            return self.json(400, {"error": "bad game"})
        try:
            out = BOARD.kalshi(gid)
        except urllib.error.HTTPError as e:
            if e.code == 402:
                return self.json(402, {"error": "Kalshi chances are Premium: Settings › slayarr Premium"})
            log(f"kalshi {gid}: {type(e).__name__}: {e}")
            return self.json(502, {"error": "Kalshi didn't answer"})
        except Exception as e:
            log(f"kalshi {gid}: {type(e).__name__}: {e}")
            return self.json(502, {"error": "Kalshi didn't answer"})
        self.json(200, out)

    def img(self, q, url=None):
        url = url or (q.get("u") or [""])[0]
        if not re.match(r"^https?://", url):
            return self.json(400, {"error": "bad url"})
        try:
            body, ctype = picture(url)
        except TypeError as e:
            return self.json(415, {"error": str(e)})
        except Exception as e:
            log(f"image failed: {type(e).__name__} {getattr(e, 'code', '')}")
            return self.json(502, {"error": f"{type(e).__name__}"})
        # A picture and nothing more: an SVG opened by itself would run its script as this site's page.
        self.send(200, body, ctype, headers={"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff",
                                             "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"})

    def poster(self, kind, rid):
        """A row's image (as in /art), bigger: TMDB at w500, Plex resized to 512."""
        u = next((r.get("img") for r in STATE.rows.get(kind) or [] if r["id"] == rid), None)
        if not u:
            return self.json(404, {"error": "no image"})
        if u.startswith("t:"):
            return self.img({}, "https://image.tmdb.org/t/p/w500" + u[2:])
        if u.startswith("p:"):
            m = re.fullmatch(r"([0-9a-f]{8}):(/library/metadata/\d+/(?:thumb|art)/\d+)", u[2:])
            if not m or m[1] not in PLEX:
                return self.json(404, {"error": "no image"})
            return self.img({}, plex_url(m[1], "/photo/:/transcode", width=512, height=512, minSize=1, url=m[2]))
        if u.startswith("m:"):
            m = re.fullmatch(r"((?:jf|em)\d):([0-9A-Za-z-]+)", u[2:])
            if not m or m[1] not in MEDIA:
                return self.json(404, {"error": "no image"})
            return self.img({}, media_image(m[1], m[2], 512))
        return self.img({}, u)

    def logo(self, league, abbr):
        name = os.path.join(LOGO_DIR, f"{league}-{abbr}.png")
        try:
            with open(name, "rb") as f:
                body = f.read()
        except OSError:
            try:
                url = logo_url(league, abbr)
            except (OSError, ValueError) as e:  # ESPN's team list couldn't be had
                return self.json(502, {"error": f"no logo right now ({type(e).__name__})"})
            if not url:
                return self.json(404, {"error": "unknown team"})
            try:
                req = urllib.request.Request(url, headers={"User-Agent": XTREAM_UA})
                with urllib.request.urlopen(req, timeout=10) as r:
                    body = r.read(512 * 1024)
                with open(name + ".tmp", "wb") as f:
                    f.write(body)
                os.replace(name + ".tmp", name)
            except OSError as e:  # the page shows the team's name without it
                return self.json(502, {"error": f"no logo right now ({type(e).__name__})"})
        self.send(200, body, "image/png", headers={"Cache-Control": "public, max-age=2592000"})

    def same_site(self, url):
        """url if it's on the site this request came in on (links and posters in a room), else ''."""
        host = self.headers.get("Host") or ""
        return url if host and re.match(rf"https?://{re.escape(host)}/", url or "") else ""

    def room(self, rid, what, q):
        """Watch together. The room's id and a play pass (both in its link) are the way in."""
        arg = lambda k: (q.get(k) or [""])[0].strip()  # noqa: E731
        if not ACCESS.on("together"):
            return self.json(403, {"error": "watch together is switched off"})
        if AUTH != "none" and not self.pass_ok(arg("p"), access.ANY):
            return
        if what == "info":
            s = ROOMS.snapshot(rid)
            return self.json(200, s) if s else self.json(404, {"error": "no such room"})
        uid = arg("u")
        if not re.fullmatch(r"[A-Za-z0-9]{6,32}", uid):
            return self.json(400, {"error": "bad viewer id"})
        if what == "events":
            return self.room_events(rid, uid, arg)
        op = arg("op")
        if op == "discord":
            room = ROOMS.get(rid)
            if not (room and uid in room.members):
                return self.json(404, {"error": "no such room"})
            if not DISCORD_WEBHOOK:
                return self.json(400, {"error": "set DISCORD_WEBHOOK in .env first"})
            if not room.link:
                return self.json(400, {"error": "this room has no link to post"})
            room.discord_by = room.members[uid].name
            return self.json(200, {"ok": discord_post(room)})
        try:
            t = float(arg("t")) if arg("t") else None
        except ValueError:
            t = None
        if t is not None and not math.isfinite(t):
            t = None
        if not ROOMS.act(rid, uid, op, t, arg("e")):
            return self.json(404, {"error": "no such room, or not in it"})
        self.json(200, {"ok": True})

    def room_events(self, rid, uid, arg):
        create = None
        if arg("pos"):  # the player can make the room (new, or gone after a restart)
            try:
                pos = float(arg("pos"))
            except ValueError:
                pos = 0.0
            create = {"title": arg("title")[:200], "art": self.same_site(arg("art")), "link": self.same_site(arg("link")),
                      "playing": arg("playing") == "1", "pos": pos if math.isfinite(pos) else 0.0}
        got = ROOMS.join(rid, uid, arg("n"), create=create, buffering=arg("buffering") == "1")
        if not got:
            return self.json(404, {"error": "no such room"})
        room, me = got
        discord_later(room)
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b"retry: 3000\n\n")
            quiet = 0
            while room.members.get(uid) is me and ROOMS.get(rid) is room and not STOPPING.is_set():
                try:
                    msg = me.queue.get(timeout=1)
                except queue.Empty:
                    # Closed on their side (tab gone): notice now, not at the next write.
                    if select.select([self.connection], [], [], 0)[0] and not self.connection.recv(1, socket.MSG_PEEK):
                        break
                    quiet += 1
                    if quiet < 5:
                        continue
                    # Every 5 s: the state again (keeps the stream open, corrects drift).
                    ROOMS.tick()
                    msg = ROOMS.snapshot(rid)
                    if not msg:
                        break
                quiet = 0
                self.wfile.write(b"data: " + json.dumps(msg).encode() + b"\n\n")
                self.wfile.flush()
        except OSError:
            pass  # they left
        finally:
            ROOMS.leave(rid, uid, me)
            discord_later(room)

    def want_list(self, q):
        """Your watch list. ?add=<text> (a name, a note or a link; fmt=text answers with a sentence,
        for Siri and the share sheet), ?done=<id>&on=0|1, ?pick=<id>&k=movie|series|none&id=<row>
        (no k: guess again), ?remove=<id>. Always answers with the whole list."""
        uid = self.who(q)["id"]
        arg = lambda k: (q.get(k) or [""])[0].strip()  # noqa: E731
        out = {}
        try:
            if arg("add") or arg("url"):
                text, url = arg("add"), arg("url")
                m = re.search(r"https?://\S+", text)
                if m and not url:
                    url, text = m[0], (text[:m.start()] + text[m.end():]).strip()
                note = clip_title(url) if url else None
                found = wantlist.match(text, note, STATE.rows)
                item = LISTS.add(uid, text, url, note, found if isinstance(found, dict) else None)
                out = {"item": item, "say": wantlist.reply(item, found)}
                if arg("fmt") == "text":
                    return self.send(200, out["say"].encode(), "text/plain; charset=utf-8")
            elif arg("done"):
                LISTS.update(uid, arg("done"), done=arg("on") not in access.OFF)
            elif arg("pick"):
                k = arg("k")
                if k == "none":
                    pick = {"k": "none"}
                elif k:
                    r = next((r for r in STATE.rows.get(k) or () if k in wantlist.KINDS and r["id"] == arg("id")), None)
                    if not r:
                        return self.json(404, {"error": "not in the catalog"})
                    pick = {"k": k, "id": r["id"], "t": f"{r['t']} ({r['y']})" if r.get("y") else r["t"]}
                else:
                    pick = None
                LISTS.update(uid, arg("pick"), pick=pick)
            elif arg("remove"):
                LISTS.remove(uid, arg("remove"))
        except ValueError as e:
            return self.json(400, {"error": str(e)})
        except KeyError:
            return self.json(404, {"error": "not on your list"})
        self.json(200, {**out, "items": LISTS.get(uid)})

    def aliases(self, q):
        add, remove = (q.get("add") or [""])[0].strip(), (q.get("remove") or [""])[0].strip()
        if (add or remove) and ADMIN_KEY and not self.admin(q):
            return  # one list for everyone: only the admin changes it
        if add:
            to = [t.strip() for t in (q.get("to") or [""])[0].split(",") if t.strip()]
            STATE.user_aliases[add.lower()] = to
        if remove:
            STATE.user_aliases.pop(remove.lower(), None)
        if add or remove:
            STATE.save_aliases()
            STATE.build("live")
        self.json(200, STATE.user_aliases)


# ---------------------------------------------------------------- watch together on Discord

def discord_text(s):
    return re.sub(r"([\\*_~`|>\[\]()@#])", r"\\\1", s)


def discord_embed(room):
    """The post: the title, who's watching now (or who watched, once everyone has left)."""
    names = lambda ns: ", ".join(f"**{discord_text(n)}**" for n in ns)  # noqa: E731
    now = [m.name for m in list(room.members.values())]
    e = {"title": room.title or "Watch party", "color": 0x7CF5C6}
    if now:
        e["url"] = room.link
        e["description"] = f"🍿 {names([room.discord_by or room.seen[0]])} started a watch party · [join in]({room.link})\nWatching: {names(now)}"
    else:
        e["description"] = f"Watched together: {names(room.seen)}"
    if room.art:
        e["thumbnail"] = {"url": room.art}
    return {"embeds": [e], "allowed_mentions": {"parse": []}}


def discord_send(method, url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method=method, headers={
        "Content-Type": "application/json", "User-Agent": "slayarr (self-hosted TV, watch together)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r) if r.status == 200 else {}


def discord_post(room):
    """Post the party to the webhook's channel (once per room); later changes edit it."""
    if room.discord:
        return True
    try:
        room.discord = discord_send("POST", DISCORD_WEBHOOK + "?wait=true", discord_embed(room)).get("id") or ""
        return True
    except (OSError, ValueError) as e:
        log(f"discord: {e}")
        return False


def discord_later(room):
    """Who's watching changed: edit the post a few seconds later (one edit for a burst of changes)."""
    if not room.discord or room.discord_timer:
        return

    def edit():
        room.discord_timer = None
        try:
            discord_send("PATCH", f"{DISCORD_WEBHOOK}/messages/{room.discord}", discord_embed(room))
        except (OSError, ValueError) as e:
            log(f"discord: {e}")
    room.discord_timer = threading.Timer(3, edit)
    room.discord_timer.daemon = True
    room.discord_timer.start()


# Stopping (docker stop, Ctrl-C). The same in cast/server.py:
#   - SIGTERM/SIGINT before the server is up, or a second one: exit at once (os._exit(0)). Nothing is
#     lost: a catalog half built is built again, and files are written whole, then moved into place.
#   - Serving: the handler only sets STOPPING and calls server.shutdown() on its own thread (from the
#     thread running serve_forever it would wait for itself). serve_forever returns, server_close()
#     stops new connections, and requests being answered (Handler.busy: counted from a parsed request
#     line to its answer, so an idle keep-alive connection isn't one) get up to DRAIN seconds. Then
#     exit 0, never waiting on the scheduler, idle connections or the network: all daemon threads.
#     Docker kills at 10 s.
DRAIN = 5
STOPPING = threading.Event()
SERVING = None
BUSY_LOCK = threading.Lock()


def stop(signum=None, frame=None):
    if SERVING is None or STOPPING.is_set():
        os._exit(0)
    STOPPING.set()
    threading.Thread(target=SERVING.shutdown, daemon=True).start()


def serve(server):
    """serve_forever until stop(), then a short drain. Returns how many requests were still unfinished."""
    global SERVING
    SERVING = server
    server.serve_forever()
    server.server_close()
    until = time.monotonic() + DRAIN
    while Handler.busy and time.monotonic() < until:
        time.sleep(0.02)
    return Handler.busy


def warm_only():
    """python3 server.py --warm-only (WARM_ONLY above): each kind's warm copy, made from the lists on
    disk unless it's already good. Exits 0 even when one can't be made: the indexer builds it then."""
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    for kind in ALL_KINDS:
        t0 = time.time()
        try:
            good = STATE.warm_copy(kind, life=120)  # live: still good a couple of minutes from now, when the new one starts
        except Exception:
            good = None
        if good:
            log(f"warm-only: {kind} already warm")
            continue
        try:
            STATE.build(kind)
            got = STATE.warm_copy(kind)
            log(f"warm-only: {kind} " + (f"warmed in {time.time() - t0:.1f}s, {got[0]['rows']} rows" if got else "not warmed (nothing to build, or it couldn't be kept)"))
        except Exception as e:
            log(f"warm-only: {kind} failed: {type(e).__name__}: {e}")


def load_catalogs():
    """Each kind from its warm copy, else built from the raw lists. Says how long each took.

    After an update the warm copies are the last version's: each is served as it is, so the server
    is up in seconds, and built again behind it with the new code (the apps get the new catalog's
    version and fetch it, as after any sync). Lists or settings changed too: built now, as before."""
    t0 = time.time()
    took, warmed, behind = [], set(), []
    for kind in ALL_KINDS:
        t1 = time.time()
        try:
            if STATE.restore(kind):
                warmed.add(kind)
            elif STATE.restore(kind, older_code=True):
                warmed.add(kind)
                behind.append(kind)
        except Exception as e:  # not expected (restore says False), but never instead of the build
            log_once(f"warm copy of {kind}", e)
        if kind not in warmed:
            try:
                STATE.build(kind)
            except Exception as e:
                log(f"initial build of {kind} failed: {e}")
        how = "the last version's" if kind in behind else "warm" if kind in warmed else "built"
        took.append(f"{kind} {how} {time.time() - t1:.1f}s ({STATE.status[kind]['count']} rows)")
    if not warmed & {"movie", "series"}:  # a warm movie or show catalog brought its Plex servers
        PLEX.update((load_raw("plex_all") or {}).get("servers") or {})
    log(f"catalogs ready in {time.time() - t0:.1f}s: {', '.join(took)}")
    if behind:
        threading.Thread(target=build_behind, args=(behind,), daemon=True).start()
    return warmed


def build_behind(kinds):
    """The catalogs served from the last version's warm copies, built with this code, one at a time."""
    for kind in kinds:
        t0 = time.time()
        try:
            STATE.build(kind)
            log(f"built {kind} with this version in {time.time() - t0:.1f}s, {STATE.status[kind]['count']} rows")
        except Exception as e:  # the last version's catalog stays until the next sync builds it
            log(f"build of {kind} with this version failed: {e}")


def main():
    t0 = time.time()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if not (SOURCES or PLEX_TOKEN or MEDIA):
        log("no sources yet: the app asks for them when its owner opens it")
    load_catalogs()
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=usage_loop, daemon=True).start()
    threading.Thread(target=dvr_loop, daemon=True).start()
    threading.Thread(target=HOMEVIDEO.loop, daemon=True).start()
    if os.environ.get("UPDATE_CHECK") != "0":
        threading.Thread(target=UPDATES.loop, args=(log,), daemon=True).start()
    if os.environ.get("HOME_URL", "").strip() and not HOME_URL:
        log("HOME_URL isn't used: it has to be https://NAME or https://NAME:PORT, with nothing after it")
    SKIPS.start()
    if SPORTS_FEED != "off":
        threading.Thread(target=sports_loop, daemon=True).start()
        threading.Thread(target=autocast_loop, daemon=True).start()
    host, _, port = LISTEN.rpartition(":")
    server = ThreadingHTTPServer((host or "0.0.0.0", int(port)), Handler)
    server.daemon_threads = True
    keys = f"shared key {'set' if APP_KEY else 'not set'}, {len(ACCESS.users)} named"
    auth = {"key": f"key ({keys})", "basic": f"basic ({len(BASIC_AUTH)} logins)", "none": "none (trusting a login in front)"}.get(AUTH, AUTH)
    off = [f for f, on in ACCESS.flags().items() if not on]
    log(f"listening on {LISTEN} | provider {', '.join(urllib.parse.urlsplit(src.url).hostname or '?' for src in SOURCES)} | langs {sorted(LANGS)} | auth {auth}"
        f" | admin {'set' if ADMIN_KEY else 'NOT SET (no /users, /admin, /sessions)'}"
        f"{' | features off: ' + ', '.join(off) if off else ''} | web {WEB_DIR} | {time.time() - t0:.1f}s after starting")
    for name, value in (("APP_KEY", APP_KEY), ("ADMIN_KEY", ADMIN_KEY)):
        if value and len(value) < 16:
            log(f"warning: {name} is short; use a long random one (openssl rand -hex 24)")
    if ACCESS.unowned():
        log(f"nobody owns this server yet. Open it in a browser at home to set it up (http://{lan_address() or 'this-machine'}:8080/tv/"
            f" unless you changed the port); from anywhere else it asks for this setup code: {ACCESS.setup_code}")
    left = serve(server)
    log(f"stopped{f' with {left} requests unfinished after {DRAIN}s' if left else ''}")
    os._exit(0)


if __name__ == "__main__":
    warm_only() if WARM_ONLY else main()
