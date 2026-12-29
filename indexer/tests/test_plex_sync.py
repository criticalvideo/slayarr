"""Plex syncs against the fake Plex (fake_media.py): the first read is whole, then each one asks
only for what's new, and once a day everything is read whole again. What a check builds has to be
what a whole read at that moment would: the same rows, copies and /health numbers, and the same
order but for the titles added since the last whole read, which come after the rest of their
library until the next whole read puts them where Plex lists them."""

import bisect
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import plex  # noqa: E402
import server  # noqa: E402
import fake_media  # noqa: E402

T0 = 1_800_000_000  # the first read
HOUR, DAY = 3600, 86400


def movie(n, title, year, added):
    return {"ratingKey": str(n), "title": title, "year": year, "addedAt": added, "thumb": f"/library/metadata/{n}/thumb/1",
            "Media": [{"videoResolution": ("4k", "1080", "720", "sd")[n % 4], "container": "mkv",
                       "Part": [{"key": f"/library/parts/{n}/file.mkv", "container": "mkv"}]}]}


def show(n, title, year, added):
    return {"ratingKey": str(n), "title": title, "year": year, "addedAt": added, "thumb": f"/library/metadata/{n}/thumb/1"}


def fake(sections, items):
    """A fake Plex server of its own, on a port of its own, keeping what it was asked."""
    class Handler(fake_media.Handler):
        kind, plex_sections, plex_items, asked, fail = "plex", sections, items, [], None

        def do_GET(self):
            path = self.path.replace("X-Plex-Token=secret", "").replace("?&", "?").rstrip("?&")
            if Handler.fail and Handler.fail(path):
                return self.send(500, {"error": "down"})
            Handler.asked.append(path)
            return super().do_GET()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    return srv, Handler


def add(items, it):
    """Into a library in Plex's order for /all (by title), as the real one lists it."""
    keys = [(i["title"], int(i["ratingKey"])) for i in items]
    items.insert(bisect.bisect(keys, (it["title"], int(it["ratingKey"]))), it)


