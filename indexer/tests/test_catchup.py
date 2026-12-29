"""Catch-up: archive days in the catalog, the provider's timeshift URL, and /play/catchup's gate."""

import datetime as dt
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from zoneinfo import ZoneInfo

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import catalog  # noqa: E402
import server  # noqa: E402
from normalize import Tagger  # noqa: E402

APP, ADMIN = "shared-key-for-tests", "admin-key-for-tests"
NOW = 1792881941  # 2026-10-24 22:45:41 UTC


class Catalog(unittest.TestCase):
    def test_archive_days(self):
        cats = [{"category_id": "1", "category_name": "USA Sports"}]
        streams = [
            {"name": "US: ESPN 4K", "stream_id": 1, "category_id": "1", "tv_archive": 0, "tv_archive_duration": 0},
            {"name": "US: ESPN FHD", "stream_id": 2, "category_id": "1", "tv_archive": 1, "tv_archive_duration": 2},
            {"name": "US: CNN", "stream_id": 3, "category_id": "1", "tv_archive": 0, "tv_archive_duration": 3},
        ]
        rows, variants = catalog.build_live(cats, streams, Tagger())
        by = {r["t"]: r for r in rows}
        self.assertEqual((by["ESPN"]["ar"], by["CNN"]["ar"]), (2, 0), "tv_archive=0 means none, whatever the days say")
        vs = variants[by["ESPN"]["id"]]
        self.assertEqual([v.get("archive") for v in vs], [None, 2], "the best (default) variant has none")
        packed = catalog.compact("live", rows)
        self.assertEqual(packed["rows"][0][packed["fields"].index("ar")], by[rows[0]["t"]]["ar"])


class Window(unittest.TestCase):
    def test_window(self):
        self.assertEqual(server.catchup_window(NOW - 3600, 0, 2, NOW), (NOW - 3600, 60), "up to now")
        self.assertEqual(server.catchup_window(NOW - 3600, 15, 2, NOW), (NOW - 3600, 15))
        self.assertEqual(server.catchup_window(NOW - 30 * 3600, 0, 2, NOW)[1], 720, "12 hours at most")
        self.assertEqual(server.catchup_window(NOW - 150, 0, 2, NOW)[1], 2)
        self.assertIsInstance(server.catchup_window(NOW - 60, 0, 2, NOW), str, "not recorded yet")
        self.assertIsInstance(server.catchup_window(NOW + 600, 0, 2, NOW), str, "the future")
        self.assertIsInstance(server.catchup_window(NOW - 2 * 86400 - 60, 0, 2, NOW), str, "older than the archive")

    def test_url(self):
        url = server.timeshift_url(934703, NOW - 3600, 60, dt.timezone.utc)
        self.assertEqual(url, "http://provider.invalid/timeshift/u/pw/60/2026-10-24:21-45/934703.m3u8")
        # The panel's own clock zone, not the viewer's or EVENT_TZ.
        self.assertIn("/2026-10-24:17-45/", server.timeshift_url(1, NOW - 3600, 60, ZoneInfo("America/New_York")))


class Gate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"
        server.STATE.variants["live"] = {"espn": [{"stream_id": 7, "quality": "4K"}, {"stream_id": 8, "quality": "FHD", "archive": 2}],
                                         "plain": [{"stream_id": 9, "quality": "HD"}]}
        server._ptz["tz"] = dt.timezone.utc  # no provider to ask

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def get(self, path, headers=None):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            with urllib.request.build_opener(NoRedirect).open(urllib.request.Request(self.base + path, headers=headers or {}), timeout=5) as r:
                return r.status, r.headers.get("Location")
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Location")

    def test_catchup(self):
        p = urllib.parse.quote(server.ACCESS.play_pass(server.ACCESS.who(APP)))
        start = int(server.time.time()) - 3600
        status, loc = self.get(f"/play/catchup/espn?start={start}&p={p}")
        self.assertEqual(status, 302)
        self.assertTrue(loc.startswith("http://provider.invalid/timeshift/u/pw/60/") and loc.endswith("/8.m3u8"), "the archive variant")
        self.assertEqual(self.get(f"/play/catchup/espn?start={start}&min=30&p={p}")[1].split("/")[6], "30")
        self.assertEqual(self.get(f"/play/catchup/espn?start={start}")[0], 403, "no pass")
        self.assertEqual(self.get(f"/play/catchup/espn?start={start}&p={p}", {"X-Forwarded-For": "1.2.3.4"})[0], 403)
        self.assertEqual(self.get(f"/play/catchup/espn?start={start}&key={ADMIN}", {"X-Forwarded-For": "1.2.3.4"})[0], 302)
        self.assertEqual(self.get(f"/play/catchup/plain?start={start}&p={p}")[0], 404, "no archive")
        self.assertEqual(self.get(f"/play/catchup/espn?start={start + 7200}&p={p}")[0], 404, "the future")
        self.assertEqual(self.get(f"/play/catchup/espn?start={start - 3 * 86400}&p={p}")[0], 404, "too old")
        self.assertEqual(self.get(f"/play/catchup/espn?start=soon&p={p}")[0], 400)
        server.ACCESS.set_flag("catchup", False)
        try:
            self.assertEqual(self.get(f"/play/catchup/espn?start={start}&p={p}")[0], 403, "feature off")
        finally:
            server.ACCESS.set_flag("catchup", True)


if __name__ == "__main__":
    unittest.main()
