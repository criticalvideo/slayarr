"""Seeking an MKV by jumping: the file's header plus the bytes from a keyframe's cluster
make a stream ffmpeg starts at exactly that keyframe."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import keyframes  # noqa: E402
import server  # noqa: E402


class Bytes:
    """keyframes.Remote over bytes in memory."""

    def __init__(self, data):
        self.data, self.size = data, len(data)

    def read(self, start, length):
        return self.data[start:start + length]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class Jump(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        path = os.path.join(cls.dir, "a.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=20",
                        "-c:v", "libx264", "-g", "48", "-bf", "2", path], check=True)
        with open(path, "rb") as f:
            cls.data = f.read()
        cls.times, cls.jumps = keyframes.mkv_index(Bytes(cls.data), cls.data[:keyframes.HEAD_BYTES])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_index_has_jumps(self):
        self.assertEqual(self.times[:3], [0.0, 2.0, 4.0])
        self.assertTrue(self.jumps["head"].startswith(b"\x1a\x45\xdf\xa3"))
        self.assertIn(10.0, self.jumps["at"])

    def test_not_where_other_frames_come_first(self):
        # ffmpeg's muxer puts audio ahead of the keyframe in a cluster: indistinguishable here
        # from video frames that need earlier ones, so no jumps (seeks take ffmpeg's own way).
        path = os.path.join(self.dir, "b.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-i", os.path.join(self.dir, "a.mkv"), "-f", "lavfi",
                        "-i", "sine=duration=20", "-c:v", "copy", "-c:a", "aac", path], check=True)
        with open(path, "rb") as f:
            data = f.read()
        times, jumps = keyframes.mkv_index(Bytes(data), data[:keyframes.HEAD_BYTES])
        self.assertEqual(times[:2], [0.0, 2.0])
        self.assertNotIn(10.0, (jumps or {"at": {}})["at"])

    def test_header_and_cluster_start_at_the_keyframe(self):
        at = self.jumps["at"][10.0]
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-read_intervals", "%+#1",
                            "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", "-i", "pipe:0"],
                           input=self.jumps["head"] + self.data[at:], capture_output=True, check=True)
        pts, flags = r.stdout.decode().split()[0].split(",")[:2]
        self.assertEqual((float(pts), flags[0]), (10.0, "K"))



class Feed(unittest.TestCase):
    """feed_jump picks up where it was when the provider drops the connection."""

    def test_reconnects_from_where_it_got_to(self):
        data = bytes(range(256)) * 4096  # 1 MB
        asked = []

        class Drops(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                start = int(self.headers["Range"].split("=")[1].rstrip("-"))
                asked.append(start)
                self.send_response(206)
                self.send_header("Content-Length", str(len(data) - start))
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                self.end_headers()
                # The first answer stops part way: a dropped connection.
                end = start + 300_000 if len(asked) == 1 else len(data)
                self.wfile.write(data[start:end])

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Drops)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        out = tempfile.TemporaryFile()
        proc = subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=out, bufsize=0)
        server.feed_jump(proc, f"http://127.0.0.1:{httpd.server_port}/f", b"HEAD", 1000)
        proc.wait(5)
        out.seek(0)
        self.assertEqual(out.read(), b"HEAD" + data[1000:])
        self.assertEqual(asked, [1000, 301_000])

    def test_stops_when_ffmpeg_does(self):
        proc = subprocess.Popen(["true"], stdin=subprocess.PIPE, bufsize=0)
        proc.wait()
        server.feed_jump(proc, "http://127.0.0.1:9/never", b"HEAD", 0)  # returns, no retries


class JumpTo(unittest.TestCase):
    def setUp(self):
        server._jumps["u"] = {"head": b"H", "at": {0.0: 10, 4.0: 400, 12.0: 1200}}
        self.addCleanup(server._jumps.pop, "u")

    def test_a_planned_segment_needs_its_own_keyframe(self):
        self.assertEqual(server.jump_to("u", 4.0), (4.0, b"H", 400))
        self.assertIsNone(server.jump_to("u", 6.0))  # a keyframe the cues can't jump to

    def test_a_stream_takes_the_last_one_before(self):
        self.assertEqual(server.jump_to("u", 11.5, within=10), (4.0, b"H", 400))
        self.assertIsNone(server.jump_to("u", 30.0, within=10))  # too far back: ffmpeg's own seek
        self.assertIsNone(server.jump_to("other", 5.0, within=10))


if __name__ == "__main__":
    unittest.main()
