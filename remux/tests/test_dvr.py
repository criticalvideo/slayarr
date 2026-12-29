"""Recordings (dvr.py): runs stitched into one playlist, restarts, what a player may fetch and for how
long, and the shared channel a recording and its viewers use.
Run: cd remux && python3 -m unittest discover -s tests -p test_dvr.py"""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import dvr  # noqa: E402
import ingest  # noqa: E402
import server  # noqa: E402

ID = "0123456789abcdef0123456789abcdef"
ID2 = "f" * 32
OWN = "owner.mac"  # the pass of whoever made the recording
INTERNAL = "app.mac"


def call(url, body=None, headers=None):
    """(status, body, headers) of a GET, or of a POST of body as JSON."""
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers or {}), timeout=40) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(), e.headers


def until(check, seconds=15.0, what="it never happened"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = check()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError(what)


def write(folder, name, text):
    with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
        f.write(text)


def fake_run(folder, k, durs, ext="ts", header=True):
    """Run k as ffmpeg leaves it: its list, and a file for each segment."""
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:2"]
    for i, dur in enumerate(durs):
        name = f"r{k}_{i:05d}.{ext}"
        write(folder, name, "x" * 100)
        lines += [f"#EXTINF:{dur:.6f},", name]
    if ext == "m4s" and header:
        write(folder, f"init{k}.mp4", "h" * 10)
    write(folder, f"r{k}.m3u8", "\n".join(lines) + "\n")


class Stitching(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        nothing = mock.Mock(side_effect=AssertionError("not for this"))
        self.recs = dvr.Recordings(self.root, *[nothing] * 6, lambda *a: None)
        self.dir = os.path.join(self.root, ID)
        os.makedirs(self.dir)

    def index(self):
        with open(os.path.join(self.dir, "index.m3u8"), encoding="utf-8") as f:
            return f.read().splitlines()

    def test_runs_become_one_event_playlist(self):
        runs = [(0, [(2.0, "r0_00000.ts"), (1.92, "r0_00001.ts")]), (2, [(8.2, "r2_00000.ts")])]
        got = dvr.stitch(runs, False).splitlines()
        self.assertEqual(got, ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:9", "#EXT-X-MEDIA-SEQUENCE:0",
                               "#EXT-X-PLAYLIST-TYPE:EVENT", "#EXT-X-INDEPENDENT-SEGMENTS",
                               "#EXTINF:2.000000,", "r0_00000.ts", "#EXTINF:1.920000,", "r0_00001.ts",
                               "#EXT-X-DISCONTINUITY", "#EXTINF:8.200000,", "r2_00000.ts"])
        self.assertEqual(dvr.stitch(runs, True).splitlines(), got + ["#EXT-X-ENDLIST"])

    def test_fmp4_runs_each_name_their_own_header(self):
        got = dvr.stitch([(0, [(4.0, "r0_00000.m4s")]), (1, [(4.0, "r1_00000.m4s")])], True).splitlines()
        self.assertEqual([x for x in got if "MAP" in x or "DISC" in x],
                         ['#EXT-X-MAP:URI="init0.mp4"', "#EXT-X-DISCONTINUITY", '#EXT-X-MAP:URI="init1.mp4"'])
        self.assertIn("#EXT-X-VERSION:7", got)
        self.assertIn("#EXT-X-TARGETDURATION:6", got)

    def test_a_run_stops_at_a_segment_of_impossible_length(self):
        fake_run(self.dir, 0, [2.0, 2.0, 94881.0, 2.0])
        self.assertEqual(dvr.read_run(self.dir, 0), ([(2.0, "r0_00000.ts"), (2.0, "r0_00001.ts")], False))

    def test_run_numbers_are_never_used_twice(self):
        fake_run(self.dir, 0, [2.0])
        write(self.dir, "r3_00000.ts.tmp", "half")
        write(self.dir, "init4.mp4", "h")
        self.assertEqual(dvr.next_run(self.dir), 5)
        self.assertEqual(dvr.next_run(tempfile.mkdtemp(dir=self.root)), 0)

    def test_stop_finishes_what_a_restart_cut_off(self):
        fake_run(self.dir, 0, [2.0, 2.0])
        fake_run(self.dir, 1, [1.5, 1.5])
        os.remove(os.path.join(self.dir, "r1_00001.ts"))  # listed, but it never reached the disk
        write(self.dir, "r1_00002.ts.tmp", "half")
        write(self.dir, "meta.json", json.dumps({"id": ID, "status": "recording", "growing": True, "vcodec": "h264", "fps": 50,
                                                 "src": "http://x/?p=secret"}))
        was = self.recs.status()["recordings"][ID]
        self.assertEqual((was["status"], was["growing"], was["segments"], was["duration"]), ("interrupted", False, 3, 5.5))
        got = self.recs.stop(ID)
        self.assertEqual((got["status"], got["growing"], got["duration"], got["vcodec"], got["fps"]), ("done", False, 5.5, "h264", 50))
        lines = self.index()
        self.assertEqual(lines[-1], "#EXT-X-ENDLIST")
        self.assertEqual(lines.count("#EXT-X-DISCONTINUITY"), 1)
        self.assertNotIn("r1_00001.ts", lines)
        self.assertFalse([n for n in os.listdir(self.dir) if n.endswith(".tmp")])
        with open(os.path.join(self.dir, "meta.json")) as f:
            self.assertNotIn("secret", f.read())
        status = self.recs.status()
        self.assertEqual(status["recordings"][ID]["status"], "done")
        self.assertEqual(status["used_bytes"], got["bytes"])
        self.assertEqual(self.recs.stop(ID), got, "stopping it again changes nothing")

    def test_stop_with_nothing_recorded(self):
        self.assertEqual(self.recs.stop(ID)["status"], "empty")
        self.assertEqual(self.recs.stop(ID2)["status"], "empty")
        self.assertFalse(os.path.exists(os.path.join(self.root, ID2)))

    def test_only_a_recording_id_is_ever_a_folder(self):
        for bad in ("..", "../" + ID, ID.upper(), ID + "\n", ID[:-1], ""):
            for ask in (self.recs.stop, self.recs.delete, self.recs.look):
                with self.assertRaises(ValueError):
                    ask(bad)
        self.recs.delete(ID)
        self.assertEqual(os.listdir(self.root), [])

    def test_a_failed_write_never_loses_a_run(self):
        """A full disk ends the run, and the next one doesn't write over its segments."""
        self.recs.probe = lambda raw, over: {"video": {"codec": "h264"}, "audio": []}
        self.recs.command = lambda info, k, d, kind: (["cat"], {"vcodec": "h264"})
        self.recs.watch = lambda rec, proc: proc.stderr.close()
        rec = dvr.Recorder(self.recs, ID, "", time.time() + 60, True)
        raw = ingest.RawChannel("http://unused", "full0001")
        raw._push(1, b"\x47" * 188)
        fake_run(self.dir, 0, [2.0])
        with mock.patch.object(dvr, "write_atomic", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                rec._run(raw)
        self.assertEqual((rec.k, rec.runs), (1, [(0, [(2.0, "r0_00000.ts")])]))


class StuckFfmpeg(unittest.TestCase):
    """A child that stops reading what it's fed, with more waiting for it than its pipe holds."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.raw = ingest.RawChannel("http://unused", "stuck001")
        for _ in range(40):
            self.raw._push(1, b"\x47" * 188 * 300)  # 2 MB
        self.procs = []

        def command(info, k, folder, kind):
            fake_run(folder, k, [2.0, 2.0])  # what it had made before it got stuck
            return ["sleep", "60"], {"vcodec": "h264", "fmp4": False}

        def watch(rec, proc):
            self.procs.append(proc)
            proc.stderr.close()

        self.recs = dvr.Recordings(self.root, lambda src, rec, new: self.raw, lambda raw, over: {"video": {"codec": "h264"}, "audio": []},
                                   command, watch, lambda *a: None, str, lambda *a: None)
        for name, value in (("END_WAIT", 0.3), ("RETRY", (0.05,))):
            self.addCleanup(setattr, dvr, name, getattr(dvr, name))
            setattr(dvr, name, value)

    def test_the_recording_still_ends_at_stop_at(self):
        """With nobody asking for it: no stop, no status."""
        end = time.time() + 1.5
        self.recs.start(ID, "", end)
        thread = self.recs.active[ID].thread
        thread.join(8)
        self.assertFalse(thread.is_alive(), "stuck along with ffmpeg")
        self.assertGreaterEqual(time.time(), end)
        self.assertEqual([p.poll() is None for p in self.procs], [False])
        self.assertEqual(self.recs.status()["recordings"][ID]["status"], "done")
        with open(os.path.join(self.root, ID, "index.m3u8")) as f:
            self.assertTrue(f.read().endswith("r0_00001.ts\n#EXT-X-ENDLIST\n"))

    def test_a_stuck_one_is_replaced(self):
        self.addCleanup(setattr, dvr, "STALL_RESTART", dvr.STALL_RESTART)
        dvr.STALL_RESTART = 0.5
        self.recs.start(ID, "", time.time() + 60)
        until(lambda: len(self.procs) >= 2, 8, "the first one was never given up on")
        self.assertIsNotNone(self.procs[0].poll())
        self.assertEqual(self.recs.stop(ID)["status"], "done")


class Command(unittest.TestCase):
    def cmd(self, codec, kind, acodec="aac", pix="yuv420p"):
        info = {"video": {"stream": 0, "codec": codec, "pix_fmt": pix, "width": 1920, "height": 1080, "fps": 50.0},
                "audio": [{"stream": 1, "index": 0, "codec": acodec, "channels": 6, "default": True}],
                "subtitles": [], "duration": 0.0}
        cmd, facts = server.dvr_command(info, 3, "/dvr/x", kind)
        return cmd, " ".join(cmd), facts

    def test_h264_is_copied_with_the_live_filters_and_every_segment_is_kept(self):
        cmd, line, facts = self.cmd("h264", "ts", "ac3")
        self.assertIn("-c:v copy -bsf:v filter_units=remove_types=9,dump_extra=freq=keyframe", line)
        self.assertIn("-c:a aac", line)
        self.assertEqual(cmd[cmd.index("-hls_list_size") + 1], "0")
        self.assertNotIn("delete_segments", line)
        self.assertEqual(cmd[-1], "/dvr/x/r3.m3u8")
        self.assertEqual(facts, {"fmp4": False, "vcodec": "h264", "width": 1920, "height": 1080, "fps": 50.0,
                                 "acodec": "aac", "channels": 2})

    def test_hevc_goes_in_fmp4(self):
        _, line, facts = self.cmd("hevc", "fmp4")
        self.assertIn("-tag:v hvc1", line)
        self.assertIn("-bsf:a aac_adtstoasc", line)
        self.assertIn("-hls_fmp4_init_filename init3.mp4", line)
        self.assertNotIn("filter_units", line)
        self.assertIn("-hls_segment_options movflags=+frag_discont:use_editlist=0:avoid_negative_ts=disabled", line)
        self.assertEqual((facts["fmp4"], facts["acodec"], facts["channels"]), (True, "aac", 6))

    def test_nothing_is_ever_re_encoded(self):
        for codec, pix in (("mpeg2video", "yuv420p"), ("h264", "yuv420p10le")):
            _, line, _ = self.cmd(codec, "ts", pix=pix)
            self.assertIn("-c:v copy", line)
            self.assertNotIn("libx264", line)
        self.assertNotIn("filter_units", self.cmd("mpeg2video", "ts")[1])


class SharedChannel(unittest.TestCase):
    """A recording on the same RawChannel as viewers."""

    def setUp(self):
        for name in ("INDEXER_URL", "UPSTREAM_ROUTES", "MAX_SESSIONS"):
            self.addCleanup(setattr, server, name, getattr(server, name))
        server.UPSTREAM_ROUTES = [("/idx/", "http://127.0.0.1:9193")]
        server.INDEXER_URL = "http://127.0.0.1:9193/idx"
        self.addCleanup(server._raw_channels.clear)
        self.addCleanup(server._sessions.clear)
        self.src = f"http://127.0.0.1:9193/idx/play/live/e1?p={INTERNAL}"
        patcher = mock.patch.object(server, "drop_lease")
        self.drop = patcher.start()
        self.addCleanup(patcher.stop)

    def channel(self, url="http://127.0.0.1:9193/idx/play/live/e1?p=u1.99.mac"):
        ch = ingest.RawChannel(server.with_lease(url, "feed-aa"), "aa", source_key=server.live_source_key(url))
        server._raw_channels[ch.source_key] = ch
        return ch

    def recorder(self):
        return dvr.Recorder(server.recordings, ID, self.src, time.time() + 60, True)

    def viewer(self, sid, ch):
        s = server.Session(sid, None, None)
        s.fill = mock.Mock(stopped=False, feed=mock.Mock(raw=ch))
        server._sessions[sid] = s
        return s

    def test_joining_a_viewers_channel_leaves_it_with_the_lasting_pass(self):
        ch = self.channel()
        ch.attach("viewer")
        self.assertIs(server.dvr_join(self.src, self.recorder(), False), ch)
        q = parse_qs(urlsplit(ch.url).query)
        self.assertEqual((q["p"], q["lease"]), ([INTERNAL], ["feed-aa"]))

    def test_the_link_is_written_and_read_under_the_lock(self):
        ch = self.channel()
        done = []
        for ask in (lambda: ch.upgrade_url(self.src), ch._open_stream, ch._stream_hls_ffmpeg):
            ch.ffmpeg = "true"
            with ch.lock, mock.patch.object(ingest.http.client.HTTPConnection, "connect", side_effect=OSError):
                def run():
                    try:
                        ask()
                    except OSError:
                        pass
                    done.append(1)
                t = threading.Thread(target=run, daemon=True)
                n = len(done)
                t.start()
                t.join(0.2)
                self.assertEqual(len(done), n, "went ahead without the lock")
                ch.lock.release()
                t.join(5)
                ch.lock.acquire()
                self.assertEqual(len(done), n + 1)

    def test_new_false_never_opens_a_channel(self):
        with mock.patch.object(ingest.RawChannel, "start", side_effect=AssertionError("opened one")):
            with self.assertRaises(LookupError):
                server.dvr_join(self.src, self.recorder(), False)
        self.assertEqual(server._raw_channels, {})

    def test_a_viewer_leaving_a_recorded_channel_frees_no_connection(self):
        ch = self.channel()
        self.viewer("v1", ch)
        self.assertEqual(server._upstream_count_locked(), 1)
        self.assertEqual(server._upstream_count_locked(exclude_sid="v1"), 0)
        ch.attach(self.recorder())
        self.assertEqual(server._upstream_count_locked(exclude_sid="v1"), 1)
        server.MAX_SESSIONS = 1
        with self.assertRaises(server.TooManyStreamsError):
            server.get_or_start_raw(self.src.replace("e1", "e2"), "x", check_limit=True, exclude_sid="v1")

    def test_only_who_frees_a_connection_is_ended_for_one(self):
        ch = self.channel()
        a, b = self.viewer("a", ch), self.viewer("b", ch)
        a.hls_dir = b.hls_dir = "/nowhere"
        a.last = 0
        self.assertEqual(server._evictable_locked(), [], "b is still watching that channel")
        b.last = 0
        self.assertEqual({s.sid for s in server._evictable_locked()}, {"a", "b"})
        rec = self.recorder()
        ch.attach(rec)
        self.assertEqual(server._evictable_locked(), [], "it's being recorded")
        ch.subscribers.discard(rec)
        ch.attach("start-c")
        self.assertEqual(server._evictable_locked(), [], "someone's just tuning in to it")
        other = self.viewer("d", self.channel("http://127.0.0.1:9193/idx/play/live/e2?p=u1.mac"))
        other.hls_dir, other.last = "/nowhere", 1
        self.assertEqual(server._evictable_locked(), [other], "the next one that would")

    def test_nobody_is_ended_when_that_isnt_room_enough(self):
        for i, sid in enumerate("abc"):
            v = self.viewer(sid, self.channel(f"http://127.0.0.1:9193/idx/play/live/{sid}?p=u1.mac"))
            v.hls_dir, v.last = "/nowhere", i
        self.assertEqual([s.sid for s in server._evictable_locked(need=2)], ["a", "b"])
        self.assertEqual(server._evictable_locked(need=4), [])
        server.MAX_SESSIONS = 0
        with self.assertRaises(server.TooManyStreamsError):
            server.reserve_direct_slot("movie")
        self.assertEqual(sorted(server._sessions), ["a", "b", "c"])
        self.assertFalse([ch for ch in server._raw_channels.values() if ch.stopped])

    def test_playing_a_recording_takes_no_room_and_ending_it_deletes_nothing(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        s = server.Session("d1", None, None, folder)
        s.keep_files, s.local_dvr, s.last = True, ID, 0
        server._sessions["d1"] = s
        self.assertTrue(server.running(s))
        self.assertEqual((server._upstream_count_locked(), server.active_count(), server.active_leases()), (0, 0, []))
        server.MAX_SESSIONS = 0
        with self.assertRaises(server.TooManyStreamsError):
            server.reserve_direct_slot("movie")
        self.assertIn("d1", server._sessions, "making room by ending it would free nothing")
        server.retire(s)
        self.assertTrue(os.path.isdir(folder))
        self.drop.assert_not_called()


class Rig(unittest.TestCase):
    """The real server and ffmpeg, on a pretend indexer that is also the provider."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.ts = os.path.join(cls.tmp, "a.ts")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=10",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=10", "-c:v", "libx264", "-preset", "ultrafast",
                        "-b:v", "600k", "-pix_fmt", "yuv420p", "-g", "25", "-c:a", "aac", "-f", "mpegts", cls.ts], check=True)
        with open(cls.ts, "rb") as f:
            cls.video = f.read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        test = self
        self.lives, self.passes, self.cut = [], {OWN}, threading.Event()
        self.indexer_up = True
        self.asked, self.answer = [], threading.Event()  # pass checks, and when they may be answered
        self.answer.set()

        class Indexer(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def say(self, status, body=b"{}"):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.say(200)

            def do_GET(self):
                s = urlsplit(self.path)
                p = (parse_qs(s.query).get("p") or [""])[0]
                if s.path.startswith("/idx/play/live/"):
                    cut = test.cut
                    test.lives.append(p)
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.end_headers()
                    try:
                        self.wfile.write(test.video)
                        self.wfile.flush()
                        cut.wait(30)
                    except OSError:
                        pass
                elif s.path.startswith("/idx/play/dvr/"):
                    test.asked.append(p)
                    test.answer.wait(20)
                    if not test.indexer_up:
                        return self.say(503)
                    self.say(200 if p in test.passes else 403, json.dumps({"id": ID, "title": "The Game"}).encode())
                else:
                    self.say(404)

        idx = ThreadingHTTPServer(("127.0.0.1", 0), Indexer)
        idx.daemon_threads = True
        app = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        app.daemon_threads = True
        for srv in (idx, app):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        self.indexer = f"http://127.0.0.1:{idx.server_address[1]}"
        self.app = f"http://127.0.0.1:{app.server_address[1]}"
        for name, value in (("UPSTREAM_ROUTES", [("/idx/", self.indexer)]), ("INDEXER_URL", self.indexer + "/idx"),
                            ("LIVE_RETRY", (0.05,)), ("DVR_WAIT", 10.0), ("LIVE_PROBE_MIN", 32 * 1024), ("AUTH", "key"),
                            ("LIVE_PROBE_BYTES", 256 * 1024), ("FEED_LINGER", 0.1)):
            self.addCleanup(setattr, server, name, getattr(server, name))
            setattr(server, name, value)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.addCleanup(setattr, server.recordings, "root", server.recordings.root)
        server.recordings.root = self.root
        self.addCleanup(self.clear)
        self.dir = os.path.join(self.root, ID)

    def clear(self):
        self.cut.set()
        self.answer.set()
        server.recordings.shutdown()
        server.recordings.deleted.clear()
        for s in list(server._sessions.values()):
            server.retire(s)
        server._sessions.clear()
        server.reap_idle_feeds(force=True)
        server._probe_cache.clear()

    def post(self, op, **body):
        status, data, _ = call(f"{self.app}/dvr/{op}", {"rec_id": ID, **body})
        return status, json.loads(data)

    def record(self, seconds=60, **more):
        return self.post("start", src=f"{self.indexer}/idx/play/live/e1?p={INTERNAL}", stop_at=time.time() + seconds, **more)

    def status(self):
        return json.loads(call(self.app + "/dvr/status")[1])["recordings"].get(ID) or {}

    def play(self, route="hls/start", p=OWN, host=None, **more):
        src = f"{host or self.app}/idx/play/dvr/{ID}?p={p}"
        status, data, _ = call(f"{self.app}/{route}?{urlencode({'src': src, 'sid': 'watcher1', **more})}")
        return status, json.loads(data)

    def drop_connection(self):
        was, self.cut = self.cut, threading.Event()
        was.set()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class EndToEnd(Rig):
    def test_watching_while_it_records_through_a_drop_and_a_restart(self):
        self.assertEqual(self.record(), (200, {"ok": True, "status": "recording"}))
        until(lambda: self.status().get("segments", 0) >= 3)
        self.assertEqual(self.record(120)[0], 200)
        self.assertEqual(len(self.lives), 1, "asked twice, recorded once")
        self.assertEqual(server.active_leases(), [f"feed-{next(iter(server._raw_channels.values())).fid}"])

        status, info = self.play("probe")
        self.assertEqual((status, info["container"], info["start_time"], info["title"]), (200, "hls", 0, "The Game"))
        self.assertGreater(info["duration"], 0)
        self.assertEqual((info["video"]["codec"], info["video"]["width"], info["audio"][0]["codec"]), ("h264", 320, "aac"))
        self.assertEqual((info["plan"]["video"], info["plan"]["fx"], info["subtitles"]), ("copy", False, []))

        status, got = self.play(t="2.5")
        self.assertEqual(status, 200)
        self.assertEqual({k: got[k] for k in ("vod", "live", "start", "at", "fx", "subtitles", "growing")},
                         {"vod": True, "live": False, "start": 0, "at": 2.5, "fx": False, "subtitles": [], "growing": True})
        sessions = json.loads(call(self.app + "/sessions")[1])["sessions"]
        self.assertEqual([(s["src"], s["uid"], s["alive"]) for s in sessions], [({"kind": "dvr", "id": ID, "v": 0}, "owner", True)])
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        _, text, headers = call(base + "/index.m3u8")
        self.assertIn(b"#EXT-X-PLAYLIST-TYPE:EVENT", text)
        self.assertIn(b"#EXT-X-START:TIME-OFFSET=0.000,PRECISE=YES", text)
        self.assertNotIn(b"ENDLIST", text)
        self.assertEqual((headers["Cache-Control"], headers["Access-Control-Allow-Origin"]), ("private, no-store", "*"))
        self.assertIn(b"TIME-OFFSET=4.000,PRECISE=YES", call(base + "/index.m3u8?start=4")[1])
        self.assertEqual(call(base + "/r0_00000.ts")[1][:1], b"\x47")

        self.drop_connection()
        until(lambda: b"#EXT-X-DISCONTINUITY" in call(base + "/index.m3u8")[1], what="no second run")
        self.assertEqual(len(self.lives), 2)

        # The server goes down and comes back: nothing is lost, and a start goes on with it.
        server.recordings.shutdown()
        was = self.status()
        self.assertEqual((was["status"], was["growing"]), ("interrupted", False))
        server.reap_idle_feeds(force=True)
        first = os.path.getmtime(os.path.join(self.dir, "r0_00000.ts"))
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status()["segments"] > was["segments"])
        self.assertGreaterEqual(call(base + "/index.m3u8")[1].count(b"#EXT-X-DISCONTINUITY"), 2)
        self.assertEqual(os.path.getmtime(os.path.join(self.dir, "r0_00000.ts")), first)

        status, end = self.post("stop")
        self.assertEqual((status, end["ok"], end["status"]), (200, True, "done"))
        self.assertGreater(end["bytes"], 100000)
        text = call(base + "/index.m3u8")[1]
        self.assertTrue(text.endswith(b"#EXT-X-ENDLIST\n"))
        self.assertNotIn(b"EXT-X-START", text)
        self.assertFalse(self.play()[1]["growing"])
        call(f"{self.app}/hls/stop?sid=watcher1")
        self.assertEqual(server._sessions, {}, "the player's own sid ends it too")
        with open(os.path.join(self.dir, "meta.json")) as f:
            meta = f.read()
        self.assertNotIn("mac", meta)
        self.assertNotIn("http", meta)
        # And the whole of it plays: ffmpeg reads every picture, over the breaks.
        out = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                              "stream=nb_read_packets,codec_name", "-of", "json", os.path.join(self.dir, "index.m3u8")],
                             capture_output=True, text=True, timeout=30)
        stream = json.loads(out.stdout)["streams"][0]
        self.assertAlmostEqual(int(stream["nb_read_packets"]) / 25, end["duration"], delta=2.0)

        self.assertEqual(self.post("delete"), (200, {"ok": True}))
        self.assertFalse(os.path.exists(self.dir))

    def test_a_start_that_comes_after_the_delete_is_refused(self):
        """The indexer forgets a recording once its delete is answered and the status doesn't have it. A
        start that was held up on the way must not make it again: nobody would ever stop or delete it."""
        late, asked, start = [], threading.Event(), server.recordings.start

        def held_up(*a):
            asked.set()
            self.assertTrue(go.wait(10))
            return start(*a)

        go = threading.Event()
        self.addCleanup(go.set)
        with mock.patch.object(server.recordings, "start", held_up):
            t = threading.Thread(target=lambda: late.append(self.record()))
            t.start()
            self.assertTrue(asked.wait(10))
            self.assertEqual(self.post("delete"), (200, {"ok": True}))
            self.assertEqual(self.status(), {})
            go.set()
            t.join(20)
        self.assertEqual([(status, said["error"]) for status, said in late], [(410, "this recording was deleted")])
        self.assertEqual(self.record()[0], 410, "nor any later one")
        self.assertEqual((self.lives, os.listdir(self.root), server.recordings.active), ([], [], {}))
        self.assertEqual(self.record(rec_id="b" * 32)[0], 200, "another recording isn't held back")

    def test_a_start_waiting_for_the_delete_to_end_is_refused(self):
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status().get("segments"))
        late, deleting, go, rmtree = [], threading.Event(), threading.Event(), shutil.rmtree
        self.addCleanup(go.set)

        def slow(folder, *a, **k):
            deleting.set()
            go.wait(10)
            rmtree(folder, *a, **k)

        with mock.patch.object(dvr.shutil, "rmtree", slow):
            gone = threading.Thread(target=self.post, args=("delete",))
            gone.start()
            self.assertTrue(deleting.wait(10))
            t = threading.Thread(target=lambda: late.append(self.record()[0]))
            t.start()
            time.sleep(0.3)
            self.assertEqual(late, [], "it waits its turn")
            go.set()
            gone.join(20)
            t.join(20)
        self.assertEqual((late, self.status(), os.path.exists(self.dir)), ([410], {}, False))

    def test_a_delete_that_failed_still_refuses_a_start(self):
        """The indexer keeps asking for the delete until it's answered, and never starts it again."""
        os.makedirs(self.dir)
        with mock.patch.object(dvr.shutil, "rmtree", side_effect=OSError("busy")):
            self.assertEqual(self.post("delete")[0], 500)
        self.assertEqual(self.record()[0], 410)
        self.assertEqual(self.post("delete"), (200, {"ok": True}))
        self.assertFalse(os.path.exists(self.dir))

    def test_recording_what_a_guest_is_watching(self):
        """One connection for both, and the recording goes on without the guest or the guest's pass."""
        src = f"{self.app}/idx/play/live/e1?p=guest.99.mac"
        status, data, _ = call(f"{self.app}/hls/start?{urlencode({'src': src, 'sid': 'guest1', 'fill': '2'})}")
        self.assertEqual(status, 200, data)
        self.assertEqual(self.record(new=False)[0], 200)
        until(lambda: self.status().get("segments", 0) >= 3)
        self.assertEqual(self.lives, ["guest.99.mac"])
        call(f"{self.app}/hls/stop?sid=guest1")
        time.sleep(0.5)  # past FEED_LINGER
        self.assertEqual((self.status()["status"], len(server._raw_channels)), ("recording", 1))
        was = self.status()["segments"]
        self.drop_connection()
        until(lambda: self.status()["segments"] > was + 1)
        self.assertEqual(self.lives, ["guest.99.mac", INTERNAL])
        self.assertEqual(self.post("stop")[1]["status"], "done")

    def test_it_ends_by_itself_at_stop_at(self):
        self.assertEqual(self.record(4)[0], 200)
        until(lambda: self.status().get("status") == "done", what="it never ended")
        until(lambda: not server._raw_channels, what="the connection was kept")

    def test_a_pass_that_stops_working_stops_the_video(self):
        os.makedirs(self.dir)
        fake_run(self.dir, 0, [2.0, 2.0])
        self.post("stop")
        self.assertEqual(self.play(p="friend.mac")[0], 403)
        got = self.play()[1]
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        seg = base + "/r0_00001.ts"
        s = server._sessions[got["sid"]]
        self.passes.clear()
        self.assertEqual(call(seg)[0], 200, "asked again only once a minute")
        s.dvr_checked -= 61
        self.indexer_up = False
        for _ in range(3):  # no answer isn't a yes, however often it's asked for
            self.assertEqual(call(seg)[0], 503)
            self.assertEqual(call(seg.replace("r0_00001.ts", "index.m3u8"))[0], 503)
        self.assertIn(got["sid"], server._sessions, "nor a no: it can go on once there's one")
        self.indexer_up, self.passes = True, {OWN}
        s.dvr_failed -= 2
        self.assertEqual(call(seg)[0], 200)
        self.passes = set()
        s.dvr_checked -= 61
        self.assertEqual(call(seg)[0], 403)
        self.assertEqual(call(seg)[0], 404)
        self.assertEqual(server._sessions, {})
        self.assertTrue(os.path.exists(os.path.join(self.dir, "r0_00001.ts")))

    def together(self, url, n=6):
        """n requests at once while the indexer is slow to answer: ([statuses], how many it was asked).
        Fails if any gets an answer before the indexer gave one."""
        out, was = [], len(self.asked)
        self.answer.clear()
        threads = [threading.Thread(target=lambda: out.append(call(url)[0]), daemon=True) for _ in range(n)]
        for t in threads:
            t.start()
        until(lambda: len(self.asked) > was)
        time.sleep(0.4)
        self.assertEqual(out, [], "video went out before the answer")
        self.answer.set()
        for t in threads:
            t.join(10)
        return out, len(self.asked) - was

    def test_nothing_goes_out_while_the_pass_is_being_checked(self):
        os.makedirs(self.dir)
        fake_run(self.dir, 0, [2.0, 2.0])
        self.post("stop")
        got = self.play()[1]
        seg = f"{self.app}/hls/{got['sid']}/r0_00001.ts"
        s = server._sessions[got["sid"]]
        s.dvr_checked -= 61
        self.assertEqual(self.together(seg), ([200] * 6, 1))
        s.dvr_checked -= 61
        self.passes.clear()
        self.assertEqual(self.together(seg), ([403] * 6, 1))

    def test_an_old_address_never_gets_the_next_recording(self):
        for folder, text in ((self.dir, "first"), (os.path.join(self.root, ID2), "second")):
            os.makedirs(folder)
            fake_run(folder, 0, [2.0])
            write(folder, "r0_00000.ts", text)
        self.post("stop")
        self.post("stop", rec_id=ID2)
        one = self.play()[1]
        old = f"{self.app}/{one['playlist'].rsplit('/', 1)[0]}/r0_00000.ts"
        self.assertEqual(call(old)[1], b"first")
        src = f"{self.app}/idx/play/dvr/{ID2}?p={OWN}"
        two = json.loads(call(f"{self.app}/hls/start?{urlencode({'src': src, 'sid': 'watcher1'})}")[1])
        self.assertEqual(call(f"{self.app}/{two['playlist'].rsplit('/', 1)[0]}/r0_00000.ts")[1], b"second")
        self.assertEqual(call(old)[0], 404)
        self.assertEqual(call(f"{self.app}/hls/watcher1/r0_00000.ts")[0], 404, "the player's sid gets nothing")
        self.assertEqual((len({"watcher1", one["sid"], two["sid"]}), list(server._sessions)), (3, [two["sid"]]))

    def watch(self, channel, sid):
        src = f"{self.app}/idx/play/live/{channel}?p=guest.mac"
        status, data, _ = call(f"{self.app}/hls/start?{urlencode({'src': src, 'sid': sid, 'fill': '2'})}")
        return status, json.loads(data)

    def test_going_from_a_channel_to_a_recording_and_back(self):
        os.makedirs(self.dir)
        fake_run(self.dir, 0, [2.0])
        self.post("stop")
        self.assertEqual(self.watch("e1", "watcher1")[0], 200)
        self.assertEqual(self.play()[0], 200)
        until(lambda: not server._raw_channels, what="the channel's connection was kept")
        self.assertEqual(call(f"{self.app}/hls/watcher1/index.m3u8")[0], 404)
        self.assertEqual(self.watch("e1", "watcher1")[0], 200)
        self.assertEqual(list(server._sessions), ["watcher1"], "the recording's session was left behind")

    def test_a_start_with_no_room_leaves_the_viewer_of_a_recorded_channel(self):
        self.addCleanup(setattr, server, "MAX_SESSIONS", server.MAX_SESSIONS)
        server.MAX_SESSIONS = 1
        self.assertEqual(self.watch("e1", "viewer1")[0], 200)
        self.assertEqual(self.record()[0], 200)
        s = server._sessions["viewer1"]
        other = f"{self.indexer}/idx/play/live/e2?p={INTERNAL}"
        s.last = 0
        self.assertEqual(self.watch("e2", "viewer2")[0], 429)
        self.assertEqual(self.post("start", rec_id=ID2, src=other, stop_at=time.time() + 9)[0], 429)
        self.assertEqual(call(f"{self.app}/stream?{urlencode({'src': f'{self.app}/idx/play/live/e2?p=guest.mac', 'sid': 'viewer3'})}")[0], 429)
        self.assertEqual(s.last, 0)
        self.assertEqual(call(f"{self.app}/hls/viewer1/index.m3u8")[0], 200)
        self.assertEqual(len(self.lives), 1)
        self.post("stop")  # with the recording over, ending the idle viewer does free it
        s.last = 0
        self.assertEqual(self.watch("e2", "viewer2")[0], 200)
        self.assertNotIn("viewer1", server._sessions)

    def join_while_it_closes(self, take_the_place):
        """A viewer idle on e1 is ended to make room for take_the_place(). Halfway through that, a
        recording of e1 is asked for. Returns (take_the_place's answer, the recording's)."""
        self.addCleanup(setattr, server, "MAX_SESSIONS", server.MAX_SESSIONS)
        self.addCleanup(setattr, server, "FEED_LINGER", server.FEED_LINGER)
        server.MAX_SESSIONS, server.FEED_LINGER = 1, 5.0
        self.assertEqual(self.watch("e1", "viewer1")[0], 200)
        old = next(iter(server._raw_channels.values()))
        server._sessions["viewer1"].last = 0
        halfway, go, overlap, out = threading.Event(), threading.Event(), [], {}
        self.addCleanup(go.set)
        stop, retire, start = ingest.RawChannel.stop, server.retire, ingest.RawChannel.start

        def pause():
            halfway.set()
            go.wait(20)

        def slow_stop(ch, *a, **k):
            if ch is old:
                pause()
            return stop(ch, *a, **k)

        def slow_retire(s, *a, **k):
            if s.sid == "viewer1":
                pause()
            return retire(s, *a, **k)

        def watched_start(ch):
            overlap.append(old._thread.is_alive())
            return start(ch)

        def ask(name, what):
            t = threading.Thread(target=lambda: out.update({name: what()}), daemon=True)
            t.start()
            return t

        with mock.patch.object(ingest.RawChannel, "stop", slow_stop), mock.patch.object(server, "retire", slow_retire), \
                mock.patch.object(ingest.RawChannel, "start", watched_start):
            a = ask("place", take_the_place)
            self.assertTrue(halfway.wait(10))
            b = ask("recording", self.record)
            b.join(0.7)
            self.assertNotIn("recording", out, "it didn't wait for the channel to close")
            self.assertEqual([x for x in old.subscribers if isinstance(x, dvr.Recorder)], [], "it joined a channel that's closing")
            go.set()
            for t in (a, b):
                t.join(20)
                self.assertFalse(t.is_alive(), "deadlock")
        self.assertNotIn(True, overlap, "two connections at once")
        self.assertNotIn("viewer1", server._sessions)
        self.assertEqual(server._upstream_count_locked(), 1)
        return out["place"], out["recording"]

    def test_a_recorder_cant_join_a_channel_closing_for_another_channel(self):
        place, recording = self.join_while_it_closes(lambda: self.watch("e2", "viewer2")[0])
        self.assertEqual((place, recording[0]), (200, 429))
        self.assertEqual([ch.source_key[2] for ch in server._raw_channels.values()], ["/idx/play/live/e2"])

    def test_a_recorder_cant_join_a_channel_closing_for_a_movie(self):
        self.addCleanup(server.release_direct_slot, "movie")
        place, recording = self.join_while_it_closes(lambda: server.reserve_direct_slot("movie"))
        self.assertEqual((place, recording[0]), (None, 429))
        self.assertEqual((server._direct_slots, server._raw_channels), ({"movie"}, {}))
        server.release_direct_slot("movie")
        self.assertEqual(self.record()[0], 200, "and once there's room again it can be recorded")

    def test_a_stream_gets_the_room_an_idle_viewer_was_ended_for(self):
        self.addCleanup(setattr, server, "MAX_SESSIONS", server.MAX_SESSIONS)
        self.addCleanup(setattr, server, "FEED_LINGER", server.FEED_LINGER)
        server.MAX_SESSIONS, server.FEED_LINGER = 1, 5.0
        self.assertEqual(self.watch("e1", "viewer1")[0], 200)
        server._sessions["viewer1"].last = 0
        server.reserve_direct_slot("movie")
        self.addCleanup(server.release_direct_slot, "movie")

    def test_only_its_playlist_and_segments_can_be_fetched(self):
        os.makedirs(self.dir)
        fake_run(self.dir, 0, [2.0], "m4s")
        self.post("stop")
        base = f"{self.app}/{self.play()[1]['playlist'].rsplit('/', 1)[0]}"
        for name in ("index.m3u8", "init0.mp4", "r0_00000.m4s"):
            self.assertEqual(call(f"{base}/{name}")[0], 200, name)
        self.assertNotIn("split", self.play()[1], "a header that can't be read has no two-playlist view")
        base = f"{self.app}/{self.play()[1]['playlist'].rsplit('/', 1)[0]}"
        write(self.dir, "ffmpeg.log", "x")
        for name in ("meta.json", "r0.m3u8", "ffmpeg.log", "index.m3u8.tmp", "..", "main.m3u8"):
            self.assertEqual(call(f"{base}/{name}")[0], 404, name)

    def test_recordings_play_nowhere_else(self):
        for route in ("stream", "warm", "file"):
            self.assertEqual(self.play(route)[0], 400, route)
        with mock.patch.object(server, "dvr_allowed", side_effect=AssertionError("trusted another host")):
            for route in ("probe", "hls/start"):
                self.assertEqual(self.play(route, host="http://elsewhere.test")[0], 403, route)

    def test_control_is_for_the_indexer_alone(self):
        for h in ("X-Forwarded-For", "X-Slayarr-Gateway", "Cf-Connecting-Ip"):
            for op in ("start", "stop", "delete"):
                self.assertEqual(call(f"{self.app}/remux/dvr/{op}", {"rec_id": ID}, {h: "1"})[0], 403)
            self.assertEqual(call(f"{self.app}/remux/dvr/status", headers={h: "1"})[0], 403)
        self.assertEqual(call(self.app + "/dvr/stop", b"x" * (64 * 1024 + 1))[0], 413)
        self.assertEqual(call(self.app + "/dvr/stop", b"not json")[0], 400)
        self.assertEqual(call(self.app + "/dvr/stop", {"rec_id": "../../etc"})[0], 400)
        self.assertEqual(call(self.app + "/dvr/nothing", {"rec_id": ID})[0], 404)
        self.assertEqual(self.record(-5)[0], 400)
        for src in ("http://provider.test/live/u/p/1.ts", f"{self.indexer}/idx/play/movie/m1?p=x", None):
            self.assertEqual(self.post("start", src=src, stop_at=time.time() + 9)[0], 400, src)

    def test_no_room_and_not_open(self):
        self.assertEqual(self.record(new=False)[0], 409)
        server.MAX_SESSIONS, was = 0, server.MAX_SESSIONS
        self.addCleanup(setattr, server, "MAX_SESSIONS", was)
        self.assertEqual(self.record()[0], 429)
        self.assertEqual((self.lives, os.listdir(self.root)), ([], []))


