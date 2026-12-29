import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import devlog  # noqa: E402


class DevLogs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.logs = devlog.DevLogs(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_add_and_read(self):
        self.assertTrue(self.logs.add("abc123de", "Firefox on Mac", "p1", [
            {"t": 2000, "s": "video", "m": "ended"},
            {"t": 1000, "s": "rec", "m": "player for X · http://h/idx/play/episode/1?ext=mkv&p=admin.SECRET&key=K2"},
            {"t": "bad"}]))
        self.logs.add("abc123de", None, "p2", [{"t": 1500, "s": "next", "m": "asking the app"}])
        got = self.logs.read("abc123de")
        self.assertEqual([x["t"] for x in got["lines"]], [1000, 1500, 2000], "in time order across players")
        self.assertNotIn("SECRET", got["lines"][0]["m"])
        self.assertNotIn("K2", got["lines"][0]["m"])
        self.assertEqual(got["label"], "Firefox on Mac", "kept when a later batch has none")
        self.assertEqual([x["t"] for x in self.logs.read("abc123de", since=1500)["lines"]], [2000])
        self.assertEqual([d["dev"] for d in self.logs.devices()], ["abc123de"])

    def test_bad_ids_and_clear(self):
        self.assertFalse(self.logs.add("../etc", "", "", []))
        self.assertIsNone(self.logs.read("../etc"))
        self.logs.add("abc123de", "x", "p", [{"t": 1, "s": "a", "m": "b"}])
        self.assertTrue(self.logs.clear("abc123de"))
        self.assertEqual(self.logs.devices(), [])

    def test_prune(self):
        self.logs.add("abc123de", "x", "p", [{"t": 1, "s": "a", "m": "b"}])
        self.logs.prune(now=time.time() + devlog.KEEP_DAYS * 86400 + 60)
        self.assertEqual(self.logs.devices(), [])


if __name__ == "__main__":
    unittest.main()
