"""How far ahead of the player a film's segments are made before ffmpeg is paused: about 90 s
when the video is re-encoded, about ten minutes when it's copied, and then never more than
VOD_AHEAD_MB waiting unplayed. Run like the others (see test_sessions.py)."""

import os
import signal
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
os.environ.setdefault("INDEXER_URL", "http://indexer.test/idx")  # as test_fx.py, whichever loads server first
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

SEGS = [(i * 2.0, i * 2.0 + 2.0) for i in range(2000)]


class Ahead(unittest.TestCase):
    def vod(self, fmp4, made, each=1000):
        """A film with segments 0..made-1 made (each bytes apiece) by an ffmpeg still running."""
        self.dir = tempfile.mkdtemp()
        ext = "mp4" if fmp4 else "ts"
        v = server.VodHls(server.Session("x", None, None), self.dir, SEGS, None, fmp4=fmp4)
        with open(os.path.join(self.dir, "r001.csv"), "w") as f:
            for i in range(made):
                name = f"r001_{i:05d}.{ext}"
                with open(os.path.join(self.dir, name), "wb") as g:
                    g.truncate(each)
                f.write(f"{name},0,0\n")
        self.proc = mock.Mock(poll=lambda: None)
        v.run = {"tag": 1, "start": 0, "proc": self.proc, "stopped": False, "max": -1}
        return v

    def sent(self):
        return [c.args[0] for c in self.proc.send_signal.call_args_list]

    def test_reencoded_video_pauses_90_s_ahead(self):
        v = self.vod(False, server.VOD_AHEAD)
        v.flow()
        self.assertEqual(self.sent(), [])
        v = self.vod(False, server.VOD_AHEAD + 1)
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP])

    def test_copied_video_goes_on_for_ten_minutes(self):
        v = self.vod(True, server.VOD_AHEAD_COPY)
        v.flow()
        self.assertEqual(self.sent(), [])  # far past 90 s, still going
        v = self.vod(True, server.VOD_AHEAD_COPY + 1)
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP])
        v.wanted = server.VOD_AHEAD_COPY // 2  # the player's still close behind: stays paused
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP])
        v.wanted += 2  # under half of it left: on again
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP, signal.SIGCONT])

    def test_copied_video_stops_at_the_size_limit(self):
        each = int(server.VOD_AHEAD_MB * 1e6 / 100)  # 100 segments ahead are the limit
        self.assertLess(server.VOD_AHEAD, 100)
        self.assertLess(100, server.VOD_AHEAD_COPY)
        v = self.vod(True, 100, each)
        v.flow()
        self.assertEqual(self.sent(), [])
        v = self.vod(True, 102, each)
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP])
        v.wanted = 40  # 61 ahead: more than half the limit's bytes still waiting
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP])
        v.wanted = 60  # 41 ahead: under half
        v.flow()
        self.assertEqual(self.sent(), [signal.SIGSTOP, signal.SIGCONT])

    def test_never_less_than_90_s_whatever_the_size(self):
        v = self.vod(True, server.VOD_AHEAD, int(server.VOD_AHEAD_MB * 1e6))  # one segment is the whole limit
        v.flow()
        self.assertEqual(self.sent(), [])


class BackFromAPause(unittest.TestCase):
    """A pause past VOD_LET_GO stops ffmpeg (the reaper's let_go). Playing again, it's started
    where it stopped while there's still plenty made, not when the player gets to the last
    segment made (a TV on AirPlay gave up waiting there)."""

    def let_go(self, made, each=1000, by_reaper=True):
        v = Ahead.vod(self, True, made, each)
        v.ensure(0)  # the player starts, the segments made are read
        if by_reaper:
            v.let_go()
            self.assertEqual(self.proc.kill.call_count, 1)
        self.proc.poll = lambda: -9
        v._start = mock.Mock()
        return v

    def test_starts_again_with_half_still_in_hand(self):
        half = server.VOD_AHEAD_COPY // 2
        v = self.let_go(200)
        v.ensure(199 - half)  # exactly half left: nothing yet
        v._start.assert_not_called()
        v.ensure(200 - half)  # under half: on again, from the first segment not made
        v._start.assert_called_once_with(200)

    def test_counts_the_size_limit_as_flow_does(self):
        each = int(server.VOD_AHEAD_MB * 1e6 / 100)  # 100 segments ahead are the limit
        v = self.let_go(102, each)
        v.ensure(40)  # 61 ahead: more than half the limit's bytes still waiting
        v._start.assert_not_called()
        v.ensure(60)  # 41 ahead: under half
        v._start.assert_called_once_with(102)

    def test_not_for_someone_behind_the_furthest(self):
        v = self.let_go(200)
        v.ensure(190)
        v._start.reset_mock()
        v.ensure(100)  # a party's latecomer, or a look back: the front decides
        v._start.assert_not_called()

    def test_not_when_the_run_ended_by_itself(self):
        v = self.let_go(200, by_reaper=False)  # a source that fails would be started at every fetch
        v.ensure(190)
        v._start.assert_not_called()

    def test_not_past_the_end(self):
        v = self.let_go(len(SEGS))
        v.ensure(len(SEGS) - 3)
        v._start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
