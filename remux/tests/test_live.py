"""How live channels are packaged for Apple's players (build_hls_cmd, hls_start).
Run in the image: docker run --rm -v $PWD/remux:/app -w /app --entrypoint python3 \
    slayarr-remux:local -m unittest discover -s tests
Each rule is there for a Safari bug found on a real phone. A change here gets checked in
Safari on a real iPhone (the simulator, the Mac and the app don't show Safari's bugs)."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

H264 = {"video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p"}, "start_time": 0.0, "duration": 0.0,
        "audio": [{"stream": 1, "index": 0, "codec": "aac", "channels": 2, "default": True}], "subtitles": []}
HEVC = dict(H264, video={"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le"})


def live(info, hevc_ok=True):
    return server.build_hls_cmd("http://x/a", info, 0, 0, None, hevc_ok, "/tmp/o", True)


class Commands(unittest.TestCase):
    def test_h264_is_mpegts(self):
        # A channel's H.264 is copied into MPEG-TS segments, the way it came. As fMP4 (2026-11-11)
        # no channel started in Safari on an iPhone.
        cmd, vmode, _, amode, fmp4 = live(H264)
        self.assertEqual((vmode, amode, fmp4), ("copy", "copy", False))
        self.assertEqual(cmd[cmd.index("-hls_segment_type") + 1], "mpegts")
        self.assertNotIn("-bsf:a", cmd)  # its AAC stays in ADTS frames (HE-AAC only reads right that way)

    def test_a_roku_gets_a_hevc_channel_in_mpegts(self):
        # ts=1: a Roku's (it plays the sound of fMP4 HLS not at all). HEVC's unit type 9 is a
        # picture, so H.264's delimiter filter mustn't touch it.
        cmd, vmode, _, _, fmp4 = server.build_hls_cmd("http://x/a", HEVC, 0, 0, None, True, "/tmp/o", True, ts=True)
        self.assertEqual((vmode, fmp4), ("copy", False))
        self.assertEqual(cmd[cmd.index("-hls_segment_type") + 1], "mpegts")
        self.assertNotIn("-bsf:v", cmd)
        self.assertNotIn("hvc1", cmd)
        self.assertEqual(live(HEVC)[4], True)  # everyone else: fMP4, as before

    def test_h264_gets_one_delimiter_a_picture(self):
        # The stream's own access unit delimiters are taken out, so ffmpeg's muxer writes one in
        # front of every picture. DAZN's come after SPS and PPS: sound alone on Apple's players.
        cmd = live(H264)[0]
        # And SPS and PPS in front of every keyframe: ABC's and DAZN's scene-cut keyframes come
        # without, and a segment that starts at one stuck a Chromecast (2026-12-04).
        self.assertEqual(cmd[cmd.index("-bsf:v") + 1], "filter_units=remove_types=9,dump_extra=freq=keyframe")
        self.assertLess(cmd.index("-bsf:v"), cmd.index("-hls_time"))  # on the HLS output, not a later one

    def test_a_segment_a_keyframe(self):
        # Live MPEG-TS is cut at every keyframe (4 s cuts left DAZN frozen 6 s on an iPhone), with a
        # list twice as long. HEVC channels (fMP4) and files with no index keep 4 s.
        cmd = live(H264)[0]
        self.assertEqual((cmd[cmd.index("-hls_time") + 1], cmd[cmd.index("-hls_list_size") + 1]), ("1.9", "20"))
        cmd = live(HEVC)[0]
        self.assertEqual((cmd[cmd.index("-hls_time") + 1], cmd[cmd.index("-hls_list_size") + 1]), ("4", "10"))
        cmd = server.build_hls_cmd("http://x/a", dict(H264, duration=600.0), 0, 0, None, True, "/tmp/o", False)[0]
        self.assertEqual((cmd[cmd.index("-hls_time") + 1], cmd[cmd.index("-hls_list_size") + 1]), ("4", "0"))

    def test_only_copied_h264(self):
        cmd, vmode, _, _, fmp4 = live(HEVC)
        self.assertEqual((vmode, fmp4), ("copy", True))  # Apple takes HEVC only in fMP4
        self.assertNotIn("-bsf:v", cmd)
        ten = dict(H264, video=dict(H264["video"], pix_fmt="yuv420p10le"))  # 10-bit H.264: we encode it
        cmd, vmode, _, _, fmp4 = live(ten)
        self.assertEqual((vmode, fmp4), ("transcode", False))
        self.assertNotIn("-bsf:v", cmd)

    def test_segments_listed(self):
        path = os.path.join(tempfile.mkdtemp(), "index.m3u8")
        self.assertEqual(server.segments_listed(path), 0)  # not written yet
        with open(path, "w") as f:
            f.write("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.004000,\nseg00000.ts\n")
        self.assertEqual(server.segments_listed(path), 1)
        with open(path, "a") as f:
            f.write("#EXTINF:3.970000,\nseg00001.ts\n")
        self.assertEqual(server.segments_listed(path), 2)


def nal_types(data):
    """The NAL unit types of an H.264 byte stream, in order (9: delimiter, 7: SPS, 8: PPS, 5: IDR, 1: slice)."""
    return [data[m.end()] & 31 for m in re.finditer(b"\x00\x00\x01", data) if m.end() < len(data)]


def x264():
    try:
        return "libx264" in subprocess.run([server.FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    except OSError:
        return False


@unittest.skipUnless(shutil.which(server.FFMPEG) and x264(), "needs ffmpeg with x264 (run in the image)")
class Ffmpeg(unittest.TestCase):
    def test_delimiter_comes_first(self):
        # A second of video with its keyframes in DAZN's order (SPS, PPS, then the delimiter),
        # through the live command's own video filter into MPEG-TS and back out.
        raw = subprocess.run([server.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=d=1:r=10:s=64x64",
                              "-c:v", "libx264", "-g", "5", "-bf", "0", "-pix_fmt", "yuv420p",
                              "-x264-params", "aud=1:repeat-headers=1", "-f", "h264", "-"], capture_output=True).stdout
        units = [u.rstrip(b"\x00") for u in re.split(b"\x00\x00\x01", raw)[1:]]
        for i in range(len(units) - 2):
            if [u[0] & 31 for u in units[i:i + 3]] == [9, 7, 8]:
                units[i:i + 3] = units[i + 1:i + 3] + units[i:i + 1]
        bad = b"".join(b"\x00\x00\x00\x01" + u for u in units)
        self.assertIn([7, 8, 9], [nal_types(bad)[i:i + 3] for i in range(len(units) - 2)])

        cmd = live(H264)[0]
        k = cmd.index("-bsf:v")

        def through(extra):
            ts = subprocess.run([server.FFMPEG, "-v", "error", "-f", "h264", "-i", "-", "-c", "copy", *extra, "-f", "mpegts", "-"],
                                input=bad, capture_output=True).stdout
            out = subprocess.run([server.FFMPEG, "-v", "error", "-f", "mpegts", "-i", "-", "-c", "copy", "-f", "h264", "-"],
                                 input=ts, capture_output=True).stdout
            return " ".join(map(str, nal_types(out)))

        fixed = through(cmd[k:k + 2])
        self.assertRegex(fixed, r"^(9 (7 8 (6 )*5|(6 )*1) ?)+$")  # every picture: the delimiter, then the rest
        self.assertEqual(fixed.count("5"), 2)                      # both keyframes are still there
        self.assertIn("7 8 9", through([]))                         # and without it the order stays wrong


def packets(data, stream):
    """One stream's packets in an MP4 given as bytes: times, sizes, flags and a hash of each."""
    r = subprocess.run([server.FFPROBE, "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts,dts,duration,size,flags",
                        "-show_data_hash", "md5", "-of", "csv=p=0", "-i", "pipe:0"], input=data, capture_output=True, check=True)
    return r.stdout.decode().split()


