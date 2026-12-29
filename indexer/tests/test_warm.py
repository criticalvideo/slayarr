"""Warm catalogs (warm.py): a restart serves what the last build made, exactly as it made it (rows,
copies, the snapshots' versions, search, Plex routing), without building again; anything changed,
cut short or not as written is built from the raw lists as before. And stopping: SIGTERM finishes
what's being answered (up to DRAIN seconds), never waits for idle keep-alive connections."""

import gzip
import datetime as dt
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "FEATURE_KALSHI": "0"})
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import catalog  # noqa: E402
import epgenius  # noqa: E402
import mcp  # noqa: E402
import mediaserver  # noqa: E402
import plex  # noqa: E402
import server  # noqa: E402
import warm  # noqa: E402

KINDS = ("live", "movie", "series")
# 10:00 UTC: no zone an event can be read in has its midnight within an hour (a date change would
# make a warm live copy stale); tests that want one set their own.
T = int(dt.datetime(2026, 12, 21, 10, 0, tzinfo=dt.timezone.utc).timestamp())
LIVE_CATS = [{"category_id": "1", "category_name": "US| SPORTS"}, {"category_id": "2", "category_name": "US| NEWS"}]
LIVE = [
    {"name": "US| ESPN HD", "stream_id": 1, "category_id": "1", "epg_channel_id": "espn.us", "stream_icon": "http://i.invalid/espn.png",
     "tv_archive": 1, "tv_archive_duration": 3},
    {"name": "US| ESPN FHD", "stream_id": 2, "category_id": "1", "epg_channel_id": "espn.us"},
    {"name": "US| CNN", "stream_id": 3, "category_id": "2", "epg_channel_id": "cnn.us"},
    {"name": "Peacock 02: Seattle SMX @ Oct 22 01:45 PM ET", "stream_id": 4, "category_id": "1"},
]
VOD_CATS = [{"category_id": "5", "category_name": "EN - MOVIES"}]
VOD = [{"name": "EN - The Departed (2006)", "stream_id": 10, "category_id": "5", "container_extension": "mkv",
        "stream_icon": "http://i.invalid/d.jpg"},
       {"name": "EN - Spider-Man (2002)", "stream_id": 11, "category_id": "5", "container_extension": "mp4"}]