def boxes(data, kind, a=0, b=None):
    """Where the bodies of the boxes of that kind start, wherever they are."""
    out = []
    for k, _, body, end in server.mp4_inside(data, a, b):
        out += [body] if k == kind else boxes(data, kind, body, end) if k in ("moov", "trak", "edts", "mdia", "moof", "traf") else []
    return out


def fmp4_header(*kinds, transfer=None, video=(0x64, 0x00, 0x28), audio="mp4a"):
    """A small fMP4 header with the tracks named ("vide", "soun"), for tests of a recording
    missing a track without running ffmpeg."""
    tid = {"vide": 1, "soun": 2}

    def trak(kind):
        if kind == "vide":
            colr = server.mp4_box("colr", b"nclx" + struct.pack(">HH", 9, transfer) + b"\0" * 6) if transfer else b""
            entry = server.mp4_box("avc1", b"\0" * 78 + server.mp4_box("avcC", bytes([1, *video])) + colr)
        else:
            entry = server.mp4_box(audio, b"\0" * 28)
        tkhd = server.mp4_box("tkhd", b"\0" * 12 + struct.pack(">I", tid[kind]) + b"\0" * 64)
        hdlr = server.mp4_box("hdlr", b"\0" * 8 + kind.encode() + b"\0" * 12)
        stsd = server.mp4_box("stsd", b"\0" * 4 + struct.pack(">I", 1) + entry)
        mdia = server.mp4_box("mdia", hdlr, server.mp4_box("minf", server.mp4_box("stbl", stsd)))
        return server.mp4_box("trak", tkhd, mdia)

    return server.mp4_box("ftyp", b"isom\0\0\0\0isom") + server.mp4_box("moov", *(trak(k) for k in kinds))


