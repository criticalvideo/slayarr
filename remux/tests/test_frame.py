"""A picture of what a session is showing (/hls/ID/frame.jpg), for the remote of a cast: taken
from a segment the session has already made, and never the session's business. Needs ffmpeg."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("AUTH", "none")

import server  # noqa: E402


class Vod:
    """As much of a VodHls as a picture needs: the plan, and the segments made so far."""

    def __init__(self, d, segs, done):
        self.dir, self.segs, self.done, self.lock, self.hdr = d, segs, done, threading.Lock(), False

    def ensure(self, j):
        raise AssertionError("a picture must never start or move the run")

    segment = fragments = ensure


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Frame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        # Six seconds as three 2 s MPEG-TS segments, the way a movie made from where it's asked is.
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=6",
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-f", "hls", "-hls_time", "2",
                        "-hls_list_size", "0", "-hls_segment_filename", os.path.join(cls.dir, "seg%05d.ts"),
                        os.path.join(cls.dir, "index.m3u8")], check=True)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.at = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def session(self, sid, dur=6.0, vod=None):
        s = server.Session(sid, None, None, self.dir)
        s.dur, s.vod, s.last = dur, vod, 123.0
        server._sessions[sid] = s
        self.addCleanup(server._sessions.pop, sid, None)
        return s

    def get(self, path):
        with urllib.request.urlopen(self.at + path, timeout=20) as r:
            return r.status, r.headers.get("Content-Type"), r.read()

    def test_a_movie_made_from_where_it_was_asked(self):
        s = self.session("tvmovie")
        self.assertEqual(server.frame_source(s, 0.5)[0], "seg00000.ts")
        self.assertEqual(server.frame_source(s, 2.5)[0], "seg00001.ts")
        self.assertEqual(server.frame_source(s, 99)[0], "seg00002.ts")  # past what's made: the newest
        code, ctype, data = self.get("/hls/tvmovie/frame.jpg?t=2.5")
        self.assertEqual((code, ctype, data[:2]), (200, "image/jpeg", b"\xff\xd8"))
        self.assertLess(len(data), 60_000)
        self.assertEqual(s.last, 123.0)  # looking isn't watching: a paused session still gets let go

    def test_the_same_segment_again_is_the_picture_kept(self):
        self.session("tvkept")
        first = self.get("/hls/tvkept/frame.jpg?t=0.2")[2]
        with mock.patch.object(server, "make_frame", side_effect=AssertionError("made again")):
            self.assertEqual(self.get("/hls/tvkept/frame.jpg?t=1.4")[2], first)

    def test_a_channel_is_a_few_segments_behind_the_newest(self):
        self.assertEqual(server.frame_source(self.session("tvlive", dur=0), 0)[0], "seg00000.ts")

    def test_a_whole_movie_only_from_segments_already_made(self):
        vod = Vod(self.dir, [(0.0, 2.0), (2.0, 4.0), (4.0, 6.0)], {1: "seg00001.ts"})
        s = self.session("tvvod", vod=vod)
        self.assertEqual(server.frame_source(s, 3.0), (1, os.path.join(self.dir, "seg00001.ts")))
        self.assertIsNone(server.frame_source(s, 5.0))  # not made yet: nothing, and nothing started
        self.assertEqual(self.get("/hls/tvvod/frame.jpg?t=5")[0], 204)
        self.assertEqual(self.get("/hls/tvvod/frame.jpg?t=3")[0], 200)

    def test_nothing_to_give_is_no_error(self):
        s = self.session("tvnone")
        for bad in ("nan", "x", "-5", "1e99"):
            self.assertIn(self.get(f"/hls/tvnone/frame.jpg?t={bad}")[0], (200, 204))
        s.hls_dir = os.path.join(self.dir, "gone")
        self.assertEqual(self.get("/hls/tvnone/frame.jpg?t=1"), (204, None, b""))
        s.hls_dir, s.frame = self.dir, None
        with mock.patch.object(server, "make_frame", return_value=None):  # ffmpeg couldn't
            self.assertEqual(self.get("/hls/tvnone/frame.jpg?t=4.5")[0], 204)
        with mock.patch.object(server, "frame_source", side_effect=RuntimeError("anything")):
            self.assertEqual(self.get("/hls/tvnone/frame.jpg?t=1")[0], 204)
        self.assertIsNone(server.make_frame(os.path.join(self.dir, "index.m3u8.nope"), False))

    def test_only_two_are_made_at_once(self):
        self.session("tvbusy")
        self.assertTrue(server._frame_runs.acquire(blocking=False))
        self.assertTrue(server._frame_runs.acquire(blocking=False))
        try:
            self.assertEqual(self.get("/hls/tvbusy/frame.jpg?t=4.5")[0], 204)
        finally:
            server._frame_runs.release()
            server._frame_runs.release()
        self.assertEqual(self.get("/hls/tvbusy/frame.jpg?t=4.5")[0], 200)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class StreamPictures(unittest.TestCase):
    """A Chromecast's cast is one MP4 stream with nothing written anywhere: what a picture needs is
    kept as it goes by (StreamFrames)."""

    @classmethod
    def setUpClass(cls):
        # 20 s the way /stream writes fMP4 (build_cmd), a keyframe a second, with sound.
        cls.mp4 = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=20",
             "-f", "lavfi", "-i", "sine=duration=20:sample_rate=48000", "-c:v", "libx264", "-preset", "ultrafast",
             "-g", "24", "-c:a", "aac", "-avoid_negative_ts", "make_zero", "-f", "mp4",
             "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"], capture_output=True, check=True).stdout

    def fed(self, step):
        f = server.StreamFrames()
        for i in range(0, len(self.mp4), step):
            f.feed(self.mp4[i:i + step])
        return f

    def test_one_fragment_every_few_seconds_is_kept_however_the_bytes_arrive(self):
        want = None
        for step in (65536, 1, 7, 4099):
            f = self.fed(step)
            self.assertFalse(f.off, step)
            times = [round(t, 1) for t, _ in f.heads]
            self.assertEqual(times, [0.0, 4.0, 8.0, 12.0, 16.0], step)
            heads = [h for _, h in f.heads]
            self.assertEqual(want or heads, heads)  # the same bytes kept whatever the chunks were
            want = heads
        self.assertLess(f.bytes, len(self.mp4) // 3)  # the first picture of each, not the fragments

    def test_a_picture_of_any_moment(self):
        f = self.fed(65536)
        self.assertEqual(round(f.at(9.5)[0]), 8)
        self.assertEqual(round(f.at(99)[0]), 16)
        self.assertEqual(round(f.at(0)[0]), 0)
        self.assertEqual(round(f.at(0, live=True)[0]), 8)  # a channel: a little behind the newest
        for t in (0, 9.5, 17):
            jpeg = server.make_frame("pipe:0", False, f.at(t)[1])
            self.assertEqual((jpeg[:2], jpeg[-2:]), (b"\xff\xd8", b"\xff\xd9"), t)
        self.assertNotEqual(server.make_frame("pipe:0", False, f.at(0)[1]), server.make_frame("pipe:0", False, f.at(17)[1]))

    def test_only_so_much_is_kept(self):
        with mock.patch.object(server.StreamFrames, "KEEP_BYTES", 30000):
            f = self.fed(65536)
        self.assertLessEqual(f.bytes, 30000 + max(len(h) for _, h in f.heads))
        self.assertEqual(round(f.heads[-1][0]), 16)  # the newest stay
        self.assertGreater(f.heads[0][0], 0)
        f.heads.popleft()
        self.assertIsNone(f.at(f.heads[0][0] - 20))  # the TV is far behind what's kept: no picture, not a wrong one

    def test_anything_unexpected_switches_it_off_and_never_raises(self):
        for junk in (b"\x00" * 64, b"not an mp4 at all" * 100, self.mp4[:700] + b"\xff" * 5000, self.mp4[40:]):
            f = server.StreamFrames()
            for i in range(0, len(junk), 100):
                f.feed(junk[i:i + 100])
            self.assertIsNone(f.at(1))
        f = self.fed(65536)
        f.clear()  # the stream ended: nothing is held on to
        self.assertEqual((f.at(5), f.bytes, len(f.heads)), (None, 0, 0))
        f.feed(self.mp4)
        self.assertIsNone(f.at(5))

    def test_over_http(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        s = server.Session("castabc", None, None)
        s.dur, s.frames, s.last = 20.0, self.fed(65536), 123.0
        server._sessions["castabc"] = s
        self.addCleanup(server._sessions.pop, "castabc", None)
        at = f"http://127.0.0.1:{srv.server_address[1]}/remux/hls/castabc/"
        with urllib.request.urlopen(at + "frame.jpg?t=9", timeout=20) as r:
            self.assertEqual((r.status, r.headers["Content-Type"], r.read()[:2]), (200, "image/jpeg", b"\xff\xd8"))
        self.assertEqual(s.last, 123.0)
        s.frames = None  # a stream nobody asked pictures of
        with urllib.request.urlopen(at + "frame.jpg?t=14", timeout=20) as r:
            self.assertEqual(r.status, 204)
        with self.assertRaises(urllib.error.HTTPError) as e:  # and it's still no HLS session
            urllib.request.urlopen(at + "index.m3u8", timeout=20)
        self.assertEqual(e.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
