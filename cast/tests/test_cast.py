"""The cast container's own parts: an AirPlay 2 session against a fake TV (pairing, sealed HTTP,
/play and its controls, or the play queue other makers' TVs have instead), reading mDNS answers,
the URL a TV is given, Cast's message framing.
Chromecast sessions are tried against indexer/tests/fake_cast.py (macOS: it advertises itself)."""

import json
import os
import plistlib
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import airplay  # noqa: E402
import chromecast  # noqa: E402
import hap  # noqa: E402
import roku  # noqa: E402
import server  # noqa: E402


QUEUE_TV = airplay.FEATURE_HLS | airplay.FEATURE_TRANSIENT  # a Vizio, a Roku: no bit 0, no /play
PLAY_TV = QUEUE_TV | airplay.FEATURE_VIDEO


class FakeAirPlayTV:
    """An AirPlay 2 TV as far as a video goes: transient pairing, then sealed HTTP. With feature
    bit 0 it takes /play; without, /play is a 404 and it has a play queue, as a Vizio answered
    (2026-11-26): its reports go out on a second, sealed connection."""

    def __init__(self, features=QUEUE_TV, pin=hap.TRANSIENT_PIN):
        self.features, self.pin = features, pin
        self.calls, self.playing, self.position, self.rate = [], None, 0.0, 0.0
        self.events, self.item, self.sent = None, "", 0
        self.volume = -26.7  # decibels, as a Vizio said it
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen()
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def report(self, command):
        """Tell the sender something on the event channel, the way it sends commands."""
        for _ in range(100):
            if self.events:
                break
            time.sleep(0.01)
        body = plistlib.dumps({"params": {"data": plistlib.dumps(command, fmt=plistlib.FMT_BINARY)}}, fmt=plistlib.FMT_BINARY)
        self.sent += 1
        self.events.sendall(f"POST /command RTSP/1.0\r\nCSeq: {self.sent}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)

    def _command(self, c):
        t = c["type"]
        if t == "insertPlayQueueItem":
            self.item, self.playing = c["item"]["uuid"], c["item"]["Content-Location"]
            self.position, self.rate = airplay._seconds(c["item"].get("Start-Position")) or 0.0, 0.0
        elif t == "setRate":
            self.rate = c["rate"]
        elif t == "seek":
            self.position = airplay._seconds(c["time"])
        elif t == "playbackInfo":
            info = {"playbackState": "stopped"} if not self.playing else {
                "playbackState": "playing" if self.rate else "paused", "rate": self.rate,
                "position": airplay._time(self.position), "duration": airplay._time(600.0)}
            self.report({"type": "playbackInfo", "kind": "response", "messageID": c["messageID"],
                         "info": dict(info, item={"uuid": self.item})})

    def _serve(self, c):
        io, buf, srp, key, queued = c, b"", None, None, False
        legacy = self.features & airplay.FEATURE_VIDEO

        def read():
            nonlocal buf
            got = io.recv(65536)
            if not got:
                raise OSError
            buf += got
        try:
            while True:
                while b"\r\n\r\n" not in buf:
                    read()
                head, buf = buf.split(b"\r\n\r\n", 1)
                lines = head.decode().split("\r\n")
                method, path, proto = lines[0].split()[:3]
                h = {k.lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
                n = int(h.get("content-length", 0))
                while len(buf) < n:
                    read()
                body, buf = buf[:n], buf[n:]
                self.calls.append((method, path, io is not c))
                code, out, after = 200, b"", None
                if path == "/pair-setup":
                    t = hap.untlv(body)
                    if t.get(hap.STATE) == b"\x01":
                        srp = hap.SrpServer(self.pin)
                        out = hap.tlv((hap.STATE, b"\x02"), (hap.SALT, srp.salt), (hap.PUBLIC_KEY, srp.public()))
                    else:
                        m2 = srp.process(t[hap.PUBLIC_KEY], t[hap.PROOF])
                        out = hap.tlv((hap.STATE, b"\x04"), (hap.ERROR, b"\x02")) if m2 is None else hap.tlv((hap.STATE, b"\x04"), (hap.PROOF, m2))
                        if m2:
                            after = key = srp.key
                elif self.features & airplay.FEATURE_TRANSIENT and io is c:
                    code = 470  # unpaired
                elif method == "SETUP" and b"streams" in body:
                    out = plistlib.dumps({"streams": [{"streamID": 1, "type": 130}]}, fmt=plistlib.FMT_BINARY)
                elif method == "SETUP":
                    ev = socket.socket()
                    ev.bind(("127.0.0.1", 0))
                    ev.listen(1)

                    def accept(ev=ev, key=key):
                        s, _ = ev.accept()
                        ev.close()
                        self.events = hap.Sealed(s, hap.hkdf(key, b"Events-Salt", b"Events-Write-Encryption-Key"),
                                                 hap.hkdf(key, b"Events-Salt", b"Events-Read-Encryption-Key"))
                    threading.Thread(target=accept, daemon=True).start()
                    out = plistlib.dumps({"eventPort": ev.getsockname()[1]}, fmt=plistlib.FMT_BINARY)
                elif method == "RECORD" or path == "/feedback":
                    pass
                elif method == "GET_PARAMETER":
                    out = f"volume: {self.volume:.6f}\r\n".encode()
                elif method == "SET_PARAMETER":
                    self.volume = float(body.split(b":")[1])
                elif path == "/command":
                    queued = True
                    self._command(plistlib.loads(plistlib.loads(body)["params"]["data"]))
                elif not legacy:
                    code = 404  # no /play, /playback-info, /rate, /scrub or /stop here
                elif path == "/play":
                    p = plistlib.loads(body)
                    self.playing, self.position, self.rate = p["Content-Location"], p.get("Start-Position-Seconds", 0), 1.0
                elif path == "/playback-info":
                    out = plistlib.dumps({"duration": 600.0, "position": self.position, "rate": self.rate, "readyToPlay": True} if self.playing else {}, fmt=plistlib.FMT_BINARY)
                elif path.startswith("/rate"):
                    self.rate = float(path.split("=")[1])
                elif path.startswith("/scrub"):
                    self.position = float(path.split("=")[1])
                elif path == "/stop":
                    self.playing = None
                io.sendall(f"{proto} {code} X\r\nContent-Length: {len(out)}\r\n\r\n".encode() + out)
                if after:  # everything after M4 is sealed, the other way round from the sender
                    io = hap.Sealed(c, hap.hkdf(after, b"Control-Salt", b"Control-Read-Encryption-Key"),
                                    hap.hkdf(after, b"Control-Salt", b"Control-Write-Encryption-Key"))
                    io.buf = buf
                    buf = b""
        except (OSError, ValueError, KeyError):
            c.close()
            if queued:  # the queue has no stop: the sender leaving is it
                self.playing = None


class TestAirPlay(unittest.TestCase):
    def setUp(self):
        airplay.POLL = 0.05

    def play_pause_seek_stop(self, features):
        tv = FakeAirPlayTV(features)
        s = airplay.Session("127.0.0.1", tv.port, tv.features, "Fake")
        st = s.play("http://192.168.1.2:8080/remux/hls/x/index.m3u8", 42.0, "A Movie")
        self.assertNotEqual(st.get("state"), "error", st)
        self.assertEqual(tv.playing, "http://192.168.1.2:8080/remux/hls/x/index.m3u8")
        self.assertEqual(tv.position, 42.0)
        self.assertEqual(tv.calls[0][:2], ("POST", "/pair-setup"))
        self.assertTrue(all(sealed for m, p, sealed in tv.calls if p != "/pair-setup"))
        time.sleep(0.2)
        self.assertEqual(s.status()["state"], "playing")
        self.assertEqual(s.status()["duration"], 600.0)
        self.assertEqual(s.status()["title"], "A Movie")
        s.control("pause")
        time.sleep(0.2)
        self.assertEqual(s.status()["state"], "paused")
        s.control("seek", 300)
        time.sleep(0.2)
        self.assertEqual(s.status()["time"], 300.0)
        s.control("stop")
        time.sleep(0.1)
        self.assertIsNone(tv.playing)
        self.assertEqual(s.status()["state"], "idle")
        return tv

    def test_play_pause_seek_stop_on_a_tv_with_play(self):
        tv = self.play_pause_seek_stop(PLAY_TV)
        self.assertIn(("POST", "/play", True), tv.calls)

    def test_play_pause_seek_stop_on_a_tv_with_only_a_play_queue(self):
        tv = self.play_pause_seek_stop(QUEUE_TV)
        self.assertNotIn("/play", [p for _, p, _ in tv.calls])  # it says it has none: not even asked

    def test_a_tv_that_says_play_and_has_none_gets_the_queue(self):
        tv = FakeAirPlayTV()
        s = airplay.Session("127.0.0.1", tv.port, PLAY_TV)
        self.assertNotEqual(s.play("http://x/y.m3u8").get("state"), "error")
        self.assertEqual(tv.playing, "http://x/y.m3u8")
        s.stop()

    def test_the_queue_says_how_it_ended(self):
        for report, state, why in (({"type": "notification", "name": "itemPlayedToEnd"}, "ended", "itemPlayedToEnd"),
                                   ({"type": "error", "error": {"code": -12938}}, "error", "error"),
                                   ({"type": "playbackState", "name": "stopped"}, "idle", "playbackState: stopped"),
                                   ({"type": "notification", "name": "itemRemoved"}, "idle", "itemRemoved")):
            tv = FakeAirPlayTV()
            s = airplay.Session("127.0.0.1", tv.port, tv.features)
            s.play("http://x/y.m3u8")
            time.sleep(0.2)
            self.assertEqual(s.status()["state"], "playing")
            tv.report(dict(report, item={"uuid": "someone else's"}))
            time.sleep(0.1)
            self.assertEqual(s.status()["state"], "playing")
            tv.report(dict(report, item={"uuid": tv.item}))
            time.sleep(0.2)
            self.assertEqual(s.status()["state"], state)
            self.assertEqual(s.status().get("why"), why)
            self.assertIsNone(tv.playing)  # and the TV was let go

    def test_event_channel_close_records_why(self):
        tv = FakeAirPlayTV()
        s = airplay.Session("127.0.0.1", tv.port, tv.features)
        s.play("http://x/y.m3u8")
        time.sleep(0.2)
        self.assertEqual(s.status()["state"], "playing")
        tv.events.close()
        time.sleep(0.2)
        self.assertEqual(s.status()["state"], "idle")
        self.assertIn("event channel closed", s.status().get("why", ""))

    def test_unreachable_tv_says_which_step_failed(self):
        s = airplay.Session("127.0.0.1", 1, QUEUE_TV, "Dead TV")
        st = s.play("http://x/y.m3u8")
        self.assertEqual(st["state"], "error")
        self.assertIn("(connect)", st["error"])

    def test_volume_on_a_tv_with_a_play_queue(self):
        tv = FakeAirPlayTV()
        s = airplay.Session("127.0.0.1", tv.port, tv.features)
        s.play("http://x/y.m3u8")
        time.sleep(0.3)
        self.assertEqual((s.status()["volume"], s.status()["muted"]), (0.11, False))  # -26.7 dB of -30..0
        s.control("volume", 0.5)
        self.assertEqual(tv.volume, -15.0)
        self.assertEqual(s.status()["volume"], 0.5)
        s.control("mute", True)
        self.assertEqual((tv.volume, s.status()["muted"]), (-144.0, True))
        s.control("mute", False)
        self.assertEqual(tv.volume, -15.0)  # back to where it was
        tv.volume = -3.0                    # turned up with the TV's own remote
        time.sleep(0.4)
        self.assertEqual(s.status()["volume"], 0.9)
        s.stop()

    def test_volume_on_a_tv_with_play_is_its_remotes(self):
        tv = FakeAirPlayTV(PLAY_TV)
        s = airplay.Session("127.0.0.1", tv.port, tv.features)
        s.play("http://x/y.m3u8")
        with self.assertRaises(airplay.AirPlayError):
            s.control("volume", 0.5)
        s.stop()

    def test_a_channel_starts_where_the_tv_likes(self):
        self.assertEqual(airplay._seconds(airplay._time(42.5)), 42.5)
        self.assertIsNone(airplay._seconds({"flags": 17, "value": 0, "timescale": 1000}))  # indefinite: live

    def test_wrong_code_says_so(self):
        tv = FakeAirPlayTV(pin=b"1234")  # one that wants its own code
        st = airplay.Session("127.0.0.1", tv.port, tv.features).play("http://x/y.m3u8")
        self.assertEqual(st["state"], "error")

    def test_a_tv_stopped_from_its_remote_ends_the_session(self):
        for features in (PLAY_TV, QUEUE_TV):
            tv = FakeAirPlayTV(features)
            s = airplay.Session("127.0.0.1", tv.port, tv.features)
            s.play("http://x/y.m3u8")
            time.sleep(0.2)
            tv.playing = None
            time.sleep(0.3)
            self.assertEqual(s.status()["state"], "idle")

    def test_features(self):
        self.assertEqual(airplay.features_of("0x7F8AD0,0xBCF46") >> 48 & 1, 1)
        self.assertEqual(airplay.features_of("0x5A7FFFF7"), 0x5A7FFFF7)



class FakeConverter:
    """The converter as far as a cast goes: hls/start, probe and stop, and what it was asked."""

    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlsplit
        me = self
        self.calls = []  # (path, {param: value})
        self.no_frame = False  # no picture to give
        self.over = ""  # /session's over: why a live session ended on its own ("provider")
        self.keep_reply = {"ok": True, "held": True}
        self.keep_status = 200
        self.away = 0  # 429: its places are full; 502: it's restarting (the gateway answers, with no word of its own)
        self.clock = time.time  # tests may replace this to move the converter's clock
        self.hls_idle = None  # seconds a session lives with no keep (None: it never expires)
        self.sessions = {}  # sid -> {"last": clock, "stopped": bool, "served": int}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                me.calls.append((u.path, q))
                # As Cloudflare does in front of a server: Python's own name is turned away (error 1010).
                if self.headers.get("User-Agent", "").startswith("Python-urllib"):
                    self.send_response(403)
                    self.send_header("Content-Length", "17")
                    self.end_headers()
                    return self.wfile.write(b"error code: 1010\n")
                if me.away and (me.away != 429 or u.path == "/remux/hls/start"):
                    body = json.dumps({"error": "too many streams (4/4)"}).encode() if me.away == 429 else b""
                    self.send_response(me.away)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                if u.path.endswith("/frame.jpg"):  # a picture of what's on, or none to give
                    body = b"" if me.no_frame else b"\xff\xd8a picture\xff\xd9"
                    self.send_response(200 if body else 204)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                bad = "broken" in q.get("src", "")
                if u.path == "/remux/keep":
                    sess = me.sessions.get(q.get("sid"))
                    expired = me.hls_idle is not None and sess is not None and (
                        sess["stopped"] or me.clock() - sess["last"] > me.hls_idle)
                    if me.keep_status != 200:
                        code, reply = me.keep_status, me.keep_reply
                    elif sess is None:
                        code, reply = 404, {"error": "no such session"}
                    elif expired:
                        code, reply = 200, {"ok": False, "held": False, "expired": True}
                    else:
                        sess["last"] = me.clock()
                        code, reply = 200, me.keep_reply
                    body = json.dumps(reply).encode()
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                if u.path.startswith("/remux/hls/") and u.path != "/remux/hls/start":
                    parts = u.path.split("/")
                    sess = me.sessions.get(parts[3] if len(parts) > 3 else "")
                    alive = sess is not None and not sess["stopped"] and (
                        me.hls_idle is None or me.clock() - sess["last"] <= me.hls_idle)
                    if alive:
                        sess["served"] += 1
                    body = b"media" if alive else b"session gone"
                    self.send_response(200 if alive else 404)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                if not bad and u.path == "/remux/hls/start":
                    me.sessions[q.get("sid")] = {"last": me.clock(), "stopped": False, "served": 0}
                elif u.path == "/remux/stop":
                    sess = me.sessions.get(q.get("sid"))
                    if sess:
                        sess["stopped"] = True
                out = {"/remux/hls/start": {"playlist": f"hls/{q.get('sid')}/index.m3u8", "vod": "novod" not in q.get("src", ""), "start": 40.0},
                       "/remux/probe": {"duration": 900.0}, "/remux/stop": {},
                       "/remux/session": {"over": me.over} if me.over else {"alive": True}}.get(u.path)
                body = json.dumps({"error": "no such file"} if bad or out is None else out).encode()
                self.send_response(500 if bad or out is None else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def asked(self, path):
        return [q for p, q in self.calls if p == path]

    def get(self, path):
        import urllib.error
        import urllib.request
        try:
            req = urllib.request.Request(self.base + path, headers={"User-Agent": "slayarr"})
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()


class TestCasts(unittest.TestCase):
    """A cast: the server plays a list on a TV by itself (server.Cast)."""

    def setUp(self):
        airplay.POLL = 0.05
        self.conv, self.tv = FakeConverter(), FakeAirPlayTV()
        self.dev = {"id": "tv1", "name": "Fake TV", "kind": "airplay", "host": "127.0.0.1", "port": self.tv.port, "features": self.tv.features, "model": ""}
        self.base_for, server.base_for = server.base_for, lambda dev: self.conv.base
        server.CASTS.clear()
        server.SESSIONS.clear()

    def tearDown(self):
        server.base_for = self.base_for

    def cast(self, *names, t=0.0):
        items = server.cast_items({"items": [{"src": f"https://tv.example/idx/play/movie/{n}?p=pass", "title": n.title(), "ref": {"id": n}} for n in names]})
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        return c, c.start(0, t)

    def end_of_video(self):
        self.tv.report({"type": "notification", "name": "itemPlayedToEnd", "item": {"uuid": self.tv.item}})
        time.sleep(0.2)

    def test_the_players_sound_settings_go_to_the_converter(self):
        item = {"src": "https://tv.example/idx/play/movie/one?p=pass", "fx": "boost6,level", "eq": "1,0,0,0,0,0,0,0,0,-3"}
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, server.cast_items({"items": [item]}))
        c.start(0, 0.0)
        start = self.conv.asked("/remux/hls/start")[0]
        self.assertEqual((start["fx"], start["eq"]), (item["fx"], item["eq"]))
        bad = server.cast_items({"items": [{**item, "fx": "volume=9", "eq": "1;2"}]})[0]
        self.assertFalse({"fx", "eq"} & set(bad))

    def test_the_tv_gets_the_converters_hls_on_the_home_address(self):
        c, st = self.cast("one", t=42.0)
        self.assertNotEqual(st["state"], "error", st)
        start = self.conv.asked("/remux/hls/start")[0]
        self.assertEqual(start["src"], self.conv.base + "/idx/play/movie/one?p=pass")  # the link, by the home network
        self.assertEqual((start["t"], start["hevc"]), ("42.000", "1"))
        self.assertEqual(self.tv.playing, f"{self.conv.base}/remux/hls/{start['sid']}/index.m3u8")
        self.assertEqual(self.tv.position, 42.0)
        time.sleep(0.2)
        st = c.status()
        self.assertEqual((st["state"], st["title"], st["i"], st["n"], st["next"], st["ref"]), ("playing", "One", 0, 1, "", {"id": "one"}))
        self.assertEqual(st["duration"], 600.0)

    def test_the_subtitles_picked_in_the_player_are_on_in_what_the_tv_is_handed(self):
        link = lambda n: f"https://tv.example/idx/play/movie/{n}?p=pass"  # noqa: E731
        items = server.cast_items({"items": [{"src": link("one"), "sub": 2}, {"src": link("two")}, {"src": link("novod"), "sub": 1}]})
        self.assertEqual([it.get("sub") for it in items], [2, None, 1])
        for bad in ("2", -1, 2.5, True, 100, None, [2]):  # only a small whole number is a track
            self.assertNotIn("sub", server.cast_items({"items": [{"src": link("one"), "sub": bad}]})[0])
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        c.start(0)
        sid = self.conv.asked("/remux/hls/start")[-1]["sid"]
        # A TV with only a play queue is another maker's: tv=1, so HDR gets the tracks too.
        self.assertEqual(self.tv.playing, f"{self.conv.base}/remux/hls/{sid}/index.m3u8?sub=2&tv=1")
        self.assertNotIn("sub", self.conv.asked("/remux/hls/start")[-1])  # the converter writes every track anyway
        c.start(1)  # nothing picked: what it always got
        self.assertTrue(self.tv.playing.endswith("/index.m3u8"), self.tv.playing)
        c.start(2)  # not a movie playlist (made from where it's asked): no tracks in it to turn on
        self.assertTrue(self.tv.playing.endswith("/index.m3u8"), self.tv.playing)
        # Apple's own (it has /play) refuses HDR behind a main playlist: no tv=1.
        apple = FakeAirPlayTV(features=PLAY_TV)
        dev = dict(self.dev, id="tv2", port=apple.port, features=apple.features)
        c2 = server.CASTS["tv2"] = server.Cast(dev, items)
        c2.start(0)
        self.assertTrue(apple.playing.endswith("/index.m3u8?sub=2"), apple.playing)
        c.end(), c2.end()

    def test_the_next_one_starts_when_one_ends_and_the_list_running_out_ends_it(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        c.tick()
        self.assertEqual(c.status()["next"], "Two")
        first = self.conv.asked("/remux/hls/start")[0]["sid"]
        self.end_of_video()
        c.tick()
        starts = self.conv.asked("/remux/hls/start")
        self.assertEqual([q["src"].split("/")[-1].split("?")[0] for q in starts], ["one", "two"])
        self.assertEqual(starts[1]["t"], "0.000")
        self.assertIn({"sid": first}, self.conv.asked("/remux/stop"))  # the first one's converter session went
        self.assertTrue(self.tv.playing.endswith(f"/hls/{starts[1]['sid']}/index.m3u8"))
        time.sleep(0.2)
        st = c.status()
        self.assertEqual((st["state"], st["i"], st["title"], st["done"]), ("playing", 1, "Two", [{"id": "one"}]))
        c.tick()
        self.end_of_video()
        c.tick()
        self.assertEqual(server.CASTS, {})
        self.assertEqual(len(self.conv.asked("/remux/stop")), 2)

    def live(self, fill=None):
        it = {"src": "https://tv.example/idx/play/live/9?p=pass", "title": "Lightning @ Canadiens", "live": True}
        items = server.cast_items({"items": [dict(it, **({} if fill is None else {"fill": fill}))]})
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        c.start(0)
        time.sleep(0.2)
        c.tick()
        return c

    def test_a_channel_the_provider_stopped_sending_waits_for_play_with_a_note(self):
        c = self.live()
        self.assertEqual(self.conv.asked("/remux/hls/start")[0]["fill"], "1")  # the card when the provider stops
        c.since -= 120
        self.conv.over = "provider"  # the converter gave up: the TV played its last card to the end
        self.end_of_video()
        c.tick()
        self.assertIs(server.CASTS.get(self.dev["id"]), c)
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)  # not started again
        st = c.status()
        self.assertEqual((st["state"], st["note"]), ("ended", "Your provider stopped sending it. Play tries again."))
        c.control("pause")  # nothing to pause
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)
        self.conv.over = ""
        c.control("play")  # try the provider again
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 2)
        self.assertFalse(c.gave)
        c.gave, server.GAVE_FOR = time.time() - 5, 1
        try:
            c.tick()  # left stopped long enough: the cast is over
        finally:
            server.GAVE_FOR = 600
        self.assertEqual(server.CASTS, {})

    def test_a_channel_that_ended_otherwise_is_put_back_on_as_before(self):
        c = self.live()
        c.since -= 120
        self.end_of_video()
        c.tick()
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 2)
        self.assertFalse(c.gave)

    def test_gap_filling_turned_off_is_passed_on(self):
        self.live(fill=0)
        self.assertEqual(self.conv.asked("/remux/hls/start")[0]["fill"], "0")

    def test_stopped_at_the_tv_is_the_end_of_the_cast(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        c.tick()
        self.tv.report({"type": "playbackState", "name": "stopped", "item": {"uuid": self.tv.item}})
        time.sleep(0.2)
        c.tick()
        self.assertEqual(server.CASTS, {})
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)  # two never started

    def test_a_tv_that_leaves_while_paused_starts_again_there_on_play(self):
        c, _ = self.cast("one", "two", t=100.0)
        time.sleep(0.2)
        c.control("pause")
        time.sleep(0.2)
        c.tick()
        self.assertEqual(c.status()["state"], "paused")
        at = c.status()["time"]
        first = self.conv.asked("/remux/hls/start")[0]["sid"]
        # A TV left paused quits its player after a while: the same word as Stop on its remote.
        self.tv.report({"type": "playbackState", "name": "stopped", "item": {"uuid": self.tv.item}})
        time.sleep(0.2)
        c.tick()
        self.assertIs(server.CASTS.get(self.dev["id"]), c)             # not the end of the cast
        self.assertIn({"sid": first}, self.conv.asked("/remux/stop"))  # the provider's connection isn't held meanwhile
        st = c.status()
        self.assertEqual((st["state"], st["time"], st["title"], st["next"]), ("paused", at, "One", "Two"))
        c.tick()
        self.assertIs(server.CASTS.get(self.dev["id"]), c)
        c.control("pause")                                             # nothing to pause: stays as it is
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)
        c.control("play")
        starts = self.conv.asked("/remux/hls/start")
        self.assertEqual((len(starts), starts[1]["src"].split("/")[-1].split("?")[0], float(starts[1]["t"])), (2, "one", at))
        time.sleep(0.2)
        c.tick()
        self.assertEqual(c.status()["state"], "playing")
        self.end_of_video()                                            # and the list goes on as before
        c.tick()
        self.assertEqual(c.status()["title"], "Two")

    def test_one_left_paused_too_long_is_over_and_stop_ends_one_that_waits(self):
        for how in ("too long", "stop"):
            c, _ = self.cast("one")
            time.sleep(0.2)
            c.control("pause")
            time.sleep(0.2)
            c.tick()
            self.tv.report({"type": "playbackState", "name": "stopped", "item": {"uuid": self.tv.item}})
            time.sleep(0.2)
            c.tick()
            self.assertIn(self.dev["id"], server.CASTS)
            if how == "stop":
                c.control("stop")
            else:
                c.asleep -= server.ASLEEP_FOR + 1
                c.tick()
            self.assertEqual(server.CASTS, {}, how)

    def test_one_that_wont_start_is_passed_over(self):
        c, _ = self.cast("one", "broken", "three")
        time.sleep(0.2)
        c.tick()
        self.end_of_video()
        c.tick()
        time.sleep(0.2)
        st = c.status()
        self.assertEqual((st["i"], st["title"]), (2, "Three"))
        self.assertIn("Broken", st["note"])

    def test_a_first_one_that_wont_start_says_why(self):
        c, st = self.cast("broken")
        self.assertEqual(st["state"], "error")
        self.assertIn("no such file", st["error"])

    def test_a_movie_made_from_where_its_asked_seeks_by_starting_again(self):
        c, _ = self.cast("novod", t=40.0)
        time.sleep(0.2)
        st = c.status()
        self.assertEqual(self.tv.position, 0.0)       # the TV plays the piece from its start
        self.assertEqual(st["duration"], 900.0)        # the converter's word, not the piece's
        self.assertGreaterEqual(st["time"], 40.0)      # on the movie's clock
        c.control("seek", 300.0)
        self.assertEqual(self.conv.asked("/remux/hls/start")[-1]["t"], "300.000")
        c.control("next")                              # nothing after it: stays
        self.assertIn(self.dev["id"], server.CASTS)
        c.control("stop")
        self.assertEqual(server.CASTS, {})
        self.assertIsNone(self.tv.playing)

    def test_two_tvs_at_once_are_two_casts(self):
        other = FakeAirPlayTV()
        dev2 = dict(self.dev, id="tv2", name="Bedroom", port=other.port)
        c1, _ = self.cast("startrek", "startrek2")
        items = server.cast_items({"items": [{"src": "https://tv.example/idx/play/live/9?p=x", "title": "Football", "live": True}]})
        c2 = server.CASTS["tv2"] = server.Cast(dev2, items)
        self.assertNotEqual(c2.start(0)["state"], "error")
        time.sleep(0.2)
        self.assertEqual((c1.status()["title"], c2.status()["title"], c2.status()["live"]), ("Startrek", "Football", True))
        self.assertNotIn("t", self.conv.asked("/remux/hls/start")[-1])  # a channel has no spot to start at
        c1.tick(), c2.tick()
        self.end_of_video()  # the movie ends in the living room
        c1.tick(), c2.tick()
        time.sleep(0.2)
        self.assertEqual((c1.status()["title"], c2.status()["state"]), ("Startrek2", "playing"))
        self.assertIsNotNone(other.playing)
        c1.control("stop")
        self.assertEqual(list(server.CASTS), ["tv2"])
        self.assertIsNotNone(other.playing)  # the bedroom plays on
        c2.control("stop")

    def test_casts_that_use_every_stream_the_provider_allows(self):
        """A provider allows so many streams at once. When the casts hold them all, /devices says so
        and /room says whether one more title would need one of them, so a page can ask first."""
        from http.server import ThreadingHTTPServer
        import urllib.request
        plan = {"live": {"s": 0, "max": 1}, "movie": {}, "episode": {"s": 1, "max": 2}}  # movies: Plex's
        takes, server.takes = server.takes, lambda kind, ident, v="": plan.get(kind, {})
        auth, server.AUTH = server.AUTH, "none"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/cast/{path}", timeout=10) as r:
                return json.load(r)
        try:
            c1, _ = self.cast("startrek")  # a movie from Plex: none of the provider's streams
            self.assertEqual((server.filled(), get("room?kind=live&id=9")), ([], {"full": False}))
            other = FakeAirPlayTV()
            items = server.cast_items({"items": [{"src": "https://tv.example/idx/play/live/9?p=x", "title": "Football", "live": True}]})
            c2 = server.CASTS["tv2"] = server.Cast(dict(self.dev, id="tv2", name="Bedroom", port=other.port), items)
            c2.start(0)
            full = [{"s": 0, "max": 1, "tvs": [{"id": "tv2", "name": "Bedroom", "title": "Football"}]}]
            self.assertEqual((server.filled(), get("devices")["full"]), (full, full))
            self.assertEqual(get("room?kind=live&id=4"), {"full": True, **full[0]})
            self.assertEqual(get("room?kind=movie&id=m"), {"full": False})    # Plex's: there's room
            self.assertEqual(get("room?kind=episode&id=s1_5"), {"full": False})  # another playlist, with two
            c2.control("stop")
            self.assertEqual((server.filled(), get("room?kind=live&id=4")), ([], {"full": False}))
            c1.control("stop")
        finally:
            server.takes, server.AUTH = takes, auth
            srv.shutdown()

    def test_the_indexer_is_asked_which_stream_a_link_takes(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        asked = []

        class Indexer(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                body = json.dumps({"s": 1, "max": 2} if "/episode/" in self.path else {}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Indexer)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        was, server.INDEXER_URL = server.INDEXER_URL, f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            self.assertEqual(server.takes_link("https://tv.example/idx/play/episode/s1_5?ext=mkv&p=pass"), {"s": 1, "max": 2})
            self.assertEqual(server.takes_link("https://tv.example/idx/play/movie/m?v=2&p=pass"), {})
            self.assertEqual(asked, ["/conn/episode/s1_5", "/conn/movie/m?v=2"])  # never the pass
            self.assertEqual(server.takes("movie", "../x"), {})
            server.INDEXER_URL = "http://127.0.0.1:9"  # nobody there: not counted, and nothing fails
            self.assertEqual(server.takes("live", "9"), {})
        finally:
            server.INDEXER_URL = was
            srv.shutdown()

    def test_intros_are_skipped_and_the_credits_go_on_to_the_next(self):
        asked = []
        marks, server.marks_for = server.marks_for, lambda path, key: asked.append((path, key)) or {"intro": [10.0, 40.0], "credits": [550.0, None], "pending": False}
        try:
            items = server.cast_items({"items": [{"src": f"https://tv.example/idx/play/episode/{n}?p=x", "title": f"Ep {n}", "ref": {"id": n}, "skips": f"show1/{n}"} for n in (1, 2)]
                                       + [{"src": "https://tv.example/idx/play/episode/3?p=x", "title": "Ep 3", "skips": "../../etc"}]})
            self.assertEqual([i["skips"] for i in items], ["show1/1", "show1/2", ""])  # only the indexer's own path
            c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items, "the-key")
            c.start(0)
            time.sleep(0.3)
            self.assertEqual(asked, [("show1/1", "the-key")])
            c.tick()                              # at 0:00: before the intro
            self.assertEqual(self.tv.position, 0.0)
            self.tv.position = 12.0               # into the intro
            time.sleep(0.2)
            c.tick()
            self.assertEqual(self.tv.position, 40.0)
            self.tv.position = 15.0               # gone back to watch it: left alone this time
            time.sleep(0.2)
            c.tick()
            self.assertEqual(self.tv.position, 15.0)
            self.tv.position = 552.0              # the credits, with an episode after this one
            time.sleep(0.2)
            c.tick()
            time.sleep(0.3)
            st = c.status()
            self.assertEqual((st["i"], st["title"], st["done"]), (1, "Ep 2", [{"id": 1}]))
            self.assertEqual(asked[-1], ("show1/2", "the-key"))
            c.control("stop")
            # nothing after it: the credits are jumped to the end instead
            c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items[:1], "the-key")
            c.start(0)
            time.sleep(0.3)
            self.tv.position = 552.0
            time.sleep(0.2)
            c.tick()
            self.assertEqual(self.tv.position, 599.0)
            c.control("stop")
        finally:
            server.marks_for = marks

    def test_no_skipping_unless_asked(self):
        marks, server.marks_for = server.marks_for, lambda path, key: self.fail("asked for skips nobody wanted")
        try:
            c, _ = self.cast("one", "two")
            time.sleep(0.2)
            self.tv.position = 12.0
            time.sleep(0.2)
            c.tick()
            self.assertEqual(self.tv.position, 12.0)
            c.control("stop")
        finally:
            server.marks_for = marks

    def test_only_play_links_are_taken(self):
        for bad in ({}, {"items": []}, {"items": [{"src": "https://elsewhere.example/video.mp4"}]}, {"items": [{"src": "file:///etc/passwd"}]}, {"items": ["x"]}):
            with self.assertRaises(ValueError):
                server.cast_items(bad)

    def test_a_picture_of_whats_on_comes_from_the_converter(self):
        old_poll, airplay.POLL = airplay.POLL, 3600  # one poll at start, then none while we count the TV's calls
        self.addCleanup(setattr, airplay, "POLL", old_poll)
        c, st = self.cast("one", t=42.0)
        self.assertEqual(c.frame(50.0)[:2], b"\xff\xd8")
        path, q = next(x for x in reversed(self.conv.calls) if x[0].endswith("/frame.jpg"))
        self.assertEqual((path, q["t"]), (f"/remux/hls/{c.sid}/frame.jpg", "50.0"))  # the whole movie: the video's clock
        for _ in range(100):  # the first poll's last request, before its long sleep
            if any(m == "GET_PARAMETER" for m, _, _ in self.tv.calls):
                break
            time.sleep(0.01)
        asked = len(self.tv.calls)
        self.conv.no_frame = True
        self.assertIsNone(c.frame(50.0))      # none to give: no picture, and no error
        self.assertIsNone(c.frame(float("nan")))
        self.conv.no_frame = False
        c.asleep = 1.0                        # the TV left while paused: the converter's session is gone
        self.assertIsNone(c.frame(50.0))
        c.asleep, c.sid = 0.0, ""
        self.assertIsNone(c.frame(50.0))
        self.assertEqual(len(self.tv.calls), asked)  # the TV is never asked for it

    def test_a_picture_of_a_movie_made_from_where_it_was_asked_is_on_the_tvs_clock(self):
        c, st = self.cast("novod", t=42.0)
        self.assertEqual(c.offset, 40.0)
        self.assertIsNotNone(c.frame(55.0))
        self.assertEqual(next(q for p, q in reversed(self.conv.calls) if p.endswith("/frame.jpg"))["t"], "15.0")

    def test_over_http_as_a_page_asks(self):
        from http.server import ThreadingHTTPServer
        import urllib.request
        auth, server.AUTH = server.AUTH, "none"
        server.DEVICES[self.dev["id"]] = self.dev
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        at = f"http://127.0.0.1:{srv.server_address[1]}/cast/"

        def get(path, body=None):
            req = urllib.request.Request(at + path, data=json.dumps(body).encode() if body is not None else None)
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(r.headers["Access-Control-Allow-Origin"], "*")
                return json.load(r)
        try:
            st = get("play?device=tv1", {"t": 30, "items": [{"src": "https://tv.example/idx/play/episode/7?p=x", "title": "Show S1E1", "ref": {"tk": "a"}},
                                                             {"src": "https://tv.example/idx/play/episode/8?p=x", "title": "Show S1E2", "ref": {"tk": "b"}}]})
            self.assertEqual((st["cast"], st["title"], st["next"], st["ref"]), (True, "Show S1E1", "Show S1E2", {"tk": "a"}))
            time.sleep(0.2)
            row = next(d for d in get("devices")["devices"] if d["id"] == "tv1")
            self.assertEqual((row["state"], row["cast"]["title"], row["cast"]["n"]), ("playing", "Show S1E1", 2))
            get("control?device=tv1&op=seek&v=120")
            time.sleep(0.2)
            self.assertEqual(get("status?device=tv1")["time"], 120.0)
            for path, code in (("frame?device=tv1&t=121", 200), ("frame?device=nosuch&t=1", 204), ("frame?device=tv1&t=x", 204)):
                with urllib.request.urlopen(at + path, timeout=10) as r:  # a picture, or nothing: never an error
                    self.assertEqual((r.status, r.headers["Access-Control-Allow-Origin"], r.read()[:2]), (code, "*", b"\xff\xd8" if code == 200 else b""))
            self.assertEqual(get("control?device=tv1&op=next")["title"], "Show S1E2")
            self.assertEqual(get("health")["casts"], 1)
            self.assertEqual(get("control?device=tv1&op=stop")["state"], "idle")
            self.assertNotIn("cast", next(d for d in get("devices")["devices"] if d["id"] == "tv1"))
        finally:
            server.AUTH = auth
            server.DEVICES.pop("tv1", None)
            srv.shutdown()