def packets(data, stream):
    """[(pts, dts, size)] of one stream of an MP4 given as bytes, in s."""
    r = subprocess.run([server.FFPROBE, "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts_time,dts_time,size",
                        "-of", "json", "-i", "pipe:0"], input=data, capture_output=True, check=True)
    return [(float(p["pts_time"]), float(p["dts_time"]), int(p["size"])) for p in json.loads(r.stdout)["packets"]]


def has_x265():
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe")) and "libx265" in subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout


@unittest.skipUnless(has_x265(), "needs ffmpeg with x265")
class Hevc(Rig):
    """An HEVC channel, recorded in fMP4 and played as sound and picture apart. Its clock is at 33
    minutes, and like any channel tuned in to its sound comes first: 1.6 s before its first whole picture."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        whole = os.path.join(cls.tmp, "a.ts")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=18",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=18", "-c:v", "libx265", "-preset", "ultrafast",
                        "-x265-params", "log-level=error:keyint=50:min-keyint=50:scenecut=0:bframes=2:open-gop=0:"
                        "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-output_ts_offset", "1993", "-f", "mpegts", whole], check=True)
        seen = [json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", s, "-show_entries", "packet=pts_time,pos,flags", "-of", "json", whole],
            capture_output=True, text=True, check=True).stdout)["packets"] for s in "va"]
        first = float(seen[0][0]["pts_time"])
        with open(whole, "rb") as f:
            head = f.read(188 * 3)  # the service's name, and the tables that say what's in it
            f.seek(next(int(p["pos"]) for p in seen[1] if "pos" in p and float(p["pts_time"]) > first + 0.4))
            cls.video = head + f.read()

    def files(self, base, track, runs):
        """A track as a player puts it together: [(its header, its segments)] of each run."""
        text = call(f"{base}/{track}.m3u8")[1].decode()
        out = []
        for k in runs:
            names = [x for x in text.splitlines() if x.startswith(f"{track}_r{k}_")]
            self.assertTrue(names)
            out.append((call(f"{base}/{track}_init{k}.mp4")[1], b"".join(call(f"{base}/{n}")[1] for n in names)))
        return out

    def source(self):
        """{"v": times of its pictures from the first whole one, "a": of its sound}, by the channel's own clock."""
        r = subprocess.run(["ffprobe", "-v", "fatal", "-show_entries", "packet=codec_type,pts_time,dts_time,flags", "-of", "json",
                            "-f", "mpegts", "-i", "pipe:0"], input=self.video, capture_output=True, check=True)
        got = json.loads(r.stdout)["packets"]
        v = [p for p in got if p["codec_type"] == "video"]
        v = v[next(i for i, p in enumerate(v) if "K" in p["flags"]):]
        return {"v": sorted(float(p["pts_time"]) for p in v), "a": [float(p["pts_time"]) for p in got if p["codec_type"] == "audio"]}

    def two_runs(self):
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status().get("segments", 0) >= 2)
        self.drop_connection()
        until(lambda: len(self.lives) == 2 and os.path.exists(os.path.join(self.dir, "r1.m3u8")), what="no second run")
        until(lambda: len(dvr.read_run(self.dir, 1)[0]) >= 2)

    def test_sound_and_picture_as_two_playlists(self):
        self.addCleanup(setattr, dvr, "META_EVERY", dvr.META_EVERY)
        dvr.META_EVERY = 0.0
        self.two_runs()

        def on_disk():
            with open(os.path.join(self.dir, "meta.json"), encoding="utf-8") as f:
                return json.load(f)
        meta = until(lambda: on_disk()["segments"] >= 4 and on_disk(), what="meta.json stayed as it was")
        self.assertEqual((meta["status"], meta["growing"], meta["fmp4"], meta["vcodec"]), ("recording", True, True, "hevc"))
        self.assertGreater(meta["duration"], 10)

        got = self.play()[1]
        base = f"{self.app}/hls/{got['sid']}"
        self.assertEqual((got["growing"], got["split"]), (True, f"hls/{got['sid']}/main.m3u8"))
        status, text, headers = call(base + "/main.m3u8")
        self.assertEqual((status, headers["Cache-Control"], headers["Access-Control-Allow-Origin"], headers["Content-Type"]),
                         (200, "private, no-store", "*", "application/vnd.apple.mpegurl"))
        line = next(x for x in text.decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertRegex(line, r'CODECS="hvc1\.1\.[0-9A-F]+\.L\d+[0-9A-F.]*,mp4a\.40\.2"')
        for part in ("RESOLUTION=320x180", "FRAME-RATE=25.000", "VIDEO-RANGE=HLG"):
            self.assertIn(part, line)

        for k in "va":
            _, text, headers = call(f"{base}/{k}.m3u8")
            self.assertEqual((headers["Cache-Control"], headers["Access-Control-Allow-Origin"]), ("private, no-store", "*"))
            self.assertIn(b"#EXT-X-START:TIME-OFFSET=0.000,PRECISE=YES\n", text)
            self.assertIn(b"TIME-OFFSET=6.500,PRECISE=YES", call(f"{base}/{k}.m3u8?start=6.5")[1])
            self.assertNotIn(b"ENDLIST", text)
        self.assertEqual(self.post("stop")[1]["status"], "done")
        with open(os.path.join(self.dir, "index.m3u8"), encoding="utf-8") as f:
            index = f.read()
        for k in "va":
            text = call(f"{base}/{k}.m3u8")[1].decode()
            self.assertEqual(text, index.replace("\nr", f"\n{k}_r").replace('URI="init', f'URI="{k}_init'))
            self.assertIn(f'#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI="{k}_init1.mp4"', text)
            self.assertTrue(text.endswith("#EXT-X-ENDLIST\n"))
            headers = call(f"{base}/{k}_r1_00000.m4s")[2]
            self.assertEqual((headers["Cache-Control"], headers["Access-Control-Allow-Origin"], headers["Content-Type"]),
                             ("private, no-store", "*", "video/iso.segment"))

        # Each run's two tracks hold what the channel sent, at its times: sound and picture stay together.
        source = self.source()
        self.assertGreater(source["v"][0] - source["a"][0], 1.0)
        for k in "va":
            for run, (header, segs) in enumerate(self.files(base, k, (0, 1))):
                self.assertEqual(boxes(header, "elst"), [])
                self.assertEqual(len(boxes(header, "mdhd")), 1)
                times = sorted(p[0] for p in packets(header + segs, k))
                self.assertGreater(len(times), 100)
                for a, b in zip(times, source[k]):
                    self.assertAlmostEqual(a, b + 2 * server.FMP4_OFFSET, delta=0.002, msg=f"{k}, run {run}")

    def loses(self, lost, kept):
        """The channel comes back without one of its tracks after playback has begun."""
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status().get("segments", 0) >= 2)
        base = f"{self.app}/hls/{self.play()[1]['sid']}"
        self.assertNotIn(b"EXT-X-GAP", call(f"{base}/{lost}.m3u8")[1])
        self.video = subprocess.run(["ffmpeg", "-v", "fatal", "-f", "mpegts", "-i", "pipe:0", "-map", f"0:{kept}", "-c", "copy",
                                     "-copyts", "-f", "mpegts", "pipe:1"], input=self.video, capture_output=True, check=True).stdout

        def without():
            for k, _ in dvr.read_runs(self.dir):
                with open(os.path.join(self.dir, f"init{k}.mp4"), "rb") as f:
                    if len(boxes(f.read(), "mdhd")) == 1:
                        return k
        self.drop_connection()
        k = until(lambda: without(), what="no run without it")
        self.post("stop")
        with open(os.path.join(self.dir, "index.m3u8"), encoding="utf-8") as f:
            segments = f.read().count("#EXTINF:")
        self.assertEqual(call(f"{base}/main.m3u8")[0], 200)
        for track in (lost, kept):
            status, text, _ = call(f"{base}/{track}.m3u8")
            self.assertEqual(status, 200)
            lines = text.decode().splitlines()
            self.assertEqual(sum(x.startswith("#EXTINF:") for x in lines), segments, "both tracks stay in step")
            for i, x in enumerate(lines):  # all it lists can be fetched, but for what it says is missing
                if x.startswith("#EXT-X-MAP:"):
                    self.assertEqual(call(f"{base}/{x.split(chr(34))[1]}")[0], 200, x)
                elif not x.startswith("#"):
                    gone = lines[i - 2] == "#EXT-X-GAP"
                    self.assertEqual(gone, track == lost and x.startswith(f"{lost}_r{k}_"), x)
                    self.assertEqual(call(f"{base}/{x}")[0], 404 if gone else 200, x)
            self.assertEqual(f'#EXT-X-MAP:URI="{track}_init{k}.mp4"' in lines, track == kept)

    def test_the_sound_goes_missing_while_someone_watches(self):
        self.loses("a", "v")

    def test_the_picture_goes_missing_while_someone_watches(self):
        self.loses("v", "a")

    def test_a_new_recording_has_no_edit_list(self):
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status().get("segments", 0) >= 2)
        self.post("stop")
        header, segs = [], []
        for name in sorted(os.listdir(self.dir)):
            if name.endswith((".mp4", ".m4s")):
                with open(os.path.join(self.dir, name), "rb") as f:
                    (header if name.endswith(".mp4") else segs).append(f.read())
        self.assertEqual((len(header), boxes(header[0], "elst")), (1, []))
        source = self.source()
        for k in "va":  # muxed, as every other player gets it
            first = min(p[0] for p in packets(header[0] + b"".join(segs), k))
            self.assertAlmostEqual(first, source[k][0] + server.FMP4_OFFSET, delta=0.002)

    def test_one_from_before_with_a_long_edit_list(self):
        """Recorded as it was until 2026-12-25: 33 minutes to wait in the header, times from 0."""
        make = server.build_hls_cmd

        def before(*a, **k):
            cmd, *rest = make(*a, **k)
            for name in ("-output_ts_offset", "-hls_segment_options"):
                at = cmd.index(name)
                del cmd[at:at + 2]
            return (cmd, *rest)

        with mock.patch.object(server, "build_hls_cmd", before):
            self.assertEqual(self.record()[0], 200)
            until(lambda: self.status().get("segments", 0) >= 3)
            self.post("stop")
        with open(os.path.join(self.dir, "init0.mp4"), "rb") as f:
            header = f.read()
        waits = [struct.unpack_from(">Ii", header, at + 8) for at in boxes(header, "elst")]
        self.assertEqual([start for _, start in waits], [-1, -1])
        self.assertGreater(min(wait for wait, _ in waits), 1990000)
        base = f"{self.app}/hls/{self.play()[1]['sid']}"
        source = self.source()
        for k in "va":
            (header, segs), = self.files(base, k, (0,))
            self.assertEqual(boxes(header, "elst"), [])
            times = sorted(p[0] for p in packets(header + segs, k))
            for a, b in zip(times, source[k]):
                self.assertAlmostEqual(a, b + server.FMP4_OFFSET, delta=0.002, msg=k)

    def test_a_pass_that_stops_working_stops_both(self):
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status().get("segments"))
        for name in ("main.m3u8", "v.m3u8", "a.m3u8", "v_init0.mp4", "a_init0.mp4", "v_r0_00000.m4s", "a_r0_00000.m4s"):
            self.passes = {OWN}
            sid = self.play()[1]["sid"]
            url = f"{self.app}/hls/{sid}/{name}"
            self.assertEqual(call(url)[0], 200, name)
            self.passes = set()
            server._sessions[sid].dvr_checked -= 61
            self.assertEqual((call(url)[0], call(url)[0]), (403, 404), name)

    def test_only_the_names_it_lists(self):
        self.assertEqual(self.record()[0], 200)
        until(lambda: self.status().get("segments"))
        base = f"{self.app}/hls/{self.play()[1]['sid']}"
        for name in ("v_meta.json", "a_index.m3u8", "v_r0.m3u8", "v_init.mp4", "a_init7.mp4", "x_init0.mp4", "v_r0_00000.ts", "v_r9_00000.m4s",
                     "v_seg00000.m4s", "main.m3u8.tmp", "meta.json", "r0.m3u8", "v_..", "v_%2e%2e%2fmeta.json", "../meta.json"):
            self.assertEqual(call(f"{base}/{name}")[0], 404, name)

    def test_no_two_playlists_without_both_tracks(self):
        os.makedirs(self.dir)
        fake_run(self.dir, 0, [2.0])
        self.post("stop")
        got = self.play()[1]
        self.assertNotIn("split", got, "MPEG-TS")
        self.assertEqual(call(f"{self.app}/hls/{got['sid']}/main.m3u8")[0], 404)
        self.assertEqual(server.dvr_split_facts(self.dir, {"fmp4": True}), None)


