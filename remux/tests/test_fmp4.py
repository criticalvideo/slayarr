"""HEVC copied for Apple: the VOD playlist in fMP4 (init.mp4 + .m4s) made by runs that start
anywhere, and an MKV with B-frames seeked onto the right keyframe. Run like the others."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

SEGS = [(float(a), float(a + 2)) for a in range(0, 20, 2)]


def has_x265():
    if not shutil.which("ffmpeg"):
        return False
    r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return "libx265" in r.stdout


def packets(data, stream):
    """(pts, keyframe) of one stream's packets in an MP4 given as bytes."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries",
                        "packet=pts_time,flags", "-of", "csv=p=0", "-i", "pipe:0"],
                       input=data, capture_output=True, check=True)
    out = []
    for line in r.stdout.decode().split():
        pts, flags = line.split(",")[:2]
        out.append((float(pts), flags[0] == "K"))
    return out


class Ranges(BaseHTTPRequestHandler):
    """The test file over HTTP with byte ranges, as a provider serves one."""
    data = b""

    def log_message(self, *a):
        pass

    def do_GET(self):
        start = int((self.headers.get("Range") or "bytes=0-")[6:].split("-")[0])
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(self.data) - start))
        self.send_header("Content-Range", f"bytes {start}-{len(self.data) - 1}/{len(self.data)}")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        try:
            self.wfile.write(self.data[start:])
        except (BrokenPipeError, ConnectionResetError):
            pass


@unittest.skipUnless(has_x265() and shutil.which("ffprobe"), "needs ffmpeg with libx265")
class Fmp4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.path = os.path.join(cls.tmp, "a.mkv")
        # HEVC with B-frames and a keyframe every 2 s, 5.1 AC-3 (made E-AC-3 for Apple): what a 4K
        # MKV brings. ffmpeg's own MKV puts audio ahead of each keyframe, so runs start with -ss.
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=20",
                        "-f", "lavfi", "-i", "sine=duration=20:sample_rate=48000", "-filter_complex",
                        "[1]pan=5.1|c0=c0|c1=c0|c2=c0|c3=c0|c4=c0|c5=c0[a]", "-map", "0", "-map", "[a]",
                        "-c:v", "libx265", "-pix_fmt", "yuv420p", "-x265-params", "keyint=48:min-keyint=48:bframes=3:open-gop=0:log-level=error",
                        "-c:a", "ac3", cls.path], check=True)
        raw = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                              cls.path], capture_output=True, check=True).stdout
        cls.info = server.summarize(json.loads(raw))
        with open(cls.path, "rb") as f:
            Ranges.data = f.read()
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), Ranges)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.http.server_address[1]}/a.mkv"

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=self.tmp)
        sess = server.Session("fmp4test", None, None, self.dir)

        def make_cmd(j, tag, piped=False):
            return server.build_vod_cmd(self.url, self.info, SEGS, j, 0, None, True, self.dir, tag)[0]
        self.assertEqual(server.video_plan(self.info["video"], True), "copy")
        self.vod = server.VodHls(sess, self.dir, SEGS, make_cmd, fmp4=True)

    def tearDown(self):
        self.vod.stop(now=True)

    def test_playlist_points_at_the_header(self):
        text = self.vod.playlist()
        self.assertIn('#EXT-X-VERSION:7\n', text)
        self.assertIn('#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2.000000,\nseg00000.m4s', text)
        self.assertNotIn("EXT-X-MAP", self.vod.playlist("sub0_{:05d}.vtt"))

    def test_runs_anywhere_fit_one_header(self):
        later = self.vod.fragments(5)  # a run from 10 s (a jump)
        self.assertEqual(later[4:8], b"moof")
        init = self.vod.init_mp4()
        self.assertEqual([k for k, *_ in server.mp4_boxes(init)], ["ftyp", "moov"])
        # Back before it: a second run, from 4 s, which reaches the first run's segments at 5.
        segs = {j: self.vod.fragments(j) for j in (2, 3, 4)}
        segs.update({5: later, 6: self.vod.fragments(6)})
        self.assertFalse(self.vod.warned)  # the second run's header was the same
        self.assertIn(b"dec3", init)  # the E-AC-3 entry from a run's first segment, not a broken one
        off, frame = server.FMP4_OFFSET, 1536 / 48000  # an E-AC-3 frame
        last_audio = None
        for j in range(2, 7):
            # Each segment starts on its own keyframe (in the source's time, plus the offset) and
            # holds its 2 s of frames, whichever run made it.
            video = packets(init + segs[j], "v")
            self.assertEqual(video[0], (2 * j + off, True))
            self.assertAlmostEqual(max(p for p, _ in video), 2 * j + off + 2 - 1 / 24, places=3)
            # The sound carries on with no gap or overlap, also from 4 (run 2) into 5 (run 1).
            audio = packets(init + segs[j], "a")
            if last_audio is not None:
                self.assertAlmostEqual(audio[0][0], last_audio + frame, places=3)
            last_audio = audio[-1][0]

    def test_subtitle_times_follow_the_offset(self):
        self.vod.subs = [(0, "English", "en", False)]
        self.assertIn(f"MPEGTS:{server.FMP4_OFFSET * 90000},", self.vod.vtt(0, 0, wait=0))