class TestCastPauseKeepAndRecovery(unittest.TestCase):
    """A cast paused past the converter's idle limit is kept alive, abandoned pauses end, and a lost
    VOD session recovers once from the spot it was at."""

    def setUp(self):
        airplay.POLL = 0.05
        self.conv, self.tv = FakeConverter(), FakeAirPlayTV()
        self.dev = {"id": "tv1", "name": "Fake TV", "kind": "airplay", "host": "127.0.0.1", "port": self.tv.port,
                    "features": self.tv.features, "model": ""}
        self.base_for, server.base_for = server.base_for, lambda dev: self.conv.base
        self.addCleanup(setattr, server, "base_for", self.base_for)
        server.CASTS.clear()
        server.SESSIONS.clear()
        self.addCleanup(server.CASTS.clear)
        self.addCleanup(server.SESSIONS.clear)
        server.LAST_END.pop(self.dev["id"], None)
        self.addCleanup(server.LAST_END.pop, self.dev["id"], None)
        for name in ("KEEP_EVERY", "KEEP_MAX", "PAUSED_FOR"):
            self.addCleanup(setattr, server, name, getattr(server, name))
        server.KEEP_EVERY = 5

    def cast(self, *names, t=0.0):
        items = server.cast_items({"items": [{"src": f"https://tv.example/idx/play/movie/{n}?p=pass", "title": n.title(),
                                              "ref": {"id": n}} for n in names]})
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        return c, c.start(0, t)

    def live_cast(self):
        items = server.cast_items({"items": [{"src": "https://tv.example/idx/play/live/9?p=pass", "title": "Game", "live": True}]})
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        return c, c.start(0)

    def pause(self, c):
        c.control("pause")
        time.sleep(0.2)
        c.tick()

    def error(self):
        self.tv.report({"type": "error", "error": {"code": -12938}, "item": {"uuid": self.tv.item}})
        time.sleep(0.2)

    def tearDown(self):
        for s in list(server.SESSIONS.values()):
            try:
                s.stop(quiet=True)
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
        self.conv.srv.shutdown()
        self.conv.srv.server_close()
        self.tv.srv.close()

    def test_a_paused_vod_is_kept_alive_and_resumes_at_the_same_spot(self):
        now = [1000.0]
        self.conv.clock = lambda: now[0]
        self.conv.hls_idle = 600  # the converter's 10 min idle limit
        c, _ = self.cast("one", "two", t=100.0)
        time.sleep(0.2)
        c.tick()
        sid = self.conv.asked("/remux/hls/start")[0]["sid"]
        self.pause(c)
        self.assertEqual(self.conv.asked("/remux/keep"), [{"sid": sid}])  # first paused tick protects it at once
        # Pause for 12 min (720 s > the 600 s idle limit), the keep pings every KEEP_EVERY keeping it alive.
        c.paused_at -= 12 * 60
        for _ in range(4):
            now[0] += 180
            c.kept_at -= server.KEEP_EVERY + 1
            c.tick()
        self.assertGreater(now[0] - 1000.0, self.conv.hls_idle)
        self.assertEqual(len(self.conv.asked("/remux/keep")), 5)
        self.assertEqual(self.conv.asked("/remux/stop"), [])  # the session was never dropped by the cast
        self.assertFalse(c.keep_stopped)
        self.assertEqual(self.conv.get(f"/remux/hls/{sid}/index.m3u8")[0], 200)  # still alive past the idle limit
        c.control("play")
        time.sleep(0.2)
        c.tick()
        st = c.status()
        self.assertEqual((st["state"], st["title"]), ("playing", "One"))
        self.assertGreaterEqual(st["time"], 100.0)
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)  # same session: no restart, no error
        self.assertTrue(self.tv.playing.endswith(f"/remux/hls/{sid}/index.m3u8"))
        self.assertEqual(self.conv.get(f"/remux/hls/{sid}/seg0.ts")[0], 200)  # it serves the resumed media
        self.assertGreaterEqual(self.conv.sessions[sid]["served"], 2)
        # A session nobody keeps expires at the idle limit.
        self.assertEqual(self.conv.get("/remux/hls/start?sid=unkept&src=https://tv.example/idx/play/movie/one")[0], 200)
        now[0] += self.conv.hls_idle + 1
        self.assertEqual(self.conv.get("/remux/hls/unkept/index.m3u8")[0], 404)

    def test_live_and_reload_casts_are_not_kept(self):
        c, _ = self.live_cast()
        time.sleep(0.2)
        c.tick()
        self.pause(c)
        self.assertEqual(self.conv.asked("/remux/keep"), [])
        c.control("stop")
        c2, _ = self.cast("novod")
        self.assertTrue(c2.reload)
        time.sleep(0.2)
        c2.tick()
        self.pause(c2)
        self.assertEqual(self.conv.asked("/remux/keep"), [])

    def test_keep_failure_timeout_and_refusal_are_handled(self):
        c, _ = self.cast("one")
        time.sleep(0.2)
        c.tick()
        self.pause(c)
        self.assertEqual(len(self.conv.asked("/remux/keep")), 1)
        self.conv.keep_status = 500
        c.kept_at -= server.KEEP_EVERY + 1
        c.tick()  # failed keep: swallowed, tried again next time
        self.assertFalse(c.keep_stopped)
        real = server.ask

        def timeout(url, timeout=20, header=True):
            if "/remux/keep" in url:
                raise ValueError("couldn't reach the converter: timed out")
            return real(url, timeout, header)
        server.ask = timeout
        try:
            c.kept_at -= server.KEEP_EVERY + 1
            c.tick()
        finally:
            server.ask = real
        self.assertFalse(c.keep_stopped)
        self.conv.keep_status = 200
        self.conv.keep_reply = {"ok": False, "held": False}
        c.kept_at -= server.KEEP_EVERY + 1
        c.tick()
        self.assertTrue(c.keep_stopped)
        before = len(self.conv.asked("/remux/keep"))
        c.kept_at -= server.KEEP_EVERY + 1
        c.tick()
        self.assertEqual(len(self.conv.asked("/remux/keep")), before)  # held: false stops the pings
        c.control("play")
        time.sleep(0.2)
        c.tick()
        self.assertFalse(c.keep_stopped)  # playing again clears it

    def test_keep_pings_stop_after_keep_max_while_pause_continues(self):
        c, _ = self.cast("one")
        time.sleep(0.2)
        c.tick()
        self.pause(c)
        self.assertEqual(len(self.conv.asked("/remux/keep")), 1)
        c.paused_at = time.time() - server.KEEP_MAX - 1
        c.kept_at = 0.0
        c.tick()
        self.assertEqual(len(self.conv.asked("/remux/keep")), 1)
        self.assertIs(server.CASTS.get(self.dev["id"]), c)

    def test_a_lost_session_restarts_the_same_item_once_from_the_spot(self):
        c, _ = self.cast("one", "two", t=10.0)
        time.sleep(0.2)
        self.tv.position = 120.0
        time.sleep(0.2)
        c.tick()
        self.error()
        c.tick()
        starts = self.conv.asked("/remux/hls/start")
        self.assertEqual(len(starts), 2, starts)
        self.assertIn("/play/movie/one", starts[1]["src"])
        self.assertAlmostEqual(float(starts[1]["t"]), 120.0, delta=2.0)
        self.assertEqual(c.i, 0)
        self.assertTrue(c.retried)
        self.assertEqual(c.status()["title"], "One")

    def test_a_second_error_does_not_loop_and_advances_to_the_next(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        c.tick()
        self.error()
        c.tick()
        self.assertEqual(c.i, 0)
        self.assertTrue(c.retried)
        time.sleep(0.2)
        self.error()
        c.tick()
        time.sleep(0.2)
        st = c.status()
        self.assertEqual((st["i"], st["title"]), (1, "Two"))
        starts = self.conv.asked("/remux/hls/start")
        self.assertEqual([q["src"].split("/")[-1].split("?")[0] for q in starts], ["one", "one", "two"])
        self.assertFalse(c.retried)

    def test_a_second_error_with_nothing_after_ends_the_cast(self):
        c, _ = self.cast("one")
        time.sleep(0.2)
        c.tick()
        self.error()
        c.tick()
        self.assertIs(server.CASTS.get(self.dev["id"]), c)
        time.sleep(0.2)
        self.error()
        c.tick()
        self.assertEqual(server.CASTS, {})
        self.assertEqual(server.LAST_END[self.dev["id"]]["reason"], "error")
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 2)

    def test_an_error_before_anything_played_does_not_restart(self):
        c, _ = self.cast("one")
        self.error()
        c.tick()
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)
        self.assertEqual(server.CASTS, {})
        self.assertEqual(server.LAST_END[self.dev["id"]]["reason"], "error")

    def test_a_failed_backstop_advances_to_the_next(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        c.tick()
        c.items[0]["src"] = "https://tv.example/idx/play/movie/broken?p=pass"
        self.error()
        c.tick()
        self.assertEqual((c.i, c.status()["title"]), (1, "Two"))
        self.assertFalse(c.retried)

    def test_a_failed_backstop_with_nothing_after_ends_the_cast(self):
        c, _ = self.cast("one")
        time.sleep(0.2)
        c.tick()
        c.items[0]["src"] = "https://tv.example/idx/play/movie/broken?p=pass"
        self.error()
        c.tick()
        self.assertEqual(server.CASTS, {})
        self.assertEqual(server.LAST_END[self.dev["id"]]["reason"], "error")

    def held(self, c, i=0):
        """The cast is still there, waiting on item i with its whole list."""
        self.assertIs(server.CASTS.get(self.dev["id"]), c)
        st = c.status()
        self.assertEqual((st["state"], st["i"], st["n"], st["note"]), ("paused", i, len(c.items), server.HOLDING))
        return st

    def test_a_restarting_or_full_converter_holds_the_cast_and_its_list(self):
        for away in (502, 429):
            with self.subTest(away=away):
                c, _ = self.cast("one", "two", t=10.0)
                time.sleep(0.2)
                self.tv.position = 120.0
                time.sleep(0.2)
                c.tick()
                self.conv.away = away
                self.error()
                c.tick()
                self.assertAlmostEqual(self.held(c)["time"], 120.0, delta=2.0)
                c.tick()  # too soon to ask again
                c.tried -= server.HOLD_EVERY
                before = c.until
                c.tick()
                self.held(c)
                self.assertEqual(c.until, before, "trying again doesn't stretch the minute")
                self.conv.away = 0
                c.tried -= server.HOLD_EVERY
                c.tick()
                time.sleep(0.2)
                st = c.status()
                self.assertEqual((st["title"], st["n"], st.get("note")), ("One", 2, None))
                self.assertIn(st["state"], ("playing", "buffering", "loading"))
                self.assertAlmostEqual(float(self.conv.asked("/remux/hls/start")[-1]["t"]), 120.0, delta=2.0)
                c.control("stop")

    def test_after_a_minute_a_held_cast_waits_for_play(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        c.tick()
        self.conv.away = 429
        self.error()
        c.tick()
        c.tried = c.until = time.time() - server.HOLD_EVERY - 1
        c.tick()
        asked = len(self.conv.calls)
        c.tick()
        self.assertEqual((len(self.conv.calls), c.status()["note"]), (asked, server.HELD))
        with self.assertRaises(ValueError):  # Play while it's still full: said, and nothing lost
            c.control("play")
        c.tick()
        self.held(c)
        self.conv.away = 0
        c.control("play")
        self.assertEqual((c.status()["title"], c.asleep, c.note), ("One", 0.0, ""))

    def test_the_next_one_is_held_too_not_passed_over(self):
        c, _ = self.cast("one", "two", "three")
        time.sleep(0.2)
        c.tick()
        self.conv.away = 502
        c.advance()
        self.held(c, 1)

    def test_a_channel_comes_back_after_a_restart_but_not_after_a_stop_at_the_tv(self):
        c, _ = self.live_cast()
        time.sleep(0.2)
        c.tick()
        self.conv.away = 502
        self.error()
        c.tick()
        self.held(c)
        self.conv.away = 0
        c.tried -= server.HOLD_EVERY
        c.tick()
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 2)
        time.sleep(0.2)
        c.tick()
        self.conv.away = 502
        with mock.patch.object(server.SESSIONS[self.dev["id"]], "status", lambda: {"state": "idle"}):
            c.tick()
        self.assertEqual(server.CASTS, {})
        self.assertEqual(server.LAST_END[self.dev["id"]]["reason"], "user_stopped")

    def test_the_first_play_still_says_no_at_once(self):
        self.conv.away = 429
        c, st = self.cast("one", "two")
        self.assertEqual((st["state"], st.get("busy"), c.asleep), ("error", None, 0.0))
        self.assertIn("too many streams", st["error"])

    def test_the_next_episode_gets_its_own_single_backstop(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        c.tick()
        self.error()
        c.tick()  # one recovers once
        time.sleep(0.2)
        self.error()
        c.tick()  # one errors again: no loop, advances to two
        time.sleep(0.2)
        self.assertEqual((c.i, c.retried), (1, False))
        c.tick()  # sees two playing
        self.error()
        c.tick()
        starts = self.conv.asked("/remux/hls/start")
        self.assertEqual([q["src"].split("/")[-1].split("?")[0] for q in starts], ["one", "one", "two", "two"])
        self.assertEqual((c.i, c.status()["title"], c.retried), (1, "Two", True))

    def test_an_abandoned_pause_ends_cleanly_as_asleep(self):
        c, _ = self.cast("one")
        time.sleep(0.2)
        c.tick()
        sid = self.conv.asked("/remux/hls/start")[0]["sid"]
        self.pause(c)
        c.paused_at = time.time() - server.PAUSED_FOR - 1
        c.tick()
        self.assertEqual(server.CASTS, {})
        self.assertEqual(server.LAST_END[self.dev["id"]]["reason"], "asleep")
        self.assertIn({"sid": sid}, self.conv.asked("/remux/stop"))
        time.sleep(0.1)
        self.assertIsNone(self.tv.playing)

    def test_a_tv_that_leaves_while_paused_keeps_the_original_pause_start(self):
        c, _ = self.cast("one")
        time.sleep(0.2)
        c.tick()
        self.pause(c)
        c.paused_at = time.time() - server.ASLEEP_FOR + 30  # 30 s short of the whole pause+asleep budget
        t0 = c.paused_at
        self.tv.report({"type": "playbackState", "name": "stopped", "item": {"uuid": self.tv.item}})
        time.sleep(0.2)
        c.tick()
        self.assertIs(server.CASTS.get(self.dev["id"]), c)
        self.assertTrue(c.asleep)
        self.assertEqual(c.asleep, t0)

    def test_tick_does_not_restart_over_a_newer_load(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.2)
        self.tv.position = 50.0
        time.sleep(0.2)
        c.tick()  # it has seen it playing at 0:50
        s = server.SESSIONS[self.dev["id"]]
        real_status = s.status
        stale = {"state": "error", "error": "the TV couldn't play it -12938", "why": "error"}
        first, pressed = [True], threading.Event()

        def status():
            if first[0]:
                first[0] = False
                threading.Thread(target=lambda: (c.control("next"), pressed.set()), daemon=True).start()
                pressed.wait(0.1)  # without the cast lock, Next would finish during this stale status read
                return stale
            return real_status()

        s.status = status
        c.tick()
        self.assertTrue(pressed.wait(5))
        starts = self.conv.asked("/remux/hls/start")
        self.assertEqual([q["src"].split("/")[-1].split("?")[0] for q in starts], ["one", "one", "two"])
        self.assertEqual(starts[-1]["t"], "0.000")  # Next's fresh load, not restarted at the old 0:50
        self.assertEqual((c.i, c.retried), (1, False))
        self.assertIs(server.CASTS.get(self.dev["id"]), c)

    def test_tick_does_not_apply_a_stale_pause_over_a_newer_load(self):
        c, _ = self.cast("novod", t=10.0)  # reload: a seek starts a new load
        time.sleep(0.2)
        c.control("pause")
        time.sleep(0.2)
        c.tick()  # paused, paused_at set
        self.assertTrue(c.reload)
        s = server.SESSIONS[self.dev["id"]]
        real_status = s.status
        first, sought = [True], threading.Event()

        def status():
            if first[0]:
                first[0] = False
                stale = real_status()
                threading.Thread(target=lambda: (c.control("seek", 25.0), sought.set()), daemon=True).start()
                sought.wait(0.1)  # without the cast lock the seek would start a new load during this stale read
                return stale
            return real_status()

        s.status = status
        c.tick()
        self.assertTrue(sought.wait(5))
        self.assertEqual(c.paused_at, 0.0)  # the stale paused status didn't land on the new load
        self.assertEqual((c.i, c.retried), (0, False))
        self.assertEqual(self.conv.asked("/remux/hls/start")[-1]["t"], "25.000")
        self.assertIs(server.CASTS.get(self.dev["id"]), c)

    def block(self, path, reply=None):
        """server.ask waits at path until the second event is set (the first says it got there), then
        answers reply, or what the converter says."""
        real, there, go = server.ask, threading.Event(), threading.Event()

        def ask(url, timeout=20, header=True):
            if path in url:
                there.set()
                go.wait(10)
                if reply is not None:
                    return reply
            return real(url, timeout, header)
        server.ask = ask
        self.addCleanup(setattr, server, "ask", real)
        self.addCleanup(go.set)
        return there, go

    def run_aside(self, f, *args):
        t = threading.Thread(target=f, args=args, daemon=True)
        t.start()
        return t

    def paused_with_keep_blocked(self, *names):
        """A paused cast whose tick (in the thread returned) is waiting on /remux/keep."""
        c, _ = self.cast(*names)
        time.sleep(0.2)
        c.tick()
        c.control("pause")
        time.sleep(0.2)
        there, go = self.block("/remux/keep", {"ok": False, "held": False})
        ticking = self.run_aside(c.tick)
        self.assertTrue(there.wait(5))
        return c, ticking, go

    def test_play_does_not_wait_for_a_slow_keep(self):
        c, ticking, go = self.paused_with_keep_blocked("one")
        play = self.run_aside(c.control, "play")
        play.join(2)
        self.assertFalse(play.is_alive())  # Play is through
        self.assertTrue(ticking.is_alive())  # and the keep is still waiting
        go.set()
        ticking.join(5)
        self.assertFalse(ticking.is_alive())

    def test_a_late_keep_answer_does_not_count_for_the_next_one(self):
        c, ticking, go = self.paused_with_keep_blocked("one", "two")
        nxt = self.run_aside(c.control, "next")
        nxt.join(5)
        self.assertFalse(nxt.is_alive())
        self.assertTrue(ticking.is_alive())
        go.set()
        ticking.join(5)
        self.assertFalse(ticking.is_alive())
        self.assertEqual(c.i, 1)
        self.assertFalse(c.keep_stopped)  # held: False was about the first one's session

    def test_a_keep_answer_landing_while_the_next_one_starts_does_not_count(self):
        c, ticking, go = self.paused_with_keep_blocked("one", "two")
        real, first, old = c.free, [True], c.sid

        def free():  # start() has reset keep_stopped, and the first one's sid is still there
            if first[0]:
                first[0] = False
                self.assertEqual(c.sid, old)
                go.set()
                ticking.join(3)
                self.assertFalse(ticking.is_alive())  # the answer is dealt with, without waiting for the start
            real()
        c.free = free
        c.control("next")
        self.assertFalse(first[0])
        self.assertEqual(c.i, 1)
        self.assertNotEqual(c.sid, old)
        self.assertFalse(c.keep_stopped)

    def test_the_watcher_does_not_wait_for_a_cast_being_started(self):
        there, go = self.block("/remux/hls/start")
        items = server.cast_items({"items": [{"src": "https://tv.example/idx/play/movie/one?p=pass", "title": "One"}]})
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        starting = self.run_aside(c.start, 0)
        self.assertTrue(there.wait(5))
        ticking = self.run_aside(c.tick)
        ticking.join(2)
        self.assertFalse(ticking.is_alive())
        self.assertTrue(starting.is_alive())
        self.assertEqual(self.conv.asked("/remux/hls/start"), [])  # the tick started nothing
        go.set()
        starting.join(5)
        self.assertFalse(starting.is_alive())
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)


class TestFinding(unittest.TestCase):
    def answer(self):
        """An mDNS answer as a Chromecast sends it, names compressed."""
        def name(*labels):
            return b"".join(bytes([len(x)]) + x.encode() for x in labels) + b"\x00"

        def rr(nm, t, data):
            return nm + struct.pack(">HHIH", t, 1, 120, len(data)) + data
        svc = name("_googlecast", "_tcp", "local")
        head = struct.pack(">6H", 0, 0x8400, 0, 1, 0, 3)
        ptr_at = 12 + len(svc) + 10
        inst = bytes([10]) + b"Chromecast" + struct.pack(">H", 0xC000 | 12)
        ptr = rr(svc, 12, inst)
        inst_ref = struct.pack(">H", 0xC000 | ptr_at)
        txt = b"".join(bytes([len(x)]) + x for x in (b"id=abc123", b"fn=Living Room TV", b"md=Chromecast"))
        srv = rr(inst_ref, 33, struct.pack(">HHH", 0, 0, 8009) + name("tv", "local"))
        return head + ptr + srv + rr(inst_ref, 16, txt) + rr(name("tv", "local"), 1, socket.inet_aton("192.168.1.50"))

    def test_parse(self):
        recs = server.parse_dns(self.answer())
        kinds = {t: v for _, t, v in recs}
        self.assertEqual(kinds[12], "Chromecast._googlecast._tcp.local")
        self.assertEqual(kinds[33], (8009, "tv.local"))
        self.assertEqual(kinds[16]["fn"], "Living Room TV")
        self.assertEqual(kinds[1], "192.168.1.50")
        self.assertEqual(server.parse_dns(b"\x00" * 5), [])

    def test_speakers_are_left_out(self):
        self.assertIsNone(server.airplay_device("1.2.3.4", 7000, "HomePod", "", "", 1 << 9))
        self.assertIsNotNone(server.airplay_device("1.2.3.4", 7000, "TV", "", "", airplay.FEATURE_HLS))

    def test_ids_match_however_found(self):
        a = server.cast_device("1.2.3.4", 8009, "TV", "", "9f39931b-0d90-a72f-9aca-4288dc23f435")
        b = server.cast_device("1.2.3.4", 8009, "TV", "", "9f39931b0d90a72f9aca4288dc23f435")
        self.assertEqual(a["id"], b["id"])


class TestUrls(unittest.TestCase):
    def test_own_urls_go_by_the_home_network(self):
        dev = {"host": "127.0.0.1"}
        server.CAST_BASE = "http://192.168.1.10:8080"
        try:
            self.assertEqual(server.for_tv("https://tv.example.com/remux/stream?src=a&sid=b", dev),
                             "http://192.168.1.10:8080/remux/stream?src=a&sid=b")
            self.assertEqual(server.for_tv("https://cdn.example.com/x.mp4", dev), "https://cdn.example.com/x.mp4")
            # The sidecar's src= is ours too: the TV comes in on the home address and has no key.
            self.assertEqual(server.for_tv("https://tv.example.com/remux/stream?src=https%3A%2F%2Ftv.example.com%2Fidx%2Fplay%2Fmovie%2F1%3Fp%3Dx&t=5", dev),
                             "http://192.168.1.10:8080/remux/stream?src=http%3A%2F%2F192.168.1.10%3A8080%2Fidx%2Fplay%2Fmovie%2F1%3Fp%3Dx&t=5")
            self.assertIn("src=https%3A%2F%2Fcdn.example.com", server.for_tv("https://tv.example.com/remux/stream?src=https://cdn.example.com/a.mkv", dev))
        finally:
            server.CAST_BASE = ""

    def test_base_from_the_site_port(self):
        server.SITE_ADDRESS = ":8081"
        self.assertEqual(server.base_for({"host": "127.0.0.1"}), "http://127.0.0.1:8081")
        server.SITE_ADDRESS = "tv.example.com"
        self.assertEqual(server.base_for({"host": "127.0.0.1"}), "")
        server.SITE_ADDRESS = ":8080"

    def in_docker(self, own="172.17.0.2"):
        for p in (mock.patch.object(server, "own_address", return_value=own), mock.patch.object(server.os.path, "exists", return_value=True),
                  mock.patch.object(server, "SITE_ADDRESS", ":8080"), mock.patch.object(server, "HOMES", []),
                  mock.patch.object(server, "DATA_DIR", tempfile.mkdtemp())):
            p.start()
            self.addCleanup(p.stop)

    def test_in_docker_the_tv_gets_the_address_a_page_used(self):
        self.in_docker()
        tv = {"host": "192.168.1.60"}
        with self.assertRaisesRegex(ValueError, "not localhost"):
            server.base_for(tv)
        for host in ("localhost:8080", "127.0.0.1:8080", "tv.example.com", "8.8.8.8:8080", "169.254.1.1", "192.168.1.999:8080", "", None):
            server.learn_home({"Host": host})
        server.learn_home({"Host": "192.168.1.50:8443", "Sec-Fetch-Site": "same-origin"})  # https: not how a TV is told
        self.assertEqual(server.HOMES, [])
        server.learn_home({"Host": "192.168.1.50:8080"})
        server.learn_home({"Host": "tv.example.com"})  # the next cast, asked for from outside
        self.assertEqual(server.base_for(tv), "http://192.168.1.50:8080")
        server.learn_home({"Host": "10.8.0.1:8080"})  # over a VPN: the TV's own network still wins
        self.assertEqual(server.base_for(tv), "http://192.168.1.50:8080")
        self.assertEqual(server.base_for({"host": "192.168.7.9"}), "http://10.8.0.1:8080")
        server.HOMES[:] = []
        server.load_homes()  # a restart
        self.assertEqual(server.HOMES, ["10.8.0.1:8080", "192.168.1.50:8080"])

    def test_on_the_homes_own_network_nothing_changes(self):
        self.in_docker(own="192.168.1.5")  # host networking on Linux
        server.HOMES[:] = ["192.168.1.99:9000"]
        self.assertEqual(server.base_for({"host": "192.168.1.60"}), "http://192.168.1.5:8080")
        server.HOMES[:] = []
        self.assertEqual(server.base_for({"host": "192.168.2.60"}), "http://192.168.1.5:8080")  # a TV on another network


class TestImage(unittest.TestCase):
    def test_every_file_the_server_needs_is_in_the_image(self):
        """helper.py was added without its name in the Dockerfile: the tests passed and a rebuilt
        container wouldn't have started."""
        here = os.path.join(os.path.dirname(__file__), "..")
        copied = open(os.path.join(here, "Dockerfile")).read().split("COPY ", 1)[1].split("/app/")[0].split()
        self.assertEqual(sorted(copied), sorted(f for f in os.listdir(here) if f.endswith(".py")))


class TestCastMessages(unittest.TestCase):
    def test_round_trip(self):
        m = chromecast.encode("sender-1", "receiver-0", chromecast.NS_RECV, {"type": "LAUNCH", "appId": "CC1AD845"})
        self.assertEqual(struct.unpack(">I", m[:4])[0], len(m) - 4)
        d = chromecast.decode(m[4:])
        self.assertEqual((d[2], d[3], d[4]), ("sender-1", "receiver-0", chromecast.NS_RECV))
        self.assertIn("CC1AD845", d[6])

    def test_stale_error_clears_on_next_play(self):
        import roku
        for s in (airplay.Session("127.0.0.1", 7000, 0), chromecast.Session("127.0.0.1"), roku.Session("127.0.0.1")):
            s._set(state="error", error="Connection refused")
            self.assertEqual(s.state.get("error"), "Connection refused")
            s._set(state="loading", title="Next")
            self.assertNotIn("error", s.state)
            s._set(state="playing", time=1.0)
            self.assertNotIn("error", s.state)

    def test_chromecast_reconnects_when_control_socket_drops_while_playing(self):
        s = chromecast.Session("127.0.0.1", name="Living Room TV 2")
        s.RECONNECT_DELAYS = (0, 0, 0)
        s.gen = 1
        s._set(state="playing", time=120.0)
        sent = []

        class ClosedSock:
            def recv(self, n):
                return b""

        old_sock = ClosedSock()
        new_sock = object()
        s.sock = old_sock
        states_seen = []
        s.on_state = lambda st: states_seen.append(st.get("state"))

        def fake_connect():
            s.sock = new_sock

        def fake_ask(ns, dst, payload, timeout=15):
            return {"status": {"applications": [{"appId": chromecast.APP, "transportId": "t-9", "sessionId": "s-9"}]}}

        def fake_send(ns, dst, payload):
            sent.append((ns, dst, payload["type"]))

        s._connect, s._ask, s._send = fake_connect, fake_ask, fake_send
        s._read(old_sock)
        self.assertIs(s.sock, new_sock)
        self.assertEqual((s.transport, s.app_session), ("t-9", "s-9"))
        self.assertEqual(s.state["state"], "playing")
        self.assertNotIn("error", states_seen)
        self.assertIn((chromecast.NS_CONN, "t-9", "CONNECT"), sent)
        self.assertIn((chromecast.NS_MEDIA, "t-9", "GET_STATUS"), sent)

        # If reconnect fails every time, it reports error.
        s2 = chromecast.Session("127.0.0.1", name="Living Room TV 2")
        s2.RECONNECT_DELAYS = (0, 0)
        s2.gen = 1
        s2._set(state="playing", time=120.0)
        s2.sock = old_sock
        s2._connect = lambda: (_ for _ in ()).throw(OSError("refused"))
        s2._read(old_sock)
        self.assertEqual(s2.state["state"], "error")
        self.assertIn("lost the connection", s2.state["error"])

    def test_chromecast_fixed_volume_sets_flag_and_explains_fix(self):
        s = chromecast.Session("127.0.0.1", name="Living Room TV 2")
        s.sock = object()
        s._got(chromecast.NS_RECV, "receiver-0", {
            "type": "RECEIVER_STATUS",
            "status": {"volume": {"controlType": "fixed", "level": 1.0, "muted": False}},
        })
        st = s.status()
        self.assertTrue(st.get("volume_fixed"))
        self.assertNotIn("volume", st)
        with self.assertRaises(chromecast.CastError) as ctx:
            s.control("volume", 0.5)
        self.assertIn("Remotes & Accessories", str(ctx.exception))

        # Master volume behaves normally and clears volume_fixed.
        s._got(chromecast.NS_RECV, "receiver-0", {
            "type": "RECEIVER_STATUS",
            "status": {"volume": {"controlType": "master", "level": 0.4, "muted": False}},
        })
        st2 = s.status()
        self.assertAlmostEqual(st2["volume"], 0.4)
        self.assertNotIn("volume_fixed", st2)


class FakeHelper:
    """A helper in another house as far as the server sees one: it calls in with its TV, does
    what it's told (a Chromecast that plays anything), and says so in its next call."""

    def __init__(self, at, hid="board0001", name="Bob's"):
        self.at, self.hid, self.name = at, hid, name
        self.orders, self.state, self.on, self.on_tv = [], {"state": "idle"}, True, "abc123"
        self.lose = 0  # answers carrying an order to lose on the way, as a stalled connection does
        self.v = None  # its program's version, sent from the day boards had one
        self.setup = None  # its own set-up network is up: said while it is (from version 6)
        self.more = []  # more TVs it has
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        import urllib.request
        did = None
        while self.on:
            body = {"name": self.name, "wait": 0.2, "states": {self.on_tv: self.state},
                    "tvs": [{"uid": "abc123", "name": "Den TV", "kind": "chromecast", "model": "onn"},
                            {"uid": "def456", "name": "Den Roku", "kind": "airplay", "model": "Roku", "features": "0x7f8ad0,0x38bcf46"},
                            {"uid": "ghi789", "name": "Kitchen speaker", "kind": "airplay", "model": "AudioAccessory5,1", "features": "0x4A7FCA00,0xBC354BD0"}] + self.more}
            if did:
                body.update(did=did, answer=self.state)
            if self.v:
                body["v"] = self.v
            if self.setup is not None:
                body["setup"] = self.setup
            req = urllib.request.Request(f"{self.at}helper?id={self.hid}", data=json.dumps(body).encode())
            with urllib.request.urlopen(req, timeout=10) as r:
                order = json.load(r)
            if order.get("n") and self.lose:
                self.lose -= 1
                continue  # never got here: the next call says nothing of it (did as before)
            did = order.get("n")
            if did:
                self.orders.append(order)
                op, self.on_tv = order["op"], order.get("tv", self.on_tv)
                if op == "load":
                    self.state = {"state": "playing", "time": order["t"], "duration": 600}
                elif op == "play":
                    self.state = dict(self.state, state="playing")
                elif op in ("pause", "stop"):
                    self.state = dict(self.state, state="paused") if op == "pause" else {"state": "idle"}
                elif op == "seek":
                    self.state = dict(self.state, time=order["v"])
                elif op == "name":
                    self.name = order["v"]


class TestHelpers(unittest.TestCase):
    """TVs in another house, through a helper that calls in (helper.py)."""

    def setUp(self):
        from http.server import ThreadingHTTPServer
        import helper
        self.helper = helper
        helper.HELPERS.clear()
        self.updates, helper.UPDATES = helper.UPDATES, ""  # no asking slayarr.com from a test
        server.CASTS.clear()
        server.SESSIONS.clear()
        self.conv = FakeConverter()
        self.auth, server.AUTH = server.AUTH, "none"
        self.mdns, server.mdns = server.mdns, lambda *a, **k: []
        self.rokus, server.rokus = server.rokus, lambda: []  # the house's real ones answer SSDP
        self.swept, server.swept = server.swept, lambda *a: []  # and nothing heard would sweep the real network
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.at = f"http://127.0.0.1:{self.srv.server_address[1]}/cast/"
        self.board = FakeHelper(self.at)
        for _ in range(50):
            if self.tvs():
                break
            time.sleep(0.05)
        self.id = next(d["id"] for d in self.tvs() if d["kind"] == "chromecast")

    def tearDown(self):
        self.board.on = False
        self.board.t.join(2)
        server.AUTH, server.mdns, server.rokus, server.swept = self.auth, self.mdns, self.rokus, self.swept
        self.helper.UPDATES = self.updates
        for i in [i for i, d in server.DEVICES.items() if d.get("helper")]:
            server.DEVICES.pop(i)
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, path, body=None):
        import urllib.request
        req = urllib.request.Request(self.at + path, data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def tvs(self):
        return [d for d in self.get("devices")["devices"] if d["id"].startswith("h")]

    def test_its_chromecasts_are_in_the_list_under_its_name(self):
        # Its Chromecast and its AirPlay TV; not the speaker, which takes no video.
        self.assertEqual([(d["name"], d["kind"], d["model"], d["state"]) for d in self.tvs()],
                         [("Den Roku (Bob's)", "airplay", "Roku", "idle"), ("Den TV (Bob's)", "chromecast", "onn", "idle")])

    def test_an_airplay_tv_there_gets_the_converters_hls(self):
        tv = next(d["id"] for d in self.tvs() if d["kind"] == "airplay")
        st = self.get(f"play?device={tv}", {"t": 40, "items": [{"src": f"{self.conv.base}/idx/play/movie/1?p=x", "title": "A film"}]})
        self.assertEqual((st["cast"], st["state"], st["kind"]), (True, "playing", "airplay"))
        o = self.board.orders[-1]
        self.assertEqual((o["op"], o["tv"], o["t"], o["title"]), ("load", "def456", 40.0, "A film"))
        self.assertRegex(o["url"], f"^{self.conv.base}/remux/hls/tv\\w+/index.m3u8$")  # the whole movie: the TV seeks in it itself
        self.assertAlmostEqual(self.get(f"control?device={tv}&op=seek&v=300")["time"], 300.0, 1)
        self.assertEqual([o["op"] for o in self.board.orders], ["load", "seek"])
        self.assertEqual(self.get(f"control?device={tv}&op=stop")["state"], "idle")

    def test_one_url_and_the_remote(self):
        st = self.get(f"play?device={self.id}&url=https%3A//tv.example/remux/stream%3Fsrc%3Dx&t=30&title=A%20film")
        o = self.board.orders[-1]
        # The site's own address, not a home one: the TV is in another house.
        self.assertEqual((o["op"], o["tv"], o["url"], o["t"], o["title"]), ("load", "abc123", "https://tv.example/remux/stream?src=x", 30.0, "A film"))
        self.assertEqual(st["state"], "playing")
        self.assertGreaterEqual(st["time"], 30.0)
        self.assertEqual(self.get(f"control?device={self.id}&op=pause")["state"], "paused")
        self.assertEqual(self.get(f"control?device={self.id}&op=seek&v=120")["time"], 120.0)
        self.assertEqual(self.get(f"control?device={self.id}&op=play")["state"], "playing")  # go on, not load again
        self.assertEqual(self.get(f"control?device={self.id}&op=stop")["state"], "idle")
        self.assertEqual([o["op"] for o in self.board.orders], ["load", "pause", "seek", "play", "stop"])

    def test_a_cast_there_is_the_converters_stream_at_the_sites_address(self):
        st = self.get(f"play?device={self.id}", {"t": 40, "items": [{"src": f"{self.conv.base}/idx/play/movie/1?p=x", "title": "A film"}]})
        self.assertEqual((st["cast"], st["state"], st["duration"]), (True, "playing", 900.0))
        self.assertGreaterEqual(st["time"], 40.0)
        url = self.board.orders[-1]["url"]
        self.assertTrue(url.startswith(f"{self.conv.base}/remux/stream?"), url)
        self.assertIn("t=40.000", url)
        # A picture for its remote: the converter keeps what one needs of the stream (frames=1), and
        # is asked on the TV's clock, which began at 0 where the stream did.
        self.assertIn("frames=1", url)
        c = server.CASTS[self.id]
        self.assertEqual(c.frame(45.0)[:2], b"\xff\xd8")
        path, q = next(x for x in reversed(self.conv.calls) if x[0].endswith("/frame.jpg"))
        self.assertEqual((path, q["t"]), (f"/remux/hls/{c.sid}/frame.jpg", "5.0"))
        self.get(f"control?device={self.id}&op=seek&v=300")  # a Chromecast's stream is made again from there
        self.assertIn("t=300.000", self.board.orders[-1]["url"])
        self.assertEqual(self.get(f"control?device={self.id}&op=stop")["state"], "idle")

    def test_looking_again_has_the_helper_look_too(self):
        self.get("devices?fresh=1")
        for _ in range(40):
            if self.board.orders:
                break
            time.sleep(0.05)
        self.assertEqual([o["op"] for o in self.board.orders], ["scan"])
        time.sleep(0.5)
        self.assertEqual(self.helper.HELPERS["board0001"].answers, {})  # nobody waits on that one

    def test_a_helper_that_stops_calling(self):
        self.get(f"play?device={self.id}&url=https%3A//tv.example/a.mp4")
        self.board.on = False
        self.board.t.join(2)
        self.helper.HELPERS["board0001"].heard -= self.helper.GONE_AFTER + 1
        st = server.SESSIONS[self.id].status()  # what a cast's watcher sees: the cast ends
        self.assertEqual((st["state"], st["error"]), ("error", "lost touch with Bob's"))
        self.assertEqual(self.tvs(), [])         # and its TVs leave the list
        self.assertNotIn(self.id, server.SESSIONS)

    def test_the_owner_sees_the_railguns_and_tells_one(self):
        import urllib.error
        def said(path):
            try:
                self.get(path)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)["error"]
        row = self.get("railguns")["railguns"][0]
        self.assertEqual((row["id"], row["name"], row["v"], row["online"], row["ops"], [t["name"] for t in row["tvs"]]),
                         ("board0001", "Bob's", 0, True, [], ["Den TV", "Den Roku", "Kitchen speaker"]))
        self.assertLess(row["heard"], 5)
        # A board from before it took orders about itself would read one as an order about a TV.
        self.assertEqual(said("railguns?id=board0001&op=update")[0], 400)
        self.assertIn("too old", said("railguns?id=board0001&op=name&v=Billy")[1])
        self.assertEqual(self.board.orders, [])
        self.board.v = 4
        time.sleep(0.5)
        self.assertEqual((self.get("railguns")["railguns"][0]["v"], self.get("railguns")["railguns"][0]["ops"]), (4, ["update", "setup", "name"]))
        self.assertIn("too old", said("railguns?id=board0001&op=restart")[1])  # restart came later than the rest
        self.assertNotIn("setup", self.get("railguns")["railguns"][0])       # its set-up network: not open
        # A newer program that's out is named beside its own; one it already has isn't, nor one that can't be read.
        self.assertNotIn("newest", self.get("railguns")["railguns"][0])
        newest = self.helper.newest
        try:
            for out, shown in ((5, 5), (4, None), (0, None)):
                self.helper.newest = lambda out=out: out
                self.assertEqual(self.get("railguns")["railguns"][0].get("newest"), shown)
        finally:
            self.helper.newest = newest
        self.get("railguns?id=board0001&op=name&v=%20Billy%20%20the%20kid%20")
        time.sleep(0.6)
        self.assertEqual({k: v for k, v in self.board.orders[-1].items() if k != "n"}, {"op": "name", "v": "Billy the kid"})
        self.assertEqual(self.get("railguns")["railguns"][0]["name"], "Billy the kid")
        self.assertIn("Den TV (Billy the kid)", [d["name"] for d in self.tvs()])  # and its TVs are called after it
        for op in ("update", "setup"):
            self.get(f"railguns?id=board0001&op={op}")
            time.sleep(0.5)
            self.assertEqual({k: v for k, v in self.board.orders[-1].items() if k != "n"}, {"op": op})
        # From version 6: restart, and the board saying its set-up network is up.
        self.board.v, self.board.setup = 6, True
        time.sleep(0.5)
        row = self.get("railguns")["railguns"][0]
        self.assertEqual((row["ops"], row["setup"]), (["update", "setup", "name", "restart"], True))
        self.get("railguns?id=board0001&op=restart")
        time.sleep(0.5)
        self.assertEqual(self.board.orders.pop()["op"], "restart")
        self.board.setup = None
        for bad in ("railguns?id=board0001&op=explode", "railguns?id=nosuch&op=update", "railguns?id=board0001&op=name&v=%20"):
            self.assertEqual(said(bad)[0], 400, bad)
        self.assertEqual(len(self.board.orders), 3)
        # Only the owner: someone else's key sees no list and tells no board anything.
        whose, server.AUTH, indexer, server.INDEXER_URL = server.whose, "key", server.INDEXER_URL, "http://indexer"
        try:
            server.whose = lambda key, asker: (True, "user", "bob")
            self.assertEqual(said("railguns"), (403, "the owner's only"))
            self.assertEqual(said("railguns?id=board0001&op=update")[0], 403)
            server.whose = lambda key, asker: (True, "admin", "")
            self.assertEqual(len(self.get("railguns")["railguns"]), 1)
            time.sleep(0.5)
            self.assertEqual(self.get("railguns")["railguns"][0]["user"], "")  # whose key the board calls with: the admin's here
            server.whose = lambda key, asker: (True, "user", "shared key")  # one key for everyone isn't the owner's
            self.assertEqual(said("railguns")[0], 403)
        finally:
            server.whose, server.AUTH, server.INDEXER_URL = whose, "none", indexer
        self.assertEqual(len(self.board.orders), 3)
        # Gone quiet: no orders for it, and Forget takes it off the list (cutting it off is its key's business).
        self.board.on = False
        self.board.t.join(2)
        self.helper.HELPERS["board0001"].heard -= self.helper.GONE_AFTER + 1
        self.assertEqual((self.get("railguns")["railguns"][0]["online"], said("railguns?id=board0001&op=update")[0]), (False, 400))
        self.assertEqual(self.get("railguns?id=board0001&op=forget")["railguns"], [])

    def test_an_answer_lost_on_the_way(self):
        # Seen with a real board: the answer carrying "play" stalled on its way and never came, so
        # the play was lost and the page said the board didn't answer. Now the next call gets it again.
        self.get(f"play?device={self.id}&url=https%3A//tv.example/a.mp4")
        self.assertEqual(self.get(f"control?device={self.id}&op=pause")["state"], "paused")
        self.board.lose = 1
        self.assertEqual(self.get(f"control?device={self.id}&op=play")["state"], "playing")
        self.assertEqual([o["op"] for o in self.board.orders], ["load", "pause", "play"])  # once, not twice
        time.sleep(0.5)
        self.assertEqual(self.board.orders[-1]["op"], "play")

    def test_an_old_call_gives_way_to_a_newer_one(self):
        # A board that gave up on a stalled call and called again: the old one, still held here,
        # mustn't take the order into an answer nobody reads.
        self.board.on = False
        self.board.t.join(2)
        h = self.helper.HELPERS["board0001"]
        old = h.told({"name": "Bob's"})
        got = []
        t = threading.Thread(target=lambda: got.append(h.next(5, old)))
        t.start()
        time.sleep(0.1)
        new = h.told({"name": "Bob's"})
        t.join(1)
        self.assertEqual(got, [{}])
        self.helper.look()
        self.assertEqual(h.next(5, new)["op"], "scan")

    def test_an_order_too_late_is_not_done_late(self):
        self.board.on = False
        self.board.t.join(2)
        h = self.helper.HELPERS["board0001"]
        threading.Timer(0.1, lambda: h.next(1, h.told({"name": "Bob's"}))).start()  # handed over, never done
        with self.assertRaises(chromecast.CastError):
            h.ask({"op": "play", "tv": "abc123"}, 0.4)
        h.told({"name": "Bob's"})  # the board's next call, without it
        self.assertEqual((h.todo, h.out), ([], None))

    def test_one_that_never_answers(self):
        self.board.on = False
        self.board.t.join(2)
        answer, self.helper.ANSWER_WITHIN = self.helper.ANSWER_WITHIN, 0.3
        try:
            h = self.helper.HELPERS["board0001"]
            with self.assertRaises(chromecast.CastError):
                h.ask({"op": "load", "tv": "abc123"}, 0.3)
            self.assertEqual(h.todo, [])  # not left for a call that comes an hour later
        finally:
            self.helper.ANSWER_WITHIN = answer

    def test_a_roku_there_is_handed_the_playlist_that_says_where_to_begin(self):
        self.board.more = [{"uid": "jkl012", "name": "Den", "kind": "roku", "model": "onn\u2022Roku TV"}]
        for _ in range(50):
            tv = next((d for d in self.tvs() if d["kind"] == "roku"), None)
            if tv:
                break
            time.sleep(0.05)
        self.assertEqual((tv["name"], tv["model"]), ("Den (Bob's)", "onn\u2022Roku TV"))
        st = self.get(f"play?device={tv['id']}", {"items": [{"src": self.conv.base + "/idx/play/movie/one?p=pass", "title": "One"}], "t": 30})
        self.assertNotEqual(st["state"], "error", st)
        load = self.board.orders[-1]
        sid = self.conv.asked("/remux/hls/start")[-1]["sid"]
        self.assertEqual((load["op"], load["tv"], load["t"]), ("load", "jkl012", 30.0))
        self.assertEqual(load["url"], f"{self.conv.base}/remux/hls/{sid}/index.m3u8?start=30.000")


