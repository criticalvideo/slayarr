"""Today's live commands, word for word (fixtures/live_commands.json), so a change to how live
channels are made can prove what it leaves alone. Gap filling (fill=0 turns it off) has to leave
every one of these as it is.

Written once from the code as it was: python3 tests/test_golden_live.py --write
Run: cd remux && python3 -m unittest discover -s tests -p test_golden_live.py"""

import json
import os
import sys
import tempfile
import unittest

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "live_commands.json")
URL = "http://provider.test/live/u/p/1.ts"
AAC = {"stream": 1, "index": 0, "codec": "aac", "channels": 2, "default": True}
EAC3 = {"stream": 1, "index": 0, "codec": "eac3", "channels": 6, "default": True}
H264 = {"video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p"}, "start_time": 0.0, "duration": 0.0,
        "audio": [AAC], "subtitles": []}
HEVC = dict(H264, video={"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le"})
HEVC_EAC3 = dict(HEVC, audio=[EAC3])
H264_EAC3 = dict(H264, audio=[EAC3])


def cases():
    """Every way a live channel is made today: AirPlay and Safari (hls/start), a Roku (ts=1), a
    Chromecast (/stream fmt=mp4) and a browser (/stream, MPEG-TS)."""
    hls = lambda info, **k: server.build_hls_cmd(URL, info, 0.0, 0, None, k.pop("hevc", True), "/tmp/o", True, **k)  # noqa: E731
    stream = lambda info, fmt, hevc=False: server.build_cmd(URL, info, 0.0, 0, None, hevc, None, fmt)  # noqa: E731
    out = {
        "input_args live": server.input_args(URL, 0.0, "copy", live=True),
        "input_args movie": server.input_args(URL, 0.0, "copy"),
        "hls h264 (AirPlay, Safari)": hls(H264),
        "hls h264 e-ac-3": hls(H264_EAC3),
        "hls hevc (AirPlay 4K)": hls(HEVC),
        "hls hevc e-ac-3": hls(HEVC_EAC3),
        "hls hevc for a Roku (ts=1)": hls(HEVC, ts=True),
        "hls hevc, no HEVC allowed": hls(HEVC, hevc=False),
        "hls h264 aac only": hls(H264_EAC3, aac_only=True),
        "stream mp4 h264 (Chromecast)": stream(H264, "mp4"),
        "stream mp4 hevc (Chromecast)": stream(HEVC, "mp4"),
        "stream ts h264 (browser)": stream(H264, "ts"),
        "stream ts hevc (browser)": stream(HEVC, "ts", hevc=True),
    }
    for k, v in out.items():
        cmd = v[0] if isinstance(v, tuple) else v
        out[k] = ["ffmpeg" if i == 0 else str(x) for i, x in enumerate(cmd)]
    return out


class Golden(unittest.TestCase):
    def test_live_commands_are_as_they_were(self):
        with open(FIXTURE) as f:
            want = json.load(f)
        got = cases()
        self.assertEqual(sorted(got), sorted(want))
        for name in want:
            self.assertEqual(got[name], want[name], name)

    def test_a_channels_picture_is_a_few_segments_behind_the_newest(self):
        # frame_source on a live session's folder: the third newest segment, fMP4 with its header.
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "index.m3u8"), "w") as f:
            f.write("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:40\n#EXT-X-MAP:URI=\"init.mp4\"\n"
                    + "".join(f"#EXTINF:3.200000,\nseg{n:05d}.m4s\n" for n in range(40, 45)))
        s = server.Session("tvx", None, None, d)
        self.assertEqual(server.frame_source(s, 0), ("seg00042.m4s", f"concat:{d}/init.mp4|{d}/seg00042.m4s"))
        with open(os.path.join(d, "index.m3u8"), "w") as f:
            f.write("#EXTM3U\n#EXT-X-TARGETDURATION:2\n" + "".join(f"#EXTINF:1.920000,\nseg{n:05d}.ts\n" for n in range(3)))
        self.assertEqual(server.frame_source(s, 0), ("seg00000.ts", f"{d}/seg00000.ts"))


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        os.makedirs(os.path.dirname(FIXTURE), exist_ok=True)
        with open(FIXTURE, "w") as f:
            json.dump(cases(), f, indent=1)
            f.write("\n")
        print("wrote", FIXTURE)
    else:
        unittest.main()