@unittest.skipUnless(shutil.which(server.FFMPEG) and x264(), "needs ffmpeg with x264 (run in the image)")
class Split(unittest.TestCase):
    """A live fMP4 session's two-playlist view (split_file): what Safari on an iPhone or iPad plays of a
    4K channel, where the one playlist never starts. Checked against ffmpeg's own muxed segments."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        # A session's folder as ffmpeg leaves it, small: video with B-frames, stereo AAC, 2 s segments.
        subprocess.run([server.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=d=6:r=30:s=128x72", "-f", "lavfi", "-i", "sine=d=6:r=48000",
                        "-c:v", "libx264", "-g", "30", "-bf", "2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2",
                        "-f", "hls", "-hls_time", "2", "-hls_flags", "independent_segments+temp_file", "-hls_list_size", "10",
                        "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                        "-hls_segment_filename", os.path.join(cls.dir, "seg%05d.m4s"), os.path.join(cls.dir, "index.m3u8")], check=True)
        cls.facts = {"video": {"width": 128, "height": 72, "fps": 30.0, "transfer": None}, "channels": 2}
        with open(os.path.join(cls.dir, "index.m3u8")) as f:
            cls.index = f.read()
        cls.segs = re.findall(r"(?m)^(seg\d+\.m4s)$", cls.index)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def read(self, name):
        with open(os.path.join(self.dir, name), "rb") as f:
            return f.read()

    def view(self, name):
        return server.split_file(self.dir, name, self.facts)

    def test_the_same_sound_and_picture(self):
        self.assertGreaterEqual(len(self.segs), 3)
        muxed = self.read("init.mp4") + b"".join(self.read(s) for s in self.segs)
        video = self.view("v_init.mp4") + b"".join(self.view("v_" + s) for s in self.segs)
        sound = self.view("a_init.mp4") + b"".join(self.view("a_" + s) for s in self.segs)
        self.assertEqual(packets(video, "v"), packets(muxed, "v"))
        self.assertEqual(packets(sound, "a"), packets(muxed, "a"))
        self.assertGreater(len(packets(video, "v")), 150)
        self.assertEqual((packets(video, "a"), packets(sound, "v")), ([], []))  # each holds its own track only

    def test_playlists_list_the_same_segments(self):
        for k in "va":
            self.assertEqual(self.view(k + ".m3u8").decode(),
                             self.index.replace("seg", k + "_seg").replace('URI="init.mp4"', f'URI="{k}_init.mp4"'))

    def test_main_playlist_says_what_apple_asks(self):
        text = self.view("main.m3u8").decode()
        self.assertIn('#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Audio",DEFAULT=YES,AUTOSELECT=YES,CHANNELS="2",URI="a.m3u8"', text)
        line = next(x for x in text.splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertRegex(line, r'CODECS="avc1\.[0-9a-f]{6},mp4a\.40\.2"')
        for part in ("RESOLUTION=128x72", "FRAME-RATE=30.000", "VIDEO-RANGE=SDR", 'AUDIO="a"', "CLOSED-CAPTIONS=NONE", "AVERAGE-BANDWIDTH="):
            self.assertIn(part, line)
        self.assertTrue(text.endswith("v.m3u8\n"))
        hdr = dict(self.facts, video=dict(self.facts["video"], transfer="smpte2084", fps=None))
        line = next(x for x in server.split_file(self.dir, "main.m3u8", hdr).decode().splitlines() if x.startswith("#EXT-X-STREAM-INF"))
        self.assertIn("VIDEO-RANGE=PQ", line)
        self.assertNotIn("FRAME-RATE", line)  # not said when it isn't known

    def test_only_its_own_names(self):
        for name in ("main.m3u8", "v.m3u8", "a.m3u8", "v_init.mp4", "a_init.mp4", "v_seg00012.m4s", "a_seg00000.m4s"):
            self.assertTrue(server.SPLIT_NAME.fullmatch(name), name)
        for name in ("index.m3u8", "init.mp4", "seg00001.m4s", "v_seg.m4s", "x_init.mp4", "v_seg00001.ts", "main.m3u8.bak", "subs.vtt"):
            self.assertFalse(server.SPLIT_NAME.fullmatch(name), name)

    def test_the_one_playlist_stays_as_it_was(self):
        before = {n: self.read(n) for n in os.listdir(self.dir)}
        for name in ["main.m3u8", "v.m3u8", "a.m3u8", "v_init.mp4", "a_init.mp4"] + ["v_" + s for s in self.segs] + ["a_" + s for s in self.segs]:
            self.view(name)
        self.assertEqual(before, {n: self.read(n) for n in os.listdir(self.dir)})

    def test_not_ready_yet(self):
        empty = tempfile.mkdtemp()
        for name in ("main.m3u8", "v.m3u8", "a_init.mp4", "v_seg00000.m4s"):
            with self.assertRaises(FileNotFoundError):
                server.split_file(empty, name, self.facts)

    def test_refuses_fragments_it_doesnt_know(self):
        # Offsets counted from the start of the file (tfhd flag 1) aren't what ffmpeg writes here.
        seg = bytearray(self.read(self.segs[0]))
        at = seg.index(b"tfhd") + 4
        seg[at + 3] |= 1
        with self.assertRaises(ValueError):
            server.one_track_fragments(bytes(seg), 1)


if __name__ == "__main__":
    unittest.main()