class FakeRoku:
    """A Roku with Media Assistant, as far as ECP goes, acting as an onn Roku TV did (2026-12-01):
    the player starts a moment after /launch at the playlist's start= (saying what was on before
    until then, the last one's error too, then buffering), its Play key pauses and goes
    on, at the end it says "play" stuck short of the length, and Home leaves for the home screen
    (whose own preview reports "play" too). hevc in a URL it can't play: an error, as that TV said."""

    def __init__(self, limited=False, assistant=True, hevc=False, length=600.0):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlsplit
        me = self
        self.limited, self.assistant, self.hevc, self.length = limited, assistant, hevc, length
        self.calls, self.url, self.state, self.at, self.pos, self.error = [], "", "home", 0.0, 0.0, ""
        self.power = "PowerOn"
        self.active = "<app>Roku</app>"  # what /query/active-app says is on: the home screen
        self.volume, self.muted, self.speakers = 30, False, True  # speakers: a TV (a stick says no level)
        self.before, self.launched = "", 0.0  # what it said before a launch, still said for a moment

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, code, text=""):
                body = text.encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlsplit(self.path)
                if u.path == "/query/device-info":
                    return self.answer(200, "<device-info><serial-number>X0001</serial-number><user-device-name>Granny's Room</user-device-name>"
                                            f"<friendly-model-name>onn\u2022Roku TV</friendly-model-name><power-mode>{me.power}</power-mode></device-info>")
                if me.limited:
                    return self.answer(403, "ECP command not allowed in Limited mode.")
                if u.path == "/query/apps":
                    return self.answer(200, '<apps><app id="12">Netflix</app>' + ('<app id="782875">Media Assistant</app>' if me.assistant else "") + "</apps>")
                if u.path == "/query/active-app":
                    return self.answer(200, f"<active-app>{me.active}</active-app>")
                if u.path == "/query/media-player":
                    return self.answer(200, me.player())
                if u.path == "/query/audio-device":
                    return self.answer(200, f"<audio-device><global><muted>{str(me.muted).lower()}</muted><volume>{me.volume}</volume>"
                                            "</global></audio-device>" if me.speakers else "<audio-device><global></global></audio-device>")
                self.answer(404)

            def do_POST(self):
                u = urlsplit(self.path)
                me.calls.append(u.path)
                if me.limited:
                    return self.answer(403, "ECP command not allowed in Limited mode.")
                if u.path == f"/launch/{roku.APP}" and me.assistant:
                    q = {k: v[0] for k, v in parse_qs(u.query).items()}
                    me.before, me.launched = me.player(), time.time()
                    me.url, me.title = q["u"], q.get("videoName")
                    start = parse_qs(urlsplit(me.url).query).get("start", ["0"])[0]
                    me.state, me.at, me.pos, me.error = "starting", time.time(), float(start), ""
                    if not me.hevc and "hevc=1" in me.url:
                        me.error = "Unsupported video format: ISO/IEC 23008-2 Annex-B, H.265, HEVC"
                elif u.path == "/keypress/Play" and me.state in ("play", "pause"):
                    me.now()
                    me.state = "pause" if me.state == "play" else "play"
                elif u.path == "/keypress/Home":
                    me.state = "home"
                elif u.path == "/keypress/PowerOn":
                    me.power = "PowerOn"
                elif u.path in ("/keypress/VolumeUp", "/keypress/VolumeDown"):
                    me.volume = max(0, min(100, me.volume + (1 if u.path.endswith("Up") else -1)))
                elif u.path == "/keypress/VolumeMute":
                    me.muted = not me.muted
                elif not u.path.startswith("/keypress/"):
                    return self.answer(404)
                self.answer(200)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def now(self):
        if self.state == "starting" and time.time() - self.at > 1.0:
            self.state, self.at = "error" if self.error else "play", time.time()
        if self.state == "play":
            self.pos = min(self.length - 0.15, self.pos + time.time() - self.at)
        self.at = time.time()

    def player(self):
        if time.time() - self.launched < 0.8:
            return self.before
        self.now()
        if self.state == "home":
            return '<player state="play" error="false"><plugin id="native-ui" name="Native UI" /><position>2044 ms</position></player>'
        if self.state == "error":
            return (f'<player state="stop" error="true"><plugin id="782875" name="Media Assistant" />'
                    f"<status_message>{self.error}</status_message></player>")
        state = "buffer" if self.state == "starting" else self.state
        return (f'<player state="{state}" error="false"><plugin id="782875" name="Media Assistant" />'
                f"<position>{int(self.pos * 1000)} ms</position><duration>{int(self.length * 1000)} ms</duration>"
                '<is_live blocked="false">false</is_live></player>')

    def ended(self):
        self.pos = self.length - 0.15