SERIES_CATS = [{"category_id": "7", "category_name": "EN - SHOWS"}]
SERIES = [{"name": "EN - Breaking Bad (2008)", "series_id": 20, "category_id": "7", "cover": "http://i.invalid/bb.jpg"}]
PLEX_ALL = {"servers": {"abc": {"name": "Plex", "uri": "http://plex.invalid", "token": "plex-secret-token", "owned": True}},
            "sections": {"abc": [
                ["movie", "Plex · Movies", [{"ratingKey": "5", "title": "The Departed", "year": 2006, "addedAt": 1, "thumb": "/t/5",
                                             "Media": [{"videoResolution": "1080", "Part": [{"key": "/library/parts/5/f.mkv", "container": "mkv"}]}]}]],
                ["show", "Plex · TV", [{"ratingKey": "6", "title": "Breaking Bad", "year": 2008, "addedAt": 1}]]]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        raw = os.path.join(self.dir, "raw")
        os.makedirs(raw)
        for p in (mock.patch.object(server, "RAW_DIR", raw),
                  mock.patch.object(server, "WARM_DIR", os.path.join(self.dir, "warm")),
                  mock.patch.object(server, "SOURCES", [server.Source(0, "Main", "http://p.invalid", "u", "pw")]),
                  mock.patch.object(server, "MEDIA", {}),
                  mock.patch.object(server, "PLEX_TOKEN", "t"),
                  mock.patch.dict(server.PLEX, {}, clear=True),
                  mock.patch.object(server, "LANGS", {"en"}),
                  mock.patch.object(server, "now_ts", return_value=T)):
            p.start()
            self.addCleanup(p.stop)
        for name, data in (("live_categories", LIVE_CATS), ("live_streams", LIVE), ("vod_categories", VOD_CATS),
                           ("vod_streams", VOD), ("series_categories", SERIES_CATS), ("series", SERIES), ("plex_all", PLEX_ALL)):
            server.save_raw(name, data)

    def cold(self):
        st = server.State()
        for k in KINDS:
            st.build(k)
        return st

    def path(self, kind):
        return os.path.join(server.WARM_DIR, kind + ".bin")


class Parity(Base):
    def test_warm_is_the_cold_build(self):
        cold = self.cold()
        server.PLEX.clear()
        st = server.State()
        with mock.patch.object(server, "load_raw", side_effect=AssertionError("read a raw list")):
            self.assertEqual([st.restore(k) for k in KINDS], [True, True, True])
        for k in KINDS:
            self.assertEqual(st.rows[k], cold.rows[k], k)
            self.assertEqual(st.variants[k], cold.variants[k], k)
            for name in (k, "art:" + k):
                self.assertEqual(st.snapshots[name], cold.snapshots[name], name)  # the same version: the apps get 204
            self.assertEqual(st.status[k]["count"], len(cold.rows[k]))
        self.assertTrue(any(r.get("ev") for r in st.rows["live"]), "an event slot")
        # Plex routing: the servers come back with the movies and shows.
        self.assertEqual(server.PLEX, PLEX_ALL["servers"])
        departed = next(r for r in st.rows["movie"] if r["t"] == "The Departed")
        self.assertGreaterEqual(departed["n"], 2)
        # Play: every copy of every row is the cold build's.
        for k in ("live", "movie"):
            for r in cold.rows[k]:
                for v in range(r.get("n") or 1):
                    q = {"v": [str(v)]}
                    with mock.patch.object(server, "STATE", cold):
                        want = server.chosen(k, r["id"], q)
                    with mock.patch.object(server, "STATE", st):
                        self.assertEqual(server.chosen(k, r["id"], q), want)
        self.assertTrue(any(v.get("plex") for v in st.variants["movie"][departed["id"]]))
        # Search: the index is made when first asked, and finds the same.
        self.assertEqual(st.search_index, {})
        for q in ("departed", "spiderman", "breaking bad", "espn", "smx"):
            self.assertEqual(mcp.tool_search({"query": q}, {"state": st}), mcp.tool_search({"query": q}, {"state": cold}), q)
            self.assertTrue(mcp.tool_search({"query": q}, {"state": st})["results"], q)

    def test_no_normalizing_on_a_warm_hit(self):
        self.cold()
        st = server.State()
        stop = AssertionError("built on a warm hit")
        with mock.patch.object(catalog, "build_live", side_effect=stop), mock.patch.object(catalog, "build_movies", side_effect=stop), \
                mock.patch.object(catalog, "build_series", side_effect=stop), mock.patch.object(catalog, "merge_vod", side_effect=stop), \
                mock.patch.object(catalog, "join_live", side_effect=stop), mock.patch.object(catalog, "compact", side_effect=stop), \
                mock.patch.object(plex, "rows", side_effect=stop), mock.patch.object(mediaserver, "rows", side_effect=stop), \
                mock.patch.object(epgenius, "patch", side_effect=stop), mock.patch.object(mcp, "build_search_index", side_effect=stop), \
                mock.patch.object(server, "load_raw", side_effect=stop):
            self.assertEqual([st.restore(k) for k in KINDS], [True, True, True])

    def test_startup_builds_when_restore_raises(self):
        cold = self.cold()
        st = server.State()
        with mock.patch.object(server, "STATE", st), mock.patch.object(st, "restore", side_effect=RuntimeError("boom")):
            self.assertEqual(server.load_catalogs(), set())
        for k in KINDS:
            self.assertEqual(st.rows[k], cold.rows[k])
            self.assertEqual(st.snapshots[k], cold.snapshots[k])

    def test_startup_falls_back_to_the_raw_lists(self):
        cold = self.cold()
        os.remove(self.path("movie"))
        with open(self.path("series"), "r+b") as f:
            f.seek(-5, 2)
            f.write(b"XXXXX")
        st = server.State()
        with mock.patch.object(server, "STATE", st):
            self.assertEqual(server.load_catalogs(), {"live"})
        for k in KINDS:
            self.assertEqual(st.rows[k], cold.rows[k])
            self.assertEqual(st.snapshots[k], cold.snapshots[k])
        # ...and the build kept a new warm copy.
        self.assertTrue(server.State().restore("movie"))


class Broken(Base):
    """Anything not exactly as written is a miss, and leaves nothing of itself behind."""

    def miss(self, kind="movie"):
        st = server.State()
        self.assertFalse(st.restore(kind))
        self.assertNotIn(kind, st.rows)
        self.assertNotIn(kind, st.snapshots)
        self.assertNotIn("art:" + kind, st.snapshots)

    def rewrite(self, kind, fix):
        """The file rewritten by fix(head, parts), with a good sha1, so only fix's change is wrong."""
        head, parts = warm.load(self.path(kind), server.warm_key(kind, {}))
        head, parts = fix(dict(head), list(parts))
        extra = {k: v for k, v in head.items() if k not in ("f", "key", "built", "sizes", "sha1")}
        warm.save(self.path(kind), head.get("key"), head.get("built"), parts, extra)
        return head

    def test_missing(self):
        self.cold()
        os.remove(self.path("movie"))
        self.miss()

    def test_cut_short(self):
        self.cold()
        with open(self.path("movie"), "r+b") as f:
            f.truncate(os.path.getsize(self.path("movie")) - 10)
        self.miss()

    def test_a_flipped_byte(self):
        self.cold()
        with open(self.path("movie"), "r+b") as f:
            f.seek(-100, 2)
            b = f.read(1)
            f.seek(-100, 2)
            f.write(bytes([b[0] ^ 1]))
        self.miss()

    def test_garbage_and_empty(self):
        self.cold()
        for junk in (b"", b"\n", b"not json\n", b"[1,2]\n", b'{"f": 1}\n', b"\x00" * 50):
            with open(self.path("movie"), "wb") as f:
                f.write(junk)
            self.miss()

    def test_header_wrong(self):
        self.cold()
        for fix in (lambda h, p: ({k: v for k, v in h.items() if k != "built"}, p),
                    lambda h, p: ({**h, "built": "yesterday"}, p),
                    lambda h, p: ({k: v for k, v in h.items() if k != "v"}, p),
                    lambda h, p: ({**h, "v": ["abc"]}, p),
                    lambda h, p: ({**h, "v": [1, 2]}, p),
                    lambda h, p: ({**h, "rows": h["rows"] + 1}, p),
                    lambda h, p: ({**h, "rows": None}, p),
                    lambda h, p: (h, p[:2]),
                    lambda h, p: (h, p + [b"\x1f\x8bmore"]),
                    lambda h, p: (h, [p[0], b"not gzip", p[2]])):
            self.cold()
            self.rewrite("movie", fix)
            self.miss()

    def test_body_valid_json_but_wrong(self):
        for body in ({"rows": "x", "variants": {}, "plex": {}}, {"rows": [], "variants": {}, "plex": {}},
                     {"rows": [1, 2], "variants": {}, "plex": {}}, {"variants": {}, "plex": {}}, [1, 2, 3],
                     {"rows": [{"id": "a"}], "variants": [], "plex": {}}, {"rows": [{"id": "a"}], "variants": {}, "plex": None}):
            self.cold()
            self.rewrite("movie", lambda h, p: ({**h, "rows": 1 if isinstance(body, dict) and isinstance(body.get("rows"), list) and len(body["rows"]) == 1 else h["rows"]},
                                                [gzip.compress(json.dumps(body).encode()), p[1], p[2]]))
            self.miss()
        self.rewrite("movie", lambda h, p: (h, [b"\x1f\x8b not really gzip", p[1], p[2]]))
        self.miss()

    def test_cant_be_written(self):
        with open(os.path.join(self.dir, "warm"), "w") as f:  # a file where the folder would be
            f.write("x")
        st = self.cold()  # builds and serves all the same
        self.assertTrue(all(st.snapshots.get(k) for k in KINDS))
        self.miss()


class Stale(Base):
    def test_a_raw_list_rewritten(self):
        self.cold()
        server.save_raw("vod_streams", VOD)  # the same list, downloaded again
        self.assertFalse(server.State().restore("movie"))
        self.assertTrue(server.State().restore("series"))

    def test_plex_changed(self):
        self.cold()
        server.save_raw("plex_all", PLEX_ALL)
        self.assertFalse(server.State().restore("movie"))
        self.assertFalse(server.State().restore("series"))
        self.assertTrue(server.State().restore("live"))

    def test_settings(self):
        self.cold()
        with mock.patch.object(server, "LANGS", {"en", "es"}):
            self.assertFalse(server.State().restore("movie"))
        with mock.patch.object(server, "EVENT_TZ", "Europe/London"):
            self.assertFalse(server.State().restore("live"))
        self.assertTrue(server.State().restore("movie"))

    def test_aliases(self):
        self.cold()
        st = server.State()
        st.user_aliases = {**st.user_aliases, "smx": ["supercross"]}
        self.assertFalse(st.restore("live"))

    def test_code(self):
        self.cold()
        with mock.patch.object(server, "WARM_CODE", "something else"):
            self.assertFalse(server.State().restore("movie"))

    def test_sources_replaced_or_reordered(self):
        """The same raw files on disk, but other sources (or the same in another order): built anew."""
        self.cold()
        main = server.SOURCES[0]
        other = server.Source(0, "Other", "http://q.invalid", "v", "pw")
        for sources in ([other], [server.Source(0, "Main", "http://p.invalid", "someone", "pw")],
                        [server.Source(0, "Main", "http://p.invalid", "u", "pw", epgenius="http://e.invalid/x")],
                        [server.Source(0, "Main", "http://p.invalid", "u", "pw", extra=[{"server": "http://p.invalid", "user": "u2", "pass": "x"}])],
                        [main, server.Source(1, "Other", "http://q.invalid", "v", "pw")],
                        [server.Source(0, "Other", "http://q.invalid", "v", "pw"), server.Source(1, "Main", "http://p.invalid", "u", "pw")]):
            with mock.patch.object(server, "SOURCES", sources):
                self.assertFalse(server.State().restore("movie"))
        with mock.patch.object(server, "MEDIA", {"jf0": {"name": "Jellyfin", "url": "http://jf.invalid", "key": "k"}}):
            self.assertFalse(server.State().restore("movie"))
        with mock.patch.object(server, "PLEX_TOKEN", ""):
            self.assertFalse(server.State().restore("movie"))
        # A changed password alone is the same source; it never goes in the key.
        with mock.patch.object(server, "SOURCES", [server.Source(0, "Main", "http://p.invalid", "u", "new password")]):
            self.assertTrue(server.State().restore("movie"))

    def test_no_secrets_in_the_key_or_header(self):
        self.cold()
        server.SOURCES[0].logins.append(server.Login("http://p.invalid", "u2", "hunter2"))
        with open(self.path("movie"), "rb") as f:
            head = f.readline()
        for secret in (b"pw", b"plex-secret-token", b"p.invalid", b"hunter2"):
            self.assertNotIn(secret, head)
        self.assertRegex(server.warm_key("movie", {}), r"^[0-9a-f]{40}$")
        self.assertEqual(sorted(os.listdir(server.WARM_DIR)), ["live.bin", "movie.bin", "series.bin"])

    def test_live_is_stale_past_midnight_where_its_events_are(self):
        """An undated "@ 11:30 PM ET" is that day in New York: built at 23:58 there, rebuilt at 00:00
        it's the next day's, so the warm copy can't be used then, though it's only 2 minutes old."""
        server.save_raw("live_streams", LIVE + [{"name": "Peacock 03: Late Game @ 11:30 PM ET", "stream_id": 5, "category_id": "1"}])
        t1 = int(dt.datetime(2026, 12, 20, 23, 58, tzinfo=server.ZoneInfo("America/New_York")).timestamp())
        with mock.patch.object(server, "now_ts", return_value=t1):
            server.State().build("live")
        with mock.patch.object(server, "now_ts", return_value=t1 + 60):
            self.assertTrue(server.State().restore("live"))
        with mock.patch.object(server, "now_ts", return_value=t1 + 120):
            self.assertFalse(server.State().restore("live"))
            rebuilt = server.State()
            rebuilt.build("live")
        late = [r["ev"][0] for r in rebuilt.rows["live"] if r["t"] == "Late Game"]
        self.assertEqual(late, [t1 + 120 + 23 * 3600 + 30 * 60])  # the cold build now says the 21st

    def test_live_watches_the_gmt_zones_its_names_say(self):
        """"GMT-11" is Etc/GMT+11, whose midnight is 11:00 UTC, when no named zone's is."""
        t1 = int(dt.datetime(2026, 12, 21, 10, 59, tzinfo=dt.timezone.utc).timestamp())
        with mock.patch.object(server, "now_ts", return_value=t1):
            server.State().build("live")
        with mock.patch.object(server, "now_ts", return_value=t1 + 120):
            self.assertTrue(server.State().restore("live"))  # nothing says GMT-11
        server.save_raw("live_streams", LIVE + [{"name": "Peacock 03: Pago Game @ 11:30 PM GMT-11", "stream_id": 5, "category_id": "1"}])
        with mock.patch.object(server, "now_ts", return_value=t1):
            server.State().build("live")
        with mock.patch.object(server, "now_ts", return_value=t1 + 30):  # 10:59:30
            self.assertTrue(server.State().restore("live"))
        with mock.patch.object(server, "now_ts", return_value=t1 + 120):  # 11:01, the 21st in Etc/GMT+11
            self.assertFalse(server.State().restore("live"))

    def test_live_keeps_until_its_next_sync(self):
        self.cold()
        built = warm.load(self.path("live"), server.warm_key("live", {}))[0]["built"]
        with mock.patch.object(server, "now_ts", return_value=built + server.EVERY["live"] - 1):
            self.assertTrue(server.State().restore("live"))
        with mock.patch.object(server, "now_ts", return_value=built + server.EVERY["live"]):
            self.assertFalse(server.State().restore("live"))
            self.assertTrue(server.State().restore("movie"))  # films and shows aren't timed
        with mock.patch.object(server, "now_ts", return_value=built - 60):  # a clock set back
            self.assertFalse(server.State().restore("live"))



class LastVersion(Base):
    """After an update (other code, the same lists and settings): the last version's catalogs at once,
    then built again with this code behind them."""

    def start(self, st):
        with mock.patch.object(server, "STATE", st), mock.patch.object(server, "build_behind") as behind:
            warmed = server.load_catalogs()
        return warmed, behind

    def test_served_at_once_then_built_again(self):
        cold = self.cold()
        st = server.State()
        with mock.patch.object(server, "WARM_CODE", "the next version"):
            self.assertFalse(st.restore("movie"))  # not as this version's own copy
            warmed, behind = self.start(st)
            self.assertEqual(warmed, set(KINDS))
            behind.assert_called_once_with(list(KINDS))
            for k in KINDS:
                self.assertEqual(st.rows[k], cold.rows[k])
                self.assertEqual(st.snapshots[k], cold.snapshots[k])
            self.assertEqual(server.PLEX, PLEX_ALL["servers"])
            with mock.patch.object(server, "STATE", st):
                server.build_behind(list(KINDS))
            # Built with this code, and kept as this version's own copy for the next start.
            self.assertTrue(all(server.State().restore(k) for k in KINDS))
            self.assertEqual(self.start(server.State())[1].call_count, 0)

    def test_lists_or_settings_changed_too_builds_now(self):
        self.cold()
        server.save_raw("vod_streams", VOD[:1])
        with mock.patch.object(server, "WARM_CODE", "the next version"), mock.patch.object(server, "LANGS", {"en", "es"}):
            st = server.State()
            warmed, behind = self.start(st)
            self.assertEqual(warmed, set())
            behind.assert_not_called()
        self.assertNotIn("Spider-Man", [r["t"] for r in st.rows["movie"]])

    def test_another_layout_builds_now(self):
        self.cold()
        with mock.patch.object(server, "WARM_CODE", "the next version"), mock.patch.object(server, "WARM_LAYOUT", 2):
            warmed, behind = self.start(server.State())
        self.assertEqual(warmed, set())
        behind.assert_not_called()

    def test_a_copy_from_before_this_builds_now(self):
        """Copies made before they said what they were made from (no made_from, no layout)."""
        self.cold()
        for k in KINDS:
            head, parts = warm.load(self.path(k), None)
            head = {n: v for n, v in head.items() if n not in ("made_from", "layout", "f", "key", "built", "sizes", "sha1")}
            warm.save(self.path(k), "old", warm.load(self.path(k), None)[0]["built"], parts, head)
        with mock.patch.object(server, "WARM_CODE", "the next version"):
            self.assertEqual(self.start(server.State())[0], set())

    def test_live_of_any_age_but_not_past_midnight(self):
        self.cold()
        with mock.patch.object(server, "WARM_CODE", "the next version"):
            with mock.patch.object(server, "now_ts", return_value=T + server.EVERY["live"] + 60):  # past its next sync, the same day
                self.assertTrue(server.State().restore("live", older_code=True))
            with mock.patch.object(server, "now_ts", return_value=T + 24 * 3600):
                self.assertFalse(server.State().restore("live", older_code=True))
                self.assertTrue(server.State().restore("movie", older_code=True))

    def test_a_failed_build_keeps_serving_the_last_version(self):
        cold = self.cold()
        st = server.State()
        with mock.patch.object(server, "WARM_CODE", "the next version"):
            self.start(st)
            with mock.patch.object(server, "STATE", st), mock.patch.object(catalog, "merge_vod", side_effect=RuntimeError("boom")):
                server.build_behind(list(KINDS))
        self.assertEqual(st.rows["movie"], cold.rows["movie"])
        self.assertEqual(st.snapshots["movie"], cold.snapshots["movie"])

XMLTV = b"""<?xml version="1.0"?><tv><programme start="%s +0000" stop="%s +0000" channel="espn.us"><title>SportsCenter</title></programme></tv>"""


class Guide(Base):
    def now_rows(self, st):
        return [r[1] for r in json.loads(gzip.decompress(st.snapshots["now"][1]))["rows"]]

    def scheduler_once(self, st, sync):
        """One round of the scheduler (it sleeps at the end of each)."""
        class Done(Exception):
            pass
        with mock.patch.object(server, "STATE", st), mock.patch.object(st, "sync", side_effect=sync), \
                mock.patch.object(server.time, "sleep", side_effect=Done), self.assertRaises(Done):
            server.scheduler()

    def test_now_and_listings_wait_for_the_guide_then_come(self):
        server.save_raw("guide", {"espn.us": [[T - 600, T + 600, "SportsCenter", ""], [T + 600, T + 4200, "NFL Live", ""]]})
        st = server.State()
        with mock.patch.object(server, "STATE", st):
            server.load_catalogs()
            self.assertNotIn("now", st.snapshots)  # not served empty: /now says 503 and the app asks again
            self.assertNotIn("listings", st.snapshots)
            server.load_guide()
            self.assertTrue(st.guide_ready)
            self.assertEqual(self.now_rows(st), ["SportsCenter"])
            self.assertIn("listings", st.snapshots)
            # A later channel sync brings now/next with it, as before.
            st.snapshots.pop("now")
            st.build("live")
            self.assertIn("now", st.snapshots)

    def test_none_on_disk_waits_for_the_first_guide_sync(self):
        st = server.State()
        with mock.patch.object(server, "STATE", st):
            server.load_catalogs()
            server.load_guide()
            self.assertFalse(st.guide_ready)
            st.build("live")  # a channel sync before the guide: still nothing served empty
        self.assertNotIn("now", st.snapshots)
        self.assertNotIn("listings", st.snapshots)
        seen = {}
        stamp = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y%m%d%H%M%S")
        xml = XMLTV % (stamp(T - 600).encode(), stamp(T + 600).encode())

        def sync(kind):
            seen[kind] = "now" in st.snapshots
            if kind == "epg":
                with mock.patch.object(server, "fetch", return_value=io.BytesIO(xml)), mock.patch.object(server, "save_raw"):
                    server.State.sync(st, "epg")
        self.scheduler_once(st, sync)
        self.assertEqual(seen.get("epg"), False)  # the guide sync came in this first round, nothing before it
        self.assertTrue(st.guide_ready)
        self.assertEqual(self.now_rows(st), ["SportsCenter"])

    def test_a_failed_first_guide_sync_waits_for_recovery(self):
        st = server.State()
        with mock.patch.object(server, "STATE", st):
            server.load_catalogs()
            server.load_guide()

        def sync(kind):
            if kind == "epg":
                server.State.sync(st, "epg")

        with mock.patch.object(server, "fetch", side_effect=OSError("provider down")):
            self.scheduler_once(st, sync)
        self.assertFalse(st.guide_ready)
        self.assertNotIn("now", st.snapshots)
        self.assertNotIn("listings", st.snapshots)
        self.assertIn("provider down", st.status["epg"]["error"])

        stamp = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y%m%d%H%M%S").encode()
        with mock.patch.object(server, "fetch", return_value=io.BytesIO(XMLTV % (stamp(T - 600), stamp(T + 600)))):
            self.scheduler_once(st, sync)
        self.assertTrue(st.guide_ready)
        self.assertEqual(self.now_rows(st), ["SportsCenter"])
        self.assertIn("listings", st.snapshots)
        self.assertIsNone(st.status["epg"]["error"])

    def test_guide_still_served_when_disk_full(self):
        st = server.State()
        st.build("live")
        stamp = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y%m%d%H%M%S").encode()
        xml = XMLTV % (stamp(T - 600), stamp(T + 600))
        with mock.patch.object(server, "fetch", return_value=io.BytesIO(xml)), \
                mock.patch.object(server, "save_raw", side_effect=OSError("disk full")), self.assertRaises(OSError):
            st.sync("epg")
        self.assertTrue(st.guide_ready)
        self.assertEqual(self.now_rows(st), ["SportsCenter"])
        self.assertIn("listings", st.snapshots)

    def test_no_playlist_no_guide_is_ready_at_once(self):
        st = server.State()
        with mock.patch.object(server, "STATE", st), mock.patch.object(server, "SOURCES", []):
            server.load_catalogs()
            server.load_guide()
        self.assertTrue(st.guide_ready)
        self.assertIn("now", st.snapshots)

    def test_an_empty_guide_on_disk_is_a_guide(self):
        server.save_raw("guide", {})
        st = server.State()
        with mock.patch.object(server, "STATE", st):
            server.load_catalogs()
            server.load_guide()
        self.assertTrue(st.guide_ready)


class WarmOnly(Base):
    def setUp(self):
        super().setUp()
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))

    def test_skips_what_is_already_warm(self):
        self.cold()
        stamps = {k: os.stat(self.path(k)).st_mtime_ns for k in KINDS}
        st = server.State()
        with mock.patch.object(server, "STATE", st), mock.patch.object(st, "build") as build:
            server.warm_only()
        build.assert_not_called()
        self.assertEqual({k: os.stat(self.path(k)).st_mtime_ns for k in KINDS}, stamps)

    def test_warms_what_is_not_and_carries_on_past_a_failure(self):
        st = server.State()
        real = st.build

        def build(kind):
            if kind == "series":
                raise RuntimeError("boom")
            real(kind)
        with mock.patch.object(server, "STATE", st), mock.patch.object(st, "build", side_effect=build):
            server.warm_only()  # returns: the process exits 0
        self.assertTrue(server.State().restore("live"))
        self.assertTrue(server.State().restore("movie"))
        self.assertFalse(os.path.exists(self.path("series")))
        self.assertNotIn("now", st.snapshots)  # no guide work, nothing beyond the warm copies

    def test_live_with_little_life_left_is_made_again(self):
        self.cold()
        built = warm.load(self.path("live"), server.warm_key("live", {}))[0]["built"]
        st = server.State()
        with mock.patch.object(server, "STATE", st), mock.patch.object(server, "now_ts", return_value=built + server.EVERY["live"] - 60):
            server.warm_only()
        self.assertGreater(warm.load(self.path("live"), server.warm_key("live", {}))[0]["built"], built)

    def test_a_new_server_has_nothing_to_warm(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        env = {"PATH": os.environ.get("PATH", ""), "DATA_DIR": data, "SPORTS_FEED": "off", "WEB_DIR": data}
        t0 = time.time()
        out = subprocess.run([sys.executable, os.path.join(HERE, "server.py"), "--warm-only"], env=env, cwd=HERE,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("nothing to warm", out.stdout)
        self.assertEqual(os.listdir(data), [])  # wrote nothing at all
        self.assertLess(time.time() - t0, 5)

    def test_sources_removed_but_lists_left(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        shutil.copytree(server.RAW_DIR, os.path.join(data, "raw"))
        with open(os.path.join(data, "sources.json"), "w") as f:
            f.write("[]")
        before = sorted(os.listdir(data)), sorted(os.listdir(os.path.join(data, "raw")))
        env = {"PATH": os.environ.get("PATH", ""), "DATA_DIR": data, "SPORTS_FEED": "off", "WEB_DIR": data}
        out = subprocess.run([sys.executable, os.path.join(HERE, "server.py"), "--warm-only"], env=env, cwd=HERE,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("nothing to warm", out.stdout)
        self.assertEqual((sorted(os.listdir(data)), sorted(os.listdir(os.path.join(data, "raw")))), before)  # no img/, warm/...


class Writers(unittest.TestCase):
    def test_two_writers_never_share_a_temp_file(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "movie.bin")
        errors = []

        def write(key):
            try:
                for i in range(40):
                    warm.save(path, key, i, [key.encode() * 20000, b"\x1f\x8b" + bytes([i])])
            except Exception as e:  # pragma: no cover
                errors.append(e)
        with mock.patch("os.getpid", return_value=7):  # two containers, both pid 7
            ts = [threading.Thread(target=write, args=(k,)) for k in ("a", "b")]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertTrue(warm.load(path, "a") or warm.load(path, "b"))
        self.assertEqual(os.listdir(d), ["movie.bin"])  # no temp files left
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class Stopping(unittest.TestCase):
    def setUp(self):
        server.STOPPING.clear()
        self.addCleanup(server.STOPPING.clear)
        self.addCleanup(setattr, server, "SERVING", None)

    def start(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        srv.daemon_threads = True
        got = {}
        t = threading.Thread(target=lambda: got.setdefault("left", server.serve(srv)), daemon=True)
        t.start()
        while server.SERVING is not srv:
            time.sleep(0.005)
        return srv.server_address[1], t, got

    def settle(self):
        """A request is counted until just after its answer is sent: wait for that."""
        until = time.monotonic() + 2
        while server.Handler.busy and time.monotonic() < until:
            time.sleep(0.005)

    def get(self, port, path="/health"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(c.close)
        c.request("GET", path)
        r = c.getresponse()
        r.read()
        return c, r.status

    def test_an_idle_keep_alive_connection_doesnt_hold_it(self):
        port, t, got = self.start()
        c, status = self.get(port)
        self.assertEqual(status, 200)
        self.settle()
        self.assertEqual(server.Handler.busy, 0)  # connected, idle: not a request
        t0 = time.monotonic()
        server.stop()
        t.join(3)
        self.assertLess(time.monotonic() - t0, 1)
        self.assertEqual(got["left"], 0)

    def test_a_slow_request_finishes(self):
        real = server.Handler.health
        with mock.patch.object(server.Handler, "health", lambda h: (time.sleep(0.6), real(h))):
            port, t, got = self.start()
            answer = {}
            threading.Thread(target=lambda: answer.setdefault("status", self.get(port)[1]), daemon=True).start()
            while server.Handler.busy == 0:
                time.sleep(0.005)
            t0 = time.monotonic()
            server.stop()
            t.join(server.DRAIN + 2)
            took = time.monotonic() - t0
        self.assertEqual(got["left"], 0)
        self.assertGreater(took, 0.3)
        self.assertLess(took, server.DRAIN)
        time.sleep(0.1)
        self.assertEqual(answer.get("status"), 200)

    def test_the_drain_is_capped(self):
        real = server.Handler.health
        with mock.patch.object(server, "DRAIN", 0.2), mock.patch.object(server.Handler, "health", lambda h: (time.sleep(1), real(h))):
            port, t, got = self.start()
            threading.Thread(target=lambda: self.get(port), daemon=True).start()
            while server.Handler.busy == 0:
                time.sleep(0.005)
            t0 = time.monotonic()
            server.stop()
            t.join(3)
            self.assertLess(time.monotonic() - t0, 0.8)
            self.assertEqual(got["left"], 1)
            while server.Handler.busy:  # let it finish, for the tests after
                time.sleep(0.01)

    def test_a_kept_alive_connection_asking_again_while_stopping(self):
        """Another request on a connection that was idle when the stop came: refused (503) and closed,
        while the one in flight finishes."""
        real = server.Handler.health
        slow = threading.Event()

        def health(h):
            if slow.is_set():
                time.sleep(0.6)
            real(h)
        with mock.patch.object(server.Handler, "health", health):
            port, t, got = self.start()
            idle, status = self.get(port)
            self.assertEqual(status, 200)
            self.settle()
            slow.set()
            answer = {}
            threading.Thread(target=lambda: answer.setdefault("status", self.get(port)[1]), daemon=True).start()
            while server.Handler.busy == 0:
                time.sleep(0.005)
            server.stop()
            idle.request("GET", "/health")
            r = idle.getresponse()
            r.read()
            self.assertEqual(r.status, 503)
            self.assertEqual(r.getheader("Connection"), "close")
            t.join(server.DRAIN + 2)
        self.assertEqual(got["left"], 0)
        time.sleep(0.1)
        self.assertEqual(answer.get("status"), 200)

    def test_before_serving_or_twice_exits_at_once(self):
        with mock.patch("os._exit", side_effect=SystemExit) as ex:
            with self.assertRaises(SystemExit):
                server.stop()  # still loading
            server.SERVING = mock.Mock()
            server.stop()  # the first: a graceful stop
            ex.assert_called_once()
            with self.assertRaises(SystemExit):
                server.stop()  # the second: now
            self.assertEqual(ex.call_args.args, (0,))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Process(unittest.TestCase):
    """The real thing: SIGTERM to a running indexer, with Caddy-like idle keep-alive connections."""

    def run_server(self, data):
        port = free_port()
        env = {"PATH": os.environ.get("PATH", ""), "DATA_DIR": data, "SPORTS_FEED": "off", "WEB_DIR": data,
               "LISTEN": f"127.0.0.1:{port}"}
        p = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], env=env, cwd=HERE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p, port

    def test_sigterm_with_an_idle_connection(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        p, port = self.run_server(data)
        until = time.time() + 15
        while True:
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", "/health")
                r = c.getresponse()
                r.read()
                break
            except OSError:
                c.close()
                if time.time() > until or p.poll() is not None:
                    self.fail("never answered")
                time.sleep(0.05)
        self.addCleanup(c.close)
        self.assertEqual(r.status, 200)
        t0 = time.monotonic()
        p.send_signal(signal.SIGTERM)
        p.wait(5)
        self.assertLess(time.monotonic() - t0, 1)
        self.assertEqual(p.returncode, 0)
        self.assertIn("stopped", p.stdout.read())


if __name__ == "__main__":
    unittest.main()
