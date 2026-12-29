"""Several sources: playlists, Plex, Jellyfin and Emby merged into one catalog, channels kept
apart with their playlist in the id, guide listings for search, and play links that know where
each copy lives."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://one.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import catalog  # noqa: E402
import epg  # noqa: E402
import mediaserver  # noqa: E402
import plex  # noqa: E402
import server  # noqa: E402
from normalize import Tagger  # noqa: E402

TAGGER = Tagger()
# Two playlists and a Jellyfin, whatever .env the server module was first imported with.
TWO = [server.Source(0, "Omega", "http://one.invalid", "u", "pw"), server.Source(1, "Trex", "http://two.invalid", "u2", "pw2")]


def setUpModule():
    for name, value in (("SOURCES", TWO), ("MEDIA", {"jf0": {"name": "Jellyfin", "url": "http://jelly.invalid", "key": "k"}})):
        p = mock.patch.object(server, name, value)
        p.start()
        unittest.addModuleCleanup(p.stop)
CATS = [{"category_id": "1", "category_name": "EN - MOVIES"}]


def movies(*names, base=1):
    return catalog.build_movies(CATS, [{"name": n, "stream_id": base + i, "category_id": "1"} for i, n in enumerate(names)], TAGGER, {"en"})


class Merge(unittest.TestCase):
    def test_one_row_with_every_copy(self):
        a, b = movies("EN - The Departed (2006) 4K", "EN - Heat (1995)"), movies("EN - The Departed (2006)", base=100)
        rows, variants = catalog.merge_vod([(*a, 0), (*b, 1)])
        departed = next(r for r in rows if r["t"] == "The Departed")
        self.assertEqual(len(rows), 2)
        self.assertEqual(departed["id"], a[0][0]["id"] if a[0][0]["t"] == "The Departed" else a[0][1]["id"])  # the main list's id stays
        self.assertEqual([(v["stream_id"], v.get("s")) for v in variants[departed["id"]]], [(100, 1), (1, None)])  # 1080p before 4K
        self.assertEqual((departed["n"], departed["q"]), (2, 4))

    def test_one_list_is_never_merged_with_itself(self):
        a = movies("EN - Hamlet (1996)", "EN - Hamlet (1996) [Director's Cut]")
        self.assertEqual(len(catalog.merge_vod([(*a, 0)])[0]), len(a[0]))

    def test_no_year_joins_the_one_year(self):
        a, b = movies("EN - Die Hard (1988)"), movies("EN - Die Hard", base=50)
        rows, variants = catalog.merge_vod([(*a, 0), (*b, 1)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["y"], 1988)
        self.assertEqual(len(variants[rows[0]["id"]]), 2)

    def test_two_years_stay_apart(self):
        a, b = movies("EN - The Office (2001)", "EN - The Office (2005)"), movies("EN - The Office", base=50)
        self.assertEqual(len(catalog.merge_vod([(*a, 0), (*b, 1)])[0]), 3)

    def test_plex_joins_the_playlist_row(self):
        a = movies("EN - Heat (1995)")
        p = plex.rows("0123abcd", "Plex · Movies", [plex.slim({"ratingKey": "9", "title": "Heat", "year": 1995,
                                                              "Media": [{"videoResolution": "1080", "Part": [{"key": "/p/1.mkv", "container": "mkv"}]}]})], "movie")
        rows, variants = catalog.merge_vod([(*a, 0), (*p, 0)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(variants[rows[0]["id"]][1].get("px") or variants[rows[0]["id"]][0].get("px"), "px0123abcd_9")
        self.assertIn("plex", rows[0]["k"])

    def test_channels_keep_their_playlist(self):
        cats = [{"category_id": "1", "category_name": "US| SPORTS"}]
        one = catalog.build_live(cats, [{"name": "US: ESPN FHD", "stream_id": 1, "category_id": "1", "epg_channel_id": "espn.us"}], TAGGER, {"en"})
        two = catalog.build_live(cats, [{"name": "US: ESPN HD", "stream_id": 7, "category_id": "1", "epg_channel_id": "espn.us"}], TAGGER, {"en"})
        rows, variants = catalog.join_live([(*one, 0), (*two, 1)])
        self.assertEqual([r["id"] for r in rows], [one[0][0]["id"], "s1_" + two[0][0]["id"]])
        self.assertEqual(variants["s1_" + two[0][0]["id"]], [{"stream_id": 7, "quality": "HD", "s": 1}])


class Listings(unittest.TestCase):
    def test_one_row_per_title_per_channel(self):
        live = [{"id": "a", "epg": "fs1.us", "x": False}, {"id": "s1_b", "epg": "fs1.us", "x": False},
                {"id": "c", "epg": "pl.motowizja", "x": True}]
        guide = {"fs1.us": [(100, 200, "Indy NXT", "St. Petersburg"), (200, 300, "News", ""), (300, 400, "Indy NXT", "")],
                 "pl.motowizja": [(50, 90, "Old", ""), (500, 600, "Indy NXT: Wyścig", "")]}
        got = epg.listings(guide, live, 150, TAGGER)
        rows = {(r[0], r[1]): r for r in got["rows"]}
        self.assertEqual(rows[("a", "Indy NXT")][3], [100, 200, 300, 400])
        self.assertIn("petersburg", rows[("a", "Indy NXT")][2])
        self.assertNotIn(("c", "Old"), rows)  # over already
        self.assertEqual(got["same"], {"a": ["s1_b"]})
        self.assertEqual(got["rows"][0][1], "Indy NXT")  # soonest first

    def test_your_language_first(self):
        live = [{"id": "pl", "epg": "x", "x": True}, {"id": "en", "epg": "x", "x": False}]
        got = epg.listings({"x": [(10, 20, "Show", "")]}, live, 0)
        self.assertEqual(got["rows"][0][0], "en")
        self.assertEqual(got["same"], {"en": ["pl"]})


class MediaServers(unittest.TestCase):
    ITEM = {"Id": "abc", "Name": "Heat", "ProductionYear": 1995, "DateCreated": "2025-01-02T03:04:05.0000000Z",
            "ImageTags": {"Primary": "t"}, "MediaSources": [{"Container": "mkv", "MediaStreams": [{"Type": "Video", "Width": 1920}]}]}

    def test_rows(self):
        rows, variants = mediaserver.rows("jf0", "Jellyfin · Movies", [mediaserver.slim(self.ITEM)], "movie")
        self.assertEqual((rows[0]["id"], rows[0]["q"], rows[0]["img"]), ("jf0_abc", 3, "m:jf0:abc"))
        self.assertEqual(variants["jf0_abc"][0]["ms"], "jf0_abc")
        self.assertEqual(mediaserver.parse_id("em2_123"), ("em2", "123"))
        self.assertIsNone(mediaserver.parse_id("px0123abcd_1"))
        self.assertEqual(mediaserver.name("Blender Shorts (2006)", 2006), "Blender Shorts")  # as Jellyfin names an unmatched show
        self.assertEqual(mediaserver.name("Blade Runner 2049", 2017), "Blade Runner 2049")

    def test_seasons(self):
        eps = [{"Id": "e2", "IndexNumber": 2, "ParentIndexNumber": 1, "Name": "Two", "RunTimeTicks": 26 * 600000000,
                "MediaSources": [{"Container": "mov,mp4,m4a"}]},
               {"Id": "e1", "IndexNumber": 1, "ParentIndexNumber": 1, "Name": "One"}]
        got = mediaserver.seasons("jf0", eps)["seasons"][0]["eps"]
        self.assertEqual([e[0] for e in got], ["jf0_e1", "jf0_e2"])
        self.assertEqual((got[1][3], got[1][5]), ("mp4", 26))

    def test_stream_url_never_transcodes(self):
        self.assertEqual(server.media_url("jf0_abc", "mkv"), "http://jelly.invalid/Videos/abc/stream.mkv?static=true&api_key=k")


class Playlists(unittest.TestCase):
    def test_sources_from_env(self):
        self.assertEqual([(s.n, s.name, s.url) for s in server.SOURCES], [(0, "Omega", "http://one.invalid"), (1, "Trex", "http://two.invalid")])
        self.assertEqual(server.SOURCES[1].raw("live_streams"), "s1_live_streams")

    def test_links_say_their_playlist(self):
        self.assertEqual(server.stream_url("episode", "s1_55", "mkv"), "http://two.invalid/series/u2/pw2/55.mkv")
        self.assertEqual(server.stream_url("episode", "55", "mkv"), "http://one.invalid/series/u/pw/55.mkv")
        self.assertEqual(server.stream_url("movie", 9, "mp4", server.SOURCES[1]), "http://two.invalid/movie/u2/pw2/9.mp4")
        self.assertEqual(server.show_ids.__name__, "show_ids")

    def test_a_full_playlist_is_skipped(self):
        vs = [{"stream_id": 1, "quality": "FHD"}, {"stream_id": 2, "quality": "FHD", "s": 1}]
        server._conns.clear()
        server._leases.clear()
        self.assertEqual(server.pick(vs)["stream_id"], 1)
        server._conns[(0, 0)] = {"at": 0, "v": {"active": 2, "max": 2}}
        self.assertEqual(server.pick(vs)["stream_id"], 2)
        server._conns.clear()

    def test_the_player_says_where_it_plays_from(self):
        """/from names the copy /play would play, so the player can say it's Plex or the provider."""
        px = "px0a1b2c3d_7"
        movie = [{"stream_id": 1, "quality": "FHD"}, {"plex": "/library/parts/1/file.mkv", "px": px}, {"ms": "jf0_abc"},
                 {"stream_id": 2, "s": 1}]
        server._conns.clear()
        server._leases.clear()
        with mock.patch.dict(server.STATE.variants, {"movie": {"m": movie}}), \
                mock.patch.dict(server.PLEX, {"0a1b2c3d": {"name": "Sam's", "owned": True}}):
            self.assertEqual(server.played_from("movie", "m", {}), "IPTV · Omega")
            self.assertEqual(server.played_from("movie", "m", {"v": ["1"]}), "Plex")
            self.assertEqual(server.played_from("movie", "m", {"v": ["2"]}), "Jellyfin")
            self.assertEqual(server.played_from("movie", "m", {"v": ["3"]}), "IPTV · Trex")
            server._conns[(0, 0)] = {"at": 0, "v": {"active": 2, "max": 2}}  # the provider full: /play takes Plex's
            self.assertEqual(server.played_from("movie", "m", {}), "Plex")
            server._conns.clear()
            self.assertEqual(server.played_from("episode", px, {}), "Plex")
            server.PLEX["0a1b2c3d"] = {"name": "Mom's", "owned": False}
            self.assertEqual(server.played_from("episode", px, {}), "Plex · Mom's")
            self.assertEqual(server.played_from("episode", "s1_55", {}), "IPTV · Trex")
            self.assertEqual(server.played_from("episode", "55", {}), "IPTV · Omega")
            self.assertEqual(server.played_from("episode", "jf0_x", {}), "Jellyfin")
            self.assertIsNone(server.played_from("movie", "gone", {}))
        with mock.patch.object(server, "SOURCES", TWO[:1]):
            self.assertEqual(server.played_from("episode", "55", {}), "IPTV")  # one playlist: no name

    def test_which_playlist_a_play_link_takes_a_connection_on(self):
        """/conn, for the cast server: the playlist and its limit, or nothing for Plex and the like."""
        movie = [{"stream_id": 1}, {"plex": "/library/parts/1/file.mkv", "px": "px0a1b2c3d_7"}, {"stream_id": 2, "s": 1}]
        server._conns.clear()
        server._leases.clear()
        with mock.patch.dict(server.STATE.variants, {"movie": {"m": movie}, "live": {"c": [{"stream_id": 5, "s": 1, "archive": 2}]}}):
            self.assertEqual(server.takes("movie", "m", {}), {})  # the provider hasn't said its limit
            server._conns[(0, 0)] = {"at": 0, "v": {"active": 0, "max": 1}}
            server._conns[(1, 0)] = {"at": 0, "v": {"active": 1, "max": 3}}
            self.assertEqual(server.takes("movie", "m", {}), {"s": 0, "max": 1})
            self.assertEqual(server.takes("movie", "m", {"v": ["1"]}), {})  # Plex's copy: no connection
            self.assertEqual(server.takes("movie", "m", {"v": ["2"]}), {"s": 1, "max": 3})
            self.assertEqual(server.takes("live", "c", {}), {"s": 1, "max": 3})
            self.assertEqual(server.takes("catchup", "c", {}), {"s": 1, "max": 3})
            self.assertEqual(server.takes("episode", "s1_55", {}), {"s": 1, "max": 3})
            self.assertEqual(server.takes("episode", "px0a1b2c3d_9", {}), {})
            self.assertEqual(server.takes("movie", "gone", {}), {})
        server._conns.clear()

    def test_a_show_from_the_second_playlist(self):
        with mock.patch.dict(server.STATE.variants, {"series": {"r": [{"series_id": 5, "s": 1}, {"series_id": 6}]}}):
            self.assertEqual(server.show_ids("r"), ["s1_5", "6"])
        self.assertTrue(server.known_show("s1_5"))
        seen = []

        def fetch_json(src=None, action=None, series_id=None):
            seen.append((src.name, series_id))
            return {"episodes": {"1": [{"id": "77", "episode_num": 1, "title": "Pilot", "container_extension": "mkv"}]}}
        with mock.patch.object(server, "fetch_json", fetch_json):
            got = server.State.series_info(server.State(), "s1_5")
        self.assertEqual(seen, [("Trex", "5")])
        self.assertEqual(got["seasons"][0]["eps"][0][0], "s1_77")

    def test_each_playlists_lists_are_kept_apart(self):
        saved, asked = {}, []

        def fetch_json(src=None, action=None):
            asked.append((src.name, action))
            return [] if action.endswith("categories") else [{"name": src.name, "stream_id": 1}]
        with mock.patch.object(server, "fetch_json", fetch_json), \
                mock.patch.object(server, "save_raw", lambda name, data: saved.__setitem__(name, data)):
            server.State.sync(mock.Mock(), "movie")
        self.assertEqual(sorted(saved), ["s1_vod_categories", "s1_vod_streams", "vod_categories", "vod_streams"])
        self.assertEqual(saved["s1_vod_streams"][0]["name"], "Trex")

    def test_one_playlist_failing_keeps_the_others(self):
        saved = {}

        def fetch_json(src=None, action=None):
            if src.n == 1:
                raise OSError("down")
            return []
        state = mock.Mock()
        with mock.patch.object(server, "fetch_json", fetch_json), \
                mock.patch.object(server, "save_raw", lambda name, data: saved.__setitem__(name, data)):
            with self.assertRaisesRegex(ValueError, "Trex: down"):
                server.State.sync(state, "live")
        self.assertEqual(sorted(saved), ["live_categories", "live_streams"])
        state.build.assert_called_once_with("live")


