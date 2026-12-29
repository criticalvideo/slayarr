"""Play a URL on a Chromecast (or a TV with one built in) from the server, without Google's SDK:
the same Cast protocol the iPhone app speaks, and indexer/tests/fake_cast.py answers.

TLS to port 8009 (the device's own certificate, not checked: it's on the home network and has no
name a certificate could vouch for), each message a 4-byte length and a protobuf CastMessage whose
payload is JSON. Connect to receiver-0, launch Google's Default Media Receiver (CC1AD845), connect
to the app it starts, LOAD the URL. A ping every 5 s keeps the connection; the media status that
comes back is the session's status.
"""

import json
import socket
import ssl
import struct
import threading
import time

APP = "CC1AD845"
NS_CONN = "urn:x-cast:com.google.cast.tp.connection"
NS_BEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECV = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"
SENDER = "sender-slayarr"


def _varint(n):
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def encode(src, dst, ns, payload):
    def field(num, s):
        b = s.encode()
        return bytes([num << 3 | 2]) + _varint(len(b)) + b
    m = b"\x08\x00" + field(2, src) + field(3, dst) + field(4, ns) + b"\x28\x00" + field(6, json.dumps(payload))
    return struct.pack(">I", len(m)) + m


def decode(m):
    """{2: source, 3: destination, 4: namespace, 6: JSON text} of a CastMessage."""
    out, i = {}, 0

    def varint():
        nonlocal i
        v = shift = 0
        while True:
            b = m[i]
            i += 1
            v |= (b & 0x7F) << shift
            if not b & 0x80:
                return v
            shift += 7
    while i < len(m):
        key = varint()
        if key & 7 == 0:
            varint()
        elif key & 7 == 2:
            n = varint()
            out[key >> 3] = m[i:i + n]
            i += n
        else:
            break
    return {k: v.decode(errors="replace") for k, v in out.items() if k in (2, 3, 4, 6)}


class CastError(Exception):
    pass


def _notify(st):
    """The state's on_state, in a log's hands rather than the reader's: a slow callback never stalls
    what comes off the TV. Same function in airplay.py and roku.py."""
    f = st.get("on_state")
    if f:
        threading.Thread(target=lambda: f(st), daemon=True).start()


def _tls(raw):
    """The device's own certificate, not checked (see the top)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx.wrap_socket(raw)


IDLE_APPS = ("E8C28D3C", "00000000", "")  # Backdrop, the pictures it shows when nobody casts, and none at all
ACTIVE_MEDIA = ("PLAYING", "BUFFERING", "PAUSED")
MEDIA_CHECK = 1.5  # s at most for asking a background app whether it's actually playing


def in_use(status):
    """What a RECEIVER_STATUS says of the TV: {busy, app, standby, volume: {level, muted, fixed}}.
    Busy: something other than its idle screen is up, and the TV isn't in standby."""
    status = status if isinstance(status, dict) else {}
    v = status.get("volume")
    v = v if isinstance(v, dict) else {}
    standby = status.get("isStandBy")
    apps = status.get("applications")
    app = next((a for a in (apps if isinstance(apps, list) else [])
                if isinstance(a, dict) and not a.get("isIdleScreen") and a.get("appId") not in IDLE_APPS), None)
    busy = bool(app) and not standby
    return {"busy": busy, "app": (app.get("displayName") or app.get("appId")) if busy else None, "standby": standby,
            "volume": {"level": v.get("level"), "muted": v.get("muted"),
                       "fixed": v["controlType"] == "fixed" if v.get("controlType") else None}}


def _read_exact(sock, f, n, until):
    """Read exactly n bytes before until. None on EOF or deadline: the deadline caps the whole
    read, even when the bytes trickle in a few at a time."""
    out = b""
    while len(out) < n:
        left = until - time.time()
        if left <= 0:
            return None
        sock.settimeout(left)
        chunk = f.read1(min(n - len(out), 65536))
        if not chunk:
            return None
        out += chunk
    return out


