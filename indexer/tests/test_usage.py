import os
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import usage  # noqa: E402

UTC = ZoneInfo("UTC")
SAT = 1767398400  # Saturday 2026-01-03 00:00 UTC


class Usage(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "usage.log")
        self.u = usage.Usage(self.path)
        self.u.pruned = SAT  # no pruning unless a test asks

    def tearDown(self):
        self.dir.cleanup()

    def test_series(self):
        self.u.record(SAT + 60, 1, 4, 1)
        self.u.record(SAT + 120, 4, 4, 2)
        self.u.record(SAT + 180, 2, 4, 5)
        self.u.record(SAT + 120, 0, 4, 0)  # out of order: dropped
        self.u.record(SAT + 3700, 3, 4, 0)
        s = self.u.series(SAT, SAT + 3 * 3600, 3600, UTC)
        self.assertEqual(s, [[SAT, 4, 2, 4, 1], [SAT + 3600, 3, 0, 4, 0], [SAT + 7200]])
        again = usage.Usage(self.path)
        self.assertEqual(again.series(SAT, SAT + 3600, 3600, UTC)[0][1:], [4, 2, 4, 1], "reloaded from the file")
        self.assertEqual(list(again.ours), [1, 2, 2, 0], "ours is never more than active")

    def test_buckets_follow_the_clock(self):
        ny = ZoneInfo("America/New_York")  # UTC-5 in January
        s = self.u.series(SAT + 3600, SAT + 3600 * 13, 4 * 3600, ny)
        self.assertEqual(s[0][0] % (4 * 3600), 5 * 3600 % (4 * 3600), "at 00:00, 04:00, ... New York time")

    def test_week(self):
        for wk in range(3):  # three Saturday nights at 21:00, the limit reached on two
            base = SAT + wk * 7 * 86400 + 21 * 3600
            self.u.record(base + 60, 2, 4, 2)
            self.u.record(base + 120, 4 if wk else 3, 4, 2)
        g = self.u.week(SAT, SAT + 21 * 86400, UTC)
        self.assertEqual(g[5][21], [3, 3.67, 4, 2])
        self.assertEqual(g[5][20], [0, 0, 0, 0])

    def test_prune_and_torn_line(self):
        self.u.record(SAT, 1, 4, 0)
        with open(self.path, "a") as f:
            f.write("1767")  # a crash mid-write
        u = usage.Usage(self.path)
        u.pruned = SAT
        u.record(SAT + usage.KEEP_DAYS * 86400 + 86401, 2, 4, 0)
        self.assertEqual(list(u.ts), [SAT + usage.KEEP_DAYS * 86400 + 86401], "old samples go")
        with open(self.path) as f:
            self.assertEqual(len(f.read().splitlines()), 1, "and the file is rewritten")


if __name__ == "__main__":
    unittest.main()
