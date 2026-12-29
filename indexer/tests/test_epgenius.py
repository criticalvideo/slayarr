"""EPGenius lists added to a playlist: its listings fill in channels the provider has none for (not
its filler), its logos where the provider has none, and the copy it picked plays and ranks first."""

import gzip
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import epgenius  # noqa: E402
import server  # noqa: E402
import sourcesfile  # noqa: E402

DRIVE = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing"
LIST = """#EXTM3U url-tvg="https://github.com/someone/lists/raw/main/epg1.xml.gz"
#EXT-X-CREDENTIALS:[{"provider": "strong", "dns": "DNS", "username": "USERNAME", "password": "PASSWORD"}]
#EXTINF:0 CUID="0" tvg-name="EPGenius" tvg-id="EPGenius" tvg-logo="https://epgenius.org/logo.png" group-title="EPGenius",Play this
https://epgenius.org/intro.mp4
#EXTINF:-1 tvg-id="7" tvg-name="TNT SPORTS 1" tvg-logo="https://logos.invalid/tnt1.png" tvg-chno="7" group-title="🏉 TNT SPORT",TNT SPORTS 1
http://p.invalid:8080/live/me/secret/102.ts
#EXTINF:-1 tvg-id="8" tvg-name="ESPN" tvg-logo="https://logos.invalid/espn.png" group-title="Sports, US",ESPN
http://p.invalid:8080/live/me/secret/201.ts
#EXTINF:-1 tvg-id="9" tvg-name="NBA: NBA TV HD" tvg-logo="" group-title="🏀 NBA",NBA: NBA TV HD
http://p.invalid:8080/me/secret/301
#EXTINF:-1 tvg-id="10" tvg-name="A film" group-title="VOD",A film
http://p.invalid:8080/movie/me/secret/999.mkv
"""
NOW = 1795000000  # 2026-11-17


def when(t):
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def prog(ch, start, title, desc="", cat=None):
    return (f'<programme start="{when(start)}" stop="{when(start + 3600)}" channel="{ch}"><title>{title}</title>'
            + (f"<desc>{desc}</desc>" if desc else "") + (f"<category>{cat}</category>" if cat else "") + "</programme>")


GUIDE = ('<?xml version="1.0"?><tv>'
         '<channel id="7"><display-name>TNT SPORTS 1</display-name></channel>'
         '<channel id="8"><display-name>ESPN</display-name></channel>'
         '<channel id="9"><display-name>NBA: NBA TV HD</display-name></channel>'
         + prog("7", NOW, "UFC Fight Night", "Prochazka v Stirling", "Sports")
         + prog("7", NOW + 3600, "Premier League Review")  # no category, but real
         + prog("7", NOW + 7200, "Cine", "Programa por determinar...")
         + prog("8", NOW, "EPGenius's SportsCenter", cat="Sports")
         + prog("9", NOW, "NBA: NBA TV HD", "Counting Sheep - A NBA: NBA TV HD production for the sleepless")
         + prog("9", NOW + 3600, "DIRECTO: NBA - Knicks vs. Timberwolves", "Ended: DIRECTO: NBA - Knicks vs. Timberwolves")
         + prog("9", NOW + 7200, "NBA: NBA TV HD", "Early Bird Special - Coffee not included")
         + "</tv>").encode()
PROVIDER_GUIDE = ('<?xml version="1.0"?><tv>' + prog("espn.us", NOW, "SportsCenter", cat="Sports") + "</tv>").encode()

CATS = [{"category_id": "1", "category_name": "US | SPORTS"}]
STREAMS = [
    {"name": "US| TNT SPORTS 1 FHD", "stream_id": 101, "category_id": "1", "epg_channel_id": "", "stream_icon": ""},
    {"name": "US| TNT SPORTS 1 HD", "stream_id": 102, "category_id": "1", "epg_channel_id": "", "stream_icon": ""},
    {"name": "US| ESPN", "stream_id": 201, "category_id": "1", "epg_channel_id": "espn.us", "stream_icon": "http://p.invalid/espn.png"},
    {"name": "US| NBA TV", "stream_id": 301, "category_id": "1", "epg_channel_id": "", "stream_icon": ""},
    {"name": "US| CNN", "stream_id": 401, "category_id": "1", "epg_channel_id": "", "stream_icon": ""},
]