def _media_busy(sock, f, transport, until):
    """Ask a non-idle app that has the media namespace whether it has active playback. False only
    when the matching reply is a MEDIA_STATUS list with no playing/paused entry; a timeout, error
    or malformed reply stays conservative (True: busy)."""
    deadline = min(until, time.time() + MEDIA_CHECK)
    timeout = deadline - time.time()
    if timeout <= 0:
        return True
    try:
        sock.settimeout(timeout)
        sock.sendall(encode(SENDER, transport, NS_CONN, {"type": "CONNECT"})
                     + encode(SENDER, transport, NS_MEDIA, {"type": "GET_STATUS", "requestId": 2}))
        while time.time() < deadline:
            head = _read_exact(sock, f, 4, deadline)
            if head is None:
                return True
            n = struct.unpack(">I", head)[0]
            body = _read_exact(sock, f, n, deadline)
            if body is None:
                return True
            m = decode(body)
            # A Chromecast often answers a media GET_STATUS to everyone ("*"), not only to us.
            if m.get(4) != NS_MEDIA or m.get(2) != transport or m.get(3) not in (SENDER, "*"):
                continue
            msg = json.loads(m.get(6) or "{}")
            if not isinstance(msg, dict):
                return True
            if msg.get("requestId") != 2:
                continue
            if msg.get("type") != "MEDIA_STATUS":
                return True
            status = msg.get("status")
            if not isinstance(status, list) or not all(isinstance(s, dict) for s in status):
                return True
            for s in status:
                ps = s.get("playerState")
                if not isinstance(ps, str) or not ps:
                    return True
                if ps in ACTIVE_MEDIA:
                    return True
            return False
    except (OSError, ValueError, IndexError, AttributeError):
        return True
    return True


def probe(host, port=8009, timeout=3.0):
    """Is someone using it? (in_use.) Only asks: nothing shows on the TV. Nobody at the address is
    standby. One that's there but doesn't answer is a CastError, not a guess that it's free."""
    until = time.time() + timeout  # for all of it, not each step
    try:
        raw = socket.create_connection((host, port), timeout=timeout)
    except OSError:
        return in_use({"isStandBy": True})
    try:
        with raw:
            remaining = until - time.time()
            if remaining <= 0:
                raise CastError("the Chromecast didn't say what's on it")
            raw.settimeout(remaining)
            with _tls(raw) as sock, sock.makefile("rb") as f:
                remaining = until - time.time()
                if remaining <= 0:
                    raise CastError("the Chromecast didn't say what's on it")
                sock.settimeout(remaining)
                sock.sendall(encode(SENDER, "receiver-0", NS_CONN, {"type": "CONNECT"})
                             + encode(SENDER, "receiver-0", NS_RECV, {"type": "GET_STATUS", "requestId": 1}))
                while time.time() < until:
                    head = _read_exact(sock, f, 4, until)
                    if head is None:
                        break
                    body = _read_exact(sock, f, struct.unpack(">I", head)[0], until)
                    if body is None:
                        break
                    msg = json.loads(decode(body).get(6) or "{}")
                    if not isinstance(msg, dict):
                        raise CastError("the Chromecast didn't say what's on it")
                    if msg.get("type") == "RECEIVER_STATUS":
                        st = msg.get("status")
                        apps = st.get("applications") if isinstance(st, dict) else None
                        if not isinstance(st, dict) or (apps is not None and not (
                                isinstance(apps, list) and all(isinstance(a, dict) for a in apps))):
                            raise CastError("the Chromecast didn't say what's on it")
                        info = in_use(st)
                        if not info["busy"]:
                            return info
                        for a in apps or []:
                            if a.get("isIdleScreen") or a.get("appId") in IDLE_APPS:
                                continue
                            name = a.get("displayName") or a.get("appId")
                            transport = a.get("transportId")
                            namespaces = a.get("namespaces")
                            has_media = (isinstance(transport, str) and transport != ""
                                         and isinstance(namespaces, list)
                                         and any(isinstance(n, dict) and n.get("name") == NS_MEDIA for n in namespaces))
                            if not has_media:
                                return dict(info, busy=True, app=name)
                            if _media_busy(sock, f, transport, until):
                                return dict(info, busy=True, app=name)
                        return dict(info, busy=False, app=None)
    except (OSError, ValueError, IndexError, AttributeError) as e:
        raise CastError(f"the Chromecast didn't say what's on it: {e}") from None
    raise CastError("the Chromecast didn't say what's on it")


