"""DVR recordings cast to a TV: Chromecast gets the converter's HLS as a VOD (not a live channel),
and AirPlay/Chromecast leave duration to the TV while the recording is still growing."""

import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import airplay  # noqa: E402
import server  # noqa: E402
from test_cast import FakeAirPlayTV  # noqa: E402

REC_ID = "a" * 32
DVR_SRC = f"https://tv.example/idx/play/dvr/{REC_ID}?p=pass"


class FakeDvrConverter:
    """The converter as far as a DVR cast goes: /remux/hls/start answers a VOD playlist that is
    growing or finished, and no /remux/stream is expected."""

    def __init__(self, growing=True, duration=125.0):
        self.growing, self.duration, self.calls = growing, duration, []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                me.calls.append((u.path, q))
                if u.path == "/remux/hls/start":
                    out = {"playlist": f"hls/{q.get('sid')}/index.m3u8", "vod": True, "live": False,
                           "start": 0, "at": 0, "duration": me.duration, "segments": 1,
                           "growing": me.growing, "subtitles": []}
                elif u.path == "/remux/stop":
                    out = {}
                elif u.path == "/remux/session":
                    out = {"alive": True}
                else:
                    out = {"duration": me.duration}
                body = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def asked(self, path):
        return [q for p, q in self.calls if p == path]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class FakeChromecastSession:
    """Just what Cast._start and status ask of a Chromecast session."""

    def __init__(self):
        self.played, self.state = [], {"state": "playing"}

    def play(self, *a, **kw):
        self.played.append((a, kw))
        return {"state": "playing"}

    def status(self):
        return {"state": "playing", "time": 0, "duration": 0}

    def control(self, *a):
        pass


class TestDvrCast(unittest.TestCase):
    def setUp(self):
        airplay.POLL = 0.05
        self.conv = FakeDvrConverter()
        self.addCleanup(self.conv.close)
        self.base_for, server.base_for = server.base_for, lambda dev: self.conv.base
        self.addCleanup(setattr, server, "base_for", self.base_for)
        server.CASTS.clear()
        server.SESSIONS.clear()
        self.addCleanup(server.CASTS.clear)
        self.addCleanup(server.SESSIONS.clear)

    def airplay_cast(self, growing, duration, t=0.0, live=True):
        self.conv.growing, self.conv.duration = growing, duration
        tv = FakeAirPlayTV()
        dev = {"id": "tv1", "name": "Fake TV", "kind": "airplay", "host": "127.0.0.1", "port": tv.port,
               "features": tv.features, "model": ""}
        items = server.cast_items({"items": [{"src": DVR_SRC, "title": "Recording", "live": live}]})
        c = server.CASTS[dev["id"]] = server.Cast(dev, items)
        st = c.start(0, t)
        self.assertNotEqual(st.get("state"), "error", st)
        time.sleep(0.2)
        return c, tv

    def test_airplay_growing_recording_leaves_duration_to_the_tv(self):
        c, tv = self.airplay_cast(growing=True, duration=125.0, t=30.0)
        start = self.conv.asked("/remux/hls/start")[0]
        self.assertEqual(start["src"], self.conv.base + f"/idx/play/dvr/{REC_ID}?p=pass")
        self.assertEqual(start["t"], "30.000")
        self.assertEqual(tv.playing, f"{self.conv.base}/remux/hls/{start['sid']}/index.m3u8")
        self.assertEqual(tv.position, 30.0)
        self.assertFalse(c.items[0]["live"])  # a recording stays VOD even if the page marked it live
        self.assertEqual(c.duration, 0.0)
        c.tick()
        st = c.status()
        self.assertEqual((st["state"], st["live"], st["duration"]), ("playing", False, 600.0))
        c.control("stop")

    def test_airplay_finished_recording_uses_its_duration(self):
        c, _ = self.airplay_cast(growing=False, duration=125.0)
        self.assertEqual(c.duration, 125.0)
        c.tick()
        self.assertEqual(c.status()["duration"], 125.0)
        c.control("stop")

    def chromecast_cast(self, growing, duration, t=0.0, live=True):
        self.conv.growing, self.conv.duration = growing, duration
        dev = {"id": "cc1", "name": "Fake Chromecast", "kind": "chromecast", "host": "127.0.0.1", "port": 1, "model": ""}
        cc = FakeChromecastSession()
        server.SESSIONS[dev["id"]] = cc
        items = server.cast_items({"items": [{"src": DVR_SRC, "title": "Recording", "live": live}]})
        c = server.CASTS[dev["id"]] = server.Cast(dev, items)
        st = c.start(0, t)
        self.assertNotEqual(st.get("state"), "error", st)
        return c, cc

    def test_chromecast_dvr_uses_hls_as_vod_from_the_start_position(self):
        for growing, duration in ((True, 125.0), (False, 88.0)):
            with self.subTest(growing=growing):
                self.conv.calls.clear()
                server.CASTS.clear()
                server.SESSIONS.clear()
                c, cc = self.chromecast_cast(growing=growing, duration=duration, t=45.0)
                self.assertEqual([p for p, _ in self.conv.calls], ["/remux/hls/start"])  # never /remux/stream
                q = self.conv.asked("/remux/hls/start")[0]
                self.assertEqual(q["src"], self.conv.base + f"/idx/play/dvr/{REC_ID}?p=pass")
                self.assertEqual(q["t"], "45.000")
                (url, ctype, live, start, title), kw = cc.played[0]
                self.assertEqual(url, f"{self.conv.base}/remux/hls/{q['sid']}/index.m3u8")
                self.assertEqual((ctype, live, start, title), ("application/x-mpegurl", False, 45.0, "Recording"))
                self.assertEqual((c.reload, c.offset), (False, 0.0))
                self.assertEqual(c.duration, 0.0 if growing else duration)
                self.assertFalse(c.items[0]["live"])
                self.assertEqual(c.status()["live"], False)

    def test_dvr_play_links_take_no_provider_connection(self):
        self.assertEqual(server.takes("dvr", REC_ID), {})
        self.assertEqual(server.takes_link(DVR_SRC), {})


if __name__ == "__main__":
    unittest.main()
