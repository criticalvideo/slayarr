"""Server audio effects: the fx=/eq= whitelist, the filter chain, the commands and the switch.
Run in the image: docker run --rm -v $PWD/remux:/app -w /app --entrypoint python3 \
    slayarr-remux:local -m unittest discover -s tests"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ["WORK_DIR"] = tempfile.mkdtemp()
os.environ["INDEXER_URL"] = "http://indexer.test/idx"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


def q(**kw):
    return {k: [v] for k, v in kw.items()}


INFO = {"video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p"}, "start_time": 0.0, "duration": 600.0,
        "audio": [{"stream": 1, "index": 0, "codec": "aac", "channels": 2, "default": True},
                  {"stream": 2, "index": 1, "codec": "eac3", "channels": 6, "default": False}],
        "subtitles": []}


class ParseFx(unittest.TestCase):
    def test_tokens(self):
        fx = server.parse_fx(q(fx="boost6,level,voice"))
        self.assertEqual(fx, {"boost": 6, "level": True, "voice": True, "eq": None})
        self.assertEqual(server.fx_key(fx), "boost6,level,voice")

    def test_rejects(self):
        for bad in ("boost7", "level;x", "volume=20dB", "boost3,boost6", "level,level", "LEVEL"):
            with self.assertRaises(ValueError, msg=bad):
                server.parse_fx(q(fx=bad))
        for bad in ("1,2,3,4,5,6,7,8,9", "1,2,3,4,5,6,7,8,9,10,11", "a,0,0,0,0,0,0,0,0,0",
                    "1.5,0,0,0,0,0,0,0,0,0", "100,0,0,0,0,0,0,0,0,0", "0,0,0,0,0,0,0,0,0,0;x"):
            with self.assertRaises(ValueError, msg=bad):
                server.parse_fx(q(eq=bad))

    def test_eq_clamped_and_empty(self):
        fx = server.parse_fx(q(eq="99,-99,0,0,0,0,0,0,0,3"))
        self.assertEqual(fx["eq"], (12, -12, 0, 0, 0, 0, 0, 0, 0, 3))
        self.assertEqual(server.fx_key(fx), "eq=12,-12,0,0,0,0,0,0,0,3")
        self.assertEqual(server.fx_key(server.parse_fx(q(fx="voice,boost3", eq="1,0,0,0,0,0,0,0,0,0"))),
                         "boost3,voice;eq=1,0,0,0,0,0,0,0,0,0")
        self.assertIsNone(server.parse_fx(q(eq="0,0,0,0,0,0,0,0,0,0")))
        self.assertIsNone(server.parse_fx(q(fx="")))
        self.assertIsNone(server.parse_fx({}))
        self.assertEqual(server.fx_key(None), "")


class Chain(unittest.TestCase):
    LIMIT = "alimiter=limit=0.794:attack=5:release=50:level=0:latency=1"

    def chain(self, **kw):
        return server.fx_filter(server.parse_fx(q(**kw)))

    def test_each_token(self):
        self.assertEqual(self.chain(fx="boost3"), "aresample=ochl=stereo,volume=3dB," + self.LIMIT)
        self.assertEqual(self.chain(fx="voice"), "asidedata=mode=delete:type=DOWNMIX_INFO,"
                         "aresample=ochl=stereo:clev=2:slev=0.35," + self.LIMIT)
        self.assertEqual(self.chain(fx="level"), "aresample=ochl=stereo,acompressor=threshold=0.01:ratio=8:"
                         "knee=3.16:attack=3:release=250:makeup=11.2:detection=peak," + self.LIMIT)

    def test_eq_bands_and_order(self):
        c = self.chain(fx="boost9,level", eq="3,0,-2,0,0,0,0,0,4,5")
        self.assertEqual(c.split(","), [
            "aresample=ochl=stereo", "lowshelf=f=31:t=s:w=1:g=3", "equalizer=f=125:t=q:w=1.1:g=-2",
            "equalizer=f=8000:t=q:w=1.1:g=4", "highshelf=f=16000:t=s:w=1:g=5",
            server.FX_LEVEL, "volume=9dB", self.LIMIT])


class Versioned(unittest.TestCase):
    """A player starting again with other settings gets new addresses for the same segments."""

    def test_playlist(self):
        text = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2.0,\nseg00000.m4s\n#EXTINF:2.0,\nseg00001.ts\nvideo.m3u8\n'
        self.assertEqual(server.versioned(text, ""), text)
        self.assertEqual(server.versioned(text, "2"), '#EXTM3U\n#EXT-X-MAP:URI="init.mp4?v=2"\n#EXTINF:2.0,\n'
                         'seg00000.m4s?v=2\n#EXTINF:2.0,\nseg00001.ts?v=2\nvideo.m3u8\n')

    def test_v(self):
        self.assertEqual(server.version(q(v="3")), "3")
        for bad in ("", "a", '1"', "1\n#EXT", "1234567"):
            self.assertEqual(server.version(q(v=bad)), "", bad)


class Commands(unittest.TestCase):
    FX = {"boost": 6, "level": True, "voice": False, "eq": None}

    def test_build_cmd(self):
        for fmt in ("ts", "mp4"):
            off, _, _ = server.build_cmd("http://x/a", INFO, 0, 0, None, False, None, fmt)
            on, _, _ = server.build_cmd("http://x/a", INFO, 0, 0, None, False, None, fmt, self.FX)
            self.assertIn("copy", off[off.index("-c:a") + 1])
            self.assertEqual(on[on.index("-c:a") + 1], "aac")
            self.assertIn("-af", on)
            self.assertNotIn("-ac", on)
            self.assertNotIn("aac_adtstoasc", on)
            # Without fx the command is exactly what it was.
            self.assertEqual(off, server.build_cmd("http://x/a", INFO, 0, 0, None, False, None, fmt, None)[0])

    def test_hls_audio(self):
        track = INFO["audio"][1]
        self.assertEqual(server.hls_audio(track)[0], "copy")
        mode, args = server.hls_audio(track, fx=self.FX)
        self.assertEqual(mode, "aac+fx")
        self.assertEqual(args[:2], ["-af", server.fx_filter(self.FX)])
        self.assertEqual(server.hls_audio({"codec": "ac3", "channels": 6}, fx=self.FX)[0], "aac+fx")

    def test_hls_audio_dolby(self):
        # Surround E-AC-3 is kept for Safari; stereo E-AC-3 becomes AAC (it stalls on unmute).
        self.assertEqual(server.hls_audio({"codec": "eac3", "channels": 6})[0], "copy")
        self.assertEqual(server.hls_audio({"codec": "eac3", "channels": 2})[0], "aac")
        self.assertEqual(server.hls_audio({"codec": "ac3", "channels": 6})[0], "eac3")
        self.assertEqual(server.hls_audio({"codec": "ac3", "channels": 2})[0], "aac")
        self.assertEqual(server.hls_audio({"codec": "aac", "channels": 2})[0], "copy")

    def test_hls_and_vod(self):
        cmd = server.build_hls_cmd("http://x/a", INFO, 0, 1, None, False, "/tmp/o", True, False, self.FX)[0]
        self.assertIn("-af", cmd)
        segs = [(0.0, 6.0), (6.0, 12.0)]
        cmd = server.build_vod_cmd("http://x/a", INFO, segs, 1, 1, None, False, "/tmp/o", 0, False, self.FX)[0]
        self.assertIn("-af", cmd)
        self.assertNotIn("-af", server.build_vod_cmd("http://x/a", INFO, segs, 1, 1, None, False, "/tmp/o", 0)[0])


    def test_hevc_live_keeps_its_aac(self):
        # A 4K channel: HEVC goes into fMP4 segments, and its ADTS AAC needs the filter to fit.
        info = {"video": {"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le"},
                "audio": [{"stream": 1, "codec": "aac", "channels": 2, "index": 0}], "subtitles": []}
        cmd, _, _, amode, fmp4 = server.build_hls_cmd("http://x/a", info, 0, 0, None, True, "/tmp/o", True)
        self.assertTrue(fmp4)
        self.assertEqual(amode, "copy")
        self.assertEqual(cmd[cmd.index("-bsf:a") + 1], "aac_adtstoasc")
        h264 = dict(info, video=dict(info["video"], codec="h264", pix_fmt="yuv420p"))
        self.assertNotIn("-bsf:a", server.build_hls_cmd("http://x/a", h264, 0, 0, None, True, "/tmp/o", True)[0])  # TS keeps ADTS


@unittest.skipUnless(shutil.which(server.FFMPEG), "needs ffmpeg (run in the image)")
class Ffmpeg(unittest.TestCase):
    def run_chain(self, layout, fx):
        # Two seconds of a tone in the given layout through the whole chain, to stereo AAC.
        out = os.path.join(os.environ["WORK_DIR"], "fx.ts")
        src = f"sine=f=440:d=2,aformat=channel_layouts={layout}"
        p = subprocess.run([server.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", src,
                            *server.fx_args(fx), "-f", "mpegts", out], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = subprocess.run([server.FFPROBE, "-v", "error", "-of", "json", "-show_streams", out],
                           capture_output=True, text=True)
        a = json.loads(p.stdout)["streams"][0]
        self.assertEqual((a["codec_name"], a["channels"]), ("aac", 2), layout)

    def test_voice_on_dolby(self):
        # Speech in the centre comes up on Dolby 5.1 too, whose frames carry mix levels of their own.
        src = os.path.join(os.environ["WORK_DIR"], "dolby.mkv")
        level = {}
        for codec in ("ac3", "eac3"):
            subprocess.run([server.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            "sine=f=440:d=2,volume=-20dB,pan=5.1|FC=c0", "-c:a", codec, src], check=True)
            for voice in (False, True):
                af = server.fx_filter({"boost": 0, "level": False, "voice": voice, "eq": None})
                p = subprocess.run([server.FFMPEG, "-i", src, "-af", af + ",volumedetect", "-f", "null", "-"],
                                   capture_output=True, text=True)
                level[voice] = float(p.stderr.split("mean_volume: ")[1].split(" dB")[0])
            self.assertGreater(level[True] - level[False], 6, codec)

    def test_layouts(self):
        every = {"boost": 9, "level": True, "voice": True, "eq": (3, 0, -2, 0, 0, 0, 0, 0, 4, 5)}
        for layout in ("5.1(side)", "5.1", "7.1", "stereo", "mono"):
            self.run_chain(layout, every)


class Allowed(unittest.TestCase):
    def setUp(self):
        server._fx_flag.update(at=0.0, on=True)

    def answer(self, on):
        return mock.MagicMock(__enter__=lambda s: io.StringIO(json.dumps({"flags": {"server_audio": on}})),
                              __exit__=lambda *a: False)

    def test_env_off_wins(self):
        with mock.patch.object(server, "FEATURE_SERVER_AUDIO", False), \
                mock.patch.object(server.urllib.request, "urlopen", return_value=self.answer(True)) as u:
            self.assertFalse(server.fx_allowed())
            u.assert_not_called()

    def test_follows_indexer_and_caches(self):
        with mock.patch.object(server.urllib.request, "urlopen", return_value=self.answer(False)) as u:
            self.assertFalse(server.fx_allowed())
            self.assertFalse(server.fx_allowed())
            self.assertEqual(u.call_count, 1)
        server._fx_flag["at"] = 0.0
        with mock.patch.object(server.urllib.request, "urlopen", return_value=self.answer(True)):
            self.assertTrue(server.fx_allowed())

    def test_keeps_last_value_on_error(self):
        server._fx_flag.update(at=0.0, on=False)
        with mock.patch.object(server.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertFalse(server.fx_allowed())
        server._fx_flag.update(at=0.0, on=True)
        with mock.patch.object(server.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertTrue(server.fx_allowed())


if __name__ == "__main__":
    unittest.main()
