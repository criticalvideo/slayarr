"""The keyframe index read that starts with /probe (index_early): only for files that have one,
and from the provider only while a second connection is spare. Run like the others."""

import os
import sys
import tempfile
import threading
import unittest

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
os.environ.setdefault("INDEXER_URL", "http://indexer.test/idx")  # as test_fx.py, whichever loads server first
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


class EarlyIndexTest(unittest.TestCase):
    def setUp(self):
        self.read, self.spare = [], True
        self.done = threading.Event()
        self.saved = server.keyframe_index, server.spare_connection
        server.keyframe_index = lambda url: (self.read.append(url), self.done.set())
        server.spare_connection = lambda: self.spare

    def tearDown(self):
        server.keyframe_index, server.spare_connection = self.saved

    def early(self, url):
        server.index_early(url)
        self.done.wait(1)
        for t in threading.enumerate():
            if t is not threading.main_thread() and t.daemon:
                t.join(1)

    def test_a_file_with_an_index(self):
        self.early("http://127.0.0.1:9193/idx/play/episode/1?ext=mkv&p=x")
        self.assertEqual(len(self.read), 1)

    def test_not_live_or_ts(self):
        self.early("http://127.0.0.1:9193/idx/play/live/1?p=x")
        self.early("http://127.0.0.1:9193/idx/play/movie/1?ext=ts&p=x")
        self.assertEqual(self.read, [])

    def test_waits_for_a_spare_connection(self):
        self.spare = False
        self.early("http://127.0.0.1:9193/idx/play/movie/1?ext=mp4&p=x")
        self.assertEqual(self.read, [])

    def test_plex_any_time(self):
        self.spare = False
        self.early("http://127.0.0.1:9193/idx/play/movie/px123?ext=mkv&p=x")
        self.assertEqual(len(self.read), 1)


if __name__ == "__main__":
    unittest.main()