class Pieces(unittest.TestCase):
    def test_drive_links_become_the_file(self):
        want = "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp&export=download&confirm=t"
        self.assertEqual(epgenius.download_url(DRIVE), want)
        self.assertEqual(epgenius.download_url("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp"), want)
        self.assertEqual(epgenius.download_url("https://drive.google.com/uc?export=download&id=1AbCdEfGhIjKlMnOp"), want)
        self.assertEqual(epgenius.download_url(" https://example.invalid/list.m3u "), "https://example.invalid/list.m3u")

    def test_the_list(self):
        tvg, picks = epgenius.read_playlist(LIST)
        self.assertEqual(tvg, "https://github.com/someone/lists/raw/main/epg1.xml.gz")
        # Live channels only, by the provider's stream id (with or without "/live/"); not its intro or a film.
        self.assertEqual(picks, {"102": ["7", "https://logos.invalid/tnt1.png"], "201": ["8", "https://logos.invalid/espn.png"],
                                 "301": ["9", ""]})
        self.assertEqual(epgenius.read_playlist("<html>Sign in</html>"), (None, {}))

    def test_listings_without_filler(self):
        got = epgenius.read_listings(io.BufferedReader(io.BytesIO(gzip.compress(GUIDE))), now=NOW)
        self.assertEqual([p[2] for p in got["7"]], ["UFC Fight Night", "Premier League Review"])
        self.assertNotIn("9", got)  # made up from the channel's name, then "Ended:"
        self.assertEqual(list(epgenius.read_listings(io.BufferedReader(io.BytesIO(GUIDE)), {"8"}, now=NOW)), ["8"])


class WholeSync(unittest.TestCase):
    """A playlist with a list, synced as the scheduler does: channels, then listings."""

    def setUp(self):
        server.SOURCES[:] = [server.Source(0, "Main", "http://provider.invalid", "u", "pw", DRIVE)]
        self.addCleanup(lambda: server.SOURCES.__setitem__(slice(None), [server.Source(0, "Main", "http://provider.invalid", "u", "pw")]))
        answers = {"get_live_categories": CATS, "get_live_streams": STREAMS}
        files = {"https://drive.usercontent.google.com": LIST.encode(), "https://github.com": gzip.compress(GUIDE),
                 "http://provider.invalid/xmltv.php": PROVIDER_GUIDE}

        def fetch(url, timeout=0):
            return io.BufferedReader(io.BytesIO(next(v for k, v in files.items() if url.startswith(k))))
        for p in (mock.patch.object(server, "fetch_json", lambda src=None, action=None: answers[action]),
                  mock.patch.object(server, "fetch", fetch), mock.patch.object(server, "now_ts", lambda: NOW),
                  mock.patch.object(epgenius.dt, "datetime", mock.Mock(now=lambda tz: mock.Mock(timestamp=lambda: NOW))),
                  mock.patch.object(server.epg.dt, "datetime", mock.Mock(now=lambda tz: mock.Mock(timestamp=lambda: NOW),
                                                                          strptime=server.epg.dt.datetime.strptime))):
            p.start()
            self.addCleanup(p.stop)
        self.state = server.State()
        self.state.sync("live")
        self.state.sync("epg")
        self.rows = {r["t"]: r for r in self.state.rows["live"]}

    def test_listings_where_the_provider_has_none(self):
        tnt = self.rows["TNT SPORTS 1"]
        self.assertEqual(tnt["epg"], "epgenius:7")
        self.assertEqual([p[2] for p in self.state.guide["epgenius:7"]], ["UFC Fight Night", "Premier League Review"])
        self.assertEqual(self.state.status["epg"]["epgenius"], 1)
        # The provider's own listings stay; filler gives none; a channel not on the list is untouched.
        self.assertEqual([p[2] for p in self.state.guide["espn.us"]], ["SportsCenter"])
        self.assertIsNone(self.rows["NBA TV"]["epg"] and self.state.guide.get(self.rows["NBA TV"]["epg"]))
        self.assertIsNone(self.rows["CNN"]["epg"])

    def test_his_pick_plays_first_and_ranks_first(self):
        tnt = self.rows["TNT SPORTS 1"]
        self.assertEqual([v["stream_id"] for v in self.state.variants["live"][tnt["id"]]], [102, 101])  # HD, his pick, over FHD
        self.assertEqual((tnt.get("pk"), self.rows["CNN"].get("pk")), (1, None))
        import json
        payload = json.loads(gzip.decompress(self.state.snapshots["live"][1]))
        pk = payload["fields"].index("pk")
        self.assertEqual({r[1]: r[pk] for r in payload["rows"]}, {"TNT SPORTS 1": 1, "ESPN": 1, "NBA TV": 1, "CNN": 0})

    def test_logos_where_the_provider_has_none(self):
        self.assertEqual(self.rows["TNT SPORTS 1"]["img"], "https://logos.invalid/tnt1.png")
        self.assertEqual(self.rows["ESPN"]["img"], "http://p.invalid/espn.png")  # the provider's own stays

    def test_read_every_four_hours_or_when_changed(self):
        src, asked = server.SOURCES[0], []
        real = server.fetch
        with mock.patch.object(server, "fetch", lambda url, timeout=0: asked.append(url) or real(url, timeout)):
            server.sync_epgenius(src)
            self.assertEqual(asked, [])  # read in setUp a moment ago
            with mock.patch.object(server, "now_ts", lambda: NOW + 4 * 3600):
                server.sync_epgenius(src)
            self.assertEqual(len(asked), 1)
            src.epgenius = "https://drive.google.com/file/d/2ZyXwVuTsRqPoNmLk/view"  # a new link: at once
            server.sync_epgenius(src)
            self.assertEqual(len(asked), 2)

    def test_what_search_gets(self):
        import json
        now = json.loads(gzip.decompress(self.state.snapshots["now"][1]))
        self.assertIn([self.rows["TNT SPORTS 1"]["id"], "UFC Fight Night"], [r[:2] for r in now["rows"]])


