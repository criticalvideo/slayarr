"""Converting video a device can't play: resized, HDR mapped to ordinary colours, 1080i channels
without combs, and all on the graphics card where it can. The card itself isn't needed here."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("AUTH", "none")

import server  # noqa: E402

COLOURS = ("scale=in_color_matrix=bt2020:in_range=tv,format=gbrp10le,lut3d=file=/%s.cube:interp=tetrahedral,"
           "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
           "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709")
SIZE = "scale=-2:'min(ih,1080)'"
SDR = {"stream": 0, "codec": "hevc", "pix_fmt": "yuv420p10le", "height": 2160, "fps": 23.976, "transfer": "bt709", "interlaced": False}
HDR = dict(SDR, transfer="smpte2084")
FIELDS = {"stream": 0, "codec": "mpeg2video", "pix_fmt": "yuv420p", "transfer": None, "interlaced": True}


def vf(video):
    args = server.video_args(video, "transcode")
    return args[args.index("-vf") + 1]


class OnTheCpu(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(server, "ENCODER", "x264"), mock.patch.object(server, "hdr_table", lambda t: f"/{t}.cube")):
            p.start()
            self.addCleanup(p.stop)

    def test_sdr(self):
        self.assertEqual(vf(SDR), SIZE + ",format=yuv420p")

    def test_hdr(self):
        self.assertEqual(vf(HDR), f"{SIZE},{COLOURS % 'smpte2084'}")
        self.assertEqual(vf(dict(HDR, transfer="arib-std-b67")), f"{SIZE},{COLOURS % 'arib-std-b67'}")

    def test_hdr_with_an_ffmpeg_that_cant_map_it(self):
        with mock.patch.object(server, "hdr_table", lambda t: None):
            self.assertEqual(vf(HDR), SIZE + ",format=yuv420p")

    def test_hdr_too_heavy_for_a_cpu_stays_pale(self):
        self.assertEqual(vf(dict(HDR, fps=59.94)), SIZE + ",format=yuv420p")
        self.assertIn("lut3d", vf(dict(HDR, fps=59.94, height=1080)))

    def test_interlaced(self):
        self.assertEqual(vf(FIELDS), f"bwdif=mode=send_frame:deint=interlaced,{SIZE},format=yuv420p")

    def test_a_copy_is_left_alone(self):
        self.assertEqual(server.video_args(HDR, "copy"), ["-map", "0:0", "-c:v", "copy"])


class OnTheCard(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(server, "ENCODER", "nvenc"), mock.patch.object(server, "hdr_table", lambda t: f"/{t}.cube"),
                  mock.patch.object(server, "GPU_READS", {"hevc", "mpeg2video"})):
            p.start()
            self.addCleanup(p.stop)

    def test_nothing_leaves_the_card(self):
        self.assertEqual(vf(SDR), "scale_cuda=-2:'min(ih,1080)':format=yuv420p")
        self.assertEqual(vf(FIELDS), "bwdif_cuda=mode=send_frame:deint=interlaced,scale_cuda=-2:'min(ih,1080)':format=yuv420p")
        self.assertIn("-hwaccel_output_format", server.input_args("http://x/a.mkv", 0, "transcode", SDR))

    def test_hdr_is_shrunk_there_and_mapped_here(self):
        self.assertEqual(vf(HDR), f"scale_cuda=-2:'min(ih,1080)':format=p010le,hwdownload,format=p010le,{COLOURS % 'smpte2084'}")
        self.assertEqual(vf(dict(HDR, fps=59.94)), vf(HDR))

    def test_what_the_card_cant_read_goes_the_old_way(self):
        for video in (dict(SDR, codec="h264"), dict(SDR, pix_fmt="yuv422p10le")):
            cmd = server.input_args("http://x/a.mkv", 0, "transcode", video)
            self.assertIn("-hwaccel", cmd)
            self.assertNotIn("-hwaccel_output_format", cmd)
            self.assertEqual(vf(video), SIZE + ",format=yuv420p")

    def test_av1_is_never_asked_of_the_card(self):
        av1 = dict(SDR, codec="av1")
        self.assertNotIn("-hwaccel", server.input_args("http://x/a.mkv", 0, "transcode", av1))
        self.assertEqual(vf(av1), SIZE + ",format=yuv420p")

    def test_segments_can_start_on_the_keyframes_asked_for(self):
        args = server.video_args(SDR, "transcode")
        self.assertEqual(args[args.index("-forced-idr") + 1], "1")

    def test_a_copy_uses_no_card(self):
        self.assertNotIn("-hwaccel", server.input_args("http://x/a.mkv", 0, "copy", SDR))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class ForReal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        p = mock.patch.object(server, "ENCODER", "x264")
        p.start()
        self.addCleanup(p.stop)

    def probe(self, path):
        return json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                                         capture_output=True, check=True).stdout)

    def convert(self, *make):
        src, out = os.path.join(self.dir, "in.mkv"), os.path.join(self.dir, "out.ts")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1", *make, "-y", src], check=True)
        video = server.summarize(self.probe(src))["video"]
        subprocess.run(["ffmpeg", "-v", "error", "-i", src] + server.video_args(video, "transcode") + ["-y", out], check=True)
        return video, self.probe(out)["streams"][0]

    @unittest.skipUnless(server.frame_maps(), "this ffmpeg can't map HDR")
    def test_hdr10_comes_out_in_ordinary_colours(self):
        video, out = self.convert("-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params",
                                  "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc")
        self.assertEqual(video["transfer"], "smpte2084")
        self.assertEqual((out["pix_fmt"], out["color_transfer"], out["color_space"], out["color_primaries"]),
                         ("yuv420p", "bt709", "bt709", "bt709"))

    def test_interlaced_comes_out_whole(self):
        video, out = self.convert("-vf", "setfield=tff", "-pix_fmt", "yuv420p", "-c:v", "mpeg2video", "-flags", "+ildct+ilme")
        self.assertTrue(video["interlaced"])
        self.assertEqual((out["field_order"], out["avg_frame_rate"]), ("progressive", "25/1"))


if __name__ == "__main__":
    unittest.main()