class SplitStretches(Rig):
    """Recordings whose runs may lack sound or picture: split playlists are offered when the
    recording as a whole has both, never when every run lacks one."""

    def recording(self, headers):
        os.makedirs(self.dir, exist_ok=True)
        for k, header in enumerate(headers):
            fake_run(self.dir, k, [2.0], "m4s", header=False)
            with open(os.path.join(self.dir, f"init{k}.mp4"), "wb") as f:
                f.write(header)
        with open(os.path.join(self.dir, "index.m3u8"), "w", encoding="utf-8") as f:
            f.write(dvr.stitch([(k, [(2.0, f"r{k}_00000.m4s")]) for k in range(len(headers))], True))
        write(self.dir, "meta.json", json.dumps({
            "id": ID, "status": "done", "bytes": len(headers) * 100, "duration": 2.0 * len(headers),
            "growing": False, "segments": len(headers), "fmp4": True, "vcodec": "h264",
            "width": 320, "height": 180, "fps": 25.0, "acodec": "aac", "channels": 2}))

    def facts(self):
        return {"video": {"width": 320, "height": 180, "fps": 25.0, "transfer": None}, "channels": 2}

    def test_no_split_when_every_stretch_lacks_audio(self):
        self.recording([fmp4_header("vide"), fmp4_header("vide")])
        self.assertIsNone(server.dvr_split_facts(self.dir, {"fmp4": True}))
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertNotIn("split", got)

    def test_no_split_when_every_stretch_lacks_video(self):
        self.recording([fmp4_header("soun"), fmp4_header("soun")])
        self.assertIsNone(server.dvr_split_facts(self.dir, {"fmp4": True}))
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertNotIn("split", got)

    def test_split_when_no_stretch_has_both(self):
        self.recording([fmp4_header("vide"), fmp4_header("soun")])
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertIn("split", got)
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        status, text, _ = call(f"{base}/main.m3u8")
        self.assertEqual(status, 200)
        line = next(x for x in text.decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertIn('CODECS="avc1.640028,mp4a.40.2"', line)
        for kind, has, lacks in (("v", 0, 1), ("a", 1, 0)):  # each list has its own stretch, and a gap for the other
            lines = call(f"{base}/{kind}.m3u8")[1].decode().splitlines()
            self.assertIn(f'#EXT-X-MAP:URI="{kind}_init{has}.mp4"', lines)
            self.assertNotIn(f'#EXT-X-MAP:URI="{kind}_init{lacks}.mp4"', lines)
            for k in (0, 1):
                at = lines.index(f"{kind}_r{k}_00000.m4s")
                self.assertEqual("#EXT-X-GAP" in lines[at - 2:at], k == lacks)

    def test_main_playlist_missing_a_track_is_a_value_error(self):
        self.assertIn(ValueError, server.MP4_ERRORS)
        for kinds in (("soun",), ("vide",)):
            shutil.rmtree(self.dir, ignore_errors=True)
            self.recording([fmp4_header(*kinds)])
            with self.assertRaises(ValueError):
                server.dvr_split_file(self.dir, "main.m3u8", self.facts())

    def test_dvr_file_returns_502_when_main_playlist_lacks_a_track(self):
        self.recording([fmp4_header("vide", "soun")])
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertIn("split", got)
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        for kinds in (("soun",), ("vide",)):
            with open(os.path.join(self.dir, "init0.mp4"), "wb") as f:
                f.write(fmp4_header(*kinds))
            self.assertEqual(call(f"{base}/main.m3u8")[0], 502, kinds)

    def test_split_after_a_later_stretch_lost_its_sound(self):
        self.recording([fmp4_header("vide", "soun"),
                        fmp4_header("vide", video=(0x42, 0x00, 0x1e))])
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertIn("split", got)
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        status, text, _ = call(f"{base}/main.m3u8")
        self.assertEqual(status, 200)
        line = next(x for x in text.decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertIn('CODECS="avc1.640028,mp4a.40.2"', line)
        lines = call(f"{base}/a.m3u8")[1].decode().splitlines()
        self.assertIn('#EXT-X-MAP:URI="a_init0.mp4"', lines)
        self.assertEqual(lines[lines.index("a_r1_00000.m4s") - 2:lines.index("a_r1_00000.m4s")],
                         ["#EXT-X-GAP", "#EXTINF:2.000000,"])
        self.assertNotIn('#EXT-X-MAP:URI="a_init1.mp4"', lines)
        lines = call(f"{base}/v.m3u8")[1].decode().splitlines()
        self.assertNotIn("#EXT-X-GAP", lines)
        for name in ('#EXT-X-MAP:URI="v_init0.mp4"', '#EXT-X-MAP:URI="v_init1.mp4"', "v_r0_00000.m4s", "v_r1_00000.m4s"):
            self.assertIn(name, lines)

    def test_split_after_a_later_stretch_lost_its_picture(self):
        self.recording([fmp4_header("vide", "soun"),
                        fmp4_header("soun", audio="ec-3")])
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertIn("split", got)
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        status, text, _ = call(f"{base}/main.m3u8")
        self.assertEqual(status, 200)
        line = next(x for x in text.decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertIn('CODECS="avc1.640028,mp4a.40.2"', line)
        lines = call(f"{base}/v.m3u8")[1].decode().splitlines()
        self.assertIn('#EXT-X-MAP:URI="v_init0.mp4"', lines)
        self.assertEqual(lines[lines.index("v_r1_00000.m4s") - 2:lines.index("v_r1_00000.m4s")],
                         ["#EXT-X-GAP", "#EXTINF:2.000000,"])
        self.assertNotIn('#EXT-X-MAP:URI="v_init1.mp4"', lines)
        lines = call(f"{base}/a.m3u8")[1].decode().splitlines()
        self.assertNotIn("#EXT-X-GAP", lines)
        for name in ('#EXT-X-MAP:URI="a_init0.mp4"', '#EXT-X-MAP:URI="a_init1.mp4"', "a_r0_00000.m4s", "a_r1_00000.m4s"):
            self.assertIn(name, lines)

    def test_split_when_the_first_stretch_lost_its_sound(self):
        self.recording([fmp4_header("vide", video=(0x64, 0x00, 0x28)),
                        fmp4_header("vide", "soun", video=(0x42, 0x00, 0x1e), audio="ec-3")])
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertIn("split", got)
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        status, text, _ = call(f"{base}/main.m3u8")
        self.assertEqual(status, 200)
        line = next(x for x in text.decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertIn('CODECS="avc1.640028,ec-3"', line)
        lines = call(f"{base}/a.m3u8")[1].decode().splitlines()
        self.assertNotIn('#EXT-X-MAP:URI="a_init0.mp4"', lines)
        self.assertEqual(lines[lines.index("a_r0_00000.m4s") - 2:lines.index("a_r0_00000.m4s")],
                         ["#EXT-X-GAP", "#EXTINF:2.000000,"])
        self.assertFalse([x for x in lines[:lines.index("a_r0_00000.m4s")] if x.startswith("#EXT-X-MAP:")])
        self.assertEqual(lines.index("#EXT-X-DISCONTINUITY") + 1, lines.index('#EXT-X-MAP:URI="a_init1.mp4"'))
        self.assertIn("a_r1_00000.m4s", lines)

    def test_split_when_the_first_stretch_lost_its_picture(self):
        self.recording([fmp4_header("soun", audio="ec-3"),
                        fmp4_header("vide", "soun", transfer=18, video=(0x42, 0x00, 0x1e), audio="mp4a")])
        facts = server.dvr_split_facts(self.dir, {"fmp4": True})
        self.assertIsNotNone(facts)
        self.assertEqual(facts["video"]["transfer"], "arib-std-b67")
        status, got = self.play()
        self.assertEqual(status, 200)
        self.assertIn("split", got)
        base = f"{self.app}/{got['playlist'].rsplit('/', 1)[0]}"
        status, text, _ = call(f"{base}/main.m3u8")
        self.assertEqual(status, 200)
        line = next(x for x in text.decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertIn('CODECS="avc1.42001e,ec-3"', line)
        self.assertIn("VIDEO-RANGE=HLG", line)
        lines = call(f"{base}/v.m3u8")[1].decode().splitlines()
        self.assertNotIn('#EXT-X-MAP:URI="v_init0.mp4"', lines)
        self.assertEqual(lines[lines.index("v_r0_00000.m4s") - 2:lines.index("v_r0_00000.m4s")],
                         ["#EXT-X-GAP", "#EXTINF:2.000000,"])
        self.assertFalse([x for x in lines[:lines.index("v_r0_00000.m4s")] if x.startswith("#EXT-X-MAP:")])
        self.assertEqual(lines.index("#EXT-X-DISCONTINUITY") + 1, lines.index('#EXT-X-MAP:URI="v_init1.mp4"'))
        self.assertIn("v_r1_00000.m4s", lines)
        lines = call(f"{base}/a.m3u8")[1].decode().splitlines()
        self.assertNotIn("#EXT-X-GAP", lines)
        for name in ('#EXT-X-MAP:URI="a_init0.mp4"', '#EXT-X-MAP:URI="a_init1.mp4"', "a_r0_00000.m4s", "a_r1_00000.m4s"):
            self.assertIn(name, lines)


if __name__ == "__main__":
    unittest.main()
