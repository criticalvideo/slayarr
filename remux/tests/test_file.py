"""/file: a download's bytes relayed untouched, Range passed through (resume), the indexer's 302
followed on the server, and counted as a session.
Run: cd remux && python3 -m unittest discover -s tests"""

import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

BODY = bytes(range(256)) * 4000  # ~1 MB


class Source(BaseHTTPRequestHandler):
    """The indexer's /play (a 302) and the provider's file (with Range)."""
    left = threading.Event()

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/play/"):
            self.send_response(302)
            self.send_header("Location", "/movie/u/p/1.mp4")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if self.path == "/slow":  # some of the file, then nothing, until whoever is reading leaves
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY[:1000])
            self.connection.settimeout(15)
            try:
                self.connection.recv(1)
                Source.left.set()
            except OSError:
                pass
            self.close_connection = True
            return None
        if self.path != "/movie/u/p/1.mp4":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        rng = self.headers.get("Range")
        start = int(rng[6:].split("-")[0]) if rng else 0
        body = BODY[start:]
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(body)))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
        self.end_headers()
        self.wfile.write(body)


class File(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Source)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        for s in (cls.up, cls.httpd):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.src = f"http://127.0.0.1:{cls.up.server_address[1]}/play/movie/42?p=u1.x"
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()
        cls.httpd.shutdown()

    def setUp(self):
        server._sessions.clear()
        self.auth = mock.patch.object(server, "AUTH", "none")
        self.auth.start()

    def tearDown(self):
        self.auth.stop()
        server._sessions.clear()

    def get(self, src, headers=None, sid="dl0000000001"):
        q = urllib.parse.urlencode({"src": src, "sid": sid, "title": "Heat (1995)"})
        return urllib.request.urlopen(urllib.request.Request(f"{self.base}/remux/file?{q}", headers=headers or {}))

    def test_whole_file(self):
        with self.get(self.src) as r:
            self.assertEqual((r.status, r.headers["Content-Length"], r.headers["Accept-Ranges"]), (200, str(len(BODY)), "bytes"))
            self.assertEqual(r.read(), BODY)
        s = server._sessions["dl0000000001"]
        self.assertEqual((s.path, s.title, s.meter.total, s.relaying), ("file", "Heat (1995)", len(BODY), False))
        self.assertTrue(s.ended)

    def test_resume(self):
        with self.get(self.src, {"Range": "bytes=1000-"}) as r:
            self.assertEqual(r.status, 206)
            self.assertEqual(r.headers["Content-Range"], f"bytes 1000-{len(BODY) - 1}/{len(BODY)}")
            self.assertEqual(r.read(), BODY[1000:])

    def test_odd_range_is_dropped(self):
        with self.get(self.src, {"Range": "bytes=0-1,5-9"}) as r:
            self.assertEqual(r.status, 200)

    def test_source_errors(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get(self.src.replace("/play/", "/nope/"))
        self.assertEqual(e.exception.code, 404)

    def test_counts_as_a_session(self):
        busy = []
        for i in range(server.MAX_SESSIONS):
            s = server.Session(f"busy{i:012d}", None, None)
            s.relaying = True
            busy.append(s)
        server._sessions.update({s.sid: s for s in busy})
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get(self.src)
        self.assertEqual(e.exception.code, 429)
        server.retire(busy[0])  # what /sessions?stop= does: the relay stops at its next chunk
        self.assertFalse(server.running(busy[0]))
        with self.get(self.src) as r:
            self.assertEqual(len(r.read()), len(BODY))

    def test_a_stopped_download_lets_go_of_a_source_thats_gone_quiet(self):
        Source.left.clear()
        q = urllib.parse.urlencode({"src": self.src.split("/play/")[0] + "/slow", "sid": "dl0000000009"})
        with urllib.request.urlopen(f"{self.base}/remux/file?{q}") as r:
            self.assertEqual(r.status, 200)
            server.retire(server._sessions["dl0000000009"])  # what a resume with the same sid does first
            self.assertTrue(Source.left.wait(3), "the provider's connection was still held")


if __name__ == "__main__":
    unittest.main()
