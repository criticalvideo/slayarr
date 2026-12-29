"""Quicker starts: the keyframe index cache, /warm (the next episode, read early), and short
first segments where playback begins.
Run in the image: docker run --rm -v $PWD/remux:/app -w /app --entrypoint python3 \
    slayarr-remux:local -m unittest discover -s tests"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import keyframes  # noqa: E402
import server  # noqa: E402


class Ramp(unittest.TestCase):
    def test_short_segments_from_the_start(self):
        keys = [i * 2.0 for i in range(60)]
        segs = keyframes.plan_segments(keys, 120, 6.0)
        self.assertEqual(segs[:4], [(0.0, 2.0), (2.0, 6.0), (6.0, 12.0), (12.0, 18.0)])
        self.assertEqual(segs[-1][1], 120)

    def test_short_segments_where_a_resume_begins(self):
        segs = keyframes.plan_segments([i * 2.0 for i in range(60)], 120, 6.0, start=61.3)
        at = next(i for i, (a, _) in enumerate(segs) if a == 60.0)  # the keyframe at or before 61.3
        self.assertEqual(segs[at:at + 3], [(60.0, 62.0), (62.0, 66.0), (66.0, 72.0)])
        self.assertTrue(all(b - a <= 6.0 + 1e-9 for a, b in segs[:at]), "6 s before it")

    def test_sparse_keyframes(self):
        # Keyframes every 5 s: a segment can't be shorter than the gap.
        self.assertEqual(keyframes.plan_segments([i * 5.0 for i in range(24)], 120, 6.0)[:3],
                         [(0.0, 5.0), (5.0, 10.0), (10.0, 20.0)])

    def test_covers_everything_once(self):
        for start in (0, 7.9, 100, 119):
            segs = keyframes.plan_segments([i * 0.5 for i in range(240)], 120, 6.0, start=start)
            self.assertEqual(segs[0][0], 0.0)
            self.assertTrue(all(a[1] == b[0] for a, b in zip(segs, segs[1:])), start)


class IndexCache(unittest.TestCase):
    def setUp(self):
        server._index_cache.clear()

    def test_read_once(self):
        with mock.patch.object(keyframes, "read", return_value=([0.0, 2.0], None)) as read:
            self.assertEqual(server.keyframe_index("http://a/1"), [0.0, 2.0])
            self.assertEqual(server.keyframe_index("http://a/1"), [0.0, 2.0])
            server.keyframe_index("http://a/2")
        self.assertEqual(read.call_count, 2)

    def test_expires(self):
        with mock.patch.object(keyframes, "read", return_value=([0.0], None)) as read:
            server.keyframe_index("http://a/1")
            server._index_cache["http://a/1"] = (0, [0.0])  # long ago
            server.keyframe_index("http://a/1")
        self.assertEqual(read.call_count, 2)

    def test_a_read_under_way_is_waited_for(self):
        gate, calls = threading.Event(), []

        def slow(url):
            calls.append(url)
            gate.wait(5)
            return [0.0, 2.0], None
        got = []
        with mock.patch.object(keyframes, "read", slow):
            first = threading.Thread(target=lambda: got.append(server.keyframe_index("http://a/1")))
            first.start()
            while not calls:
                server.time.sleep(0.01)
            second = threading.Thread(target=lambda: got.append(server.keyframe_index("http://a/1")))
            second.start()
            server.time.sleep(0.1)
            gate.set()
            first.join(5)
            second.join(5)
        self.assertEqual((len(calls), got), (1, [[0.0, 2.0], [0.0, 2.0]]), "one read, two answers")

    def test_failure_isnt_kept(self):
        with mock.patch.object(keyframes, "read", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                server.keyframe_index("http://a/1")
        self.assertNotIn("http://a/1", server._index_cache)


class Warm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        server._probe_cache.clear()
        server._index_cache.clear()
        server._warming.clear()
        self.started = []
        patches = [mock.patch.object(server.Handler, "resolve_src", lambda h, q: q["src"][0]),
                   mock.patch.object(server, "warm", lambda url: self.started.append(url))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def get(self, src):
        with urllib.request.urlopen(self.base + "/remux/warm?" + urllib.parse.urlencode({"src": src})) as r:
            return json.load(r)

    def test_provider_needs_a_spare_connection(self):
        src = "http://127.0.0.1:9193/idx/play/episode/123?ext=mkv&p=x"
        with mock.patch.object(server, "spare_connection", return_value=False):
            self.assertEqual(self.get(src), {"warming": False, "why": "no spare provider connection"})
        self.assertEqual(self.started, [])
        with mock.patch.object(server, "spare_connection", return_value=True):
            self.assertEqual(self.get(src), {"warming": True})
        self.assertEqual(self._wait(), [src])

    def test_plex_any_time(self):
        src = "http://127.0.0.1:9193/idx/play/episode/px7acb1890_123?p=x"
        with mock.patch.object(server, "spare_connection", return_value=False):
            self.assertEqual(self.get(src), {"warming": True})

    def test_ready_or_busy(self):
        src = "http://127.0.0.1:9193/idx/play/episode/px1?p=x"
        server._warming.add(src)
        self.assertEqual(self.get(src)["why"], "already warming")
        server._warming.clear()
        server._probe_cache[src] = (server.time.time(), {}, {})
        self.assertEqual(self.get(src), {"warming": True}, "details alone aren't ready: the index is missing")
        server._warming.clear()
        server._index_cache[src] = (server.time.time(), [0.0])
        self.assertEqual(self.get(src)["why"], "ready")

    def _wait(self):
        for _ in range(50):
            if self.started:
                break
            server.time.sleep(0.02)
        return self.started


if __name__ == "__main__":
    unittest.main()
