"""Unit tests for remux/ingest.py (RawChannel stdlib fetcher + shared ring buffer)."""

import http.server
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import ingest  # noqa: E402


def ts_packets(count, fill=0x11):
    """Build `count` valid 188-byte MPEG-TS packets starting with 0x47."""
    pkt = bytes([0x47, 0x40, 0x00, 0x10]) + bytes([fill]) * (ingest.TS_PACKET - 4)
    return pkt * count


class AlignTsTests(unittest.TestCase):
    def test_aligned_and_carry(self):
        raw = ts_packets(3, 0x22) + b"\x47" + b"\x99" * 40
        out, carry, synced = ingest.align_ts(b"", raw)
        self.assertTrue(synced)
        self.assertEqual(len(out), 3 * 188)
        self.assertEqual(carry, b"\x47" + b"\x99" * 40)
        rest = b"\x99" * (188 - 41) + ts_packets(1, 0x33)
        out2, carry2, synced2 = ingest.align_ts(carry, rest, synced=synced)
        self.assertTrue(synced2)
        self.assertEqual(len(out2), 2 * 188)
        self.assertEqual(carry2, b"")
        self.assertEqual(out2[0], 0x47)
        self.assertEqual(out2[188], 0x47)

    def test_unsynced_rejects_lone_false_sync_at_offset_zero(self):
        # 1 junk 0x47 byte + 1 valid 188-byte packet = 189 bytes: must NOT emit misaligned packet!
        raw = b"\x47" + ts_packets(1, 0x55)
        out, carry, synced = ingest.align_ts(b"", raw, synced=False)
        self.assertEqual(out, b"")
        self.assertFalse(synced)
        # Once a second real packet arrives, resyncs cleanly onto offset 1
        out2, carry2, synced2 = ingest.align_ts(carry, ts_packets(1, 0x66), synced=synced)
        self.assertTrue(synced2)
        self.assertEqual(out2, ts_packets(1, 0x55) + ts_packets(1, 0x66))
        self.assertEqual(carry2, b"")

    def test_resync_skips_leading_garbage_even_with_false_sync_byte(self):
        garbage = b"\x00\x47\x12\x34\x56\x78"
        good = ts_packets(4, 0x44)
        out, carry, synced = ingest.align_ts(b"", garbage + good, synced=False)
        self.assertTrue(synced)
        self.assertEqual(out, good)
        self.assertEqual(carry, b"")

    def test_mid_chunk_alignment_loss_resyncs(self):
        # 2 good packets, 5 bytes of garbage, 3 good packets
        chunk = ts_packets(2, 0x11) + b"XXXXX" + ts_packets(3, 0x22)
        out, carry, synced = ingest.align_ts(b"", chunk, synced=True)
        self.assertTrue(synced)
        self.assertEqual(out, ts_packets(2, 0x11) + ts_packets(3, 0x22))
        self.assertEqual(carry, b"")


