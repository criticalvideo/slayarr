"""Provider syncs: an empty list that comes with its categories is a bad answer, and the last
list stays (some panels send one now and then)."""

import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

CATS = [{"category_id": "1", "category_name": "FR - CLASSIQUE"}]
MOVIES = [{"name": "FR - Macadam Cowboy (1969)", "stream_id": 1, "category_id": "1"}]


class Sync(unittest.TestCase):
    def sync(self, answers):
        saved = {}
        with mock.patch.object(server, "fetch_json", lambda src=None, action=None: answers[action]), \
                mock.patch.object(server, "save_raw", lambda name, data: saved.__setitem__(name, data)):
            server.State.sync(mock.Mock(), "movie")  # its build afterwards isn't what this checks
        return saved

    def test_a_list(self):
        saved = self.sync({"get_vod_categories": CATS, "get_vod_streams": MOVIES})
        self.assertEqual(saved, {"vod_categories": CATS, "vod_streams": MOVIES})

    def test_empty_with_categories_keeps_the_last(self):
        with self.assertRaisesRegex(ValueError, "1 categories but no vod streams"):
            self.sync({"get_vod_categories": CATS, "get_vod_streams": []})

    def test_a_provider_with_none(self):
        self.assertEqual(self.sync({"get_vod_categories": [], "get_vod_streams": []}),
                         {"vod_categories": [], "vod_streams": []})


if __name__ == "__main__":
    unittest.main()
