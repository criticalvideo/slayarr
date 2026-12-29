"""A tiny fake Xtream Codes panel for local testing: python3 fake_xtream.py PORT [MEDIA_FILE].
A real provider's lists, to time the apps on them: FAKE_LIVE=get_live_streams.json (its answer,
saved) and FAKE_GUIDE=xmltv.gz (its guide, sent gzipped as providers do). FAKE_TS=clip.ts: live
and catch-up links (.m3u8) get HLS of that clip, as a real panel's are, and each is printed.
FAKE_HLS=dir/i.m3u8 (an HLS of a recorded channel, MPEG-TS segments): live links (.m3u8) get it
looped as a real panel's live window, the last 4 segments sliding with the clock, each link with
its own token and a discontinuity where the loop starts over.

FAKE_LIBRARY=library.json: the movies and series come from that file instead (see
~/Assets/slayarr-media), each playing its own video, so the same panel can serve real test
files (and, with only freely licensed films in it, an app reviewer's login).

Acting like a real provider, to time seeks the same way every run (all off by default):
FAKE_HOPS=2 redirects before the file (one to an https-less "CDN" by default), FAKE_DELAY=0.15
seconds before each answer (the distance to the provider), FAKE_RATE=5 MB/s per connection, and
FAKE_CONNECTIONS=1 files open at once (more get a 403, as a panel at its limit answers).
FAKE_STALL=2: every 2nd list (the channels, movies, shows or the guide) stops halfway and sends
nothing more, as a real provider did to 2 asks in 10 (2026-11-12); a new ask goes through.
FAKE_HOST=0.0.0.0 to be reached from other machines (an emulator, a phone).

A live channel that goes wrong the ways a real one did (2026-12-02):
FAKE_CHANNEL=~/Assets/slayarr-media/channels/espn4k.ts sends that recording as an endless live
stream (.ts links), at the pace of the clock, joined where the channel is now, on a picture with its
sound as a provider's connection starts (PictureFirst). Then, all off by default:
FAKE_LIVE_STALL=40:25:hold  every 40 s, nothing for 25 s on the open connection; then what was held
                            back comes all at once (hold), or it's dropped and the stream goes on
                            from now (skip)
FAKE_LIVE_DROP=60           the connection closes after 60 s, and the next one's timestamps are
                            50000 s further on, as a real provider's were after a reconnect
FAKE_LIVE_DEAD=90           90 s after the panel starts, the channel sends nothing more, and new
                            connections are answered but get nothing
FAKE_LIVE_TRACE=remux/tests/fixtures/beat.json  the channel comes the way a real provider sent two
                            (2026-12-05): about 25 s at once on connecting, then a batch of 1 to 12 s
                            every 5 s, some batches missed. A normal evening, not a fault: nothing
                            should show on a TV. FAKE_LIVE_STALL (hold or skip) goes on top of it."""

import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8010
MEDIA = sys.argv[2] if len(sys.argv) > 2 else None
HOPS = int(os.environ.get("FAKE_HOPS", "1"))
DELAY = float(os.environ.get("FAKE_DELAY", "0"))
RATE = float(os.environ.get("FAKE_RATE", "0")) * 1e6
CONNECTIONS = int(os.environ.get("FAKE_CONNECTIONS", "0"))
STALL = int(os.environ.get("FAKE_STALL", "0"))
CHANNEL = os.path.expanduser(os.environ.get("FAKE_CHANNEL", ""))
LIVE_STALL = os.environ.get("FAKE_LIVE_STALL", "")
LIVE_DROP = float(os.environ.get("FAKE_LIVE_DROP", "0"))
LIVE_DEAD = float(os.environ.get("FAKE_LIVE_DEAD", "0"))
LIVE_TRACE = os.environ.get("FAKE_LIVE_TRACE", "")
_conns = [0]  # live connections so far, for FAKE_LIVE_DROP
_lists = [0]  # lists asked for, for FAKE_STALL
_open = [0]  # files being sent now
_open_lock = threading.Lock()
ET = ZoneInfo("America/New_York")
today = dt.datetime.now(ET)
stamp = lambda h, m: dt.datetime(today.year, today.month, today.day, h, m, tzinfo=ET)  # noqa: E731
event_time = lambda h, m: stamp(h, m).strftime("%d %b %I:%M %p ET")  # noqa: E731