class PlexSync(unittest.TestCase):
    def setUp(self):
        # Goblin Mode: a big shared server. Yours: a small one with some of the same films.
        films = sorted([movie(n, f"Film {n:04d}", 1950 + n % 70, T0 - DAY * 400 + n * 60) for n in range(1, 801)] +
                       [movie(5001, "Heat", 1995, T0 - DAY * 90), movie(5002, "Heat", 1995, T0 - DAY * 80),
                        movie(5003, "Die Hard", None, T0 - DAY * 70), {"ratingKey": "5004", "title": "No File", "addedAt": T0 - DAY * 60}],
                       key=lambda i: (i["title"], int(i["ratingKey"])))
        shows = sorted([show(n, f"Show {n:04d}", 1990 + n % 30, T0 - DAY * 300 + n * 60) for n in range(6001, 6101)],
                       key=lambda i: i["title"])
        self.goblin, self.g = fake([{"key": "1", "type": "movie", "title": "Movies"}, {"key": "7", "type": "artist", "title": "Music"},
                                    {"key": "2", "type": "show", "title": "TV Shows"}], {"1": films, "2": shows})
        mine = sorted([movie(n, f"Film {n - 7000:04d}", 1950 + (n - 7000) % 70, T0 - DAY * 10 + n) for n in range(7001, 7051)] +
                      [movie(7100, "Die Hard", 1988, T0 - DAY * 5)], key=lambda i: i["title"])
        self.mine, self.m = fake([{"key": "1", "type": "movie", "title": "Films"}], {"1": mine})
        self.resources = [
            {"name": "Mine", "provides": "server", "owned": True, "accessToken": "secret", "clientIdentifier": "mine",
             "connections": [{"uri": f"http://127.0.0.1:{self.mine.server_port}"}]},
            {"name": "Goblin Mode", "provides": "server", "owned": False, "accessToken": "secret", "clientIdentifier": "goblin",
             "connections": [{"uri": "http://127.0.0.1:9", "relay": True}, {"uri": f"http://127.0.0.1:{self.goblin.server_port}"}]},
            {"name": "A player", "provides": "client,player", "accessToken": "secret", "clientIdentifier": "tv"},
        ]
        self.now = T0
        real = server.plex_get
        for patch in (mock.patch.object(server, "plex_get", lambda url, token=None, timeout=60: self.resources if url == server.PLEX_TV else real(url, token, timeout)),
                      mock.patch.object(server, "time", types.SimpleNamespace(time=lambda: self.now, strftime=time.strftime)),
                      mock.patch.object(server, "PLEX_TOKEN", "t"), mock.patch.object(server, "SOURCES", []),
                      mock.patch.object(server, "MEDIA", {}), mock.patch.object(server, "PLEX", {}),
                      mock.patch.object(server, "log", lambda *a: None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.here = self.dir()
        self.first = self.sync()

    def tearDown(self):
        for srv in (self.goblin, self.mine):
            srv.shutdown()
            srv.server_close()

    def dir(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def sync(self, where=None, at=None):
        """A sync at `at` with what's kept in `where` (this test's own store): the catalogs it built."""
        self.now = at or self.now
        self.g.asked.clear()
        self.m.asked.clear()
        with mock.patch.object(server, "RAW_DIR", where or self.here):
            state = server.State()
            state.sync("plex")
            return {"rows": {k: state.rows.get(k) for k in ("movie", "series")}, "variants": {k: state.variants.get(k) for k in ("movie", "series")},
                    "snap": {k: (state.snapshots.get(k) or [None])[0] for k in ("movie", "series", "art:movie", "art:series")},
                    "health": state.status["plex"], "plex": dict(server.PLEX), "raw": server.load_raw("plex_all")}

    def whole_now(self):
        """What a whole read would build at this moment: the same store with nothing saying when
        it was read (as before these checks), so a server that doesn't answer still keeps its last."""
        with mock.patch.object(server, "RAW_DIR", self.here):
            kept = server.load_raw("plex_all")
        d = self.dir()
        with mock.patch.object(server, "RAW_DIR", d):
            server.save_raw("plex_all", {k: v for k, v in kept.items() if k != "read"})
        got = self.sync(d)
        self.assertTrue(self.whole_reads(), "the whole read read nothing whole")
        return got

    def whole_reads(self):
        return sorted({p for p in self.g.asked + self.m.asked if p.endswith("/all")})

    def pages(self):
        return [p for p in self.g.asked + self.m.asked if "X-Plex-Container-Start" in p]

    def same(self, a, b, new=()):
        """The same catalogs; rows in the same order once the new ones are left out."""
        for k in ("movie", "series"):
            self.assertEqual(a["variants"][k], b["variants"][k])
            ra, rb = a["rows"][k] or [], b["rows"][k] or []
            self.assertEqual(sorted(ra, key=lambda r: r["id"]), sorted(rb, key=lambda r: r["id"]))
            self.assertEqual([r for r in ra if r["id"] not in new], [r for r in rb if r["id"] not in new])
        self.assertEqual(a["health"]["count"], b["health"]["count"])
        self.assertEqual(a["health"]["servers"], b["health"]["servers"])
        self.assertEqual(a["plex"], b["plex"])
        self.assertEqual(a["raw"]["servers"], b["raw"]["servers"])
        if not new:
            self.assertEqual(a["snap"], b["snap"])
            self.assertEqual(a["raw"]["sections"], b["raw"]["sections"])

    def ids(self, server_name, *keys):
        return {f"px{plex.server_id(server_name)}_{k}" for k in keys}

    def test_first_read_is_whole(self):
        self.assertEqual(self.whole_reads(), ["/library/sections/1/all", "/library/sections/2/all"])
        self.assertEqual(self.pages(), [])
        self.assertEqual(self.first["health"]["servers"], {"Mine": 51, "Goblin Mode": 804 + 100})
        self.assertEqual(self.first["health"]["count"], 51 + 904)
        read = self.first["raw"]["read"]
        self.assertEqual(read, {plex.server_id("mine"): {"at": T0, "whole": T0, "keys": ["1"]},
                                plex.server_id("goblin"): {"at": T0, "whole": T0, "keys": ["1", "2"]}})
        # Heat twice in one library stays two rows; yours and Goblin's same films are one row each.
        self.assertEqual(sum(r["t"] == "Heat" for r in self.first["rows"]["movie"]), 2)
        self.assertEqual(len(self.first["rows"]["movie"]), 51 + 750 + 2)  # Goblin's first 50 films join yours; No File has no file
        self.same(self.first, self.whole_now())

    def test_nothing_new_is_a_page_a_library(self):
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(self.whole_reads(), [])
        self.assertEqual(len(self.pages()), 3)
        self.same(got, self.first)
        self.same(got, self.whole_now())

    def test_new_titles(self):
        add(self.g.plex_items["1"], movie(9001, "Aardvark", 2026, T0 + 1800))
        add(self.g.plex_items["1"], movie(9002, "Heat", 1995, T0 + 1900))  # a third Heat
        add(self.g.plex_items["1"], movie(9003, "Zulu", 1964, T0 + 2000))
        add(self.g.plex_items["1"], movie(9004, "Die Hard", 1988, T0 + 2100))  # joins yours
        add(self.g.plex_items["2"], show(9005, "Andor", 2022, T0 + 2200))
        add(self.m.plex_items["1"], movie(9006, "Film 0100", 1950 + 100 % 70, T0 + 2300))  # Goblin's joins it
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(self.whole_reads(), [])
        self.assertEqual(len(self.pages()), 3)
        self.assertEqual(got["health"]["count"], self.first["health"]["count"] + 6)
        new = self.ids("goblin", 9001, 9002, 9003, 9004, 9005) | self.ids("mine", 9006)
        self.assertEqual(len(got["rows"]["movie"]), len(self.first["rows"]["movie"]) + 4)
        self.same(got, self.whole_now(), new)
        # The next whole read puts them in Plex's order; until then a check keeps them as they are.
        later = self.sync(at=T0 + 2 * HOUR)
        self.assertEqual(self.whole_reads(), [])
        self.assertEqual(later["raw"]["sections"], got["raw"]["sections"])
        daily = self.sync(at=T0 + DAY)
        self.assertEqual(self.whole_reads(), ["/library/sections/1/all", "/library/sections/2/all"])
        self.assertEqual(self.pages(), [])
        self.same(daily, self.whole_now())

    def test_a_title_removed_reads_its_library_whole(self):
        films = self.g.plex_items["1"]
        del films[10]
        add(films, movie(9001, "Aardvark", 2026, T0 + 1800))
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(self.whole_reads(), ["/library/sections/1/all"])  # only that library, from Goblin
        self.same(got, self.whole_now())
        self.assertEqual(got["raw"]["read"][plex.server_id("goblin")]["whole"], T0)  # the day's whole read still to come

    def test_over_2000_new_reads_whole(self):
        for n in range(20000, 22001):
            add(self.g.plex_items["1"], movie(n, f"New {n}", 2026, T0 + 600 + n // 100))
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(self.whole_reads(), ["/library/sections/1/all"])
        self.assertEqual(len([p for p in self.g.asked if "sections/1/all" in p and "Start" in p]), 40)
        self.same(got, self.whole_now())

    def test_a_library_added_and_one_removed(self):
        self.g.plex_sections = [{"key": "3", "type": "movie", "title": "4K"}, self.g.plex_sections[0]]
        self.g.plex_items["3"] = [movie(n, f"UHD {n}", 2020, T0 - DAY) for n in range(9100, 9110)]
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(self.whole_reads(), ["/library/sections/3/all"])
        self.assertEqual([s[1] for s in got["raw"]["sections"][plex.server_id("goblin")]], ["Goblin Mode · 4K", "Goblin Mode · Movies"])
        self.assertIsNone(got["rows"]["series"])  # no shows anywhere: none built
        self.same(got, self.whole_now())

    def test_a_server_that_stops_answering_keeps_its_last(self):
        for n in range(9001, 9121):  # three pages of new
            add(self.g.plex_items["1"], movie(n, f"New {n}", 2026, T0 + 600 + n))
        add(self.m.plex_items["1"], movie(9500, "Yours New", 2026, T0 + 1000))
        self.g.fail = lambda path: "/library/sections/1/all" in path and "X-Plex-Container-Start=0" not in path  # fails from page 2
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(got["health"]["servers"], {"Mine": 52, "Goblin Mode": "HTTPError"})
        gid = plex.server_id("goblin")
        self.assertEqual(got["raw"]["sections"][gid], self.first["raw"]["sections"][gid])
        self.assertEqual(got["raw"]["read"][gid], self.first["raw"]["read"][gid])  # so the next check goes back as far
        self.same(got, self.whole_now(), self.ids("mine", 9500))  # a whole read now: Goblin's fails too
        self.g.fail = None
        back = self.sync(at=T0 + 2 * HOUR)
        self.assertEqual(self.whole_reads(), [])
        self.assertEqual(back["health"]["servers"]["Goblin Mode"], 904 + 120)
        self.same(back, self.whole_now(), self.ids("mine", 9500) | self.ids("goblin", *range(9001, 9121)))

    def test_a_server_down_from_the_start(self):
        self.g.fail = lambda path: True
        d = self.dir()
        got = self.sync(d)
        self.assertEqual(got["health"]["servers"], {"Mine": 51, "Goblin Mode": "RuntimeError"})
        self.assertEqual(list(got["raw"]["read"]), [plex.server_id("mine")])

    def test_a_store_from_before_these_checks(self):
        # Staging's and production's plex_all: servers and sections, nothing saying when.
        with mock.patch.object(server, "RAW_DIR", self.here):
            server.save_raw("plex_all", {"servers": self.first["raw"]["servers"], "sections": self.first["raw"]["sections"]})
        add(self.g.plex_items["1"], movie(9001, "Aardvark", 2026, T0 + 1800))
        got = self.sync(at=T0 + HOUR)
        self.assertEqual(self.whole_reads(), ["/library/sections/1/all", "/library/sections/2/all"])
        self.assertEqual(self.pages(), [])
        self.assertEqual(got["raw"]["read"][plex.server_id("goblin")]["whole"], T0 + HOUR)
        self.same(got, self.whole_now())

    def test_removing_plex_clears_everything_and_signing_in_again_reads_whole(self):
        with mock.patch.object(server, "PLEX_TOKEN", ""):
            got = self.sync(at=T0 + HOUR)
        self.assertEqual(got["raw"], {"servers": {}, "sections": {}})
        self.assertEqual((got["plex"], got["health"]["count"], got["health"]["servers"]), ({}, 0, {}))
        self.assertEqual(self.g.asked + self.m.asked, [])
        again = self.sync(at=T0 + 2 * HOUR)
        self.assertEqual(self.whole_reads(), ["/library/sections/1/all", "/library/sections/2/all"])
        self.same(again, self.first)


if __name__ == "__main__":
    unittest.main()
