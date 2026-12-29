"""Hand a video to an AirPlay receiver by its address, the way an iPhone does when you AirPlay a
video (not mirroring): the TV is given a URL and fetches the video itself, so nothing passes
through here but a few small messages.

The protocol is HTTP on the receiver's port (7000) with binary plists:
  POST /play          {Content-Location: URL, Start-Position-Seconds: S}  the TV starts playing it
  GET  /playback-info {duration, position, rate, readyToPlay, ...}          asked every 2 s
  POST /rate?value=0|1, /scrub?position=S, /stop
The TV stops the video when the connection that sent /play closes, so a session keeps it open
and asks /playback-info every 2 s, which also keeps it alive when the phone that started it
has gone to sleep.

AirPlay 2 receivers (feature bit 48) want the connection paired first: transient pairing, no
code (hap.py). An Apple TV set to ask for a code on screen needs a kept pairing (pair-setup
with that code, then pair-verify on each connection), which isn't built yet: it answers 470
and the session says so.

TVs from other makers (Vizio, Roku, LG, Samsung: Apple's AirPlay kit for TVs) have none of the
above: /play, /playback-info and the rest answer 404. They don't say feature bit 0, and take a
video the way a Mac hands them one from Safari, through a play queue (Session._queue):
  SETUP rtsp://us/ID     {sessionUUID, ...}             the session; the answer has an eventPort
  (connect to eventPort)                                 sealed like the first connection, with
                                                         "Events-Salt" keys: the TV's reports come
                                                         here as POST /command, each answered 200
  RECORD
  SETUP                  {streams: [{type: 130, ...}]}   a remote control stream; the answer has its streamID
  POST /command          {params: {data: <a plist>}}     on that stream (X-Apple-StreamID), the plist one of
      insertPlayQueueItem {item: {uuid, Content-Location, mediaType, Start-Position}}
      setRate {rate}, seek {time}, playbackInfo (asked every 2 s; the answer comes as a report)
  POST /feedback                                         every 2 s, or the TV ends the session
Times are {value, timescale, flags: 1}. There's no stop: the TV leaves its player when the
connections close. No timing server is needed for this (a Vizio never asked ours for the time).
Worked out on a Vizio M70Q7 (2026-11-26) from pyatv's session setup and castor's video queue
(github.com/stupside/castor, its video2.go).
"""

import plistlib
import re
import socket
import threading
import time
import uuid

import hap

FEATURE_VIDEO = 1 << 0       # AirPlay 1 video: any URL it can play
FEATURE_HLS = 1 << 4         # HLS URLs (what AirPlay 2 TVs say they take)
FEATURE_TRANSIENT = 1 << 48  # pairs with the fixed code, nothing kept
POLL = 2.0
UA = "AirPlay/550.10"
QUEUE_CLIENT = "A6B27562-B43A-4F2D-B75F-82391E250194"  # what a Mac calls its video queue (clientTypeUUID)


def features_of(text):
    """TXT/info "0x7F8AD0,0xBCF46" (low word, high word) or a number."""
    if isinstance(text, int):
        return text
    lo, _, hi = str(text).partition(",")
    try:
        return int(lo, 16) | (int(hi, 16) << 32 if hi else 0)
    except ValueError:
        return 0


class AirPlayError(Exception):
    pass


def _notify(st):
    """The state's on_state, in a log's hands rather than the reader's: a slow callback never stalls
    what comes off the TV. Same function in chromecast.py and roku.py."""
    f = st.get("on_state")
    if f:
        threading.Thread(target=lambda: f(st), daemon=True).start()


def _message(io, buf):
    """One HTTP-shaped message off io: its first line, headers and body, and what was read past it."""
    def more():
        got = io.recv(65536)
        if not got:
            raise AirPlayError("the TV closed the connection")
        return got
    while b"\r\n\r\n" not in buf:
        buf += more()
    head, buf = buf.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    n = int(headers.get("content-length", "0") or 0)
    while len(buf) < n:
        buf += more()
    return lines[0], headers, buf[:n], buf[n:]