LIVE_CATS = [{"category_id": "1", "category_name": "US| SPORTS"}, {"category_id": "2", "category_name": "PEACOCK EVENTS"},
             {"category_id": "3", "category_name": "NHL GAMES"}, {"category_id": "4", "category_name": "US| NEWS"}]
LIVE = [
    ("##### US SPORTS #####", "1", None), ("US: ESPN FHD", "1", "espn.us"), ("US: ESPN HD", "1", "espn.us"),
    ("US: ESPN SD (Backup)", "1", "espn.us"), ("US: USA Network ᴴᴰ", "1", "usa.us"), ("US: NHL Network", "1", "nhln.us"),
    ("Peacock 01: USA vs. Kenya (Español) @ " + event_time(13, 45), "2", None),
    ("Peacock 01: USA vs. Kenya (English) @ " + event_time(13, 45), "2", None),
    ("Peacock 02: RACEDAY LIVE: Seattle SMX @ " + event_time(13, 45), "2", None),
    ("Peacock 03: No Event Streaming", "2", None),
    ("NHL 05: Kraken vs Oilers @ " + event_time(22, 0), "3", None),
    ("NHL 06: Kings vs Jets @ " + event_time(19, 30), "3", None),
    ("US: CNN", "4", "cnn.us"), ("ES: ESPN Deportes", "1", "espnd.us"), ("WFLA 8 - Tampa", "4", None),
]
VOD_CATS = [{"category_id": "10", "category_name": "EN| HORROR"}, {"category_id": "11", "category_name": "EN| 4K MOVIES"}]
VOD = [
    {"name": "EN - Resident Evil (2002)", "category_id": "10", "tmdb": "1576", "container_extension": "mkv", "stream_icon": "https://image.tmdb.org/t/p/w600_and_h900_bestv2/1UKNef590C1zSTbdGFHeV1y6fxj.jpg"},
    {"name": "Resident Evil (2002) [4K]", "category_id": "11", "tmdb": "1576", "container_extension": "mp4"},
    {"name": "EN - Resident Evil: Afterlife (2010)", "category_id": "10", "tmdb": "35791", "container_extension": "mkv"},
    {"name": "ES - Resident Evil: El Huésped Maldito (2002)", "category_id": "10", "tmdb": "", "container_extension": "mkv"},
    {"name": "EN - The Residence (2025)", "category_id": "10", "tmdb": "", "container_extension": "mp4"},
]
SERIES_CATS = [{"category_id": "20", "category_name": "EN| DRAMA"}]
# Two copies of one show: the 4K one has a second season (Pick a version).
SERIES = [{"name": "EN - Resident Alien (2021)", "series_id": 501, "category_id": "20", "last_modified": "1700000000"},
          {"name": "EN - Resident Alien (2021) 4K", "series_id": 502, "category_id": "20", "last_modified": "1700000000"}]
EPISODES = {
    "501": {"1": [{"id": "9001", "episode_num": 1, "title": "Pilot", "container_extension": "mkv"},
                  {"id": "9002", "episode_num": 2, "title": "Homecoming", "container_extension": "mkv"}]},
    "502": {"1": [{"id": "9101", "episode_num": 1, "title": "Pilot", "container_extension": "mkv"}],
            "2": [{"id": "9201", "episode_num": 1, "title": "Season Two", "container_extension": "mkv"}]},
}


FILES = {}  # stream or episode id -> file, from FAKE_LIBRARY
if os.environ.get("FAKE_LIBRARY"):
    lib_path = os.environ["FAKE_LIBRARY"]
    lib, here = json.load(open(lib_path)), os.path.dirname(os.path.abspath(lib_path))
    ext = lambda f: os.path.splitext(f)[1][1:]  # noqa: E731
    VOD_CATS = [{"category_id": str(30 + i), "category_name": c} for i, c in enumerate(sorted({m["category"] for m in lib["movies"]}))]
    cat_id = {c["category_name"]: c["category_id"] for c in VOD_CATS}
    VOD = []
    for i, m in enumerate(lib["movies"]):
        VOD.append({"name": m["name"], "category_id": cat_id[m["category"]], "tmdb": m.get("tmdb", ""),
                    "container_extension": ext(m["file"]), "stream_icon": m.get("art", "")})
        FILES[str(200 + i)] = os.path.join(here, m["file"])
    SERIES_CATS = [{"category_id": "20", "category_name": lib.get("series_category", "EN| SERIES")}]
    SERIES, EPISODES, n = [], {}, 9000
    for i, show in enumerate(lib.get("series", [])):
        SERIES.append({"name": show["name"], "series_id": 600 + i, "category_id": "20", "last_modified": "1700000000"})
        EPISODES[str(600 + i)] = {}
        for season, eps in show["seasons"].items():
            EPISODES[str(600 + i)][season] = []
            for k, e in enumerate(eps):
                n += 1
                EPISODES[str(600 + i)][season].append({"id": str(n), "episode_num": k + 1, "title": e["title"],
                                                       "container_extension": ext(e["file"])})
                FILES[str(n)] = os.path.join(here, e["file"])


