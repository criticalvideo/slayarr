"""Logging: secrets scrubbed, a label that never shows any of the sid, the progress keys ffmpeg
sends (so its last error survives), debug logging's switch and its expiry, and the snapshot a
live session gives of a stall.

Run: cd remux && python3 -m unittest discover -s tests -p test_logging.py"""

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import uuid
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


class Scrubbing(unittest.TestCase):
    def test_query_secrets(self):
        line = server.scrub("GET /hls/a/index.m3u8?p=u1.SECRETMAC&key=abc123&token=t0k&password=pw&username=u")
        for secret in ("SECRETMAC", "abc123", "t0k", "pw"):
            self.assertNotIn(secret, line)
        self.assertIn("index.m3u8", line)

    def test_url_userinfo(self):
        self.assertNotIn("hunter2", server.scrub("fetching https://ray:hunter2@plex.example/x.mkv"))

    def test_provider_login_in_a_path(self):
        for path, kind in (("/live/tester/secretpw/1234.ts", "live"), ("/movie/tester/secretpw/88.mkv", "movie"),
                           ("/series/tester/secretpw/9.mkv", "series")):
            line = server.scrub("https://prov.example:80" + path)
            self.assertNotIn("secretpw", line)
            self.assertIn(f"/{kind}/…/…/", line)

    def test_headers(self):
        for line in ("Authorization: Bearer abcdef", "authorization=Basic dXNlcjpw", "X-Key abc1234",
                     "X-Plex-Token=xyz789", "X-Plex-Token: xyz789"):
            out = server.scrub(line)
            self.assertNotIn("abcdef", out)
            self.assertNotIn("dXNlcjpw", out)
            self.assertNotIn("abc1234", out)
            self.assertNotIn("xyz789", out)

    def test_other_links_lose_their_query(self):
        self.assertNotIn("sig=LEAK", server.scrub("failed on https://cdn.example/v.mp4?sig=LEAK&x=1"))

    def test_ordinary_text_is_kept(self):
        for line in ("hls start t=0.0 video=copy audio=aac->aac live=True",
                     "the card waits 15 s", "keep 10:14", "segment 22 asked (44.0s) after 21, 2s on"):
            self.assertEqual(server.scrub(line), line)


class ProgressKeys(unittest.TestCase):
    def test_out_time_ms_is_not_an_error(self):
        self.assertIn("out_time_ms", server.PROGRESS_KEYS)
        sess = server.Session("abcdef0123456789", None, None)
        proc = mock.Mock()
        proc.stderr = io.BytesIO(b"out_time_ms=12345\nprogress=continue\nout_time=00:00:12.345000\n"
                                 b"Server returned 403 Forbidden (access denied)\n")
        server.watch_stderr(sess, proc)
        time.sleep(0.2)  # the reader's thread says it
        self.assertEqual(sess.progress["out_time_ms"], "12345")
        self.assertEqual(sess.stderr[-1], "Server returned 403 Forbidden (access denied)")


class LogLine(unittest.TestCase):
    def test_utc_with_milliseconds_and_the_service_name(self):
        out = io.StringIO()
        with redirect_stdout(out):
            server.log("[abcdef] hls start t=0.0", "src=https://prov.example/live/u/p/1.ts?token=LEAK")
        line = out.getvalue().rstrip("\n")
        stamp, service, rest = line.split(" ", 2)
        self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertEqual(service, "remux")
        self.assertIn("[abcdef] hls start", rest)
        self.assertNotIn("LEAK", line)


class Labels(unittest.TestCase):
    def test_a_session_has_a_label_never_taken_from_the_sid(self):
        for sid in ("abcdef0123456789", "a1b2c3d4e5f6", "123456"):
            s = server.Session(sid, None, None)
            self.assertRegex(s.label, server.TAG_RE)
            self.assertNotIn(s.label, sid[:6])

    def test_tag_from_the_caller_when_it_looks_like_one(self):
        self.assertEqual(server.session_tag({"tag": ["abc123"]}, "sid"), "abc123")
        for bad in ("", "abc", "abcdefghijklm", "abc-123", "../etc", "abcdef0123456789"):
            tag = server.session_tag({"tag": [bad]}, "abcdef0123456789")
            self.assertRegex(tag, server.TAG_RE, bad)
            self.assertNotIn(tag, "abcdef0123456789")

    def test_sessions_go_by_their_label(self):
        sid = "abcdef0123456789"
        server._sessions.clear()
        s = server.Session(sid, None, None, hls_dir=tempfile.mkdtemp(), label="mov42x")
        s.path = "hls"
        server._sessions[sid] = s
        try:
            served = {}
            h = server.Handler.__new__(server.Handler)
            h.reply = make_reply(served)
            h.local = lambda: True
            h.sessions({})
            self.assertEqual([x["id"] for x in served["body"]["sessions"]], ["mov42x"])
            self.assertNotIn("abcdef", json.dumps(served["body"]))
        finally:
            server._sessions.clear()

    def test_a_restart_keeps_its_label(self):
        h = server.Handler.__new__(server.Handler)
        h.headers, h.client_address = {}, ("127.0.0.1", 1)
        old = server.Session("abcdef0123456789", None, None, label="keep12")
        new = server.Session("abcdef0123456789", None, None, label="other1")
        h.tag(new, {}, "hls", "copy", "copy", {}, old)
        self.assertEqual(new.label, "keep12")