def _time(seconds):
    return {"flags": 1, "value": int(seconds * 1000), "epoch": 0, "timescale": 1000}


def _seconds(t):
    """A time the TV sent, in seconds; None for none (a live channel's length is "indefinite")."""
    if not isinstance(t, dict) or not t.get("timescale") or not t.get("flags", 0) & 1 or t.get("flags", 0) & 28:
        return None
    return t["value"] / t["timescale"]


class Connection:
    """One HTTP/1.1 connection to the receiver, paired and sealed when it asks for that."""

    def __init__(self, host, port, features, timeout=15):
        self.host, self.port, self.features = host, port, features
        self.lock = threading.Lock()
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.io = self.sock
        self.buf = b""
        self.session = str(uuid.uuid4()).upper()
        self.secret = None  # the pairing's shared key: the event channel's keys come from it too
        self.cseq = 0
        self.dacp = uuid.uuid4().hex[:16].upper()
        if features & FEATURE_TRANSIENT:
            try:
                self.pair()
            except Exception:
                self.sock.close()
                raise

    def pair(self):
        srp = hap.SrpClient()
        m2 = self._pair_step(hap.tlv((hap.METHOD, b"\x00"), (hap.STATE, b"\x01"), (hap.FLAGS, b"\x10")))
        if hap.ERROR in m2 or hap.PUBLIC_KEY not in m2:
            raise AirPlayError(f"pairing refused ({m2.get(hap.ERROR, b'?').hex()})")
        m1 = srp.process(m2[hap.SALT], m2[hap.PUBLIC_KEY])
        m4 = self._pair_step(hap.tlv((hap.STATE, b"\x03"), (hap.PUBLIC_KEY, srp.public()), (hap.PROOF, m1)))
        if hap.ERROR in m4 or not srp.verify(m4.get(hap.PROOF, b"")):
            raise AirPlayError("pairing failed: the TV didn't prove it")
        self.secret = srp.key
        self.io = hap.Sealed(self.sock,
                             hap.hkdf(srp.key, b"Control-Salt", b"Control-Write-Encryption-Key"),
                             hap.hkdf(srp.key, b"Control-Salt", b"Control-Read-Encryption-Key"))

    def _pair_step(self, body):
        code, _, data = self.request("POST", "/pair-setup", body, {
            "Content-Type": "application/octet-stream", "X-Apple-HKP": "4"})
        if code != 200:
            raise AirPlayError(f"pairing: HTTP {code}")
        return hap.untlv(data)

    def request(self, method, path, body=b"", headers=None, plist=None, rtsp=False):
        """rtsp: the play queue's messages, the same shape under RTSP's name and numbered."""
        if plist is not None:
            body = plistlib.dumps(plist, fmt=plistlib.FMT_BINARY)
            headers = dict(headers or {}, **{"Content-Type": "application/x-apple-binary-plist"})
        h = {"Host": f"{self.host}:{self.port}", "User-Agent": UA, "Content-Length": str(len(body)),
             "X-Apple-Session-ID": self.session, **(headers or {})}
        with self.lock:
            if rtsp:
                h.update({"CSeq": self.cseq, "DACP-ID": self.dacp, "Client-Instance": self.dacp, "Active-Remote": 1})
                self.cseq += 1
            head = f"{method} {path} {'RTSP/1.0' if rtsp else 'HTTP/1.1'}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n"
            self.io.sendall(head.encode() + body)
            first, headers, body, self.buf = _message(self.io, self.buf)
            return int(first.split()[1]), headers, body

    def close(self):
        try:
            self.io.close()
        except OSError:
            pass