class SourcesFile(unittest.TestCase):
    """Sources entered from the app (Settings › Sources) and kept in sources.json."""

    def test_env_copied_once(self):
        import sourcesfile
        path = os.path.join(tempfile.mkdtemp(), "sources.json")
        env = {"XTREAM_URL": "http://a.invalid/", "XTREAM_USER": "u", "XTREAM_PASS": "p", "XTREAM2_URL": "http://b.invalid",
               "XTREAM2_USER": "u2", "XTREAM2_NAME": "Trex", "PLEX_TOKEN": "t", "JELLYFIN_URL": "http://j.invalid", "JELLYFIN_KEY": "k"}
        got = sourcesfile.load(path, env)
        self.assertEqual([(e["kind"], e["name"]) for e in got], [("xtream", "Main"), ("xtream", "Trex"), ("plex", "Plex"), ("jellyfin", "Jellyfin")])
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual(sourcesfile.load(path, {}), got)  # .env isn't read again
        shown = json.dumps(sourcesfile.public(got))
        self.assertNotIn('"p"', shown)
        self.assertNotIn('"t"', shown)
        self.assertNotIn('"k"', shown)

    def test_parse_link(self):
        import sourcesfile
        self.assertEqual(sourcesfile.parse_link("http://x.invalid:8080/get.php?username=a&password=b&type=m3u_plus"), ("http://x.invalid:8080", "a", "b"))
        self.assertEqual(sourcesfile.parse_link("http://x.invalid/xc/player_api.php?username=a&password=b"), ("http://x.invalid/xc", "a", "b"))
        self.assertEqual(sourcesfile.parse_link("http://x.invalid/live/a/b/1.ts"), ("http://x.invalid", "a", "b"))
        self.assertIsNone(sourcesfile.parse_link("http://x.invalid/"))

    def test_add_edit_remove(self):
        import sourcesfile
        with mock.patch.object(server, "SOURCES_FILE", os.path.join(tempfile.mkdtemp(), "sources.json")), \
                mock.patch.object(server, "SOURCES", []), mock.patch.object(server, "MEDIA", {}), \
                mock.patch.object(server, "DATA_DIR", tempfile.mkdtemp()), \
                mock.patch.object(sourcesfile, "check_xtream") as check, mock.patch.object(server, "SYNC_NOW", set()):
            got = server.admin_sources({"do": "save", "kind": "xtream", "name": "Eagle", "link": "http://e.invalid/get.php?username=u&password=p"})
            self.assertTrue(got["ok"])
            check.assert_called_with("http://e.invalid", "u", "p")
            self.assertEqual([(s.name, s.url) for s in server.SOURCES], [("Eagle", "http://e.invalid")])
            self.assertEqual(server.SYNC_NOW, {"live", "movie", "series", "epg"})
            n = got["list"][0]["n"]
            server.admin_sources({"do": "save", "kind": "xtream", "n": n, "name": "Eagle 2", "server": "http://e.invalid", "user": "u", "pass": ""})
            check.assert_called_with("http://e.invalid", "u", "p")  # a blank password keeps the old one
            self.assertEqual(server.SOURCES[0].name, "Eagle 2")
            check.side_effect = sourcesfile.Failure("wrong username or password (the provider said no)")
            with self.assertRaises(sourcesfile.Failure):
                server.admin_sources({"do": "save", "kind": "xtream", "name": "Bad", "server": "http://x.invalid", "user": "u", "pass": "no"})
            self.assertEqual(len(server.SOURCES), 1)  # nothing kept
            server.admin_sources({"do": "remove", "n": n})
            self.assertEqual(server.SOURCES, [])
            self.assertEqual(server.admin_sources({"do": "list"})["list"], [])

    def test_public_extra_never_exposes_passwords(self):
        import sourcesfile
        entries = [
            {"id": "a1", "kind": "xtream", "name": "Main", "server": "http://a.invalid", "user": "u1", "pass": "secret1",
             "extra": [{"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "secret2", "kinds": ["live"]}]},
            {"id": "a2", "kind": "xtream", "name": "Plain", "server": "http://c.invalid", "user": "u3", "pass": "secret3"},
        ]
        pub = sourcesfile.public(entries)
        self.assertEqual(pub[0]["extra"], [{"id": "e1", "server": "http://b.invalid", "user": "u2", "kinds": ["live"]}])
        self.assertNotIn("extra", pub[1])
        dumped = json.dumps(pub)
        self.assertNotIn("secret1", dumped)
        self.assertNotIn("secret2", dumped)
        self.assertNotIn("secret3", dumped)


class LoginPool(unittest.TestCase):
    """Pooled extra logins under one Xtream source: parity checks, sync fallback, and picker."""

    def setUp(self):
        server._conns.clear()
        server._leases.clear()

    def tearDown(self):
        server._conns.clear()
        server._leases.clear()

    @staticmethod
    def _resp(obj):
        data = json.dumps(obj).encode()

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self, *a):
                return data
        return R()

    def test_source_logins_and_apply_no_resync(self):
        entries = [{"id": "a1", "kind": "xtream", "name": "Main", "server": "http://a.invalid", "user": "u1", "pass": "p1"}]
        with mock.patch.object(server, "SOURCES", []), mock.patch.object(server, "MEDIA", {}):
            self.assertEqual(server.apply_sources(entries), {"live", "movie", "series", "epg"})
            server._conns[(0, 0)] = {"at": 100.0, "v": {"active": 0, "max": 1}}
            server._leases[(0, "l1")] = {"idx": 0, "at": 100.0}
            # Adding extra logins does NOT trigger a catalog resync.
            entries[0]["extra"] = [
                {"id": "e1", "server": "", "user": "u2", "pass": "p2", "kinds": ["live"]},
                {"id": "e2", "server": "http://b.invalid/", "user": "u3", "pass": "p3"},
            ]
            self.assertEqual(server.apply_sources(entries), set())
            logins = server.SOURCES[0].logins
            self.assertEqual([(l.url, l.user, l.kinds) for l in logins], [
                ("http://a.invalid", "u1", ("live", "movie", "series")),
                ("http://a.invalid", "u2", ("live",)),
                ("http://b.invalid", "u3", ("live", "movie", "series")),
            ])
            # Removing login 1 remaps login 2's cached counts and leases to index 1.
            server._conns[(0, 2)] = {"at": 100.0, "v": {"active": 1, "max": 2}}
            server._leases[(0, "l2")] = {"idx": 2, "at": 100.0}
            entries[0]["extra"] = [entries[0]["extra"][1]]
            self.assertEqual(server.apply_sources(entries), set())
            self.assertEqual(server._conns[(0, 1)]["v"], {"active": 1, "max": 2})
            self.assertNotIn((0, 2), server._conns)
            self.assertEqual(server._leases[(0, "l2")]["idx"], 1)

    def test_sync_fallback_json_and_epg(self):
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2", "kinds": ["live"]},
            {"id": "e2", "server": "http://c.invalid", "user": "u3", "pass": "p3", "kinds": ["live", "movie", "series"]},
        ])
        calls = []

        def fake_fetch(url, timeout=120):
            calls.append(url)
            if "u1" in url:
                return self._resp({"user_info": {"auth": 0}})
            if "xmltv.php" in url:
                xml = b'<?xml version="1.0"?><tv><programme channel="espn.us" start="20261212120000 +0000" stop="20261212130000 +0000"><title>Game</title></programme></tv>'
                import io
                return io.BytesIO(xml)
            return self._resp([{"stream_id": 1, "name": "ESPN"}])

        with mock.patch.object(server, "fetch", side_effect=fake_fetch):
            # Live falls back from u1 -> u2.
            got = server.fetch_json(src, action="get_live_streams")
            self.assertEqual(got[0]["name"], "ESPN")
            self.assertTrue(any("u2" in u for u in calls))
            # Movie skips live-only u2 and falls back from u1 -> u3.
            calls.clear()
            server.fetch_json(src, action="get_vod_streams")
            self.assertFalse(any("u2" in u for u in calls))
            self.assertTrue(any("u3" in u for u in calls))
            # EPG falls back from u1 -> u2.
            calls.clear()
            st = server.State()
            with mock.patch.object(server, "SOURCES", [src]), \
                    mock.patch.object(server, "save_raw"), \
                    mock.patch.object(st, "build_now"), mock.patch.object(st, "build_listings"):
                st.sync("epg")
            self.assertTrue(any("u2" in u and "xmltv.php" in u for u in calls))

    def test_add_and_remove_login_parity(self):
        import sourcesfile
        tmp = tempfile.mkdtemp()
        raw_dir = os.path.join(tmp, "raw")
        os.makedirs(raw_dir)
        sfile = os.path.join(tmp, "sources.json")
        # 200 live channels so 1 missing is 0.5% (< 1% churn allowed).
        live_raw = [{"stream_id": i, "name": f"US: Channel {i}"} for i in range(1, 201)]
        vod_raw = [{"stream_id": i, "name": f"Movie {i}"} for i in range(1, 101)]
        ser_raw = [{"series_id": i, "name": f"Show {i}"} for i in range(1, 11)]
        eps = {"1": {"episodes": {"1": [{"id": "101"}, {"id": "102"}]}},
               "2": {"episodes": {"1": [{"id": "201"}]}},
               "3": {"episodes": {"1": [{"id": "301"}]}}}

        def responder(mode):
            def fake_fetch(url, timeout=120):
                if "action=get_live_streams" in url:
                    if mode == "bad_live":
                        return self._resp([{"stream_id": 9999, "name": "Other"}])
                    # Case/whitespace diff + 1 missing out of 200 (0.5%).
                    return self._resp([{"stream_id": i, "name": f"  us:  channel   {i} "} for i in range(2, 201)])
                if "action=get_vod_streams" in url:
                    if mode == "live_only":
                        return self._resp([{"stream_id": 9999, "name": "Different"}])
                    return self._resp(vod_raw)
                if "action=get_series_info" in url:
                    sid = url.split("series_id=")[1].split("&")[0]
                    if mode == "bad_eps" and "u2" in url:
                        return self._resp({"episodes": {"1": [{"id": "9999"}]}})
                    return self._resp(eps[sid])
                if "action=get_series" in url:
                    if mode == "live_only":
                        return self._resp([])
                    return self._resp(ser_raw)
                return self._resp({})
            return fake_fetch

        with mock.patch.object(server, "SOURCES_FILE", sfile), \
                mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "RAW_DIR", raw_dir), \
                mock.patch.object(server, "SOURCES", []), mock.patch.object(server, "MEDIA", {}), \
                mock.patch.object(server, "SYNC_NOW", set()), \
                mock.patch.object(sourcesfile, "check_xtream", return_value={"auth": 1, "max_connections": "1", "active_cons": "0"}):
            saved = server.admin_sources({"do": "save", "kind": "xtream", "name": "Main",
                                          "server": "http://a.invalid", "user": "u1", "pass": "p1"})
            sid = saved["list"][0]["n"]
            server.SYNC_NOW.clear()

            # Fresh source with no cached raw lists yet: non-empty live accepts all kinds.
            with mock.patch.object(server, "fetch", side_effect=responder("full")):
                got = server.admin_sources({"do": "addLogin", "n": sid, "link": "http://b.invalid/get.php?username=u2&password=p2"})
            self.assertTrue(got["ok"])
            self.assertEqual(got["list"][0]["extra"][0]["kinds"], ["live", "movie", "series"])
            self.assertEqual(server.SYNC_NOW, set())  # no resync!
            lid = got["list"][0]["extra"][0]["id"]
            # Remove it.
            rem = server.admin_sources({"do": "removeLogin", "n": sid, "loginId": lid})
            self.assertTrue(rem["ok"])
            self.assertNotIn("extra", rem["list"][0])
            self.assertEqual(server.SYNC_NOW, set())

            # Now cache raw lists and test full parity, live-only, bad episodes, and bad live.
            server.save_raw("live_streams", live_raw)
            server.save_raw("vod_streams", vod_raw)
            server.save_raw("series", ser_raw)

            with mock.patch.object(server, "fetch", side_effect=responder("full")):
                got = server.admin_sources({"do": "addLogin", "n": sid, "user": "u2", "pass": "p2"})
            self.assertEqual(got["said"], "✓ added u2 (live, movie, series)")
            self.assertEqual(got["list"][0]["extra"][0]["server"], "http://a.invalid")  # defaulted to parent

            # Duplicate rejected.
            with self.assertRaisesRegex(sourcesfile.Failure, "already"):
                server.admin_sources({"do": "addLogin", "n": sid, "user": "u2", "pass": "p2"})
            with self.assertRaisesRegex(sourcesfile.Failure, "already"):
                server.admin_sources({"do": "addLogin", "n": sid, "user": "u1", "pass": "p1"})

            # Live-only extra login (VOD/series don't match -> only "live").
            with mock.patch.object(server, "fetch", side_effect=responder("live_only")):
                got = server.admin_sources({"do": "addLogin", "n": sid, "server": "http://c.invalid", "user": "u3", "pass": "p3"})
            self.assertEqual(got["list"][0]["extra"][1]["kinds"], ["live"])

            # Series episode ID mismatch excludes "series" while keeping live + movie.
            with mock.patch.object(server, "fetch", side_effect=responder("bad_eps")):
                got = server.admin_sources({"do": "addLogin", "n": sid, "server": "http://d.invalid", "user": "u2", "pass": "p2"})
            self.assertEqual(got["list"][0]["extra"][2]["kinds"], ["live", "movie"])

            # Different live channel list is refused with the exact plain message.
            with mock.patch.object(server, "fetch", side_effect=responder("bad_live")):
                with self.assertRaisesRegex(sourcesfile.Failure, "This login has a different channel list than Main"):
                    server.admin_sources({"do": "addLogin", "n": sid, "server": "http://e.invalid", "user": "u5", "pass": "p5"})

            # Non-xtream or unknown parent rejected, and max 10 logins enforced.
            with self.assertRaises(sourcesfile.Failure):
                server.admin_sources({"do": "addLogin", "n": "missing", "user": "u9", "pass": "p9"})
            entries = sourcesfile.load(sfile, {})
            entries[0]["extra"] = [{"id": f"x{i}", "server": "http://a.invalid", "user": f"m{i}", "pass": "p", "kinds": ["live"]}
                                   for i in range(server.MAX_LOGINS - 1)]
            sourcesfile.save(sfile, entries)
            with self.assertRaisesRegex(sourcesfile.Failure, "10 logins"):
                server.admin_sources({"do": "addLogin", "n": sid, "user": "overflow", "pass": "p"})

    def test_login_picker_leases_kinds_and_capacity(self):
        import datetime as dt
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2", "kinds": ["live", "movie", "series"]},
            {"id": "e2", "server": "http://c.invalid", "user": "u3", "pass": "p3", "kinds": ["live"]},
        ])
        with mock.patch.object(server, "SOURCES", [src]), mock.patch.object(server, "_refresh_conns_later"):
            # Two streams started back-to-back with no provider poll yet spill across u1 -> u2 -> u3.
            u_a1 = server.stream_url("live", 10, "ts", src, lease="feed-a")
            u_a2 = server.stream_url("live", 10, "ts", src, lease="feed-a")  # pinned!
            u_b = server.stream_url("live", 20, "ts", src, lease="feed-b")
            u_c = server.stream_url("live", 30, "ts", src, lease="feed-c")
            self.assertIn("/u1/p1/", u_a1)
            self.assertEqual(u_a1, u_a2)
            self.assertIn("/u2/p2/", u_b)
            self.assertIn("/u3/p3/", u_c)

            # Drop feed-b -> catchup picks u2 (now free).
            server.drop_lease("feed-b")
            cu = server.timeshift_url(10, 1700000000, 30, dt.timezone.utc, src, lease="cu-1")
            self.assertIn("/u2/p2/", cu)

            # Movie skips live-only u3 even if u1 and u2 are busy.
            server._leases.clear()
            server._conns[(0, 0)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            server._conns[(0, 1)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            server._conns[(0, 2)] = {"at": 0.0, "v": {"active": 0, "max": 1}}
            m_url = server.stream_url("movie", 5, "mp4", src, lease="m1")
            self.assertNotIn("/u3/", m_url)

            # External usage on u1 (prov_active=1, no slayarr lease) -> live picks u2 or u3.
            server._leases.clear()
            server._conns[(0, 0)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            server._conns[(0, 1)] = {"at": 0.0, "v": {"active": 0, "max": 1}}
            server._conns[(0, 2)] = {"at": 0.0, "v": {"active": 0, "max": 1}}
            self.assertIn("/u2/p2/", server.stream_url("live", 10, "ts", src, lease="ext1"))

            # All full: prefers slayarr_active == 0 (stale provider count) over active lease.
            server._leases.clear()
            server._leases[(0, "active0")] = {"idx": 0, "at": server.time.time()}
            server._conns[(0, 0)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            server._conns[(0, 1)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            server._conns[(0, 2)] = {"at": 0.0, "v": {"active": 0, "max": 0, "expired": True}}
            self.assertIn("/u2/p2/", server.stream_url("live", 10, "ts", src, lease="surf"))

            # Pooled takes() and full(): u3 expired, u1 (live+movie+series, max 1) + u2 (live+movie+series, max 2) = 3.
            server._leases.clear()
            server._conns[(0, 0)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            server._conns[(0, 1)] = {"at": 0.0, "v": {"active": 0, "max": 2}}
            server._conns[(0, 2)] = {"at": 0.0, "v": {"active": 0, "max": 0, "expired": True}}
            self.assertFalse(server.full(0))
            with mock.patch.dict(server.STATE.variants, {"live": {"c1": [{"stream_id": 1}]}, "movie": {"m1": [{"stream_id": 2}]}}):
                self.assertEqual(server.takes("live", "c1", {}), {"s": 0, "max": 3})
                # Make u3 live-only and non-expired -> live max becomes 4, movie stays 3.
                server._conns[(0, 2)] = {"at": 0.0, "v": {"active": 0, "max": 1}}
                self.assertEqual(server.takes("live", "c1", {}), {"s": 0, "max": 4})
                self.assertEqual(server.takes("movie", "m1", {}), {"s": 0, "max": 3})
            # Mark all non-expired logins full -> full(0) is True.
            server._conns[(0, 1)] = {"at": 0.0, "v": {"active": 2, "max": 2}}
            server._conns[(0, 2)] = {"at": 0.0, "v": {"active": 1, "max": 1}}
            self.assertTrue(server.full(0))

    def test_same_lease_stays_on_iptv_instead_of_jumping_to_plex(self):
        """ffprobe + ffmpeg + seek share one lease: must stay on 1-conn IPTV instead of flipping to Plex."""
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1")
        movie = [{"stream_id": 7, "quality": "FHD"}, {"plex": "/library/parts/1/file.mkv", "px": "px0a1b2c3d_7"}]
        server._conns[(0, 0)] = {"at": server.time.time(), "v": {"active": 0, "max": 1}}
        with mock.patch.object(server, "SOURCES", [src]), \
                mock.patch.dict(server.STATE.variants, {"movie": {"m1": movie}}):
            # First request (ffprobe): picks IPTV and pins sid1 on source 0.
            v1 = server.chosen("movie", "m1", {}, lease="sid1")
            self.assertEqual(v1["stream_id"], 7)
            server.stream_url("movie", 7, "mp4", src, lease="sid1")
            # Second request (ffmpeg) with same lease: IPTV has 1/1 active lease, must STAY on IPTV!
            v2 = server.chosen("movie", "m1", {}, lease="sid1")
            self.assertEqual(v2["stream_id"], 7)
            # Even after player_api reports active=1 on source 0, same lease stays pinned to IPTV.
            server._conns[(0, 0)] = {"at": server.time.time(), "v": {"active": 1, "max": 1}}
            v3 = server.chosen("movie", "m1", {}, lease="sid1")
            self.assertEqual(v3["stream_id"], 7)
            # A DIFFERENT viewer (sid2) sees IPTV is full and spills to Plex!
            v_other = server.chosen("movie", "m1", {}, lease="sid2")
            self.assertIn("plex", v_other)

    def test_promote_extra_to_primary_dedups_and_pins_server(self):
        import sourcesfile
        tmp = tempfile.mkdtemp()
        sfile = os.path.join(tmp, "sources.json")
        initial = [{"id": "a1", "kind": "xtream", "name": "Main", "server": "http://a.invalid", "user": "u1", "pass": "p1",
                    "extra": [
                        {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2", "kinds": ["live", "movie", "series"]},
                        {"id": "e2", "server": "", "user": "u3", "pass": "p3", "kinds": ["live"]},
                    ]}]
        sourcesfile.save(sfile, initial)
        with mock.patch.object(server, "SOURCES_FILE", sfile), \
                mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "SOURCES", []), mock.patch.object(server, "MEDIA", {}), \
                mock.patch.object(server, "SYNC_NOW", set()), \
                mock.patch.object(sourcesfile, "check_xtream"):
            server.apply_sources(initial)
            got = server.admin_sources({"do": "save", "kind": "xtream", "n": "a1", "name": "Main",
                                        "server": "http://b.invalid", "user": "u2", "pass": "p2"})
            self.assertTrue(got["ok"])
            extras = got["list"][0]["extra"]
            # e1 was promoted -> removed from extra; e2 had blank server -> pinned to old server http://a.invalid.
            self.assertEqual([(x["id"], x["server"], x["user"]) for x in extras], [("e2", "http://a.invalid", "u3")])
            self.assertEqual([(l.url, l.user) for l in server.SOURCES[0].logins],
                             [("http://b.invalid", "u2"), ("http://a.invalid", "u3")])

    def test_add_login_does_not_resurrect_deleted_source(self):
        import sourcesfile
        tmp = tempfile.mkdtemp()
        raw_dir = os.path.join(tmp, "raw")
        os.makedirs(raw_dir)
        sfile = os.path.join(tmp, "sources.json")
        initial = [{"id": "a1", "kind": "xtream", "name": "Main", "server": "http://a.invalid", "user": "u1", "pass": "p1"}]
        sourcesfile.save(sfile, initial)

        def delete_mid_flight(server_url, user, pw):
            # Simulate another admin request deleting the source while check_xtream is in flight.
            sourcesfile.save(sfile, [])
            return {"auth": 1, "max_connections": "1", "active_cons": "0"}

        with mock.patch.object(server, "SOURCES_FILE", sfile), \
                mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "RAW_DIR", raw_dir), \
                mock.patch.object(server, "SOURCES", []), mock.patch.object(server, "MEDIA", {}), \
                mock.patch.object(sourcesfile, "check_xtream", side_effect=delete_mid_flight), \
                mock.patch.object(server, "fetch", return_value=self._resp([{"stream_id": 1, "name": "ESPN"}])):
            server.apply_sources(initial)
            with self.assertRaisesRegex(sourcesfile.Failure, "removed"):
                server.admin_sources({"do": "addLogin", "n": "a1", "user": "u2", "pass": "p2"})
            self.assertEqual(sourcesfile.load(sfile, {}), [], "deleted source must not be resurrected")

    def test_advisories_ep_ids_provider_tz_and_refresh_trigger(self):
        # _ep_ids supports both dict and list shapes.
        self.assertEqual(server._ep_ids({"episodes": [[{"id": 10}, {"id": 11}], [{"id": 12}]]}), {"10", "11", "12"})
        # check_login_parity skips empty series and refuses vacuous pass when all sampled series are empty.
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1")
        tmp = tempfile.mkdtemp()
        with mock.patch.object(server, "RAW_DIR", tmp):
            server.save_raw("live_streams", [{"stream_id": 1, "name": "ESPN"}])
            server.save_raw("series", [{"series_id": 1}, {"series_id": 2}])

            def empty_ser_fetch(url, timeout=120):
                if "get_live_streams" in url:
                    return self._resp([{"stream_id": 1, "name": "ESPN"}])
                if "get_vod_streams" in url:
                    return self._resp([])
                if "get_series_info" in url:
                    return self._resp({"episodes": {}})
                if "get_series" in url:
                    return self._resp([{"series_id": 1}, {"series_id": 2}])
                return self._resp({})

            with mock.patch.object(server, "fetch", side_effect=empty_ser_fetch):
                self.assertEqual(server.check_login_parity(src, server.Login("http://b.invalid", "u2", "p2"), "Main"), ["live"])

        # provider_tz skips auth=0 login and falls back to login 1.
        pooled = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2"},
        ])
        server._ptz.clear()

        def tz_fetch(url, timeout=5):
            if "u1" in url:
                return self._resp({"user_info": {"auth": 0}})
            return self._resp({"user_info": {"auth": 1}, "server_info": {"timezone": "America/New_York"}})

        with mock.patch.object(server, "fetch", side_effect=tz_fetch):
            self.assertEqual(str(server.provider_tz(pooled)), "America/New_York")
        server._ptz.clear()

        # login_for triggers non-blocking _refresh_conns_later even when _conns is empty (at == 0).
        with mock.patch.object(server, "_refresh_conns_later") as ref:
            server.login_for(pooled, "live", lease="first-play")
        ref.assert_called_once_with(pooled)


if __name__ == "__main__":
    unittest.main()
