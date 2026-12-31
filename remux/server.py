#!/usr/bin/env python3
"""Remux sidecar for Dispatcharr VOD (and anything else ffmpeg can read).

Takes a Dispatcharr VOD link, copies the video untouched when the browser can
play it, converts the audio to AAC, and streams MPEG-TS for mpegts.js, or
fragmented MP4 for Chromecast, or HLS for Safari/iOS and AirPlay.

Sources must be on this site (fetched locally from UPSTREAM / UPSTREAM_ROUTES) or on
ALLOWED_HOSTS, or the request must pass AUTH (key, login, or none).

Endpoints (GET unless it says POST, optionally prefixed with /remux):
  /health                         ffmpeg version, encoder in use, fx (audio effects allowed)
  /probe?src=URL[&hevc=1][&index=1]  stream info + what /stream would do with it (plan.fx: effects allowed);
                                  index=1 also starts reading the keyframe index for the /hls/start to come;
                                  live /play/live/ probes read from the shared RawChannel and hold it FEED_LINGER s
  /stream?src=URL&sid=ID[&t=SEC][&audio=N][&sub=N][&hevc=1][&fmt=mp4][&fx=..][&eq=..][&dl=1][&frames=1]
                                  MPEG-TS (or fMP4) starting at the keyframe at/before t; dl=1: a
                                  download, as fast as it comes (TS is otherwise paced to playback);
                                  frames=1 (fMP4): the first picture of a fragment every few seconds is
                                  kept as it goes by, for frame.jpg below (a cast's remote)
  /hls/start?src=URL&sid=ID[&t=SEC][&audio=N][&sub=N][&hevc=1][&ts=1][&fill=0][&lead=0][&title=..][&fx=..][&eq=..][&party=ROOM][&v=N]
                                  start an HLS session; returns its playlist path + start time
      fill=0                      a live channel's playlist as ffmpeg writes it, as before gap filling.
                                  Otherwise it's ours (LiveFill): a dropped connection carries on in
                                  it, and while the provider sends nothing the player gets a card
                                  saying so (title= names the channel on it); after FILL_GIVE_UP s
                                  (180) a last card ends the playlist. /gaps off in the app sends it
      fill=1                      a TV the server plays on (cast/ says it): the channel's video waits
                                  here and goes into the list at the clock's pace, so the list always
                                  gains a segment (the reserve; an AirPlay TV quits on a list that
                                  stands still). The answer waits until LIVE_RESERVE s (16) wait in
                                  reserve (capped at LIVE_WAIT s, 20), so the TV starts straight on
                                  the real channel with no startup discontinuity; the card only goes
                                  in once the reserve is empty. Set LIVE_LEAD > 0 to show a loading
                                  card while the reserve fills (lead=0 turns it off per request)
      ts=1                        MPEG-TS segments even for copied video (otherwise fMP4: vod_fmp4),
                                  for a Roku: it plays fMP4 HLS with the sound in the same segments
                                  silently (2026-12-01), and HEVC in MPEG-TS fine. Cast from server
                                  asks for it on a Roku; nothing else does
      party=ROOM                  a watch party's one stream (sid ignored): the first viewer starts it,
                                  the rest get it back; fixed H.264, stereo AAC, no fx, text subtitles
                                  as playlist tracks; 422 when it can't be shared (live, no index)
      fx=boost3|boost6|boost9,level,voice  eq=10 gains in dB (31 Hz..16 kHz, -12..12)
                                  audio effects on the server (stereo AAC); ignored, and
                                  "fx": "" in the reply, when the server_audio switch is off
  /hls/ID/index.m3u8, /hls/ID/... the session's playlist and segments (no key needed:
                                  AirPlay receivers fetch these; the random sid is the secret)
  /hls/ID/index.m3u8?sub=N[&tv=1] a movie's playlist with text subtitle track N turned on in it, for a
                                  TV handed the address (Cast from server): it has no menu of ours, and
                                  shows what the playlist says. tv=1: a TV from another maker than
                                  Apple, which takes HDR behind a main playlist too
  /hls/ID/main.m3u8               a live fMP4 session (4K HEVC channels) as a video playlist and a
                                  sound playlist behind a main one, for Safari on an iPhone or iPad,
                                  which never starts index.m3u8; /hls/start's reply names it ("split")
  /hls/ID/frame.jpg?t=SEC         a small picture of what the session is showing at second SEC of its
                                  own clock (a live one: about where a player is), from a segment it
                                  has already made, or for a /stream with frames=1 from what was kept
                                  of it: for the remote of a cast (cast/). 204 when there's none to
                                  give. It never makes the session do anything
  /hls/stop?sid=ID                end an HLS session early
  /hls/keep?sid=ID (or /keep)     a paused TV's film or recording (Cast from server asks every few
                                  minutes): its session outlives HLS_IDLE, for up to HLS_HOLD_MAX s
                                  (2 h) since its files were last fetched. Its ffmpeg still stops after
                                  VOD_LET_GO, so no provider connection is held. {"ok", "held"}, and
                                  "expired" past the 2 h; held is false for a channel or a playlist
                                  that grows, which aren't kept. 404 when the session's gone (sid: its
                                  own, or for a recording the caller's too; never a label)
      A film let go like that starts again at the next segment it hasn't made, when there's room
      under MAX_SESSIONS: otherwise that segment is a 429 (what's made is still served). Films
      nobody's fetching from are kept to HLS_IDLE_MAX_GB (10; 0: no limit) of disk, oldest out first
  /file?src=URL[&sid=ID][&title=..]  the source's own bytes, untouched (Range passed through, so a
                                  download resumes): for downloads that play as they are (an MP4 in
                                  a browser, anything in the apps). A session like /stream
  /session?sid=ID                 real start time of the current stream (or its error); a live one
                                  the converter ended because the provider sent nothing says
                                  "over": "provider" (Cast from server then leaves it stopped)
  /subs?sid=ID                    WebVTT written so far for the current stream
  /warm?src=URL                   read a source's details and keyframe index in the background
                                  (the next episode, while this one ends): a provider source only
                                  when the indexer says a connection is spare (/spare)
                                  A recording (src=/idx/play/dvr/ID) works in /probe and /hls/start only: its
                                  files are already HLS, so nothing runs. The answer is a movie's, plus
                                  "growing": still being recorded, and "sid": the session's own, made here
                                  (the caller's only says whose it is: what it was playing stops, and
                                  /hls/stop takes either). index.m3u8?start=SEC says where to begin.
                                  One in fMP4 (HEVC) has "split" too, main.m3u8 as for a live channel;
                                  its v.m3u8 and a.m3u8 take start=SEC
  /dvr/start, /dvr/stop, /dvr/delete  (POST, JSON) and /dvr/status: recordings (dvr.py), local callers
                                  only: the indexer schedules them, this records and serves them
      start {rec_id, src, stop_at, new}  200, also when it's already recording (then only stop_at
                                  changes); 429 with no room; new=false joins a channel that's already
                                  open and never opens one (409); 410 for one that's been deleted
      stop {rec_id}               ends it, or finishes on disk what a restart cut off
      status                      {used_bytes, free_bytes (on their drive), recordings: {ID: {status, bytes, duration, growing,
                                  segments, error?}}}; status: recording, done, empty, or interrupted
                                  (a restart cut it off: start goes on with it, stop finishes it)
  /sessions[?stop=ID]             who is streaming what + active lease IDs (local callers only:
                                  the indexer's /admin/sessions and lease reconciliation); stop= ends one by its short id
  /fingerprint?src=URL&part=start|end&len=SEC
                                  Chromaprint of the audio's first or last SEC seconds (local
                                  callers only: the indexer's Skip intro / Skip credits)
  /ticker/<rule>/<token>/index.m3u8, /ticker/<rule>/<token>/seg<N>.ts
                                  Autocast sports scoreboard live TS HLS (H.264 + silent AAC,
                                  CORS *, no login, outside MAX_SESSIONS; token is 24-hex HMAC)
  /ticker/preview.png?rule=<id>   1920x1080 scoreboard snapshot PNG (local or trusted callers)

Stdlib only.
"""

import array
import atexit
import base64
import bisect
import collections
import gzip
import hashlib
import hmac
import http.client
import json
import math
import dvr
import keyframes
import ingest
import ticker
import os
import re
import select
import shutil
import socket
import signal
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit


def env_list(name, default):
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


LISTEN = os.environ.get("LISTEN", "127.0.0.1:9192")
# Links on the site this request came in on are always allowed when a local upstream
# serves that path (below). ALLOWED_HOSTS adds other hostnames, e.g. a second domain.
ALLOWED_HOSTS = {h.lower() for h in env_list("ALLOWED_HOSTS", "")}
# Only needed when the web pages are hosted on a different site than this one.
# The apps' pages: the iPhone app's (apps/ios) are app://local, the Android app's (apps/android)
# https://appassets.androidplatform.net, the host Android keeps for an app's own files. Only web
# views send these; the key is still what lets a caller in.
ALLOWED_ORIGINS = set(env_list("ALLOWED_ORIGINS", "")) | {"app://local", "https://appassets.androidplatform.net"}
UPSTREAM = os.environ.get("UPSTREAM", "").rstrip("/")
# Path-specific upstreams on the same host, e.g. "/idx/=http://127.0.0.1:9193" so the
# indexer's play links are fetched from it locally instead of from Dispatcharr.
UPSTREAM_ROUTES = sorted(
    (tuple(x.strip().split("=", 1)) for x in os.environ.get("UPSTREAM_ROUTES", "").split(",") if "=" in x),
    key=lambda r: -len(r[0]))
# Who may use sources outside ALLOWED_HOSTS (Dispatcharr links are always allowed; the
# indexer's play links need their play pass, which the indexer checks):
#   AUTH=key    requests carrying the owner's key, or key=ACCESS_KEY where there's no indexer (default)
#   AUTH=basic  requests carrying a valid login from BASIC_AUTH="user:pass,user2:pass2"
#   AUTH=none   anyone; only when something in front (Cloudflare Access, a proxy) already
#               requires a login
AUTH = os.environ.get("AUTH", "key").lower()
ACCESS_KEY = os.environ.get("ACCESS_KEY", "")
# The indexer knows the other keys (named user keys, the admin key) and the feature switches.
INDEXER_URL = os.environ.get("INDEXER_URL", "").rstrip("/")
# Server-side audio effects (fx=/eq=): 0 here removes them; otherwise the admin's switch decides.
FEATURE_SERVER_AUDIO = os.environ.get("FEATURE_SERVER_AUDIO", "1").lower() not in ("0", "false", "off", "no")
BASIC_AUTH = {u.strip() for u in os.environ.get("BASIC_AUTH", "").split(",") if ":" in u}
IDLE_EVICT = int(os.environ.get("IDLE_EVICT", "20"))  # a full sidecar evicts sessions nobody has fetched from for this long
CLOSE_WAIT = 5.0  # s a start waits for a session that's being ended to close its connection
AUDIO_BITRATE = os.environ.get("AUDIO_BITRATE", "192k")
AUDIO_CHANNELS = os.environ.get("AUDIO_CHANNELS", "2")
VIDEO_ENCODER = os.environ.get("VIDEO_ENCODER", "auto")  # auto | nvenc | x264
MAX_SESSIONS = int(os.environ.get("MAX_SESSIONS", "4"))
# Send at most this many seconds of media ahead of real time (0 = as fast as possible).
PACE_AHEAD = float(os.environ.get("PACE_AHEAD", "30"))
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
WORK_DIR = os.environ.get("WORK_DIR", "/tmp/remux")

