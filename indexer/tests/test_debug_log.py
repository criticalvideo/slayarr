"""Debug logging: the scrubber, the lines log() keeps, /admin/debug, /config's local-only field, and
the gateway's Caddyfile (nothing in its log can carry a key, a play pass or a header)."""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
import urllib.error
import urllib.request

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

APP, ADMIN = "shared-key-for-tests", "admin-key-for-tests"


class Scrub(unittest.TestCase):
    def test_query_secrets(self):
        s = server.scrub("GET /idx/play/live/7?p=admin.SECRETPASS&key=K1&v=2")
        self.assertEqual(s, "GET /idx/play/live/7?p=…&key=…&v=2", "the pass and the key go, v stays")
        s = server.scrub("http://plex/photo?X-Plex-Token=plex-secret&url=/x")
        self.assertNotIn("plex-secret", s)
        s = server.scrub("provider /player_api.php?username=bob&password=pw")
        self.assertNotIn("bob", s)
        self.assertNotIn("pw", s)
        self.assertEqual(server.scrub("no key= here, but p=hello"), "no key= here, but p=hello", "a sentence keeps its words")
        self.assertEqual(server.scrub("PLEX_TOKEN=abc123"), "PLEX_TOKEN=…")

    def test_a_proxy_s_error(self):
        s = server.scrub('HTTPError 401: {"request": {"uri": "/idx/config", "headers": {"X-Key": ["K1"], "Accept": ["*/*"]}}}')
        self.assertNotIn("K1", s, "what Caddy would have said without the filter, in an error's message")
        self.assertIn('"Accept": ["*/*"]', s, "the rest of it is still there to read")

    def test_url_userinfo(self):
        self.assertEqual(server.scrub("http://user:pw@host:32400/x"), "http://…@host:32400/x")

    def test_xtream_paths(self):
        for kind, path in (("live", "/live/bob/pw/12345.ts"), ("movie", "/movie/bob/pw/9.mp4"),
                           ("series", "/series/bob/pw/9.mkv"), ("timeshift", "/timeshift/bob/pw/60/2026-10-24:21-45/7.m3u8")):
            s = server.scrub(f"http://provider/{path.lstrip('/')}")
            self.assertNotIn("bob", s)
            self.assertNotIn("/pw/", s)
            self.assertIn(f"/{kind}/…/…/", s, "the ids after the login stay")


class Lines(unittest.TestCase):
    def say(self, *calls):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for f in calls:
                f()
        return buf.getvalue()

    def test_stamp_and_scrub(self):
        out = self.say(lambda: server.log("play live 7 (lease x)", "http://u:pw@h/live/bob/pw/7.ts?key=K1"))
        self.assertRegex(out, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z indexer play live 7 \(lease x\) http://…@h/live/…/…/7\.ts\?key=…\n$")

    def test_dlog_follows_debug(self):
        with mock.patch.object(server.ACCESS, "debug_on", lambda: False):
            self.assertEqual(self.say(lambda: server.dlog("quiet")), "")
        with mock.patch.object(server.ACCESS, "debug_on", lambda: True):
            self.assertIn("D quiet", self.say(lambda: server.dlog("quiet")))

    def test_an_error_that_keeps_coming_back(self):
        buf = io.StringIO()
        with mock.patch.object(server, "_said", {}), contextlib.redirect_stdout(buf):
            for _ in range(10):
                server.log_once("plex Mom's", OSError("no address answered"))
        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 4, "the first, the second, then every fifth")
        self.assertNotIn("(2 times)", lines[1])
        self.assertTrue(lines[2].endswith("(5 times)") and lines[3].endswith("(10 times)"), lines)

    def test_playing_never_says_the_login(self):
        src = server.Source(0, "Main", "http://provider.invalid", "bob", "hunter2")
        server.STATE.variants["movie"] = {"m1": [{"stream_id": 5, "quality": "HD"}]}
        buf = io.StringIO()
        try:
            with mock.patch.object(server, "SOURCES", [src]), mock.patch.object(server.ACCESS, "debug_on", lambda: True), \
                    contextlib.redirect_stdout(buf):
                server.Handler.play(mock.Mock(play_gate=mock.Mock(return_value=True),
                                              headers={"X-Key": ADMIN}, command="GET", path="/idx/play/movie/m1",
                                              client_address=("127.0.0.1", 1), send=mock.Mock()),
                                    "movie", "m1", {})
        finally:
            server.STATE.variants["movie"].pop("m1", None)
        self.assertIn("play movie m1", buf.getvalue())
        self.assertIn("s0#0", buf.getvalue())
        for secret in ("bob", "hunter2", "provider.invalid"):
            self.assertNotIn(secret, buf.getvalue())


class Endpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def call(self, path, headers=None, post=None, there=False):
        """there: as another machine sees it (the gateway forwards with X-Forwarded-For)."""
        req = urllib.request.Request(self.base + path, headers={"X-Forwarded-For": "1.2.3.4"} if there else headers or {},
                                     data=None if post is None else (post or b"x"))
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                return e.code, json.loads(body or b"null")
            except ValueError:
                return e.code, body

    def tearDown(self):
        server.ACCESS.set_debug(False)

    def test_admin_switches_it(self):
        # Through the gateway the address is what it got (/idx/admin/debug, as its callers say it);
        # straight there, the path without it.
        for path in ("/admin/debug",):
            self.assertIn(self.call(path, there=True)[0], (401, 403), path)  # no key, no entry
            self.assertNotEqual(self.call(f"{path}?key={APP}", there=True)[0], 200, "the admin's only")
            status, s = self.call(f"{path}?on=1&key={ADMIN}", there=True)
            self.assertEqual((status, s["on"]), (200, True), s)
            self.assertAlmostEqual(s["until"], time.time() + 12 * 3600, delta=5)
            self.assertFalse(s["env"])
            status, s = self.call(f"{path}?on=1&for=90m&key={ADMIN}", there=True)
            self.assertAlmostEqual(s["until"], time.time() + 90 * 60, delta=5)
            self.assertEqual(self.call(f"{path}?on=1&for=soon&key={ADMIN}", there=True)[0], 400)
            self.assertEqual(self.call(f"{path}?on=1&for=soon&key={ADMIN}", post=b"", there=True)[0], 400, "POST too")
            status, s = self.call(f"{path}?on=0&key={ADMIN}", there=True)
            self.assertEqual((s["on"], s["until"]), (False, None))
        self.assertEqual(self.call("/admin/debug", {"X-Key": ADMIN})[1]["on"], False, "no on= says where it is")
        # POST too (its body read and left alone).
        self.assertEqual(self.call("/admin/debug?on=1&for=1h&key=" + ADMIN, post=b"", there=True)[0], 200)
        self.assertEqual(server.ACCESS.debug_state()["until"], server.ACCESS.debug_until)

    def test_local_config_only(self):
        status, c = self.call("/config")
        self.assertEqual((status, c["role"], c.get("debug"), c.get("debug_until")), (200, "guest", False, None))
        self.assertNotIn("debug", self.call(f"/config?key={APP}", there=True)[1], "someone else doesn't hear about it")
        self.assertNotIn("debug", self.call("/config", {"X-Key": ADMIN}, there=True)[1])
        server.ACCESS.set_debug(True, 60)
        c = self.call("/config")[1]
        self.assertEqual((c["debug"], c["debug_until"]), (True, server.ACCESS.debug_until))


class Gateway(unittest.TestCase):
    def test_caddyfile_keeps_uris_and_headers_out_of_the_log(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "gateway", "Caddyfile")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"log default \{\s*format filter \{\s*wrap console\s*fields \{\s*"
                               r"request>uri delete\s*request>headers delete", "the default log with both fields deleted")
        self.assertIsNone(re.search(r"^\s*log\s*$", text, re.M), "no access log: /remux's addresses would fill it")
        caddy = shutil.which("caddy")
        if caddy:  # where one's installed: Caddy itself reads it
            out = subprocess.run([caddy, "validate", "--adapter", "caddyfile", "--config", path], capture_output=True, text=True)
            self.assertIn("Valid configuration", out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