def make_reply(served):
    def reply(status, body, ctype="application/json", *rest):
        served.update(status=status, body=body)
    return reply


class FillSnapshot(unittest.TestCase):
    """/session's fill: is the player asking, what did it get, and how much is still in hand."""

    def test_since_poll_since_seg_last_seg_and_in_hand(self):
        s = server.Session("abcdef0123456789", None, None, hls_dir=tempfile.mkdtemp(), label="live01")
        f = server.LiveFill(s, tempfile.mkdtemp(), None, False, 20, None, tv=True)
        s.fill = f
        now = time.time()
        f.last_poll, f.last_seg, f.began, f.starts[4], f.clock = now - 2.0, (4, now - 1.0), (10.0, now - 5.0), 10.0, 16.0
        server._sessions[s.sid] = s
        try:
            served = {}
            h = server.Handler.__new__(server.Handler)
            h.reply = make_reply(served)
            h.session({"sid": [s.sid]})
            fill = served["body"]["fill"]
            self.assertAlmostEqual(fill["since_poll"], 2.0, delta=0.3)
            self.assertAlmostEqual(fill["since_seg"], 1.0, delta=0.3)
            self.assertEqual(fill["last_seg"], 4)
            self.assertAlmostEqual(fill["in_hand"], 16.0 - (10.0 + 5.0), delta=0.3)
        finally:
            server._sessions.clear()

    def test_a_restless_session_says_never_and_none(self):
        s = server.Session("fedcba9876543210", None, None, hls_dir=tempfile.mkdtemp())
        s.fill = server.LiveFill(s, tempfile.mkdtemp(), None, False, 20, None, tv=True)
        server._sessions[s.sid] = s
        try:
            served = {}
            h = server.Handler.__new__(server.Handler)
            h.reply = make_reply(served)
            h.session({"sid": [s.sid]})
            fill = served["body"]["fill"]
            self.assertEqual((fill["since_poll"], fill["since_seg"], fill["last_seg"], fill["in_hand"]),
                             (None, None, None, None))
        finally:
            server._sessions.clear()


