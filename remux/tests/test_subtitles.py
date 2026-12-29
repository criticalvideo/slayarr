"""Text subtitles as HLS subtitle tracks: the main playlist, each track's playlist and the cues
served per segment. Run like the others (see test_sessions.py)."""

import os
import sys
import tempfile
import unittest

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

INFO = {"video": {"stream": 0, "codec": "h264"}, "audio": [{"stream": 1, "codec": "aac", "channels": 2}],
        "subtitles": [
            {"index": 0, "stream": 2, "codec": "subrip", "language": "eng", "title": None, "forced": False, "text": True},
            {"index": 1, "stream": 3, "codec": "subrip", "language": "eng", "title": "SDH", "forced": False, "text": True},
            {"index": 2, "stream": 4, "codec": "hdmv_pgs_subtitle", "language": "eng", "title": None, "forced": False, "text": False},
            {"index": 3, "stream": 5, "codec": "ass", "language": "eng", "title": None, "forced": True, "text": True},
        ]}
SEGS = [(0.0, 6.0), (6.0, 12.0), (12.0, 18.0)]


class TracksTest(unittest.TestCase):
    def test_names_languages_and_only_text(self):
        self.assertEqual(server.sub_tracks(INFO), [(0, "English", "en", False), (1, "SDH", "en", False),
                                                    (3, "English (forced)", "en", True)])

    def test_same_name_twice(self):
        info = {"subtitles": [dict(INFO["subtitles"][0]), dict(INFO["subtitles"][0], index=1, stream=3)]}
        self.assertEqual([n for _, n, _, _ in server.sub_tracks(info)], ["English", "English 2"])

    def test_every_text_track_is_written(self):
        cmd = server.build_vod_cmd("http://x/a", INFO, SEGS, 0, 0, None, False, "/tmp/o", 7)[0]
        outs = [c for c in cmd if c.endswith(".vtt")]
        self.assertEqual(outs, ["/tmp/o/subs_007_0.vtt", "/tmp/o/subs_007_1.vtt", "/tmp/o/subs_007_3.vtt"])


class PlaylistTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.vod = server.VodHls(None, self.dir, SEGS, None, server.sub_tracks(INFO), 0)

    def test_main_playlist_offers_the_tracks(self):
        text = self.vod.index()
        self.assertIn('#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",DEFAULT=NO,'
                      'AUTOSELECT=NO,FORCED=NO,URI="sub0.m3u8"', text)
        self.assertIn('AUTOSELECT=YES,FORCED=YES,URI="sub3.m3u8"', text)
        self.assertTrue(text.rstrip().endswith('#EXT-X-STREAM-INF:BANDWIDTH=8000000,SUBTITLES="subs",CLOSED-CAPTIONS=NONE\nvideo.m3u8'))

    def test_no_text_tracks_is_the_video_playlist(self):
        vod = server.VodHls(None, self.dir, SEGS, None)
        self.assertEqual(vod.index(), vod.playlist())
        self.assertIn("seg00002.ts", vod.playlist())

    def test_hdr_gets_the_video_alone(self):
        # Apple refuses HDR HEVC behind a main playlist, whatever it says; the player draws subtitles.
        vod = server.VodHls(None, self.dir, SEGS, None, server.sub_tracks(INFO), 0, fmp4=True, hdr=True)
        self.assertEqual(vod.index(), vod.playlist())
        self.assertIn('#EXT-X-MAP:URI="init.mp4"', vod.index())

    def test_a_track_turned_on_for_a_tv(self):
        # Cast from server: the TV has no menu of ours, so the playlist says which one shows.
        off, text = self.vod.index(), self.vod.index(1)
        self.assertIn('NAME="SDH",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES,FORCED=NO,URI="sub1.m3u8"', text)
        self.assertIn('NAME="English",LANGUAGE="en",DEFAULT=NO,AUTOSELECT=NO,FORCED=NO,URI="sub0.m3u8"', text)
        self.assertEqual(text.replace("DEFAULT=YES,AUTOSELECT=YES", "DEFAULT=NO,AUTOSELECT=NO"), off)  # nothing else differs
        for k in (2, 7, None):  # a picture track, one that isn't there, none: as it always was
            self.assertEqual(self.vod.index(k), off)
            self.assertEqual(self.vod.index(k, tv=True), off)

    def test_hdr_with_a_track_on_only_for_another_makers_tv(self):
        vod = server.VodHls(None, self.dir, SEGS, None, server.sub_tracks(INFO), 0, fmp4=True, hdr=True)
        self.assertEqual(vod.index(0), vod.playlist())          # Apple's own players: the video alone
        self.assertEqual(vod.index(None, tv=True), vod.playlist())  # nothing to turn on: what the TV always got
        text = vod.index(0, tv=True)
        self.assertIn('DEFAULT=YES,AUTOSELECT=YES,FORCED=NO,URI="sub0.m3u8"', text)
        self.assertIn("#EXT-X-VERSION:7", text)
        self.assertNotIn("VIDEO-RANGE", text)  # a Vizio wants CODECS with it, and plays this without either
        self.assertTrue(text.rstrip().endswith('SUBTITLES="subs",CLOSED-CAPTIONS=NONE\nvideo.m3u8'))

    def test_track_playlist_follows_the_segments(self):
        text = self.vod.playlist("sub0_{:05d}.vtt")
        self.assertIn("#EXTINF:6.000000,\nsub0_00001.vtt", text)
        self.assertTrue(text.endswith("#EXT-X-ENDLIST\n"))

    def test_cues_per_segment_across_runs(self):
        with open(os.path.join(self.dir, "subs_001_0.vtt"), "w") as f:
            f.write("WEBVTT\n\n00:01.000 --> 00:02.000\nfirst\n\n00:07.500 --> 00:08.000\nsecond\n\n")
        with open(os.path.join(self.dir, "subs_002_0.vtt"), "w") as f:  # a later run repeats one
            f.write("WEBVTT\n\n00:07.500 --> 00:08.000\nsecond\n\n00:15.000 --> 00:16.000\nthird\n\n")
        with open(os.path.join(self.dir, "subs_001_1.vtt"), "w") as f:  # another track
            f.write("WEBVTT\n\n00:07.000 --> 00:07.200\nother\n\n")
        self.vod.done = {0: "a", 1: "b", 2: "c"}
        self.vod._scan = lambda: None
        seg1 = self.vod.vtt(0, 1, wait=0)
        self.assertTrue(seg1.startswith("WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:0,LOCAL:00:00:00.000\n"))
        self.assertIn("second", seg1)
        self.assertNotIn("first", seg1)
        self.assertNotIn("third", seg1)
        self.assertNotIn("other", seg1)
        self.assertEqual(seg1.count("second"), 1)
        self.assertIn("first", self.vod.subtitles())  # /subs: the chosen track, all of it

    def test_times(self):
        self.assertEqual(server.vtt_time("04:57.756"), 297.756)
        self.assertEqual(server.vtt_time("1:00:01.500"), 3601.5)


if __name__ == "__main__":
    unittest.main()