def info(host, port=7000, timeout=3):
    """GET /info: name, model, features (no pairing needed)."""
    c = Connection(host, port, 0, timeout)
    try:
        code, _, body = c.request("GET", "/info")
        return plistlib.loads(body) if code == 200 and body else {}
    finally:
        c.close()


def probe(host, port=7000, timeout=3.0):
    """Is it there? {busy, app, standby}. Never busy: a TV doesn't say over AirPlay what else is on it
    (another maker's has no /playback-info at all)."""
    try:
        info(host, port, timeout)
        there = True
    except (OSError, ValueError, AirPlayError):
        there = False
    return {"busy": False, "app": None, "standby": not there}


class Session:
    """A video playing on one receiver. status() is what the page shows."""

    def __init__(self, host, port, features, name=""):
        self.host, self.port, self.features, self.name = host, port, features, name
        self.conn = None
        self.events = None  # the play queue's second connection, where the TV reports
        self.stream = None  # and its stream's number: set while a video is in the queue
        self.item = ""
        self.played = False
        self.state = {"state": "idle"}
        self.alive = False
        self.gen = 0
        self.uri = ""    # the play queue's RTSP session, which volume is asked and set on
        self.loud = 0.3  # the last volume that wasn't mute, to come back to
        self.on_state = None  # told every state the TV comes to: it's left as whatever made the session
        self._seen = "idle"   # the last one told, so the same word again isn't a transition
        self.dlog = None      # the server's debug line (server.py's dlog), when it's running: never the URL
        self._st = {"state": "idle"}  # what _set last made: what on_state is given
        self._lock = threading.Lock()

    def _set(self, **kw):
        with self._lock:
            st = dict(self._st, **kw)
            if kw.get("state") in ("loading", "playing", "paused", "buffering") and "error" not in kw:
                st.pop("error", None)
                st.pop("why", None)
            self._st = self.state = st
            changed = "state" in kw and kw["state"] != self._seen
            if changed:
                self._seen = kw["state"]
        if changed:
            _notify(dict(self._st, on_state=self.on_state))

    def play(self, url, start=0.0, title=""):
        self.stop(quiet=True)
        self.gen += 1
        gen = self.gen
        self._set(state="loading", title=title, time=start, duration=0)
        self._step = "connect"
        began = time.time()
        try:
            self.conn = Connection(self.host, self.port, self.features)
            code, body = 404, b""
            if self.features & FEATURE_VIDEO or not self.conn.secret:
                self._step = "/play"
                code, _, body = self.conn.request("POST", "/play", plist={
                    "Content-Location": url, "Start-Position-Seconds": float(start),
                    "uuid": str(uuid.uuid4()).upper(), "rate": 1.0, "volume": 1.0,
                    "clientProcName": "slayarr", "streamType": 1, "mediaType": "file"})
            if code == 404 and self.conn.secret:  # no /play: another maker's TV, which has a play queue
                return self._queue(url, start, gen)
        except (OSError, AirPlayError, ValueError, KeyError, IndexError) as e:
            return self._fail(f"couldn't reach {self.name or self.host} ({self._step}): {e}")
        if self.dlog:
            self.dlog(f"{self.name or self.host} (airplay): {self._step} answered in {time.time() - began:.2f}s")
        if code == 470 or code == 401:
            return self._fail("this receiver asks for a code to pair (not supported yet)")
        if code >= 400:
            return self._fail(f"the receiver refused it (HTTP {code}) {body[:200].decode(errors='replace')}".strip())
        self.alive = True
        threading.Thread(target=self._poll, args=(gen,), daemon=True).start()
        return self.state

    def _over(self, state, error=None, why=None):
        """It ended here: nothing later from this play's threads counts."""
        self.alive = False
        self.gen += 1
        self.close()
        self._set(state=state, **({"error": error} if error else {}), **({"why": why} if why else {}))
        return self.state

    def _fail(self, why):
        return self._over("error", why)

    # ------------------------------------------------------------ the play queue (see the top)

    def _queue(self, url, start, gen):
        c = self.conn
        began = time.time()
        uri = self.uri = f"rtsp://{c.sock.getsockname()[0]}/{uuid.uuid4().int >> 96}"
        self._step = "SETUP"
        code, _, body = c.request("SETUP", uri, rtsp=True, plist={
            "deviceID": "AA:BB:CC:DD:EE:FF", "macAddress": "AA:BB:CC:DD:EE:FF", "sessionUUID": c.session,
            "name": "slayarr", "model": "slayarr", "sourceVersion": "550.10", "isMultiSelectAirPlay": True,
            "groupContainsGroupLeader": False, "senderSupportsRelay": False, "statsCollectionEnabled": False})
        if code != 200:
            return self._fail(f"the receiver refused the session (HTTP {code})")
        self._step = "eventPort"
        sock = socket.create_connection((self.host, plistlib.loads(body)["eventPort"]), timeout=15)
        sock.settimeout(None)
        self.events = hap.Sealed(sock,  # named from the TV's side: what it reads is what we write
                                 hap.hkdf(c.secret, b"Events-Salt", b"Events-Read-Encryption-Key"),
                                 hap.hkdf(c.secret, b"Events-Salt", b"Events-Write-Encryption-Key"))
        self.played = False
        threading.Thread(target=self._reports, args=(self.events, gen), daemon=True).start()
        self._step = "RECORD"
        c.request("RECORD", uri, rtsp=True)
        self._step = "stream SETUP"
        code, _, body = c.request("SETUP", uri, rtsp=True, plist={"streams": [{
            "type": 130, "controlType": 1, "channelID": c.session + "-RCS-2",
            "clientUUID": str(uuid.uuid4()).upper(), "clientTypeUUID": QUEUE_CLIENT}]})
        if code != 200:
            return self._fail(f"the receiver has no play queue (HTTP {code})")
        self.stream = plistlib.loads(body)["streams"][0]["streamID"]
        self.item = str(uuid.uuid4()).upper()
        never = {"flags": 0, "value": 0, "epoch": 0, "timescale": 0}
        item = {"uuid": self.item, "Content-Location": url, "playbackRestrictions": 0, "referenceRestrictions": 3,
                "supportsIntegratedTimeline": False, "allowedCommonMediaClientDataKeys": 0,
                "snapTimeToPausePlayback": False, "clientBundleID": "red.fission.slayarr",
                "mediaType": "file", "Start-Position": _time(start)}
        if ".m3u8" in url:  # HLS goes as "streaming", which a live playlist needs
            item.update(mediaType="streaming", timeToPausePlayback=never, timeToPauseBuffering=never)
            if not start:
                del item["Start-Position"]  # a channel starts where the TV likes, near its newest part
        # actionAtItemEnd 1: hold the last picture, so the end is reported (as iOS and macOS do).
        for command in ({"type": "insertPlayQueueItem", "item": item},
                        {"type": "setProperty", "property": "actionAtItemEnd", "value": 1},
                        {"type": "setRate", "rate": 1.0}):
            self._step = command["type"]
            code = self._command(command)
            if code != 200:
                return self._fail(f"the receiver refused it ({command['type']}: HTTP {code})")
        self.alive = True
        if self.dlog:
            self.dlog(f"{self.name or self.host} (airplay): play queue loaded in {time.time() - began:.2f}s")
        threading.Thread(target=self._ask, args=(gen,), daemon=True).start()
        return self.state

    def _command(self, command):
        data = plistlib.dumps(command, fmt=plistlib.FMT_BINARY)
        return self.conn.request("POST", "/command", rtsp=True, plist={"params": {"data": data}},
                                 headers={"X-Apple-StreamID": self.stream})[0]

    def _ask(self, gen):
        """Every 2 s: the feedback that keeps the session open, and where the video is."""
        n, timeouts = 0, 0
        while self.alive and gen == self.gen:
            n += 1
            try:
                self.conn.request("POST", "/feedback", rtsp=True)
                self._command({"type": "playbackInfo", "kind": "request", "messageID": n})
                timeouts = 0
                if n % 3 == 1:  # at the start, then every third time: the TV's own remote moves it too
                    try:
                        self._volume()
                    except (OSError, TimeoutError, AirPlayError):
                        pass  # a volume-read hiccup shouldn't kill a playing cast
            except TimeoutError as e:
                timeouts += 1
                if timeouts >= 3 and gen == self.gen and self.alive:
                    self._fail(f"lost the connection: {e}")
                    return
            except Exception as e:  # noqa: BLE001 - anything here ends the session
                if gen == self.gen and self.alive:
                    self._fail(f"lost the connection: {e}")
                return
            time.sleep(POLL)

    def _reports(self, io, gen):
        """What the TV says on the event channel: each a request, answered 200, most a command."""
        buf = b""
        try:
            while True:
                first, h, body, buf = _message(io, buf)
                io.sendall((f"{first.split()[-1]} 200 OK\r\nContent-Length: 0\r\nAudio-Latency: 0\r\n"
                            + (f"CSeq: {h['cseq']}\r\n" if "cseq" in h else "") + "\r\n").encode())
                if gen == self.gen and body and first.split()[1] == "/command":
                    c = plistlib.loads(body)
                    data = (c.get("params") or {}).get("data")
                    self._report(plistlib.loads(data) if isinstance(data, bytes) else c)
        except Exception as e:  # noqa: BLE001 - closed, by us or by the TV
            if gen == self.gen and self.alive:  # by the TV: it went back to its own screen
                self._over("idle", why=f"event channel closed ({type(e).__name__}: {e})")

    def _report(self, c):
        kind, name = c.get("type"), c.get("name", "")
        for key in ("item", "itemCurrent"):  # about another video (one someone else queued): not ours
            if isinstance(c.get(key), dict) and c[key].get("uuid", self.item) != self.item:
                return
        if kind in ("playbackState", "playbackInfo"):
            info = c.get("info") or c.get("params") or {}
            now = info.get("playbackState") or (name if kind == "playbackState" else "")
            if now == "stopped":
                return self._over("idle", why=f"{kind}: stopped") if self.played else self._over("error", "the TV stopped before playing it")
            self.played = self.played or now in ("playing", "paused")
            st = {}
            if now:
                st["state"] = {"playing": "playing", "paused": "paused"}.get(now, "buffering" if self.played else "loading")
            pos, dur = _seconds(info.get("position")), _seconds(info.get("duration"))
            if pos is not None:
                st["time"] = pos
            if "duration" in info:
                st["duration"] = dur or 0
            self._set(**st)
        elif kind == "notification" and name == "itemPlayedToEnd":
            self._over("ended", why="itemPlayedToEnd")
        elif kind == "notification" and name == "itemRemoved":
            self._over("idle", why="itemRemoved") if self.played else self._over("error", "the TV dropped it before playing it")
        elif kind == "error" or name == "itemFailedToPlayToEnd":
            code = (c.get("error") or {}).get("code", "") if isinstance(c.get("error"), dict) else ""
            self._over("error", f"the TV couldn't play it {code}".strip(), why=name or kind)
        elif kind == "unhandledURL" and not self.played and not (c.get("request") or {}).get("FCUP_Response_IsContentKeyRequest"):
            self._over("error", "the TV couldn't fetch the video", why="unhandledURL")

    def _poll(self, gen):
        started, seen_play, timeouts = time.time(), False, 0
        while self.alive and gen == self.gen:
            try:
                code, _, body = self.conn.request("GET", "/playback-info")
                p = plistlib.loads(body) if code == 200 and body else {}
                timeouts = 0
            except TimeoutError as e:
                timeouts += 1
                if timeouts >= 3 and gen == self.gen and self.alive:
                    self._fail(f"lost the connection: {e}")
                    return
                time.sleep(POLL)
                continue
            except Exception as e:  # noqa: BLE001 - anything here ends the session
                if gen == self.gen and self.alive:
                    self._fail(f"lost the connection: {e}")
                return
            if gen != self.gen:
                return
            rate, dur, pos = p.get("rate", 0.0), p.get("duration", 0.0), p.get("position", 0.0)
            ready = p.get("readyToPlay", False) or rate or pos
            seen_play = seen_play or bool(ready)
            if not p and seen_play or (seen_play and not ready and not dur and time.time() - started > 10):
                # The TV went back to its own screen: someone stopped it there.
                self.alive = False
                self.close()
                self._set(state="idle", why="playback-info empty")
                return
            state = "loading" if not seen_play else "buffering" if p.get("playbackBufferEmpty") and rate else "playing" if rate else "paused"
            self._set(state=state, time=pos, duration=dur if dur and dur == dur and dur != float("inf") else 0)
            time.sleep(POLL)

    # Volume, the way AirPlay has always carried it: an RTSP parameter in decibels, 0 the loudest,
    # -30 the quietest, -144 muted. A Vizio answered both ways (2026-11-27): asked, it said
    # "volume: -26.700001"; set to -24, it said -24 when asked again. Here it's 0..1 like a
    # Chromecast's. Only a play queue's session has this RTSP side; an Apple TV's /play is untried.
    def _volume(self):
        code, _, body = self.conn.request("GET_PARAMETER", self.uri, b"volume\r\n", {"Content-Type": "text/parameters"}, rtsp=True)
        m = re.search(rb"volume:\s*(-?[\d.]+)", body) if code == 200 else None
        if m:
            db = float(m[1])
            level = round(max(0.0, min(1.0, (db + 30) / 30)), 3)
            if db > -100 and level > 0:
                self.loud = level
            self._set(volume=level, muted=db <= -100)

    def _set_volume(self, level):
        level = max(0.0, min(1.0, level))
        if level > 0:
            self.loud = level
        db = -144.0 if level <= 0 else -30.0 + 30.0 * level
        self.conn.request("SET_PARAMETER", self.uri, f"volume: {db:.6f}\r\n".encode(), {"Content-Type": "text/parameters"}, rtsp=True)
        self._set(volume=round(level, 3), muted=level <= 0)

    def control(self, op, value=None):
        if not self.conn or not self.alive:
            raise AirPlayError("nothing playing")
        if self.stream is not None and op in ("play", "pause", "seek"):
            self._command({"type": "setRate", "rate": 1.0 if op == "play" else 0.0} if op != "seek" else
                          {"type": "seek", "kind": "request", "messageID": int(time.time()),
                           "item": {"uuid": self.item}, "time": _time(float(value))})
        elif op in ("play", "pause"):
            self.conn.request("POST", f"/rate?value={1 if op == 'play' else 0}.000000")
        elif op == "seek":
            self.conn.request("POST", f"/scrub?position={float(value):.6f}")
        elif op in ("volume", "mute") and self.stream is not None:
            self._set_volume(float(value) if op == "volume" else 0.0 if value else self.loud)
        elif op in ("volume", "mute"):
            raise AirPlayError("set the volume on the TV")  # no way found for a TV with /play
        elif op == "stop":
            self.stop()
        return self.state

    def stop(self, quiet=False):
        self.alive = False
        self.gen += 1
        if self.conn and self.stream is None:  # the play queue has no stop: closing is it
            try:
                self.conn.request("POST", "/stop")
            except Exception:  # noqa: BLE001
                pass
        self.close()
        if not quiet:
            self._set(state="idle")

    def close(self):
        conn, events, self.conn, self.events, self.stream = self.conn, self.events, None, None, None
        for x in (conn, events):
            if x:
                try:
                    x.close()
                except OSError:
                    pass

    def status(self):
        return self.state
