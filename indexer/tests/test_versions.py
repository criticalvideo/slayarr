"""A show's copies (Pick a version): its versions, the seasons of the one you pick, and skip
lookups for an episode of any copy."""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "ADMIN_KEY": "admin-key-for-tests", "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

# The 4K copy (best, first) has two seasons; the HD one only the first.
EPISODES = {"502": {"1": [{"id": "9101", "episode_num": 1, "title": "Pilot"}],
                    "2": [{"id": "9201", "episode_num": 1, "title": "Season Two"}]},
            "501": {"1": [{"id": "9001", "episode_num": 1, "title": "Pilot"},
                          {"id": "9002", "episode_num": 2, "title": "Homecoming"}]},
            # A provider's placeholders: "episodes" that are pictures (.jpg), not video.
            "503": {"1": [{"id": "9301", "episode_num": 1, "title": "Real", "container_extension": "mkv"},
                          {"id": "9302", "episode_num": 2, "title": "Picture", "container_extension": "JPG"}],
                    "2": [{"id": "9401", "episode_num": 1, "title": "Picture", "container_extension": "jpg"}]}}


def fetch_json(src=None, action=None, series_id=None):
    return {"episodes": EPISODES[str(series_id)]}


class Versions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"
        server.STATE.variants["series"] = {"ra": [
            {"series_id": 502, "quality": "4K", "lang": "en", "label": "Resident Alien (2021)"},
            {"series_id": 501, "quality": "HD", "lang": "en", "label": "Resident Alien (2021)"}]}
        cls.patch = mock.patch.object(server, "fetch_json", fetch_json)
        cls.patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        cls.httpd.shutdown()

    def get(self, path):
        # The admin key the server started with (another test file may have imported it first).
        req = urllib.request.Request(self.base + path, headers={"X-Key": server.ADMIN_KEY})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)

    def seasons(self, path):
        return [(s["n"], [e[0] for e in s["eps"]]) for s in self.get(path)["seasons"]]

    def test_pictures_are_not_episodes(self):
        self.assertEqual(self.seasons("/series/503"), [(1, ["9301"])])

    def test_versions(self):
        self.assertEqual([v["quality"] for v in self.get("/variants/series/ra")], ["4K", "HD"])
        self.assertNotIn("series_id", self.get("/variants/series/ra")[0])

    def test_seasons_of_the_copy_you_pick(self):
        self.assertEqual(self.seasons("/series/ra"), [(1, ["9101"]), (2, ["9201"])])
        self.assertEqual(self.seasons("/series/ra?v=1"), [(1, ["9001", "9002"])])
        self.assertEqual(self.seasons("/series/ra?v=9"), [(1, ["9001", "9002"])])  # past the end: the last

    def test_skips_for_an_episode_of_any_copy(self):
        self.assertEqual([j["ep"] for j in server.skip_jobs("ra", "9201")], ["9201"])
        self.assertEqual([j["ep"] for j in server.skip_jobs("ra", "9001")], ["9001", "9002"])
        self.assertIsNone(server.skip_jobs("ra", "1234"))


if __name__ == "__main__":
    unittest.main()
