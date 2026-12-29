"""Roku TVs and players, over ECP: Roku's External Control Protocol, plain HTTP on port 8060 of the
home network, no pairing. It's how Roku's phone app and universal remotes drive the TV.

Roku's own way to play a URL from outside (the hidden Play on Roku app, 15985) was closed to everyone
but Roku in Roku OS 11.5. Media Assistant (channel 782875, free in Roku's store, open source:
github.com/MedievalApple/Media-Assistant) took the same request over: POST /launch/782875?u=URL&t=v
plays it, and /query/media-player says what's on, where, and for how long. So a Roku is ours to cast
to when two things are true, both set once at the TV:
  - Settings › System › Advanced system settings › Control by mobile apps › Network access is
    Permissive. Roku OS 16 comes set to Limited, which answers questions but turns away commands
    (and /query/apps: 403).
  - Media Assistant is installed.
Every Roku TV also takes AirPlay out of the box (airplay.py, its play queue); a Roku that's ready
here has both lines in the list, and the person picks.

What we learned on an onn Roku TV, Roku OS 16.0.4 (2026-12-01):
  - It starts in 2-3 s. HLS is honoured with EXT-X-START, so the converter's whole-movie playlist
    with ?start= begins exactly there: a seek is the same playlist handed again with a new start.
    Media Assistant itself takes no start position.
  - At the end its player keeps saying "play", stuck a fraction short of the length: an end is the
    position not moving near the end, not a state.
  - After Back or Home the home screen's own preview video reports "play" too: only what Media
    Assistant's player says counts (the plugin id).
  - A video it can't take is a clear error in status_message ("Unsupported video format: ...
    HEVC" on this 1080p one).
  - The remote's Play key pauses and goes on.
  - Volume: /query/audio-device (not in Roku's docs) says the speakers' level, 0 to 100, and whether
    they're muted. Nothing sets a level, but one VolumeUp or VolumeDown is one step and takes about
    45 ms (the Hisense, 2026-12-01), so a level is the difference pressed; VolumeMute toggles. A Roku
    stick or box, whose sound is the TV's, says no level, and has no volume here.
And on a Hisense Roku 58 (4K, the same OS): HEVC, HDR10, Dolby Vision and AV1 all play, but HLS made
of fMP4 segments with the sound in them plays with no sound at all (heard), so a Roku is handed
MPEG-TS segments (server.py asks the converter with ts=1). A seek shows Media Assistant's logo for a
moment: it's the film handed over again.
"""

import html
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode

PORT = 8060
APP = "782875"  # Media Assistant, as Roku's store installs it ("dev" when sideloaded)


class RokuError(Exception):
    pass


def _notify(st):
    """The state's on_state, in a log's hands rather than the reader's: a slow callback never stalls
    what comes off the TV. Same function in chromecast.py and airplay.py."""
    f = st.get("on_state")
    if f:
        threading.Thread(target=lambda: f(st), daemon=True).start()