class Session:
    def __init__(self, host, port=8009, name=""):
        self.host, self.port, self.name = host, port, name
        self.sock = None
        self.lock = threading.Lock()
        self.req = 0
        self.waiting = {}      # requestId -> [event, reply]
        self.transport = None  # the media app's id on the device
        self.app_session = None
        self.media_session = None
        self.volume = {}
        self.state = {"state": "idle"}
        self.gen = 0
        self.on_state = None  # told every state the TV comes to: it's left as whatever made the session
        self._seen = "idle"   # the last one told, so the same word again isn't a transition
        self.dlog = None      # the server's debug line (server.py's dlog), when it's running: never the URL
        self._st = {"state": "idle"}  # what _set last made: what on_state is given
        self._lock = threading.Lock()
        self.RECONNECT_DELAYS = (1, 2, 4)  # s between control-socket reconnect tries while playing

    def _set(self, **kw):
        with self._lock:
            st = dict(self._st, **kw)
            if kw.get("state") in ("loading", "playing", "paused", "buffering") and "error" not in kw:
                st.pop("error", None)
                st.pop("idle_reason", None)
            self._st = self.state = st
            changed = "state" in kw and kw["state"] != self._seen
            if changed:
                self._seen = kw["state"]
        if changed:
            _notify(dict(self._st, on_state=self.on_state))

    # ------------------------------------------------------------ the connection

    def _connect(self):
        if self.sock:
            return
        self.sock = _tls(socket.create_connection((self.host, self.port), timeout=8))
        self.sock.settimeout(None)
        self.transport = self.media_session = None
        self._send(NS_CONN, "receiver-0", {"type": "CONNECT"})
        sock = self.sock
        threading.Thread(target=self._read, args=(sock,), daemon=True).start()
        threading.Thread(target=self._beat, args=(sock,), daemon=True).start()

    def _send(self, ns, dst, payload):
        with self.lock:
            self.sock.sendall(encode(SENDER, dst, ns, payload))

    def _ask(self, ns, dst, payload, timeout=15):
        """Send with a requestId and wait for the reply that carries it."""
        self.req += 1
        rid = payload["requestId"] = self.req
        ev = [threading.Event(), None]
        self.waiting[rid] = ev
        self._send(ns, dst, payload)
        if not ev[0].wait(timeout):
            self.waiting.pop(rid, None)
            raise CastError(f"no answer to {payload['type']}")
        return self.waiting.pop(rid)[1]

    def _beat(self, sock):
        while self.sock is sock:
            try:
                self._send(NS_BEAT, "receiver-0", {"type": "PING"})
            except OSError:
                return
            time.sleep(5)

    def _read(self, sock):
        buf = b""
        try:
            while True:
                while len(buf) < 4 or len(buf) < 4 + struct.unpack(">I", buf[:4])[0]:
                    got = sock.recv(65536)
                    if not got:
                        raise OSError("closed")
                    buf += got
                n = struct.unpack(">I", buf[:4])[0]
                m, buf = decode(buf[4:4 + n]), buf[4 + n:]
                try:
                    msg = json.loads(m.get(6) or "{}")
                except ValueError:
                    continue
                self._got(m.get(4), m.get(2), msg)
        except (OSError, ssl.SSLError):
            pass
        if self.sock is sock:
            self.sock = None
            gen = self.gen
            if self.state.get("state") in ("playing", "paused", "buffering"):
                if self._reconnect(gen):
                    return
                if self.gen != gen:
                    return
                self._set(state="error", error="lost the connection to the Chromecast")
            elif self.state.get("state") not in ("idle", "error"):
                self._set(state="error", error="lost the connection to the Chromecast")

    def _reconnect(self, gen):
        """Re-attach to the already-running Chromecast player when the port-8009 control socket
        drops mid-cast, so a brief LAN/socket hiccup doesn't kill a healthy remux stream."""
        for attempt, delay in enumerate(self.RECONNECT_DELAYS, 1):
            if self.gen != gen:
                return True
            if delay:
                time.sleep(delay)
            if self.gen != gen:
                return True
            try:
                self._connect()
                st = self._ask(NS_RECV, "receiver-0", {"type": "GET_STATUS"}, timeout=5)
                if self.gen != gen:
                    return True
                app = next((a for a in st.get("status", {}).get("applications", []) if a.get("appId") == APP), None)
                if not app:
                    self.transport = self.media_session = None
                    self._set(state="idle")
                    return True
                self.transport, self.app_session = app["transportId"], app.get("sessionId")
                self._send(NS_CONN, self.transport, {"type": "CONNECT"})
                self._send(NS_MEDIA, self.transport, {"type": "GET_STATUS", "requestId": 0})
                if self.dlog:
                    self.dlog(f"{self.name or self.host} (chromecast): control socket dropped, reconnected (try {attempt})")
                return True
            except (OSError, ssl.SSLError, CastError):
                s, self.sock = self.sock, None
                self.transport = None
                if s:
                    try:
                        s.close()
                    except OSError:
                        pass
        return False

    def _got(self, ns, src, msg):
        t = msg.get("type")
        if ns == NS_BEAT and t == "PING":
            self._send(NS_BEAT, src, {"type": "PONG"})
            return
        if ns == NS_CONN and t == "CLOSE" and src == self.transport:
            self.transport = self.media_session = None
            self._set(state="idle", idle_reason=self.state.get("idle_reason") or "CLOSE")  # another sender took the TV, or the app quit
            return
        if t == "RECEIVER_STATUS":
            st = msg.get("status") if isinstance(msg.get("status"), dict) else {}
            vol = st.get("volume")
            if isinstance(vol, dict):
                self.volume = vol
            apps = st.get("applications")
            app = next((a for a in (apps if isinstance(apps, list) else [])
                        if isinstance(a, dict) and a.get("appId") == APP), None)
            if not app and self.transport and self.state.get("state") not in ("loading",):
                self.transport = self.media_session = None
                self._set(state="idle", idle_reason=self.state.get("idle_reason") or "CLOSE")
            fixed = isinstance(self.volume, dict) and self.volume.get("controlType") == "fixed"
            self._set(volume=None if fixed else (self.volume.get("level") if isinstance(self.volume, dict) else None),
                      muted=self.volume.get("muted") if isinstance(self.volume, dict) else None,
                      volume_fixed=True if fixed else None)
        elif t == "MEDIA_STATUS":
            for s in msg.get("status", []):
                self._media(s)
        elif t in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST"):
            self._set(state="error", error=f"the Chromecast couldn't play it ({t.lower()}{': ' + msg['reason'] if msg.get('reason') else ''})")
        w = self.waiting.get(msg.get("requestId"))
        if w:
            w[1] = msg
            w[0].set()

    def _media(self, s):
        self.media_session = s.get("mediaSessionId", self.media_session)
        ps = s.get("playerState", "")
        if ps == "IDLE":
            reason = s.get("idleReason")
            if reason == "ERROR":
                self._set(state="error", error="the Chromecast stopped with an error", idle_reason=reason)
            elif reason in ("FINISHED", "CANCELLED", "INTERRUPTED"):
                self._set(state="idle" if reason != "FINISHED" else "ended", idle_reason=reason)
            return
        dur = (s.get("media") or {}).get("duration") or self.state.get("duration") or 0
        self._set(state={"PLAYING": "playing", "PAUSED": "paused", "BUFFERING": "buffering"}.get(ps, "loading"),
                  time=s.get("currentTime", 0), duration=dur if dur and dur > 0 else 0, at=time.time())

    # ------------------------------------------------------------ what the server asks for

    def play(self, url, ctype="video/mp4", live=False, start=0.0, title="", fmp4=False, muted=False, volume=None):
        """muted: for trying a cast on a real TV without a sound. The TV is muted before anything is
        started on it, and one whose volume we can't set (fixed) is left alone. volume (0-100): a
        best-effort volume before it starts; a fixed-volume TV or one that refuses is played to anyway."""
        self.gen += 1
        self._set(state="loading", title=title, time=start, duration=0)
        began = time.time()

        def dbg(what):
            if self.dlog:
                self.dlog(f"{self.name or self.host} (chromecast): {what} in {time.time() - began:.1f}s")
        try:
            self._connect()
            dbg("connected")
            if muted:
                st = self._ask(NS_RECV, "receiver-0", {"type": "GET_STATUS"})
                if in_use(st.get("status") or {})["volume"]["fixed"]:
                    raise CastError("fixed volume")
                st = self._ask(NS_RECV, "receiver-0", {"type": "SET_VOLUME", "volume": {"muted": True, "level": 0.0}})
                if st.get("type") != "RECEIVER_STATUS" or in_use(st.get("status") or {})["volume"]["muted"] is not True:
                    raise CastError("it didn't say it's muted")
            elif volume is not None:
                try:
                    st = self._ask(NS_RECV, "receiver-0", {"type": "GET_STATUS"})
                    if in_use(st.get("status") or {})["volume"]["fixed"]:
                        dbg(f"volume {volume} skipped (fixed volume)")
                    else:
                        self._ask(NS_RECV, "receiver-0", {"type": "SET_VOLUME", "volume": {
                            "level": round(float(volume) / 100.0, 2), "muted": int(volume) == 0}})
                except Exception as e:  # noqa: BLE001 - best-effort: a bad answer never stops the play
                    dbg(f"volume {volume} failed ({e})")
            if not self.transport:
                st = self._ask(NS_RECV, "receiver-0", {"type": "GET_STATUS"})
                app = next((a for a in st.get("status", {}).get("applications", []) if a.get("appId") == APP), None)
                if not app:
                    st = self._ask(NS_RECV, "receiver-0", {"type": "LAUNCH", "appId": APP}, timeout=25)
                    app = next((a for a in st.get("status", {}).get("applications", []) if a.get("appId") == APP), None)
                    dbg("player launched")
                if not app:
                    raise CastError("the Chromecast didn't start its player")
                self.transport, self.app_session = app["transportId"], app.get("sessionId")
                self._send(NS_CONN, self.transport, {"type": "CONNECT"})
            media = {"contentId": url, "contentType": ctype, "streamType": "LIVE" if live else "BUFFERED",
                     "metadata": {"metadataType": 0, "title": title or "slayarr"}}
            if fmp4:  # HLS made of fMP4 segments: the receiver assumes TS unless told
                media.update(hlsSegmentFormat="fmp4", hlsVideoSegmentFormat="fmp4")
            reply = self._ask(NS_MEDIA, self.transport, {"type": "LOAD", "media": media, "autoplay": True,
                                                          "currentTime": 0 if live else float(start)}, timeout=30)
            dbg("LOAD answered")
        except (OSError, ssl.SSLError, CastError) as e:
            self.close()
            self._set(state="error", error=f"couldn't cast to {self.name or self.host}: {e}")
            return self.state
        if reply.get("type") == "MEDIA_STATUS":
            for s in reply.get("status", []):
                self._media(s)
        return self.state

    def control(self, op, value=None):
        if not self.sock:
            raise CastError("nothing playing")
        if op in ("volume", "mute") and self.volume.get("controlType") == "fixed":
            raise CastError("volume is fixed on this Chromecast: open Settings › Remotes & Accessories › Set up remote buttons › Volume control and choose Chromecast")
        if op == "volume":
            self._send(NS_RECV, "receiver-0", {"type": "SET_VOLUME", "volume": {"level": max(0.0, min(1.0, float(value)))}, "requestId": 0})
        elif op == "mute":
            self._send(NS_RECV, "receiver-0", {"type": "SET_VOLUME", "volume": {"muted": bool(value)}, "requestId": 0})
        elif op == "stop":
            self.stop()
        elif self.transport and self.media_session is not None:
            msg = {"type": {"play": "PLAY", "pause": "PAUSE", "seek": "SEEK"}[op], "mediaSessionId": self.media_session, "requestId": 0}
            if op == "seek":
                msg["currentTime"] = float(value)
            self._send(NS_MEDIA, self.transport, msg)
        return self.state

    def stop(self):
        """Quit the player on the TV (it goes back to its own screen) and let go of it."""
        self.gen += 1
        if self.sock and self.app_session:
            try:
                self._send(NS_RECV, "receiver-0", {"type": "STOP", "sessionId": self.app_session, "requestId": 0})
            except OSError:
                pass
        self.close()
        self._set(state="idle")

    def poll_status(self):
        """Ask the player where it is (debug: a position against the wall clock catches a stutter that
        never says BUFFERING). Its answer comes back as a MEDIA_STATUS. Never raises."""
        if not (self.sock and self.transport and self.media_session is not None):
            return
        try:
            self._send(NS_MEDIA, self.transport, {"type": "GET_STATUS", "mediaSessionId": self.media_session, "requestId": 0})
        except OSError:
            pass

    def close(self):
        self.gen += 1
        s, self.sock = self.sock, None
        self.transport = self.media_session = None
        if s:
            try:
                s.close()
            except OSError:
                pass

    def status(self):
        st = dict(self.state)
        if st.get("state") == "playing" and st.get("at"):  # the TV only reports now and then
            st["time"] = st.get("time", 0) + time.time() - st["at"]
        st.pop("at", None)
        if not st.get("volume_fixed"):
            st.pop("volume_fixed", None)
        if st.get("volume") is None:
            st.pop("volume", None)
        return st
