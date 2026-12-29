import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import plex  # noqa: E402

MOVIE = {"ratingKey": "12", "title": "Heat", "year": 1995, "addedAt": 1700000000, "thumb": "/library/metadata/12/thumb/99",
         "Media": [{"videoResolution": "1080", "Part": [{"key": "/library/parts/5/1/file.mkv", "container": "mkv"}]}]}


class Rows(unittest.TestCase):
    def test_connections(self):
        res = {"owned": False, "connections": [{"uri": "https://lan", "local": True}, {"uri": "https://relay", "relay": True},
                                               {"uri": "https://public", "local": False}]}
        self.assertEqual(plex.connections(res, "http://127.0.0.1:32400"), ["https://public", "https://lan", "https://relay"])
        self.assertEqual(plex.connections({**res, "owned": True}, "http://127.0.0.1:32400"), ["http://127.0.0.1:32400"])

    def test_movie(self):
        rows, variants = plex.rows("0123abcd", "Goblin Mode · Movies", [plex.slim(MOVIE), {"ratingKey": "13", "title": "No file"}], "movie")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["id"], r["t"], r["y"], r["q"], r["c"], r["img"]),
                         ("px0123abcd_12", "Heat", 1995, 3, "Goblin Mode · Movies", "p:0123abcd:/library/metadata/12/thumb/99"))
        self.assertEqual(variants["px0123abcd_12"][0]["plex"], "/library/parts/5/1/file.mkv")
        self.assertEqual(plex.parse_id("px0123abcd_12"), ("0123abcd", "12"))
        self.assertIsNone(plex.parse_id("e123"))

    def test_show_and_seasons(self):
        rows, _ = plex.rows("0123abcd", "Plex · TV", [{"ratingKey": "40", "title": "The Wire", "year": 2002}], "series")
        self.assertEqual(rows[0]["id"], "px0123abcd_40")
        s = plex.seasons("0123abcd", [
            {"ratingKey": "42", "parentIndex": 1, "index": 2, "title": "The Detail", "duration": 3480000,
             "summary": " Bubbles helps McNulty. ", "parentThumb": "/library/metadata/39/thumb/5",
             "Media": [{"Part": [{"container": "mp4"}]}]},
            {"ratingKey": "41", "parentIndex": 1, "index": 1, "title": "The Target", "thumb": "/library/metadata/41/thumb/7"},
        ])
        self.assertEqual(s, {"seasons": [{"n": 1, "img": "p:0123abcd:/library/metadata/39/thumb/5", "eps": [
            ["px0123abcd_41", 1, "The Target", "mkv", "p:0123abcd:/library/metadata/41/thumb/7", None, None],
            ["px0123abcd_42", 2, "The Detail", "mp4", None, 58, "Bubbles helps McNulty."]]}]})


def movie(n, added):
    return {"ratingKey": str(n), "title": f"Film {n}", "year": 2000 + n % 20, "addedAt": added, "thumb": f"/library/metadata/{n}/thumb/1",
            "Media": [{"videoResolution": "1080", "Part": [{"key": f"/library/parts/{n}/file.mkv", "container": "mkv"}]}]}


class Library:
    """A Plex library as /all answers: whole in its own order, or newest first a page at a time."""

    def __init__(self, items):
        self.items, self.asked = list(items), []

    def all(self):
        self.asked.append("all")
        return list(self.items)

    def page(self, start, size):
        self.asked.append(start)
        new = sorted(self.items, key=lambda it: -it["addedAt"])
        return {"Metadata": new[start:start + size], "totalSize": len(self.items)}


NOW = 1_800_000_000
OLD = [movie(n, NOW - 86400 * 30 + n) for n in range(1, 301)]  # read whole an hour ago