class TestRoku(unittest.TestCase):
    """A Roku: Roku's control port (ECP) and the Media Assistant channel (roku.py), in a cast."""

    def setUp(self):
        self.port, self.poll = roku.PORT, roku.Session.POLL
        roku.Session.POLL = 0.05
        self.conv, self.tv = FakeConverter(), FakeRoku()
        roku.PORT = self.tv.port
        self.dev = server.roku_device(roku.device("127.0.0.1"))
        self.base_for, server.base_for = server.base_for, lambda dev: self.conv.base
        server.CASTS.clear()
        server.SESSIONS.clear()
        server.NO_HEVC.clear()

    def tearDown(self):
        roku.PORT, roku.Session.POLL = self.port, self.poll
        server.base_for = self.base_for
        for s in server.SESSIONS.values():
            s.close()

    def cast(self, *names, t=0.0):
        items = server.cast_items({"items": [{"src": f"https://tv.example/idx/play/movie/{n}?p=pass", "title": n.title()} for n in names]})
        c = server.CASTS[self.dev["id"]] = server.Cast(self.dev, items)
        return c, c.start(0, t)

    def test_only_a_roku_that_takes_commands_and_has_media_assistant_is_listed(self):
        self.assertEqual((self.dev["kind"], self.dev["name"], self.dev["model"], self.dev["host"]), ("roku", "Granny's Room", "onn\u2022Roku TV", "127.0.0.1"))
        self.assertTrue(self.dev["id"].startswith("r"))
        self.tv.limited = True  # Roku OS 16's own setting: questions answered, commands (and the app list) refused
        self.assertIsNone(roku.device("127.0.0.1"))
        self.tv.limited, self.tv.assistant = False, False
        self.assertIsNone(roku.device("127.0.0.1"))
        self.assertIsNone(roku.device("127.0.0.2"))  # nothing there

    def test_a_ready_roku_is_listed_both_ways_roku_and_airplay(self):
        """Which way to cast is the person's pick: a Roku keeps its AirPlay line too."""
        air = {"id": "aX", "kind": "airplay", "name": "Granny's Room", "model": "", "host": "127.0.0.1", "port": 7000, "features": 0}
        other = dict(air, id="aY", host="127.0.0.9", name="Den")
        saved = (server.mdns, server.rokus, server.listed)
        server.mdns, server.rokus, server.listed = (lambda *a, **k: [air, other]), (lambda: [self.dev]), (lambda: [])
        try:
            server.DEVICES.clear()
            found = server.look()
            self.assertEqual(sorted(d["id"] for d in found), sorted([self.dev["id"], "aX", "aY"]))
            self.assertEqual(sorted(server.DEVICES), sorted([self.dev["id"], "aX", "aY"]))
        finally:
            server.mdns, server.rokus, server.listed = saved
            server.DEVICES.clear()

    def test_it_is_handed_the_converters_whole_playlist_from_where_it_starts(self):
        c, st = self.cast("one", "two", t=42.0)
        self.assertEqual(st["state"], "playing", st)
        start = self.conv.asked("/remux/hls/start")[0]
        self.assertEqual((start["t"], start["hevc"], start["ts"]), ("42.000", "1", "1"))  # MPEG-TS: fMP4's sound is silent on a Roku
        self.assertEqual(self.tv.url, f"{self.conv.base}/remux/hls/{start['sid']}/index.m3u8?start=42.000")
        self.assertEqual(self.tv.title, "One")
        time.sleep(0.2)
        st = c.status()
        self.assertEqual((st["state"], st["kind"], st["duration"]), ("playing", "roku", 600.0))
        self.assertGreaterEqual(st["time"], 42.0)

    def test_pause_play_and_a_seek_that_hands_the_playlist_again(self):
        c, _ = self.cast("one")
        sid = self.conv.asked("/remux/hls/start")[0]["sid"]
        c.control("pause")
        time.sleep(0.15)
        self.assertEqual(c.status()["state"], "paused")
        c.control("pause")  # already paused: the Play key isn't pressed, or it would go on
        self.assertEqual(self.tv.calls.count("/keypress/Play"), 1)
        c.control("play")
        time.sleep(0.15)
        self.assertEqual(c.status()["state"], "playing")
        c.control("seek", 300)
        self.assertEqual(self.tv.url, f"{self.conv.base}/remux/hls/{sid}/index.m3u8?start=300.000")  # the same session
        self.assertEqual(len(self.conv.asked("/remux/hls/start")), 1)
        self.assertAlmostEqual(c.status()["time"], 300, delta=1)

    def test_the_end_starts_the_next_though_it_still_says_play(self):
        c, _ = self.cast("one", "two")
        time.sleep(0.15)
        self.tv.ended()
        for _ in range(60):
            c.tick()
            if c.i == 1:
                break
            time.sleep(0.1)
        self.assertEqual(c.i, 1)
        self.assertEqual(self.tv.title, "Two")

    def test_home_on_its_remote_ends_the_cast_and_paused_it_waits(self):
        c, _ = self.cast("one")
        time.sleep(0.15)
        c.tick()
        self.tv.state = "home"  # its preview says "play": that isn't ours
        time.sleep(0.15)
        c.tick()
        self.assertEqual(server.CASTS, {})
        c, _ = self.cast("one")
        c.control("pause")
        time.sleep(0.15)
        c.tick()
        self.tv.state = "home"
        time.sleep(0.15)
        c.tick()
        self.assertIs(server.CASTS.get(self.dev["id"]), c)  # left while paused: Play starts it again
        self.assertTrue(c.asleep)

    def test_a_roku_that_cant_play_hevc_gets_h264_from_then_on(self):
        self.conv_hevc()
        c, st = self.cast("one")
        self.assertEqual(st["state"], "playing", st)
        asked = self.conv.asked("/remux/hls/start")
        self.assertEqual([q["hevc"] for q in asked], ["1", "0"])
        self.assertIn(asked[0]["sid"], [q["sid"] for q in self.conv.asked("/remux/stop")])  # the first one let go
        self.cast("two")
        self.assertEqual(self.conv.asked("/remux/hls/start")[-1]["hevc"], "0")

    def conv_hevc(self):
        """The converter's playlist names say whether they're HEVC, so the fake TV can refuse them."""
        real = server.ask

        def ask(url, timeout=20):
            r = real(url, timeout)
            if "/hls/start" in url and "hevc=1" in url:
                r = dict(r, playlist=r["playlist"].replace("/index", "/hevc=1/index"))
            return r
        server.ask = ask
        self.addCleanup(setattr, server, "ask", real)

    def test_a_roku_asleep_is_turned_on_first_and_stop_goes_home(self):
        self.tv.power = "Ready"
        c, st = self.cast("one")
        self.assertEqual(st["state"], "playing")
        self.assertEqual(self.tv.calls[:2], ["/keypress/PowerOn", f"/launch/{roku.APP}"])
        c.control("stop")
        self.assertEqual(self.tv.calls[-1], "/keypress/Home")
        self.assertEqual(server.CASTS, {})

    def test_its_volume_is_read_and_set_with_its_own_keys(self):
        c, st = self.cast("one")
        time.sleep(0.15)
        st = c.status()
        self.assertEqual((st["volume"], st["muted"]), (0.3, False))  # the remote shows its slider
        c.control("volume", 0.42)
        self.assertEqual(self.tv.volume, 42)
        self.assertEqual(self.tv.calls.count("/keypress/VolumeUp"), 12)  # one step a press
        c.control("volume", 0.4)
        self.assertEqual((self.tv.volume, self.tv.calls.count("/keypress/VolumeDown")), (40, 2))
        c.control("mute", True)
        c.control("mute", True)  # already muted: the toggle isn't pressed again
        self.assertEqual((self.tv.muted, self.tv.calls.count("/keypress/VolumeMute")), (True, 1))
        self.assertEqual(c.status()["muted"], True)
        c.control("mute", False)
        self.assertFalse(self.tv.muted)

    def test_a_roku_that_says_no_level_has_no_volume(self):
        self.tv.speakers = False  # a stick or a box: its sound is the TV's
        c, st = self.cast("one")
        time.sleep(0.15)
        self.assertNotIn("volume", c.status())
        with self.assertRaises(roku.RokuError):
            c.control("volume", 0.5)

    def test_limited_says_what_to_change(self):
        self.tv.limited = True
        c, st = self.cast("one")
        self.assertEqual(st["state"], "error")
        self.assertIn("Permissive", st["error"])