class Lead(unittest.TestCase):
    """ffmpeg's -ss pulls an MKV seek 3/23 s back when there are B-frames: the lead covers it."""

    def test_mkv_only(self):
        info = {"video": {"stream": 0, "codec": "h264"}, "audio": [], "subtitles": [], "container": "matroska,webm"}
        cmd = server.build_vod_cmd("http://x/a", info, SEGS, 5, 0, None, False, "/tmp/o", 0)[0]
        self.assertAlmostEqual(float(cmd[cmd.index("-ss") + 1]), 10.18, places=2)
        cmd = server.build_vod_cmd("http://x/a", dict(info, container="mov,mp4,m4a"), SEGS, 5, 0, None, False, "/tmp/o", 0)[0]
        self.assertEqual(cmd[cmd.index("-ss") + 1], "10.050")

    def test_copies_in_fmp4_our_h264_in_mpegts(self):
        # A copied H.264 may start on an I-frame that isn't IDR: Apple starts it only from MP4.
        info = {"video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p"}, "audio": [], "subtitles": []}
        cmd = server.build_vod_cmd("http://x/a", info, SEGS, 0, 0, None, True, "/tmp/o", 3)[0]
        self.assertTrue(cmd[-1].endswith("r003_%05d.mp4"))
        self.assertNotIn("hvc1", cmd)
        hevc = dict(info, video={"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le"})
        cmd = server.build_vod_cmd("http://x/a", hevc, SEGS, 0, 0, None, True, "/tmp/o", 3)[0]
        self.assertTrue(cmd[-1].endswith("r003_%05d.mp4"))
        self.assertIn("hvc1", cmd)
        # Without hevc=1 the device can't play HEVC: transcoded to H.264 (with IDR frames), MPEG-TS.
        cmd = server.build_vod_cmd("http://x/a", hevc, SEGS, 0, 0, None, False, "/tmp/o", 3)[0]
        self.assertIn("mpegts", cmd)
        self.assertTrue(cmd[-1].endswith(".ts"))


    def test_a_roku_gets_copied_video_in_mpegts(self):
        # ts=1 (/hls/start, a Roku's cast): a Roku played fMP4 HLS with the sound in the same
        # segments silently (heard on a Hisense, 2026-12-01), and HEVC in MPEG-TS with its sound.
        hevc = {"video": {"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le"}, "audio": [], "subtitles": []}
        cmd = server.build_vod_cmd("http://x/a", hevc, SEGS, 0, 0, None, True, "/tmp/o", 3, ts=True)[0]
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")  # still copied, not transcoded
        self.assertIn("mpegts", cmd)
        self.assertTrue(cmd[-1].endswith("r003_%05d.ts"))
        self.assertNotIn("hvc1", cmd)


if __name__ == "__main__":
    unittest.main()
