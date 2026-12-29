"""Pooled-login leases in remux: ?lease=<id> on local /play/ URLs only, cache/sharing key
normalization, active_leases() in /sessions, pre-generated feed-<fid> pinning across ffprobe and
LiveFeed reconnects, and fire-and-forget drop_lease().
Run: cd remux && python3 -m unittest discover -s tests -p test_leases.py"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import keyframes  # noqa: E402
import server  # noqa: E402


LIVE_INFO = {
    "video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p", "width": 1280, "height": 720},
    "audio": [{"index": 0, "stream": 1, "codec": "aac", "channels": 2, "default": True}],
    "subtitles": [],
    "duration": 0.0,
    "start_time": 0.0,
    "container": "mpegts",
}

VOD_INFO = {
    "video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p", "width": 1920, "height": 1080},
    "audio": [{"index": 0, "stream": 1, "codec": "aac", "channels": 2, "default": True}],
    "subtitles": [],
    "duration": 600.0,
    "start_time": 0.0,
    "container": "matroska,webm",
}


class LeaseUrlHelpers(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, server, "UPSTREAM", server.UPSTREAM)
        self.addCleanup(setattr, server, "UPSTREAM_ROUTES", server.UPSTREAM_ROUTES)
        self.addCleanup(setattr, server, "INDEXER_URL", server.INDEXER_URL)
        server.UPSTREAM = "http://127.0.0.1:9191"
        server.UPSTREAM_ROUTES = [("/idx/", "http://127.0.0.1:9193")]
        server.INDEXER_URL = "http://127.0.0.1:9193/idx"

    def test_with_lease_only_modifies_local_play_urls(self):
        # Local indexer /idx/play/ link: appends lease=
        u = "http://127.0.0.1:9193/idx/play/live/e123?p=u1.mac&v=0"
        self.assertEqual(server.with_lease(u, "feed-a1b2c3d4"), u + "&lease=feed-a1b2c3d4")
        # Local /play/ without existing query
        bare = "http://127.0.0.1:9193/play/movie/42"
        self.assertEqual(server.with_lease(bare, "sid123"), bare + "?lease=sid123")
        # Replaces an existing lease= cleanly
        self.assertEqual(
            server.with_lease(u + "&lease=old", "new1"),
            u + "&lease=new1",
        )
        # Empty lease leaves URL untouched
        self.assertEqual(server.with_lease(u, ""), u)
        self.assertEqual(server.with_lease(u, None), u)
        # External/direct provider URLs are NEVER modified, even with /play/ in their path
        ext1 = "http://provider.test/live/user/pass/123.ts"
        ext2 = "http://provider.test/play/live/123?token=abc"
        self.assertEqual(server.with_lease(ext1, "feed-1"), ext1)
        self.assertEqual(server.with_lease(ext2, "feed-1"), ext2)
        # Local non-/play/ URLs and Dispatcharr UPSTREAM URLs (even with /play/) are left untouched
        dp = "http://127.0.0.1:9191/proxy/ts/stream/abc?token=t"
        dp_play = "http://127.0.0.1:9191/play/live/1?token=t"
        self.assertEqual(server.with_lease(dp, "sid1"), dp)
        self.assertEqual(server.with_lease(dp_play, "sid1"), dp_play)

    def test_strip_lease_and_redact(self):
        base = "http://127.0.0.1:9193/idx/play/live/e123?p=u1.mac&v=1"
        self.assertEqual(server.strip_lease(base), base)
        self.assertEqual(server.strip_lease(base + "&lease=feed-1234"), base)
        self.assertEqual(
            server.strip_lease("http://127.0.0.1:9193/idx/play/live/e123?lease=feed-1234"),
            "http://127.0.0.1:9193/idx/play/live/e123",
        )
        self.assertNotIn("feed-1234", server.redact(base + "&lease=feed-1234"))

    def test_live_source_key_ignores_lease(self):
        a = "http://127.0.0.1:9193/idx/play/live/e99?p=passA&lease=feed-1111"
        b = "http://127.0.0.1:9193/idx/play/live/e99?p=passB&key=k&lease=feed-2222"
        c = "http://127.0.0.1:9193/idx/play/live/e99?p=passA&v=1&lease=feed-1111"
        self.assertEqual(server.live_source_key(a), server.live_source_key(b))
        self.assertNotEqual(server.live_source_key(a), server.live_source_key(c))


class CacheNormalization(unittest.TestCase):
    def setUp(self):
        server._probe_cache.clear()
        server._index_cache.clear()
        server._jumps.clear()

    def tearDown(self):
        server._probe_cache.clear()
        server._index_cache.clear()
        server._jumps.clear()

    def test_ffprobe_cache_ignores_lease(self):
        fake_json = json.dumps({"format": {"duration": "100.0"}, "streams": []})
        proc_res = mock.Mock(returncode=0, stdout=fake_json, stderr="")
        base = "http://127.0.0.1:9193/idx/play/movie/7?p=u1.x"
        with mock.patch("subprocess.run", return_value=proc_res) as run:
            i1 = server.ffprobe(base + "&lease=sid1")
            i2 = server.ffprobe(base + "&lease=sid2")
            i3 = server.ffprobe(base)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(i1["duration"], 100.0)
        self.assertEqual(i2, i1)
        self.assertEqual(i3, i1)
        self.assertIn(base, server._probe_cache)

    def test_keyframe_index_and_jump_cache_ignore_lease(self):
        base = "http://127.0.0.1:9193/idx/play/movie/8?p=u1.x"
        jumps = {"head": b"H", "at": {0.0: 10, 4.0: 400}}
        with mock.patch.object(keyframes, "read", return_value=([0.0, 4.0], jumps)) as read:
            k1 = server.keyframe_index(base + "&lease=sid1")
            self.assertTrue(server.index_cached(base + "&lease=sid2"))
            self.assertTrue(server.index_cached(base))
            k2 = server.keyframe_index(base + "&lease=sid2")
            self.assertEqual(server.jump_to(base + "&lease=sid2", 4.0), (4.0, b"H", 400))
            self.assertEqual(server.jump_to(base, 4.0), (4.0, b"H", 400))
        self.assertEqual(read.call_count, 1)
        self.assertEqual(k1, k2)
        self.assertIn(base, server._index_cache)


class ActiveLeasesAndSessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        server.reap_idle_feeds(force=True)
        server._sessions.clear()

    def tearDown(self):
        server.reap_idle_feeds(force=True)
        server._sessions.clear()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _get_sessions(self):
        with urllib.request.urlopen(self.base + "/remux/sessions") as r:
            return json.load(r)

    def test_active_leases_and_sessions_endpoint(self):
        # 1. Active LiveFeed with an attached viewer (viewer sid must NOT appear; feed-<fid> MUST)
        feed = server.LiveFeed(
            server.live_source_key("http://127.0.0.1:9193/idx/play/live/e1?p=x"),
            lambda k, d: ["true"], "copy", False, 0, "copy", True, "", None,
            info=LIVE_INFO, base_dir=self.dir, fid="deadbeef",
        )
        feed.seq = 1  # produced video so detaching enters linger instead of immediate stop
        with server._feeds_lock:
            server._feeds.append(feed)

        viewer_sess = server.Session("viewersid0001", None, None, self.dir)
        viewer_sess.path = "hls"
        fill = server.LiveFill(viewer_sess, self.dir, None, False, 20, None, feed=feed)
        with server._feeds_lock:
            feed.attach(fill)
        viewer_sess.fill = fill

        # 2. Running non-feed session (/file relay)
        file_sess = server.Session("filesid000001", None, None)
        file_sess.path = "file"
        file_sess.relaying = True

        # 3. Running non-feed session (VOD / stream with live proc)
        vod_sess = server.Session("vodsid0000001", mock.Mock(poll=lambda: None), None, self.dir)
        vod_sess.path = "hls-vod"

        # 4. Ended session (must NOT appear)
        dead_sess = server.Session("deadsid000001", mock.Mock(poll=lambda: 0), None)
        dead_sess.path = "ts"
        dead_sess.ended = time.time()

        with server._sessions_lock:
            for s in (viewer_sess, file_sess, vod_sess, dead_sess):
                server._sessions[s.sid] = s

        want = ["feed-deadbeef", "filesid000001", "vodsid0000001"]
        self.assertEqual(server.active_leases(), want)
        body = self._get_sessions()
        self.assertEqual(body["leases"], want)

        # Detach viewer -> feed lingers (still holds ffmpeg), so feed-deadbeef stays in active_leases()
        fill.stop()
        self.assertFalse(feed.stopped)
        self.assertIn("feed-deadbeef", server.active_leases())

        # Reap lingering feed -> feed-deadbeef disappears
        with mock.patch.object(server, "drop_lease") as dropped:
            server.reap_idle_feeds()
        self.assertNotIn("feed-deadbeef", server.active_leases())
        dropped.assert_called_with("feed-deadbeef")

        # Retiring non-feed session removes it and fires drop_lease(sid)
        with mock.patch.object(server, "drop_lease") as dropped:
            server.retire(file_sess)
        self.assertNotIn("filesid000001", server.active_leases())
        dropped.assert_called_once_with("filesid000001")

        # Retiring feed-backed session does NOT fire drop_lease(viewer_sess.sid)
        with mock.patch.object(server, "drop_lease") as dropped:
            server.retire(viewer_sess)
        dropped.assert_not_called()


class LeasePinningAndDrop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        self.addCleanup(setattr, server, "UPSTREAM_ROUTES", server.UPSTREAM_ROUTES)
        self.addCleanup(setattr, server, "INDEXER_URL", server.INDEXER_URL)
        self.addCleanup(setattr, server, "LIVE_HOLD", server.LIVE_HOLD)
        server.UPSTREAM_ROUTES = [("/idx/", "http://127.0.0.1:9193")]
        server.INDEXER_URL = "http://127.0.0.1:9193/idx"
        server.LIVE_HOLD = 0.0
        server.reap_idle_feeds(force=True)
        server._sessions.clear()
        server._probe_cache.clear()
        server._index_cache.clear()
        server._warming.clear()

    def tearDown(self):
        server.reap_idle_feeds(force=True)
        server._sessions.clear()
        server._probe_cache.clear()

    def test_cold_live_hls_start_pins_rawchannel_and_reuses_single_lease(self):
        probed = []
        cmds = []
        raw_urls = []

        def fake_ffprobe_bytes(data):
            probed.append(len(data))
            return dict(LIVE_INFO), {"format": {}, "streams": []}

        def fake_raw_start(ch):
            raw_urls.append(ch.url)
            ch._push(1, (b"\x47" + b"\x00" * 187) * 2048)

        # Fake LiveFeed.start / tick: write one segment into feed.dir so hls_start completes
        def fake_popen(cmd, **kw):
            cmds.append(cmd)
            m3u8 = cmd[-1]
            out_dir = os.path.dirname(m3u8)
            base = os.path.basename(m3u8)
            run_id = base[1:-5]
            seg = f"r{run_id}_00000.ts"
            with open(os.path.join(out_dir, seg), "wb") as f:
                f.write(b"\x47" + b"\x00" * 187)
            with open(m3u8, "w") as f:
                f.write(f"#EXTM3U\n#EXTINF:2.000000,\n{seg}\n")
            p = mock.Mock()
            p.poll.return_value = None
            p.returncode = None
            p.stdin = mock.Mock()
            p.stderr = iter(())
            return p

        src = "http://127.0.0.1:9193/idx/play/live/espn1?p=u1.sig"
        q = urllib.parse.urlencode({"src": src, "sid": "livesid0001", "fill": "2"})
        with mock.patch.object(server.Handler, "resolve_src", lambda h, qs: qs["src"][0]), \
             mock.patch.object(server.ingest.RawChannel, "start", fake_raw_start), \
             mock.patch.object(server, "ffprobe_bytes", fake_ffprobe_bytes), \
             mock.patch("subprocess.Popen", fake_popen), \
             mock.patch.object(server.LiveFill, "prepare", lambda self: None), \
             mock.patch.object(server, "drop_lease"):
            with urllib.request.urlopen(f"{self.base}/hls/start?{q}") as r:
                self.assertEqual(r.status, 200)
                body = json.load(r)
        self.assertTrue(body["live"])
        self.assertEqual(len(probed), 1)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(len(raw_urls), 1)

        with server._feeds_lock:
            self.assertEqual(len(server._feeds), 1)
            feed = server._feeds[0]
            raw = feed.raw
        self.assertIsNotNone(raw)
        expected_lease = f"feed-{raw.fid}"
        self.assertEqual(raw_urls[0], src + f"&lease={expected_lease}",
                         "RawChannel must carry the feed-<fid> lease on its upstream URL")
        self.assertIn("pipe:0", cmds[0], "LiveFeed assembler must read from pipe:0, not open the provider")
        self.assertEqual(server.active_leases(), [expected_lease])

        # Second viewer joining the same live channel reuses RawChannel + LiveFeed with no re-probe
        q2 = urllib.parse.urlencode({"src": src, "sid": "livesid0002", "fill": "2"})
        with mock.patch.object(server.Handler, "resolve_src", lambda h, qs: qs["src"][0]), \
             mock.patch.object(server.ingest.RawChannel, "start", fake_raw_start), \
             mock.patch.object(server, "ffprobe_bytes", fake_ffprobe_bytes), \
             mock.patch.object(server.LiveFill, "prepare", lambda self: None), \
             mock.patch.object(server, "drop_lease"):
            with urllib.request.urlopen(f"{self.base}/hls/start?{q2}") as r:
                self.assertEqual(r.status, 200)
        self.assertEqual(len(probed), 1, "warm join must not re-probe")
        self.assertEqual(len(raw_urls), 1, "warm join must not open a second RawChannel")
        self.assertEqual(server.active_leases(), [expected_lease])

    def test_failed_cold_live_probe_drops_pregenerated_lease(self):
        dropped = []
        src = "http://127.0.0.1:9193/idx/play/live/broken?p=u1.sig"
        q = urllib.parse.urlencode({"src": src, "sid": "failsid0001"})
        with mock.patch.object(server.Handler, "resolve_src", lambda h, qs: qs["src"][0]), \
             mock.patch.object(server, "ffprobe", side_effect=server.ProbeError("boom")), \
             mock.patch.object(server, "drop_lease", side_effect=dropped.append):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"{self.base}/hls/start?{q}")
        self.assertEqual(e.exception.code, 502)
        self.assertEqual(len(dropped), 1)
        self.assertTrue(dropped[0].startswith("feed-"))

    def test_vod_hls_pins_probe_index_and_vod_runs_to_sid(self):
        probed, indexed = [], []
        src = "http://127.0.0.1:9193/idx/play/movie/99?p=u1.sig"
        q = urllib.parse.urlencode({"src": src, "sid": "vodpin00001"})
        with mock.patch.object(server.Handler, "resolve_src", lambda h, qs: qs["src"][0]), \
             mock.patch.object(server, "ffprobe", lambda u: (probed.append(u), dict(VOD_INFO))[1]), \
             mock.patch.object(server, "keyframe_index", lambda u: (indexed.append(u), [0.0, 2.0])[1]), \
             mock.patch.object(server.keyframes, "plan_segments", lambda *a, **k: [(0.0, 2.0), (2.0, 4.0)]), \
             mock.patch.object(server.VodHls, "ensure", lambda v, j: None), \
             mock.patch.object(server, "drop_lease"):
            with urllib.request.urlopen(f"{self.base}/hls/start?{q}") as r:
                self.assertEqual(r.status, 200)
        want_url = src + "&lease=vodpin00001"
        self.assertEqual(probed, [want_url])
        self.assertEqual(indexed, [want_url])
        sess = server._sessions["vodpin00001"]
        self.assertEqual(sess.url, src)
        self.assertEqual(sess.vod.url, want_url)
        self.assertIn(want_url, sess.vod.make_cmd(0, 1))

    def test_warm_uses_short_lease_tracks_in_active_leases_and_drops_it(self):
        seen, dropped, inflight = [], [], []
        src = "http://127.0.0.1:9193/idx/play/episode/55?ext=mkv&p=u1.sig"

        def fake_probe(u):
            seen.append(u)
            inflight.append(list(server.active_leases()))
            return dict(VOD_INFO)

        def fake_index(u):
            seen.append(u)
            inflight.append(list(server.active_leases()))
            return [0.0, 2.0]

        with mock.patch.object(server, "ffprobe", fake_probe), \
             mock.patch.object(server, "keyframe_index", fake_index), \
             mock.patch.object(server, "drop_lease", side_effect=dropped.append):
            server.warm(src)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(len(dropped), 1)
        lease = dropped[0]
        self.assertTrue(lease.startswith("warm-"))
        self.assertIn(f"lease={lease}", seen[0])
        self.assertIn(lease, inflight[0])
        self.assertIn(lease, inflight[1])
        self.assertNotIn(lease, server.active_leases())

    def test_index_early_uses_own_idx_lease_not_stream_sid_and_tracks_in_active_leases(self):
        seen, dropped, inflight = [], [], []
        done = threading.Event()
        src = "http://127.0.0.1:9193/idx/play/movie/77?ext=mkv&p=u1.sig"
        stream_leased = server.with_lease(src, "sid1")

        def fake_index(u):
            seen.append(u)
            inflight.append(list(server.active_leases()))
            return [0.0, 2.0]

        def fake_drop(lid):
            dropped.append(lid)
            done.set()

        with mock.patch.object(server, "spare_connection", return_value=True), \
             mock.patch.object(server, "keyframe_index", fake_index), \
             mock.patch.object(server, "drop_lease", fake_drop):
            server.index_early(stream_leased, mkv=True)
            self.assertTrue(done.wait(2))
        self.assertEqual(len(seen), 1)
        self.assertNotIn("lease=sid1", seen[0])
        self.assertEqual(len(dropped), 1)
        idx_lease = dropped[0]
        self.assertTrue(idx_lease.startswith("idx-"))
        self.assertEqual(seen[0], src + f"&lease={idx_lease}")
        self.assertIn(idx_lease, inflight[0])
        self.assertNotIn(idx_lease, server.active_leases())

    def test_resolve_src_strips_client_supplied_lease(self):
        self.addCleanup(setattr, server, "ALLOWED_HOSTS", server.ALLOWED_HOSTS)
        self.addCleanup(setattr, server, "AUTH", server.AUTH)
        server.ALLOWED_HOSTS = {"tv.example"}
        server.AUTH = "none"

        h = server.Handler.__new__(server.Handler)
        h.headers = {"Host": "tv.example"}
        # Local upstream play link: client-supplied lease= is stripped
        resolved = h.resolve_src({"src": ["https://tv.example/idx/play/live/e1?p=u1.x&lease=spoofed"]})
        self.assertEqual(resolved, "http://127.0.0.1:9193/idx/play/live/e1?p=u1.x")
        self.assertNotIn("lease=", resolved)
        # External/other URL: client-supplied lease= is also stripped
        resolved_ext = h.resolve_src({"src": ["http://other.test/play/movie/1?lease=evil&foo=bar"]})
        self.assertEqual(resolved_ext, "http://other.test/play/movie/1?foo=bar")

    def test_an_open_channel_needs_a_good_pass_too(self):
        class Indexer(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200 if "p=good" in self.path and "for=live%2Fe1" in self.path else 403)
                self.send_header("Content-Length", "0")
                self.end_headers()
        idx = ThreadingHTTPServer(("127.0.0.1", 0), Indexer)
        self.addCleanup(idx.server_close)
        self.addCleanup(idx.shutdown)
        threading.Thread(target=idx.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{idx.server_address[1]}"
        h = server.Handler.__new__(server.Handler)
        h.headers, said = {"Host": "tv.example"}, []
        h.fail = lambda *a: said.append(a[0])
        with mock.patch.object(server, "UPSTREAM_ROUTES", [("/idx/", base)]), mock.patch.object(server, "INDEXER_URL", base + "/idx"), \
             mock.patch.dict(server._passes, clear=True):
            self.assertTrue(h.resolve_src({"src": ["http://tv.example/idx/play/live/e1?p=good"]}))
            self.assertIsNone(h.resolve_src({"src": ["http://tv.example/idx/play/live/e2?p=good"]}))  # another title with it
            for q in ("", "?p=expired"):
                self.assertIsNone(h.resolve_src({"src": ["http://tv.example/idx/play/live/e1" + q]}))
        self.assertEqual(said, [403, 403, 403])

    def test_what_a_key_may_have_fetched(self):
        h = server.Handler.__new__(server.Handler)
        h.headers, said = {"Host": "tv.example"}, []
        h.fail = lambda *a: said.append(a[0])
        get = lambda src, key="": h.resolve_src({"src": [src], "key": [key]})  # noqa: E731
        with mock.patch.object(server, "AUTH", "key"), mock.patch.object(server, "ACCESS_KEY", "shared"), \
             mock.patch.object(server, "INDEXER_URL", "http://127.0.0.1:9193/idx"), \
             mock.patch.object(server, "UPSTREAM_ROUTES", [("/idx/", "http://127.0.0.1:9193")]), \
             mock.patch.object(server, "role_of", lambda key, asker: {"o": "admin", "f": "user", "shared": "user"}.get(key, "")):
            self.assertTrue(get("http://tv.example/idx/play/movie/abc?p=x"))
            for path in ("/idx/catalog/movie", "/idx/img?u=http://192.168.1.1/", "/idx/play/../spare", "/idx/play/movie/a/../../spare",
                         "/idx/config", "/idx/play/movie/%2e%2e/spare"):
                for key in ("", "f", "o"):
                    self.assertIsNone(get("http://tv.example" + path, key), path)
            for url in ("http://192.168.1.1/", "http://127.0.0.1:9192/sessions"):
                self.assertIsNone(get(url))
                self.assertIsNone(get(url, "shared"))
                self.assertIsNone(get(url, "f"))  # a friend's key plays this server's things, not the house's network
                self.assertEqual(get(url, "o"), url)
        self.assertEqual(set(said), {403})

    def test_drop_lease_posts_to_local_indexer(self):
        received = []
        done = threading.Event()

        class FakeIndexer(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                received.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                done.set()

        idx = ThreadingHTTPServer(("127.0.0.1", 0), FakeIndexer)
        threading.Thread(target=idx.serve_forever, daemon=True).start()
        self.addCleanup(idx.shutdown)

        server.INDEXER_URL = f"http://127.0.0.1:{idx.server_address[1]}/idx"
        server.drop_lease("feed-1234abcd")
        self.assertTrue(done.wait(2))
        self.assertEqual(received, ["/idx/lease?drop=feed-1234abcd"])

        # Fallback via UPSTREAM_ROUTES when INDEXER_URL is unset
        received.clear()
        done.clear()
        server.INDEXER_URL = ""
        server.UPSTREAM_ROUTES = [("/idx/", f"http://127.0.0.1:{idx.server_address[1]}")]
        server.drop_lease("sid-99")
        self.assertTrue(done.wait(2))
        self.assertEqual(received, ["/idx/lease?drop=sid-99"])


if __name__ == "__main__":
    unittest.main()