class TestSweep(unittest.TestCase):
    """Finding TVs where nothing answers mDNS (Docker Desktop): a careful sweep (server.swept)."""

    def setUp(self):
        self.saved = {k: getattr(server, k) for k in ("router_here", "probe", "log")}
        self.probed = []
        self.tvs = {"192.168.1.248": "Living Room TV", "192.168.1.67": "Living Room TV 2"}
        server.router_here = lambda ip: ip == "192.168.1.1"  # this house's router; no other range is here

        def probe(ip):
            self.probed.append(ip)
            name = self.tvs.get(ip)
            return [server.cast_device(ip, 8009, name, "", name)] if name else []
        server.probe, server.log = probe, lambda *a: None
        server.SWEPT.update(at=0.0, asked=0.0, where={})

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(server, k, v)
        server.SWEPT.update(at=0.0, asked=0.0, where={})

    def later(self, s=None):
        """Ten minutes on (or s): every time the sweep keeps moves back together."""
        s = s or server.SWEEP_AFTER + 1
        server.SWEPT["at"] -= s
        for ip in server.SWEPT["where"]:
            server.SWEPT["where"][ip] -= s

    def names(self, found):
        return sorted(d["name"] for d in found)

    def test_where_mdns_is_heard_nothing_is_swept(self):
        self.assertEqual(server.swept([{"kind": "chromecast"}]), [])
        self.assertEqual(self.probed, [])

    def test_the_first_look_sweeps_only_the_range_whose_router_answers(self):
        self.assertEqual(server.home_ranges(), ["192.168.1.0/24"])
        self.assertEqual(self.names(server.swept([])), ["Living Room TV", "Living Room TV 2"])
        self.assertEqual(len(self.probed), 254)
        self.assertTrue(all(ip.startswith("192.168.1.") for ip in self.probed))

    def test_after_that_each_look_asks_only_where_the_tvs_were(self):
        server.swept([])
        self.probed.clear()
        self.assertEqual(self.names(server.swept([])), ["Living Room TV", "Living Room TV 2"])
        self.assertEqual(sorted(self.probed), ["192.168.1.248", "192.168.1.67"])

    def test_a_tv_that_moved_has_it_swept_again_once_ten_minutes_have_passed(self):
        server.swept([])
        self.tvs = {"192.168.1.30": "Living Room TV", "192.168.1.67": "Living Room TV 2"}  # the router was reset
        self.probed.clear()
        self.assertEqual(self.names(server.swept([])), ["Living Room TV 2"])  # (a laptop asleep looks the same)
        self.assertEqual(len(self.probed), 2)
        self.later()
        self.probed.clear()
        self.assertEqual(self.names(server.swept([])), ["Living Room TV", "Living Room TV 2"])
        self.assertEqual(len(self.probed), 2 + 254 + 1)  # the one still missing asked once more after the sweep
        self.assertEqual(set(server.SWEPT["where"]), {"192.168.1.30", "192.168.1.67", "192.168.1.248"})  # .248 asked a day more
        self.probed.clear()
        self.later()  # the old address quiet: no sweep for it again
        server.SWEPT["asked"] = 0.0
        server.swept([])
        self.assertEqual(len(self.probed), 3)

    def test_a_tv_a_sweep_missed_is_back_a_minute_after_it_answers(self):
        self.tvs["192.168.1.253"] = "Guest Room"
        server.swept([])
        del self.tvs["192.168.1.253"]  # it's switched off; ten minutes on someone asks, and the sweep misses it
        self.later()
        server.SWEPT["asked"] = time.time()
        self.assertEqual(self.names(server.swept([])), ["Living Room TV", "Living Room TV 2"])
        self.tvs["192.168.1.253"] = "Guest Room"  # on again: the next minute's look has it, no sweep
        self.probed.clear()
        self.assertEqual(self.names(server.swept([])), ["Guest Room", "Living Room TV", "Living Room TV 2"])
        self.assertEqual(len(self.probed), 3)

    def test_a_tv_left_off_sets_off_one_sweep_and_is_forgotten_after_a_day(self):
        self.tvs["192.168.1.253"] = "Guest Room"
        server.swept([])
        del self.tvs["192.168.1.253"]
        self.later()
        self.probed.clear()
        server.swept([])  # it answered after the last sweep and stopped: one sweep
        self.assertEqual(len(self.probed), 3 + 254 + 1)
        for _ in range(3):  # off all night: asked each minute, never another sweep
            self.later()
            self.probed.clear()
            server.swept([])
            self.assertEqual(len(self.probed), 3)
        self.later(server.KEEP_QUIET)
        server.swept([])
        self.assertNotIn("192.168.1.253", server.SWEPT["where"])

    def test_a_sweep_that_misses_a_tv_still_there_keeps_it(self):
        server.swept([])
        real, misses = server.probe, {"192.168.1.248"}

        def flaky(ip):  # it doesn't answer in the sweep (Docker Desktop's networking, busy), then does
            if ip in misses:
                misses.discard(ip)
                return []
            return real(ip)
        server.probe = flaky
        self.later()
        server.SWEPT["asked"] = time.time()
        self.assertEqual(self.names(server.swept([])), ["Living Room TV", "Living Room TV 2"])

    def test_a_request_never_waits_on_a_sweep(self):
        self.assertEqual(server.swept([], may_sweep=False), [])  # nothing known yet, and no sweep
        self.assertEqual(self.probed, [])
        with server.LOOK_LOCK:  # the background look is under way (sweeping, say): a request's look doesn't wait
            t = time.time()
            self.assertEqual(server.look(), [])
            self.assertLess(time.time() - t, 0.5)

    def test_someone_asking_sweeps_again_only_after_ten_quiet_minutes(self):
        server.swept([])
        server.SWEPT["asked"] = time.time()  # asked right after a sweep: no new one
        self.probed.clear()
        server.swept([])
        self.assertEqual(len(self.probed), 2)
        self.later()  # ten minutes on, and someone asks
        server.SWEPT["asked"] = time.time()
        self.probed.clear()
        server.swept([])
        self.assertEqual(len(self.probed), 254)  # the whole range, nothing asked twice
        server.SWEPT["asked"] = time.time()
        self.probed.clear()
        server.swept([])  # asked again at once: not another sweep
        self.assertEqual(len(self.probed), 2)

    def test_no_router_answering_sweeps_nothing(self):
        server.router_here = lambda ip: False
        self.assertEqual(server.swept([]), [])
        self.assertEqual(self.probed, [])

    def test_a_look_sweeps_and_lists_them_once(self):
        saved = (server.mdns, server.rokus, server.listed)
        server.mdns, server.rokus, server.listed = (lambda *a, **k: []), (lambda: []), (lambda: [])
        try:
            server.DEVICES.clear()
            server.look()  # a request's: no sweep
            self.assertEqual(server.DEVICES, {})
            server.look(may_sweep=True)  # the background one's
            self.assertEqual(sorted(d["name"] for d in server.DEVICES.values()), ["Living Room TV", "Living Room TV 2"])
        finally:
            server.mdns, server.rokus, server.listed = saved
            server.DEVICES.clear()


if __name__ == "__main__":
    unittest.main()