def xmltv():
    def t(d):
        return d.strftime("%Y%m%d%H%M%S %z")
    rows = []
    for ch, progs in {
        "usa.us": [(12, 0, 14, 0, "Monster Energy SuperMotocross", "Seattle"), (14, 0, 16, 0, "WWE Raw", "")],
        "espn.us": [(0, 0, 23, 59, "SportsCenter", "")],
        "nhln.us": [(0, 0, 23, 59, "NHL Tonight", "")],
        "cnn.us": [(0, 0, 23, 59, "CNN Newsroom", "")],
    }.items():
        for h1, m1, h2, m2, title, sub in progs:
            rows.append(f'<programme start="{t(stamp(h1, m1))}" stop="{t(stamp(h2, m2))}" channel="{ch}"><title>{title}</title>'
                        + (f"<sub-title>{sub}</sub-title>" if sub else "") + "</programme>")
    return ('<?xml version="1.0"?><tv>' + "".join(rows) + "</tv>").encode()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_file(self, path):
        """The file, with byte ranges (Apple's player won't play an MP4 without them), read from
        disk as it goes, at FAKE_RATE."""
        size = os.path.getsize(path)
        r = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        start, end = 0, size - 1
        if r:
            start = int(r[1]) if r[1] else max(0, size - int(r[2] or 0))
            end = min(int(r[2]), size - 1) if r[1] and r[2] else size - 1
        with _open_lock:
            if CONNECTIONS and _open[0] >= CONNECTIONS:
                return self.reply(b"max connections reached", "text/plain", 403)
            _open[0] += 1
        try:
            self.send_response(206 if r else 200)
            self.send_header("Content-Type", "video/mp4" if path.endswith((".mp4", ".m4v")) else "video/x-matroska")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if r:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            t0, sent = time.monotonic(), 0
            with open(path, "rb") as f:
                f.seek(start)
                while sent < end - start + 1:
                    chunk = f.read(min(1 << 16, end - start + 1 - sent))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    if RATE:
                        ahead = sent / RATE - (time.monotonic() - t0)
                        if ahead > 0:
                            time.sleep(ahead)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with _open_lock:
                _open[0] -= 1

    def live_channel(self):
        """FAKE_CHANNEL as a live channel: ffmpeg loops the recording at the clock's pace from where
        the channel is now, its timestamps running on from the panel's start, and a few seconds sent
        at once on connecting, as a provider does. FAKE_LIVE_STALL, _DROP and _DEAD go wrong on purpose."""
        with _open_lock:
            _conns[0] += 1
            n = _conns[0]
        since = time.time() - LIVE_T0
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Connection", "close")
        self.end_headers()
        if LIVE_DEAD and since > LIVE_DEAD:
            print(f"live #{n}: dead, answered with nothing", flush=True)
            time.sleep(3600)
            return
        shift = since + (50000 * (n - 1) if LIVE_DROP else 0)
        # A trace paces it itself (live_trace): ffmpeg then makes it as fast as it's read.
        pace = [] if LIVE_TRACE else ["-re", "-readrate_initial_burst", "8"]
        cmd = ["ffmpeg", "-v", "error", "-stream_loop", "-1", "-ss", f"{since % channel_length():.2f}", *pace,
               "-i", CHANNEL, "-map", "0", "-c", "copy",
               "-output_ts_offset", f"{shift:.2f}", "-f", "mpegts", "pipe:1"]
        every, length, mode = (LIVE_STALL.split(":") + ["", "", "hold"])[:3] if LIVE_STALL else (0, 0, "")
        every, length = float(every or 0), float(length or 0)
        print(f"live #{n}: from {since % channel_length():.0f} s into the recording, timestamps +{shift:.0f} s", flush=True)
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p.stdout = PictureFirst(p.stdout)
        t0, held, stall_at, silent = time.time(), [], every, False
        try:
            if LIVE_TRACE:
                return self.live_trace(p, n, every, length, mode)
            while True:
                chunk = p.stdout.read1(1 << 16)
                if not chunk:
                    break
                now = time.time() - t0
                if LIVE_DEAD and time.time() - LIVE_T0 > LIVE_DEAD:
                    print(f"live #{n}: dead at {now:.0f} s, sending nothing more", flush=True)
                    time.sleep(3600)
                    return
                if LIVE_DROP and now > LIVE_DROP:
                    print(f"live #{n}: dropped at {now:.0f} s", flush=True)
                    return
                if every and now >= stall_at:
                    if now < stall_at + length:  # silent on the open connection
                        if not silent:
                            print(f"live #{n}: silent at {now:.0f} s for {length:.0f} s ({mode})", flush=True)
                            silent = True
                        if mode == "hold":
                            held.append(chunk)
                        continue
                    self.wfile.write(b"".join(held))
                    print(f"live #{n}: sending again at {now:.0f} s ({sum(map(len, held)) // 1000} kB held back)", flush=True)
                    held, stall_at, silent = [], now + every, False
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            p.kill()

    def live_trace(self, p, n, every, length, mode):
        """The channel sent as FAKE_LIVE_TRACE says: by each moment after connecting, so many seconds
        of video (told by the stream's own clock, the PCR), and nothing in between. A stall on top
        (FAKE_LIVE_STALL) leaves batches out: the next one brings what they held, or (skip) doesn't."""
        t0, first, at, stall_at = time.time(), None, 0.0, every

        def read(upto, send):
            nonlocal first, at
            while at < upto:
                data = p.stdout.read(188 * 256)
                if not data:
                    raise BrokenPipeError
                if send:
                    self.wfile.write(data)
                for i in range(0, len(data), 188):  # the clock: 33 bits in a packet's adaptation field
                    if data[i + 3] & 0x20 and data[i + 4] and data[i + 5] & 0x10:
                        clock = (int.from_bytes(data[i + 6:i + 12], "big") >> 15) / 90000
                        first = clock if first is None else first
                        at = clock - first

        said = False
        for when, upto in trace_schedule():
            if every and stall_at <= when < stall_at + length:
                if not said:
                    print(f"live #{n}: silent at {when:.0f} s for {length:.0f} s ({mode})", flush=True)
                    said = True
                if mode == "skip":
                    read(upto, False)
                continue
            time.sleep(max(0.0, t0 + when - time.time()))
            if said:
                print(f"live #{n}: sending again at {when:.0f} s", flush=True)
                said, stall_at = False, when + every
            read(upto, True)

    def reply(self, body, ctype="application/json", status=200, headers=None, big=False):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if big and STALL:
            with _open_lock:
                _lists[0] += 1
                stall = _lists[0] % STALL == 0
            if stall:
                print(f"stalling list #{_lists[0]} halfway ({self.path.split('action=')[-1][:20] if 'action=' in self.path else 'guide'})", flush=True)
                self.wfile.write(body[: len(body) // 2])
                self.wfile.flush()
                time.sleep(600)
                return
        self.wfile.write(body)

    def do_GET(self):
        if DELAY:
            time.sleep(DELAY)
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/player_api.php":
            if q.get("username") != "tester" or q.get("password") != "secret":
                return self.reply(b'{"user_info":{"auth":0}}')
            action = q.get("action")
            data = {
                "get_live_categories": LIVE_CATS, "get_vod_categories": VOD_CATS, "get_series_categories": SERIES_CATS,
                # ESPN FHD and HD keep 2 days of catch-up (the SD backup none), CNN 1.
                "get_live_streams": [{"num": i, "name": n, "stream_id": 100 + i, "category_id": c, "epg_channel_id": e, "stream_icon": f"http://127.0.0.1:{PORT}/logo.png",
                                      "tv_archive": int(i in (1, 2, 12)), "tv_archive_duration": {1: 2, 2: 2, 12: 1}.get(i, 0)}
                                     for i, (n, c, e) in enumerate(LIVE)] if not os.environ.get("FAKE_LIVE")
                                    else json.load(open(os.environ["FAKE_LIVE"])),
                "get_vod_streams": [dict(v, stream_id=200 + i, added=str(1700000000 + i)) for i, v in enumerate(VOD)],
                "get_series": SERIES,
                "get_series_info": {"episodes": EPISODES.get(q.get("series_id"), {})},
            }.get(action, {"user_info": {"auth": 1}, "server_info": {"timezone": "UTC"}})
            return self.reply(json.dumps(data).encode(), big=action in ("get_live_streams", "get_vod_streams", "get_series"))
        if u.path == "/logo.png":
            return self.reply(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                            "1f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a2"
                                            "5f0000000049454e44ae426082"), "image/png")
        if u.path == "/xmltv.php":
            if os.environ.get("FAKE_GUIDE"):
                with open(os.environ["FAKE_GUIDE"], "rb") as f:
                    return self.reply(f.read(), "application/xml", headers={"Content-Encoding": "gzip"})
            return self.reply(xmltv(), "application/xml", big=True)
        if u.path.startswith(("/live/", "/movie/", "/series/", "/timeshift/")):
            # Like real panels: redirect to a plain-http "CDN" address (FAKE_HOPS: through more first).
            nxt = "/cdn" + u.path if HOPS <= 1 else f"/hop/{HOPS - 1}" + u.path
            return self.reply(b"", status=302, headers={"Location": f"http://{self.headers.get('Host')}{nxt}"})
        m = re.match(r"/hop/(\d+)(/.*)", u.path)
        if m:
            left = int(m[1]) - 1
            nxt = "/cdn" + m[2] if left <= 0 else f"/hop/{left}{m[2]}"
            return self.reply(b"", status=302, headers={"Location": f"http://{self.headers.get('Host')}{nxt}"})
        if u.path.startswith("/cdn/live/") and u.path.endswith(".ts") and CHANNEL:
            return self.live_channel()
        if u.path.startswith("/cdn/live/") and u.path.endswith(".m3u8") and os.environ.get("FAKE_HLS"):
            return self.reply(live_window().encode(), "application/vnd.apple.mpegurl")
        m = re.fullmatch(r"/play/seg/([\w.-]+\.ts)", u.path)
        if m and os.environ.get("FAKE_HLS"):
            with open(os.path.join(os.path.dirname(os.environ["FAKE_HLS"]), m[1]), "rb") as f:
                return self.reply(f.read(), "video/mp2t")
        if u.path.startswith("/cdn/") and u.path.endswith(".m3u8") and os.environ.get("FAKE_TS"):
            print("hls", u.path[4:], flush=True)
            return self.reply(b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:120\n#EXTINF:120,\n/clip.ts\n#EXT-X-ENDLIST\n",
                              "application/vnd.apple.mpegurl")
        if u.path == "/clip.ts" and os.environ.get("FAKE_TS"):
            with open(os.environ["FAKE_TS"], "rb") as f:
                return self.reply(f.read(), "video/mp2t")
        m = re.match(r"/cdn/(?:movie|series)/[^/]+/[^/]+/(\d+)\.\w+$", u.path)
        if m and m[1] in FILES:
            return self.send_file(FILES[m[1]])
        if u.path.startswith("/cdn/") and MEDIA and os.path.exists(MEDIA):
            with open(MEDIA, "rb") as f:
                body = f.read()
            # Byte ranges, like a real CDN: Apple's player won't play an MP4 without them.
            r = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            if r:
                start = int(r[1]) if r[1] else max(0, len(body) - int(r[2] or 0))
                end = min(int(r[2]), len(body) - 1) if r[1] and r[2] else len(body) - 1
                return self.reply(body[start:end + 1], "video/mp4", 206,
                                  {"Content-Range": f"bytes {start}-{end}/{len(body)}", "Accept-Ranges": "bytes"})
            return self.reply(body, "video/mp4", headers={"Accept-Ranges": "bytes"})
        self.reply(b"not found", "text/plain", 404)


LIVE_T0 = time.time()
_length = []


class PictureFirst:
    """ffmpeg's live stream without the sound that comes before its first picture. Joined in the middle
    of a recording (-ss, copied), ffmpeg sends the sound from there and the picture from the next
    keyframe, up to a GOP later. A real provider's connection starts on a picture with its sound (its
    bytes, 2026-12-06), and a TV handed sound with no picture after a card of ours stalled for as long
    (a Vizio over AirPlay: 2 s, 2026-12-09). The picture's packets are the ones with the clock (PCR);
    the others go out from the first that's stamped no earlier than the first picture."""

    def __init__(self, raw):
        self.raw, self.buf, self.video, self.first = raw, b"", None, None  # buf None: the sound has caught up

    def head(self, data):
        data, out = self.buf + data, bytearray()
        whole = len(data) - len(data) % 188
        for i in range(0, whole, 188):
            pid = int.from_bytes(data[i + 1:i + 3], "big") & 0x1FFF
            if self.video is None and data[i + 3] & 0x20 and data[i + 4] and data[i + 5] & 0x10:
                self.video = pid
            at = pes_time(data, i)
            if pid == self.video and at is not None and self.first is None:
                self.first = at
            elif pid not in (0, 0x11, 0x1000, self.video):
                if self.first is None or at is None or at < self.first - 0.03:
                    continue  # sound from before the first picture
                self.buf = None
                return bytes(out) + data[i:]
            out += data[i:i + 188]
        self.buf = data[whole:]
        return bytes(out)

    def _read(self, get, n):
        while self.buf is not None:
            data = get(n)
            if not data:
                return data
            out = self.head(data)
            if out:
                return out
        return get(n)

    def read(self, n):
        return self._read(self.raw.read, n)

    def read1(self, n):
        return self._read(self.raw.read1, n)


def pes_time(data, i):
    """The stamp (seconds) of what starts in the packet at i, None when nothing does."""
    if not data[i + 1] & 0x40:
        return None
    j = i + 4 + (1 + data[i + 4] if data[i + 3] & 0x20 else 0)
    if data[j:j + 3] != b"\x00\x00\x01" or j + 14 > i + 188 or not data[j + 7] & 0x80:
        return None
    b = data[j + 9:j + 14]
    return ((b[0] >> 1 & 7) << 30 | b[1] << 22 | b[2] >> 1 << 15 | b[3] << 7 | b[4] >> 1) / 90000


def channel_length():
    """FAKE_CHANNEL's length in seconds, asked of ffprobe once."""
    if not _length:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", CHANNEL],
                             capture_output=True, text=True).stdout
        _length.append(float(out.strip() or 60))
    return _length[0]