class Saving(unittest.TestCase):
    def test_a_link_is_checked_and_never_shown(self):
        path = os.path.join(server.DATA_DIR, "sources.json")
        sourcesfile.save(path, [{"id": "a1", "kind": "xtream", "name": "Main", "server": "http://p.invalid", "user": "u", "pass": "pw"}])
        server.apply_sources(sourcesfile.load(path, {}))
        with mock.patch.object(sourcesfile, "check_xtream"), mock.patch.object(server, "SYNC_NOW", set()) as now, \
                mock.patch.object(server, "fetch", lambda url, timeout=0: io.BufferedReader(io.BytesIO(LIST.encode()))):
            got = server.admin_sources({"do": "save", "kind": "xtream", "n": "a1", "server": "http://p.invalid", "user": "u",
                                        "pass": "", "epgenius": DRIVE})
            self.assertIn("EPGenius: 3 channels", got["said"])
            self.assertEqual(got["list"][0]["epgenius"], True)
            self.assertNotIn(DRIVE, str(got))
            self.assertEqual(now, {"live", "epg"})
            self.assertEqual(sourcesfile.load(path, {})[0]["epgenius"], DRIVE)
            got = server.admin_sources({"do": "save", "kind": "xtream", "n": "a1", "server": "http://p.invalid", "user": "u",
                                        "pass": "", "epgenius": "off"})
            self.assertNotIn("epgenius", got["list"][0])
        # The Manual setup's download, pasted: read as it is, nothing fetched.
        with mock.patch.object(sourcesfile, "check_xtream"), mock.patch.object(server, "SYNC_NOW", set()), \
                mock.patch.object(server, "fetch", mock.Mock(side_effect=AssertionError("fetched"))):
            got = server.admin_sources({"do": "save", "kind": "xtream", "n": "a1", "server": "http://p.invalid", "user": "u",
                                        "pass": "", "epgenius": LIST})
            self.assertIn("EPGenius: 3 channels", got["said"])
            self.assertNotIn("p.invalid:8080", str(got))
            server.apply_sources(sourcesfile.load(path, {}))
            server.sync_epgenius(server.SOURCES[0])
            self.assertEqual(server.picks_of(server.SOURCES[0])["102"], ["7", "https://logos.invalid/tnt1.png"])
        with mock.patch.object(sourcesfile, "check_xtream"), mock.patch.object(server, "SYNC_NOW", set()), \
                mock.patch.object(server, "fetch", lambda url, timeout=0: io.BufferedReader(io.BytesIO(b"<html>Sign in</html>"))):
            with self.assertRaisesRegex(sourcesfile.Failure, "isn't an EPGenius list"):
                server.admin_sources({"do": "save", "kind": "xtream", "n": "a1", "server": "http://p.invalid", "user": "u",
                                      "pass": "", "epgenius": DRIVE})
        server.apply_sources(sourcesfile.load(path, {}))


if __name__ == "__main__":
    unittest.main()