class WhatsNew(unittest.TestCase):
    def check(self, lib, had=OLD, since=NOW - 3600):
        return plex.whats_new([plex.slim(i) for i in had], lib.page, since)

    def test_nothing_new_is_one_page(self):
        lib = Library(OLD)
        self.assertEqual(self.check(lib), [plex.slim(i) for i in OLD])
        self.assertEqual(lib.asked, [0])

    def test_new_ones_go_after(self):
        new = [movie(n, NOW - 600 + n) for n in range(1000, 1003)]
        lib = Library(OLD + new)
        got = self.check(lib)
        self.assertEqual(got[:300], [plex.slim(i) for i in OLD])
        self.assertEqual(sorted(got[300:], key=lambda i: i["ratingKey"]), [plex.slim(i) for i in new])
        self.assertEqual(lib.asked, [0])

    def test_a_title_changed_within_the_slack_is_updated_where_it_is(self):
        had = OLD[:-1] + [movie(300, NOW - 1800)]
        changed = {**had[-1], "title": "Film 300, fixed"}
        got = self.check(Library(had[:-1] + [changed]), had)
        self.assertEqual(got[-1]["title"], "Film 300, fixed")
        self.assertEqual(len(got), 300)

    def test_removed_reads_whole(self):
        self.assertIsNone(self.check(Library(OLD[1:])))

    def test_removed_and_added_reads_whole(self):
        self.assertIsNone(self.check(Library(OLD[1:] + [movie(2000, NOW - 60)])))

    def test_pages_until_an_old_one(self):
        new = [movie(n, NOW - 3000 + n) for n in range(1000, 1120)]  # 120 new: three pages
        lib = Library(OLD + new)
        self.assertEqual(len(self.check(lib)), 420)
        self.assertEqual(lib.asked, [0, 50, 100])

    def test_over_2000_new_reads_whole(self):
        lib = Library(OLD + [movie(n, NOW - 3000 + n // 10) for n in range(10000, 12001)])
        self.assertIsNone(self.check(lib))
        self.assertEqual(lib.asked, list(range(0, 2000, 50)))

    def test_up_to_2000_new(self):
        # 1,999: the last page ends at an old one. 2,000 fill every page without one: read whole,
        # as on the phone (there could be more, and the count can't tell more from removed).
        lib = Library(OLD + [movie(n, NOW - 3000 + n // 10) for n in range(10000, 11999)])
        self.assertEqual(len(self.check(lib)), 2299)
        self.assertEqual(lib.asked, list(range(0, 2000, 50)))
        self.assertIsNone(self.check(Library(OLD + [movie(n, NOW - 3000 + n // 10) for n in range(10000, 12000)])))

    def test_no_count_reads_whole(self):
        lib = Library(OLD)
        self.assertIsNone(plex.whats_new([plex.slim(i) for i in OLD], lambda s, n: {"Metadata": lib.page(s, n)["Metadata"]}, NOW - 3600))

    def test_an_empty_library(self):
        self.assertEqual(plex.whats_new([], Library([]).page, NOW - 3600), [])

    def test_a_movie_without_a_file_counts(self):
        nofile = {"ratingKey": "999", "title": "No file", "addedAt": NOW - 86400 * 40}
        self.assertEqual(len(self.check(Library(OLD + [nofile]), OLD + [nofile])), 301)


class Libraries(unittest.TestCase):
    SECS = [{"key": "1", "type": "movie", "title": "Movies"}, {"key": "3", "type": "artist", "title": "Music"},
            {"key": "2", "type": "show", "title": "TV Shows"}]

    def read(self, libs, old, now, secs=SECS, every=86400):
        return plex.libraries(secs, "Goblin Mode", old, now, every, lambda key: libs[key].all(), lambda key, s, n: libs[key].page(s, n))

    def setUp(self):
        self.libs = {"1": Library(OLD), "2": Library([{"ratingKey": "500", "title": "The Wire", "year": 2002, "addedAt": NOW - 86400 * 9}])}
        self.first, self.kept, again = self.read(self.libs, None, NOW - 3600)
        self.assertEqual(again, [])

    def asked(self):
        return {k: lib.asked for k, lib in self.libs.items()}

    def test_first_read_is_whole(self):
        self.assertEqual(self.first, [["movie", "Goblin Mode · Movies", [plex.slim(i) for i in OLD]],
                                      ["show", "Goblin Mode · TV Shows", [plex.slim(self.libs["2"].items[0])]]])
        self.assertEqual(self.kept, {"at": NOW - 3600, "whole": NOW - 3600, "keys": ["1", "2"]})
        self.assertEqual(self.asked(), {"1": ["all"], "2": ["all"]})

    def test_from_before_these_checks_is_whole(self):
        got, kept, _ = self.read(self.libs, {"sections": self.first}, NOW)  # an old plex_all: no "read"
        self.assertEqual(got, self.first)
        self.assertEqual(kept["whole"], NOW)
        self.assertEqual(self.asked(), {"1": ["all", "all"], "2": ["all", "all"]})

    def test_then_only_whats_new(self):
        self.libs["1"].items.append(movie(1000, NOW - 60))
        got, kept, again = self.read(self.libs, {"sections": self.first, "read": self.kept}, NOW)
        self.assertEqual(got[0][2], self.first[0][2] + [plex.slim(movie(1000, NOW - 60))])
        self.assertEqual(got[1], self.first[1])
        self.assertEqual(kept, {"at": NOW, "whole": NOW - 3600, "keys": ["1", "2"]})
        self.assertEqual((again, self.asked()), ([], {"1": ["all", 0], "2": ["all", 0]}))

    def test_once_a_day_whole(self):
        old = {"sections": self.first, "read": {**self.kept, "whole": NOW - 86400}}
        got, kept, _ = self.read(self.libs, old, NOW)
        self.assertEqual(got, self.first)
        self.assertEqual(kept["whole"], NOW)
        self.assertEqual(self.asked(), {"1": ["all", "all"], "2": ["all", "all"]})
        self.read(self.libs, old, NOW, every=0)  # PLEX_WHOLE_EVERY=0: whole every time
        self.assertEqual(self.asked(), {"1": ["all"] * 3, "2": ["all"] * 3})

    def test_a_removal_reads_that_library_whole(self):
        del self.libs["1"].items[5]
        got, kept, again = self.read(self.libs, {"sections": self.first, "read": self.kept}, NOW)
        self.assertEqual(got[0][2], [plex.slim(i) for i in self.libs["1"].items])
        self.assertEqual((again, kept["whole"]), (["Movies"], NOW - 3600))  # the day's whole read is still to come
        self.assertEqual(self.asked(), {"1": ["all", 0, "all"], "2": ["all", 0]})

    def test_a_library_added_and_one_removed(self):
        self.libs["4"] = Library([movie(n, NOW - 86400) for n in range(700, 705)])
        secs = [{"key": "4", "type": "movie", "title": "4K"}, self.SECS[2]]
        got, kept, again = self.read(self.libs, {"sections": self.first, "read": self.kept}, NOW, secs)
        self.assertEqual([s[1] for s in got], ["Goblin Mode · 4K", "Goblin Mode · TV Shows"])
        self.assertEqual(got[0][2], [plex.slim(i) for i in self.libs["4"].items])
        self.assertEqual((kept["keys"], again), (["4", "2"], []))
        self.assertEqual(self.asked(), {"1": ["all"], "2": ["all", 0], "4": ["all"]})

    def test_a_key_that_changed_type_is_read_whole(self):
        self.libs["1"] = Library([{"ratingKey": "800", "title": "Shows Now", "addedAt": NOW - 99}])
        secs = [{"key": "1", "type": "show", "title": "Movies"}, self.SECS[2]]
        got, _, _ = self.read(self.libs, {"sections": self.first, "read": self.kept}, NOW, secs)
        self.assertEqual(got[0], ["show", "Goblin Mode · Movies", [plex.slim(self.libs["1"].items[0])]])
        self.assertEqual(self.libs["1"].asked, ["all"])

    def test_renamed_library_keeps_its_items_under_the_new_name(self):
        secs = [{**self.SECS[0], "title": "Films"}, self.SECS[2]]
        got, _, _ = self.read(self.libs, {"sections": self.first, "read": self.kept}, NOW, secs)
        self.assertEqual(got[0], ["movie", "Goblin Mode · Films", self.first[0][2]])


if __name__ == "__main__":
    unittest.main()