def _get(host, path, timeout=3, port=None):
    with urllib.request.urlopen(f"http://{host}:{port or PORT}{path}", timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _post(host, path, timeout=5, port=None):
    """An ECP command. 403: the Roku is on Limited (or Disabled) and won't take commands."""
    try:
        with urllib.request.urlopen(urllib.request.Request(f"http://{host}:{port or PORT}{path}", b"", method="POST"), timeout=timeout):
            return
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise RokuError("the Roku won't take commands: set Settings › System › Advanced system settings › "
                            "Control by mobile apps › Network access to Permissive") from None
        if e.code == 404 and path.startswith("/launch/"):
            raise RokuError("Media Assistant isn't installed on the Roku (free in Roku's channel store)") from None
        raise RokuError(f"the Roku said HTTP {e.code}") from None


def _tag(xml, name):
    m = re.search(rf"<{name}>([^<]*)</{name}>", xml)
    return m[1].strip() if m else ""


def find(timeout=1.5):
    """The addresses of the Rokus on the network, by SSDP (Roku answers ST: roku:ecp)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    s.settimeout(0.25)
    found = set()
    try:
        q = b'M-SEARCH * HTTP/1.1\r\nHost: 239.255.255.250:1900\r\nMan: "ssdp:discover"\r\nST: roku:ecp\r\nMX: 1\r\n\r\n'
        for _ in range(2):
            s.sendto(q, ("239.255.255.250", 1900))
            until = time.time() + timeout / 2
            while time.time() < until:
                try:
                    data, (ip, _) = s.recvfrom(2048)
                except (socket.timeout, OSError):
                    continue
                if b"roku:ecp" in data.lower():
                    found.add(ip)
    except OSError:
        pass
    finally:
        s.close()
    return sorted(found)


def device(ip):
    """A Roku we can cast to at this address, as server.py lists TVs, or None: not a Roku, on Limited
    (its app list is refused), or without Media Assistant. Nothing that would show on the TV."""
    try:
        if f'id="{APP}"' not in _get(ip, "/query/apps"):
            return None
        info = _get(ip, "/query/device-info")
    except (OSError, ValueError):
        return None
    name = _tag(info, "user-device-name") or _tag(info, "friendly-device-name") or ip
    uid = _tag(info, "serial-number") or _tag(info, "device-id") or name
    wifi, wired = _tag(info, "wifi-mac"), _tag(info, "ethernet-mac")
    mac = wired or wifi if _tag(info, "network-type") == "ethernet" else wifi or wired
    return {"uid": uid, "name": name, "model": _tag(info, "friendly-model-name") or _tag(info, "model-name"), "host": ip, "mac": mac}


def active_app(xml):
    """The name of the channel (or input) that's on, from /query/active-app; None on the home screen
    (an app with no id, or one called Home) or when it's a screensaver."""
    m = re.search(r"<app\b([^>]*)>([^<]*)</app>", xml)
    attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', m[1])) if m else {}
    name = html.unescape(m[2]).strip() if m else ""
    if not attrs.get("id") or attrs.get("type") == "ssvr" or name.lower() in ("home", "roku"):
        return None
    return name or attrs["id"]


def probe(host, port=None, timeout=3.0):
    """Is someone using it? {busy, app, standby}. Not by /query/media-player: the home screen's own
    preview says "play" there. Nobody at the address is standby; one that's there but won't say is
    a RokuError, not a guess that it's free."""
    until = time.time() + timeout  # for both questions
    try:
        if _tag(_get(host, "/query/device-info", timeout, port), "power-mode") != "PowerOn":
            return {"busy": False, "app": None, "standby": True}
        app = active_app(_get(host, "/query/active-app", max(0.01, until - time.time()), port))
    except urllib.error.HTTPError as e:
        raise RokuError(f"the Roku didn't say what's on it (HTTP {e.code})") from None
    except urllib.error.URLError:
        return {"busy": False, "app": None, "standby": True}
    except OSError as e:
        raise RokuError(f"the Roku didn't say what's on it: {e}") from None
    return {"busy": bool(app), "app": app, "standby": False}


def loudness(host):
    """{volume: 0..1, muted} of the TV's own speakers, or {} where it doesn't say (a stick or box)."""
    try:
        m = re.search(r"<global>\s*<muted>(\w+)</muted>\s*<volume>(\d+)</volume>", _get(host, "/query/audio-device", 2))
    except (OSError, ValueError):
        return {}
    return {"volume": min(100, int(m[2])) / 100, "muted": m[1] == "true"} if m else {}


def player(xml):
    """/query/media-player as {state, time, duration, error}, counting only Media Assistant's player."""
    if f'plugin id="{APP}"' not in xml:
        return {"state": "idle"}
    m = re.search(r'<player state="(\w+)" error="(\w+)"', xml)
    state, error = (m[1], m[2] == "true") if m else ("none", False)
    ms = lambda name: int(re.sub(r"\D", "", _tag(xml, name)) or 0) / 1000  # noqa: E731
    st = {"state": {"play": "playing", "pause": "paused", "buffer": "buffering", "startup": "buffering",
                    "open": "buffering"}.get(state, "idle"), "time": ms("position"), "duration": ms("duration")}
    if error:
        st = {"state": "error", "error": _tag(xml, "status_message") or "the Roku couldn't play it"}
    elif "<is_live" in xml and re.search(r"<is_live[^>]*>true<", xml):
        st["duration"] = 0
    return st


def power_on(host, port=None, timeout=5):
    """Its remote's power-on key: nothing to one that's on."""
    _post(host, "/keypress/PowerOn", timeout, port)


class Session:
    """A video playing on one Roku through Media Assistant. status() is what the page shows."""

    POLL = 1.0

    def __init__(self, host, name=""):
        self.host, self.name = host, name
        self.state = {"state": "idle"}
        self.gen = 0
        self.lock = threading.Lock()
        self.on_state = None  # told every state the TV comes to: it's left as whatever made the session
        self._seen = "idle"   # the last one told, so the same word again isn't a transition
        self.dlog = None      # the server's debug line (server.py's dlog), when it's running: never the URL
        self._st = {"state": "idle"}  # what _set last made: what on_state is given

    def _set(self, **kw):
        st = dict(self._st, **kw)
        if kw.get("state") in ("loading", "playing", "paused", "buffering") and "error" not in kw:
            st.pop("error", None)
        self._st = self.state = st
        if "state" in kw and kw["state"] != self._seen:
            self._seen = kw["state"]
            _notify(dict(self._st, on_state=self.on_state))

    def play(self, url, start=0.0, title=""):
        """Hand it the URL (with where to start already in it) and wait until it plays or says no."""
        self.gen += 1
        gen = self.gen
        self._set(state="loading", title=title, time=start, duration=0)
        try:
            if "<power-mode>PowerOn</power-mode>" not in _get(self.host, "/query/device-info"):
                _post(self.host, "/keypress/PowerOn")  # a Roku TV asleep: on first, as its remote would
            # videoFormat=hls: the converter hands every Roku HLS (a playlist URL says nothing it can go by).
            _post(self.host, f"/launch/{APP}?" + urlencode({"u": url, "t": "v", "videoName": title or "slayarr", "videoFormat": "hls"}, quote_via=quote))
        except (OSError, RokuError) as e:
            self._set(state="error", error=f"couldn't play on {self.name or self.host}: {e}")
            return self.state
        # It answers at once; the player starts a couple of seconds later. Until then it's ours
        # loading. What it says first is still the last thing on (the last one playing on, or the
        # last one's error), so a word counts once it's the new one's: after buffering, or at the
        # start asked for, or an error still there after 8 s.
        launched, fresh = time.time(), False
        while time.time() < launched + 30 and self.gen == gen:
            time.sleep(0.5)
            try:
                st = player(_get(self.host, "/query/media-player"))
            except (OSError, ValueError):
                continue
            fresh = fresh or st["state"] == "buffering"
            if (st["state"] in ("playing", "paused") and (fresh or abs(st["time"] - start) < 10)
                    or st["state"] == "error" and (fresh or time.time() - launched > 8)):
                if self.dlog:
                    self.dlog(f"{self.name or self.host} (roku): started in {time.time() - launched:.1f}s")
                self._set(**st, title=title, seen=st.get("time"), at=time.time(), **loudness(self.host))
                break
        if self.gen == gen and self.state["state"] != "error":
            threading.Thread(target=self._poll, args=(gen,), daemon=True).start()
        return self.status()

    def _poll(self, gen):
        """What it's doing, every second, while this play is the one on. An end is the position not
        moving near the length (it keeps saying "play" there)."""
        still, misses = 0.0, 0
        while self.gen == gen:
            time.sleep(self.POLL)
            try:
                st = player(_get(self.host, "/query/media-player"))
                misses = 0
            except (OSError, ValueError):
                misses += 1
                if misses >= 10 and self.gen == gen:
                    self._set(state="error", error=f"lost touch with {self.name or self.host}")
                    return
                continue
            if self.gen != gen:
                return
            last = self.state
            if st["state"] == "playing" and st["duration"] and st["time"] >= st["duration"] - 3:
                still = still or time.time() if abs(st["time"] - (last.get("seen") or -1)) < 0.05 else 0.0
                if still and time.time() - still >= 2:
                    st["state"] = "ended"
            else:
                still = 0.0
            self._set(**st, title=last.get("title", ""), seen=st.get("time"), at=time.time(), **loudness(self.host))
            if st["state"] in ("idle", "ended", "error"):
                return

    def control(self, op, value=None):
        """play and pause (its remote's Play key, which does both: only pressed when it would do
        what's asked), volume (0..1: its volume keys pressed the difference), mute (its mute key,
        only when it would change something) and stop. A seek is handing it the playlist again
        (server.py)."""
        st = self.status()
        if op == "stop":
            return self.stop()
        if op in ("play", "pause"):
            if st.get("state") not in ("playing", "paused", "buffering"):
                raise RokuError("nothing playing")
            if (op == "pause") == (st.get("state") != "paused"):
                _post(self.host, "/keypress/Play")
                self._set(state="paused" if op == "pause" else "playing", at=time.time())
            return self.status()
        if op in ("volume", "mute"):
            now = loudness(self.host)
            if not now:
                raise RokuError("set the volume on the TV")
            if op == "mute":
                if bool(value) != now["muted"]:
                    _post(self.host, "/keypress/VolumeMute")
                    now["muted"] = bool(value)
            else:
                want = round(max(0.0, min(1.0, float(value))) * 100)
                key = "VolumeUp" if want > now["volume"] * 100 else "VolumeDown"
                for _ in range(abs(want - round(now["volume"] * 100))):
                    _post(self.host, f"/keypress/{key}")
                now = loudness(self.host) or now  # where it really is
            self._set(**now)
            return self.status()
        raise RokuError(f"a Roku can't {op} here")

    def stop(self):
        """Back to the TV's home screen, as a Chromecast goes back to its own."""
        self.gen += 1
        if self.state.get("state") not in ("idle", "ended", "error"):
            try:
                _post(self.host, "/keypress/Home")
            except (OSError, RokuError):
                pass
        self._set(state="idle")
        return self.state

    def close(self):
        self.gen += 1

    def status(self):
        st = dict(self.state)
        if st.get("state") == "playing" and st.get("at"):  # it's asked each second
            st["time"] = (st.get("time") or 0) + time.time() - st["at"]
        st.pop("at", None)
        st.pop("seen", None)
        return st