class Debug(unittest.TestCase):
    """Off unless DEBUG_LOG says so or the indexer says on, and it stops by itself when its time is up."""

    def setUp(self):
        self.saved = dict(server._debug_state), server.INDEXER_URL, server._DEBUG_ENV

    def tearDown(self):
        state, server.INDEXER_URL, server._DEBUG_ENV = self.saved
        server._debug_state.update(state)

    def test_starts_from_the_environment(self):
        server.INDEXER_URL = ""
        for raw, want in (("1", True), ("true", True), ("on", True), ("yes", True), ("0", False), ("", False)):
            server._DEBUG_ENV = False
            server._debug_state.update({"on": raw.strip().lower() in ("1", "true", "on", "yes"), "until": None, "at": 0.0})
            self.assertEqual(server.debug_on(), want, raw)

    def test_an_expired_time_turns_it_off_even_with_no_indexer(self):
        server.INDEXER_URL = ""  # nothing can say it should stay on
        server._DEBUG_ENV = False
        now = time.time()
        server._debug_state.update({"on": True, "until": now - 1, "at": now, "fetching": False})
        self.assertFalse(server.debug_on())
        self.assertIsNone(server._debug_state["until"])

    def test_a_time_not_yet_up_keeps_it_on(self):
        server.INDEXER_URL = ""
        server._debug_state.update({"on": True, "until": time.time() + 60, "at": time.time(), "fetching": False})
        self.assertTrue(server.debug_on())

    def test_the_indexer_is_asked_off_the_request(self):
        asked = []

        class Config(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                body = json.dumps({"debug": True, "debug_until": time.time() + 600}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Config)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            server.INDEXER_URL = f"http://127.0.0.1:{httpd.server_address[1]}"
            server._DEBUG_ENV = False
            server._debug_state.update({"on": False, "until": None, "at": 0.0, "fetching": False})
            began = time.monotonic()
            self.assertFalse(server.debug_on())  # this call says what it knew; the answer comes later
            self.assertLess(time.monotonic() - began, 0.1)
            deadline = time.time() + 5
            while not server._debug_state["on"] and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(server._debug_state["on"])
            self.assertEqual(asked, ["/config"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_an_indexer_out_of_reach_leaves_it_off(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        port = httpd.server_address[1]
        httpd.server_close()  # nothing listens there now
        server.INDEXER_URL = f"http://127.0.0.1:{port}"
        server._DEBUG_ENV = False
        server._debug_state.update({"on": False, "until": None, "at": 0.0, "fetching": False})
        self.assertFalse(server.debug_on())
        deadline = time.time() + 5
        while server._debug_state["fetching"] and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(server.debug_on())

    def test_an_indexer_without_debug_field_keeps_debug_env_on(self):
        class OldIndexer(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"role":"guest"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), OldIndexer)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            server.INDEXER_URL = f"http://127.0.0.1:{httpd.server_address[1]}"
            server._DEBUG_ENV = True
            server._debug_state.update({"on": True, "until": None, "at": 0.0, "fetching": False})
            self.assertTrue(server.debug_on())
            deadline = time.time() + 5
            while server._debug_state["fetching"] and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(server.debug_on())
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_dlog_is_quiet_until_debug_logging_is_on(self):
        server.INDEXER_URL = ""
        out = io.StringIO()
        server._debug_state.update({"on": False, "until": None, "at": 0.0, "fetching": False})
        server._last_debug_logged[0] = None
        with redirect_stdout(out):
            server.dlog("hit", "[abc123] GET index.m3u8 200")
        self.assertEqual(out.getvalue(), "")
        server._debug_state.update({"on": True, "until": None, "at": time.time(), "fetching": False})
        with redirect_stdout(out):
            server.dlog("hit", "[abc123] GET index.m3u8 200")
        self.assertIn("debug logging on", out.getvalue())
        self.assertIn(" D hit [abc123] GET index.m3u8 200", out.getvalue())
        server._last_debug_logged[0] = None


class Pending(unittest.TestCase):
    def test_one_line_for_a_request_left_open(self):
        s = server.Session(str(uuid.uuid4().hex), None, None, label="slow01")
        rid = server.in_flight(s, "index.m3u8", time.monotonic() - 3.0)
        out = io.StringIO()
        with redirect_stdout(out):
            server.check_pending(s)
            server.check_pending(s)  # said once
        server.done_flight(s, rid)
        said = [line for line in out.getvalue().splitlines() if "pending:" in line]
        self.assertEqual(len(said), 1)
        self.assertIn("[slow01] pending: index.m3u8 open", said[0])
        self.assertEqual(s.in_flight, {})

    def test_a_fresh_request_says_nothing(self):
        s = server.Session(str(uuid.uuid4().hex), None, None, label="fast01")
        rid = server.in_flight(s, "seg00001.ts", time.monotonic())
        out = io.StringIO()
        with redirect_stdout(out):
            server.check_pending(s)
        server.done_flight(s, rid)
        self.assertEqual(out.getvalue(), "")


class NoSidInLogs(unittest.TestCase):
    """The sid gets /hls/<sid>/'s files: no line may carry any of it."""

    def test_retire_and_stop_shout_the_label_only(self):
        sid = "e1f2a3b4c5d6e7f8"
        s = server.Session(sid, None, None, label="quiet9")
        s.asked = (3, time.time())
        f = server.LiveFill(s, tempfile.mkdtemp(), None, False, 20, None, tv=True)
        f.n, f.clock = 3, 6.0
        s.fill = f
        out = io.StringIO()
        with redirect_stdout(out):
            f.stop()
            server.retire(s)
        for line in out.getvalue().splitlines():
            self.assertNotIn(sid[:6], line)
            self.assertNotIn(sid[:8], line)
        self.assertIn("[quiet9] live stop:", out.getvalue())
        self.assertIn("[quiet9] last asked for segment 3", out.getvalue())

    def test_fail_logs_errors_without_secrets_or_sid(self):
        saved = dict(server._debug_state), server.INDEXER_URL
        server.INDEXER_URL = ""
        server._debug_state.update({"on": False, "until": None, "at": time.time(), "fetching": False})
        try:
            replies = []
            h = server.Handler.__new__(server.Handler)
            h.reply = lambda status, body: replies.append((status, body))

            out = io.StringIO()
            with redirect_stdout(out):
                h.path = "/remux/probe?src=http://prov.example/live/bob/hunter2/1.ts&key=SECRETKEY"
                h.fail(502, "could not read the source", "http://prov.example/live/bob/hunter2/1.ts failed")
                h.path = "/remux/hls/e1f2a3b4c5d6e7f8/index.m3u8"
                h.fail(404, "no such session")
            said = out.getvalue()
            self.assertIn("HTTP 502 /probe: could not read the source", said)
            self.assertNotIn("hunter2", said)
            self.assertNotIn("SECRETKEY", said)
            self.assertNotIn("HTTP 404", said)
            self.assertNotIn("e1f2a3b4", said)

            server._debug_state.update({"on": True, "until": None, "at": time.time(), "fetching": False})
            out2 = io.StringIO()
            with redirect_stdout(out2):
                h.path = "/remux/hls/e1f2a3b4c5d6e7f8/index.m3u8"
                h.fail(404, "no such session")
            said2 = out2.getvalue()
            self.assertIn("D HTTP 404 /hls/<sid>/index.m3u8: no such session", said2)
            self.assertNotIn("e1f2a3b4", said2)
        finally:
            server._debug_state.update(saved[0])
            server.INDEXER_URL = saved[1]
            server._last_debug_logged[0] = None


if __name__ == "__main__":
    unittest.main()
