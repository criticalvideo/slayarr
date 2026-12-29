"""/sessions: the byte meter, device names, source labels, and who may list or stop sessions.
Run in the image: docker run --rm -v $PWD/remux:/app -w /app --entrypoint python3 \
    slayarr-remux:local -m unittest discover -s tests"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


class MeterTest(unittest.TestCase):
    def test_total_and_rate(self):
        m = server.Meter()
        m.since -= 100  # an old session: the rate is over the whole window
        now = time.time()
        with mock.patch("time.time", return_value=now - 20):
            m.add(5000)  # outside a 10 s window
        with mock.patch("time.time", return_value=now - 2):
            m.add(1000)
            m.add(1000)  # same second: one bucket
        self.assertEqual(m.total, 7000)
        self.assertEqual(len(m.secs), 2)
        with mock.patch("time.time", return_value=now):
            self.assertEqual(m.rate(10), 200)
            self.assertEqual(m.rate(30), 7000 / 30)

    def test_young_session(self):
        m = server.Meter()
        m.add(4000)
        self.assertGreaterEqual(m.rate(10), 4000 / 1.5)  # divided by its age (at least 1 s), not 10


class Labels(unittest.TestCase):
    def test_short_ua(self):
        cases = {
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/18.0 Mobile/15E148 Safari/604.1": "iPhone Safari",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Mobile/15E148": "iPhone app",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/130.0 Safari/537.36": "Mac Chrome",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36 Edg/130": "Windows Edge",
            "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 Chrome/120 Safari/537.36 CrKey/1.56": "Chromecast",
            "curl/8.5.0": "curl",
            "SomeBox/2.0": "SomeBox",
            "": "",
        }
        for ua, want in cases.items():
            self.assertEqual(server.short_ua(ua), want, ua)

    def test_src_label(self):
        src = "https://tv.example/idx/play/live/abc-1?v=2&p=u1a2b3c4.SECRETMAC"
        self.assertEqual(server.src_label(src, True), ({"kind": "live", "id": "abc-1", "v": 2}, "u1a2b3c4"))
        self.assertEqual(server.src_label("https://tv.example/idx/play/episode/42?ext=mkv", True),
                         ({"kind": "episode", "id": "42", "v": 0}, ""))
        self.assertEqual(server.src_label("https://tv.example/idx/play/catchup/abc?start=1792881941&p=u1.m", True),
                         ({"kind": "catchup", "id": "abc", "v": 0}, "u1"))
        # Not on this site, or not a play link: just the host, never the path or query.
        self.assertEqual(server.src_label(src, False), ({"host": "tv.example"}, ""))
        self.assertEqual(server.src_label("http://dp.example/proxy/ts/stream/x?token=t", True), ({"host": "dp.example"}, ""))
        self.assertEqual(server.src_label("https://tv.example/idx/play/live/a?p=bad%20id.x&v=9999", True)[1], "")


class Listing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        # A label of its own, never a part of the sid: the sid is what gets /hls/<sid>/'s files.
        s = server.Session("abcdef0123456789", None, None, hls_dir=tempfile.mkdtemp(), label="news7a")
        s.path, s.src, s.uid, s.title, s.vmode, s.amode = "hls", {"kind": "live", "id": "x", "v": 0}, "u1", "News", "transcode", "aac"
        s.meter.add(1000)
        gone = server.Session("ended0000000000", None, None)
        gone.path, gone.ended = "ts", time.time()
        server._sessions.clear()
        server._sessions.update({s.sid: s, gone.sid: gone})

    def tearDown(self):
        server._sessions.clear()

    def get(self, path, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, headers=headers or {})) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_lists_labels_only(self):
        status, body = self.get("/remux/sessions")
        self.assertEqual(status, 200)
        self.assertEqual([x["id"] for x in body["sessions"]], ["news7a"])  # the ended one is left out
        x = body["sessions"][0]
        self.assertEqual((x["uid"], x["title"], x["video"], x["bytes"], x["alive"]), ("u1", "News", "x264", 1000, False))
        self.assertNotIn("abcdef0123456789", json.dumps(body))
        self.assertNotIn("paused", x)  # ffmpeg's throttle isn't the viewer pausing; idle tells that

    def test_forwarded_callers_refused(self):
        for h in ("Cf-Connecting-Ip", "X-Forwarded-For", "X-Slayarr-Gateway"):
            self.assertEqual(self.get("/sessions", {h: "1.2.3.4"})[0], 403, h)
            self.assertEqual(self.get("/sessions?stop=news7a", {h: "1.2.3.4"})[0], 403, h)
        self.assertIn("abcdef0123456789", server._sessions)

    def test_stop(self):
        self.assertEqual(self.get("/sessions?stop=new")[0], 404)  # too short to be sure of one
        self.assertEqual(self.get("/sessions?stop=zzzzzz")[0], 404)
        self.assertEqual(self.get("/sessions?stop=news7a"), (200, {"ok": True}))
        self.assertNotIn("abcdef0123456789", server._sessions)

    def test_stop_by_label_prefers_the_exact_one(self):
        other = server.Session("fedcba9876543210", None, None, hls_dir=tempfile.mkdtemp(), label="news7b")
        other.path = "hls"
        server._sessions[other.sid] = other
        self.assertEqual(self.get("/sessions?stop=news7")[0], 404)  # both start with it: not sure which
        self.assertEqual(self.get("/sessions?stop=news7b"), (200, {"ok": True}))
        self.assertNotIn("fedcba9876543210", server._sessions)
        self.assertIn("abcdef0123456789", server._sessions)

    def test_stop_by_the_exact_sid_still_works(self):
        self.assertEqual(self.get("/sessions?stop=abcdef0123456789"), (200, {"ok": True}))


if __name__ == "__main__":
    unittest.main()
