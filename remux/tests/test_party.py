"""A watch party's one stream: everyone in the room gets the same session, with the same settings,
and nobody leaving stops it. Run like the others (see test_sessions.py)."""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

INFO = {"video": {"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le", "width": 3840, "height": 2160},
        "audio": [{"index": 0, "stream": 1, "codec": "dts", "channels": 6, "default": True},
                  {"index": 1, "stream": 2, "codec": "aac", "channels": 2, "default": False}],
        "subtitles": [{"index": 0, "stream": 3, "codec": "subrip", "language": "eng", "title": None, "forced": False, "text": True}],
        "duration": 600.0, "start_time": 0.0}
SEGS = [(i * 6.0, i * 6.0 + 6.0) for i in range(100)]


class Party(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        server._sessions.clear()
        self.info = dict(INFO)
        self.started = []
        patches = [
            mock.patch.object(server.Handler, "resolve_src", lambda h, q: (q.get("src") or [""])[0]),
            mock.patch.object(server, "ffprobe", lambda url: self.info),
            mock.patch.object(server, "keyframe_index", lambda url: [0.0]),
            mock.patch.object(server.keyframes, "plan_segments", lambda *a, **k: SEGS),
            mock.patch.object(server.VodHls, "ensure", lambda v, j: self.started.append(j)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(server._sessions.clear)

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def start(self, sid, t=0, src="http://src/a.mkv", party="Room0123456789ab", **extra):
        q = urllib.parse.urlencode({"src": src, "sid": sid, "t": t, "party": party, **extra})
        return self.get("/hls/start?" + q)

    def test_one_stream_for_the_room(self):
        status, a = self.start("aaaa", t=0, audio=0, fx="boost6", hevc=1)
        self.assertEqual(status, 200)
        self.assertEqual(a["playlist"], "hls/party-Room0123456789ab/index.m3u8")
        # The same for everyone, whatever the first viewer asked for: H.264, stereo AAC, no fx.
        s = server._sessions["party-Room0123456789ab"]
        self.assertTrue(s.party)
        self.assertEqual((a["video"], a["audio"], a["fx"], a["subtitles"]), ("transcode", "aac", "", 1))
        status, b = self.start("bbbb", t=125)
        self.assertEqual(status, 200)
        self.assertEqual(b["playlist"], a["playlist"])
        self.assertEqual(b["at"], 120.0)  # where this viewer's segment begins
        self.assertEqual(list(server._sessions), ["party-Room0123456789ab"])
        self.assertEqual(self.started, [0])  # the second viewer started nothing

    def test_leaving_doesnt_stop_it(self):
        self.start("aaaa")
        self.assertEqual(self.get("/hls/stop?sid=party-Room0123456789ab"), (200, {"ok": True}))
        self.assertIn("party-Room0123456789ab", server._sessions)

    def test_a_joiner_begins_where_the_room_is(self):
        self.start("aaaa")
        with urllib.request.urlopen(self.base + "/hls/party-Room0123456789ab/index.m3u8?start=301.5") as r:
            text = r.read().decode()
        self.assertTrue(text.startswith("#EXTM3U\n#EXT-X-START:TIME-OFFSET=301.500,PRECISE=YES\n"))
        with urllib.request.urlopen(self.base + "/hls/party-Room0123456789ab/index.m3u8") as r:
            self.assertNotIn("EXT-X-START", r.read().decode())

    def test_another_title_replaces_it(self):
        self.start("aaaa")
        self.start("bbbb", src="http://src/b.mkv")
        self.assertEqual(server._sessions["party-Room0123456789ab"].url, "http://src/b.mkv")
        self.assertEqual(self.started, [0, 0])

    def test_what_cant_be_shared(self):
        self.info = dict(INFO, duration=0)  # live
        self.assertEqual(self.start("aaaa")[0], 422)
        self.assertEqual(self.start("aaaa", party="bad!")[0], 400)
        self.assertEqual(server._sessions, {})


class Wanted(unittest.TestCase):
    def test_someone_behind_doesnt_pull_production_back(self):
        v = server.VodHls(server.Session("x", None, None), tempfile.mkdtemp(), SEGS, None)
        v.done = {i: f"r001_{i:05d}.ts" for i in range(10, 30)}
        v.run = {"tag": 1, "start": 10, "proc": mock.Mock(poll=lambda: None), "stopped": False, "max": 29}
        v.ensure(25)
        v.ensure(12)  # a viewer a little behind, fetching what's made
        self.assertEqual(v.wanted, 25)
        v.ensure(30)  # the next one to make
        self.assertEqual(v.wanted, 30)


if __name__ == "__main__":
    unittest.main()
