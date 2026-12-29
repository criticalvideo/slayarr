"""A rewind downloaded as one MP4 (/stream?fmt=mp4) from the provider's HLS of TS: a broadcast's
clock starts high and jumps. The file has to play from 0 to the end, with the AAC's description in
its header and ffmpeg's fragment index (mfra) last. Run like the others."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def probe(path, *args):
    return json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-of", "json", *args, path]))


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class DownloadMp4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.tmp.name
        # Three 4 s stretches: 25 h into the broadcast, then back, then far ahead; the first one
        # starts in the middle of a GOP, as a catch-up cut at a clock time does.
        entries = []
        for name, offset in (("a", 90000), ("b", 3000), ("c", 93000)):
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=4",
                 "-f", "lavfi", "-i", "sine=duration=4:sample_rate=48000", "-c:v", "libx264", "-preset", "ultrafast",
                 "-bf", "2", "-g", "24", "-c:a", "aac", "-output_ts_offset", str(offset), "-muxdelay", "0",
                 "-muxpreload", "0", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0",
                 "-hls_segment_filename", os.path.join(d, name + "_%d.ts"), os.path.join(d, name + ".m3u8")], check=True)
            lines = open(os.path.join(d, name + ".m3u8")).read().split("\n")
            entries.append([x for x in lines if x.startswith("#EXTINF") or x.endswith(".ts")])
        first = os.path.join(d, "a_0.ts")
        data = open(first, "rb").read()
        packets = len(data) // 188
        open(first, "wb").write(data[:3 * 188] + data[packets // 4 * 188:])  # keeps PAT and PMT
        with open(os.path.join(d, "rewind.m3u8"), "w") as f:
            f.write("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:3\n#EXT-X-MEDIA-SEQUENCE:0\n")
            f.write("\n#EXT-X-DISCONTINUITY\n".join("\n".join(e) for e in entries))
            f.write("\n#EXT-X-ENDLIST\n")
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=d))
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{cls.http.server_port}/rewind.m3u8"
        info = server.ffprobe(url)
        cmd = server.build_cmd(url, info, 0.0, 0, None, False, None, "mp4")[0]
        cls.out = os.path.join(d, "out.mp4")
        with open(cls.out, "wb") as f:
            subprocess.run(cmd, stdout=f, stderr=subprocess.DEVNULL, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.tmp.cleanup()

    def test_the_header_says_what_the_sound_is(self):
        audio = probe(self.out, "-show_streams", "-select_streams", "a")["streams"][0]
        self.assertGreaterEqual(audio.get("extradata_size", 0), 2)

    def test_it_runs_from_0_to_the_end_without_holes(self):
        self.assertAlmostEqual(float(probe(self.out, "-show_format")["format"]["duration"]), 12, delta=1)
        for stream in ("v:0", "a:0"):
            times = [float(p["dts_time"]) for p in
                     probe(self.out, "-select_streams", stream, "-show_entries", "packet=dts_time")["packets"]]
            self.assertLess(times[0], 2, stream)
            steps = [b - a for a, b in zip(times, times[1:])]
            self.assertGreater(min(steps), 0, stream)
            self.assertLess(max(steps), 2, stream)

    def test_a_film_started_partway_keeps_the_sources_clock(self):
        # Without it, converted video (HEVC for a Chromecast) started seconds after the sound.
        info = {"duration": 60.0, "video": {"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p", "height": 720},
                "audio": [{"stream": 1, "codec": "aac"}], "subtitles": []}
        cmd = server.build_cmd("http://x/a.mkv", info, 39.0, 0, None, False, None, "mp4")[0]
        self.assertIn("-copyts", cmd)
        self.assertNotIn("delay_moov", cmd[cmd.index("-movflags") + 1])

    def test_it_ends_with_the_fragment_index(self):
        # download.js calls a converted download whole only when this is there.
        with open(self.out, "rb") as f:
            self.assertEqual(f.read()[-16:][4:8], b"mfro")


if __name__ == "__main__":
    unittest.main()