PROTOCOLS = "http,https,tcp,tls,crypto"
PROBE_TTL = 600
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
COPY_AUDIO = {"aac", "mp3"}
# Passed through to Safari in HLS; AC-3 there stalls on the first segment, so it's converted.
# Stereo E-AC-3 is converted too: Safari freezes for up to ~4 s when a video that started
# muted (autoplay) is unmuted, while it brings up the Dolby decoder. Stereo gains nothing from
# Dolby, and AAC unmutes at once. Surround E-AC-3 stays, to keep 5.1 for home theaters.
APPLE_AUDIO = {"aac", "mp3", "eac3"}
HLS_DIR = os.path.join(WORK_DIR, "hls")
HLS_IDLE = 600  # tear down an HLS session after this many seconds without requests
HLS_HOLD_MAX = int(os.environ.get("HLS_HOLD_MAX", "7200"))  # s since the last fetch that /keep holds a paused one for
# What let-go films' segments may take on disk together (0: no limit), oldest out first (reap_once).
HLS_IDLE_MAX_BYTES = int(float(os.environ.get("HLS_IDLE_MAX_GB", "10")) * 1024 ** 3)
LIVE_HOLD = 1.5  # a live channel's answer waits this long for its second segment (hls_start)
# s a live MPEG-TS segment lasts at least. Just under 2: channels with a keyframe every 1.92 s
# (50 fps) or 2 s then get one segment a keyframe; at 2, the 1.92 s ones come out uneven.
LIVE_SEGMENT = "1.9"
# Initial EXT-X-TARGETDURATION for a TV's live playlist (fill=1). RFC 8216 6.2.1 forbids changing
# it mid-session; starting at 2 or 4 meant channels whose GOPs later reached 3 to 6 s mutated it
# minutes into a cast, and left a 3 to 4 s segment holding the list still past 3 unchanged polls
# on a 2 s target (2026-12-10, Vizio AirPlay).
LIVE_TV_TARGET = 6
# Gap filling: a live player never has less than FILL_LOW s of video in hand, the rest being filler
# pieces of FILL_PIECE s (filler_due). AirPlay TVs (a Vizio and a Roku TV, 2026-12-02) quit about 2 s
# after running out, and kept 8 to 22 s in hand in normal play while the provider came in fits.
FILL_LOW = float(os.environ.get("FILL_LOW", "6"))
# A phone or a computer playing for itself gets the card only once the provider has sent nothing for
# this long: it stalls and carries on by itself, and a spinner for a few seconds is less than a card
# saying the provider stopped. A TV gets it the moment it's about to run out, because a TV quits:
# one the server plays on (fill=1, said by cast/), and one a phone handed its channel to (AirPlay,
# Chromecast), told by who asks for the files (LiveFill.reader). A game on an iPhone,
# 2026-12-04: a channel that came 5 to 10 s apart put the card in 5 times in 8 minutes, each time
# with 6 s still in hand and the video back within the second.
FILL_PATIENT = float(os.environ.get("FILL_PATIENT", "15"))
# Who waits: only what says it's one of these. Anything else, a TV or something unknown, doesn't.
FILL_PATIENT_DEVICES = ("iPhone", "iPad", "Android", "Mac", "Windows", "Chromebook", "Linux")
# How far back from the newest video a live player starts, when there's that much (EXT-X-START;
# 0: wherever the player likes, about 3 segments back). A provider sends a channel's last 10 to
# 20 s at once on connecting and then in pieces (one's CNN: 4 to 8 s about every 6 s, sometimes 11
# apart, measured 2026-12-04). A player fed the stream itself plays from the start of that and
# never runs dry; a live HLS player started 6 s from the end, threw the rest of the head start
# away, and ran dry before the next piece: the card (or a freeze) a few seconds into every start.
LIVE_BACK = float(os.environ.get("LIVE_BACK", "12"))
FILL_PIECE = 2.0
# A TV (one the server plays on, or one a phone handed its channel to) doesn't get a channel's video
# as it comes: it waits here, the reserve, and goes into the TV's list at the clock's pace, the TV
# kept LIVE_BACK s in hand. Why: an AirPlay TV asks for the list again 2 s after it changed and 5 s
# after it didn't, and after three asks in a row that found nothing new (about 12 s) it never asks
# again: it plays out what it holds and quits (-12888), however much video has come since (a Hisense
# Roku TV, 2026-12-05, with 30 s in hand and the video back after 16 s). A provider sends in batches
# (one's: 1 to 12 s of video every 5 s, a batch missed now and then: 10 to 15 s with nothing new,
# tests/fixtures/beat.json), so a list fed as it came stood still that long on an ordinary evening,
# and the only thing that kept a TV asking was the card, put in whenever it was down to FILL_LOW s:
# 4 times in the first 10 minutes of a game, then never again once those cards had put it 8 s
# further behind (2026-12-05). The reserve is that distance from the start, without the cards.
# How much video a TV the server plays on waits to have in reserve (on top of LIVE_BACK listed)
# before its list is handed over, and the longest it will wait for it. Measured on a real provider
# (2026-12-06..10): connections open with 11 to 24 s at once, then send 4 to 8 s lumps every 5 to
# 6 s with occasional 10 to 12 s beats (up to 18 s in 16 h). Counting video instead of sleeping a
# fixed 20 s starts most channels in 10 to 16 s with 16 s waiting in reserve (~28 s ahead of the
# TV), enough to ride every beat with zero cards and no synthetic loading-card discontinuity.
LIVE_RESERVE = float(os.environ.get("LIVE_RESERVE", "16"))
LIVE_WAIT = float(os.environ.get("LIVE_WAIT", "20"))
# Optional loading card: when > 0, a TV the server plays on is told to play at once and plays a
# synthetic "Starting · 0:07" card while the reserve fills to LIVE_LEAD s, then joins the channel
# behind an EXT-X-DISCONTINUITY. Off by default (0): starting directly on the real channel avoids
# a second ffmpeg and a 30 fps -> 59.94 fps discontinuity at the start of every cast (Dec 8 no-card
# casts ran 3 h clean; Dec 9-10 loading-card casts hit gap cards and mid-game Vizio drops).
LIVE_LEAD = float(os.environ.get("LIVE_LEAD", "0"))
# The card is made once, in one run, this long, cut into FILL_PIECE s pieces that follow on from
# each other: no break between them (each piece of the gap card is behind one). When it runs out
# the channel follows with what there is: a source that comes slower than it plays never gets to
# LIVE_LEAD s. And how long the card's first pieces are waited for before the TV gets the wait instead.
LEAD_LONGEST = 60.0
LEAD_PATIENCE = 5.0
# The most that waits here: after a long stall a provider can send everything it held back at once.
# Past this the oldest is dropped (the game skips ahead) rather than the TV running minutes behind.
RESERVE_MAX = float(os.environ.get("RESERVE_MAX", "120"))
# The longest a TV's list may go without a new segment once the reserve is empty: then the card,
# whatever the TV has in hand. It asked 2 s and 7 s after the last new segment; a piece listed by 6 s
# is there for the second ask, and it never gets to a third that finds nothing.
FILL_STALE = float(os.environ.get("FILL_STALE", "6"))
# A TV's segment whose first two pictures are stamped under a 60th of a second apart has the first
# one's stamp moved earlier, so they're 17 ms apart (first_gap; in MPEG-TS's 90 kHz ticks).
FIRST_GAP_MIN = 1500
FIRST_GAP = 1530
# Shared live channels: every viewer of a live channel shares one upstream RawChannel connection
# (many providers allow only one reader per channel), with per-format LiveFeed assemblers piped
# from its ring buffer. Each feed keeps FEED_KEEP s of recent segments so a joining TV starts with
# its reserve already full, and lingers FEED_LINGER s after the last viewer detaches so
# phone/browser -> Cast from server adopts it with no reconnect.
FEED_KEEP = float(os.environ.get("FEED_KEEP", "60"))
FEED_LINGER = float(os.environ.get("FEED_LINGER", "5"))
# A live segment longer than this, or 0 s or less, is the provider's timestamps jumping: its run of
# ffmpeg is dropped and the next one starts clean (LiveFill). ffmpeg listed one of 26 hours
# (TARGETDURATION:94881) and the TV never played again (2026-12-02).
LIVE_GUARD = 30.0
LIVE_RETRY = (0, 2, 4, 8, 10)  # s before trying the provider again, after 0, 1, 2... tries that got nothing
# A live channel with no video from the provider for this long gets a last card and its playlist ends:
# the TV stops on "gave up" rather than a card forever (LiveFill).
FILL_GIVE_UP = float(os.environ.get("FILL_GIVE_UP", "180"))
# When a live gap card goes up, a cached TCP check to public IPs (no DNS) tells an offline home
# connection apart from a provider channel that stopped sending.
NET_CHECK_HOSTS = (("1.1.1.1", 443), ("8.8.8.8", 443))
NET_CHECK_TTL = 10.0
NET_CHECK_TIMEOUT = 2.0
DEFAULT_GAP_MSG = "Your provider stopped sending video."
# If a shared RawChannel stays open (trickling bytes) while every LiveFeed on it produces zero
# segments for STALL_RECONNECT s, drop that era ONCE so it can reconnect (rate-limited by cooldown
# so it can never loop).
STALL_RECONNECT = float(os.environ.get("STALL_RECONNECT", "30"))
STALL_RECONNECT_COOLDOWN = float(os.environ.get("STALL_RECONNECT_COOLDOWN", "60"))
# A LiveFeed with no new segments for this long is stale: don't linger it after the last viewer
# leaves, and don't hand its old ring buffer to a joining viewer.
FEED_STALE = float(os.environ.get("FEED_STALE", "20"))
# The card's lettering. Without a font (or ffmpeg without drawtext) the card is plain black.
FILL_FONT = next((p for p in [os.environ.get("FILL_FONT", ""), "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                              "/System/Library/Fonts/Menlo.ttc"] if p and os.path.exists(p)), "")
VOD_LET_GO = 60  # a VOD session nobody fetched from for this long stops its ffmpeg (and the provider connection)
# Target HLS segment length (s). A jump to a spot not made yet waits for a whole segment to be
# made and sent before it plays: 6 s segments took 2.5-3.6 s in Chrome, 2 s ones 1.7-2.6 s.
VOD_SEGMENT = float(os.environ.get("VOD_SEGMENT", "2"))
VOD_AHEAD = round(90 / VOD_SEGMENT)  # segments (about 90 s) made past the player's position before ffmpeg is paused
# Copied video costs almost nothing to make, so it's made much further ahead: Skip intro and a
# jump a few minutes on then land on segments that are already there (they're sent at once; a
# spot not made yet takes a second or two), and a player that fetches a couple of minutes at a
# time and then goes quiet past VOD_LET_GO (Safari) finds its next few fetches made, where each
# used to start ffmpeg and a provider connection again. Never more than VOD_AHEAD_MB of it
# waiting unplayed (ten minutes of 4K is gigabytes), and never less than VOD_AHEAD.
VOD_AHEAD_COPY = round(float(os.environ.get("VOD_AHEAD_COPY", "600")) / VOD_SEGMENT)  # segments (about 10 min)
VOD_AHEAD_MB = float(os.environ.get("VOD_AHEAD_MB", "1024"))
VOD_RESTART_GAP = 3    # a request this far past what's produced waits instead of restarting
VOD_SLOW = 4           # s a player waited for a segment before it's logged (a TV on AirPlay gives one 5 s, three times)
FMP4_OFFSET = 10       # s added to fMP4 segments' timestamps (copied video): decode times stay positive
PROGRESS_KEYS = {"frame", "fps", "bitrate", "total_size", "out_time_us", "out_time_ms", "out_time", "speed",
                 "dup_frames", "drop_frames", "stream_0_0_q", "progress"}
# Audio effects: only these tokens, never filter text from the client. Mirrors the player's
# Web Audio chain (EQ, leveler, boost, limiter) so a setting sounds the same everywhere.
FX_TOKENS = {"boost3", "boost6", "boost9", "level", "voice"}
FX_EQ_RE = re.compile(r"^-?\d{1,2}(,-?\d{1,2}){9}$")
EQ_BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
FX_LEVEL = "acompressor=threshold=0.01:ratio=8:knee=3.16:attack=3:release=250:makeup=11.2:detection=peak"
# -2 dBFS leaves room for the AAC encoder's overshoot; level=0: no auto-level; latency=1: no 5 ms shift.
FX_LIMIT = "alimiter=limit=0.794:attack=5:release=50:level=0:latency=1"
FX_TTL = 15
POST_MAX = 64 * 1024  # bytes a POST may carry
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# The name a session goes by in logs and /sessions: the app sends one (tag=), never part of the sid,
# which is what guards /hls/<sid>/. Anything else is replaced by a random one.
TAG_RE = re.compile(r"^[a-z0-9]{6,12}$")


def session_tag(q, sid):
    """The tag= the caller sent (from the app, the same name in its own logs), if it looks like one,
    else 6 random hex. Not a seed of the sid: the player shouldn't be able to pick one."""
    tag = (q.get("tag") or [""])[0].strip()
    return tag if TAG_RE.match(tag) else uuid.uuid4().hex[:6]

os.makedirs(WORK_DIR, exist_ok=True)


_SECRET_PARAMS = ("p", "key", "token", "password", "username")
_SECRET_RE = re.compile(
    r"(?i)((?<![\w-])(?:" + "|".join(_SECRET_PARAMS) + r"|x-plex-token))=[^&\s\"'<>]*")
# A header's value in a log line goes wholly: header=value, header: value, header then a value.
_HEADER_RE = re.compile(r"(?i)\b(authorization|proxy-authorization|x-key|x-plex-token)\b[\s:=]*"
                        r"(?:(?:basic|bearer|digest|negotiate)\s+)?[^\s,;]+")
# A secret's name with no = before or after it (a bare word, a "key 1234"): the line doesn't say it.
_SECRET_WORD_RE = re.compile(r"(?i)(?<![=\w-])(?:(?:" + "|".join(_SECRET_PARAMS) + r"))(?![=\w])")
# What ffmpeg says that's worth a line as it comes (an error, a refusal): the rest just waits in
# sess.stderr for a start's failure.
_WARN_RE = re.compile(r"(?i)\b(?:error|failed|failure|invalid|unable|denied|refused|forbidden|timed out|"
                      r"timeout|not found|no such|could not|401|403|404|5\d\d)\b")
_USERINFO_RE = re.compile(r"(://)[^/\s:@]+:[^/\s@]*@")
# The provider's login is two path segments after /live/, /movie/, /series/ or /timeshift/.
_XTREAM_RE = re.compile(r"(/(?:live|movie|series|timeshift)/)[^/\s]+/[^/\s]+")


def scrub(s):
    """A line as it may be logged: no query secrets (a play pass, a key, a token, a login), no
    URL userinfo, no provider login in a path, no other URL with a query. A line carrying a header
    (Authorization, X-Key, X-Plex-Token) loses the whole value, and one naming a secret param with
    no = after it is marked: erring towards saying less."""
    s = str(s)
    if _HEADER_RE.search(s):
        s = _HEADER_RE.sub(r"\1 […]", s)
    s = _SECRET_RE.sub(r"\1=…", s)  # first: p=… leaves no bare "p" for the line to be dropped for
    if _SECRET_WORD_RE.search(s):
        s = "a secret named: " + _SECRET_WORD_RE.sub("…", s)
    for rx, rep in ((_USERINFO_RE, r"\1…@"), (_XTREAM_RE, r"\1…/…")):
        s = rx.sub(rep, s)
    return re.sub(r"\S+://\S+", lambda m: redact(m[0]), s)


def log(*parts):
    """One line of the remux log: UTC with milliseconds, the service's name, scrubbed."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z"
    print(stamp, "remux", *[scrub(p) for p in parts], flush=True)


# Debug logging (D lines, off unless the indexer says otherwise): high detail for a minute or an
# hour, for the player's debug switch. Read from the indexer in the background, never on a request.
_DEBUG_ENV = os.environ.get("DEBUG_LOG", "0").strip().lower() in ("1", "true", "on", "yes")
_debug_state = {"on": _DEBUG_ENV, "until": None, "at": 0.0, "fetching": False}


def _debug_fetch():
    """Ask the indexer whether debug logging is on (and until when), from a thread of its own."""
    try:
        with urllib.request.urlopen(INDEXER_URL + "/config", timeout=2) as r:
            cfg = json.load(r)
        if "debug" in cfg:
            _debug_state["on"] = bool(cfg.get("debug"))
            until = cfg.get("debug_until")
            _debug_state["until"] = float(until) if until else None
    except Exception:  # noqa: BLE001 - the indexer out of reach: keep what we have, it expires
        pass
    finally:
        _debug_state["at"] = time.time()
        _debug_state["fetching"] = False


def debug_on():
    """Is debug logging on now? Polls the indexer at most every 15 s, off the request's thread. An
    answer with an end time stops by itself, so an unreachable indexer never leaves it on."""
    st = _debug_state
    if st["until"] is not None and time.time() >= st["until"]:
        st["on"], st["until"] = _DEBUG_ENV, None
    if INDEXER_URL and not st["fetching"] and time.time() - st["at"] > 15.0:
        st["fetching"] = True
        threading.Thread(target=_debug_fetch, daemon=True).start()
    if not st["on"] and _last_debug_logged[0]:
        _last_debug_logged[0] = False
        log("debug logging off")
    return bool(st["on"])


_last_debug_logged = [None]


def dlog(*parts):
    """A line only debug logging shows. Per-hit lines say "D hit" so `grep -v ' D hit '` drops them."""
    if not debug_on():
        return
    if not _last_debug_logged[0]:
        log("debug logging on")
    _last_debug_logged[0] = True
    log("D", *parts)


PENDING_AFTER = 2.0  # s a playlist or segment request may stay open before a "pending" line
_pending_lock = threading.Lock()


def check_pending(sess, pending=PENDING_AFTER):
    """One line for a playlist or segment request left open past `pending` s, once per request.
    Called by the ticks that already run (LiveFill, vod_flow): no timer of its own."""
    now = time.monotonic()
    stuck = []
    with _pending_lock:
        for rid, (began, name, warned) in list(sess.in_flight.items()):
            if not warned and now - began > pending:
                sess.in_flight[rid] = [began, name, True]
                stuck.append((name, now - began))
    for name, took in stuck:
        log(f"[{sess.label}] pending: {name} open {took:.1f} s")


def in_flight(sess, name, began):
    """Records a playlist or segment request being served (Session.in_flight), for check_pending."""
    rid = f"{id(sess)}:{time.monotonic_ns()}"
    with _pending_lock:
        sess.in_flight[rid] = [began, name, False]
    return rid


def done_flight(sess, rid):
    with _pending_lock:
        sess.in_flight.pop(rid, None)


_known = {}  # sha256(key) -> (checked at, good?)


def role_of(key, asker=""):
    """"admin", "user" or "" for a key, as the indexer sees it (cached: a minute, 10 s if not).
    asker: who sent it, so the indexer counts wrong ones as theirs."""
    if not (INDEXER_URL and key):
        return ""
    h = (asker, hashlib.sha256(key.encode()).hexdigest())
    hit = _known.get(h)
    if hit and time.time() - hit[0] < (60 if hit[1] else 10):
        return hit[1]
    try:
        req = urllib.request.Request(INDEXER_URL + "/config", headers={"X-Key": key, "X-Slayarr-For": asker})
        with urllib.request.urlopen(req, timeout=3) as r:
            said = json.load(r)
            good = said.get("role") or "" if "pass" in said else ""  # only a real key gets a play pass
    except Exception:
        good = ""
    if len(_known) > 500:
        _known.clear()
    _known[h] = (time.time(), good)
    return good


def redact(url):
    """Drop the query string (it carries Dispatcharr tokens) before logging."""
    s = urlsplit(url)
    return urlunsplit((s.scheme, s.netloc, s.path, "…" if s.query else "", ""))


def strip_lease(url):
    """Drop any lease= query param so probe/index caches and feed sharing match across leases."""
    if not url or "lease=" not in url:
        return url
    s = urlsplit(url)
    parts = [p for p in s.query.split("&") if p and p.partition("=")[0] != "lease"]
    return urlunsplit((s.scheme, s.netloc, s.path, "&".join(parts), s.fragment))


def with_lease(url, lease):
    """Attach ?lease=<id> only to local indexer /play/ URLs (never external provider or Dispatcharr
    URLs) so the indexer pins probes, ffmpeg runs and seeks for one stream to the same pooled login."""
    if not url or not lease:
        return url
    s = urlsplit(url)
    if not s.netloc or "/play/" not in s.path:
        return url
    bases = [u for u in (INDEXER_URL, *(u for p, u in UPSTREAM_ROUTES if p.rstrip("/") == "/idx")) if u]
    if not any(urlsplit(b).scheme == s.scheme and urlsplit(b).netloc == s.netloc for b in bases):
        return url
    parts = [p for p in s.query.split("&") if p and p.partition("=")[0] != "lease"]
    parts.append("lease=" + quote(str(lease), safe=""))
    return urlunsplit((s.scheme, s.netloc, s.path, "&".join(parts), s.fragment))


# Device and app names for /sessions, first match wins.
UA_DEVICES = (("CrKey", "Chromecast"), ("AppleTV", "Apple TV"), ("iPhone", "iPhone"), ("iPad", "iPad"),
              ("Android", "Android"), ("Macintosh", "Mac"), ("Windows", "Windows"), ("CrOS", "Chromebook"),
              ("Linux", "Linux"))
UA_APPS = (("Edg/", "Edge"), ("CriOS", "Chrome"), ("FxiOS", "Firefox"), ("Firefox/", "Firefox"), ("OPR/", "Opera"),
           ("Chrome/", "Chrome"), ("Version/", "Safari"), ("VLC", "VLC"), ("Lavf", "ffmpeg"), ("curl/", "curl"),
           ("AppleCoreMedia", "player"))


def short_ua(ua):
    """"iPhone Safari", "Mac Chrome", "Chromecast": enough to tell the devices apart."""
    dev = next((name for k, name in UA_DEVICES if k in ua), "")
    if dev in ("Chromecast", "Apple TV"):
        return dev
    app = next((name for k, name in UA_APPS if k in ua), "")
    if dev in ("iPhone", "iPad") and not app and "Mobile/" in ua:
        app = "app"  # the home-screen web app has no browser name in its User-Agent
    return " ".join(x for x in (dev, app) if x) or ua.split("/")[0][:24]


def src_label(src, own):
    """What /sessions shows for a source, never the URL (it can hold Dispatcharr tokens):
    ({kind, id, v}, uid) for the indexer's play links on this site, else ({host}, "").
    uid is the part of the play pass that names the key; the indexer turns it into a name."""
    s = urlsplit(src)
    m = re.fullmatch(r"/idx/play/(live|movie|episode|catchup|dvr)/([\w-]{1,64})", s.path) if own else None
    if not m:
        return {"host": (s.hostname or "")[:80]}, ""
    qs = parse_qs(s.query)
    v = (qs.get("v") or ["0"])[0]
    uid = (qs.get("p") or [""])[0].partition(".")[0]
    return ({"kind": m[1], "id": m[2], "v": int(v) if v.isdigit() and len(v) < 4 else 0},
            uid if re.fullmatch(r"[\w-]{1,40}", uid) else "")


# ---------------------------------------------------------------- capabilities

def detect_encoder():
    if VIDEO_ENCODER in ("nvenc", "x264"):
        return VIDEO_ENCODER
    test = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=c=black:s=256x256:d=0.2", "-c:v", "h264_nvenc", "-f", "null", "-"]
    try:
        ok = subprocess.run(test, capture_output=True, timeout=30).returncode == 0
    except Exception:
        ok = False
    return "nvenc" if ok else "x264"


def ffmpeg_version():
    try:
        out = subprocess.run([FFMPEG, "-version"], capture_output=True, text=True, timeout=10).stdout
        return out.splitlines()[0] if out else "unknown"
    except Exception as e:
        return f"unavailable ({e})"


ENCODER = detect_encoder()
# A new process's first resize on the card compiles the driver's code for it (5 s on a GTX 1080),
# unless it's kept: the default place is the home folder, and the converter's user has none.
os.environ.setdefault("CUDA_CACHE_PATH", os.path.join(WORK_DIR, "cuda"))
GPU_READS = set()  # codecs this card converts without the picture leaving it (warm_gpu)


def warm_gpu():
    """Which codecs the card can take the whole way, tried on a second of each, as real video goes:
    decoded, deinterlaced or shrunk, and encoded on it. What it can't (an older card, a codec not
    here) is still shrunk by the CPU. It also fills CUDA_CACHE_PATH, so the first viewer doesn't wait."""
    if ENCODER != "nvenc":
        return
    for codec, make in (("hevc", ["-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error"]),
                        ("mpeg2video", ["-pix_fmt", "yuv420p", "-c:v", "mpeg2video", "-flags", "+ildct+ilme"])):
        video = {"stream": 0, "codec": codec, "pix_fmt": make[1], "interlaced": codec == "mpeg2video"}
        try:
            clip = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24:d=1"]
                                  + make + ["-f", "matroska", "pipe:1"], capture_output=True, timeout=60, check=True).stdout
            subprocess.run([FFMPEG, "-v", "error"] + GPU_INPUT + ["-i", "pipe:0"] + video_args(video, "transcode", True)
                           + ["-f", "null", "-"], input=clip, capture_output=True, timeout=60, check=True)
            GPU_READS.add(codec)
        except (OSError, subprocess.SubprocessError) as e:
            why = (getattr(e, "stderr", None) or b"").decode(errors="replace").strip()[-200:]
            log(f"the GPU can't convert {codec} by itself, the CPU helps: {why or type(e).__name__}")
    log(f"converted on the GPU alone: {', '.join(sorted(GPU_READS)) or 'nothing'}")


VERSION = ffmpeg_version()


# ---------------------------------------------------------------- probing

_probe_cache = {}
_probe_lock = threading.Lock()


class ProbeError(Exception):
    pass


LIVE_PROBE_BYTES = 1536 * 1024  # ~1.5 MB of raw TS from RawChannel for ffprobe (fast on HD/4K, safe for SPS/PPS + audio)
LIVE_PROBE_MIN = 256 * 1024     # accept at least 256 KB after settle for slow SD streams


def is_live_play_url(url):
    return "/play/live/" in (urlsplit(url).path or "")


def ffprobe_bytes(data):
    """Probe raw MPEG-TS bytes via ffprobe on pipe:0 (no extra provider connection).
    Returns (summary, full_json) or raises ProbeError."""
    cmd = [FFPROBE, "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", "-show_chapters", "-show_programs", "-i", "pipe:0"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(input=data, timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise ProbeError("ffprobe timed out probing live buffer")
    if proc.returncode != 0:
        raise ProbeError(err.decode("utf-8", "replace").strip()[-600:] or "ffprobe failed")
    try:
        full = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        raise ProbeError("ffprobe returned invalid JSON")
    return summarize(full), full


class TooManyStreamsError(Exception):
    def __init__(self, active, limit):
        super().__init__(f"too many streams ({active}/{limit})")
        self.active, self.limit = active, limit


class StillClosing(TooManyStreamsError):
    """No room yet, but someone's connection is closing: worth waiting for (wait_closed)."""


def probe_live_raw(url, raw=False, fid=None, keep_sub=None, check_limit=False, exclude_sid=None):
    """Probe a live channel from its shared RawChannel ring buffer instead of opening a
    throwaway provider connection. Uses a separate ("raw", url) cache key so remuxed single-program
    .m3u8 TS indices never collide with direct /stream or fill=0 ffprobe(url) results.
    When `keep_sub` is given, returns `(info, ch, reused)` with `keep_sub` still attached to `ch`."""
    key = ("raw", strip_lease(url))
    now = time.time()
    cached = None
    with _probe_lock:
        hit = _probe_cache.get(key)
        if hit and now - hit[0] < PROBE_TTL:
            cached = hit[2] if raw else hit[1]
    if cached is not None and keep_sub is None:
        dlog("ffprobe cache hit (live)")
        return cached
    if not raw and keep_sub is None:
        warm = live_feed_info(url)
        if warm is not None:
            return warm

    sub = keep_sub or f"probe-{uuid.uuid4().hex[:8]}"
    ch, reused = get_or_start_raw(url, sub, fid=fid, check_limit=check_limit, exclude_sid=exclude_sid)
    try:
        if cached is not None and not raw:
            if ch.info is None:
                ch.info = cached
            return (cached, ch, reused) if keep_sub is not None else cached
        if not raw and ch.info is not None:
            return (ch.info, ch, reused) if keep_sub is not None else ch.info

        began = time.monotonic()
        data = ch.wait_bytes(LIVE_PROBE_BYTES, timeout=15.0, min_accept=LIVE_PROBE_MIN, settle=1.5)
        if not data:
            raise ProbeError(ch.last_error or "no data from live source")
        try:
            info, full = ffprobe_bytes(data)
        except ProbeError:
            if len(data) < LIVE_PROBE_BYTES and not ch.stopped:
                data = ch.wait_bytes(LIVE_PROBE_BYTES, timeout=10.0)
                if not data:
                    raise
                info, full = ffprobe_bytes(data)
            else:
                raise
        now = time.time()
        with _probe_lock:
            _probe_cache[key] = (now, info, full)
            for k in [k for k, v in _probe_cache.items() if now - v[0] > PROBE_TTL]:
                del _probe_cache[k]
        ch.info = info
        dlog(f"ffprobe live ring ({len(data) // 1024} KB): {1000 * (time.monotonic() - began):.0f} ms")
        out = full if raw else info
        return (out, ch, reused) if keep_sub is not None else out
    except Exception:
        if keep_sub is not None:
            ch.detach(sub)
        raise
    finally:
        if keep_sub is None:
            ch.detach(sub)


def ffprobe(url, raw=False):
    """Summary of the source (cached); raw=True returns ffprobe's full JSON instead."""
    key = strip_lease(url)
    now = time.time()
    with _probe_lock:
        hit = _probe_cache.get(key)
        if hit and now - hit[0] < PROBE_TTL:
            dlog(f"ffprobe cache hit: {hit[2].get('format', {}).get('format_name') or '?'}")
            return hit[2] if raw else hit[1]
    began = time.monotonic()
    cmd = [FFPROBE, "-v", "error", "-protocol_whitelist", PROTOCOLS, "-rw_timeout", "20000000",
           "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", "-show_programs", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise ProbeError("ffprobe timed out reaching the source")
    if r.returncode != 0:
        raise ProbeError(r.stderr.strip()[-600:] or "ffprobe failed")
    full = json.loads(r.stdout)
    info = summarize(full)
    with _probe_lock:
        _probe_cache[key] = (now, info, full)
        for k in [k for k, v in _probe_cache.items() if now - v[0] > PROBE_TTL]:
            del _probe_cache[k]
    dlog(f"ffprobe cache miss: {1000 * (time.monotonic() - began):.0f} ms")
    return full if raw else info


_index_cache = {}
_jumps = {}  # url -> MKV header and cluster offsets (keyframes.read), kept with _index_cache
_index_reading = {}  # url -> Event, set when that read is done
_index_lock = threading.Lock()
_warming = set()


def index_cached(url):
    key = strip_lease(url)
    with _index_lock:
        hit = _index_cache.get(key)
        return bool(hit and time.time() - hit[0] < PROBE_TTL)


def keyframe_index(url):
    """The source's keyframe times (cached like ffprobe's summary, so a second start, an audio or
    subtitle switch, or an episode warmed while the last one played skips this read). A read
    already under way (a warm-up) is waited for, not repeated: that would be a second connection."""
    key = strip_lease(url)
    for _ in range(2):
        with _index_lock:
            hit = _index_cache.get(key)
            if hit and time.time() - hit[0] < PROBE_TTL:
                dlog(f"keyframe index cache hit: {len(hit[1])} keyframes")
                return hit[1]
            reading = _index_reading.get(key)
            if not reading:
                reading = _index_reading[key] = threading.Event()
                break
        reading.wait(60)  # someone else's read: use what it found (or read it ourselves if it failed)
    began = time.monotonic()
    try:
        keys, jumps = keyframes.read(url)
        dlog(f"keyframe index read: {len(keys)} keyframes in {1000 * (time.monotonic() - began):.0f} ms")
        now = time.time()
        with _index_lock:
            _index_cache[key] = (now, keys)
            _jumps[key] = jumps
            for k in [k for k, v in _index_cache.items() if now - v[0] > PROBE_TTL]:
                del _index_cache[k]
                _jumps.pop(k, None)
        return keys
    finally:
        with _index_lock:
            _index_reading.pop(key, None)
        reading.set()


def warm(url):
    """Read the source's details and keyframe index now, so starting it later is quick."""
    key = strip_lease(url)
    lease = f"warm-{uuid.uuid4().hex[:8]}"
    leased = with_lease(key, lease)
    active_lease = lease if leased != key else None
    if active_lease:
        with _sessions_lock:
            _temp_leases.add(active_lease)
    try:
        info = ffprobe(leased)
        if info["duration"] and info["video"]:
            keyframe_index(leased)
    except Exception as e:
        log(f"warm failed: {type(e).__name__}")
    finally:
        if active_lease:
            with _sessions_lock:
                _temp_leases.discard(active_lease)
            drop_lease(active_lease)
        with _index_lock:
            _warming.discard(key)


def index_early(url, mkv=False):
    """Start reading a file's keyframe index while ffprobe reads its details (/probe), instead of
    after them in /hls/start: the two reads take about 1.5 s each, and a start needs both. Only
    for files that have one (ext= says MKV or MP4, or mkv: the probe said so), and from the
    provider only while a second connection is spare, so a one-connection plan never sees two at once.
    /stream asks too, as it starts: its seeks jump with the index (jump_to)."""
    key = strip_lease(url)
    ext = (parse_qs(urlsplit(key).query).get("ext") or [""])[0].lower()
    if not (mkv or ext in ("mkv", "webm", "mp4", "m4v", "mov")) or index_cached(key):
        return

    def read():
        with _index_lock:
            if key in _index_reading or key in _warming:
                return
        if not re.search(r"/play/[a-z]+/px", urlsplit(key).path) and not spare_connection():
            return
        idx_lease = f"idx-{uuid.uuid4().hex[:8]}"
        leased = with_lease(key, idx_lease)
        active_lease = idx_lease if leased != key else None
        if active_lease:
            with _sessions_lock:
                _temp_leases.add(active_lease)
        try:
            keyframe_index(leased)  # an /hls/start that comes meanwhile waits for this read
        except Exception as e:
            log(f"early index failed: {type(e).__name__}")
        finally:
            if active_lease:
                with _sessions_lock:
                    _temp_leases.discard(active_lease)
                drop_lease(active_lease)

    threading.Thread(target=read, daemon=True).start()


def _indexer_base():
    """Local indexer base URL (matching spare_connection), or empty when unconfigured."""
    if INDEXER_URL:
        return INDEXER_URL.rstrip("/")
    for prefix, url in UPSTREAM_ROUTES:
        if prefix.rstrip("/") == "/idx":
            return url.rstrip("/") + "/idx"
    return ""


def drop_lease(lease_id):
    """Fire-and-forget POST to release a pooled-login lease on the local indexer immediately."""
    base = _indexer_base()
    if not (base and lease_id):
        return
    url = f"{base}/lease?drop={quote(str(lease_id), safe='')}"

    def send():
        try:
            req = urllib.request.Request(url, data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=2):
                pass
        except Exception:
            pass

    threading.Thread(target=send, daemon=True).start()


def spare_connection():
    """The indexer's word on the provider: is a connection free beyond one for watching?"""
    if not INDEXER_URL:
        return False
    try:
        with urllib.request.urlopen(INDEXER_URL + "/spare", timeout=5) as r:
            return bool(json.load(r).get("spare"))
    except (OSError, ValueError):
        return False


def analyze(url, start, duration):
    """Packet-level look at [start, start+duration): per-frame sizes, keyframes, GOPs, bitrate."""
    cmd = [FFPROBE, "-v", "error", "-protocol_whitelist", PROTOCOLS, "-rw_timeout", "20000000",
           "-read_intervals", f"{start:.3f}%+{duration:.3f}", "-show_packets",
           "-show_entries", "packet=stream_index,codec_type,pts_time,dts_time,size,flags",
           "-print_format", "json", url]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise ProbeError(r.stderr.strip()[-600:] or "ffprobe failed")
    video, audio = [], []
    first_v = None
    for p in json.loads(r.stdout).get("packets", []):
        try:
            pts, dts, size = float(p.get("pts_time", "nan")), float(p.get("dts_time", "nan")), int(p.get("size", 0))
        except ValueError:
            continue
        if pts != pts:
            continue
        if p.get("codec_type") == "video":
            first_v = p["stream_index"] if first_v is None else first_v
            if p["stream_index"] == first_v:
                # No dts (MKV often has none) goes out as null: NaN isn't JSON, and the page
                # couldn't read the answer at all.
                video.append([round(pts, 4), round(dts, 4) if dts == dts else None, size, 1 if "K" in p.get("flags", "") else 0])
        elif p.get("codec_type") == "audio" and not audio or audio and p.get("stream_index") == audio[0][2]:
            audio.append([round(pts, 4), size, p["stream_index"]])
    stats = {}
    if video:
        keys = [v[0] for v in video if v[3]]
        gops = [round(b - a, 3) for a, b in zip(keys, keys[1:])]
        span = max(v[0] for v in video) - min(v[0] for v in video) or 1
        per_sec = {}
        for v in video:
            per_sec[int(v[0])] = per_sec.get(int(v[0]), 0) + v[2] * 8
        reordered = any(v[0] != v[1] for v in video if v[1] is not None)  # B-frames: pts != dts
        stats["video"] = {
            "frames": len(video), "fps": round(len(video) / span, 3), "keyframes": len(keys),
            "gop_min": min(gops) if gops else None, "gop_max": max(gops) if gops else None,
            "gop_avg": round(sum(gops) / len(gops), 3) if gops else None,
            "avg_kbps": round(sum(v[2] for v in video) * 8 / span / 1000), "peak_kbps": round(max(per_sec.values()) / 1000),
            "max_frame": max(v[2] for v in video), "b_frames": reordered,
        }
    if audio:
        span = (audio[-1][0] - audio[0][0]) or 1
        stats["audio"] = {"packets": len(audio), "avg_kbps": round(sum(a[1] for a in audio) * 8 / span / 1000)}
    return {"start": start, "duration": duration, "video": video, "audio": [a[:2] for a in audio], "stats": stats}


def summarize(raw):
    fmt = raw.get("format", {})
    video, audio, subs = None, [], []
    for s in raw.get("streams", []):
        tags = s.get("tags", {})
        disp = s.get("disposition", {})
        base = {
            "stream": s["index"],
            "codec": s.get("codec_name", "unknown"),
            "language": tags.get("language"),
            "title": tags.get("title"),
            "default": bool(disp.get("default")),
        }
        kind = s.get("codec_type")
        if kind == "video" and not disp.get("attached_pic"):
            # HLS/DASH list one video stream per variant: keep the largest.
            pixels = (s.get("width") or 0) * (s.get("height") or 0)
            if video is None or pixels > video["width"] * video["height"]:
                num, _, den = (s.get("avg_frame_rate") or s.get("r_frame_rate") or "0/1").partition("/")
                fps = round(int(num) / int(den), 3) if num.isdigit() and den.isdigit() and int(den) else None
                video = dict(base, profile=s.get("profile"), pix_fmt=s.get("pix_fmt"), fps=fps,
                             width=s.get("width") or 0, height=s.get("height") or 0,
                             transfer=s.get("color_transfer"),
                             interlaced=s.get("field_order") in ("tt", "bb", "tb", "bt"))
        elif kind == "audio":
            track = dict(base, channels=s.get("channels"), layout=s.get("channel_layout"))
            sig = (track["codec"], track["language"], track["title"], track["channels"])
            if all((a["codec"], a["language"], a["title"], a["channels"]) != sig for a in audio):
                audio.append(dict(track, index=len(audio)))
        elif kind == "subtitle":
            subs.append(dict(base, index=len(subs), forced=bool(disp.get("forced")),
                             text=base["codec"] in TEXT_SUBS))
    def num(v):
        try:
            return float(v or 0)
        except ValueError:
            return 0.0
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    ids = {k: tags[k] for k in ("imdb", "tmdb", "tvdb") if tags.get(k)}
    # start_time: where the source's own timestamps begin (HLS/TS often ~1.4s, MKV 0).
    return {"title": tags.get("title"), "ids": ids,
            "container": fmt.get("format_name"), "duration": num(fmt.get("duration")),
            "size": int(num(fmt.get("size"))),  # bytes (0 when it isn't known: live, HLS)
            "start_time": num(fmt.get("start_time")),
            "video": video, "audio": audio, "subtitles": subs}


def video_plan(video, hevc_ok):
    if video is None:
        return None
    pix = video.get("pix_fmt")
    if video["codec"] == "h264" and pix in ("yuv420p", "yuvj420p"):
        return "copy"
    if video["codec"] == "hevc" and hevc_ok and pix in ("yuv420p", "yuv420p10le"):
        return "copy"
    return "transcode"


def audio_plan(track):
    return "copy" if track["codec"] in COPY_AUDIO else "aac"


def parse_fx(q):
    """fx= and eq= from the query as {boost, level, voice, eq}, or None when nothing is on.
    Raises ValueError for anything outside the whitelist."""
    raw = (q.get("fx") or [""])[0]
    toks = [x for x in raw.split(",") if x]
    if any(x not in FX_TOKENS for x in toks) or len(toks) != len(set(toks)):
        raise ValueError("bad fx")
    boosts = [int(x[5:]) for x in toks if x.startswith("boost")]
    if len(boosts) > 1:
        raise ValueError("one boost only")
    eq = (q.get("eq") or [""])[0]
    if eq and not FX_EQ_RE.match(eq):
        raise ValueError("bad eq")
    gains = tuple(max(-12, min(12, int(g))) for g in eq.split(",")) if eq else (0,) * 10
    fx = {"boost": boosts[0] if boosts else 0, "level": "level" in toks, "voice": "voice" in toks,
          "eq": gains if any(gains) else None}
    return fx if fx["boost"] or fx["level"] or fx["voice"] or fx["eq"] else None


def fx_key(fx):
    """Canonical form, as the replies report it ("" when off)."""
    if not fx:
        return ""
    toks = ([f"boost{fx['boost']}"] if fx["boost"] else []) + [x for x in ("level", "voice") if fx[x]]
    eq = "eq=" + ",".join(map(str, fx["eq"])) if fx["eq"] else ""
    return ";".join(x for x in (",".join(toks), eq) if x)


def version(q):
    v = (q.get("v") or [""])[0]
    return v if re.fullmatch(r"[0-9]{1,6}", v) else ""


def versioned(text, v):
    """A playlist whose segments have ?v=N on their addresses. A player starting again under the same
    sid with other settings gets the same names, and its browser would play the ones it kept."""
    if not v:
        return text
    text = re.sub(r"(?m)^([^#\s]\S*\.(?:ts|m4s))$", rf"\1?v={v}", text)
    return re.sub(r'(#EXT-X-MAP:URI="[^"?]+)"', rf'\1?v={v}"', text)


def fx_filter(fx):
    # Downmix first (works for any layout, and for live channels that switch 2.0/5.1), so
    # everything after runs on two channels. Built from ints and booleans only.
    chain = ["aresample=ochl=stereo" + (":clev=2:slev=0.35" if fx["voice"] else "")]
    if fx["voice"]:
        # Dolby (AC-3, E-AC-3) frames carry their own mix levels, and ffmpeg takes those over ours.
        chain.insert(0, "asidedata=mode=delete:type=DOWNMIX_INFO")
    for i, g in enumerate(fx["eq"] or ()):
        if not g:
            continue
        if i == 0:
            chain.append(f"lowshelf=f=31:t=s:w=1:g={g}")
        elif i == 9:
            chain.append(f"highshelf=f=16000:t=s:w=1:g={g}")
        else:
            chain.append(f"equalizer=f={EQ_BANDS[i]}:t=q:w=1.1:g={g}")
    if fx["level"]:
        chain.append(FX_LEVEL)
    if fx["boost"]:
        chain.append(f"volume={fx['boost']}dB")
    return ",".join(chain + [FX_LIMIT])


def fx_args(fx):
    # The chain already outputs stereo, so no -ac (AUDIO_CHANNELS doesn't apply with fx).
    return ["-af", fx_filter(fx), "-c:a", "aac", "-b:a", AUDIO_BITRATE]


_fx_flag = {"at": 0.0, "on": True}


def fx_allowed():
    """The env allows it AND the indexer's switch is on (cached 15 s; keeps the last value
    when the indexer can't be reached)."""
    if not FEATURE_SERVER_AUDIO:
        return False
    if not INDEXER_URL:
        return True
    if time.time() - _fx_flag["at"] < FX_TTL:
        return _fx_flag["on"]
    try:
        with urllib.request.urlopen(INDEXER_URL + "/config", timeout=1) as r:
            _fx_flag["on"] = bool((json.load(r).get("flags") or {}).get("server_audio"))
    except Exception:
        pass
    _fx_flag["at"] = time.time()
    return _fx_flag["on"]


_lead_flag = {"at": 0.0, "on": False}


def live_lead():
    """Seconds of reserve to hold behind the 'Starting' loading card on a TV cast:
    LIVE_LEAD from .env if set > 0, or LIVE_RESERVE when the indexer's loading_card flag is on."""
    if LIVE_LEAD > 0:
        return LIVE_LEAD
    if not INDEXER_URL:
        return 0.0
    if time.time() - _lead_flag["at"] >= FX_TTL:
        try:
            with urllib.request.urlopen(INDEXER_URL + "/config", timeout=1) as r:
                _lead_flag["on"] = bool((json.load(r).get("flags") or {}).get("loading_card"))
        except Exception:
            pass
        _lead_flag["at"] = time.time()
    return LIVE_RESERVE if _lead_flag["on"] else 0.0


_pages = {"at": 0.0, "list": []}


def own_page(origin):
    """Is this one of the server's own public addresses? At home its pages take their video from the
    server's address there (indexer/homevideo.py), which to a browser is another site."""
    if origin not in _pages["list"] and INDEXER_URL and time.time() - _pages["at"] > 5:
        _pages["at"] = time.time()
        try:
            with urllib.request.urlopen(INDEXER_URL + "/config", timeout=2) as r:
                _pages["list"] = json.load(r).get("pages") or []
        except Exception:  # noqa: BLE001 - the indexer out of reach: as it last said
            pass
    return origin in _pages["list"]


def default_audio(info):
    for a in info["audio"]:
        if a["default"]:
            return a["index"]
    return 0


def insecure_redirect(url, hops=5):
    """True if fetching url passes through plain http (browsers block that on https pages).

    Xtream providers commonly 302 from an https URL to an http CDN address.
    """
    for _ in range(hops):
        s = urlsplit(url)
        if s.scheme == "http":
            return True
        conn = http.client.HTTPSConnection(s.hostname, s.port or 443, timeout=10)
        try:
            conn.request("HEAD", (s.path or "/") + (f"?{s.query}" if s.query else ""),
                         headers={"User-Agent": "Mozilla/5.0"})
            r = conn.getresponse()
            location = r.getheader("Location")
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()
        if r.status not in (301, 302, 303, 307, 308) or not location:
            return False
        url = urljoin(url, location)
    return False


# ---------------------------------------------------------------- sessions

class Meter:
    """Bytes sent to the viewer: the total and per-second buckets for a recent rate."""
    def __init__(self):
        self.total = 0
        self.secs = collections.deque(maxlen=30)  # [second, bytes]
        self.last = 0.0
        self.since = time.time()

    def add(self, n):
        now = time.time()
        sec = int(now)
        if self.secs and self.secs[-1][0] == sec:
            self.secs[-1][1] += n
        else:
            self.secs.append([sec, n])
        self.total += n
        self.last = now

    def rate(self, window):
        """Bytes per second over the last window seconds (or since it started, if sooner)."""
        now = time.time()
        recent = sum(b for sec, b in list(self.secs) if sec > now - window)
        return recent / max(1.0, min(window, now - self.since))


class Session:
    def __init__(self, sid, proc, vtt, hls_dir=None, label=None):
        self.sid = sid
        # What logs and /sessions call it: never a part of the sid, which is the secret that gets
        # a session's files.
        self.label = label if label and TAG_RE.match(label) else uuid.uuid4().hex[:6]
        self.proc = proc
        self.vtt = vtt
        self.hls_dir = hls_dir
        self.last = time.time()
        self.held = 0.0     # when /keep last asked for it to stay (a paused TV); never moves `last`
        self.start = None
        self.error = None
        self.stderr = collections.deque(maxlen=40)
        self.progress = {}
        self.ended = None
        self.vod = None
        self.upstream = None  # what a /file relay is reading from
        self.fx = ""
        self.v = ""         # /hls/start's v=: on every segment's address (versioned)
        self.party = False  # a watch party's stream, shared by everyone in the room
        self.url = ""       # the source it was started for (a party's is checked on joining)
        self.answer = {}    # a VOD session's /hls/start reply, for the next viewer of a party
        self.asked = None   # the last VOD segment a player asked for: (number, when)
        self.split = None   # a live fMP4 session or recording: its picture and sound facts, for main.m3u8 (split_file)
        self.hdr = False    # HDR video copied as it is: a picture of it (frame) needs its colours mapped
        self.frame = None   # the last picture made of it: (which segment, JPEG)
        self.frames = None  # a /stream with frames=1: the pictures kept as it goes by (StreamFrames)
        self.fill = None    # a live channel whose playlist is ours (LiveFill): proc is its current run
        self.over = ""      # why a live channel ended on its own: "provider" (it sent nothing for FILL_GIVE_UP s)
        self.in_flight = {}  # an HLS file being served now: req id -> (started, name, warned) (pending)
        # For /sessions: set once by tag(), carried across a same-sid restart (seek, audio).
        self.created = time.time()
        self.ip = self.ua = self.uid = self.title = self.path = ""
        self.src = {}
        self.vmode = self.amode = None
        self.dur = 0
        self.meter = Meter()
        self.relaying = False  # /file: bytes relayed with no ffmpeg (set while it runs)
        self.keep_files = False  # hls_dir isn't this session's to delete (a recording)
        self.local_dvr = ""      # the recording it plays (dvr.py): no provider connection, no lease
        self.dvr_for = ""        # the sid its player goes by, which gets it none of the files (dvr_play)
        self.dvr_pass, self.dvr_checked = "", 0.0  # its play pass, and when the indexer last said it was good
        self.dvr_failed, self.dvr_cut = 0.0, False  # when it last couldn't say, and that it has said no
        self.dvr_lock = threading.Lock()  # one asks, the others wait for the answer


def watch_stderr(sess, proc, owner=None):
    """Collect ffmpeg's -progress key=value lines into sess.progress, the rest as errors. The ones
    that say something went wrong are logged as they come (scrubbed), with repeats collapsed.
    owner: whose label a line is logged under (a feed's, for a feed's run)."""
    label = (owner or sess).label
    seen = {}

    def say(line):
        text = re.sub(r"\S+://\S+", "<source>", line)[-200:]
        n = seen[text] = seen.get(text, 0) + 1
        if n <= 2 or n % 20 == 0:
            log(f"[{label}] ffmpeg: {text}" + (f" (x{n})" if n > 1 else ""))

    def run():
        try:
            for raw in proc.stderr:
                line = raw.decode(errors="replace").rstrip()
                key, sep, value = line.partition("=")
                if sep and key in PROGRESS_KEYS:
                    sess.progress[key] = value
                    sess.progress["at"] = time.time()
                elif line:
                    sess.stderr.append(line)
                    if _WARN_RE.search(line):
                        say(line)
        finally:
            try:
                proc.stderr.close()
            except Exception:
                pass
    threading.Thread(target=run, daemon=True).start()


def note_live_end(sess, proc):
    """A live channel's ffmpeg that quits on its own ends the playlist, and the player stops as
    if the show were over: say so, with ffmpeg's last words, since nothing else would."""
    code = proc.wait()
    if code in (-signal.SIGTERM, -signal.SIGKILL):  # ours: stopped, retired or evicted
        return
    sess.ended = sess.ended or time.time()
    with _sessions_lock:
        still_mine = _sessions.get(sess.sid) is sess
    if still_mine:
        drop_lease(sess.sid)
    time.sleep(0.5)  # the stderr reader's last lines
    last = re.sub(r"\S+://\S+", "<source>", (sess.stderr or ["no output"])[-1])
    log(f"[{sess.label}] live ffmpeg quit (exit {code}) after {time.time() - sess.created:.0f}s: {last[-200:]}")


def filler_due(published, began, now, quiet=math.inf, least=0.0, low=FILL_LOW, patient=0.0, put=0, stale=0.0):
    """Gap filling's rule: how many filler pieces a live playlist needs now. published: where its video
    ends, in seconds on the playlist's own clock (real segments and filler so far). began: (position,
    wall time) the player started at: the start of the first segment it asked for, and when it asked.
    It's taken to play on at the clock's pace from there, so published minus that is what it still
    has in hand; below `low`, pieces make it up. Counting from when the player started, not from when
    segments came, is the point: a provider sends in fits (8 to 11 s behind the clock in normal play,
    2026-12-02), and only a player near its end would notice. The guess runs a little ahead of the
    player (it took a moment to start), so filler comes early rather than late.
    quiet: seconds since the provider's video last came; none before `least`. Apple's player starts
    only 4 s from the newest segment of a channel cut every 4 s, so by the guess it often has less
    than `low` while everything is fine: without this the card flashed up twice in its first 5 s.
    patient (FILL_PATIENT, a phone or a browser), put: the pieces of this gap listed so far. A player
    that waited has stopped at the end of the video, but the guess has it playing on, and would list a
    card as long as the whole wait at once, to be sat through after the video is back. So its pieces
    come at the clock's pace from when the wait ran out, two ahead.
    stale (a TV): the longest its list may go without a new segment, whatever it has in hand: after
    about 12 s of that an AirPlay TV stops asking for the list for good (LIVE_WAIT's comment). From
    then a piece is due every FILL_PIECE s, so the list keeps moving and the TV keeps what it holds."""
    if not began or quiet < max(least, patient) or (patient and put >= 2 + (quiet - patient) // FILL_PIECE):
        return 0
    left = published - (began[0] + now - began[1])
    need = math.ceil((low - left) / FILL_PIECE) if left < low else 0
    if stale and not patient and quiet >= stale:
        need = max(need, 1 + int((quiet - stale) // FILL_PIECE) - put)
    return max(need, 0)


_sessions = {}
_sessions_lock = threading.Lock()
# Not listed doesn't mean not connected. Both guarded by _sessions_lock, and counted (_connected_locked):
_closing = []   # unlisted sessions whose ffmpeg may still be on (retire takes them out)
_starting = []  # sessions whose ffmpeg is being started or replaced: their place is theirs in between
_closed = threading.Condition(_sessions_lock)  # one of either is done
_temp_leases = set()  # active short-lived background leases (warm-*, idx-*), guarded by _sessions_lock
_party_lock = threading.Lock()
_feeds = []
_raw_channels = {}  # live_source_key(url) -> ingest.RawChannel, guarded by _feeds_lock
_direct_slots = set()  # in-flight direct live probes before session registration, guarded by _feeds_lock
_feeds_lock = threading.Lock()


def _on_raw_stop(ch):
    with _feeds_lock:
        if _raw_channels.get(ch.source_key) is ch:
            del _raw_channels[ch.source_key]
    drop_lease(f"feed-{ch.fid}")


def _connected_locked():
    """Every session that may have a provider connection: the listed, and those only on their way in
    or out."""
    return list({id(s): s for s in (*_sessions.values(), *_closing, *_starting)}.values())


def _unlist_locked(s):
    """Nobody can fetch from it any more, and retire (which the caller does next) closes its
    connection. Until then it counts: a provider that allows one doesn't care that it's closing."""
    del _sessions[s.sid]
    _closing.append(s)


def _ending_locked():
    return any(running(s) and not s.local_dvr and _sessions.get(s.sid) is not s for s in (*_closing, *_starting))


def wait_closed(timeout):
    """Waits for the sessions being ended to close their connections."""
    with _sessions_lock:
        _closed.wait_for(lambda: not _ending_locked(), timeout)


def _upstream_count_locked(exclude_sid=None, exclude_slot=None):
    """Count active upstream connections under BOTH _feeds_lock and _sessions_lock (always acquired
    in that order): every non-stopped RawChannel, every in-flight direct live probe slot, plus
    every running session without a RawChannel. When `exclude_sid` is replacing its own session,
    a RawChannel or standalone session used ONLY by `exclude_sid` is excluded so switching
    channels at MAX_SESSIONS succeeds."""
    excl_raw = None
    old = _sessions.get(exclude_sid) if exclude_sid else None
    if old and running(old) and old.fill and old.fill.feed and old.fill.feed.raw:
        cand = old.fill.feed.raw
        # Only free cand's slot if no other running session shares cand.
        others = any(
            s.sid != exclude_sid and running(s) and s.fill and s.fill.feed and s.fill.feed.raw is cand
            for s in _sessions.values()
        ) or any(isinstance(sub, dvr.Recorder) for sub in list(cand.subscribers))  # recorded: it stays open
        if not others:
            excl_raw = cand
    raw_seen = {id(ch) for ch in _raw_channels.values() if not ch.stopped and ch is not excl_raw}
    seen_feeds = set()
    n = len(raw_seen) + sum(1 for tok in _direct_slots if tok != exclude_slot)
    for s in _connected_locked():
        if s is old or s.local_dvr or not running(s):
            continue
        feed = s.fill.feed if s.fill else None
        if feed and feed.raw is not None:
            if id(feed.raw) not in raw_seen and feed.raw is not excl_raw:
                raw_seen.add(id(feed.raw))
                n += 1
        elif feed:
            if id(feed) not in seen_feeds:
                seen_feeds.add(id(feed))
                n += 1
        else:
            n += 1
    return n


def reserve_direct_slot(token, exclude_sid=None):
    """Atomically reserve an upstream slot before a direct live ffprobe/Popen so concurrent
    direct starts cannot exceed MAX_SESSIONS. At the limit whoever's been idle the longest is ended
    for it (a player that was closed without saying so), and this returns once their connection is
    closed."""
    _take_place(lambda: _direct_slots.add(token), exclude_sid)


def _take_place(take, exclude_sid=None, own=None):
    """take() with the locks held and room for one more connection, or TooManyStreamsError. own: the
    session it's for: one that's running has its place already, and nobody's looked at to make room."""
    deadline = time.monotonic() + CLOSE_WAIT
    while True:
        if not (own and running(own)):
            reap_idle_feeds()
        try:
            with _feeds_lock, _sessions_lock:
                claimed = None
                if not (own and running(own)):
                    claimed = _claim_room_locked(exclude_sid, wait=time.monotonic() < deadline)
                take()
            break
        except StillClosing:
            wait_closed(deadline - time.monotonic())
    if claimed:
        tear_down(claimed)


def hold_place(sess):
    """The session's place under MAX_SESSIONS while its ffmpeg is started or replaced, until
    free_place: it counts as running (once) through all of it, so nobody can take the place while
    there's no ffmpeg between the old one and the new."""
    _take_place(lambda: _starting.append(sess), own=sess)


def free_place(sess):
    with _sessions_lock:
        _starting.remove(sess)
        _closed.notify_all()


def release_direct_slot(token):
    if not token:
        return
    with _feeds_lock:
        _direct_slots.discard(token)


def _source(s):
    """What a session's video comes from, the same for all who share it: a RawChannel, a LiveFeed
    with a connection of its own, or the session itself."""
    feed = s.fill.feed if s.fill else None
    return (feed.raw or feed) if feed else s


def _evictable_locked(exclude_sid=None, need=1):
    """The sessions to end for `need` connections to come free (under _feeds_lock and _sessions_lock):
    everyone on a channel, or the one session, those idle the longest first. [] when that many
    can't: someone's still watching the channel, it's being recorded, or being started."""
    now = time.time()
    on = [s for s in _sessions.values() if running(s) and s.sid != exclude_sid and not s.local_dvr]
    idle = [s for s in on if s.hls_dir and now - s.last > IDLE_EVICT]
    out, freed = [], 0
    for s in sorted(idle, key=lambda s: s.last):
        if freed == need:
            break
        if s in out:
            continue
        src = _source(s)
        group = [x for x in on if _source(x) is src]
        # Someone tuning in is on the RawChannel under a name until their session is listed.
        held = any(not isinstance(sub, LiveFeed) for sub in list(getattr(src, "subscribers", ())))
        if isinstance(src, LiveFeed):
            held = any(v.sess not in group and v.sess.sid != exclude_sid for v in list(src.viewers))
        if not held and all(x in idle for x in group):
            out += group
            freed += 1
    return out if freed == need else []


def _claim_room_locked(exclude_sid=None, wait=True):
    """Room for one more connection (under _feeds_lock and _sessions_lock), or TooManyStreamsError
    with nobody touched. At the limit it takes the place of who's idle: their sessions are unlisted
    and their channel marked stopped here, in one step, so nobody can join a channel that's about to
    close (get_or_start_raw waits for it to) and find it gone, or keep it open for the one who
    needed its place. The caller lists what takes the place before letting go of the locks, then
    calls tear_down with what this returns. Who's being ended already comes first: StillClosing,
    unless the caller has waited long enough (wait=False). Those ended here aren't in _closing: the
    place that counts is the caller's, who doesn't connect before tear_down is done.
    Lock order: _feeds_lock, _sessions_lock, then a feed's or a channel's own, one at a time; nothing
    asks for the first two while holding one of those. A film's (VodHls.lock) is the other way
    round: _sessions_lock may be asked for under it (reap_once), so never it under _sessions_lock."""
    used = _upstream_count_locked(exclude_sid=exclude_sid)
    if used < MAX_SESSIONS:
        return [], [], []
    if wait and _ending_locked():
        raise StillClosing(used, MAX_SESSIONS)
    victims = _evictable_locked(exclude_sid, used - MAX_SESSIONS + 1)
    if not victims:
        raise TooManyStreamsError(used, MAX_SESSIONS)
    sources = {id(_source(s)): _source(s) for s in victims}
    raws = [ch for ch in _raw_channels.values() if id(ch) in sources]
    feeds = [f for f in _feeds if id(f) in sources or id(f.raw) in sources]
    for ch in raws:
        with ch.lock:
            ch.stopped = True
    for f in feeds:
        with f.lock:
            f.stopped = True
        _feeds.remove(f)
    for s in victims:
        del _sessions[s.sid]
    return victims, feeds, raws


def tear_down(claimed):
    """Ends what _claim_room_locked took, with no lock held: the provider's connections first, since
    someone's waiting for them to close. It never raises: the place is already someone else's."""
    victims, feeds, raws = claimed
    for ch in raws:
        ch.stop(wait=True)
        with _feeds_lock:
            if _raw_channels.get(ch.source_key) is ch:
                del _raw_channels[ch.source_key]
    for s in victims:
        log(f"[{s.label}] evicted (idle {time.time() - s.last:.0f}s) to make room")
        try:
            retire(s)
        except Exception as e:  # noqa: BLE001
            log(f"[{s.label}] couldn't be ended cleanly ({type(e).__name__})")
    for f in feeds:
        f._cleanup()


def get_or_start_raw(url, subscriber, fid=None, check_limit=False, exclude_sid=None, new=True):
    """Atomically attach to an active/lingering RawChannel for this channel, or start one.
    Coordinates with reaping so a replacement never opens while an old reader for the same channel
    is still closing its socket, and enforces MAX_SESSIONS atomically when `check_limit` is True.
    new=False: only join a channel that's open already (LookupError when it isn't)."""
    skey = live_source_key(url)
    deadline = time.monotonic() + CLOSE_WAIT
    for _ in range(3):
        closing = None
        with _feeds_lock:
            ch = _raw_channels.get(skey)
            if ch is not None:
                if not ch.stopped and ch.attach(subscriber):
                    return ch, True
                closing = ch._thread
        if closing is not None and closing is not threading.current_thread():
            closing.join(timeout=2.0)
            continue

        if not new:
            raise LookupError("channel not open")
        if check_limit:
            reap_idle_feeds(keep_key=skey)

        claimed = None
        ch = None
        ending = False
        with _feeds_lock:
            existing = _raw_channels.get(skey)
            if existing is not None:
                if not existing.stopped and existing.attach(subscriber):
                    return existing, True
                closing = existing._thread
            else:
                if check_limit:
                    try:
                        with _sessions_lock:
                            claimed = _claim_room_locked(exclude_sid, wait=time.monotonic() < deadline)
                    except StillClosing:
                        ending = True
                if not ending:
                    rfid = fid or uuid.uuid4().hex[:8]
                    raw_url = with_lease(url, f"feed-{rfid}")
                    ch = ingest.RawChannel(
                        raw_url, rfid, source_key=skey, timeout=20.0, retry=LIVE_RETRY,
                        linger=FEED_LINGER, ffmpeg=FFMPEG, log_fn=log, on_stop=_on_raw_stop,
                    )
                    ch.attach(subscriber)
                    _raw_channels[skey] = ch  # counted from here on: any room made for it is its own
        if ending:
            wait_closed(deadline - time.monotonic())
            continue
        if closing is not None and closing is not threading.current_thread():
            closing.join(timeout=2.0)
            continue
        if ch is not None:
            if claimed:
                tear_down(claimed)  # before start: never a connection more than the provider allows
            ch.start()
            return ch, False
    raise TooManyStreamsError(MAX_SESSIONS, MAX_SESSIONS)


def running(sess):
    # A LiveFill between runs is still on: it's about to try the provider again.
    return sess.relaying or sess in _starting or bool(sess.local_dvr) or bool(sess.fill and not sess.fill.stopped and not sess.ended) or (
        bool(sess.proc) and sess.proc.poll() is None)


def active_count():
    """Active upstream streams under _sessions_lock: viewers sharing one LiveFeed or RawChannel
    count as one upstream connection."""
    seen, n = set(), 0
    for s in _connected_locked():
        if s.local_dvr or not running(s):
            continue
        feed = s.fill.feed if s.fill else None
        if feed:
            key = id(feed.raw) if feed.raw else id(feed)
            if key not in seen:
                seen.add(key)
                n += 1
        else:
            n += 1
    return n


def active_leases():
    """Sorted list of live lease IDs for /sessions reconciliation: every non-stopped RawChannel
    and standalone LiveFeed (active or lingering), every running non-feed session, and active
    background leases (warm/index)."""
    leases = set()
    with _feeds_lock:
        for ch in _raw_channels.values():
            if not ch.stopped:
                leases.add(f"feed-{ch.fid}")
        for f in _feeds:
            if not f.stopped and f.raw is None:
                leases.add(f"feed-{f.fid}")
    with _sessions_lock:
        for s in _connected_locked():
            if running(s) and not s.local_dvr and not (s.fill and s.fill.feed):
                leases.add(s.sid)
        leases.update(_temp_leases)
    return sorted(leases)


def reap_idle_feeds(force=False, keep_key=None):
    """Stop lingering LiveFeeds with no viewers and then lingering RawChannels with no subscribers
    (immediately when opening a different stream, or force=True on shutdown). Lock order is always
    _feeds_lock -> feed.lock / raw.lock. Victim RawChannels stay marked stopped in _raw_channels
    until their socket closes so a replacement waits for clean teardown."""
    victim = []
    with _feeds_lock:
        kept = []
        for f in _feeds:
            with f.lock:
                if force or (not f.viewers and not f.stopped and f.source_key != keep_key):
                    f.stopped = True
                    victim.append(f)
                else:
                    kept.append(f)
        _feeds[:] = kept
    for f in victim:
        f._cleanup()
    raw_victims = []
    with _feeds_lock:
        for skey, ch in list(_raw_channels.items()):
            with ch.lock:
                if force or (not ch.subscribers and not ch.stopped and skey != keep_key):
                    ch.stopped = True
                    raw_victims.append(ch)
    for ch in raw_victims:
        ch.stop(wait=True)
        with _feeds_lock:
            if _raw_channels.get(ch.source_key) is ch:
                del _raw_channels[ch.source_key]


def stop_proc(proc, now=False):
    """now: kill it rather than let it finish up, for output nobody will use. A paced ffmpeg is
    stuck writing to a pipe nobody's reading, so asking it to quit took ~2 s of every seek."""
    if proc.poll() is None and now:
        proc.kill()
        proc.wait()
    elif proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def remove_file(path):
    try:
        os.remove(path)
    except (FileNotFoundError, TypeError):
        pass


def retire(sess, drop=True):
    sess.relaying = False  # a /file relay stops
    up = sess.upstream
    if up:  # at once: a read that's waiting on the source would keep its connection
        try:
            up.fp.raw._sock.shutdown(socket.SHUT_RDWR)
        except (AttributeError, OSError):
            pass
    if sess.asked:
        log(f"[{sess.label}] last asked for segment {sess.asked[0]} at {time.strftime('%H:%M:%S', time.localtime(sess.asked[1]))}")
    try:
        if sess.vod:
            sess.vod.close()
        if sess.fill:
            sess.fill.stop()
        if sess.proc:
            stop_proc(sess.proc, now=True)
    finally:
        with _sessions_lock:  # its connection's closed: the place is free before its files are gone
            if sess in _closing:
                _closing.remove(sess)
                _closed.notify_all()
    remove_file(sess.vtt)
    if sess.hls_dir and not sess.keep_files:
        shutil.rmtree(sess.hls_dir, ignore_errors=True)
    if drop and not sess.local_dvr and not (sess.fill and sess.fill.feed):
        drop_lease(sess.sid)


def take_session(sid):
    """The session a player's sid stands for, no longer listed: its own, or the recording it's
    playing (which has a sid of its own, dvr_play). The caller retires it."""
    with _sessions_lock:
        if sid and sid not in _sessions:
            sid = next((x.sid for x in _sessions.values() if x.dvr_for == sid), sid)
        s = _sessions.get(sid)
        if s:
            _unlist_locked(s)
        return s


def holdable(s):
    """Can /keep hold it? A film (made on demand) or a recording: paused, it costs only disk."""
    return s.vod is not None or bool(s.local_dvr)


def _dir_bytes(path):
    n = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    n += e.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return n


def reap_once(now=None):
    """One pass of the reaper (now: a test's clock)."""
    clock = time.time if now is None else lambda: now
    now = clock()
    with _sessions_lock:
        dead = []
        for s in _sessions.values():
            if s.hls_dir:
                held = (holdable(s) and s.held > 0 and now - s.held <= HLS_IDLE
                        and now - s.last <= HLS_HOLD_MAX)
                if now - s.last > HLS_IDLE and not held:
                    dead.append(s)
            elif s.ended and now - s.ended > 300:
                dead.append(s)
        for s in dead:
            _unlist_locked(s)
        idle = [s for s in _sessions.values() if s.vod and now - s.last > VOD_LET_GO]
    for s in dead:
        retire(s)
    # Paused or gone without saying so: a paused ffmpeg still holds a provider connection.
    # The segments stay; the next request starts it again. Killed, not asked to finish: asked,
    # ffmpeg closes the segment it's in the middle of and lists it, cut short (about a second
    # of picture missing and a little less of sound). Safari fetches a couple of minutes at a
    # time with more than VOD_LET_GO between, so it met one of those at every start again: a
    # freeze, then the sound out of step with the picture.
    # Asked again once nothing can start or stop it: it may be playing again by now, or ended.
    def still_idle(s):
        with _sessions_lock:
            return _sessions.get(s.sid) is s and clock() - s.last > VOD_LET_GO
    for s in idle:
        s.vod.let_go(lambda s=s: still_idle(s))
    if HLS_IDLE_MAX_BYTES > 0:
        trim_idle(clock)


def trim_idle(clock):
    """Ends the films left idle the longest until what the rest have on disk fits HLS_IDLE_MAX_BYTES.
    Not running isn't enough to be idle: back from a pause, a film plays minutes of made segments
    before its ffmpeg starts again. So it's also VOD_LET_GO since anyone fetched from it."""
    def is_idle(s):
        return (s.vod is not None and not running(s) and not s.keep_files and bool(s.hls_dir)
                and clock() - s.last > VOD_LET_GO)
    with _sessions_lock:
        idle = sorted((s for s in _sessions.values() if is_idle(s)), key=lambda s: (s.last, s.held))
    sizes = [_dir_bytes(s.hls_dir) for s in idle]
    total = sum(sizes)
    for s, size in zip(idle, sizes):
        if total <= HLS_IDLE_MAX_BYTES:
            break
        total -= size  # it goes, or it's no longer one of the idle
        with _sessions_lock:
            if _sessions.get(s.sid) is not s or not is_idle(s):
                continue
            _unlist_locked(s)
        log(f"[{s.label}] ended (idle {clock() - s.last:.0f}s): idle films over {HLS_IDLE_MAX_BYTES / 1024 ** 3:.1f} GB "
            f"on disk, its {size / 1024 ** 3:.1f} GB freed")
        retire(s)


def reaper():
    """Forget finished sessions after a while (their /session and /subs stay readable briefly).

    HLS sessions live until nobody has fetched from them for HLS_IDLE seconds, or a paused TV's
    until nobody has asked to keep it either (/keep).
    """
    while True:
        time.sleep(30)
        reap_once()


@atexit.register
def stop_all():
    with _sessions_lock:
        sessions = list(_sessions.values())
    for s in sessions:
        retire(s)
    recordings.shutdown()
    reap_idle_feeds(force=True)


def vod_flow():
    """Pause/resume VOD producers so they stay about VOD_AHEAD segments ahead."""
    while True:
        time.sleep(0.5)
        with _sessions_lock:
            vods = [s.vod for s in _sessions.values() if s.vod]
        for v in vods:
            check_pending(v.sess)
            try:
                v.flow()
            except Exception as e:
                log(f"vod flow: {e}")


def video_pts(buf, last=False):
    """PTS (seconds) of the first (or last) video PES in a packet-aligned MPEG-TS buffer."""
    starts = range(0, len(buf) - 187, 188)
    for i in (reversed(starts) if last else starts):
        p = buf[i:i + 188]
        if p[0] != 0x47:
            return None
        if not p[1] & 0x40:  # payload_unit_start
            continue
        afc = (p[3] >> 4) & 3
        off = 4 + (1 + p[4] if afc & 2 else 0)
        if not afc & 1 or off + 14 > 188:
            continue
        pes = p[off:]
        if pes[:3] != b"\x00\x00\x01" or not 0xE0 <= pes[3] <= 0xEF or not pes[7] & 0x80:
            continue
        b = pes[9:14]
        pts = ((b[0] >> 1) & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1
        return pts / 90000.0
    return None


class Pacer:
    """Holds output to PACE_AHEAD seconds of media ahead of wall-clock time.

    Done here rather than with ffmpeg's -readrate, which stops pacing once a
    sparse subtitle stream runs dry.
    """

    def __init__(self, start, gone=lambda: False):
        self.start = start
        self.gone = gone
        self.t0 = time.monotonic()
        self.carry = b""

    def feed(self, chunk):
        data = self.carry + chunk
        cut = len(data) - len(data) % 188
        self.carry = data[cut:]
        pts = video_pts(data[:cut], last=True)
        if pts is not None:
            ahead = (pts - self.start) - (time.monotonic() - self.t0) - PACE_AHEAD
            # Wait in small steps so a viewer who left is noticed now, not ~30s later.
            while ahead > 0:
                time.sleep(min(0.5, ahead))
                ahead -= 0.5
                if self.gone():
                    raise BrokenPipeError("client went away")


GPU_INPUT = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]  # decoded pictures stay on the card


def on_gpu(video, vmode):
    """Can the card do all of this conversion (warm_gpu)? Then no picture goes to the CPU and back."""
    return bool(video) and vmode == "transcode" and ENCODER == "nvenc" and video["codec"] in GPU_READS \
        and video.get("pix_fmt") in ("yuv420p", "yuv420p10le")


def input_args(url, t, vmode, video=None, pace=False, piped=False, live=False, reconnect=True):
    """piped: the source comes on stdin (feed_jump), already at t, so there's no seek.
    reconnect=False: a live channel's dropped connection ends ffmpeg (LiveFill starts the next)."""
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-progress", "pipe:2", "-stats_period", "1"]
    if piped:
        cmd += ["-protocol_whitelist", "pipe"]
    else:
        cmd += ["-nostdin", "-protocol_whitelist", PROTOCOLS, "-rw_timeout", "20000000",
                "-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "10"]
        if live and reconnect:
            # -reconnect alone doesn't cover a live channel: it isn't seekable, and the provider
            # closing it looks like the end of the file. ffmpeg then ended the playlist and an
            # AirPlay TV said the game "played to the end", every 13 to 16 min (2026-11-30).
            cmd += ["-reconnect_streamed", "1", "-reconnect_at_eof", "1"]
    if pace:
        cmd += ["-readrate", "1", "-readrate_initial_burst", str(int(PACE_AHEAD) or 30)]
    if vmode == "transcode" and ENCODER == "nvenc":
        if on_gpu(video, vmode):
            cmd += GPU_INPUT
        elif not video or video["codec"] != "av1":
            # Not AV1: asked for the card, ffmpeg takes a decoder that has no other way, and on a
            # card without AV1 (before the RTX 30s) nothing comes out at all.
            cmd += ["-hwaccel", "cuda"]
    # -copyts keeps the source's timestamps so we can report where the stream
    # really starts (the keyframe at/before t) and subtitle cues line up with it.
    cmd += ["-copyts", "-noaccurate_seek"]
    if t > 0 and not piped:
        cmd += ["-ss", f"{t:.3f}"]
    if piped and live:
        # Match LIVE_PROBE_BYTES (1.5 MB) / 2 s so every stream ffprobe saw is analyzed without
        # making ffmpeg wait 5 s on low-bitrate channels.
        cmd += ["-probesize", str(LIVE_PROBE_BYTES), "-analyzeduration", "2000000", "-f", "mpegts"]
    return cmd + ["-i", "pipe:0" if piped else url, "-map_chapters", "-1", "-map_metadata", "-1"]


def jump_to(url, t, within=0.0):
    """(MKV header, byte offset of the cluster opened by the last keyframe at or before t, if
    that's no more than `within` s before t), when the keyframe index has them: a seek then
    needs one range request instead of ffmpeg's search. (keyframe time, header, offset) or None."""
    key = strip_lease(url)
    with _index_lock:
        jumps = _jumps.get(key)
    k = max((a for a in jumps["at"] if a <= t + 1e-6), default=None) if jumps else None
    if k is None or t - k > within:
        return None
    return k, jumps["head"], jumps["at"][k]


def feed_jump(proc, url, head, offset, tag=""):
    """Writes an MKV to ffmpeg's stdin: the file's header, then the file from offset on.

    Why: ffmpeg opening a remote MKV at a time makes about six range requests (header, the
    index at the end, back, the spot), each through the provider's redirects. That was ~2.7 s
    of every seek; this is one request. When the connection drops (a provider closes one that
    sat while ffmpeg was paused, and its file links only last a minute or two), it asks `url`
    again from the byte it got to, so it goes through the redirects afresh. Each time is logged
    (tag: whose): what a player sees as a stall is otherwise a guess afterwards."""
    pos, fails = offset, 0
    try:
        proc.stdin.write(head)
        while fails < 5 and proc.poll() is None:
            try:
                req = urllib.request.Request(url, headers={"Range": f"bytes={pos}-", "User-Agent": keyframes.UA})
                r = urllib.request.urlopen(req, timeout=20)
            except (OSError, http.client.HTTPException) as e:
                fails += 1
                log(f"{tag}source didn't answer ({type(e).__name__}), try {fails}")
                time.sleep(2 * fails)
                continue
            with r:
                if r.status != 206:
                    return  # no ranges after all: ffmpeg gets an end, the run is restarted
                size = int((r.headers.get("Content-Range") or "/0").rsplit("/", 1)[1] or 0)
                while True:
                    why = "closed"
                    try:
                        chunk = r.read(1 << 16)
                    except (OSError, http.client.HTTPException) as e:
                        chunk, why = b"", type(e).__name__
                    if not chunk:
                        if pos >= size:
                            return  # the end of the file
                        fails += 1  # dropped (a short read comes back empty, not as an error)
                        if proc.poll() is None:
                            log(f"{tag}source dropped {(pos - offset) >> 20} MB in ({why}), asking again")
                        break
                    proc.stdin.write(chunk)
                    pos += len(chunk)
                    fails = 0
    except (BrokenPipeError, ValueError):
        pass  # ffmpeg stopped (a seek elsewhere, the viewer left)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass


_hdr_tables = {}  # HDR transfer -> its .cube file, None where this ffmpeg can't make one


def hdr_table(transfer):
    """HDR's colours looked up in a table (ffmpeg's lut3d) instead of worked out for every pixel: that
    was too slow for 60 fps, even with a GPU beside it. ffmpeg makes the table itself, once (0.1 s),
    by mapping a picture of every colour, 36 steps of each. peak=10: films are graded for 1000 nits."""
    if transfer not in _hdr_tables:
        path = os.path.join(WORK_DIR, f"{transfer}.cube")
        try:
            raw = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "haldclutsrc=level=6", "-frames:v", "1", "-vf",
                                  f"format=gbrp16le,setparams=range=pc:color_primaries=bt2020:color_trc={transfer}:colorspace=gbr,"
                                  "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0:peak=10,"
                                  "zscale=t=bt709,format=gbrp16le,format=rgb48le", "-f", "rawvideo", "pipe:1"],
                                 capture_output=True, timeout=20, check=True).stdout
            rows = [f"{r / 65535:.5f} {g / 65535:.5f} {b / 65535:.5f}\n" for r, g, b in struct.iter_unpack("<3H", raw)]
            if len(rows) != 36 ** 3:
                raise ValueError(f"{len(rows)} colours")
            part = f"{path}.{threading.get_ident()}"
            with open(part, "w") as f:
                f.writelines(["LUT_3D_SIZE 36\n"] + rows)
            os.replace(part, path)
        except (OSError, ValueError, struct.error, subprocess.SubprocessError) as e:
            log(f"no HDR table, HDR is converted pale: {type(e).__name__}")
            path = None
        _hdr_tables[transfer] = path
    return _hdr_tables[transfer]


def video_args(video, vmode, gpu=None):
    """gpu: whether the pictures are on the card (input_args); None works it out."""
    cmd = ["-map", f"0:{video['stream']}"]
    if vmode == "copy":
        return cmd + ["-c:v", "copy"]
    gpu = on_gpu(video, vmode) if gpu is None else gpu
    # HDR in ordinary colours, or it looks washed out. Not 4K at 60 fps with only a CPU: a six-core
    # one can't keep up with that (0.85x), and pale is better than stopping.
    heavy = not gpu and (video.get("height") or 0) > 1080 and (video.get("fps") or 0) > 30
    hdr = video.get("transfer") in ("smpte2084", "arib-std-b67") and not heavy and hdr_table(video["transfer"])
    # Interlaced (1080i channels): one picture from each pair of fields, or movement shows as combs.
    vf = [("bwdif_cuda" if gpu else "bwdif") + "=mode=send_frame:deint=interlaced"] if video.get("interlaced") else []
    if gpu:
        vf.append(f"scale_cuda=-2:'min(ih,1080)':format={'p010le' if hdr else 'yuv420p'}")
        if hdr:  # the card has no such table: the CPU does it, on the small picture
            vf.append("hwdownload,format=p010le")
    else:
        vf.append("scale=-2:'min(ih,1080)'")
    if hdr:
        vf += ["scale=in_color_matrix=bt2020:in_range=tv", "format=gbrp10le", f"lut3d=file={hdr}:interp=tetrahedral",
               "scale=out_color_matrix=bt709:out_range=tv", "format=yuv420p",
               "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"]
    elif not gpu:
        vf.append("format=yuv420p")
    cmd += ["-vf", ",".join(vf), "-g", "48"]
    if ENCODER == "nvenc":
        # forced-idr: a keyframe asked for (-force_key_frames) is one a segment can start on.
        return cmd + ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-forced-idr", "1",
                      "-b:v", "0", "-maxrate", "12M", "-bufsize", "24M", "-profile:v", "high"]
    return cmd + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                  "-maxrate", "12M", "-bufsize", "24M", "-profile:v", "high"]


def subtitle_args(info, sub_idx, vtt_path):
    sub = info["subtitles"][sub_idx]
    return ["-map", f"0:{sub['stream']}", "-c:s", "webvtt", "-flush_packets", "1",
            "-f", "webvtt", vtt_path]


def build_cmd(url, info, t, audio_idx, sub_idx, hevc_ok, vtt_path, fmt, fx=None, piped=False):
    video = info["video"]
    vmode = video_plan(video, hevc_ok)
    cmd = input_args(url, t, vmode, video, piped=piped, live=not info.get("duration"))
    # An MP4 of something with an end, from its start (a download, a film), is timed by ffmpeg: a
    # rewind's broadcast clock jumps, and kept (-copyts) it made a 24 s clip say 2 h, stopped
    # in the first second. Its header waits for packets (delay_moov) so the AAC's description,
    # which only arrives with them (aac_adtstoasc), gets in. Not partway (t > 0): without
    # -copyts, converted video then starts seconds after the sound.
    whole = fmt == "mp4" and bool(info.get("duration")) and t <= 0
    if whole:
        cmd.remove("-copyts")
    if video:
        cmd += video_args(video, vmode)

    track = info["audio"][audio_idx] if info["audio"] else None
    if track:
        cmd += ["-map", f"0:{track['stream']}"]
        if fx:
            cmd += fx_args(fx)
        elif audio_plan(track) == "copy":
            cmd += ["-c:a", "copy"]
            if fmt == "mp4":
                # Live channels (MPEG-TS) carry AAC in ADTS frames, which MP4 can't hold:
                # without this, casting a live channel stops after its first frame.
                cmd += ["-bsf:a", "aac_adtstoasc"]
        else:
            cmd += ["-c:a", "aac", "-b:a", AUDIO_BITRATE, "-ac", AUDIO_CHANNELS]

    cmd += ["-sn", "-dn", "-max_muxing_queue_size", "4096"]
    if fmt == "mp4":
        # Progressive fragmented MP4 for cast receivers; they expect time to start at 0.
        cmd += ["-avoid_negative_ts", "make_zero", "-f", "mp4",
                "-movflags", "frag_keyframe+empty_moov+default_base_moof" + ("+delay_moov" if whole else ""), "pipe:1"]
        return cmd, vmode, track
    # muxdelay/muxpreload 0: the first video PTS in the output is the real start time.
    cmd += ["-flush_packets", "1", "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", "pipe:1"]

    if sub_idx is not None:
        cmd += subtitle_args(info, sub_idx, vtt_path)
    return cmd, vmode, track


def pick_tracks(q, info):
    """t, audio index and subtitle index from the query, defaulted/validated against info."""
    t = max(0.0, float((q.get("t") or ["0"])[0]))
    audio_idx = int((q.get("audio") or ["-1"])[0])
    sub_raw = (q.get("sub") or [""])[0]
    sub_idx = int(sub_raw) if sub_raw not in ("", "-1") else None
    if not 0 <= audio_idx < len(info["audio"]):
        audio_idx = default_audio(info)
    if sub_idx is not None and not (0 <= sub_idx < len(info["subtitles"])
                                    and info["subtitles"][sub_idx]["text"]):
        sub_idx = None
    return t, audio_idx, sub_idx


def first_segment(playlist):
    try:
        with open(playlist, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return None
    for i, line in enumerate(lines):
        if line.startswith("#EXTINF") and i + 1 < len(lines) and not lines[i + 1].startswith("#"):
            return lines[i + 1].strip()
    return None


def segments_listed(playlist):
    """How many segments a media playlist lists (0 when it isn't there yet)."""
    try:
        with open(playlist, encoding="utf-8") as f:
            return sum(1 for line in f if line.startswith("#EXTINF"))
    except FileNotFoundError:
        return 0


def hls_audio(track, aac_only=False, fx=None):
    """Apple devices play E-AC-3 natively, so surround E-AC-3 is kept; everything else
    becomes AAC, or E-AC-3 when there are more than two channels to keep surround.
    aac_only: for players that can't decode Dolby (hls.js in Chrome/Firefox).
    fx: audio effects, always stereo AAC (surround is given up while they're on)."""
    if fx:
        return "aac+fx", fx_args(fx)
    if aac_only:
        if track["codec"] in COPY_AUDIO:
            return "copy", ["-c:a", "copy"]
        return "aac", ["-c:a", "aac", "-b:a", AUDIO_BITRATE, "-ac", AUDIO_CHANNELS]
    surround = (track.get("channels") or 2) > 2
    if track["codec"] in APPLE_AUDIO and (track["codec"] != "eac3" or surround):
        return "copy", ["-c:a", "copy"]
    if surround:
        return "eac3", ["-c:a", "eac3", "-b:a", "640k"]
    return "aac", ["-c:a", "aac", "-b:a", AUDIO_BITRATE, "-ac", "2"]


def build_hls_cmd(url, info, t, audio_idx, sub_idx, hevc_ok, out_dir, live, aac_only=False, fx=None, ts=False, run=None, piped=False, record=None):
    """run: a live channel's run k for LiveFill: no reconnect of ffmpeg's own, and a list of the run's
    own (r{k}.m3u8, r{k}_00000.ts, init{k}.mp4) that LiveFill renames into index.m3u8.
    piped: live raw MPEG-TS arrives on stdin from a shared RawChannel (no provider URL in ffmpeg).
    record: "ts" or "fmp4", a recording's run (dvr.py): its segments in that, the video always
    copied, and its list keeps every one of them."""
    video = info["video"]
    vmode = "copy" if record and video else video_plan(video, hevc_ok)
    # Paced like /stream so a paused or abandoned session doesn't pull the whole movie.
    cmd = input_args(url, t, vmode, video, pace=PACE_AHEAD > 0 and not live, piped=piped, live=live, reconnect=run is None)
    # Apple requires fMP4 segments for HEVC; MPEG-TS everywhere else (its first PTS
    # gives us the exact start time). Not live H.264 in fMP4: tried 2026-11-11, and in Safari on
    # an iPhone no H.264 channel started (the sound arriving switches the phone's audio hardware,
    # Safari's player resets and reloads the first segment, over and over). The simulator, the
    # Mac and AVPlayer in the app all played it, so check a change here on a real iPhone in Safari.
    # HEVC channels still do that there: their sound needs a playlist of its own.
    fmp4 = bool(video) and vmode == "copy" and video["codec"] == "hevc" and not ts  # ts: a Roku's (/hls/start)
    if record:
        fmp4 = record == "fmp4"
    if video:
        cmd += video_args(video, vmode) + (["-tag:v", "hvc1"] if fmp4 and video["codec"] == "hevc" else [])
        # (h264 only: in HEVC unit type 9 is a picture, and in the MPEG-2 a recording copies, a slice of one)
        if vmode == "copy" and not fmp4 and video["codec"] == "h264":
            # Every picture starts with one access unit delimiter, ffmpeg's own: its MPEG-TS muxer
            # writes one once the stream's are taken out. DAZN's encoder writes each keyframe as
            # SPS, PPS, delimiter (the delimiter has to come first), and Apple's MPEG-TS reader then
            # can't find the keyframe: on an iPhone, sound alone for 6.8 s and most frames dropped,
            # 0.3 s and none dropped with this. Channels that had it right come out as they were.
            # dump_extra: SPS and PPS again in front of every keyframe that comes without them. ABC and
            # DAZN send extra keyframes at scene cuts with neither, a segment is cut at every keyframe,
            # and one that starts there couldn't be decoded by itself: Apple's player played on, a
            # Chromecast stuck at that segment and then gave up (error 100, an onn box, 2026-12-04:
            # ABC four runs of four, DAZN at 1.7 s; with this 73 s and 58 s). Keyframes that have
            # them aren't touched (the recordings: 8 packets of ABC, 5 of DAZN, none of the others).
            cmd += ["-bsf:v", "filter_units=remove_types=9,dump_extra=freq=keyframe"]
    track = info["audio"][audio_idx] if info["audio"] else None
    amode = None
    if track:
        amode, args = hls_audio(track, aac_only, fx)
        cmd += ["-map", f"0:{track['stream']}"] + args
        if fmp4 and amode == "copy" and track["codec"] == "aac":
            # A live channel's AAC comes in ADTS frames, which MP4 can't hold: without this the
            # muxer gives up after the first packet (a 4K HEVC channel played only its sound).
            cmd += ["-bsf:a", "aac_adtstoasc"]
    # A live channel in MPEG-TS gets a segment per keyframe (LIVE_SEGMENT), and a list twice as
    # long so it still holds about 40 s. Apple's player won't start on what 4 s cuts made of some
    # channels: DAZN (a keyframe every 1.92 s) came out 5.76 s then 3.84 s, and an iPhone showed its
    # first picture and froze 6 s; cut at every keyframe it plays in 0.4 s, as ABC and others do.
    short = live and not fmp4
    cmd += ["-sn", "-dn", "-max_muxing_queue_size", "4096", "-muxdelay", "0", "-muxpreload", "0",
            "-f", "hls", "-hls_time", LIVE_SEGMENT if short else "4",
            "-hls_flags", "independent_segments+temp_file" + ("+delete_segments" if live and run is None else ""),
            "-hls_list_size", ("20" if short else "10") if live and not record else "0"]
    if not live:
        cmd += ["-hls_playlist_type", "event"]
    seg, init, index = "seg%05d", "init.mp4", "index.m3u8"
    if run is not None:
        seg, init, index = f"r{run}_%05d", f"init{run or ''}.mp4", f"r{run}.m3u8"
        if record:
            init = f"init{run}.mp4"
    if fmp4 and record:
        # The segments' own times say where they are (as build_vod_cmd's do, for the same reasons), not
        # an edit list in the header: that one waited out the channel's whole clock (33 minutes of
        # nothing, on 2026-12-25). Without avoid_negative_ts=disabled the first segment's times are wrong.
        cmd += ["-output_ts_offset", str(FMP4_OFFSET),
                "-hls_segment_options", "movflags=+frag_discont:use_editlist=0:avoid_negative_ts=disabled"]
    if fmp4:
        cmd += ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", init,
                "-hls_segment_filename", os.path.join(out_dir, seg + ".m4s")]
    else:
        cmd += ["-hls_segment_type", "mpegts", "-hls_segment_filename", os.path.join(out_dir, seg + ".ts")]
    cmd.append(os.path.join(out_dir, index))
    if sub_idx is not None:
        cmd += subtitle_args(info, sub_idx, os.path.join(out_dir, "subs.vtt"))
    return cmd, vmode, track, amode, fmp4


def build_vod_cmd(url, info, segs, j, audio_idx, sub_idx, hevc_ok, out_dir, tag, aac_only=False, fx=None, piped=False, ts=False):
    """One ffmpeg writing segments j, j+1, ... cut exactly at the planned keyframes.
    piped: the source comes on stdin from keyframe j (feed_jump). ts: MPEG-TS even for copied
    video (a Roku's, /hls/start)."""
    video = info["video"]
    vmode = video_plan(video, hevc_ok)
    fmp4 = vod_fmp4(video, vmode) and not ts
    # Seeking just past keyframe j lands on it (input seeks go to the keyframe at/before t).
    # ffmpeg seeks an MKV with B-frames 3/23 s earlier than asked (its guess at the decode
    # delay), which lands on the keyframe before and puts every segment one slot early.
    lead = 0.05 + (3 / 23 if "matroska" in (info.get("container") or "") else 0)
    cmd = input_args(url, segs[j][0] + lead if j else 0.0, vmode, video, piped=piped)
    # The segment muxer measures split times from the start of its output (keyframe j);
    # forced keyframes (when transcoding) use the source timeline (-copyts).
    start = segs[j][0]
    bounds = ",".join(f"{a - start:.6f}" for a, _ in segs[j + 1:])
    if video:
        cmd += video_args(video, vmode) + (["-tag:v", "hvc1"] if fmp4 and video["codec"] == "hevc" else [])
        if vmode != "copy" and len(segs) > j + 1:
            cmd += ["-force_key_frames", ",".join(f"{a:.6f}" for a, _ in segs[j + 1:])]
    track = info["audio"][audio_idx] if info["audio"] else None
    amode = None
    if track:
        amode, args = hls_audio(track, aac_only, fx)
        cmd += ["-map", f"0:{track['stream']}"] + args
    cmd += ["-sn", "-dn", "-max_muxing_queue_size", "4096", "-f", "segment"]
    if fmp4:
        # Copied video (vod_fmp4). Each segment comes out as its own small fMP4
        # (header + one fragment per keyframe); VodHls serves the header once as init.mp4 and
        # the rest as .m4s. What makes every run's fragments fit that one header (as the iPhone
        # app's converter does): no edit list, the fragment times (tfdt) taken from the packets
        # (frag_discont, -copyts), and a fixed offset so the first frames' decode times, a little
        # before 0 with B-frames, are never negative.
        cmd += ["-output_ts_offset", str(FMP4_OFFSET), "-segment_format", "mp4", "-segment_format_options",
                "movflags=frag_keyframe+empty_moov+delay_moov+default_base_moof+frag_discont+skip_trailer"
                ":use_editlist=0:avoid_negative_ts=disabled"]
    else:
        # Each segment is its own MPEG-TS file, so continuity counters restart; flag that as an
        # expected discontinuity or demuxers mark each segment's last frame corrupt.
        cmd += ["-segment_format", "mpegts", "-segment_format_options", "mpegts_flags=+initial_discontinuity"]
    if bounds:
        cmd += ["-segment_times", bounds, "-segment_time_delta", "0.05"]
    cmd += ["-segment_start_number", str(j), "-reset_timestamps", "0",
            "-segment_list", os.path.join(out_dir, f"r{tag:03d}.csv"), "-segment_list_type", "csv",
            "-segment_list_flags", "+live", os.path.join(out_dir, f"r{tag:03d}_%05d.{'mp4' if fmp4 else 'ts'}")]
    # Every text subtitle track, each to its own WebVTT next to the video (tiny, from the same
    # read): the playlist offers them all as subtitle tracks, so switching is the player's.
    for k in text_subs(info):
        cmd += subtitle_args(info, k, os.path.join(out_dir, f"subs_{tag:03d}_{k}.vtt"))
    return cmd, vmode, track, amode


def vod_fmp4(video, vmode):
    """Video copied as is goes in fMP4 segments. Apple refuses HEVC in MPEG-TS, and in MPEG-TS it
    only starts H.264 on an IDR frame: many encodes (Dexter: Resurrection) start each GOP on a plain
    I-frame with a recovery point, which the MKV calls a keyframe, and have no IDR for minutes, so
    the sound played alone for 10 s or more after a start or a jump. MP4 marks that I-frame as a
    place to start, and the picture comes with the sound. Our own H.264 (transcoded) stays MPEG-TS."""
    return bool(video) and vmode == "copy"


def mp4_boxes(data):
    """(type, start, end) of the top-level boxes in an MP4."""
    out, i = [], 0
    while i + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        if size == 1:
            size = struct.unpack(">Q", data[i + 8:i + 16])[0]
        elif size == 0:
            size = len(data) - i
        if size < 8:
            break
        out.append((kind.decode("latin-1"), i, i + size))
        i += size
    return out


def mp4_split(data):
    """An fMP4 segment's header (ftyp + moov) and its fragments (moof + mdat)."""
    boxes = mp4_boxes(data)
    cut = next((a for kind, a, _ in boxes if kind == "moof"), len(data))
    return data[:cut], data[cut:]


def mp4_tracks(header):
    """The header without mvhd, whose timescale differs on a run's first segment and doesn't
    matter here: two runs' segments fit one init.mp4 when these are the same."""
    moov = next(((a, b) for kind, a, b in mp4_boxes(header) if kind == "moov"), None)
    if not moov:
        return header
    inner = header[moov[0] + 8:moov[1]]
    return b"".join(inner[a:b] for kind, a, b in mp4_boxes(inner) if kind != "mvhd")


# Sound and picture as two streams, from ffmpeg's one. Safari on an iPhone or iPad never starts a
# live fMP4 playlist that has both in each segment: the sound arriving resets its player, which
# reloads the first segment, about ten times a second for as long as you wait (2026-11-14: every
# channel tried, 100 requests each). The same segments as a video playlist and a sound playlist
# behind a main one play at once there (a 4K HDR channel in 0.6 s), and that's how Apple asks for
# them (HLS authoring specification 9.5). ffmpeg can write the two itself (-var_stream_map), but it
# cuts the sound on its own clock; one muxed stream taken apart here gives two whose segments are
# the same, and leaves the muxed playlist as it was for the players that play it (the apps, Safari
# on a Mac, and HDR where a main playlist is refused). What ffmpeg's fragments look like is all
# this reads: offsets counted from the moof (default-base-is-moof), a data offset in every run.
SPLIT_NAME = re.compile(r"main\.m3u8|[va]\.m3u8|[va]_(?:init\w*\.mp4|seg\d+\.m4s)")


def mp4_inside(data, a=0, b=None):
    """(type, start, body start, end) of the boxes in data[a:b]."""
    b = len(data) if b is None else b
    out = []
    while a + 8 <= b:
        size, kind = struct.unpack_from(">I4s", data, a)
        head = 8
        if size == 1:
            size, head = struct.unpack_from(">Q", data, a + 8)[0], 16
        elif size == 0:
            size = b - a
        if size < head or a + size > b:
            break
        out.append((kind.decode("latin-1"), a, a + head, a + size))
        a += size
    return out


def mp4_box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, kind.encode("latin-1")) + body


def mp4_child(data, parent, kind):
    return next((x for x in mp4_inside(data, parent[2], parent[3]) if x[0] == kind), None)


def mp4_traks(header):
    """[(track id, the trak box)] of an fMP4 header."""
    moov = next(x for x in mp4_inside(header) if x[0] == "moov")
    out = []
    for trak in (x for x in mp4_inside(header, moov[2], moov[3]) if x[0] == "trak"):
        tkhd = mp4_child(header, trak, "tkhd")
        out.append((struct.unpack_from(">I", header, tkhd[2] + (20 if header[tkhd[2]] == 1 else 12))[0], trak))
    return out


def mp4_track(header, kind):
    """The id of the header's first video ("vide") or sound ("soun") track, or None."""
    for tid, trak in mp4_traks(header):
        hdlr = mp4_child(header, mp4_child(header, trak, "mdia"), "hdlr")
        if header[hdlr[2] + 8:hdlr[2] + 12] == kind.encode():
            return tid
    return None


def one_track_header(header, tid):
    """An fMP4 header with only track tid in it."""
    out = []
    for kind, a, body, b in mp4_inside(header):
        if kind != "moov":
            out.append(header[a:b])
            continue
        keep = []
        for k, a2, body2, b2 in mp4_inside(header, body, b):
            if k == "trak":
                keep += [header[a2:b2] for t, trak in mp4_traks(header) if t == tid and trak[1] == a2]
            elif k == "mvex":
                keep.append(mp4_box("mvex", *(header[a3:b3] for k3, a3, body3, b3 in mp4_inside(header, body2, b2)
                                              if k3 != "trex" or struct.unpack_from(">I", header, body3 + 4)[0] == tid)))
            elif k != "udta":
                keep.append(header[a2:b2])
        out.append(mp4_box("moov", *keep))
    return b"".join(out)


def one_track_fragments(seg, tid):
    """A segment's fragments with only track tid's samples in them."""
    out = []
    for kind, a, body, b in mp4_inside(seg):
        if kind in ("sidx", "mdat"):
            continue  # the index points into the muxed file; each mdat is made again after its moof
        if kind != "moof":
            out.append(seg[a:b])
            continue
        mfhd = mp4_child(seg, (kind, a, body, b), "mfhd")
        traf = next((t for t in mp4_inside(seg, body, b) if t[0] == "traf"
                     and struct.unpack_from(">I", seg, mp4_child(seg, t, "tfhd")[2] + 4)[0] == tid), None)
        if not traf:
            continue
        tfhd = mp4_child(seg, traf, "tfhd")
        flags = struct.unpack_from(">I", seg, tfhd[2])[0] & 0xFFFFFF
        if flags & 0x1:
            raise ValueError("fragment offsets from the start of the file")
        at = tfhd[2] + 8 + 4 * bool(flags & 0x2) + 4 * bool(flags & 0x8)
        default_size = struct.unpack_from(">I", seg, at)[0] if flags & 0x10 else 0
        moof = 8 + (mfhd[3] - mfhd[1]) + (traf[3] - traf[1])  # the new moof: mfhd and this traf alone
        parts, data, done, pos = [], [], traf[2], moof + 8   # its samples start after the new mdat's header
        for k, ra, rbody, rb in mp4_inside(seg, traf[2], traf[3]):
            if k != "trun":
                continue
            f = struct.unpack_from(">I", seg, rbody)[0] & 0xFFFFFF
            n = struct.unpack_from(">I", seg, rbody + 4)[0]
            if not f & 0x1:
                raise ValueError("a sample run with no data offset")
            start = a + struct.unpack_from(">i", seg, rbody + 8)[0]
            if f & 0x200:  # each sample: [duration] size [flags] [composition offset]
                p = rbody + 12 + 4 * bool(f & 0x4) + 4 * bool(f & 0x100)
                step = 4 * (bool(f & 0x100) + 1 + bool(f & 0x400) + bool(f & 0x800))
                size = sum(struct.unpack_from(">I", seg, p + i * step)[0] for i in range(n))
            else:
                size = default_size * n
            parts += [seg[done:rbody + 8], struct.pack(">i", pos), seg[rbody + 12:rb]]  # the run, its offset from the new moof
            data.append(seg[start:start + size])
            done, pos = rb, pos + size
        parts.append(seg[done:traf[3]])
        out.append(mp4_box("moof", seg[mfhd[1]:mfhd[3]], mp4_box("traf", *parts)))
        out.append(mp4_box("mdat", *data))
    return b"".join(out)


def mp4_codec(header, tid):
    """Track tid's codec as a main playlist's CODECS names it (RFC 6381): avc1.640028, hvc1.2.4.L153.B0,
    mp4a.40.2, ec-3."""
    trak = next(t for i, t in mp4_traks(header) if i == tid)
    stbl = mp4_child(header, mp4_child(header, mp4_child(header, trak, "mdia"), "minf"), "stbl")
    stsd = mp4_child(header, stbl, "stsd")
    entry = mp4_inside(header, stsd[2] + 8, stsd[3])[0]
    kind = entry[0]
    if kind in ("avc1", "avc3"):
        c = next(x for x in mp4_inside(header, entry[2] + 78, entry[3]) if x[0] == "avcC")[2]
        return f"{kind}.{header[c + 1]:02x}{header[c + 2]:02x}{header[c + 3]:02x}"
    if kind in ("hvc1", "hev1"):
        c = next(x for x in mp4_inside(header, entry[2] + 78, entry[3]) if x[0] == "hvcC")[2]
        compat = int(f"{struct.unpack_from('>I', header, c + 2)[0]:032b}"[::-1], 2)  # written in reverse bit order
        limits = "".join(f".{x:X}" for x in header[c + 6:c + 12].rstrip(b"\x00"))
        return (f"{kind}.{['', 'A', 'B', 'C'][header[c + 1] >> 6]}{header[c + 1] & 31}.{compat:X}"
                f".{'H' if header[c + 1] & 32 else 'L'}{header[c + 12]}{limits}")
    if kind == "mp4a":
        esds = next((x for x in mp4_inside(header, entry[2] + 28, entry[3]) if x[0] == "esds"), None)
        asc = mp4_asc(header[esds[2] + 4:esds[3]]) if esds else b""
        return f"mp4a.40.{asc[0] >> 3 if asc else 2}"  # its first 5 bits say which AAC (2: AAC-LC)
    return {"ec-3": "ec-3", "ac-3": "ac-3", ".mp3": "mp4a.40.34"}.get(kind, kind)


def mp4_asc(d):
    """The AudioSpecificConfig among an esds box's descriptors (b"" when it isn't there)."""
    def desc(i):  # an MPEG-4 descriptor at d[i]: (tag, body start, body end)
        tag, n, i = d[i], 0, i + 1
        while True:
            c, i = d[i], i + 1
            n = n << 7 | c & 0x7F
            if not c & 0x80:
                return tag, i, i + n
    try:
        tag, a, _ = desc(0)        # the stream
        if tag != 3:
            return b""
        flags = d[a + 2]
        a += 3 + 2 * bool(flags & 0x80) + (1 + d[a + 3] if flags & 0x40 else 0) + 2 * bool(flags & 0x20)
        tag, a, _ = desc(a)        # its decoder
        if tag != 4:
            return b""
        tag, a, b = desc(a + 13)   # what the decoder is told
        return d[a:b] if tag == 5 else b""
    except IndexError:
        return b""


def main_playlist(header, index, folder, facts, audio_header=None):
    """The main playlist of a session's two-stream view: one video, its sound as a rendition, said
    the way Apple asks (9.1 CODECS, 9.2 RESOLUTION, 9.15 FRAME-RATE, 9.16 VIDEO-RANGE), and no
    captions offered (behind a main playlist they came on by themselves). index: the muxed playlist.
    audio_header: the header to read the sound's codec from when it isn't header's (a recording
    whose first run had only one track)."""
    v, lines = facts["video"], index.splitlines()
    segs = [(float(a[8:].split(",")[0]), b.strip()) for a, b in zip(lines, lines[1:]) if a.startswith("#EXTINF:") and not b.startswith("#")]
    size = sum(os.path.getsize(os.path.join(folder, n)) for _, n in segs if os.path.exists(os.path.join(folder, n)))
    rate = int(size * 8 / max(1.0, sum(d for d, _ in segs)))
    v_tid = mp4_track(header, "vide")
    a_header = audio_header or header
    a_tid = mp4_track(a_header, "soun")
    if v_tid is None or a_tid is None:
        raise ValueError("missing video or audio track")
    codecs = f"{mp4_codec(header, v_tid)},{mp4_codec(a_header, a_tid)}"
    fps = f',FRAME-RATE={v["fps"]:.3f}' if v.get("fps") else ""
    rng = {"smpte2084": "PQ", "arib-std-b67": "HLG"}.get(v.get("transfer"), "SDR")
    return "\n".join([
        "#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-INDEPENDENT-SEGMENTS",
        f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Audio",DEFAULT=YES,AUTOSELECT=YES,CHANNELS="{facts["channels"]}",URI="a.m3u8"',
        f'#EXT-X-STREAM-INF:BANDWIDTH={int(rate * 1.5)},AVERAGE-BANDWIDTH={rate},CODECS="{codecs}",'
        f'RESOLUTION={v.get("width") or 0}x{v.get("height") or 0}{fps},VIDEO-RANGE={rng},AUDIO="a",CLOSED-CAPTIONS=NONE',
        "v.m3u8", ""])


def split_file(folder, name, facts):
    """A file of a live fMP4 session's two-stream view: main.m3u8, v.m3u8 and a.m3u8 (the muxed
    playlist's segments under v_ and a_ names), v_init.mp4, a_seg00012.m4s. FileNotFoundError when
    ffmpeg hasn't written what it's made from."""
    def read(n):
        with open(os.path.join(folder, n), "rb") as f:
            return f.read()
    if name == "main.m3u8":
        return main_playlist(read("init.mp4"), read("index.m3u8").decode("utf-8"), folder, facts).encode("utf-8")
    if name.endswith(".m3u8"):
        text = re.sub(r"(?m)^(seg\d+\.m4s)$", name[0] + r"_\1", read("index.m3u8").decode("utf-8"))
        # A LiveFill lists each run's header (init1.mp4...); a run is the same ffmpeg command, so the
        # same tracks in the same order.
        return re.sub(r'URI="(init\w*\.mp4)"', f'URI="{name[0]}_\\1"', text).encode("utf-8")
    header = read(name[2:] if name.endswith(".mp4") else "init.mp4")
    tid = mp4_track(header, "vide" if name[0] == "v" else "soun")
    return one_track_header(header, tid) if name.endswith(".mp4") else one_track_fragments(read(name[2:]), tid)


# The same two playlists for a recording in fMP4 (dvr.py), whose runs each have a header. Up to
# 2026-12-25 those headers had an edit list, "wait, then play from here": each track waited for as long
# as the channel's clock said (33 minutes), a different time for sound and picture (up to seconds, when
# the sound came first), while the segments' own times both started at 0. Here the wait goes into the
# segments' times and the edit list out of the header, which is how they're recorded now.

def mp4_without(data, kind):
    """An MP4 header with the boxes of that kind left out of its moov and traks."""
    return b"".join(mp4_box(k, mp4_without(data[body:b], kind)) if k in ("moov", "trak") else data[a:b]
                    for k, a, body, b in mp4_inside(data) if k != kind)


def mp4_edit_shift(header, tid):
    """What track tid's edit list does to its times, in the track's own units, and FMP4_OFFSET s more
    (for every track, so none starts before 0)."""
    def scale(box):  # mvhd's and mdhd's timescale are in the same place
        return struct.unpack_from(">I", header, box[2] + (20 if header[box[2]] == 1 else 12))[0]
    moov = next(x for x in mp4_inside(header) if x[0] == "moov")
    trak = dict(mp4_traks(header))[tid]
    units = scale(mp4_child(header, mp4_child(header, trak, "mdia"), "mdhd"))
    shift = FMP4_OFFSET * units
    edts = mp4_child(header, trak, "edts")
    elst = edts and mp4_child(header, edts, "elst")
    if elst:
        entry, step = (">Qq", 20) if header[elst[2]] == 1 else (">Ii", 12)
        for i in range(struct.unpack_from(">I", header, elst[2] + 4)[0]):
            wait, start = struct.unpack_from(entry, header, elst[2] + 8 + i * step)
            if start >= 0:
                return shift - start
            shift += round(wait * units / scale(mp4_child(header, moov, "mvhd")))  # an empty edit
    return shift


def mp4_shifted(seg, shift):
    """A segment with its fragments' times (tfdt) moved by shift."""
    out = bytearray(seg)
    for moof in (x for x in mp4_inside(seg) if x[0] == "moof"):
        for traf in (x for x in mp4_inside(seg, moof[2], moof[3]) if x[0] == "traf"):
            at = mp4_child(seg, traf, "tfdt")[2]
            if seg[at] != 1:
                raise ValueError("a 32-bit fragment time")  # ffmpeg only writes 64-bit ones
            struct.pack_into(">Q", out, at + 4, struct.unpack_from(">Q", seg, at + 4)[0] + shift)
    return bytes(out)


def mp4_transfer(header, tid):
    """Track tid's transfer curve as ffprobe names it, when its header says HDR, else None."""
    trak = next(t for i, t in mp4_traks(header) if i == tid)
    stbl = mp4_child(header, mp4_child(header, mp4_child(header, trak, "mdia"), "minf"), "stbl")
    entry = mp4_inside(header, mp4_child(header, stbl, "stsd")[2] + 8)[0]
    colr = next((x[2] for x in mp4_inside(header, entry[2] + 78, entry[3]) if x[0] == "colr"), None)
    if colr is None or header[colr:colr + 4] != b"nclx":
        return None
    return {16: "smpte2084", 18: "arib-std-b67"}.get(struct.unpack_from(">H", header, colr + 6)[0])


MP4_ERRORS = (ValueError, IndexError, KeyError, StopIteration, TypeError, struct.error)  # not the MP4 these read


def dvr_split_facts(folder, rec):
    """A recording's sound and picture facts for its main.m3u8 (main_playlist), or None when it has no
    two-playlist view: it's MPEG-TS, or every run has no sound or every run has no picture."""
    if not rec.get("fmp4"):
        return None
    try:
        heads = []
        for k, _ in dvr.read_runs(folder):
            with open(os.path.join(folder, f"init{k}.mp4"), "rb") as f:
                heads.append(f.read())
        v_head = next((h for h in heads if mp4_track(h, "vide")), None)
        a_head = next((h for h in heads if mp4_track(h, "soun")), None)
        if not v_head or not a_head:
            return None
        transfer = mp4_transfer(v_head, mp4_track(v_head, "vide"))
    except (OSError, *MP4_ERRORS):
        return None
    return {"video": {**{k: rec.get(k) for k in ("width", "height", "fps")}, "transfer": transfer},
            "channels": rec.get("channels") or 2}


def dvr_split_file(folder, name, facts):
    """split_file for a recording: main.m3u8, v.m3u8, a.m3u8, v_init0.mp4, a_r1_00012.m4s.
    A channel can come back without its sound (or its picture) while someone watches: that run's
    segments are EXT-X-GAP in the playlist of the track it lacks, and its header isn't listed there."""
    def read(n):
        with open(os.path.join(folder, n), "rb") as f:
            return f.read()

    kind = "vide" if name[0] == "v" else "soun"
    if name.endswith(".m3u8"):
        text = read("index.m3u8").decode("utf-8")
        if name == "main.m3u8":
            v_head = a_head = None
            for init in dict.fromkeys(re.findall(r'URI="(init\d+\.mp4)"', text)):
                header = read(init)
                if v_head is None and mp4_track(header, "vide") is not None:
                    v_head = header
                if a_head is None and mp4_track(header, "soun") is not None:
                    a_head = header
                if v_head is not None and a_head is not None:
                    break
            if v_head is None or a_head is None:
                raise ValueError("recording lacks video or audio track")
            return main_playlist(v_head, text, folder, facts, audio_header=a_head).encode("utf-8")
        out, gap = [], False
        for line in text.splitlines():
            if line.startswith("#EXT-X-MAP:"):
                gap = mp4_track(read(line.split('"')[1]), kind) is None
                if gap:
                    continue
            elif gap and line.startswith("#EXTINF:"):
                out.append("#EXT-X-GAP")
            out.append(re.sub(r'(^|URI=")(?=r\d+_|init\d)', rf"\1{name[0]}_", line))
        return ("\n".join(out) + "\n").encode("utf-8")
    seg = dvr.SEGMENT_RE.fullmatch(name[2:])
    header = read(f"init{seg[1]}.mp4" if seg else name[2:])
    tid = mp4_track(header, kind)
    if tid is None:
        raise FileNotFoundError("a run without this track")
    if seg:
        return mp4_shifted(one_track_fragments(read(name[2:]), tid), mp4_edit_shift(header, tid))
    return mp4_without(one_track_header(header, tid), "edts")


def text_subs(info):
    return [s["index"] for s in info["subtitles"] if s["text"]]


# Subtitle track names for the player's menu (EXT-X-MEDIA NAME, unique) and their languages
# (LANGUAGE wants the two-letter code where there is one).
LANGS = {"eng": ("en", "English"), "spa": ("es", "Spanish"), "fre": ("fr", "French"), "fra": ("fr", "French"),
         "ger": ("de", "German"), "deu": ("de", "German"), "ita": ("it", "Italian"), "por": ("pt", "Portuguese"),
         "dut": ("nl", "Dutch"), "nld": ("nl", "Dutch"), "jpn": ("ja", "Japanese"), "kor": ("ko", "Korean"),
         "chi": ("zh", "Chinese"), "zho": ("zh", "Chinese"), "rus": ("ru", "Russian"), "ara": ("ar", "Arabic"),
         "hin": ("hi", "Hindi"), "pol": ("pl", "Polish"), "swe": ("sv", "Swedish"), "tur": ("tr", "Turkish")}


def sub_tracks(info):
    """[(k, name, language, forced)] for the text subtitle tracks, names made unique."""
    out, seen = [], set()
    for k in text_subs(info):
        s = info["subtitles"][k]
        code, lang = LANGS.get(s.get("language") or "", (s.get("language") or "", ""))
        name = s.get("title") or lang or code or f"Subtitles {k + 1}"
        if s["forced"] and not s.get("title"):
            name += " (forced)"
        base, n = name, 2
        while name in seen:
            name, n = f"{base} {n}", n + 1
        seen.add(name)
        out.append((k, name, code if code not in ("und", "") else "", s["forced"]))
    return out


def vtt_time(s):
    """Seconds from a WebVTT time ("04:57.756" or "1:04:57.756")."""
    p = s.strip().split(":")
    return sum(float(x) * 60 ** i for i, x in enumerate(reversed(p)))


class VodHls:
    """A complete VOD playlist (from the file's keyframe index) whose segments are made
    on demand. One ffmpeg at a time; it's paused (SIGSTOP) once it is VOD_AHEAD segments
    (VOD_AHEAD_COPY when the video is copied) past the player and restarted at a new segment when the player jumps elsewhere."""

    def __init__(self, sess, out_dir, segs, make_cmd, subs=(), sub=None, url=None, fmp4=False, hdr=False):
        self.sess, self.dir, self.segs, self.make_cmd, self.url = sess, out_dir, segs, make_cmd, url
        self.subs, self.sub = list(subs), sub  # the text tracks (sub_tracks), the one /subs reads
        self.fmp4 = fmp4        # copied video: init.mp4 + .m4s (vod_fmp4)
        self.ahead = max(VOD_AHEAD, VOD_AHEAD_COPY) if fmp4 else VOD_AHEAD  # segments made past the player
        self.sizes = {}         # segment index -> bytes (for VOD_AHEAD_MB)
        self.hdr = hdr          # HDR video copied as is: no main playlist (index)
        self.init = None        # init.mp4: the header of a run's first segment
        self.firsts = set()     # segments that began a run (the only headers to trust)
        self.warned = False     # a header that didn't match init.mp4 was logged
        self.lock = threading.Lock()
        self.starting = threading.Lock()  # one start at a time (_spawn); taken before `lock`, never under it
        self.closed = False     # the session's over (retire): nothing starts any more
        self.done = {}          # segment index -> file name
        self.run = None         # {"tag", "start", "proc", "stopped", "max"}
        self.tags = 0
        self.wanted = 0         # last segment the player asked for

    def playlist(self, name=None):
        """The video's playlist, or with name a subtitle track's (same segments)."""
        video = name is None
        name = name or ("seg{:05d}.m4s" if self.fmp4 else "seg{:05d}.ts")
        lines = ["#EXTM3U", "#EXT-X-VERSION:7" if self.fmp4 and video else "#EXT-X-VERSION:3",
                 f"#EXT-X-TARGETDURATION:{int(max(b - a for a, b in self.segs)) + 1}",
                 "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
        if self.fmp4 and video:
            lines.append('#EXT-X-MAP:URI="init.mp4"')
        for i, (a, b) in enumerate(self.segs):
            lines += [f"#EXTINF:{b - a:.6f},", name.format(i)]
        return "\n".join(lines + ["#EXT-X-ENDLIST", ""])

    def index(self, on=None, tv=False):
        """What the player opens: the video's playlist, or with text subtitles a main playlist
        that offers them as subtitle tracks (Apple's own menu, PiP and AirPlay show them).
        on: that track is turned on in it (Cast from server: the TV is handed the address and
        nothing of ours draws there). tv: for a TV from another maker than Apple."""
        if on not in [k for k, *_ in self.subs]:
            on = None
        # Not for HDR: Apple refuses HDR HEVC behind a main playlist (saying SDR, -12927; saying
        # VIDEO-RANGE=PQ, "unsupported URL"; the iPhone app's converter found the same). It gets
        # the video alone, and the player draws the chosen track from /subs, as before.
        # Other makers' TVs don't refuse it: a Vizio (Apple's AirPlay kit, 2026-11-28) played 4K
        # HDR10 behind this very playlist and fetched the track that was on. Saying VIDEO-RANGE=PQ
        # there needs CODECS too (alone: -60035 at once), so it says neither, as the video playlist
        # alone never did. Only with a track to turn on: otherwise that TV gets what it always got.
        if not self.subs or (self.hdr and not (tv and on is not None)):
            return self.playlist()
        # Off until picked: AUTOSELECT would have Apple turn on a track in your own language by
        # itself. Forced ones (the foreign lines) do come on by themselves. CLOSED-CAPTIONS=NONE:
        # a TV show's copied video often carries the broadcast's captions inside it, and behind a
        # main playlist that says nothing about them Safari offers them, and an Apple TV turned
        # them on by itself over AirPlay while our menu said Off.
        q = lambda v: v.replace('"', "'")  # noqa: E731
        lines = ["#EXTM3U", "#EXT-X-VERSION:7" if self.fmp4 else "#EXT-X-VERSION:6", "#EXT-X-INDEPENDENT-SEGMENTS"]
        # The track turned on (on) says DEFAULT and AUTOSELECT: the Vizio fetched the one marked so,
        # English or Spanish, and only it.
        for k, name, lang, forced in self.subs:
            lines.append(f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="{q(name)}"'
                         + (f',LANGUAGE="{q(lang)}"' if lang else "")
                         + f',DEFAULT={"YES" if k == on else "NO"},AUTOSELECT={"YES" if forced or k == on else "NO"}'
                         + f',FORCED={"YES" if forced else "NO"},URI="sub{k}.m3u8"')
        return "\n".join(lines + ['#EXT-X-STREAM-INF:BANDWIDTH=8000000,SUBTITLES="subs",CLOSED-CAPTIONS=NONE', "video.m3u8", ""])

    def cues(self, k):
        """Track k's cues from every run so far: [(start, end, block)], without repeats."""
        seen, out = set(), []
        for name in sorted(n for n in os.listdir(self.dir) if n.startswith("subs_") and n.endswith(f"_{k}.vtt")):
            with open(os.path.join(self.dir, name), encoding="utf-8", errors="replace") as f:
                text = f.read()
            for block in text.replace("\r", "").split("\n\n"):
                block = block.strip()
                line = next((x for x in block.split("\n") if "-->" in x), None)
                if line and block not in seen:
                    seen.add(block)
                    a, _, z = line.partition("-->")
                    try:
                        out.append((vtt_time(a), vtt_time(z.split()[0]), block))
                    except (ValueError, IndexError):
                        pass
        return out

    def vtt(self, k, j, wait=20):
        """Track k's cues during segment j, once the video run has got that far. The cues and
        the video segments both keep the source's timestamps (-copyts), so the map is 0 to 0.
        Waits rather than starting a run: the player asks for these a little ahead, and the
        video's own requests decide where the runs go."""
        deadline = time.time() + wait
        while time.time() < deadline:
            with self.lock:
                self._scan()
                if j in self.done or (self.run and self.run["max"] > j):
                    break
            time.sleep(0.25)
        a, b = self.segs[j]
        body = "".join(block + "\n\n" for s, e, block in self.cues(k) if e > a - 1 and s < b + 1)
        # MPEGTS: the video's timestamp at cue time 0 (90 kHz): fMP4 segments are FMP4_OFFSET later.
        return f"WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:{FMP4_OFFSET * 90000 if self.fmp4 else 0},LOCAL:00:00:00.000\n\n" + body

    def _scan(self):
        r = self.run
        if not r:
            return
        try:
            with open(os.path.join(self.dir, f"r{r['tag']:03d}.csv"), encoding="utf-8") as f:
                for line in f:
                    name = line.split(",", 1)[0].strip()
                    m = re.match(r"r\d+_(\d+)\.(?:ts|mp4)$", name)
                    if m:
                        i = int(m[1])
                        if self.done.setdefault(i, name) == name and i not in self.sizes and self.ahead > VOD_AHEAD:
                            try:
                                self.sizes[i] = os.path.getsize(os.path.join(self.dir, name))
                            except OSError:
                                pass
                        r["max"] = max(r["max"], i)
        except FileNotFoundError:
            pass

    def _signal(self, sig):
        r = self.run
        if r and r["proc"].poll() is None:
            was = r["stopped"]
            try:
                r["proc"].send_signal(sig)
            except ProcessLookupError:
                return
            r["stopped"] = sig == signal.SIGSTOP
            if r["stopped"] != was:
                dlog(f"[{self.sess.label}] vod run {r['tag']} {'paused' if r['stopped'] else 'resumed'} "
                     f"(made to segment {r['max']}, player at {self.wanted})")

    def _start(self, j):
        self.stop(now=True)
        self.tags += 1
        jump = jump_to(self.url, self.segs[j][0]) if self.url else None
        cmd = self.make_cmd(j, self.tags, bool(jump))
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if jump else subprocess.DEVNULL, bufsize=0,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if jump:
            threading.Thread(target=feed_jump, args=(proc, self.url, *jump[1:], f"[{self.sess.label}] "),
                             daemon=True).start()
        self.run = {"tag": self.tags, "start": j, "proc": proc, "stopped": False, "max": j - 1}
        self.firsts.add(j)
        self.sess.proc = proc
        watch_stderr(self.sess, proc)
        log(f"[{self.sess.label}] vod run {self.tags} from segment {j} ({self.segs[j][0]:.1f}s){' jump' if jump else ''}")

    def stop(self, now=False):
        """now: kill it rather than wait for it to finish up (~0.3 s off every seek). What a
        run was writing isn't in its list yet, so nothing half-made is ever served."""
        r = self.run
        if r and r["proc"].poll() is None:
            self._signal(signal.SIGCONT)
            r["stopped"] = False
            stop_proc(r["proc"], now)

    def close(self):
        """The session's over. Someone may be starting a run right now (it waits for a place, or
        for Popen): one started after this would be nobody's to stop."""
        self.closed = True
        with self.lock:
            self.stop(now=True)

    def let_go(self, still=lambda: True):
        """Nobody has fetched for VOD_LET_GO (paused, or gone): stop, and free the provider
        connection. ensure() starts it again once the viewer is back. still: asked under the lock,
        is that still so? Someone back after it waits for the lock, and finds the run stopped."""
        with self.lock:
            r = self.run
            if r and r["proc"].poll() is None and still():
                self.stop(now=True)
                r["let_go"] = True
                log(f"[{self.sess.label}] let go: nobody fetched for {VOD_LET_GO} s, the provider connection freed")

    def _low(self, last):
        """With segments made up to `last`, is under half of what's kept ahead of the player left?"""
        ahead = last - self.wanted
        mb = sum(self.sizes.get(i, 0) for i in range(self.wanted + 1, last + 1)) / 1e6 if ahead > VOD_AHEAD else 0
        return ahead < self.ahead // 2 and (mb < VOD_AHEAD_MB / 2 or ahead < VOD_AHEAD // 2)

    def _alive(self):
        return bool(self.run) and self.run["proc"].poll() is None

    def _spawn(self, where):
        """Starts a run at where(), asked under the lock (None: none needed). It holds the film's
        place under MAX_SESSIONS throughout, also while one run replaces another. A film that was let
        go has none, and has to find one (TooManyStreamsError): someone else may have started on the
        provider's only connection meanwhile.

        The place is taken without the lock: that needs _feeds_lock and _sessions_lock, and may end
        someone idle and wait for their connection to close. So where() is asked again after, and
        `starting` has the film's own requests wait for each other (a player asks for several files
        at once): what the first starts is mostly what the rest need."""
        with self.starting:
            with self.lock:
                self._scan()
                if where() is None:
                    return
            hold_place(self.sess)
            try:
                with self.lock:
                    self._scan()
                    j = where()
                    if j is not None:
                        self._start(j)
            finally:
                free_place(self.sess)

    def _from(self, j):
        """Where a run has to start now that the player asks for j, or None. Under the lock,
        with the made ones read (_scan)."""
        if self.closed:
            return None
        r, alive = self.run, self._alive()
        if j in self.done:
            # Back from a pause that let the run go: make more now, while minutes of made
            # segments are still in hand, as a paused run would be woken (flow). Waiting for
            # the player to reach the last one made left it nothing to play if this start
            # was slow: a TV on AirPlay asked for a segment three times, 5 s apart, and
            # dropped the connection (2026-11-20: a 28 Mbit/s episode, one segment 15 s late).
            if r and r.get("let_go") and not alive and j == self.wanted:
                edge = j + 1
                while edge in self.done:
                    edge += 1
                if edge < len(self.segs) and self._low(edge - 1):
                    return edge
            return None
        if alive and r["start"] <= j <= r["max"] + 1 + VOD_RESTART_GAP:
            return None
        return j

    def ensure(self, j):
        """Start producing at j unless the current run will reach it soon."""
        with self.lock:
            self._scan()
            made = j in self.done
            # Where production should stay ahead of: the furthest anyone has asked for. In a party,
            # someone a little behind fetching made segments mustn't pull it back.
            self.wanted = max(self.wanted, j) if made else j
            if self._from(j) is None:
                if not made and self._alive() and self.run["stopped"]:
                    self._signal(signal.SIGCONT)
                return
        try:
            self._spawn(lambda: self._from(j))
        except TooManyStreamsError:
            if not made:  # what's made plays on: it's asked for again with the next one
                raise

    def segment(self, j, timeout=60):
        """Path of finished segment j, producing it if needed; None on failure.
        TooManyStreamsError when it needs a run and there's no room for one."""
        def dead():  # the run ended before j (and nobody else has started one since)
            return j if not (self.closed or self._alive() or j in self.done) else None
        self.ensure(j)
        began, restarted = time.time(), False
        deadline = began + timeout
        while time.time() < deadline:
            again = False
            with self.lock:
                self._scan()
                if self.closed:
                    return None
                if j in self.done:
                    if time.time() - began > VOD_SLOW:
                        log(f"[{self.sess.label}] segment {j} took {time.time() - began:.1f}s (run {self.run['tag']} from {self.run['start']})")
                    return os.path.join(self.dir, self.done[j])
                r = self.run
                if r and r["proc"].poll() is not None and r["max"] < j:
                    code = r["proc"].returncode
                    # Once per request: a source that keeps ending early (a link that answers
                    # with an error page) would otherwise start run after run.
                    if code not in (0, -signal.SIGTERM, -signal.SIGKILL) or restarted:
                        self.sess.error = "\n".join(self.sess.stderr)[-800:]
                        last = re.sub(r"\S+://\S+", "<source>", (self.sess.error or "no output").splitlines()[-1])
                        log(f"[{self.sess.label}] vod run {r['tag']} ended (exit {code}) before segment {j}: {last[-200:]}")
                        return None
                    restarted = again = True
            if again:
                self._spawn(dead)
            time.sleep(0.15)
        return None

    def fragments(self, j):
        """fMP4 segment j as served (.m4s): its fragments, without the header.

        Only a run's first segment has a header to trust: when the sound is re-encoded (AC-3 to
        E-AC-3), ffmpeg's segment muxer writes a broken audio entry into every later segment's
        header (the fragments are fine). The first one becomes init.mp4; another run's that
        differs (a file that changes its codec settings part way) is logged, as its segments
        won't play with init.mp4."""
        path = self.segment(j)
        if not path:
            return None
        with open(path, "rb") as f:
            header, frags = mp4_split(f.read())
        with self.lock:
            if j in self.firsts and self.init is None:
                self.init = header
            elif j in self.firsts and not self.warned and mp4_tracks(header) != mp4_tracks(self.init):
                self.warned = True
                log(f"[{self.sess.label}] segment {j}'s fMP4 header differs from init.mp4")
        return frags

    def init_mp4(self):
        """init.mp4, from the first segment of the run under way (the one the player starts with)."""
        if self.init is None:
            with self.lock:
                j = self.run["start"] if self.run else self.wanted
            self.fragments(j)
        return self.init

    def flow(self):
        with self.lock:
            self._scan()
            r = self.run
            if not r or r["proc"].poll() is not None:
                return
            ahead = r["max"] - self.wanted
            # Past VOD_AHEAD, what's waiting unplayed also counts in bytes (copied video).
            mb = sum(self.sizes.get(i, 0) for i in range(self.wanted + 1, r["max"] + 1)) / 1e6 if ahead > VOD_AHEAD else 0
            if not r["stopped"] and (ahead >= self.ahead or mb >= VOD_AHEAD_MB):
                self._signal(signal.SIGSTOP)
            elif r["stopped"] and self._low(r["max"]):
                self._signal(signal.SIGCONT)

    def subtitles(self):
        """The chosen track's WebVTT cues so far (/subs, for players that draw them)."""
        blocks = [block for _, _, block in self.cues(self.sub)] if self.sub is not None else []
        return "WEBVTT\n\n" + "".join(b + "\n\n" for b in blocks)


# ---------------------------------------------------------------- a picture of what's on

FRAME_WIDTH = 480
FRAME_TIMEOUT = 6
_frame_runs = threading.BoundedSemaphore(2)  # at most two made at once, whatever is asked
# HDR to what a phone's screen shows, after shrinking it (the mapping is the slow part).
FRAME_HDR = ",zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"


def filler_spec(info, vmode, fmp4, track, amode, title):
    """What a live session's filler pieces are made as: the session's own kind of segment (fMP4 or
    MPEG-TS), video codec and bit depth, picture size and sound, so a TV's decoder carries on as it
    is across the break. The card is SDR, even after HDR video."""
    v = info["video"]
    w, h = v["width"] or 1280, v["height"] or 720
    if vmode != "copy" and h > 1080:  # what video_args scales a transcode to
        w, h = round(w * 1080 / h), 1080
    hevc = vmode == "copy" and v["codec"] == "hevc"
    eac3 = bool(track) and (amode == "eac3" or (amode == "copy" and track["codec"] == "eac3"))
    return {"fmp4": fmp4, "hevc": hevc, "ten": hevc and "10" in (v.get("pix_fmt") or ""), "size": (w - w % 2, h - h % 2),
            "audio": None if not track else ("eac3" if eac3 else "aac"),
            "channels": (track.get("channels") or 2) if track and (eac3 or amode == "copy") else 2,
            "title": " ".join((title or "").split())[:60]}


_drawtext = None


def can_letter():
    """A font, and an ffmpeg that can draw with it (Homebrew's can't): else the card is plain black."""
    global _drawtext
    if _drawtext is None:
        try:
            out = subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        _drawtext = bool(FILL_FONT) and " drawtext " in out
        if not _drawtext:
            log("the gap card has no lettering here (no font, or ffmpeg without drawtext): it's plain black")
    return _drawtext


_net_check_lock = threading.Lock()
_net_check_state = (0.0, True)  # (checked_at, online)


def internet_up():
    """Quick cached TCP connect check to public IPs (no DNS) so a gap card can tell an offline
    home internet connection from a provider channel that stopped sending."""
    global _net_check_state
    if not NET_CHECK_HOSTS:
        return True
    now = time.monotonic()
    with _net_check_lock:
        at, ok = _net_check_state
        if at and now - at < NET_CHECK_TTL:
            return ok
    ok = False
    for host, port in NET_CHECK_HOSTS:
        try:
            with socket.create_connection((host, port), timeout=NET_CHECK_TIMEOUT):
                ok = True
                break
        except OSError:
            continue
    with _net_check_lock:
        _net_check_state = (time.monotonic(), ok)
    return ok


def gap_reason(raw, check_net=True):
    """Returns (key, message) for the gap card based on RawChannel.last_error and connectivity."""
    err = getattr(raw, "last_error", None) if raw is not None else None
    if err and err.startswith(("HTTP 404", "HTTP 410")):
        return "offline", f"This channel went offline ({err})."
    if err and err.startswith("HTTP "):
        key = re.sub(r"[^a-z0-9]+", "_", err.lower()).strip("_") or "http"
        return key, f"Your provider returned {err}."
    if check_net and not internet_up():
        return "internet", "Your internet connection dropped."
    return "provider", DEFAULT_GAP_MSG


def filler_cmd(spec, out, clock_from, final, reason=None):
    """ffmpeg making one FILL_PIECE s piece of the card into folder out (seg.ts, or p0.m4s and
    init.mp4). The card says, in the app's terminal look:

        Lightning @ Canadiens

        Your provider stopped sending video.
        Waiting for it · 0:14

    the clock running from clock_from s. final: "Gave up after 3:00." in its place."""
    m, s = divmod(int(FILL_GIVE_UP), 60)
    body = reason or DEFAULT_GAP_MSG
    cmd = card_cmd(spec, out, (spec["title"] + "\n\n" if spec["title"] else "") + body,
                   f"Gave up after {m}:{s:02d}." if final else
                   f"Waiting for it · %{{eif:trunc((t+{clock_from})/60):d}}:%{{eif:mod(trunc(t+{clock_from}),60):d:2}}",
                   3 if spec["title"] else 1, FILL_PIECE)
    if spec["fmp4"]:
        return cmd + ["-tag:v", "hvc1", "-f", "hls", "-hls_time", "10", "-hls_list_size", "0",
                      "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                      "-hls_segment_filename", os.path.join(out, "p%d.m4s"), os.path.join(out, "p.m3u8")]
    return cmd + ["-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", os.path.join(out, "seg.ts")]


def lead_cmd(spec, out):
    """ffmpeg making the whole loading card into folder out, LEAD_LONGEST s of it in one run, cut
    into FILL_PIECE s pieces (p0.ts, p1.ts...; or p0.m4s... and init.mp4) and listed in p.m3u8 as
    each is finished. One run, so every piece follows on from the one before: its time stamps, its
    sound, the MPEG-TS counters. A TV plays them as one video, with no break to get across until the
    channel's. The card says, where the gap card blames the provider, only that it's starting:

        Bruins @ Panthers

        Starting · 0:07"""
    cmd = card_cmd(spec, out, spec["title"], "Starting · %{eif:trunc(t/60):d}:%{eif:mod(trunc(t),60):d:2}",
                   2 if spec["title"] else 0, LEAD_LONGEST)
    cut = ["-f", "hls", "-hls_time", str(FILL_PIECE), "-hls_list_size", "0", "-hls_flags", "temp_file"]
    if spec["fmp4"]:
        return cmd + ["-tag:v", "hvc1"] + cut + ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                                                "-hls_segment_filename", os.path.join(out, "p%d.m4s"), os.path.join(out, "p.m3u8")]
    return cmd + ["-muxdelay", "0", "-muxpreload", "0"] + cut + [
        "-hls_segment_type", "mpegts", "-hls_segment_filename", os.path.join(out, "p%d.ts"), os.path.join(out, "p.m3u8")]


def card_cmd(spec, out, msg, clock, lines, seconds):
    """ffmpeg's arguments for `seconds` of a card, up to where it's written (filler_cmd, lead_cmd):
    black, msg on it in the app's terminal look, and `lines` lines down from where msg starts the
    line `clock`, which drawtext fills in as the card runs. Silence for sound, in the session's kind.
    A keyframe every 2 s (30 frames a second), so a card of any length cuts into FILL_PIECE s pieces."""
    w, h = spec["size"]
    fs = max(12, h // 20)
    with open(os.path.join(out, "msg.txt"), "w", encoding="utf-8") as f:
        f.write(msg)
    with open(os.path.join(out, "clock.txt"), "w", encoding="utf-8") as f:
        f.write(clock)
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
           "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r=30:d={seconds}"]
    if spec["audio"]:
        layout = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(spec["channels"], "stereo")
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl={layout}"]
    if can_letter():
        text = f"drawtext=fontfile={FILL_FONT}:fontsize={fs}:x=w*0.08:line_spacing={fs // 2}"
        said = f"{text}:textfile={out}/msg.txt:expansion=none:fontcolor=0xd9dde3:y=h*0.38," if msg else ""
        cmd += ["-vf", f"{said}{text}:textfile={out}/clock.txt:expansion=normal:fontcolor=0x737a86:y=h*0.38+{lines * (fs + fs // 2)}"]
    cmd += ["-map", "0:v"] + (["-map", "1:a"] if spec["audio"] else []) + ["-t", str(seconds)]
    if spec["hevc"]:
        cmd += ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le" if spec["ten"] else "yuv420p",
                "-x265-params", "keyint=60:min-keyint=60:scenecut=0:bframes=0:log-level=error"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-pix_fmt", "yuv420p",
                "-profile:v", "high", "-g", "60", "-bf", "0"]
    cmd += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    if spec["audio"] == "eac3":
        cmd += ["-c:a", "eac3", "-b:a", "192k"]
    elif spec["audio"]:
        cmd += ["-c:a", "aac", "-b:a", "96k"]
    return cmd


def _ts_stamp(b, i):
    return (b[i] >> 1 & 7) << 30 | b[i + 1] << 22 | b[i + 2] >> 1 << 15 | b[i + 3] << 7 | b[i + 4] >> 1


def first_gap(data):
    """An MPEG-TS segment for a TV: as it is, or with its first picture's time stamp moved up to a
    millisecond earlier, when the picture shown after it is stamped under a 60th of a second later.

    One provider rounds time stamps to whole milliseconds, so a channel of 59.94 pictures a second
    (16.68 ms apart) has them stamped 17, 17, 16 ms apart. The onn Roku TV, over AirPlay, started
    on a segment whose first two are 16 ms apart, says it's playing, with sound, and shows its
    backdrop with a frame flashed six times a second for as long as the cast lasts; 17 ms apart it
    plays. Which it gets is down to the keyframe it starts on: about half of casts (2026-12-05).
    Moving that one stamp by a millisecond, with nothing else changed, turned a recording that
    flashed 21 times of 21 into one that played, and one that always played into one that flashed.
    Why isn't known (a guess: it works the frame rate out from the first two, and 16 ms is over 60).

    Only the stamp is written (5 bytes): the picture, the sound and every later stamp are as they
    came, and a segment that's fine comes back as the same object. Pictures are in decoding order,
    so the one shown second is looked for among the first few."""
    try:
        pmt = video = None
        stamps = []  # (where its PTS is, PTS, DTS) of the first pictures
        for at in range(0, len(data) - 187, 188):
            if data[at] != 0x47:
                return data
            pid, field = (data[at + 1] & 0x1f) << 8 | data[at + 2], data[at + 3] >> 4 & 3
            if not data[at + 1] & 0x40 or not field & 1:  # only packets where something starts
                continue
            p = at + 4 + (1 + data[at + 4] if field & 2 else 0)
            if p > at + 160:
                continue
            if pid == 0:  # the table of programs: where the first one's table is
                p += 1 + data[p]
                pmt = (data[p + 10] & 0x1f) << 8 | data[p + 11]
            elif pid == pmt and video is None:  # the program's table: which stream is the video
                p += 1 + data[p]
                end = min(p + 3 + ((data[p + 1] & 0xf) << 8 | data[p + 2]) - 4, at + 188)
                k = p + 12 + ((data[p + 10] & 0xf) << 8 | data[p + 11])
                while k + 5 <= end and video is None:
                    if data[k] in (0x1b, 0x24, 0x02):  # H.264, HEVC, MPEG-2
                        video = (data[k + 1] & 0x1f) << 8 | data[k + 2]
                    k += 5 + ((data[k + 3] & 0xf) << 8 | data[k + 4])
            elif pid == video and data[p:p + 3] == b"\x00\x00\x01" and data[p + 7] & 0x80:
                pts = _ts_stamp(data, p + 9)
                stamps.append((p + 9, pts, _ts_stamp(data, p + 14) if data[p + 7] & 0x40 else pts))
                if len(stamps) > 8:
                    break
        if len(stamps) < 2:
            return data
        (where, pts, dts), second = stamps[0], min(st[1] for st in stamps[1:])
        new = second - FIRST_GAP
        # Not before its own decoding stamp: a stream with no B-frames is left as it is (none seen).
        if not 0 < second - pts < FIRST_GAP_MIN or new < dts:
            return data
        return b"".join((data[:where], bytes(((data[where] & 0xf0) | (new >> 29 & 0x0e) | 1, new >> 22 & 0xff,
                                              (new >> 14 & 0xfe) | 1, new >> 7 & 0xff, (new << 1 & 0xfe) | 1)),
                         data[where + 5:]))
    except IndexError:  # cut short, or not what it looks like
        return data


def live_source_key(url):
    """Channel identity for sharing one upstream live ffmpeg across viewers.

    For our own /play/live/ links, only v= selects a different stream (so stray player params like
    copies= or desc=, or per-user auth/lease params, never open a second connection to the same
    channel). For external URLs, keep everything except auth/lease params."""
    s = urlsplit(url)
    if "/play/live/" in s.path:
        q = sorted((k, v) for k, v in parse_qsl(s.query) if k == "v" and v not in ("", "0"))
    else:
        q = sorted((k, v) for k, v in parse_qsl(s.query) if k not in ("p", "key", "lease"))
    return (s.scheme, s.netloc, s.path, tuple(q))


def link_or_copy(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def live_feed_info(url, include_raw=True):
    """Cached ffprobe summary of an active/lingering RawChannel or LiveFeed for this channel, so a
    second TV or browser joining mid-game doesn't open an ffprobe connection that kicks the reader."""
    skey = live_source_key(url)
    with _feeds_lock:
        if include_raw:
            ch = _raw_channels.get(skey)
            if ch and not ch.stopped and ch.info:
                return ch.info
        for f in _feeds:
            if not f.stopped and f.source_key == skey and f.info and (include_raw or f.raw is None):
                return f.info
    return None


def nudge_raw(raw, silent, label):
    """If the shared RawChannel is still open mid-era while everything made from it (every LiveFeed
    and recording) has produced no segments for STALL_RECONNECT s, drop that era once
    (cooldown-guarded) so it can recover."""
    now = time.time()
    with raw.lock:
        raw_era = raw.era
        if raw.stopped or raw_era == 0 or raw.ended_era >= raw_era:
            return
        subs = list(raw.subscribers)
    for sub in subs:
        if isinstance(sub, (LiveFeed, dvr.Recorder)) and sub.seq and (now - sub.last_seg_at) < STALL_RECONNECT:
            return
    if raw.nudge_stalled(raw_era, reason=f"no playable video for {silent:.0f} s",
                         cooldown=STALL_RECONNECT_COOLDOWN):
        log(f"[{label}] no playable video for {silent:.0f} s while stream stayed open; reconnecting upstream")


class LiveFeed:
    """One shared HLS assembler (ffmpeg) for a live channel + output recipe, feeding any number of
    compatible LiveFill viewers.

    When `raw` (a shared ingest.RawChannel) is attached, ffmpeg reads raw MPEG-TS from `pipe:0`
    instead of opening the provider directly: incompatible viewers (e.g. AirPlay HEVC fMP4 vs
    Chromecast H.264 TS, or Firefox with audio fx) each get their own LiveFeed assembler reading
    the exact same RawChannel ring buffer, so there is still only ONE connection to the provider."""

    def __init__(self, source_key, make_cmd, vmode, fmp4, audio_idx, amode, aac_compat, fx, sub_idx,
                 info=None, base_dir=None, h264_ts=False, fid=None, raw=None):
        self.fid = fid or uuid.uuid4().hex[:8]
        self.source_key = source_key
        self.make_cmd = make_cmd  # (k, out_dir) -> cmd
        self.vmode, self.fmp4, self.h264_ts = vmode, fmp4, h264_ts
        self.audio_idx, self.amode, self.aac_compat = audio_idx, amode, aac_compat
        self.fx, self.sub_idx = fx, sub_idx
        self.info = info        # cached ffprobe summary so joining viewers never re-probe the provider
        self.raw = raw          # shared upstream ingest.RawChannel (None: standalone ffmpeg)
        self._raw_cursor = raw.subscribe(back_seconds=LIVE_BACK + LIVE_RESERVE + 4.0) if raw else 0
        self.ext = "m4s" if fmp4 else "ts"
        self.dir = os.path.join(base_dir or HLS_DIR, f"feed-{self.fid}")
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.Lock()
        self.k = -1
        self.proc = None
        self.taken = 0
        self.got = 0
        self.over = None
        self.fails = 0
        self.next_at = 0.0
        self.ring = collections.deque()  # [seq, dur, disc, init_name, seg_name]
        self.ring_dur = 0.0
        self.seq = 0
        self.init_refs = collections.Counter()
        self.last_seg_at = time.time()
        self.viewers = set()
        self.idle_since = None
        self.stopped = False
        self.started_loop = False
        self.stderr = collections.deque(maxlen=40)
        self.progress = {}
        self.prev_at = None     # when the segment before the last one came (a hit line's gap)
        self.label = f"feed-{self.fid}"  # its lines' (its viewers say which channels it feeds)

    def compatible(self, source_key, vmode, fmp4, audio_idx, amode, aac_only, fx, sub_idx):
        if (self.stopped or self.source_key != source_key
                or self.audio_idx != audio_idx or self.fx != fx or self.sub_idx != sub_idx):
            return False
        # Every device plays H.264 MPEG-TS, so an AirPlay/Roku/Safari viewer joining a channel
        # already being transcoded to H.264 TS for Chromecast reuses it instead of kicking both.
        video_ok = (self.vmode == vmode and self.fmp4 == fmp4) or self.h264_ts
        audio_ok = self.amode == amode or (not aac_only and self.aac_compat)
        return video_ok and audio_ok

    def start(self):
        with self.lock:
            self._start_locked()
            if not self.started_loop:
                self.started_loop = True
                threading.Thread(target=self.loop, daemon=True).start()
            return self.proc

    def _start_locked(self):
        self.k += 1
        self.taken = self.got = 0
        self.over = None
        stdin_arg = subprocess.PIPE if self.raw else subprocess.DEVNULL
        self.proc = subprocess.Popen(self.make_cmd(self.k, self.dir), stdin=stdin_arg,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        watch_stderr(self, self.proc, owner=self)
        if self.raw:
            cursor = self._raw_cursor
            threading.Thread(target=self._pipe_run, args=(self.k, self.proc, cursor),
                             name=f"pipe-{self.fid}-{self.k}", daemon=True).start()
        dlog(f"[feed-{self.fid}] run {self.k} started")

    def _pipe_run(self, run_k, proc, cursor):
        """Pipe raw MPEG-TS chunks for ONE upstream era from `self.raw` into `proc.stdin`.

        Closes stdin immediately when (1) `self.raw` switches to a new connection era (leaving the
        first new-era chunk retained at `self._raw_cursor` for run k+1 so ffmpeg flushes cleanly
        and LiveFeed emits EXT-X-DISCONTINUITY), (2) the atomic `era_ended` snapshot captured with
        the batch reaches `run_era` (so every final chunk of `run_era` is drained before closing),
        or (3) the cursor overran the ring (`skipped=True`, avoiding mid-GOP splicing)."""
        raw = self.raw
        run_era = None

        def set_cursor(val):
            with self.lock:
                if self.k == run_k:
                    self._raw_cursor = val

        try:
            while not self.stopped and proc.poll() is None:
                # While waiting for the first chunk of this run, ignore previous ended eras.
                known_ended = raw.ended_era if run_era is None else (run_era - 1)
                nxt, batch, ended, skipped, era_ended = raw.read_next(
                    cursor, timeout=0.5, known_ended_era=known_ended)
                if skipped and run_era is not None:
                    # Missed bytes mid-era: finish this run cleanly and start run k+1 at the new position.
                    set_cursor(batch[0][0] if batch else nxt)
                    break
                era_split = False
                for seq, era, _at, data in batch:
                    if run_era is None:
                        run_era = era
                    elif era != run_era:
                        # Reconnect boundary: retain this first new-era chunk for run k+1.
                        set_cursor(seq)
                        era_split = True
                        break
                    try:
                        proc.stdin.write(data)
                    except (BrokenPipeError, OSError):
                        # Run was killed (e.g. LIVE_GUARD or stop_proc); resume from next chunk.
                        set_cursor(raw.subscribe(back_seconds=0) if not self.stopped else seq)
                        return
                    cursor = seq + 1
                    set_cursor(cursor)
                if batch:
                    try:
                        proc.stdin.flush()
                    except (BrokenPipeError, OSError):
                        return
                if era_split:
                    break
                if run_era is not None and era_ended >= run_era:
                    # Atomic snapshot proved all chunks of run_era were in `batch` and are now written.
                    break
                if ended:
                    break
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def is_stale(self, now=None):
        """True once a feed that has produced segments goes FEED_STALE s without a new one."""
        now = time.time() if now is None else now
        return bool(self.seq) and (now - self.last_seg_at) >= FEED_STALE

    def attach(self, viewer):
        """Attach a LiveFill viewer (caller holds _feeds_lock). Returns initial seq cursor, or None
        if this feed already stopped."""
        with self.lock:
            if self.stopped:
                return None
            self.viewers.add(viewer)
            self.idle_since = None
            if not self.ring or self.is_stale():
                return self.seq
            want = (LIVE_BACK + LIVE_RESERVE + 4.0) if viewer.tv else (LIVE_BACK + 4.0)
            acc, cursor = 0.0, self.ring[-1][0]
            for entry in reversed(self.ring):
                cursor = entry[0]
                acc += entry[1]
                if acc >= want:
                    break
            return cursor

    def detach(self, viewer):
        cleanup = False
        with _feeds_lock:
            with self.lock:
                self.viewers.discard(viewer)
                if not self.viewers and not self.stopped:
                    if not self.seq or self.is_stale():
                        self.stopped = True
                        cleanup = True
                    else:
                        self.idle_since = time.time()
            if cleanup and self in _feeds:
                _feeds.remove(self)
        if cleanup:
            self._cleanup()

    def _expire_if_idle(self):
        cleanup = False
        with _feeds_lock:
            with self.lock:
                if not self.viewers and not self.stopped and self.idle_since and time.time() - self.idle_since >= FEED_LINGER:
                    self.stopped = True
                    cleanup = True
            if cleanup and self in _feeds:
                _feeds.remove(self)
        if cleanup:
            log(f"[feed-{self.fid}] idle for {FEED_LINGER:.0f} s: stopped")
            self._cleanup()

    def _cleanup(self):
        with self.lock:
            proc, self.proc = self.proc, None
            raw = self.raw
        if proc:
            stop_proc(proc, now=True)
        shutil.rmtree(self.dir, ignore_errors=True)
        if raw is not None:
            raw.detach(self)
        else:
            drop_lease(f"feed-{self.fid}")

    def failed(self):
        with self.lock:
            if self.stopped or (self.over is not None and not self.seq):
                return True
            if self.raw is not None and (self.raw.failed or (self.raw.stopped and not self.seq)):
                return True
            return False

    def snapshot(self, cursor):
        with self.lock:
            return [e for e in self.ring if e[0] >= cursor]

    def loop(self):
        while not self.stopped:
            time.sleep(0.25)
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - next tick tries again
                log(f"[feed-{self.fid}] live feed: {type(e).__name__}: {e}")

    def tick(self):
        expire = False
        nudge_raw = None
        silent = 0.0
        with self.lock:
            if self.stopped:
                return
            if not self.viewers and self.idle_since and time.time() - self.idle_since >= FEED_LINGER:
                expire = True
            elif self.proc:
                done = self.proc.poll() is not None
                self._take_locked(done)
                if done and self.over is None:
                    self._ended_locked()
                can_restart = self.seq and (self.raw is None or not self.raw.stopped)
                if self.over is not None and can_restart and time.time() >= self.next_at:
                    self._start_locked()
                if (self.raw is not None and self.seq and self.viewers
                        and STALL_RECONNECT > 0):
                    silent = time.time() - self.last_seg_at
                    if silent >= STALL_RECONNECT:
                        nudge_raw = self.raw
        if expire:
            self._expire_if_idle()
        elif nudge_raw is not None:
            self._maybe_nudge_raw(nudge_raw, silent)

    def _maybe_nudge_raw(self, raw, silent):
        nudge_raw(raw, silent, f"feed-{self.fid}")

    def _take_locked(self, done=False):
        try:
            with open(os.path.join(self.dir, f"r{self.k}.m3u8"), encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return False
        new, dur = False, None
        now = time.time()
        for line in lines:
            if line.startswith("#EXTINF:"):
                try:
                    dur = float(line[8:].split(",")[0])
                except ValueError:
                    dur = None
                continue
            m = re.fullmatch(rf"r{self.k}_(\d+)\.{self.ext}", line.strip())
            if not m or dur is None or int(m[1]) < self.taken:
                continue
            self.taken = int(m[1]) + 1
            if not 0 < dur <= LIVE_GUARD:
                log(f"[feed-{self.fid}] live run {self.k}: a {dur:.1f} s segment, the provider's "
                    "timestamps jumped; starting again")
                self.taken = 1 << 30
                stop_proc(self.proc, now=True)
                break
            if done and self.got and now - self.last_seg_at >= FILL_STALE:
                remove_file(os.path.join(self.dir, line.strip()))
                log(f"[feed-{self.fid}] live run {self.k}: its last {dur:.1f} s, from before the silence, left out")
                continue
            name = f"f{self.seq:06d}.{self.ext}"
            os.replace(os.path.join(self.dir, line.strip()), os.path.join(self.dir, name))
            init_name = f"init{self.k or ''}.mp4" if self.fmp4 else None
            disc = self.got == 0 and self.seq > 0
            self.ring.append([self.seq, dur, disc, init_name, name])
            self.ring_dur += dur
            gap = now - self.prev_at if self.prev_at else dur
            self.prev_at = now
            if init_name:
                self.init_refs[init_name] += 1
            self.seq += 1
            self.got += 1
            self.last_seg_at = now
            dlog("hit", f"[feed-{self.fid}] +seg seq={self.seq - 1} run={self.k} dur={dur:.2f}s "
                        f"since_prev={gap:.2f}s bytes={os.path.getsize(os.path.join(self.dir, name))} viewers={len(self.viewers)}")
            new = True
        cur_init = f"init{self.k or ''}.mp4" if self.fmp4 else None
        while self.ring_dur > FEED_KEEP and len(self.ring) > 25:
            _, old_dur, _, old_init, old_name = self.ring.popleft()
            self.ring_dur -= old_dur
            remove_file(os.path.join(self.dir, old_name))
            if old_init:
                self.init_refs[old_init] -= 1
                if self.init_refs[old_init] <= 0:
                    del self.init_refs[old_init]
                    if old_init != cur_init:
                        remove_file(os.path.join(self.dir, old_init))
        return new

    def _ended_locked(self):
        self.over = time.time()
        code = self.proc.returncode
        last = re.sub(r"\S+://\S+", "<source>", (self.stderr or ["no output"])[-1])
        self.fails = 0 if self.got else self.fails + 1
        if self.raw is not None:
            # RawChannel owns upstream retry backoff; restart the local pipe assembler right away
            # after a productive run (it waits cleanly on raw.read_next for the next era), or with
            # a short pause if the run produced nothing so a corrupt stream never tight-loops.
            delay = 0.0 if self.got else min(0.5 * self.fails, 5.0)
        else:
            delay = LIVE_RETRY[min(self.fails, len(LIVE_RETRY) - 1)]
        self.next_at = self.over + delay
        if self.seq:
            log(f"[feed-{self.fid}] live run {self.k} ended (exit {code}, {self.got} segments): {last[-200:]}; "
                f"next in {self.next_at - self.over:.0f} s")
        for name in os.listdir(self.dir):
            if name.startswith(f"r{self.k}_") or name == f"r{self.k}.m3u8":
                remove_file(os.path.join(self.dir, name))


class LiveFill:
    """A live channel's playlist written here instead of by ffmpeg (hls/start fill=1), so it goes on
    across a dropped connection, and next across a provider that stops sending.

    Why: ffmpeg's own reconnect (-reconnect_streamed, -reconnect_at_eof) let the new connection's
    timestamps into its playlist (-copyts): a 26-hour segment, and the TV gave up for good
    (2026-12-02). Its live fMP4 also moved TARGETDURATION between 3 and 6, which RFC 8216 6.2.1
    forbids. Here each connection is a run of ffmpeg writing a list of its own (build_hls_cmd run=k:
    r{k}.m3u8, r{k}_00000.ts, init{k}.mp4). Its segments are renamed into one numbering (seg00000.ts,
    so whatever read ffmpeg's index.m3u8 reads this one) and listed with EXT-X-DISCONTINUITY (and the
    run's own EXT-X-MAP) where a run begins. The target duration is only ever raised. A run ends when
    the provider closes the connection or goes quiet for -rw_timeout; the next starts at once, then
    LIVE_RETRY apart while the provider gives nothing.

    Gaps: when the player is about to run out (filler_due, counted from where it started), pieces of
    a card saying the provider stopped are listed, each behind an EXT-X-DISCONTINUITY, so the TV
    never sits on an unchanging playlist (an AirPlay TV quits on that). When video comes again it
    follows the card; the TV stays as far behind live as the card ran, which is a cushion for the next
    gap. After FILL_GIVE_UP s with nothing, a last card and EXT-X-ENDLIST (sess.over: "provider").

    The reserve: a TV's segments aren't listed as they come. They wait (held00000.ts) and release()
    lists them at the clock's pace, so its list gains a segment every couple of seconds through a
    provider's ordinary lulls, and the card is only for when the reserve is empty (LIVE_WAIT).

    The loading card (lead: the seconds of the channel that have to wait here before it's shown): a TV
    the server plays on starts on a card of ours while the reserve fills, so it's told to play at once
    and shows something while it waits (leading). The channel follows it behind one break."""

    def __init__(self, sess, out_dir, make_cmd, fmp4, size, spec=None, target=0, patient=0.0, tv=False, lead=0.0,
                 feed=None, cursor=0):
        self.sess, self.dir, self.make_cmd, self.fmp4, self.size = sess, out_dir, make_cmd, fmp4, size
        self.feed = feed        # shared upstream LiveFeed (None: standalone ffmpeg owned here)
        self.cursor = cursor    # next feed seq to pull into this viewer's reserve
        self.patient = patient  # s without video before a card may go in (FILL_PATIENT; 0: a TV that quits)
        self.waits = patient    # ... when it's read by a phone or a computer (reader)
        self.read_by = None     # who asked for its files last
        self.served = tv        # the server plays it on a TV (fill=1): a TV's from the start
        self.tv = tv            # a TV reads it: its video waits in the reserve and is listed at the clock's pace
        self.read = False       # its list has been asked for
        self.last_poll = 0.0    # when a player last fetched the playlist (index.m3u8)
        self.last_seg = None    # (segment number, wall time) of the last segment asked for
        self.stamped = False    # a segment's first stamp has been moved for a TV (first_gap): logged once
        self.held = collections.deque()  # the reserve: [seconds, starts a run, its init, file] not listed yet
        self.reserve = 0.0      # ... in seconds
        self.h = 0              # the next held file's number
        self.due = 0.0          # when the reserve's next segment goes into the list
        self.lead_at = lead     # the loading card runs until this many seconds of the channel wait (LIVE_LEAD)
        self.lead = bool(lead and tv and spec)  # the loading card is on: nothing of the channel is listed yet
        self.lead_proc = None   # the ffmpeg making it
        self.lead_since = None  # when the channel's first video was here, and the card was wanted
        self.lead_due = 0.0     # when its next piece goes into the list
        self.led = 0            # its pieces listed, until the channel's first segment follows them
        self.lead_end = 0       # the number of the first segment after its pieces
        self.spec = spec        # what filler pieces are made as (filler_spec); None: no filler
        self.ext = "m4s" if fmp4 else "ts"
        self.lock = threading.Lock()
        self.k = -1             # the run going now
        self.proc = None
        self.taken = 0          # the run's own segments renamed so far
        self.got = 0            # ... of them listed (a run that got none was a failed try)
        self.over = None        # when the run ended (None while it's going)
        self.fails = 0          # runs in a row that got nothing
        self.next_at = 0.0      # when the next run may start
        self.listed = collections.deque()  # [number, seconds, starts a run, its init] in index.m3u8
        self.gone = collections.deque()    # numbers out of the list, their files kept a moment for late players
        self.n = 0              # the next segment's number
        self.dseq = 0           # EXT-X-DISCONTINUITY tags gone from the top of the list
        # The length segments are cut to, from the start: the first one is often shorter, and a
        # target that grew from 2 to 4 in the first seconds broke RFC 8216 6.2.1 for nothing.
        self.target = target
        self.stopped = False
        self.clock = 0.0        # where the playlist's video ends, on its own clock (real and filler)
        self.starts = {}        # segment number: where it starts on that clock (while it's listed)
        self.began = None       # (where, when) the player started: its first segment asked for
        self.last_real = time.time()  # when the provider's video was last listed
        self.gap = 0            # filler pieces listed since then
        self.gap_key = "provider"
        self.pieces = {}        # piece k (or (cause_key, k)) of a gap (or "end"), made once: (folder, seconds)
        self.making = False     # a piece being made now
        self.gave_up = False
        self.playlist_gen = 0   # times index.m3u8 changed (a hit line's changed=)

    def start(self):
        """The next run of ffmpeg (or attach to a shared LiveFeed)."""
        if self.feed:
            if self.lead and self.lead_proc is None:
                self.make_lead()
            return self.feed.proc
        self.k += 1
        self.taken = self.got = 0
        self.over = None
        self.proc = subprocess.Popen(self.make_cmd(self.k), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.sess.proc = self.proc
        watch_stderr(self.sess, self.proc)
        if self.lead and self.k == 0:
            self.make_lead()
        return self.proc

    def make_lead(self):
        """Starts the loading card's run of ffmpeg, beside the channel's first: its first pieces are
        made by the time the channel's first video is here."""
        out = os.path.join(self.dir, "lead")
        os.makedirs(out, exist_ok=True)
        try:
            with open(os.path.join(out, "err.txt"), "wb") as err:
                self.lead_proc = subprocess.Popen(lead_cmd(self.spec, out), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                  stderr=err, preexec_fn=lambda: os.nice(5))
        except OSError as e:
            self.no_lead(f"{type(e).__name__}: {e}")

    def no_lead(self, why):
        """No loading card after all: the TV's list waits LIVE_WAIT s with nothing on the TV, as before."""
        self.lead = False
        if self.lead_proc and self.lead_proc.poll() is None:
            stop_proc(self.lead_proc, now=True)
        try:
            with open(os.path.join(self.dir, "lead", "err.txt"), encoding="utf-8", errors="replace") as f:
                said = " | ".join(f.read().strip().splitlines()[-2:])[-300:]
        except OSError:
            said = ""
        log(f"[{self.sess.label}] no loading card ({why}): the TV waits for the channel as before" + (f". ffmpeg: {said}" if said else ""))

    def lead_made(self):
        """The loading card's pieces finished so far, from its run's own list: [(file, seconds)]."""
        try:
            with open(os.path.join(self.dir, "lead", "p.m3u8"), encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return []
        made, dur = [], None
        for line in lines:
            if line.startswith("#EXTINF:"):
                try:
                    dur = float(line[8:].split(",")[0])
                except ValueError:
                    dur = None
            elif line.strip() and not line.startswith("#") and dur is not None:
                made.append((line.strip(), dur))
                dur = None
        return made

    def leading(self, now):
        """The loading card, while it's on. True if the list changed.

        Nothing is listed before the channel's first video is here: a channel that never sends any
        is an error, as it always was (hls_start). Then FILL_LOW s of the card at once, and a piece
        whenever the TV is guessed to hold less than that or one has played, so the TV keeps that
        much in hand and its list keeps gaining a piece (an AirPlay TV quits on a list that stands
        still). The channel's video waits in the reserve meanwhile. The card is over when lead_at s
        of the channel wait, or when it has run out (LEAD_LONGEST): release() then lists the channel
        behind it, the first LIVE_BACK s of what the TV holds at once and the rest at the clock's pace.

        Counted in seconds of video and not on the clock, so a connection that brings little at
        first gets the same reserve as one that brings a lot, a little later."""
        if not self.held and not self.led:
            return False
        made = self.lead_made()
        done = self.lead_proc is None or self.lead_proc.poll() is not None
        if not self.led:
            if self.lead_since is None:
                self.lead_since = now
            first = math.ceil(FILL_LOW / FILL_PIECE)
            if len(made) < first:
                if done or now - self.lead_since > LEAD_PATIENCE:
                    self.no_lead("ffmpeg made none" if done else f"its first pieces took over {LEAD_PATIENCE:.0f} s")
                return False
            for _ in range(first):
                self.add_lead(made)
            self.lead_due = now + FILL_PIECE
            return True
        if self.reserve >= self.lead_at or (done and self.led >= len(made)):
            return self.lead_over(now, done, "" if self.reserve >= self.lead_at else f"the card ran out before {self.lead_at:.0f} s were here")
        listed = False
        while True:
            left = self.clock - (self.began[0] + now - self.began[1]) if self.began else self.clock
            if not (left < FILL_LOW or (self.read and now >= self.lead_due)):
                break
            if self.led >= len(made):
                # A piece is due and isn't made: the card comes slower than it plays (a busy server).
                # The gap card is held off while this one is on, so the list would stand still until
                # the TV quit. The channel, with less behind it, is better than that.
                self.lead_over(now, done, f"the card ran out before {self.lead_at:.0f} s were here" if done else "the card came slower than it plays")
                break
            self.lead_due = now + self.add_lead(made)
            listed = True
        return listed

    def lead_over(self, now, done, why):
        """The loading card is over: release() lists the channel behind it from here."""
        self.lead = False
        if not done:
            stop_proc(self.lead_proc, now=True)
        log(f"[{self.sess.label}] the channel follows the loading card: {self.reserve:.0f} s of it waiting "
            f"{now - self.lead_since:.0f} s after its first video, {self.led} pieces of the card" + (f" ({why})" if why else ""))
        return False

    def add_lead(self, made):
        """Lists the loading card's next piece. No break in front of it: it follows on from the last."""
        name, dur = made[self.led]
        folder = os.path.join(self.dir, "lead")
        if self.fmp4 and not self.led:
            shutil.copyfile(os.path.join(folder, "init.mp4"), os.path.join(self.dir, "initlead.mp4"))
        shutil.copyfile(os.path.join(folder, name), os.path.join(self.dir, f"seg{self.n:05d}.{self.ext}"))
        self.list_one(dur, False, "initlead.mp4" if self.fmp4 else None)
        self.led += 1
        self.lead_end = self.n
        return dur

    def loop(self):
        while not self.stopped:
            time.sleep(0.25)
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the next tick tries again
                log(f"[{self.sess.label}] live list: {type(e).__name__}: {e}")

    def tick(self):
        """Lists what the run has made since the last tick; when it has ended, starts the next. Also
        called by hls_start while it waits for the first segments, so starting is no slower."""
        if self.feed:
            check_pending(self.sess)
            self.feed.tick()
            items = self.feed.snapshot(self.cursor)
            detach = False
            with self.lock:
                if self.stopped or self.gave_up:
                    return
                self.take_feed(items)
                if self.advance(time.time()):
                    self.write()
                now = time.time()
                if self.spec and self.n and now - self.last_real > FILL_GIVE_UP:
                    self._give_up_locked()
                    detach = True
                else:
                    least = min(FILL_STALE, max(3.0, 1.5 * self.target)) if self.tv else max(3.0, 1.5 * self.target)
                    if self.spec and not self.making and not self.held and not self.lead and filler_due(
                            self.clock, self.began, now, now - self.last_real, least,
                            patient=self.patient, put=self.gap, stale=FILL_STALE if self.tv else 0.0):
                        self.fill_gap()
            if detach:
                self.feed.detach(self)
            return
        check_pending(self.sess)
        with self.lock:
            if self.stopped or self.gave_up or not self.proc:
                return
            done = self.proc.poll() is not None  # first: a list read after it ended is its last
            self.take(done)
            if self.advance(time.time()):
                self.write()
            if done and self.over is None:
                self.ended()
            now = time.time()
            if self.spec and self.n and now - self.last_real > FILL_GIVE_UP:
                return self.give_up()
            # Quiet for longer than one and a half segments, when a player starts to worry (-12888).
            # Never while the reserve has video: the card is for when there is none.
            # For a TV, cap `least` at FILL_STALE so LIVE_TV_TARGET (6 s) doesn't push the card
            # past FILL_STALE (6 s) and let an AirPlay TV hit three unchanged polls.
            least = min(FILL_STALE, max(3.0, 1.5 * self.target)) if self.tv else max(3.0, 1.5 * self.target)
            if self.spec and not self.making and not self.held and not self.lead and filler_due(
                    self.clock, self.began, now, now - self.last_real, least,
                    patient=self.patient, put=self.gap, stale=FILL_STALE if self.tv else 0.0):
                self.fill_gap()
            # Nothing listed yet: hls_start says what went wrong, as it always has.
            if self.over is not None and self.n and now >= self.next_at:
                self.start()

    def advance(self, now):
        """What the list gains now: the loading card while it's on, and from the moment it's over the
        channel out of the reserve. True if it gained anything."""
        moved = self.leading(now) if self.lead else False
        return (not self.lead and self.release(now)) or moved

    def reader(self, ua):
        """Who asks for its files now. A phone's channel handed to a TV (AirPlay: the TV fetches the
        same playlist) is a TV's from then on, and a phone's again when the phone takes it back."""
        self.read = True
        dev = next((name for k, name in UA_DEVICES if k in ua), "")
        if not self.waits or dev == self.read_by:
            return
        self.read_by = dev
        self.patient = self.waits if dev in FILL_PATIENT_DEVICES else 0.0
        self.tv = self.served or not self.patient
        log(f"[{self.sess.label}] read by {short_ua(ua) or '?'} ({ua[:70]}): the card "
            + (f"waits {self.patient:.0f} s" if self.patient else "goes in before it runs out"))

    def prepare(self):
        """Makes a gap's first piece ahead, so the card is ready the moment it's due."""
        with self.lock:
            if not self.spec or self.making or self.stopped:
                return
            self.making = True

        def run():
            try:
                self.piece(0)
            except Exception as e:  # noqa: BLE001 - made again when it's due
                log(f"[{self.sess.label}] gap card: {type(e).__name__}: {e}")
            finally:
                self.making = False
        threading.Thread(target=run, daemon=True).start()

    def back(self):
        """How far back from the newest video listed a player starts (EXT-X-START). A TV that hasn't
        started has only been listed what it's to start with (release), so it starts at the first
        second of that: every second it skipped would be a second less in reserve for good.
        (For two days it skipped the first segment, a guess at why the onn Roku TV flashed single
        frames. That was the first two pictures' stamps, whichever segment it starts on: first_gap.)"""
        if self.tv and not self.began:
            # (The loading card's first seconds are fewer than LIVE_BACK: the list's own length, then.)
            return self.clock if self.lead or self.led else max(LIVE_BACK, self.clock)
        return LIVE_BACK

    def asked(self, n):
        """A player asked for segment n: the first one is where it started (filler_due)."""
        now = time.time()
        self.last_seg = (n, now)
        at = self.starts.get(n)
        if self.began is None and at is not None:
            self.began = (at, now)
            if n < self.lead_end:
                log(f"[{self.sess.label}] the TV starts on the loading card, {(self.lead_end - n) * FILL_PIECE:.0f} s of it listed, "
                    f"{self.reserve:.0f} s of the channel waiting")
                return
            # What it has in hand as it starts: the number that decides whether a channel that
            # comes in pieces (CNN: 4 to 8 s about every 6 s) runs dry before the next one.
            log(f"[{self.sess.label}] the player starts {self.clock - at:.0f} s back from the newest video "
                f"({len(self.listed)} segments listed)")

    def gap_cause(self, check_net=True):
        raw = self.feed.raw if self.feed is not None else None
        return gap_reason(raw, check_net=check_net)

    def piece(self, k, cause=None):
        """Piece k of a gap's card (its clock from k * FILL_PIECE s; "end": the last card), made once
        and kept: (folder, seconds). Every gap's piece 0 is the same, so it's made ahead (hls_start)."""
        key, msg = cause or ("provider", DEFAULT_GAP_MSG)
        cache_key = k if key == "provider" else (key, k)
        if cache_key in self.pieces:
            return self.pieces[cache_key]
        folder_name = str(k) if key == "provider" else f"{key}_{k}"
        out = os.path.join(self.dir, "fill", folder_name)
        os.makedirs(out, exist_ok=True)
        clock_from = 0 if k == "end" else int(k * FILL_PIECE)
        if key == "provider":
            cmd = filler_cmd(self.spec, out, clock_from, k == "end")
        else:
            cmd = filler_cmd(self.spec, out, clock_from, k == "end", msg)
        began = time.time()
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           preexec_fn=lambda: os.nice(5))
        if p.returncode != 0:
            raise RuntimeError(f"filler piece {k}: {p.stderr.decode(errors='replace').strip()[-300:]}")
        dur = FILL_PIECE
        if self.spec["fmp4"]:
            with open(os.path.join(out, "p.m3u8"), encoding="utf-8") as f:
                dur = float(re.search(r"#EXTINF:([\d.]+)", f.read())[1])
        if k in (0, "end"):
            log(f"[{self.sess.label}] gap card piece {k} ({key}) made in {time.time() - began:.2f} s")
        self.pieces[cache_key] = (out, dur)
        return self.pieces[cache_key]

    def fill_gap(self, final=False):
        """Lists the next piece of the card, made on a thread of its own (a 4K HEVC piece takes most of
        a second) while the player still has FILL_LOW s in hand."""
        self.making = True
        k, since = ("end" if final else self.gap), self.last_real

        def run():
            try:
                cause = self.gap_cause(check_net=True)
                folder, dur = self.piece(k, cause=cause)
                with self.lock:
                    # Video came while it was made: the game goes on, not the card.
                    if self.stopped or (not final and (self.gave_up or self.last_real != since)):
                        return
                    if self.gap == 0:
                        self.gap_key = cause[0]
                        log(f"[{self.sess.label}] gap: no video for "
                            f"{time.time() - self.last_real:.0f} s ({cause[0]}: {cause[1]}), the card goes in")
                    elif cause[0] != self.gap_key:
                        self.gap_key = cause[0]
                        log(f"[{self.sess.label}] gap cause updated ({cause[0]}: {cause[1]})")
                    self.add_piece(folder, dur)
                    if final:
                        for _ in range(2):  # 6 s of the last card, then the end
                            self.add_piece(folder, dur)
                    self.write()
            except Exception as e:  # noqa: BLE001 - the next tick tries again
                log(f"[{self.sess.label}] gap card: {type(e).__name__}: {e}")
            finally:
                self.making = False
        threading.Thread(target=run, daemon=True).start()

    def add_piece(self, folder, dur):
        if self.fmp4:
            init = os.path.join(self.dir, "initfill.mp4")
            if not os.path.exists(init):
                shutil.copyfile(os.path.join(folder, "init.mp4"), init)
        shutil.copyfile(os.path.join(folder, "p0.m4s" if self.fmp4 else "seg.ts"),
                        os.path.join(self.dir, f"seg{self.n:05d}.{self.ext}"))
        self.list_one(dur, True, "initfill.mp4" if self.fmp4 else None)
        self.gap += 1

    def aim(self, dur):
        """The target duration, raised for a segment this long. As the channel's video comes in, not
        when it's listed: behind the loading card a TV had been given a list that said 2 s (the card's
        pieces) before the channel's first 2.5 s segment was listed and made it 3 (ESPN News on an onn
        Roku TV, 2026-12-09, which played on), and RFC 8216 6.2.1 says it never changes. A list that
        hasn't been given out says nothing yet."""
        if round(dur) > self.target:
            if self.target and self.n:
                log(f"[{self.sess.label}] live target duration {self.target} -> {round(dur)} s")
            self.target = max(1, round(dur))  # rounded as ffmpeg does it

    def list_one(self, dur, disc, init):
        self.listed.append([self.n, dur, disc, init])
        self.starts[self.n] = self.clock
        self.clock += dur
        self.aim(dur)
        self.n += 1
        while len(self.listed) > self.size:
            n, _, gone_disc, _ = self.listed.popleft()
            self.dseq += gone_disc
            self.gone.append(n)
            self.starts.pop(n, None)
        while len(self.gone) > 3:
            remove_file(os.path.join(self.dir, f"seg{self.gone.popleft():05d}.{self.ext}"))

    def _give_up_locked(self):
        """FILL_GIVE_UP s with nothing from the provider: the last card, then the playlist ends."""
        self.gave_up = True
        self.lead = False
        if not self.feed and self.proc:
            stop_proc(self.proc, now=True)
        if self.lead_proc and self.lead_proc.poll() is None:
            stop_proc(self.lead_proc, now=True)
        self.sess.over = "provider"
        log(f"[{self.sess.label}] gave up: no video from the provider for {time.time() - self.last_real:.0f} s")
        self.fill_gap(final=True)  # a piece on its way isn't listed (gave_up): the last card follows
        self.sess.ended = time.time()

    def give_up(self):
        self._give_up_locked()
        if self.feed:
            self.feed.detach(self)

    def take_feed(self, items):
        """Pull new segments from our shared LiveFeed into this viewer's reserve via hardlinks."""
        new = False
        for seq, dur, disc, init_name, seg_name in items:
            if seq < self.cursor:
                continue
            self.cursor = seq + 1
            src = os.path.join(self.feed.dir, seg_name)
            name = f"held{self.h:05d}.{self.ext}"
            try:
                link_or_copy(src, os.path.join(self.dir, name))
            except FileNotFoundError:
                continue
            self.h += 1
            if init_name:
                init_dst = os.path.join(self.dir, init_name)
                if not os.path.exists(init_dst):
                    try:
                        link_or_copy(os.path.join(self.feed.dir, init_name), init_dst)
                    except FileNotFoundError:
                        pass
                # split_file reads init.mp4 for main.m3u8; ensure it exists even when joining run 1+.
                base_init = os.path.join(self.dir, "init.mp4")
                if init_name != "init.mp4" and not os.path.exists(base_init) and os.path.exists(init_dst):
                    link_or_copy(init_dst, base_init)
            # Never start a brand-new viewer's playlist with EXT-X-DISCONTINUITY.
            first = bool(disc) and (self.n > 0 or bool(self.held))
            # [seconds, starts a run, its init, file, the feed's seq it came by] (a hit line says it)
            self.held.append([dur, first, init_name, name, seq])
            self.reserve += dur
            self.aim(dur)
            new = True
        while self.reserve > RESERVE_MAX and len(self.held) > 1:
            dur, _, _, name, _ = self.held.popleft()
            self.reserve -= dur
            self.held[0][1] = True  # what follows doesn't follow on
            remove_file(os.path.join(self.dir, name))
            log(f"[{self.sess.label}] more than {RESERVE_MAX:.0f} s waiting: {dur:.1f} s of the oldest dropped")
        return new

    def take(self, done=False):
        """The run's new segments, renamed and added to the list. True if there were any. done: the
        run has ended; what it wrote last while the card is on is its leftover from before the
        silence (ffmpeg flushes it on the way out), and it isn't listed: game, card, 3 s of the old
        game, card again looked broken (2026-12-03)."""
        try:
            with open(os.path.join(self.dir, f"r{self.k}.m3u8"), encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return False
        new, dur = False, None
        for line in lines:
            if line.startswith("#EXTINF:"):
                try:
                    dur = float(line[8:].split(",")[0])
                except ValueError:
                    dur = None
                continue
            m = re.fullmatch(rf"r{self.k}_(\d+)\.{self.ext}", line.strip())
            if not m or dur is None or int(m[1]) < self.taken:
                continue
            self.taken = int(m[1]) + 1
            if not 0 < dur <= LIVE_GUARD:
                log(f"[{self.sess.label}] live run {self.k}: a {dur:.1f} s segment, the provider's "
                    "timestamps jumped; starting again")
                self.taken = 1 << 30
                stop_proc(self.proc, now=True)
                break
            # (a new run's first video is new, however soon it ended; so is what follows it into the reserve)
            if done and self.gap and self.got and not self.held:
                remove_file(os.path.join(self.dir, line.strip()))
                log(f"[{self.sess.label}] live run {self.k}: its last {dur:.1f} s, from before the silence, left out")
                continue
            # Into the reserve under a name of its own (a run's files are cleared when it ends).
            name = f"held{self.h:05d}.{self.ext}"
            self.h += 1
            os.replace(os.path.join(self.dir, line.strip()), os.path.join(self.dir, name))
            self.held.append([dur, self.got == 0 and (self.n > 0 or bool(self.held)), f"init{self.k or ''}.mp4" if self.fmp4 else None, name, None])
            self.reserve += dur
            self.aim(dur)
            self.got += 1
            new = True
        while self.reserve > RESERVE_MAX and len(self.held) > 1:
            dur, _, _, name, _ = self.held.popleft()
            self.reserve -= dur
            self.held[0][1] = True  # what follows doesn't follow on
            remove_file(os.path.join(self.dir, name))
            log(f"[{self.sess.label}] more than {RESERVE_MAX:.0f} s waiting: {dur:.1f} s of the oldest dropped")
        return new

    def release(self, now):
        """The reserve into the list. True if anything was listed. A phone or a computer gets it all at
        once, as it came. A TV gets its first LIVE_BACK s at once and the rest at the clock's pace from
        when it first asks for the list (before that it would only push the start further from what
        waits here), and at once whenever it's guessed to hold less than LIVE_BACK s."""
        listed = False
        while self.held:
            if self.tv:
                left = self.clock - (self.began[0] + now - self.began[1]) if self.began else self.clock
                if not (left < LIVE_BACK or (self.read and now >= self.due)):
                    break
            dur, first, init, name, fseq = self.held.popleft()
            self.reserve = self.reserve - dur if self.held else 0.0
            os.replace(os.path.join(self.dir, name), os.path.join(self.dir, f"seg{self.n:05d}.{self.ext}"))
            dlog("hit", f"[{self.sess.label}] pub n={self.n} feed_seq={fseq} dur={dur:.2f}s reserve={self.reserve:.1f}s "
                        f"in_hand={self.clock - (self.began[0] + (now - self.began[1])) if self.began else self.clock:.1f}s "
                        f"due_lag_ms={(now - self.due) * 1000:.0f}")
            # A break where a run begins, and where the provider's video follows a card (the gap
            # card's pieces, or the loading card).
            self.list_one(dur, first or self.gap > 0 or self.led > 0, init)
            self.led = 0
            if self.gap:
                log(f"[{self.sess.label}] gap over: video again after {now - self.last_real:.0f} s, "
                    f"{self.gap} pieces of the card")
            self.gap = 0
            self.last_real = now
            # Advance on the video clock instead of `now + dur` when triggered by `due`, so 0.25 s
            # tick jitter doesn't accumulate into uneven ~6% late releases on 2 s segments.
            self.due = self.due + dur if (self.read and self.due and 0 <= now - self.due < dur) else now + dur
            listed = True
        return listed

    def write(self):
        lines = ["#EXTM3U", "#EXT-X-VERSION:7" if self.fmp4 else "#EXT-X-VERSION:6",
                 f"#EXT-X-TARGETDURATION:{self.target}", f"#EXT-X-MEDIA-SEQUENCE:{self.listed[0][0]}"]
        if self.dseq:
            lines.append(f"#EXT-X-DISCONTINUITY-SEQUENCE:{self.dseq}")
        lines.append("#EXT-X-INDEPENDENT-SEGMENTS")
        at = None
        for n, dur, disc, init in self.listed:
            if disc:
                lines.append("#EXT-X-DISCONTINUITY")
            if init != at:
                lines.append(f'#EXT-X-MAP:URI="{init}"')
                at = init
            lines += [f"#EXTINF:{dur:.6f},", f"seg{n:05d}.{self.ext}"]
        if self.gave_up:
            lines.append("#EXT-X-ENDLIST")
        path = os.path.join(self.dir, "index.m3u8")
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(path + ".tmp", path)
        self.playlist_gen += 1

    def ended(self):
        """The run is over: say why, clear what it left, and set when the next may start."""
        self.over = time.time()
        code = self.proc.returncode
        last = re.sub(r"\S+://\S+", "<source>", (self.sess.stderr or ["no output"])[-1])
        self.fails = 0 if self.got else self.fails + 1
        self.next_at = self.over + LIVE_RETRY[min(self.fails, len(LIVE_RETRY) - 1)]
        if self.n:
            log(f"[{self.sess.label}] live run {self.k} ended (exit {code}, {self.got} segments): {last[-200:]}; "
                f"next in {self.next_at - self.over:.0f} s")
        for name in os.listdir(self.dir):
            if name.startswith(f"r{self.k}_") or name == f"r{self.k}.m3u8":
                remove_file(os.path.join(self.dir, name))

    def stop(self):
        with self.lock:
            if not self.stopped and self.n:
                now = time.time()
                seg = f"seg{self.last_seg[0]:05d} ({now - self.last_seg[1]:.0f} s ago)" if self.last_seg else "none"
                poll = f"{now - self.last_poll:.0f} s ago" if self.last_poll else "never"
                log(f"[{self.sess.label}] live stop: listed={self.clock:.1f} s ({self.n} segs, target={self.target}), "
                    f"reserve={self.reserve:.1f} s, last_seg={seg}, last_list={poll}")
            self.stopped = True
            if not self.feed and self.proc:
                stop_proc(self.proc, now=True)
            if self.lead_proc and self.lead_proc.poll() is None:
                stop_proc(self.lead_proc, now=True)
        if self.feed:
            self.feed.detach(self)


def frame_source(s, t):
    """The segment a session has already made that holds second t of its clock: (which one,
    ffmpeg's input for it), or None. Only what's on disk and finished: nothing is started, woken
    or waited for, and the session isn't told anyone asked."""
    v = s.vod
    if v:
        j = max(0, bisect.bisect_right(v.segs, t, key=lambda seg: seg[0]) - 1)
        with v.lock:
            name = v.done.get(j)
        return (j, os.path.join(v.dir, name)) if name else None
    try:
        with open(os.path.join(s.hls_dir, "index.m3u8"), encoding="utf-8") as f:
            lines = f.read().split("\n")
    except OSError:
        return None
    segs, long, init = [], 0.0, "init.mp4"
    for line in lines:
        if line.startswith("#EXTINF:"):
            try:
                long = float(line[8:].split(",")[0])
            except ValueError:
                long = 0.0
        elif line.startswith("#EXT-X-MAP:"):  # a LiveFill: each run has its own header
            init = (re.search(r'URI="([^"]+)"', line) or [None, init])[1]
        elif re.fullmatch(r"seg\d+\.(ts|m4s)", line.strip()):
            segs.append((line.strip(), long, init))
    if not segs:
        return None
    if not s.dur:
        name, _, init = segs[max(0, len(segs) - 3)]  # a channel: a player is a few segments behind the newest
    else:
        (name, _, init), at = segs[-1], 0.0
        for seg in segs:  # a movie made from where it was asked: the playlist's clock starts at 0
            if t < at + seg[1]:
                name, _, init = seg
                break
            at += seg[1]
    path = os.path.join(s.hls_dir, name)
    if name.endswith(".m4s"):  # fMP4: the header is its own file
        path = f"concat:{os.path.join(s.hls_dir, init)}|{path}"
    return name, path


_frame_maps = []  # [True or False], once asked: can this ffmpeg map HDR colours (zscale, tonemap)?


def frame_maps():
    if not _frame_maps:
        try:
            out = subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        _frame_maps.append(bool(re.search(r"\bzscale\b", out) and re.search(r"\btonemap\b", out)))
    return _frame_maps[0]


def make_frame(src, hdr, data=None):
    """One JPEG of a segment's first picture (segments start on a keyframe, and only keyframes are
    decoded), FRAME_WIDTH wide. None if it can't be made, for any reason. Run at low priority:
    the streams come first. HDR is mapped to a phone's colours where this ffmpeg can, and comes
    as it is (pale) where it can't. data: the file itself, for src "pipe:0" (what StreamFrames
    kept: cut off after its first picture, so ffmpeg ends complaining and the JPEG is what counts)."""
    def run(vf):
        cmd = [FFMPEG, "-v", "error", "-nostdin", "-threads", "2", "-skip_frame", "nokey", "-i", src,
               "-an", "-sn", "-frames:v", "1", "-vf", vf, "-q:v", "6", "-f", "mjpeg", "pipe:1"]
        if shutil.which("nice"):
            cmd = ["nice", "-n", "10"] + cmd
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=FRAME_TIMEOUT,
                               **({"stdin": subprocess.DEVNULL} if data is None else {"input": data}))
        except (OSError, subprocess.SubprocessError):
            return None
        whole = r.stdout[:2] == b"\xff\xd8" and r.stdout[-2:] == b"\xff\xd9" and len(r.stdout) > 500
        return r.stdout if whole and (r.returncode == 0 or data is not None) else None
    small = f"scale={FRAME_WIDTH}:-2"
    return (hdr and frame_maps() and run(small + FRAME_HDR)) or run(small)


class StreamFrames:
    """What a picture of an fMP4 stream can be made from, kept as the stream goes by on its way to
    a TV (a Chromecast's cast: /stream writes no files, so there'd be nothing to take one from).
    Fragments start on a keyframe, so of one fragment every KEEP_EVERY seconds this keeps the moof
    and the start of its mdat, up to the end of that first picture: a few hundred KB, KEEP_BYTES in
    all, the oldest dropped. With the header (ftyp + moov) in front, that's a file ffmpeg reads one
    picture out of. feed() only counts bytes past everything else, and anything it doesn't expect
    switches it off for good: the stream is never its business."""

    KEEP_EVERY = 4.0
    KEEP_BYTES = 16 << 20
    HEAD_MAX = 3 << 20  # a first picture bigger than this isn't kept

    def __init__(self):
        self.init = b""                   # ftyp + moov, as they came
        self.heads = collections.deque()  # (seconds on the stream's clock, moof + start of its mdat)
        self.bytes = 0
        self.off = False
        self.lock = threading.Lock()
        self._box = bytearray()  # the box being read: its header, then all of one that's kept
        self._need = 8           # how much of it is wanted before looking at it again
        self._skip = 0           # bytes of the box under way that only pass by
        self._at = "header"      # header, whole (a box kept whole), or mdat (the start of one)
        self._kind, self._size = "", 0
        self._moof = None        # the fragment whose mdat comes next: (seconds, moof, how much of the mdat)
        self._video = self._scale = self._last = None

    def clear(self):
        with self.lock:
            self.off, self.init, self.bytes = True, b"", 0
            self.heads.clear()
            self._box = bytearray()

    def feed(self, chunk):
        if self.off:
            return
        try:
            self._feed(memoryview(chunk))
        except Exception:  # noqa: BLE001 - not a stream as ffmpeg writes them here: no pictures of it
            self.clear()

    def _feed(self, chunk):
        i, n = 0, len(chunk)
        while i < n:
            if self._skip:
                step = min(self._skip, n - i)
                self._skip -= step
                i += step
                continue
            take = min(self._need - len(self._box), n - i)
            self._box += chunk[i:i + take]
            i += take
            if len(self._box) >= self._need:
                self._ready()

    def _next(self, skip=0):
        self._box, self._need, self._skip, self._at = bytearray(), 8, skip, "header"

    def _ready(self):
        box = self._box
        if self._at == "header":
            size, kind = struct.unpack_from(">I4s", box)
            if size == 1 and len(box) < 16:
                self._need = 16
                return
            if size == 1:
                size = struct.unpack_from(">Q", box, 8)[0]
            if size < len(box):
                raise ValueError("a box with no size")
            self._kind, self._size = kind.decode("latin-1"), size
            if self._kind in ("ftyp", "moov", "moof"):
                if size > (1 << 20 if self._kind == "moof" else 4 << 20):
                    raise ValueError("too big to keep")
                self._at, self._need = "whole", size
                if len(box) >= size:
                    self._ready()
            elif self._kind == "mdat" and self._moof and len(box) < self._moof[2] <= size:
                self._at, self._need = "mdat", self._moof[2]
            else:
                self._moof = None
                self._next(size - len(box))
        elif self._at == "whole":
            data = bytes(box)
            if self._kind == "moof":
                self._moof = self._fragment(data)
            elif not self.heads and self._video is None:
                self.init += data
                if self._kind == "moov":
                    self._header()
            self._next()
        else:  # the start of a kept fragment's mdat: its first picture is all here
            t, moof, want = self._moof
            head = moof + bytes(box[:want])
            with self.lock:
                self.heads.append((t, head))
                self.bytes += len(head)
                while self.bytes > self.KEEP_BYTES and len(self.heads) > 1:
                    self.bytes -= len(self.heads.popleft()[1])
            self._last, self._moof = t, None
            self._next(self._size - len(box))

    def _header(self):
        init = self.init
        self._video = mp4_track(init, "vide")
        trak = next(trak for tid, trak in mp4_traks(init) if tid == self._video)
        mdhd = mp4_child(init, mp4_child(init, trak, "mdia"), "mdhd")
        self._scale = struct.unpack_from(">I", init, mdhd[2] + (20 if init[mdhd[2]] == 1 else 12))[0]
        if not self._scale:
            raise ValueError("no clock")

    def _fragment(self, moof):
        """(seconds, moof, how much of the mdat after it holds the first picture), or None for a
        fragment that isn't kept: too soon after the last, or its first picture too big."""
        top = mp4_inside(moof)[0]
        for traf in (x for x in mp4_inside(moof, top[2], top[3]) if x[0] == "traf"):
            tfhd = mp4_child(moof, traf, "tfhd")
            flags = struct.unpack_from(">I", moof, tfhd[2])[0] & 0xFFFFFF
            if struct.unpack_from(">I", moof, tfhd[2] + 4)[0] != self._video:
                continue
            if flags & 0x1:
                raise ValueError("offsets from the start of the file")
            tfdt, trun = mp4_child(moof, traf, "tfdt"), mp4_child(moof, traf, "trun")
            t = struct.unpack_from(">Q" if moof[tfdt[2]] == 1 else ">I", moof, tfdt[2] + 4)[0] / self._scale
            if self._last is not None and self._last <= t < self._last + self.KEEP_EVERY - 0.05:
                return None
            f = struct.unpack_from(">I", moof, trun[2])[0] & 0xFFFFFF
            if not f & 0x1:
                raise ValueError("a sample run with no data offset")
            start = struct.unpack_from(">i", moof, trun[2] + 8)[0] - len(moof)  # into the mdat box, its header counted
            if f & 0x200:
                size = struct.unpack_from(">I", moof, trun[2] + 12 + 4 * bool(f & 0x4) + 4 * bool(f & 0x100))[0]
            elif flags & 0x10:
                size = struct.unpack_from(">I", moof, tfhd[2] + 8 + 4 * bool(flags & 0x2) + 4 * bool(flags & 0x8))[0]
            else:
                raise ValueError("no sample sizes")
            if start < 8 or not 0 < size or start + size > self.HEAD_MAX:
                return None
            return t, moof, start + size
        return None

    def at(self, t, live=False):
        """(its second, a small file holding one picture) for second t of the stream's clock: the
        last one kept at or before it. A channel has no clock a TV keeps to: about where a player
        is, a little behind the newest. None with nothing kept near there."""
        with self.lock:
            if self.off or not self.heads:
                return None
            heads = list(self.heads)
            if live:
                t = heads[-1][0] - 6
            pick = next((h for h in reversed(heads) if h[0] <= t), heads[0])
            if pick[0] > t + 15:  # the TV is well behind everything kept (paused a long while)
                return None
            return pick[0], self.init + pick[1]


# ---------------------------------------------------------------- recordings (dvr.py)

OWN_SRC = re.compile(r"/idx/play/(live|movie|episode|catchup|dvr)/[\w-]{1,64}")
DVR_SRC = re.compile(r"/idx/play/dvr/([a-f0-9]{32})")
DVR_RECHECK = 60.0  # s a recording's play pass is taken as good before the indexer is asked again
DVR_RETRY = 1.0     # s before it's asked again after not answering: until it does, nothing is sent
DVR_WAIT = 20.0     # s /probe and /hls/start wait for a recording's first segment, when it has just begun


def dvr_join(src, recorder, new):
    """The channel to record, on the RawChannel its viewers share."""
    ch, reused = get_or_start_raw(src, recorder, check_limit=True, new=new)
    if reused:
        ch.upgrade_url(with_lease(src, f"feed-{ch.fid}"))
    return ch


def dvr_probe(raw, over):
    """What's in the channel now, from the bytes already here. Asked at every run: a provider that
    comes back can come back with other streams."""
    until = time.monotonic() + 15
    data = b""
    while len(data) < LIVE_PROBE_MIN and time.monotonic() < until and not over() and not raw.stopped:
        data = raw.wait_bytes(LIVE_PROBE_BYTES, timeout=2.0, min_accept=LIVE_PROBE_MIN)
    if not data or over():
        return None
    info, _ = ffprobe_bytes(data)
    if info["video"] is None and not info["audio"]:
        raise ProbeError("no streams")
    if raw.info is None:
        raw.info = info  # someone tuning in needn't read it again
    return info


def dvr_command(info, k, out_dir, kind):
    """(ffmpeg's command for run k, what it makes, for meta.json)."""
    cmd, _, track, amode, fmp4 = build_hls_cmd("", info, 0.0, default_audio(info), None, True, out_dir, True,
                                               aac_only=True, run=k, piped=True, record=kind)
    video, copied = info["video"] or {}, amode == "copy"
    return cmd, {"fmp4": fmp4, "vcodec": video.get("codec"), "width": video.get("width"), "height": video.get("height"),
                 "fps": video.get("fps"), "acodec": track and (track["codec"] if copied else "aac"),
                 "channels": track and (track.get("channels") if copied else int(AUDIO_CHANNELS))}


def dvr_explain(e):
    """An error as /dvr/status may say it: never a link, a path or a pass."""
    if isinstance(e, TooManyStreamsError):
        return str(e)
    if isinstance(e, LookupError):
        return "The channel isn't open"
    if isinstance(e, ProbeError):
        return "The channel's video couldn't be read"
    return (isinstance(e, OSError) and e.strerror) or type(e).__name__


recordings = dvr.Recordings(os.environ.get("DVR_DIR", "/dvr"), dvr_join, dvr_probe, dvr_command, watch_stderr,
                            nudge_raw, dvr_explain, log)
tickers = ticker.TickerManager(indexer_base=_indexer_base)


def dvr_allowed(rec_id, p):
    """Asks the indexer whether this pass may play this recording: (200, what it is), or (403 or 404,
    {}), or (502, {}) when there's no telling."""
    try:
        with urllib.request.urlopen(f"{_indexer_base()}/play/dvr/{rec_id}?p={quote(p, safe='')}", timeout=5) as r:
            return 200, json.load(r)
    except urllib.error.HTTPError as e:
        e.close()
        return (e.code if e.code in (403, 404) else 502), {}
    except (OSError, ValueError, http.client.HTTPException):
        return 502, {}


_passes = {}  # a play link's pass and key -> when the indexer last said yes


def pass_refused(path, query):
    """Whether the indexer turns this play link's pass down. Asked before anything else is done with a
    link: joining a channel that's already open never asks the indexer for it. (No answer isn't a no:
    a link that needs opening gets its own then.)"""
    base = _indexer_base()
    q = {k: v for k, v in parse_qsl(query) if k in ("p", "key")}
    q["for"] = path.partition("/play/")[2]  # a share link's pass is for one title
    h = hashlib.sha256(urlencode(q).encode()).hexdigest()
    if not base or time.time() - _passes.get(h, 0) < 30:
        return False
    try:
        with urllib.request.urlopen(f"{base}/play/ok?{urlencode(q)}", timeout=5):
            pass
    except urllib.error.HTTPError as e:
        e.close()
        return e.code == 403
    except (OSError, ValueError, http.client.HTTPException):
        return False
    if len(_passes) > 500:
        _passes.clear()
    _passes[h] = time.time()
    return False


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "slayarr-remux"

    def parse_request(self):
        if not super().parse_request():
            return False
        # A request with a body is the last on its connection. Whatever of it isn't read would be taken
        # for the next request, one the gateway never saw: a stranger's, looking like this machine's own.
        if (self.headers.get("Content-Length") or "0").strip() != "0" or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        return True

    def end_headers(self):
        # Said, so the gateway doesn't send the next one down it.
        if getattr(self, "close_connection", False) and not any(h.lower().startswith(b"connection:") for h in self._headers_buffer):
            self.send_header("Connection", "close")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass

    # -- helpers

    def cors(self):
        origin = self.headers.get("Origin")
        if origin and (origin in ALLOWED_ORIGINS or own_page(origin)):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def reply(self, status, body, ctype="application/json"):
        data = (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(status)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status, message, detail=None):
        route = urlsplit(getattr(self, "path", "") or "").path
        if route.startswith("/remux"):
            route = route[len("/remux"):] or "/"
        # Never put a raw sid or ticker token into a log line (/hls/<sid>/..., /ticker/<rule>/<token>/...).
        route = re.sub(r"^/hls/[^/]+(/|$)", r"/hls/<sid>\1", route)
        route = re.sub(r"^/ticker/([^/]+)/[^/]+(/|$)", r"/ticker/\1/<tok>\2", route)
        note = ""
        if detail:
            lines = [ln.strip() for ln in str(detail).splitlines() if ln.strip()]
            note = f" ({lines[-1][:200]})" if lines else ""
        if status != 404:
            log(f"HTTP {status} {route or '?'}: {message}{note}")
        else:
            dlog(f"HTTP 404 {route or '?'}: {message}{note}")
        self.reply(status, {"error": message, "detail": scrub(detail) if detail else detail})

    def own_upstream(self, s):
        """Local upstream for a link on this site, or None. Links on the request's own
        host are only trusted when they are fetched locally, so a forged Host header
        can't turn the sidecar into an open proxy."""
        upstream = next((url for prefix, url in UPSTREAM_ROUTES if s.path.startswith(prefix)), UPSTREAM)
        host = (s.hostname or "").lower()
        own = host in ALLOWED_HOSTS or host == (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        return upstream if own and upstream else None

    def resolve_src(self, q):
        src = (q.get("src") or [""])[0].strip()
        if self.dvr_src(q):  # /probe and /hls/start never get this far with one
            self.fail(400, "a recording plays through /hls/start")
            return None
        s = urlsplit(src)
        upstream = self.own_upstream(s)
        # The indexer takes what comes from here as this machine asking, so on this site only its
        # play links are fetched: they carry their own pass. Anything else would be a way around the key.
        if upstream and s.path.startswith("/idx") and not OWN_SRC.fullmatch(s.path):
            self.fail(403, "only play links on this site can be played")
            return None
        allowed = upstream is not None or (s.hostname or "").lower() in ALLOWED_HOSTS
        if s.scheme not in ("http", "https") or not (allowed or self.trusted(q, owner=True)):
            hint = {"key": " (or pass a valid key)" if ACCESS_KEY else "", "basic": " (or sign in)"}.get(AUTH, "")
            self.fail(403, "src must be an http(s) URL on an allowed host" + hint, sorted(ALLOWED_HOSTS))
            return None
        if upstream and s.path.startswith("/idx") and pass_refused(s.path, s.query):
            self.fail(403, "this link has expired, or its key was revoked")
            return None
        if upstream:
            u = urlsplit(upstream.rstrip("/"))
            src = urlunsplit((u.scheme, u.netloc, s.path, s.query, ""))
        return strip_lease(src)

    def dvr_src(self, q):
        """(recording id, play pass) when src= is a recording on this site, else None: on any other
        host it's a link like any other."""
        s = urlsplit((q.get("src") or [""])[0].strip())
        m = DVR_SRC.fullmatch(s.path)
        if not m or s.scheme not in ("http", "https") or self.own_upstream(s) is None:
            return None
        return m[1], (parse_qs(s.query).get("p") or [""])[0]

    def dvr_open(self, rec_id, p):
        """(what the indexer says of a recording, what's on disk) for someone who may play it;
        otherwise answers and returns None. One that has only just begun is waited for."""
        status, about = dvr_allowed(rec_id, p)
        if status != 200:
            self.fail(status, {403: "this link can't play this recording", 404: "no such recording"}.get(
                status, "couldn't check this link"))
            return None
        until = time.time() + DVR_WAIT
        rec = recordings.look(rec_id)
        while rec and rec["growing"] and not rec["segments"] and time.time() < until:
            time.sleep(0.25)
            rec = recordings.look(rec_id)
        if not rec or not rec["segments"]:
            self.fail(404, "nothing has been recorded yet" if rec and rec["growing"] else "nothing was recorded")
            return None
        return about, rec

    def trusted(self, q, owner=False):
        """Has this request a key? owner: the owner's (or ACCESS_KEY where there's no indexer to ask),
        which may use sources on any host (see AUTH). A friend's or the shared one may not: /file hands back what's fetched, and this
        machine reaches the whole home network."""
        if AUTH == "none":
            return True
        if AUTH == "basic":
            header = self.headers.get("Authorization") or ""
            if header.startswith("Basic "):
                try:
                    return base64.b64decode(header[6:]).decode() in BASIC_AUTH
                except ValueError:
                    return False
            return False
        key = (q.get("key") or [""])[0]
        # With an indexer, this is the shared APP_KEY, the one friends are given: a friend's like any other.
        if ACCESS_KEY and hmac.compare_digest(key.encode(), ACCESS_KEY.encode()) and not (owner and INDEXER_URL):
            return True
        role = role_of(key, self.asker())
        return role == "admin" if owner else bool(role)

    def asker(self):
        """Who's asking, for the indexer (its caller()): the proxies' word for it, then the gateway's."""
        return ", ".join(x for x in (self.headers.get("X-Slayarr-Forwarded"), self.headers.get("X-Forwarded-For")) if x)[:400]

    def local(self):
        """A direct caller on this machine (the indexer). Anything forwarded (Cloudflare's
        Cf-Connecting-Ip, Caddy's X-Forwarded-For and X-Slayarr-Gateway) is someone else."""
        return self.client_address[0] in ("127.0.0.1", "::1") and not any(
            self.headers.get(h) for h in ("Cf-Connecting-Ip", "X-Forwarded-For", "X-Slayarr-Gateway"))

    def client_ip(self):
        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[-1]
        return (self.headers.get("Cf-Connecting-Ip") or fwd or self.client_address[0]).strip()[:64]

    def tag(self, sess, q, path, vmode, amode, info, old):
        """Fill in what /sessions shows. A restart under the same sid keeps its start and bytes,
        and its label (the name its lines go by)."""
        if old:
            sess.created, sess.meter, sess.label = old.created, old.meter, old.label
        src = (q.get("src") or [""])[0].strip()
        sess.src, sess.uid = src_label(src, self.own_upstream(urlsplit(src)) is not None)
        sess.ip, sess.ua = self.client_ip(), short_ua(self.headers.get("User-Agent") or "")
        sess.title = " ".join((q.get("title") or [""])[0].split())[:120]
        sess.path, sess.vmode, sess.amode, sess.dur = path, vmode, amode, info.get("duration") or 0
        sess.hdr = vmode == "copy" and (info.get("video") or {}).get("transfer") in ("smpte2084", "arib-std-b67")

    def client_gone(self):
        """True once the viewer's connection is closed (readable with no data)."""
        try:
            sock = self.connection
            ready, _, _ = select.select([sock], [], [], 0)
            return bool(ready) and sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    # -- routing

    def do_OPTIONS(self):
        path = urlsplit(self.path).path
        if path.startswith("/remux"):
            path = path[len("/remux"):] or "/"
        self.send_response(204)
        if path.startswith("/ticker/"):
            self.send_header("Access-Control-Allow-Origin", "*")
        else:
            self.cors()
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parts = urlsplit(self.path)
        path = parts.path
        if path.startswith("/remux"):
            path = path[len("/remux"):] or "/"
        q = parse_qs(parts.query)
        route = {"/health": self.health, "/probe": self.probe, "/stream": self.stream,
                 "/session": self.session, "/subs": self.subs,
                 "/hls/start": self.hls_start, "/hls/stop": self.hls_stop, "/stop": self.hls_stop,
                 "/hls/keep": self.hls_keep, "/keep": self.hls_keep,
                 "/analyze": self.analyze, "/sessions": self.sessions, "/fingerprint": self.fingerprint,
                 "/warm": self.warm, "/file": self.file, "/dvr/status": self.dvr_status,
                 "/ticker/preview.png": self.ticker_preview}.get(path.rstrip("/") or "/health")
        m = re.match(r"^/hls/([A-Za-z0-9_-]{1,64})/([A-Za-z0-9_.-]{1,64})$", path)
        if m and not route:
            try:
                return self.hls_file(m[1], m[2], q)
            except (BrokenPipeError, ConnectionResetError):
                return
        mt = re.match(r"^/ticker/([A-Za-z0-9_-]{1,64})/([A-Za-z0-9_-]{1,64})/([A-Za-z0-9_.-]{1,64})$", path)
        if mt and not route:
            try:
                return self.ticker_hls(mt[1], mt[2], mt[3])
            except (BrokenPipeError, ConnectionResetError):
                return
        if not route:
            return self.fail(404, "not found")
        try:
            route(q)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        path = urlsplit(self.path).path
        if path.startswith("/remux"):
            path = path[len("/remux"):]
        # An answer sent with the body unread would leave it to be taken for the next request.
        self.close_connection = True
        route = {"/dvr/start": self.dvr_start, "/dvr/stop": self.dvr_stop, "/dvr/delete": self.dvr_delete}.get(path)
        if not route:
            return self.fail(404, "not found")
        if not self.local():
            return self.fail(403, "local callers only")
        size = self.headers.get("Content-Length") or ""
        if not re.fullmatch(r"\d{1,9}", size):
            return self.fail(411, "no length")
        if int(size) > POST_MAX:
            return self.fail(413, "too big")
        try:
            body = json.loads(self.rfile.read(int(size)))
        except ValueError:
            return self.fail(400, "not JSON")
        rec_id = body.get("rec_id") if isinstance(body, dict) else None
        if not isinstance(rec_id, str) or not dvr.ID_RE.fullmatch(rec_id):
            return self.fail(400, "bad rec_id")
        try:
            route(rec_id, body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, RuntimeError) as e:
            self.fail(500, "the recording failed", dvr_explain(e))

    # -- endpoints

    def dvr_start(self, rec_id, body):
        stop_at, new = body.get("stop_at"), body.get("new", True)
        if type(stop_at) not in (int, float) or not time.time() < stop_at < math.inf or type(new) is not bool:
            return self.fail(400, "stop_at must be a time to come (epoch seconds), and new true or false")
        # The address viewers' links are read from (resolve_src), so the channel is the same one.
        s = urlsplit(body["src"] if isinstance(body.get("src"), str) else "")
        upstream = next((url for prefix, url in UPSTREAM_ROUTES if s.path.startswith(prefix)), "")
        if not upstream or not re.fullmatch(r"/idx/play/live/[\w-]{1,64}", s.path):
            return self.fail(400, "src must be one of the indexer's live links")
        u = urlsplit(upstream)
        try:
            recordings.start(rec_id, strip_lease(urlunsplit((u.scheme, u.netloc, s.path, s.query, ""))), stop_at, new)
        except TooManyStreamsError as e:
            return self.fail(429, str(e))
        except LookupError:
            return self.fail(409, "the channel isn't open")
        except dvr.Deleted:
            return self.fail(410, "this recording was deleted")  # the indexer takes 410 as final, 409 and 429 as "ask again"
        self.reply(200, {"ok": True, "status": "recording"})

    def dvr_stop(self, rec_id, body):
        meta = recordings.stop(rec_id)
        self.reply(200, {"ok": True, **{k: meta[k] for k in ("bytes", "duration", "status")}})

    def dvr_delete(self, rec_id, body):
        recordings.delete(rec_id)
        self.reply(200, {"ok": True})

    def dvr_status(self, q):
        if not self.local():
            return self.fail(403, "local callers only")
        self.reply(200, recordings.status())

    def ticker_hls(self, rule_id, token, name):
        """Autocast sports scoreboard live TS HLS (CORS *, no login, outside MAX_SESSIONS)."""
        try:
            if name == "index.m3u8":
                data = tickers.playlist(rule_id, token=token).encode("utf-8")
                ctype, cache = "application/vnd.apple.mpegurl", "no-cache"
            else:
                m = ticker.SEG_RE.fullmatch(name)
                if not m:
                    return self.fail(404, "no such file")
                data = tickers.segment(rule_id, int(m[1]), token=token)
                ctype, cache = "video/mp2t", "max-age=300"
        except ticker.TickerForbidden as e:
            return self.fail(403, str(e))
        except ticker.TickerBadInput as e:
            return self.fail(400, str(e))
        except ticker.TickerNotFound as e:
            return self.fail(404, str(e))
        except ticker.TickerTimeout as e:
            return self.fail(504, str(e))
        except (ticker.TickerError, RuntimeError, OSError) as e:
            return self.fail(502, "scoreboard unavailable", str(e))
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(data)

    def ticker_preview(self, q):
        """1920x1080 scoreboard snapshot PNG for a rule (local or trusted callers)."""
        if not (self.local() or self.trusted(q)):
            return self.fail(403, "local or authorized callers only")
        rule_id = (q.get("rule") or [""])[0].strip()
        try:
            data = tickers.preview_png(rule_id)
        except ticker.TickerBadInput as e:
            return self.fail(400, str(e))
        except ticker.TickerNotFound as e:
            return self.fail(404, str(e))
        except ticker.TickerTimeout as e:
            return self.fail(504, str(e))
        except (ticker.TickerError, RuntimeError, OSError) as e:
            return self.fail(502, "scoreboard unavailable", str(e))
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def health(self, q):
        with _sessions_lock:
            active = active_count()
        self.reply(200, {"ok": True, "ffmpeg": VERSION, "encoder": ENCODER, "auth": AUTH,
                         "pace_ahead": PACE_AHEAD, "any_host_with_key": AUTH == "key" and bool(ACCESS_KEY),
                         "active": active, "max": MAX_SESSIONS, "fx": fx_allowed()})

    def dvr_info(self, rec_id, p):
        """/probe for a recording: what's known from recording it, in the same shape."""
        got = self.dvr_open(rec_id, p)
        if not got:
            return
        about, rec = got
        base = {"language": None, "title": None, "default": True}
        video = rec.get("vcodec") and {
            **base, "stream": 0, "codec": rec["vcodec"], "profile": None, "pix_fmt": None, "fps": rec["fps"],
            "width": rec["width"] or 0, "height": rec["height"] or 0, "transfer": None}
        audio = [{**base, "stream": 1 if video else 0, "codec": rec["acodec"], "channels": rec["channels"],
                  "layout": None, "index": 0}] if rec.get("acodec") else []
        self.reply(200, {
            "title": about.get("title"), "ids": {}, "container": "hls", "duration": rec["duration"], "size": rec["bytes"],
            "start_time": 0, "video": video or None, "audio": audio, "subtitles": [],
            "plan": {"video": "copy" if video else None, "audio": ["copy"] * len(audio), "encoder": ENCODER,
                     "default_audio": 0 if audio else None, "fx": False},
            "insecure_redirect": False})

    def dvr_play(self, q, rec_id, p):
        """/hls/start for a recording: a session on its folder. Nothing runs, and its end (retire)
        leaves the folder alone. Its sid is made here, never the caller's: a sid is all it takes to
        get a session's files, and the address of what the caller played before must not get this.
        The caller's still ends what it was playing under it, and /hls/stop with it ends this."""
        caller = (q.get("sid") or [""])[0]
        try:
            t = float((q.get("t") or ["0"])[0])
        except ValueError:
            t = math.nan
        if caller and not SID_RE.match(caller) or not math.isfinite(t):
            return self.fail(400, "bad sid or t")
        asked = time.monotonic()
        got = self.dvr_open(rec_id, p)
        if not got:
            return
        rec = got[1]
        old = take_session(caller)
        if old:
            retire(old)
        sid = uuid.uuid4().hex
        sess = Session(sid, None, None, recordings.folder(rec_id), session_tag(q, sid))
        sess.keep_files, sess.local_dvr, sess.dvr_for = True, rec_id, caller
        sess.dvr_pass, sess.dvr_checked = p, asked
        sess.start = 0.0
        sess.split = dvr_split_facts(sess.hls_dir, rec)
        self.tag(sess, q, "hls-dvr", "copy", "copy" if rec.get("acodec") else None, {"duration": rec["duration"]}, old)
        with _sessions_lock:
            _sessions[sid] = sess
        at = min(max(0.0, t), rec["duration"])
        log(f"[{sess.label}] hls recording {rec_id[:6]}, {rec['duration']:.0f} s{' so far' if rec['growing'] else ''}, from {at:.1f}s")
        self.reply(200, {"playlist": f"hls/{sid}/index.m3u8", "sid": sid, "vod": True, "live": False, "start": 0, "at": at,
                         "duration": rec["duration"], "segments": rec["segments"], "video": "copy", "audio": sess.amode,
                         "fx": False, "subtitles": [], "growing": rec["growing"],
                         **({"split": f"hls/{sid}/main.m3u8"} if sess.split else {})})

    def dvr_refused(self, s):
        """None while the session's pass is good, else (status, why). Past DVR_RECHECK s one request
        asks the indexer and the rest wait for what it says: nothing goes out on an old answer."""
        with s.dvr_lock:
            now = time.monotonic()
            if s.dvr_cut:
                return 403, "this link stopped working"
            if now - s.dvr_checked < DVR_RECHECK:
                return None
            unsure = 503, "couldn't check this link"
            if s.dvr_failed and now - s.dvr_failed < DVR_RETRY:
                return unsure
            status, _ = dvr_allowed(s.local_dvr, s.dvr_pass)
            if status == 200:
                s.dvr_checked, s.dvr_failed = now, 0.0
                return None
            if status not in (403, 404):
                s.dvr_failed = time.monotonic()
                return unsure
            s.dvr_cut = True
        with _sessions_lock:
            if _sessions.get(s.sid) is s:
                del _sessions[s.sid]
        retire(s)
        log(f"[{s.label}] recording cut off: its link stopped working")
        return 403, "this link stopped working"

    def dvr_file(self, s, name, q):
        """A recording's playlist or segment, for as long as the pass it was opened with is good."""
        began = time.monotonic()
        split = s.split and dvr.SPLIT_RE.fullmatch(name)
        if not split and not dvr.FILE_RE.fullmatch(name):
            return self.fail(404, "no such file")
        refused = self.dvr_refused(s)
        if refused:
            return self.fail(*refused)
        try:
            if split:
                data = dvr_split_file(s.hls_dir, name, s.split)
            else:
                with open(os.path.join(s.hls_dir, name), "rb") as f:
                    data = f.read()
        except FileNotFoundError:
            return self.fail(404, "no such file")
        except MP4_ERRORS as e:
            log(f"[{s.label}] {name}: couldn't take the segment apart ({type(e).__name__}: {e})")
            return self.fail(502, "could not produce segment")
        zipped = False
        if name == "main.m3u8":
            ctype = "application/vnd.apple.mpegurl"
        elif name.endswith(".m3u8"):
            text = data.decode("utf-8")
            try:
                start = float((q.get("start") or [""])[0])
            except ValueError:
                start = math.nan
            if not 0 <= start < math.inf:
                # A growing playlist is played like a live one, from its end, unless told otherwise.
                start = None if "#EXT-X-ENDLIST" in text else 0.0
            if start is not None:
                text = text.replace("#EXTM3U\n", f"#EXTM3U\n#EXT-X-START:TIME-OFFSET={start:.3f},PRECISE=YES\n", 1)
            data, ctype = text.encode("utf-8"), "application/vnd.apple.mpegurl"
            # A long game's runs to 300 KB, fetched every few seconds while it's recorded.
            zipped = "gzip" in (self.headers.get("Accept-Encoding") or "")
            if zipped:
                data = gzip.compress(data, 6)
        else:
            ctype = {"ts": "video/mp2t", "m4s": "video/iso.segment", "mp4": "video/mp4"}[name.rsplit(".", 1)[-1]]
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")  # a Chromecast's page is Google's (hls_live_file)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, no-store")
        if zipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        ready = time.monotonic()
        abort = None
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError) as e:
            abort = e
            raise
        finally:
            s.meter.add(len(data))
            self.served(s, name, began, ready, len(data), abort)

    def probe(self, q):
        rec = self.dvr_src(q)
        if rec:
            return self.dvr_info(*rec)
        url = self.resolve_src(q)
        if not url:
            return
        if (q.get("index") or [""])[0] == "1":  # an HLS start follows (the iPhone app): read ahead
            index_early(url)
        full = (q.get("full") or [""])[0] == "1"
        try:
            if is_live_play_url(url):
                info = probe_live_raw(url, raw=full, check_limit=True)
            else:
                info = None if full else live_feed_info(url)
                if info is None:
                    info = ffprobe(url, raw=full)
        except TooManyStreamsError as e:
            return self.fail(429, str(e))
        except ProbeError as e:
            return self.fail(502, "could not read the source", str(e)[-600:])
        if full:
            return self.reply(200, info)
        hevc_ok = (q.get("hevc") or ["0"])[0] == "1"
        plan = {
            "video": video_plan(info["video"], hevc_ok),
            "audio": [audio_plan(a) for a in info["audio"]],
            "encoder": ENCODER,
            "default_audio": default_audio(info) if info["audio"] else None,
            "fx": fx_allowed(),  # the player shows or explains its server audio controls
        }
        # Links on this site always go through the sidecar, so only check other hosts.
        upstreams = [u for u in [UPSTREAM, *(r[1] for r in UPSTREAM_ROUTES)] if u]
        own = (urlsplit(url).hostname or "").lower() in ALLOWED_HOSTS or any(url.startswith(u) for u in upstreams)
        self.reply(200, dict(info, plan=plan, insecure_redirect=not own and insecure_redirect(url)))

    def analyze(self, q):
        url = self.resolve_src(q)
        if not url:
            return
        try:
            start = max(0.0, float((q.get("t") or ["0"])[0]))
            duration = min(120.0, max(1.0, float((q.get("dur") or ["20"])[0])))
            self.reply(200, analyze(url, start, duration))
        except ValueError:
            self.fail(400, "t and dur must be numbers")
        except (ProbeError, subprocess.TimeoutExpired) as e:
            self.fail(502, "analysis failed", str(e))

    def session(self, q):
        sid = (q.get("sid") or [""])[0]
        with _sessions_lock:
            s = _sessions.get(sid) or (next((x for x in _sessions.values() if x.label == sid), None)
                                       if TAG_RE.match(sid) else None)
        if not s:
            return self.fail(404, "no such session")
        out = {"start": s.start, "error": s.error, "alive": running(s),
               "progress": s.fill.feed.progress if (s.fill and s.fill.feed) else s.progress, "fx": s.fx}
        if s.vod:
            r = s.vod.run or {}
            out["vod"] = {"segments": len(s.vod.segs), "done": len(s.vod.done), "wanted": s.vod.wanted,
                          "run_start": r.get("start"), "produced_to": r.get("max"), "paused": r.get("stopped"),
                          "runs": s.vod.tags}
        if s.fill:
            f, now = s.fill, time.time()
            b = s.fill.began
            runs = (s.fill.feed.k + 1) if s.fill.feed else (s.fill.k + 1)
            out["fill"] = {"runs": runs, "segments": s.fill.n, "target": s.fill.target, "gap": s.fill.gap,
                           "lead": s.fill.lead,
                           "listed": round(s.fill.clock, 1), "reserve": round(s.fill.reserve, 1),
                           "playing_for": round(now - b[1]) if b else None,
                           # What a stall reads as: is the player asking, what did it last get, and
                           # how much is still in hand by the clock (a negative one is a card's job).
                           "since_poll": round(now - f.last_poll, 1) if f.last_poll else None,
                           "since_seg": round(now - f.last_seg[1], 1) if f.last_seg else None,
                           "last_seg": f.last_seg[0] if f.last_seg else None,
                           "in_hand": round(f.clock - (b[0] + (now - b[1])), 1) if b else None}
        if s.over:
            out["over"] = s.over
        self.reply(200, out)

    def subs(self, q):
        sid = (q.get("sid") or [""])[0]
        with _sessions_lock:
            s = _sessions.get(sid)
        text = "WEBVTT\n\n"
        if s and s.vod:
            text = s.vod.subtitles()
        elif s and s.vtt:
            try:
                with open(s.vtt, encoding="utf-8", errors="replace") as f:
                    text = f.read() or text
            except FileNotFoundError:
                pass
        self.reply(200, text, "text/vtt; charset=utf-8")

    def hls_start(self, q):
        rec = self.dvr_src(q)
        if rec:
            return self.dvr_play(q, *rec)
        url = self.resolve_src(q)
        if not url:
            return
        sid = (q.get("sid") or [""])[0]
        if not SID_RE.match(sid):
            return self.fail(400, "bad sid")
        party = (q.get("party") or [""])[0]
        if party and not re.fullmatch(r"[A-Za-z0-9]{10,32}", party):
            return self.fail(400, "bad party")
        want_fill = not party and (q.get("fill") or ["1"])[0] != "0"
        use_raw = want_fill and is_live_play_url(url)
        probe_lease = None
        raw_ch = None
        raw_reused = False
        start_sub = f"start-{sid}"
        old = None
        old_retired = False
        direct_slot = None

        def drop_probe():
            if not probe_lease:
                return
            if party:
                with _sessions_lock:
                    cur = _sessions.get("party-" + party)
                    if cur and running(cur):
                        return
            drop_lease(probe_lease)

        # Hold _party_lock across the entire watch-party check -> probe -> party_start so two
        # viewers joining a cold room concurrently serialize before probing (one probe, one slot,
        # and the second viewer gets the completed playlist).
        party_held = False
        if party:
            _party_lock.acquire()
            party_held = True
        try:
            if party:
                with _sessions_lock:
                    ps = _sessions.get("party-" + party)
                if ps and ps.vod and ps.url == strip_lease(url) and ps.answer:
                    try:
                        pt = max(0.0, float((q.get("t") or ["0"])[0]))
                    except ValueError:
                        return self.fail(400, "t, audio and sub must be numbers")
                    ps.last = time.time()
                    j = max(0, bisect.bisect_right([a for a, _ in ps.vod.segs], pt) - 1)
                    return self.reply(200, {**ps.answer, "at": ps.vod.segs[j][0], "party": True})
                if ps and ps.url != strip_lease(url):
                    # Changing titles in an existing party room: retire the old title before probing the new one.
                    old = take_session("party-" + party)
                    if old:
                        retire(old, drop=False)
                        reap_idle_feeds()
                        old_retired = True

            # If this sid is switching to a DIFFERENT channel (or replacing an existing session on a
            # non-raw path), retire the old session BEFORE probing/opening the replacement so a
            # 1-connection provider never sees both open at the same time.
            if use_raw:
                skey_new = live_source_key(url)
                with _sessions_lock:
                    cur_s = _sessions.get(sid)
                    old_skey = cur_s.fill.feed.source_key if (cur_s and cur_s.fill and cur_s.fill.feed) else None
                if cur_s is not None and old_skey != skey_new:
                    old = take_session(sid)
                    if old:
                        retire(old, drop=True)
                        reap_idle_feeds(keep_key=skey_new)
                        old_retired = True
            elif not party:
                old = take_session(sid)
                if old:
                    retire(old, drop=False)
                    reap_idle_feeds()
                    old_retired = True

            try:
                if use_raw:
                    info, raw_ch, raw_reused = probe_live_raw(
                        url, keep_sub=start_sub, check_limit=True, exclude_sid=sid)
                else:
                    slot_sid = ("party-" + party) if party else sid
                    direct_slot = f"hls-{slot_sid}-{uuid.uuid4().hex[:6]}"
                    reserve_direct_slot(direct_slot, exclude_sid=slot_sid)
                    info = live_feed_info(url, include_raw=False)
                    if info is None:
                        probe_lease = ("party-" + party) if party else sid
                        probe_url = with_lease(url, probe_lease)
                        if probe_url == url:
                            probe_lease = None
                        info = ffprobe(probe_url)
            except TooManyStreamsError as e:
                return self.fail(429, str(e))
            except ProbeError as e:
                drop_probe()
                return self.fail(502, "could not read the source", str(e)[-600:])

            if info["video"] is None and not info["audio"]:
                drop_probe()
                return self.fail(422, "source has no playable streams")
            try:
                t, audio_idx, sub_idx = pick_tracks(q, info)
            except ValueError:
                drop_probe()
                return self.fail(400, "t, audio and sub must be numbers")
            try:
                # Switched off: play normally and say so ("fx": "" in the reply).
                fx = parse_fx(q) if fx_allowed() else None
            except ValueError as e:
                drop_probe()
                return self.fail(400, str(e))
            hevc_ok = (q.get("hevc") or ["0"])[0] == "1"
            aac_only = (q.get("aac") or ["0"])[0] == "1"
            ts = (q.get("ts") or ["0"])[0] == "1"
            live = not info["duration"]
            if live:
                t = 0.0
            # A live channel's playlist written here, across dropped connections and a provider that
            # stops sending (LiveFill), unless the person turned it off (/gaps off: fill=0).
            fill = live and bool(info["video"]) and (q.get("fill") or ["1"])[0] != "0"

            if party:
                return self.party_start(q, url, party, info, t, live, probe_lease=probe_lease, direct_slot=direct_slot, old=old if old_retired else None)

            if not old_retired:
                old = take_session(sid)
                if old:
                    retire(old, drop=fill)
                    reap_idle_feeds(keep_key=live_source_key(url))
            out_dir = os.path.join(HLS_DIR, sid)
            shutil.rmtree(out_dir, ignore_errors=True)
            os.makedirs(out_dir)

            # Files with a keyframe index (MKV, MP4) get a real VOD playlist: full timeline in
            # every player (Apple's scrubber, AirPlay, PiP), segments made on demand (copied video in
            # fMP4, vod_fmp4).
            if not live and info["video"] and (q.get("vod") or ["1"])[0] != "0":
                segs = None
                try:
                    segs = keyframes.plan_segments(keyframe_index(with_lease(url, sid)), info["duration"], VOD_SEGMENT, start=t)
                except Exception as e:
                    log(f"[{session_tag(q, sid)}] no keyframe index ({type(e).__name__}: {e}), using a growing playlist")
                if segs:
                    return self.hls_vod(q, url, sid, info, segs, t, audio_idx, sub_idx, hevc_ok, out_dir, aac_only, fx, old, ts=ts, direct_slot=direct_slot)

            sess_url = with_lease(url, sid)
            make = lambda k=None, d=out_dir, src=sess_url, piped=False: build_hls_cmd(  # noqa: E731
                src, info, t, audio_idx, sub_idx, hevc_ok, d, live, aac_only, fx, ts, run=k, piped=piped)
            cmd, vmode, track, amode, fmp4 = make(0 if fill else None, piped=bool(fill and raw_ch))
            vtt = os.path.join(out_dir, "subs.vtt") if sub_idx is not None else None
            fx_str = fx_key(fx)
            feed = None
            reused = False
            if fill:
                skey = live_source_key(url)
                served = q.get("fill") == ["1"]
                sess = Session(sid, None, vtt, out_dir, session_tag(q, sid))
                # First check for an existing compatible LiveFeed (active or lingering), so viewers
                # with the same format share one ffmpeg assembler as well as one RawChannel.
                with _feeds_lock:
                    for cand in _feeds:
                        if cand.compatible(skey, vmode, fmp4, audio_idx, amode, aac_only, fx_str, sub_idx):
                            vmode, fmp4, amode = cand.vmode, cand.fmp4, cand.amode
                            spec = filler_spec(info, vmode, fmp4, track, amode, (q.get("title") or [""])[0])
                            fill_obj = LiveFill(sess, out_dir, None, fmp4, 10 if fmp4 else 20, spec,
                                                LIVE_TV_TARGET if served else (4 if fmp4 else round(float(LIVE_SEGMENT))),
                                                0.0 if served else FILL_PATIENT, tv=served,
                                                lead=live_lead() if served and q.get("lead") != ["0"] else 0.0,
                                                feed=cand)
                            cursor = cand.attach(fill_obj)
                            if cursor is not None:
                                fill_obj.cursor = cursor
                                sess.fill = fill_obj
                                feed = cand
                                reused = True
                                break
                        elif (cand.source_key == skey and not cand.stopped):
                            log(f"[{sess.label}] second assembler on the same raw channel: existing "
                                f"{cand.vmode}/{cand.amode}/{'fmp4' if cand.fmp4 else 'ts'}/fx={cand.fx or 'none'}, "
                                f"this one {vmode}/{amode}/{'fmp4' if fmp4 else 'ts'}/fx={fx_str or 'none'}")
                if reused:
                    drop_probe()
                else:
                    if raw_ch is None:
                        with _feeds_lock, _sessions_lock:
                            active = _upstream_count_locked(exclude_sid=sid, exclude_slot=direct_slot)
                            if active >= MAX_SESSIONS:
                                shutil.rmtree(out_dir, ignore_errors=True)
                                drop_probe()
                                return self.fail(429, f"too many streams ({active}/{MAX_SESSIONS})")
                            if not direct_slot:
                                direct_slot = f"live-{sid}-{uuid.uuid4().hex[:6]}"
                                _direct_slots.add(direct_slot)
                    aac_compat = amode == "aac" or (amode == "copy" and bool(track) and track.get("codec") == "aac")
                    h264_ts = (not fmp4) and (vmode == "transcode" or (bool(info["video"]) and info["video"].get("codec") == "h264"))
                    spec = filler_spec(info, vmode, fmp4, track, amode, (q.get("title") or [""])[0])
                    feed_fid = uuid.uuid4().hex[:8]
                    if raw_ch is not None:
                        feed = LiveFeed(skey, lambda k, d: make(k, d, url, piped=True)[0], vmode, fmp4,
                                        audio_idx, amode, aac_compat, fx_str, sub_idx,
                                        info=info, h264_ts=h264_ts, fid=feed_fid, raw=raw_ch)
                        if not raw_ch.attach(feed):
                            shutil.rmtree(feed.dir, ignore_errors=True)
                            shutil.rmtree(out_dir, ignore_errors=True)
                            return self.fail(502, "live source closed while starting")
                    else:
                        feed_lease = f"feed-{feed_fid}"
                        if probe_lease and probe_lease != feed_lease:
                            drop_lease(probe_lease)
                        feed_url = with_lease(url, feed_lease)
                        feed = LiveFeed(skey, lambda k, d: make(k, d, feed_url)[0], vmode, fmp4,
                                        audio_idx, amode, aac_compat, fx_str, sub_idx,
                                        info=info, h264_ts=h264_ts, fid=feed_fid)
                    sess.fill = LiveFill(sess, out_dir, None, fmp4, 10 if fmp4 else 20, spec,
                                         LIVE_TV_TARGET if served else (4 if fmp4 else round(float(LIVE_SEGMENT))),
                                         0.0 if served else FILL_PATIENT, tv=served,
                                         lead=live_lead() if served and q.get("lead") != ["0"] else 0.0,
                                         feed=feed)
                    with _feeds_lock:
                        sess.fill.cursor = feed.attach(sess.fill)
                        _feeds.append(feed)
                    try:
                        feed.start()
                    except Exception:
                        with _feeds_lock:
                            if feed in _feeds:
                                _feeds.remove(feed)
                        feed.stopped = True
                        feed._cleanup()
                        shutil.rmtree(out_dir, ignore_errors=True)
                        raise
                proc = sess.fill.start()
                with _feeds_lock, _sessions_lock:
                    sess.fx = fx_str
                    sess.v = version(q)
                    self.tag(sess, q, "hls", vmode, amode, info, old)
                    _sessions[sid] = sess
                    if direct_slot:
                        _direct_slots.discard(direct_slot)
                        direct_slot = None
            else:
                # Audio-only live channel (or non-fill): close any RawChannel acquired during probe
                # BEFORE opening direct ffmpeg so a one-reader provider never sees two connections,
                # and re-probe the original URL under a reserved slot so stream indices match.
                had_raw = raw_ch is not None
                if raw_ch is not None:
                    raw_ch.detach(start_sub)
                    raw_ch = None
                if had_raw:
                    direct_slot = f"audio-{sid}-{uuid.uuid4().hex[:6]}"
                    try:
                        reserve_direct_slot(direct_slot, exclude_sid=sid)
                    except TooManyStreamsError as e:
                        shutil.rmtree(out_dir, ignore_errors=True)
                        return self.fail(429, str(e))
                    try:
                        info = ffprobe(sess_url)
                        t, audio_idx, sub_idx = pick_tracks(q, info)
                        if live:
                            t = 0.0
                        cmd, vmode, track, amode, fmp4 = build_hls_cmd(
                            sess_url, info, t, audio_idx, sub_idx, hevc_ok, out_dir, live, aac_only, fx, ts)
                    except (ProbeError, ValueError) as e:
                        shutil.rmtree(out_dir, ignore_errors=True)
                        if sess_url != url:
                            drop_lease(sid)
                        return self.fail(502, "could not read the source", str(e)[-600:])
                with _feeds_lock, _sessions_lock:
                    active = _upstream_count_locked(exclude_sid=sid, exclude_slot=direct_slot)
                    if active >= MAX_SESSIONS:
                        shutil.rmtree(out_dir, ignore_errors=True)
                        if sess_url != url:
                            drop_lease(sid)
                        return self.fail(429, f"too many streams ({active}/{MAX_SESSIONS})")
                    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.PIPE)
                    sess = Session(sid, proc, vtt, out_dir, session_tag(q, sid))
                    sess.fx = fx_str
                    sess.v = version(q)
                    self.tag(sess, q, "hls", vmode, amode, info, old)
                    _sessions[sid] = sess
                    if direct_slot:
                        _direct_slots.discard(direct_slot)
                        direct_slot = None
        finally:
            if raw_ch is not None:
                raw_ch.detach(start_sub)
            release_direct_slot(direct_slot)
            if party_held:
                _party_lock.release()
        if not fill:
            watch_stderr(sess, proc)
        if live and not fill:
            threading.Thread(target=note_live_end, args=(sess, proc), daemon=True).start()
        raw_tag = f" raw={raw_ch.fid}({'shared' if raw_reused else 'new'})" if raw_ch else ""
        shared = f" feed={feed.fid}({'shared' if reused else 'new'}){raw_tag}" if feed else ""
        titled = f"\"{sess.title}\" " if sess.title else ""
        log(f"[{sess.label}] hls start {titled}t={t:.1f} video={vmode} "
            f"audio={track and track['codec']}->{amode}{fx and f'({sess.fx})' or ''} sub={sub_idx} live={live} "
            f"{'fill ' if fill else ''}enc={ENCODER}{shared} src={redact(url)}")
        tick = sess.fill.tick if fill else lambda: None

        # Answer once the first segment exists, so the player never gets an empty playlist.
        playlist = os.path.join(out_dir, "index.m3u8")
        deadline = time.time() + 60
        first = None
        while time.time() < deadline and not first:
            tick()
            first = first_segment(playlist)
            if not first:
                # (A run that ended with video already here, waiting for the loading card's first
                # pieces, isn't a failed start: the next tick lists the card or, without one, the video.)
                dead = feed.failed() if feed else (proc.poll() is not None and not (fill and sess.fill.held))
                if dead:
                    break
                time.sleep(0.25)
        if not first:
            if fill:
                sess.fill.stop()  # detaches from shared feed (or stops standalone + loading card)
            else:
                stop_proc(proc)
                if sess_url != url:
                    drop_lease(sid)
            time.sleep(0.1)
            errs = feed.stderr if feed else sess.stderr
            sess.error = "\n".join(errs)[-800:] or "ffmpeg produced no segments"
            sess.ended = time.time()
            log(f"[{sess.label}] hls failed: {scrub(sess.error.splitlines()[-1]) if sess.error else ''}")
            return self.fail(502, "ffmpeg could not open the source", sess.error[-800:])

        # Apple's player shows an MPEG-TS channel's first picture and then waits for more than
        # one segment before it plays: 4 to 6 s frozen on an iPhone. A provider sends several
        # seconds at once on connecting, so the next segments are there within a moment; a channel
        # whose keyframes are too far apart for that is answered after LIVE_HOLD, as before.
        if live and not fmp4:
            hold = time.time() + LIVE_HOLD
            while time.time() < hold and segments_listed(playlist) < 2 and not (feed.failed() if feed else proc.poll() is not None):
                time.sleep(0.1)
                tick()
        # A TV the server plays on waits until LIVE_RESERVE s of the channel sit in reserve (capped
        # at LIVE_WAIT s), so it starts straight on the real channel with a full cushion and no
        # startup discontinuity. With LIVE_LEAD > 0 it answers now on the loading card instead.
        if fill and sess.fill.lead:
            log(f"[{sess.label}] a TV's: the loading card first, {sess.fill.clock:.0f} s of it listed after {time.time() - sess.created:.1f} s; "
                f"the channel once {sess.fill.lead_at:.0f} s of it wait")
        elif fill and sess.fill.served:
            while (time.time() < sess.created + LIVE_WAIT and sess.fill.reserve < LIVE_RESERVE
                   and not sess.fill.stopped):
                time.sleep(0.25)
                tick()
            log(f"[{sess.label}] a TV's: {sess.fill.clock:.0f} s listed, {sess.fill.reserve:.0f} s in reserve after {time.time() - sess.created:.1f} s")
        if fill and sess.fill.stopped:
            # Stopped while it waited (the cast was stopped, or another took the TV): its folder is gone.
            return self.fail(409, "stopped while it was starting")
        if fill:
            threading.Thread(target=sess.fill.loop, daemon=True).start()
            sess.fill.prepare()

        sess.start = t + info["start_time"]
        if info["video"] and not fmp4:
            with open(os.path.join(out_dir, first), "rb") as f:
                pts = video_pts(f.read(1 << 20))
            if pts is not None:
                sess.start = pts
        answer = {"playlist": f"hls/{sid}/index.m3u8", "start": sess.start, "tag": sess.label,
                  "live": live, "video": vmode, "audio": amode, "fx": sess.fx}
        if live and fmp4 and track:
            # The same segments as two playlists, for Safari on an iPhone or iPad (split_file): it
            # never starts the one above. Everyone else takes no notice and plays it as before.
            sess.split = {"video": info["video"], "channels": (track.get("channels") or 2) if amode in ("copy", "eac3") else 2}
            answer["split"] = f"hls/{sid}/main.m3u8"
        self.reply(200, answer)

    def party_start(self, q, url, party, info, t, live, probe_lease=None, direct_slot=None, old=None):
        """A watch party's stream: one for the whole room, the same for everyone so nobody's
        choices restart it: H.264, stereo AAC, no effects, every text subtitle track in the
        playlist (the player picks). Whoever comes first starts it; the rest get it back. Only
        the VOD kind: what can't be one (live, no keyframe index) gets a 422, and the player
        plays its own stream as before."""
        sid = "party-" + party
        with _sessions_lock:
            s = _sessions.get(sid)
        if s and s.vod and s.url == url and s.answer:
            s.last = time.time()
            j = max(0, bisect.bisect_right([a for a, _ in s.vod.segs], t) - 1)
            return self.reply(200, {**s.answer, "at": s.vod.segs[j][0], "party": True})
        if live or not info["video"]:
            if probe_lease and not (s and running(s)):
                drop_lease(probe_lease)
            return self.fail(422, "this one can't be shared")
        try:
            segs = keyframes.plan_segments(keyframe_index(with_lease(url, sid)), info["duration"], VOD_SEGMENT, start=t)
        except Exception as e:
            log(f"[{s.label if s else session_tag(q, sid)}] no keyframe index ({type(e).__name__}: {e}): not shared")
            segs = None
        if not segs:
            if probe_lease and not (s and running(s)):
                drop_lease(probe_lease)
            return self.fail(422, "this one can't be shared")
        prev = take_session(sid)  # another title in the same room
        if prev:
            retire(prev, drop=False)
            old = prev
        out_dir = os.path.join(HLS_DIR, sid)
        shutil.rmtree(out_dir, ignore_errors=True)
        os.makedirs(out_dir)
        return self.hls_vod(q, url, sid, info, segs, t, default_audio(info), None, False, out_dir, True, None, old, True, direct_slot=direct_slot)

    def hls_vod(self, q, url, sid, info, segs, t, audio_idx, sub_idx, hevc_ok, out_dir, aac_only, fx=None, old=None, party=False, ts=False, direct_slot=None):
        leased = with_lease(url, sid)

        def make_cmd(j, tag, piped=False):
            return build_vod_cmd(leased, info, segs, j, audio_idx, sub_idx, hevc_ok, out_dir, tag, aac_only, fx, piped, ts)[0]
        _, vmode, track, amode = build_vod_cmd(leased, info, segs, 0, audio_idx, sub_idx, hevc_ok, out_dir, 0,
                                               aac_only, fx, ts=ts)
        vod_slot = None if direct_slot else f"vod-{sid}-{uuid.uuid4().hex[:6]}"
        if vod_slot:
            try:
                reserve_direct_slot(vod_slot, exclude_sid=sid)
            except TooManyStreamsError as e:
                shutil.rmtree(out_dir, ignore_errors=True)
                if leased != url:
                    drop_lease(sid)
                return self.fail(429, str(e))
        with _feeds_lock, _sessions_lock:
            sess = Session(sid, None, None, out_dir, session_tag(q, sid))
            hdr = vmode == "copy" and info["video"].get("transfer") in ("smpte2084", "arib-std-b67")
            sess.vod = VodHls(sess, out_dir, segs, make_cmd, sub_tracks(info), sub_idx, leased,
                              vod_fmp4(info["video"], vmode) and not ts, hdr)
            sess.start = 0.0
            sess.fx = fx_key(fx)
            sess.v = "" if party else version(q)
            sess.party, sess.url = party, strip_lease(url)
            self.tag(sess, q, "hls-party" if party else "hls-vod", vmode, amode, info, old)
            _sessions[sid] = sess
            _starting.append(sess)  # the slot's place is the session's from here on
            _direct_slots.discard(vod_slot or direct_slot)
        try:
            j = max(0, bisect.bisect_right([a for a, _ in segs], t) - 1)
            sess.vod.ensure(j)  # start producing where the viewer will begin
        finally:
            free_place(sess)
        log(f"[{sess.label}] hls vod {len(segs)} segments, starting at {segs[j][0]:.1f}s video={vmode} "
            f"audio={track and track['codec']}->{amode}{fx and f'({sess.fx})' or ''} sub={sub_idx}{' party' if party else ''} src={redact(url)}")
        sess.answer = {"playlist": f"hls/{sid}/index.m3u8", "vod": True, "start": 0.0,
                       "subtitles": 0 if sess.vod.hdr else len(sess.vod.subs),  # text tracks in the playlist itself
                       "duration": info["duration"], "segments": len(segs), "live": False,
                       "video": vmode, "audio": amode, "fx": sess.fx}
        self.reply(200, {**sess.answer, "at": segs[j][0], "party": party})

    def warm(self, q):
        """Get a source ready to start (the next episode, while this one ends): its details and
        keyframe index, read in the background. A provider source only while a provider connection
        is spare (the indexer says); a Plex one any time. {"warming": true} or {"warming": false, "why"}."""
        url = self.resolve_src(q)
        if not url:
            return
        key = strip_lease(url)
        with _probe_lock:
            cached = (_probe_cache.get(key) or (0,))[0] > time.time() - PROBE_TTL
        cached = cached and index_cached(url)
        with _index_lock:
            busy = key in _warming
        if cached or busy:
            return self.reply(200, {"warming": False, "why": "ready" if cached else "already warming"})
        plex = re.search(r"/play/[a-z]+/px", urlsplit(url).path)
        if not plex and not spare_connection():
            log(f"not warming (no spare provider connection) {redact(url)}")
            return self.reply(200, {"warming": False, "why": "no spare provider connection"})
        with _index_lock:
            _warming.add(key)
        log(f"warming {redact(url)}")
        threading.Thread(target=warm, args=(url,), daemon=True).start()
        self.reply(200, {"warming": True})

    def sessions(self, q):
        """Every session that's still on, for the indexer's /admin/sessions. Each goes by its label,
        never its sid: the sid is what guards /hls/<sid>/. A label matches a /stream's too (it took
        no sid of ours), after the labels that start with it."""
        if not self.local():
            return self.fail(403, "local callers only")
        stop = (q.get("stop") or [""])[0]
        if stop:
            with _sessions_lock:
                tagged = [s for s in _sessions.values() if TAG_RE.match(stop) and s.label == stop]
                hits = tagged or [s for s in _sessions.values() if len(stop) >= 4 and s.label.startswith(stop)]
                victim = hits[0] if len(hits) == 1 else None
                if not victim:  # the exact sid, as /sessions took before labels
                    victim = _sessions.get(stop)
                if victim:
                    _unlist_locked(victim)
            if not victim:
                return self.fail(404, "no such session")
            retire(victim)
            log(f"[{victim.label}] stopped from /sessions")
            return self.reply(200, {"ok": True})
        now = time.time()
        with _sessions_lock:
            on = sorted((s for s in _sessions.values() if not s.ended and s.path), key=lambda s: s.created)
            active = active_count()
        out = []
        for s in on:
            run = (s.vod.run or {}) if s.vod else {}
            out.append({
                "id": s.label, "path": s.path, "src": s.src, "uid": s.uid, "title": s.title,
                "ip": s.ip, "ua": s.ua, "started": int(s.created), "idle": round(now - max(s.last, s.meter.last)),
                # HLS players fetch in bursts, so their rate is averaged longer.
                "bytes": s.meter.total, "rate": round(s.meter.rate(30 if s.hls_dir else 10)),
                "video": ENCODER if s.vmode == "transcode" else s.vmode, "audio": s.amode, "fx": s.fx,
                # No "paused": VOD ffmpeg is SIGSTOPped whenever it's ahead of the player, which says
                # nothing about the viewer; their pauses show as idle.
                "dur": round(s.dur), "alive": running(s) or bool(run and run["proc"].poll() is None)})
        self.reply(200, {"active": active, "max": MAX_SESSIONS, "encoder": ENCODER, "sessions": out, "leases": active_leases()})

    def fingerprint(self, q):
        """The audio's fingerprint (32-bit points, STEP s apart) over the first or last len
        seconds: {fp, at (where it starts, s), dur}. The source is the indexer's own provider
        link, so never logged."""
        if not self.local():
            return self.fail(403, "local callers only")
        src, part = (q.get("src") or [""])[0], (q.get("part") or ["start"])[0]
        try:
            length = max(10, min(900, int((q.get("len") or ["600"])[0])))
        except ValueError:
            return self.fail(400, "bad len")
        if not re.match(r"^https?://", src) or part not in ("start", "end"):
            return self.fail(400, "bad src or part")
        try:
            dur = ffprobe(src).get("duration") or 0
        except ProbeError as e:
            return self.fail(502, re.sub(r"\S+://\S+", "<source>", str(e))[-300:])
        at = max(0.0, dur - length) if part == "end" else 0.0
        if part == "end" and not dur:
            return self.fail(422, "no duration")
        cmd = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", PROTOCOLS,
               "-rw_timeout", "20000000", *(["-ss", f"{at:.3f}"] if at else []), "-t", str(length), "-i", src,
               "-vn", "-sn", "-dn", "-ac", "1", "-f", "chromaprint", "-fp_format", "raw", "-"]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=300)
        except subprocess.TimeoutExpired:
            return self.fail(504, "ffmpeg took too long")
        if r.returncode != 0 or len(r.stdout) < 400:
            return self.fail(502, re.sub(r"\S+://\S+", "<source>", r.stderr.decode(errors="replace")).strip()[-300:] or "no audio")
        fp = array.array("I")
        fp.frombytes(r.stdout[:len(r.stdout) // 4 * 4])
        self.reply(200, {"fp": fp.tolist(), "at": round(at, 3), "dur": round(dur, 3)})

    def hls_stop(self, q):
        sid = (q.get("sid") or [""])[0]
        with _sessions_lock:
            s = _sessions.get(sid)
        if s and s.party:  # everyone's: it goes when nobody fetches from it (the reaper)
            return self.reply(200, {"ok": True})
        s = take_session(sid) if SID_RE.match(sid) else None
        if s:
            retire(s)
            log(f"[{s.label}] hls stopped")
        self.reply(200, {"ok": True})

    def hls_keep(self, q):
        """A paused TV fetches nothing, but it's still there: keep its session (reap_once)."""
        sid = (q.get("sid") or [""])[0]
        now = time.time()
        with _sessions_lock:
            s = None
            if SID_RE.fullmatch(sid):
                s = _sessions.get(sid) or next((x for x in _sessions.values() if x.dvr_for == sid), None)
            held = bool(s) and holdable(s) and now - s.last <= HLS_HOLD_MAX
            if held:
                s.held = now
        if not s:
            return self.fail(404, "no such session")
        self.reply(200, {"ok": held, "held": held, **({"expired": True} if holdable(s) and not held else {})})

    def frame(self, s, q):
        """/hls/ID/frame.jpg: a picture of what the session is showing, or 204 (see frame_source).
        The same segment asked again (paused, or within a few seconds) is the picture kept from
        last time: no work at all."""
        try:
            t = float((q.get("t") or ["0"])[0])
        except ValueError:
            t = 0.0
        data = None
        try:
            if t != t:
                src = None
            elif s.hls_dir:
                src = frame_source(s, t)
            else:  # a /stream with frames=1: (its second, the file itself)
                src = s.frames.at(t, live=not s.dur) if s.frames else None
            kept = s.frame
            if src and kept and kept[0] == src[0]:
                data = kept[1]
            elif src and _frame_runs.acquire(blocking=False):
                try:
                    if s.hls_dir:
                        data = make_frame(src[1], s.hdr or bool(s.vod and s.vod.hdr))
                    else:
                        data = make_frame("pipe:0", s.hdr, src[1])
                finally:
                    _frame_runs.release()
                if data:
                    s.frame = (src[0], data)
        except Exception as e:  # noqa: BLE001 - a picture is never worth an error
            log(f"[{s.label}] no picture ({type(e).__name__}: {e})")
        self.send_response(200 if data else 204)
        self.cors()
        if data:
            self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data or b"")))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def hls_file(self, sid, name, q=None):
        with _sessions_lock:
            s = _sessions.get(sid)
            if s and s.hls_dir and name != "frame.jpg":
                s.last = time.time()  # in here: the reaper mustn't end it between finding it and this
        if s and name == "frame.jpg":  # before `last`: looking at a paused session mustn't keep it going
            return self.frame(s, q or {})
        if not s or not s.hls_dir:
            return self.fail(404, "no such session")
        if s.local_dvr:
            return self.dvr_file(s, name, q or {})
        if s.vod:
            return self.vod_file(s, name, q or {})
        began = time.monotonic()
        rid = in_flight(s, name, began)
        try:
            return self.hls_live_file(s, name, began)
        finally:
            done_flight(s, rid)

    def hls_live_file(self, s, name, began):
        """A live session's playlist or segment, as it is on disk. What a stall reads as is logged:
        a viewer gone quiet or back, a segment already asked for and asked again, and a 404."""
        f = s.fill
        quiet = time.time() - s.last
        if f and quiet > 15.0:
            log(f"[{s.label}] viewer quiet {quiet:.0f} s, back with {name}")
        if f:
            f.reader(self.headers.get("User-Agent") or "")
        m = re.fullmatch(r"(?:[va]_)?seg(\d+)\.(?:ts|m4s)", name)
        gen = getattr(f, "playlist_gen", 0)
        if f and name.endswith(".m3u8"):
            # Up to the moment, never a tick behind what ffmpeg's own list would say: a player
            # starts from what it first meets, and one segment less there is 4 s less in hand.
            f.last_poll = time.time()
            f.tick()
        elif f and m:
            n_req = int(m[1])
            if n_req in getattr(f, "starts", ()) and n_req < f.n - 3:
                # Not the next one on, and still listed: a player that paused, or one starting again
                # from the beginning of what it has.
                log(f"[{s.label}] asked for segment {n_req} again ({name}), {f.n - n_req} listed")
            f.asked(n_req)
        try:
            if s.split and SPLIT_NAME.fullmatch(name):
                data = split_file(s.hls_dir, name, s.split)
            else:
                with open(os.path.join(s.hls_dir, name), "rb") as fh:
                    data = fh.read()
                if s.fill and s.fill.tv and name.endswith(".ts"):
                    whole, data = data, first_gap(data)
                    if data is not whole and not s.fill.stamped:
                        s.fill.stamped = True
                        log(f"[{s.label}] {name}: its first two pictures are stamped under a 60th of a second apart, "
                            "the first one's stamp moved for the TV (and in every such segment from here)")
        except FileNotFoundError:
            log(f"[{s.label}] 404 {name}: not ready")
            return self.fail(404, "not ready")
        except (ValueError, IndexError, StopIteration, TypeError, struct.error) as e:
            log(f"[{s.label}] {name}: couldn't take the segment apart ({type(e).__name__}: {e})")
            return self.fail(502, "could not produce segment")
        if name.endswith(".m3u8"):
            text = versioned(data.decode("utf-8"), s.v)
            # Players treat a growing EVENT playlist like live and start near its end; we
            # want the beginning (where the viewer asked to start).
            if "#EXT-X-PLAYLIST-TYPE:EVENT" in text and "#EXT-X-START" not in text:
                text = text.replace("#EXTM3U\n", "#EXTM3U\n#EXT-X-START:TIME-OFFSET=0,PRECISE=YES\n", 1)
            elif LIVE_BACK and not any(t in text for t in ("#EXT-X-PLAYLIST-TYPE", "#EXT-X-ENDLIST", "#EXT-X-START")):
                # A live channel: where a player starts (LIVE_BACK).
                back = s.fill.back() if s.fill else LIVE_BACK
                text = text.replace("#EXTM3U\n", f"#EXTM3U\n#EXT-X-START:TIME-OFFSET=-{back:g}\n", 1)
            data = text.encode("utf-8")
            ctype, cache = "application/vnd.apple.mpegurl", "no-cache"
        else:
            ext = name.rsplit(".", 1)[-1]
            ctype = {"ts": "video/mp2t", "m4s": "video/iso.segment", "mp4": "video/mp4",
                     "vtt": "text/vtt"}.get(ext, "application/octet-stream")
            cache = "max-age=3600"
        self.send_response(200)
        # A Chromecast plays a live channel from this playlist (the cast server, the apps' own
        # Cast) and asks for it from Google's page (Origin https://www.gstatic.com): refused
        # without this. A session is reached only by its sid, and holds video, as /stream does.
        # (Until 2026-12-04 only with the gap card on: with /gaps off a TV couldn't load it.)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        ready = time.monotonic()
        wrote = {}
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError) as e:
            wrote["abort"] = e
            raise
        finally:
            s.meter.add(len(data))
            playlist = f and name.endswith(".m3u8")
            self.served(s, name, began, ready, len(data), wrote.get("abort"),
                        changed=int(getattr(f, "playlist_gen", 0) != gen) if playlist else None,
                        media_seq=f.listed[0][0] if playlist and f.listed else None)

    def served(self, s, name, began, ready, nbytes, abort, changed=None, media_seq=None):
        """A file as it went out: slow (> 500 ms to make and send) and aborts are logged always,
        every file under debug logging. A request already open says where the hit line starts."""
        wrote = time.monotonic() - ready
        total = time.monotonic() - began
        if abort or total > 0.5:
            log(f"[{s.label}] {'aborted' if abort else 'slow'} {name}: {nbytes} bytes, ready {1000 * (ready - began):.0f} ms, "
                f"wrote {1000 * wrote:.0f} ms" + (f" ({type(abort).__name__})" if abort else ""))
        seq = f" media_seq={media_seq}" if media_seq is not None else ""
        chg = f" changed={changed}" if changed is not None else ""
        dlog("hit", f"[{s.label}] GET {name} 200 ready_ms={1000 * (ready - began):.1f} write_ms={1000 * wrote:.1f} "
                    f"total_ms={1000 * total:.1f} bytes={nbytes}{seq}{chg}")

    def vod_file(self, s, name, q):
        began = time.monotonic()
        rid = in_flight(s, name, began)
        try:
            return self.vod_serve(s, name, q, began)
        except TooManyStreamsError:  # let go in a pause, and the provider's connections are all in use now
            return self.fail(429, "too many streams")
        finally:
            done_flight(s, rid)

    def vod_serve(self, s, name, q, began):
        sub = re.fullmatch(r"sub(\d+)(?:_(\d+))?\.(m3u8|vtt)", name)
        if name in ("index.m3u8", "video.m3u8"):
            on = (q.get("sub") or [""])[0]
            text = (s.vod.index(int(on) if on.isdigit() else None, (q.get("tv") or [""])[0] == "1")
                    if name == "index.m3u8" else s.vod.playlist())
            # ?start=SEC: where this player begins (a party's stream is the whole movie, and someone
            # joining mid-way would fetch the first segment first and restart everyone's ffmpeg).
            try:
                start = float((q.get("start") or [""])[0])
            except ValueError:
                start = 0
            if start > 0:
                text = text.replace("#EXTM3U\n", f"#EXTM3U\n#EXT-X-START:TIME-OFFSET={start:.3f},PRECISE=YES\n", 1)
            data, ctype, cache = versioned(text, s.v).encode(), "application/vnd.apple.mpegurl", "no-cache"
        elif sub and int(sub[1]) in [k for k, *_ in s.vod.subs]:
            k = int(sub[1])
            if sub[3] == "m3u8" and sub[2] is None:
                data, ctype, cache = s.vod.playlist(f"sub{k}_{{:05d}}.vtt").encode(), "application/vnd.apple.mpegurl", "no-cache"
            elif sub[3] == "vtt" and sub[2] is not None and int(sub[2]) < len(s.vod.segs):
                data, ctype, cache = s.vod.vtt(k, int(sub[2])).encode(), "text/vtt; charset=utf-8", "no-cache"
            else:
                log(f"[{s.label}] 404 {name}: no such subtitles")
                return self.fail(404, "no such subtitles")
        elif name == "init.mp4" and s.vod.fmp4:
            data = s.vod.init_mp4()
            if data is None:
                return self.fail(502, "could not produce segment", s.error)
            ctype, cache = "video/mp4", "max-age=3600"
        else:
            m = re.fullmatch(r"seg(\d+)\.(ts|m4s)", name)
            if not m or int(m[1]) >= len(s.vod.segs) or (m[2] == "m4s") != s.vod.fmp4:
                log(f"[{s.label}] 404 {name}: no such segment")
                return self.fail(404, "no such segment")
            # A player fetches segments in order: one out of order is a seek, or a player starting
            # over where it is. Logged, with the last one at the end (retire), so a stall can be
            # read as "it asked and waited" or "it stopped asking".
            n, was = int(m[1]), s.asked
            if was and n != was[0] + 1:
                log(f"[{s.label}] asked for segment {n} ({s.vod.segs[n][0]:.1f}s) after {was[0]}, {time.time() - was[1]:.0f}s on")
            s.asked = (n, time.time())
            if s.vod.fmp4:
                data = s.vod.fragments(int(m[1]))
                ctype = "video/iso.segment"
            else:
                path, data, ctype = s.vod.segment(int(m[1])), None, "video/mp2t"
                if path:
                    with open(path, "rb") as f:
                        data = f.read()
            if data is None:
                return self.fail(502, "could not produce segment", s.error)
            cache = "max-age=3600"
        # A long movie's playlist runs to 160 KB in 2 s segments: gzipped it's 13.
        zipped = ctype.endswith("mpegurl") and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if zipped:
            data = gzip.compress(data, 6)
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        ready = time.monotonic()
        wrote = {}
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError) as e:
            wrote["abort"] = e
            raise
        finally:
            s.meter.add(len(data))
            self.served(s, name, began, ready, len(data), wrote.get("abort"))

    def file(self, q):
        """The source's bytes as they are, for a download. Range goes through to the source (the
        indexer's 302 is followed here, so the provider's address never leaves the server)."""
        began = time.monotonic()
        url = self.resolve_src(q)
        if not url:
            return
        sid = (q.get("sid") or [uuid.uuid4().hex])[0]
        if not SID_RE.match(sid):
            return self.fail(400, "bad sid")
        leased = with_lease(url, sid)
        rng = self.headers.get("Range") or ""
        headers = {"User-Agent": "Mozilla/5.0"}
        if re.fullmatch(r"bytes=\d+-\d*", rng):
            headers["Range"] = rng
        old = take_session(sid)
        if old:
            retire(old, drop=False)
        slot = f"file-{sid}-{uuid.uuid4().hex[:6]}"
        try:
            reserve_direct_slot(slot, exclude_sid=sid)
        except TooManyStreamsError as e:
            if old and leased != url:
                drop_lease(sid)
            return self.fail(429, str(e))
        with _feeds_lock, _sessions_lock:
            _direct_slots.discard(slot)  # the session is the place from here on
            sess = Session(sid, None, None, label=session_tag(q, sid))
            sess.relaying = True
            self.tag(sess, q, "file", "copy", "copy", {}, old)
            _sessions[sid] = sess
        sent, why = 0, "upstream_eof"
        try:
            try:
                up = urllib.request.urlopen(urllib.request.Request(leased, headers=headers), timeout=30)
            except urllib.error.HTTPError as e:
                return self.fail(e.code if e.code in (403, 404, 416) else 502, "the source refused the file", f"HTTP {e.code}")
            except (OSError, http.client.HTTPException) as e:
                return self.fail(502, "could not reach the source", str(e))
            with up:
                sess.upstream = up
                if not sess.relaying:  # stopped while the source was being opened
                    return
                self.send_response(up.status)
                self.cors()
                # Never as a page: one from elsewhere would run as this site's own, next to the saved key.
                kind = (up.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                self.send_header("Content-Type", kind if re.fullmatch(r"(video|audio)/[\w.+-]+", kind) else "application/octet-stream")
                for h in ("Content-Length", "Content-Range", "Last-Modified"):
                    if up.headers.get(h):
                        self.send_header(h, up.headers[h])
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                log(f"[{sess.label}] file {rng or 'whole'} {up.headers.get('Content-Length') or '?'} bytes src={redact(url)}")
                while sess.relaying:
                    chunk = up.read(262144)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    sess.meter.add(len(chunk))
        except (BrokenPipeError, ConnectionResetError, OSError) as e:
            why = f"client_abort ({type(e).__name__})"
        finally:
            sess.relaying, sess.upstream = False, None
            sess.ended = time.time()
            with _sessions_lock:
                still_mine = _sessions.get(sid) is sess
            if still_mine and leased != url:
                drop_lease(sid)
            log(f"[{sess.label}] file end after {sent / 1e6:.1f} MB")
            dlog(f"[{sess.label}] file end: {why}, {sent / 1e6:.1f} MB in {time.monotonic() - began:.1f} s")

    def stream(self, q):
        began = time.monotonic()
        url = self.resolve_src(q)
        if not url:
            return
        sid = (q.get("sid") or [uuid.uuid4().hex])[0]
        if not SID_RE.match(sid):
            return self.fail(400, "bad sid")
        try:
            t = max(0.0, float((q.get("t") or ["0"])[0]))
            audio_idx = int((q.get("audio") or ["-1"])[0])
            sub_raw = (q.get("sub") or [""])[0]
            sub_idx = int(sub_raw) if sub_raw not in ("", "-1") else None
        except ValueError:
            return self.fail(400, "t, audio and sub must be numbers")
        try:
            fx = parse_fx(q) if fx_allowed() else None
        except ValueError as e:
            return self.fail(400, str(e))
        hevc_ok = (q.get("hevc") or ["0"])[0] == "1"
        fmt = "mp4" if (q.get("fmt") or [""])[0] == "mp4" else "ts"
        leased = with_lease(url, sid)
        old = None
        old_retired = False
        direct_slot = None

        # Retire any prior session for this sid and atomically reserve an upstream slot BEFORE
        # ffprobe so same-sid switches never overlap the old reader and concurrent starts never
        # exceed MAX_SESSIONS or overlap a lingering RawChannel.
        old = take_session(sid)
        if old:
            retire(old, drop=False)
            old_retired = True
        direct_slot = f"stream-{sid}-{uuid.uuid4().hex[:6]}"
        try:
            reserve_direct_slot(direct_slot, exclude_sid=sid)
        except TooManyStreamsError as e:
            return self.fail(429, str(e))

        try:
            try:
                info = ffprobe(leased)
            except ProbeError as e:
                if leased != url:
                    drop_lease(sid)
                return self.fail(502, "could not read the source", str(e)[-600:])
            if info["video"] is None and not info["audio"]:
                if leased != url:
                    drop_lease(sid)
                return self.fail(422, "source has no playable streams")
            if not 0 <= audio_idx < len(info["audio"]):
                audio_idx = default_audio(info)
            if sub_idx is not None and not (0 <= sub_idx < len(info["subtitles"])
                                            and info["subtitles"][sub_idx]["text"]):
                sub_idx = None

            if fmt == "mp4":
                sub_idx = None
            vtt = os.path.join(WORK_DIR, f"{sid}.vtt") if sub_idx is not None else None

            if not old_retired:
                old = take_session(sid)
                if old:
                    retire(old, drop=False)
            # An MKV seeks by jumping (jump_to). The index is read as playback starts when a second
            # provider connection is spare, or else here at the first seek (the stream it replaces
            # has let go of its connection): only that seek waits for it.
            jump = None
            if "matroska" in (info["container"] or "") and info["duration"] and info["video"]:
                if t <= 0:
                    index_early(url, mkv=True)
                else:
                    try:
                        keyframe_index(leased)
                    except Exception as e:
                        log(f"[{session_tag(q, sid)}] no keyframe index ({type(e).__name__}): seeking the slow way")
                    jump = jump_to(leased, t, within=10)
            cmd, vmode, track = build_cmd(leased, info, jump[0] if jump else t, audio_idx, sub_idx, hevc_ok, vtt, fmt, fx, bool(jump))
            with _feeds_lock, _sessions_lock:
                active = _upstream_count_locked(exclude_sid=sid, exclude_slot=direct_slot)
                if active >= MAX_SESSIONS:
                    if leased != url:
                        drop_lease(sid)
                    return self.fail(429, f"too many streams ({active}/{MAX_SESSIONS})")
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if jump else subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0)
                sess = Session(sid, proc, vtt, label=session_tag(q, sid))
                if jump:
                    threading.Thread(target=feed_jump, args=(proc, leased, *jump[1:], f"[{sess.label}] "), daemon=True).start()
                sess.fx = fx_key(fx)
                if fmt == "mp4" and (q.get("frames") or [""])[0] == "1" and info["video"]:
                    sess.frames = StreamFrames()  # a cast's remote shows what's on (frame.jpg)
                self.tag(sess, q, fmt, vmode, track and ("aac" if fx else audio_plan(track)), info, old)
                _sessions[sid] = sess
                if direct_slot:
                    _direct_slots.discard(direct_slot)
                    direct_slot = None
        finally:
            release_direct_slot(direct_slot)

        watch_stderr(sess, proc)
        amode = track and ("aac+fx(" + sess.fx + ")" if fx else audio_plan(track))
        log(f"[{sess.label}] start t={t:.1f}{f' jump {jump[0]:.1f}' if jump else ''} video={vmode} "
            f"audio={track and track['codec']}->{amode} "
            f"sub={sub_idx} fmt={fmt} enc={ENCODER} src={redact(url)}")

        # Hold the response until ffmpeg produces output: if the source fails we
        # can still return a real error instead of an empty 200.
        buf = b""
        while len(buf) < 4 << 20:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            if fmt == "mp4":
                break
            pts = video_pts(buf) if info["video"] else None
            if pts is not None or (not info["video"] and len(buf) >= 65536):
                sess.start = pts if pts is not None else t
                break
        if not buf:
            proc.wait()
            time.sleep(0.1)
            sess.error = "\n".join(sess.stderr)[-800:] or f"ffmpeg exited with {proc.returncode}"
            sess.ended = time.time()
            with _sessions_lock:
                still_mine = _sessions.get(sid) is sess
            if still_mine and leased != url:
                drop_lease(sid)
            log(f"[{sess.label}] failed: {scrub(sess.error.splitlines()[-1]) if sess.error else ''}")
            return self.fail(502, "ffmpeg could not open the source", sess.error[-800:])
        if sess.start is None:
            sess.start = t

        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "video/mp4" if fmt == "mp4" else "video/mp2t")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        # fMP4 goes to a media element that applies its own backpressure.
        dl = (q.get("dl") or [""])[0] == "1"
        pacer = Pacer(sess.start, self.client_gone) if PACE_AHEAD > 0 and info["video"] and fmt == "ts" and not dl else None
        sent, why = 0, "upstream_eof"
        try:
            chunk = buf
            while chunk:
                if pacer:
                    pacer.feed(chunk)
                self.wfile.write(chunk)
                sent += len(chunk)
                sess.meter.add(len(chunk))
                if sess.frames:
                    sess.frames.feed(chunk)  # after the TV has it; it can't raise
                chunk = proc.stdout.read(65536)
        except (BrokenPipeError, ConnectionResetError, OSError) as e:
            why = f"client_abort ({type(e).__name__})"
        finally:
            if sess.frames:
                sess.frames.clear()
            stop_proc(proc)
            sess.ended = time.time()
            with _sessions_lock:
                still_mine = _sessions.get(sid) is sess
            if still_mine and leased != url:
                drop_lease(sid)
            if proc.returncode not in (0, -signal.SIGTERM, -signal.SIGKILL) and sess.stderr:
                sess.error = "\n".join(sess.stderr)[-800:]
                why = f"ffmpeg_exit ({proc.returncode})"
            log(f"[{sess.label}] end after {sent / 1e6:.1f} MB (exit {proc.returncode})")
            dlog(f"[{sess.label}] stream end: {why}, {sent / 1e6:.1f} MB in {time.monotonic() - began:.0f} s")


def main():
    host, _, port = LISTEN.rpartition(":")
    server = ThreadingHTTPServer((host or "0.0.0.0", int(port)), Handler)
    server.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Thread(target=reaper, daemon=True).start()
    threading.Thread(target=vod_flow, daemon=True).start()
    threading.Thread(target=warm_gpu, daemon=True).start()
    log(f"listening on {LISTEN} | {VERSION} | encoder={ENCODER} | pace_ahead={PACE_AHEAD}s")
    log(f"extra hosts={sorted(ALLOWED_HOSTS)} origins={sorted(ALLOWED_ORIGINS)} upstream={UPSTREAM or '(as given)'}")
    try:
        server.serve_forever()
    finally:
        stop_all()


if __name__ == "__main__":
    main()