def trace_schedule():
    """(seconds after connecting, seconds of video sent by then), from FAKE_LIVE_TRACE: what came on
    connecting once, then its beat for ever."""
    with open(LIVE_TRACE, encoding="utf-8") as f:
        trace = json.load(f)
    t = m = 0.0
    for t, m in trace["head"]:
        yield t, m
    while True:
        for wait, video in trace["beat"]:
            t, m = t + wait, m + video
            yield t, m


def live_window():
    """FAKE_HLS looped as a live playlist: segment k is the (k % n)th, played from LIVE_T0 on."""
    with open(os.environ["FAKE_HLS"], encoding="utf-8") as f:
        lines = f.read().splitlines()
    segs = [(float(a.split(":")[1].rstrip(",")), b) for a, b in zip(lines, lines[1:]) if a.startswith("#EXTINF")]
    k, at, now = 0, 0.0, time.time() - LIVE_T0 + 20  # 20 s already there when it starts
    while at + segs[k % len(segs)][0] <= now:
        at += segs[k % len(segs)][0]
        k += 1
    first = max(0, k - 4)
    out = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{int(max(d for d, _ in segs)) + 1}",
           f"#EXT-X-MEDIA-SEQUENCE:{first}", f"#EXT-X-DISCONTINUITY-SEQUENCE:{first // len(segs)}",
           "#EXT-X-INDEPENDENT-SEGMENTS"]
    for i in range(first, k):
        if i and i % len(segs) == 0:
            out.append("#EXT-X-DISCONTINUITY")
        d, name = segs[i % len(segs)]
        out += [f"#EXTINF:{d:.6f},", f"/play/seg/{name}?t=token{i}"]
    return "\n".join(out) + "\n"


ThreadingHTTPServer((os.environ.get("FAKE_HOST", "127.0.0.1"), PORT), H).serve_forever()