class _FakeProvider(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RawChannelTests(unittest.TestCase):
    def _start_server(self, handler_cls):
        srv = _FakeProvider(("127.0.0.1", 0), handler_cls)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_redirect_and_two_subscribers_at_different_offsets(self):
        hits = {"redirect": 0, "stream": 0}
        send_more = threading.Event()
        gate = threading.Event()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/idx/play/live/e1":
                    hits["redirect"] += 1
                    self.send_response(302)
                    self.send_header("Location", "/real/1.ts")
                    self.end_headers()
                    return
                hits["stream"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    self.wfile.write(b"JUNK123" + ts_packets(4, 0x55))
                    self.wfile.flush()
                    send_more.wait(timeout=5)
                    self.wfile.write(ts_packets(3, 0x66))
                    self.wfile.flush()
                    gate.wait(timeout=5)
                except OSError:
                    pass

        base = self._start_server(H)
        ch = ingest.RawChannel(f"{base}/idx/play/live/e1", "test0001", timeout=5.0, retry=(0.1,))
        self.addCleanup(lambda: ch.stop(wait=True))
        ch.attach("s1")
        ch.start()

        # wait_bytes caps output and shares the same single connection
        buf = ch.wait_bytes(2 * 188, timeout=3.0)
        self.assertEqual(buf, ts_packets(2, 0x55))
        self.assertEqual(hits, {"redirect": 1, "stream": 1})

        # Subscriber 1 starts at beginning of era 1
        c1 = ch.subscribe(back_seconds=None)
        c1, b1, ended1, skipped1, _ = ch.read_next(c1, timeout=1.0)
        self.assertFalse(ended1)
        self.assertFalse(skipped1)
        self.assertEqual(b"".join(x[3] for x in b1), ts_packets(4, 0x55))

        # Send second burst; Subscriber 2 joins at latest, Subscriber 1 continues from c1
        send_more.set()
        c1, b1b, _, _, _ = ch.read_next(c1, timeout=2.0)
        self.assertEqual(b"".join(x[3] for x in b1b), ts_packets(3, 0x66))

        c2 = ch.subscribe(back_seconds=0)
        c2, b2, _, _, _ = ch.read_next(c2, timeout=1.0)
        self.assertEqual(b"".join(x[3] for x in b2), ts_packets(3, 0x66))
        self.assertEqual(hits, {"redirect": 1, "stream": 1})
        gate.set()

    def test_reconnect_increments_era_signals_ended_era_and_backs_off_short_conn(self):
        calls = []
        hold = threading.Event()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                calls.append(time.monotonic())
                n = len(calls)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    self.wfile.write(ts_packets(3, 0x10 + n))
                    self.wfile.flush()
                    if n >= 2:
                        hold.wait(timeout=5)
                except OSError:
                    pass

        base = self._start_server(H)
        # retry=(0, 0.25): since conn 1 closes immediately (< min_steady), fails increments to 1 -> 0.25 s backoff!
        ch = ingest.RawChannel(f"{base}/live.ts", "era00001", timeout=5.0,
                               retry=(0.0, 0.25), min_steady=10.0)
        self.addCleanup(lambda: ch.stop(wait=True))
        ch.attach("s1")
        ch.start()

        # First era arrives, then ended_era advances to 1 BEFORE era 2 arrives
        seen = []
        cursor = 0
        deadline = time.monotonic() + 3.0
        saw_ended_1 = False
        while time.monotonic() < deadline and len({e for _, e, _, _ in seen}) < 2:
            cursor, batch, ended, _, era_ended = ch.read_next(cursor, timeout=0.2, known_ended_era=1 if saw_ended_1 else 0)
            seen.extend(batch)
            if era_ended >= 1 and len({e for _, e, _, _ in seen}) == 1:
                saw_ended_1 = True
        self.assertEqual(len(calls), 2)
        self.assertGreaterEqual(calls[1] - calls[0], 0.2, "short connection must back off, not reconnect in 0 s")
        self.assertTrue(saw_ended_1, "ended_era must wake readers immediately when era 1 drops")

        # A new subscriber joining after era 2 started must NOT see era 1 chunks!
        fresh = ch.subscribe(back_seconds=None)
        _, fresh_batch, _, _, _ = ch.read_next(fresh, timeout=0.5)
        self.assertTrue(fresh_batch)
        self.assertTrue(all(e == 2 for _, e, _, _ in fresh_batch))
        hold.set()

    def test_ring_byte_cap_overruns_slow_subscriber_with_skipped_flag(self):
        ch = ingest.RawChannel("http://127.0.0.1:1/unused", "cap00001", max_bytes=188 * 10, ring_seconds=60.0)
        for i in range(6):
            ch._push(1, ts_packets(4, i))
        self.assertLessEqual(ch.ring_bytes, 188 * 10)
        # Fast reader at latest sees no skip
        fast_c = ch.subscribe(back_seconds=0)
        _, fast_batch, _, fast_skipped, _ = ch.read_next(fast_c, timeout=0.1)
        self.assertFalse(fast_skipped)
        self.assertEqual(len(fast_batch), 1)
        # Slow reader still at cursor 0 gets skipped=True and jumps to oldest retained chunk
        nxt, slow_batch, ended, slow_skipped, _ = ch.read_next(0, timeout=0.1)
        self.assertTrue(slow_skipped)
        self.assertFalse(ended)
        self.assertGreater(slow_batch[0][0], 0)
        self.assertEqual(nxt, ch.seq)

    def test_stop_unblocks_active_body_read_and_fires_on_stop_after_close(self):
        # Reproduces the http.client close-delimited socket transfer bug (conn.sock becomes None
        # after getresponse(), so stop() must shut down the socket owned by HTTPResponse).
        release = threading.Event()
        events = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    self.wfile.write(ts_packets(3, 0x77))
                    self.wfile.flush()
                    release.wait(timeout=10)
                except OSError:
                    pass

        base = self._start_server(H)
        ch = ingest.RawChannel(
            f"{base}/hang.ts", "stop0001", timeout=10.0,
            on_stop=lambda c: events.append(("on_stop", c._thread.is_alive())),
        )
        ch.attach("s1")
        ch.start()
        # Wait until bytes are ACTUALLY in the ring, proving the reader is inside body read1()!
        got = ch.wait_bytes(3 * 188, timeout=3.0)
        self.assertEqual(len(got), 3 * 188)

        t0 = time.monotonic()
        ch.stop(wait=True)
        elapsed = time.monotonic() - t0
        release.set()

        self.assertFalse(ch._thread.is_alive(), "reader thread must exit promptly after stop()")
        self.assertLess(elapsed, 1.5)
        self.assertEqual(len(events), 1)
        # Once stopped, read_next reports ended=True so callers never spin
        _, batch, ended, _, _ = ch.read_next(ch.seq, timeout=0.1)
        self.assertEqual(batch, [])
        self.assertTrue(ended)

    def test_idle_linger_and_dead_channel_give_up(self):
        # 1. Dead 404 channel stops immediately instead of retrying forever
        hits_404 = {"n": 0}

        class H404(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                hits_404["n"] += 1
                self.send_response(404)
                self.end_headers()

        base404 = self._start_server(H404)
        stopped_404 = threading.Event()
        ch404 = ingest.RawChannel(f"{base404}/dead.ts", "dead0001", timeout=2.0, retry=(0.05, 0.05),
                                  on_stop=lambda _: stopped_404.set())
        ch404.attach("s1")
        ch404.start()
        self.assertTrue(stopped_404.wait(timeout=2.0))
        self.assertTrue(ch404.failed)
        self.assertEqual(hits_404["n"], 1, "404 channel must stop after 1 try, not loop")

        # 2. Active channel auto-stops after linger when last subscriber detaches
        stop_srv = threading.Event()

        class HLive(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                try:
                    while not stop_srv.is_set():
                        self.wfile.write(ts_packets(3, 0x33))
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

        baselive = self._start_server(HLive)
        stopped_live = threading.Event()
        ch = ingest.RawChannel(f"{baselive}/live.ts", "ling0001", timeout=5.0, linger=0.25,
                               on_stop=lambda _: stopped_live.set())
        ch.attach("s1")
        ch.start()
        self.assertEqual(len(ch.wait_bytes(3 * 188, timeout=2.0)), 3 * 188)
        ch.detach("s1")
        self.assertTrue(stopped_live.wait(timeout=2.0), "idle channel must stop after linger")
        stop_srv.set()

    def test_hls_master_playlist_fallback_streams_single_rendition(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        # Generate two distinct renditions (2 segments each)
        for name, freq, res in [("a1.ts", 440, "160x120"), ("a2.ts", 440, "160x120"),
                                ("b1.ts", 880, "320x240"), ("b2.ts", 880, "320x240")]:
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c=black:s={res}:r=25:d=1",
                "-f", "lavfi", "-i", f"sine=f={freq}:d=1",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                "-f", "mpegts", os.path.join(d, name),
            ], check=True)
        with open(os.path.join(d, "v1.m3u8"), "w") as f:
            f.write("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:1.0,\na1.ts\n#EXTINF:1.0,\na2.ts\n#EXT-X-ENDLIST\n")
        with open(os.path.join(d, "v2.m3u8"), "w") as f:
            f.write("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:1.0,\nb1.ts\n#EXTINF:1.0,\nb2.ts\n#EXT-X-ENDLIST\n")
        with open(os.path.join(d, "master.m3u8"), "w") as f:
            f.write("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000\nv1.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=2000000\nv2.m3u8\n")

        requested = []

        class HHls(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                name = self.path.lstrip("/")
                requested.append(name)
                p = os.path.join(d, name)
                if not os.path.exists(p):
                    self.send_response(404)
                    self.end_headers()
                    return
                with open(p, "rb") as fh:
                    body = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else "video/mp2t")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        base = self._start_server(HHls)
        ch = ingest.RawChannel(f"{base}/master.m3u8", "hls00001", timeout=5.0, retry=(10.0,))
        self.addCleanup(lambda: ch.stop(wait=True))
        ch.attach("s1")
        ch.start()

        buf = ch.wait_bytes(188 * 20, timeout=5.0)
        self.assertGreaterEqual(len(buf), 188 * 20)
        self.assertEqual(buf[0], 0x47)
        self.assertEqual(buf[188], 0x47)
        # Wait briefly for segment 2 to be fetched and assert ONLY rendition 1's second segment was pulled
        time.sleep(0.3)
        ch.stop(wait=True)
        self.assertIn("a2.ts", requested)
        self.assertNotIn("b2.ts", requested, "master playlist fallback must not download every rendition")


class RawChannelE2ETests(unittest.TestCase):
    """End-to-end tests with real ffmpeg/ffprobe against remux Handler:
    cold /probe + two incompatible /hls/start viewers + forced reconnect + discontinuity + linger/reap,
    and VOD MP4 /probe staying on ffprobe(url) without touching RawChannel."""

    def setUp(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe required")
        os.environ.setdefault("VIDEO_ENCODER", "x264")
        os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
        import server as srv_mod
        self.server = srv_mod
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

        # Build a 4-second real H.264+AAC MPEG-TS clip (keyframes every 1 s) and a 2-second MP4 VOD clip.
        self.ts_path = os.path.join(self.tmp, "live.ts")
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=4",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-keyint_min", "25",
            "-c:a", "aac", "-b:a", "96k",
            "-f", "mpegts", self.ts_path,
        ], check=True)
        with open(self.ts_path, "rb") as f:
            self.ts_bytes = f.read()

        self.mp4_path = os.path.join(self.tmp, "movie.mp4")
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
            "-movflags", "+faststart", self.mp4_path,
        ], check=True)
        with open(self.mp4_path, "rb") as f:
            self.mp4_bytes = f.read()

        # Start remux HTTP server on ephemeral port
        self.httpd = srv_mod.ThreadingHTTPServer(("127.0.0.1", 0), srv_mod.Handler)
        self.remux_base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.httpd.server_close)

        self._old_auth = srv_mod.AUTH
        self._old_hosts = srv_mod.ALLOWED_HOSTS
        self._old_retry = srv_mod.LIVE_RETRY
        self._old_wait = srv_mod.LIVE_WAIT
        self._old_hold = srv_mod.LIVE_HOLD
        self._old_probe_min = srv_mod.LIVE_PROBE_MIN
        self._old_probe_bytes = srv_mod.LIVE_PROBE_BYTES
        srv_mod.AUTH = "none"
        srv_mod.ALLOWED_HOSTS = {"127.0.0.1"}
        srv_mod.LIVE_RETRY = (0.05, 0.1)
        srv_mod.LIVE_WAIT = 0.5
        srv_mod.LIVE_HOLD = 0.5
        srv_mod.LIVE_PROBE_MIN = 32 * 1024
        srv_mod.LIVE_PROBE_BYTES = min(len(self.ts_bytes), 256 * 1024)

    def tearDown(self):
        srv = self.server
        for s in list(srv._sessions.values()):
            srv.retire(s)
        srv._sessions.clear()
        srv.reap_idle_feeds(force=True)
        srv._probe_cache.clear()
        srv.AUTH = self._old_auth
        srv.ALLOWED_HOSTS = self._old_hosts
        srv.LIVE_RETRY = self._old_retry
        srv.LIVE_WAIT = self._old_wait
        srv.LIVE_HOLD = self._old_hold
        srv.LIVE_PROBE_MIN = self._old_probe_min
        srv.LIVE_PROBE_BYTES = self._old_probe_bytes

    def slots_free(self, msg=None):
        """No slot is held. The server lets one go just after its answer is out: give it a moment."""
        deadline = time.monotonic() + 2
        while self.server._direct_slots and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.server._direct_slots), 0, msg)

    def test_cold_probe_two_incompatible_viewers_reconnect_discontinuity_and_vod_probe(self):
        import json
        import urllib.parse
        import urllib.request

        ts_bytes = self.ts_bytes
        mp4_bytes = self.mp4_bytes
        live_conns = []
        cut_first = threading.Event()
        stop_provider = threading.Event()

        class FakeProvider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if "/play/movie/" in self.path:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(mp4_bytes)))
                    self.end_headers()
                    try:
                        self.wfile.write(mp4_bytes)
                    except OSError:
                        pass
                    return
                if "/play/live/" in self.path:
                    conn_id = len(live_conns) + 1
                    live_conns.append(conn_id)
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.end_headers()
                    try:
                        self.wfile.write(ts_bytes)
                        self.wfile.flush()
                        if conn_id == 1:
                            # Hold connection 1 open until the test forces a disconnect
                            cut_first.wait(timeout=15)
                        else:
                            # Connection 2 (era 2): send fresh burst and hold until test ends
                            stop_provider.wait(timeout=15)
                    except OSError:
                        pass
                    return
                self.send_response(404)
                self.end_headers()

        prov = _FakeProvider(("127.0.0.1", 0), FakeProvider)
        threading.Thread(target=prov.serve_forever, daemon=True).start()
        self.addCleanup(prov.shutdown)
        self.addCleanup(prov.server_close)
        prov_base = f"http://127.0.0.1:{prov.server_address[1]}"

        # 1. VOD /probe must stay on ffprobe(url), return real duration > 0, and create 0 RawChannels
        vod_url = f"{prov_base}/idx/play/movie/m1?p=u1.sig"
        with urllib.request.urlopen(f"{self.remux_base}/probe?{urllib.parse.urlencode({'src': vod_url})}") as r:
            self.assertEqual(r.status, 200)
            vod_info = json.load(r)
        self.assertGreater(vod_info["duration"], 1.0)
        self.assertEqual(len(self.server._raw_channels), 0)

        # 2. Cold live /probe opens ONE RawChannel connection and probes from its ring buffer
        live_url = f"{prov_base}/idx/play/live/panthers?p=u1.sig"
        with urllib.request.urlopen(f"{self.remux_base}/probe?{urllib.parse.urlencode({'src': live_url, 'hevc': '1'})}") as r:
            self.assertEqual(r.status, 200)
            live_info = json.load(r)
        self.assertEqual(live_info["duration"], 0.0)
        self.assertEqual(live_info["video"]["codec"], "h264")
        self.assertEqual(live_info["audio"][0]["codec"], "aac")
        self.assertEqual(len(live_conns), 1, "cold live /probe must open exactly 1 upstream connection")

        # 3. Viewer 1 (normal HLS copy) adopts the warm RawChannel — STILL 1 upstream connection
        q1 = urllib.parse.urlencode({"src": live_url, "sid": "viewer0001", "hevc": "1", "fill": "2"})
        with urllib.request.urlopen(f"{self.remux_base}/hls/start?{q1}") as r:
            self.assertEqual(r.status, 200)
            r1 = json.load(r)
        self.assertTrue(r1["live"])
        self.assertEqual(len(live_conns), 1, "viewer 1 must adopt warm RawChannel from /probe")

        # 4. Viewer 2 joins the SAME channel with INCOMPATIBLE output (fx=voice -> separate LiveFeed assembler)
        q2 = urllib.parse.urlencode({"src": live_url, "sid": "viewer0002", "hevc": "1", "fill": "2", "fx": "voice"})
        with urllib.request.urlopen(f"{self.remux_base}/hls/start?{q2}") as r:
            self.assertEqual(r.status, 200)
            r2 = json.load(r)
        self.assertTrue(r2["live"])
        self.assertEqual(len(live_conns), 1, "incompatible viewer 2 must share the SAME RawChannel, zero second connection!")
        with self.server._feeds_lock:
            self.assertEqual(len(self.server._feeds), 2, "incompatible viewers should have 2 local assemblers")
            self.assertEqual(len(self.server._raw_channels), 1, "but only 1 shared RawChannel")
        with self.server._sessions_lock:
            self.assertEqual(self.server.active_count(), 1, "both assemblers sharing 1 RawChannel count as 1 upstream stream")
        self.assertEqual(len(self.server.active_leases()), 1, "only 1 feed-<fid> lease for both assemblers")

        # 5. Force upstream disconnect -> RawChannel reconnects as era 2 -> BOTH viewers emit
        # an exact #EXT-X-DISCONTINUITY tag followed by a real post-reconnect video segment.
        cut_first.set()
        deadline = time.monotonic() + 10.0
        got_disc = {1: False, 2: False}
        while time.monotonic() < deadline and not all(got_disc.values()):
            for idx, sid in ((1, "viewer0001"), (2, "viewer0002")):
                if got_disc[idx]:
                    continue
                try:
                    with urllib.request.urlopen(f"{self.remux_base}/hls/{sid}/index.m3u8") as r:
                        lines = [l.strip() for l in r.read().decode().splitlines()]
                    if "#EXT-X-DISCONTINUITY" in lines:
                        d_idx = lines.index("#EXT-X-DISCONTINUITY")
                        after = [l for l in lines[d_idx + 1:] if l.endswith(".ts")]
                        if after and any(seg.startswith("seg") for seg in after):
                            got_disc[idx] = True
                except Exception:
                    pass
            if not all(got_disc.values()):
                time.sleep(0.2)
        self.assertTrue(got_disc[1], "viewer 1 playlist must emit #EXT-X-DISCONTINUITY followed by era-2 media")
        self.assertTrue(got_disc[2], "viewer 2 playlist must emit #EXT-X-DISCONTINUITY followed by era-2 media")
        self.assertEqual(len(live_conns), 2, "reconnect must open era 2 once, shared by both viewers")

        # 6. Stop both viewers + reap -> RawChannel stops cleanly and releases its lease
        for sid in ("viewer0001", "viewer0002"):
            with urllib.request.urlopen(f"{self.remux_base}/hls/stop?sid={sid}") as r:
                self.assertEqual(r.status, 200)
        self.server.reap_idle_feeds()
        self.assertEqual(len(self.server._raw_channels), 0)
        self.assertEqual(self.server.active_leases(), [])
        stop_provider.set()

    def test_pipe_run_drains_final_chunk_of_era_before_closing_stdin(self):
        # Regression test for the era-drain race: if the fetcher pushes the final chunk B of era 1
        # AND marks ended_era = 1 while _pipe_run is writing chunk A, run 0 MUST drain B before
        # closing stdin instead of stranding B for run 1.
        srv = self.server
        raw = ingest.RawChannel("http://unused", "drain001")
        raw._push(1, b"A" * 188)

        written = []
        closed = threading.Event()

        class FakeStdin:
            def write(self, data):
                written.append(data)
                if len(written) == 1:
                    # Simulate fetcher pushing final chunk of era 1 and marking era 1 ended mid-write!
                    raw._push(1, b"B" * 188)
                    with raw.lock:
                        raw.ended_era = 1
                        raw.cv.notify_all()

            def flush(self):
                pass

            def close(self):
                closed.set()

        class FakeProc:
            def __init__(self):
                self.stdin = FakeStdin()

            def poll(self):
                return None

        feed = srv.LiveFeed(("http", "h", "/play/live/x", ()), lambda k, d: [], "copy", False, 0, "copy",
                            True, "", None, base_dir=self.tmp, raw=raw)
        feed.k = 0
        feed._pipe_run(0, FakeProc(), 0)
        self.assertTrue(closed.is_set())
        self.assertEqual(written, [b"A" * 188, b"B" * 188], "run 0 must drain final chunk of era 1 before closing")
        self.assertEqual(feed._raw_cursor, 2)

    def test_max_sessions_admission_on_probe_and_same_sid_channel_switch(self):
        import urllib.error
        import urllib.parse
        import urllib.request

        ts_bytes = self.ts_bytes
        stop_provider = threading.Event()
        conn_lock = threading.Lock()
        open_conns = [0]
        peak_conns = [0]

        class FakeProvider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                with conn_lock:
                    open_conns[0] += 1
                    peak_conns[0] = max(peak_conns[0], open_conns[0])
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    self.wfile.write(ts_bytes)
                    self.wfile.flush()
                    # Poll socket closure so server-side close is reflected as soon as RawChannel stops.
                    self.connection.settimeout(0.05)
                    while not stop_provider.is_set():
                        try:
                            if self.connection.recv(1) == b"":
                                break
                        except TimeoutError:
                            continue
                        except OSError:
                            break
                except OSError:
                    pass
                finally:
                    with conn_lock:
                        open_conns[0] -= 1

        prov = _FakeProvider(("127.0.0.1", 0), FakeProvider)
        threading.Thread(target=prov.serve_forever, daemon=True).start()
        self.addCleanup(prov.shutdown)
        self.addCleanup(prov.server_close)
        prov_base = f"http://127.0.0.1:{prov.server_address[1]}"

        old_max = self.server.MAX_SESSIONS
        self.server.MAX_SESSIONS = 1
        self.addCleanup(setattr, self.server, "MAX_SESSIONS", old_max)

        ch_a = f"{prov_base}/idx/play/live/chanA?p=u1.sig"
        ch_b = f"{prov_base}/idx/play/live/chanB?p=u1.sig"

        # Start channel A on sid "user0001" -> fills the single slot
        q_a = urllib.parse.urlencode({"src": ch_a, "sid": "user0001", "hevc": "1", "fill": "2"})
        with urllib.request.urlopen(f"{self.remux_base}/hls/start?{q_a}") as r:
            self.assertEqual(r.status, 200)

        # Cold /probe on a different channel B must be rejected with 429 (not leak a 2nd RawChannel)
        with self.assertRaises(urllib.error.HTTPError) as e_probe:
            urllib.request.urlopen(f"{self.remux_base}/probe?{urllib.parse.urlencode({'src': ch_b})}")
        self.assertEqual(e_probe.exception.code, 429)
        self.assertEqual(len(self.server._raw_channels), 1)

        # Starting channel B on a DIFFERENT sid must also be rejected with 429
        q_b_other = urllib.parse.urlencode({"src": ch_b, "sid": "user0002", "hevc": "1", "fill": "2"})
        with self.assertRaises(urllib.error.HTTPError) as e_other:
            urllib.request.urlopen(f"{self.remux_base}/hls/start?{q_b_other}")
        self.assertEqual(e_other.exception.code, 429)

        # Switching to channel B on the SAME sid ("user0001") MUST succeed (replaces own slot),
        # close channel A BEFORE opening channel B (peak open provider connections == 1),
        # and leave only 1 active RawChannel!
        q_b_same = urllib.parse.urlencode({"src": ch_b, "sid": "user0001", "hevc": "1", "fill": "2"})
        with urllib.request.urlopen(f"{self.remux_base}/hls/start?{q_b_same}") as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(len(self.server._raw_channels), 1, "switching channels must reap the old channel's RawChannel")
        self.assertEqual(peak_conns[0], 1, "same-sid switch must close channel A before opening channel B")
        stop_provider.set()

    def test_concurrent_direct_live_streams_respect_max_sessions_before_probe(self):
        import urllib.error
        import urllib.parse
        import urllib.request

        probing = threading.Event()
        release = threading.Event()
        seen_probes = []

        def slow_ffprobe(url, raw=False):
            seen_probes.append(url)
            probing.set()
            release.wait(timeout=5)
            raise self.server.ProbeError("fake end")

        old_max = self.server.MAX_SESSIONS
        self.server.MAX_SESSIONS = 1
        self.addCleanup(setattr, self.server, "MAX_SESSIONS", old_max)

        results = []

        def hit(sid, name):
            q = urllib.parse.urlencode({"src": f"http://127.0.0.1:9193/idx/play/live/{name}?p=u1.sig", "sid": sid})
            try:
                urllib.request.urlopen(f"{self.remux_base}/stream?{q}")
                results.append(200)
            except urllib.error.HTTPError as e:
                results.append(e.code)

        from unittest import mock
        with mock.patch.object(self.server, "ffprobe", slow_ffprobe):
            t1 = threading.Thread(target=hit, args=("direct0001", "chan1"))
            t1.start()
            self.assertTrue(probing.wait(timeout=2.0))
            hit("direct0002", "chan2")
            release.set()
            t1.join(timeout=3.0)

        self.assertEqual(len(seen_probes), 1, "second concurrent /stream must be rejected with 429 before calling ffprobe")
        self.assertIn(429, results)
        self.slots_free()

    def test_direct_slot_released_on_unexpected_probe_error_and_blocks_file_relay(self):
        import http.client
        import urllib.error
        import urllib.parse
        import urllib.request
        from unittest import mock

        old_max = self.server.MAX_SESSIONS
        self.server.MAX_SESSIONS = 1
        self.addCleanup(setattr, self.server, "MAX_SESSIONS", old_max)

        # 1. Unexpected OSError inside fill=0 live ffprobe must NOT leak _direct_slots
        q_boom = urllib.parse.urlencode({"src": "http://127.0.0.1:9193/idx/play/live/boom?p=u1.sig",
                                         "sid": "boom00001", "fill": "0"})
        with mock.patch.object(self.server, "ffprobe", side_effect=OSError("spawn failed")):
            try:
                urllib.request.urlopen(f"{self.remux_base}/hls/start?{q_boom}")
            except Exception:
                pass
        self.slots_free("unexpected probe error must release reserved slot")

        # 2. While /stream holds the only slot in ffprobe, /file must return 429 before opening upstream
        probing = threading.Event()
        release = threading.Event()

        def slow_probe(url, raw=False):
            probing.set()
            release.wait(timeout=5)
            raise self.server.ProbeError("done")

        def hit_stream():
            q = urllib.parse.urlencode({"src": "http://127.0.0.1:9193/idx/play/live/hold?p=u1.sig", "sid": "hold00001"})
            try:
                urllib.request.urlopen(f"{self.remux_base}/stream?{q}")
            except Exception:
                pass

        opened = []
        status = None
        with mock.patch.object(self.server, "ffprobe", slow_probe):
            t = threading.Thread(target=hit_stream)
            t.start()
            try:
                self.assertTrue(probing.wait(timeout=2.0))
                qf = urllib.parse.urlencode({"src": "http://127.0.0.1:9193/idx/play/movie/m1?p=u1.sig", "sid": "file00001"})
                with mock.patch.object(self.server.urllib.request, "urlopen", side_effect=lambda *a, **k: opened.append(a)):
                    conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
                    try:
                        conn.request("GET", f"/file?{qf}")
                        resp = conn.getresponse()
                        status = resp.status
                        resp.read()
                    finally:
                        conn.close()
            finally:
                release.set()
                t.join(timeout=3.0)
        self.assertEqual(status, 429)
        self.assertEqual(opened, [], "/file must reject with 429 before opening upstream while slot is reserved")
        self.slots_free()

        # 3. Cold VOD /hls/start must return 429 with ZERO provider requests (no ffprobe/index/ensure) while slot is held
        vod_hits = []

        class CountingVodProvider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                vod_hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(self.server._mp4)))
                self.end_headers()
                self.wfile.write(self.server._mp4)

        vod_srv = _FakeProvider(("127.0.0.1", 0), CountingVodProvider)
        vod_srv._mp4 = self.mp4_bytes
        threading.Thread(target=vod_srv.serve_forever, daemon=True).start()
        self.addCleanup(vod_srv.shutdown)
        self.addCleanup(vod_srv.server_close)
        vod_base = f"http://127.0.0.1:{vod_srv.server_address[1]}"

        with self.server._feeds_lock:
            self.server._direct_slots.add("test-held-slot")
        try:
            for label, path_q in (
                ("cold VOD /hls/start", "/hls/start?" + urllib.parse.urlencode({"src": f"{vod_base}/idx/play/movie/m2?p=u1.sig", "sid": "vodhold01"})),
                ("cold party /hls/start", "/hls/start?" + urllib.parse.urlencode({"src": f"{vod_base}/idx/play/movie/m3?p=u1.sig", "sid": "party", "party": "room12345678"})),
                ("cold movie /stream", "/stream?" + urllib.parse.urlencode({"src": f"{vod_base}/idx/play/movie/m4?p=u1.sig", "sid": "strmhold1"})),
            ):
                with self.assertRaises(urllib.error.HTTPError, msg=label) as ev:
                    urllib.request.urlopen(f"{self.remux_base}{path_q}")
                self.assertEqual(ev.exception.code, 429, label)
            self.assertEqual(vod_hits, [], "cold VOD / party / movie stream must reject with 429 before opening provider")
        finally:
            self.server.release_direct_slot("test-held-slot")

        # 4. Concurrent cold watch-party join at MAX_SESSIONS=1 while viewer 1 is inside ffprobe:
        # both viewers must receive 200 with the same playlist from ONE upstream probe.
        import json
        p_in_probe = threading.Event()
        p_release = threading.Event()
        p_probes = []
        vod_info = {"video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p"}, "start_time": 0.0,
                    "duration": 60.0, "container": "mov,mp4",
                    "audio": [{"stream": 1, "index": 0, "codec": "aac", "channels": 2, "default": True}],
                    "subtitles": []}

        def paused_party_probe(url, raw=False):
            p_probes.append(url)
            p_in_probe.set()
            p_release.wait(timeout=5)
            return dict(vod_info)

        party_answers = []

        def join_party():
            qp = urllib.parse.urlencode({
                "src": f"{vod_base}/idx/play/movie/party1?p=u1.sig",
                "sid": "party", "party": "roomconcurrent1",
            })
            with urllib.request.urlopen(f"{self.remux_base}/hls/start?{qp}") as r:
                party_answers.append((r.status, json.load(r)))

        with mock.patch.object(self.server, "ffprobe", paused_party_probe), \
             mock.patch.object(self.server, "keyframe_index", return_value=[0.0, 2.0, 4.0]), \
             mock.patch.object(self.server.VodHls, "ensure", lambda s, j: None):
            t1 = threading.Thread(target=join_party)
            t2 = threading.Thread(target=join_party)
            t1.start()
            self.assertTrue(p_in_probe.wait(timeout=2.0))
            t2.start()
            time.sleep(0.1)  # ensure viewer 2 is waiting on _party_lock while viewer 1 is inside ffprobe
            p_release.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

        self.assertEqual(len(p_probes), 1, "concurrent cold watch-party joins must share 1 upstream probe")
        self.assertEqual(len(party_answers), 2)
        self.assertEqual(party_answers[0][0], 200)
        self.assertEqual(party_answers[1][0], 200)
        self.assertTrue(party_answers[0][1].get("playlist"))
        self.assertEqual(party_answers[0][1]["playlist"], party_answers[1][1].get("playlist"))

    def test_nudge_stalled_reconnects_once_with_cooldown_and_peer_guard(self):
        """A wedged upstream that keeps trickling bytes is nudged at most once per era/cooldown,
        and never while a healthy sibling LiveFeed on the same RawChannel is still making segments."""
        ts_pkt = b"\x47" + b"\x00" * 187
        hits = []
        stop_srv = threading.Event()

        class TrickleProvider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                hits.append(time.monotonic())
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    while not stop_srv.is_set():
                        self.wfile.write(ts_pkt * 8)
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

        prov = _FakeProvider(("127.0.0.1", 0), TrickleProvider)
        threading.Thread(target=prov.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (stop_srv.set(), prov.shutdown(), prov.server_close()))
        url = f"http://127.0.0.1:{prov.server_address[1]}/live.ts"

        logs = []
        ch = ingest.RawChannel(url, "nudge01", timeout=5.0, retry=(0,), min_steady=0.0,
                               log_fn=logs.append)
        ch.attach("holder")
        ch.start()
        self.addCleanup(lambda: ch.stop(wait=True))

        # Wait for era 1 to start receiving bytes.
        deadline = time.monotonic() + 3.0
        while ch.era < 1 or ch.total_bytes == 0:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

        # Wrong era is ignored; matching era drops era 1 once and reconnects to era 2.
        self.assertFalse(ch.nudge_stalled(99, reason="wrong era", cooldown=60.0))
        self.assertTrue(ch.nudge_stalled(1, reason="no playable video for 30 s", cooldown=60.0))
        # Second nudge on same era or within cooldown is rejected (cannot tight-loop).
        self.assertFalse(ch.nudge_stalled(1, reason="repeat", cooldown=60.0))

        deadline = time.monotonic() + 3.0
        while ch.era < 2:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.assertFalse(ch.nudge_stalled(2, reason="within cooldown", cooldown=60.0))
        self.assertEqual(len(hits), 2)
        self.assertTrue(any("no playable video for 30 s" in m for m in logs), logs)

        # Sibling LiveFeed guard: a stalled feed must NOT nudge while a peer feed is healthy.
        f_stalled = self.server.LiveFeed(("http", "h", "/live/x", ()), lambda k, d: [], "copy", False,
                                         0, "copy", True, "", None, base_dir=self.tmp, raw=ch)
        f_healthy = self.server.LiveFeed(("http", "h", "/live/x", ()), lambda k, d: [], "copy", False,
                                         0, "copy", True, "", None, base_dir=self.tmp, raw=ch)
        f_stalled.seq = f_healthy.seq = 5
        f_stalled.last_seg_at = time.time() - 60.0
        f_healthy.last_seg_at = time.time()
        ch.attach(f_stalled)
        ch.attach(f_healthy)
        ch._last_nudge = 0.0  # clear cooldown to specifically test the sibling guard
        f_stalled._maybe_nudge_raw(ch, 60.0)
        self.assertEqual(ch.era, 2, "healthy sibling feed must block upstream nudge")


if __name__ == "__main__":
    unittest.main()
