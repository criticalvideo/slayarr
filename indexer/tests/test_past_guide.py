"""Past guide for catch-up channels: 32 hours kept for archive channels, carried over across
syncs, and published as past listings capped by each channel's archive days."""

import datetime as dt
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import epg  # noqa: E402
import epgenius  # noqa: E402
from normalize import Tagger  # noqa: E402

NOW = 1793500000  # 2026-10-31 23:46:40 UTC (1600 s into a 30-minute bucket)
H = 3600
TAGGER = Tagger()


def when(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def prog(ch, start, stop, title, sub=""):
    return (f'<programme start="{when(start)}" stop="{when(stop)}" channel="{ch}"><title>{title}</title>'
            + (f"<sub-title>{sub}</sub-title>" if sub else "") + "</programme>")


def xml(*progs):
    return ('<?xml version="1.0"?><tv>' + "".join(progs) + "</tv>").encode()


class ParseDeep(unittest.TestCase):
    def guide(self, **kw):
        stream = io.BytesIO(xml(
            prog("arc", NOW - 20 * H, NOW - 19 * H, "On Archive 20h"),
            prog("arc", NOW - 31 * H, NOW - 30 * H, "On Archive 31h"),
            prog("arc", NOW - 33 * H, NOW - 32 * H, "On Archive 33h"),
            prog("plain", NOW - 20 * H, NOW - 19 * H, "On Plain 20h"),
            prog("plain", NOW - H, NOW - H // 2, "On Plain 1h"),
            prog("arc", NOW + H, NOW + 2 * H, "Later"),
        ))
        return epg.parse(stream, now=NOW, **kw)

    def test_deep_channels_keep_32_hours_others_keep_3(self):
        got = self.guide(deep={"arc"})
        self.assertEqual([p[2] for p in got["arc"]], ["On Archive 31h", "On Archive 20h", "Later"])
        self.assertEqual([p[2] for p in got["plain"]], ["On Plain 1h"])
        self.assertEqual([p[2] for p in self.guide()["arc"]], ["Later"], "without deep, only 3 h back")

    def test_deep_before_and_wanted_still_apply(self):
        got = self.guide(deep={"arc"}, deep_before=10 * H)
        self.assertEqual([p[2] for p in got["arc"]], ["Later"])
        got = self.guide(wanted={"arc"}, deep={"arc"})
        self.assertEqual(set(got), {"arc"})
        self.assertEqual([p[2] for p in got["arc"]], ["On Archive 31h", "On Archive 20h", "Later"])

    def test_epgenius_read_listings_matches(self):
        stream = io.BytesIO(xml(
            prog("7", NOW - 20 * H, NOW - 19 * H, "Old Show"),
            prog("8", NOW - 20 * H, NOW - 19 * H, "Old Show"),
            prog("8", NOW - H, NOW - H // 2, "Recent Show"),
        ))
        got = epgenius.read_listings(stream, now=NOW, deep={"7"})
        self.assertEqual([p[2] for p in got["7"]], ["Old Show"])
        self.assertEqual([p[2] for p in got["8"]], ["Recent Show"])
        stream = io.BytesIO(xml(prog("7", NOW - 20 * H, NOW - 19 * H, "Old Show")))
        self.assertEqual(list(epgenius.read_listings(stream, now=NOW)), [], "no deep, 3 h back")


class MergePast(unittest.TestCase):
    def test_carries_ended_deep_programs_only(self):
        prev = {
            "arc": [(NOW - 36 * H, NOW - 35 * H, "Too old", ""),
                    (NOW - 5 * H, NOW - 4 * H, "Kept", ""),
                    (NOW - 5 * H, NOW - 4 * H, "Kept", ""),
                    (NOW - 2 * H, NOW - H, "In fresh", ""),
                    (NOW - H, NOW + H, "Still running", "")],
            "plain": [(NOW - 5 * H, NOW - 4 * H, "Plain old", "")],
        }
        fresh = {
            "arc": [(NOW - 2 * H, NOW - H, "In fresh", ""), (NOW, NOW + H, "Now", "")],
            "plain": [(NOW, NOW + H, "New", "")],
        }
        got = epg.merge_past(prev, fresh, {"arc"}, NOW)
        self.assertEqual([p[2] for p in got["arc"]], ["Kept", "In fresh", "Now"])
        self.assertEqual([p[2] for p in got["plain"]], ["New"])
        self.assertEqual(got["arc"][0], (NOW - 5 * H, NOW - 4 * H, "Kept", ""))
        self.assertEqual(len(prev["arc"]), 5, "inputs are not changed")
        self.assertEqual(len(fresh["arc"]), 2)

    def test_deep_before_limits_carryover(self):
        prev = {"arc": [(NOW - 10 * H, NOW - 9 * H, "Nine old", ""), (NOW - 2 * H, NOW - H, "Two old", "")]}
        got = epg.merge_past(prev, {}, {"arc"}, NOW, deep_before=3 * H)
        self.assertEqual([p[2] for p in got["arc"]], ["Two old"])

    def test_channel_dropped_from_fresh_keeps_its_ended_shows(self):
        prev = {"arc": [(NOW - 2 * H, NOW - H, "Old", "")]}
        got = epg.merge_past(prev, {}, {"arc"}, NOW)
        self.assertEqual(got["arc"], [(NOW - 2 * H, NOW - H, "Old", "")])


class PastListings(unittest.TestCase):
    def test_same_links_archive_rows_only(self):
        rows = [
            {"id": "plain", "epg": "shared", "ar": 0, "x": False},
            {"id": "arc", "epg": "shared", "ar": 2, "x": False},
            {"id": "arc_other", "epg": "shared", "ar": 2, "x": True},
        ]
        guide = {"shared": [(NOW - 5 * H, NOW - 4 * H, "Past Show", "")]}
        got = epg.past_listings(guide, rows, NOW, TAGGER)
        self.assertEqual([r[0] for r in got["rows"]], ["arc"])
        self.assertEqual(got["same"], {"arc": ["arc_other"]})
        self.assertNotIn("plain", json.dumps(got))
        only_plain = epg.past_listings(guide, [{"id": "plain", "epg": "shared", "ar": 0, "x": False}], NOW, TAGGER)
        self.assertEqual((only_plain["rows"], only_plain["same"]), ([], {}))

    def test_windows_are_grouped_apart_so_a_short_archive_never_hides_a_longer_one(self):
        rows = [
            {"id": "short", "epg": "mixed", "ar": 1, "x": False},
            {"id": "long", "epg": "mixed", "ar": 2, "x": True},
        ]
        guide = {"mixed": [(NOW - 30 * H, NOW - 29 * H, "Twenty Nine Hours", ""),
                           (NOW - 5 * H, NOW - 4 * H, "Recent", "")]}
        got = epg.past_listings(guide, rows, NOW, TAGGER)
        self.assertEqual([(r[0], r[1]) for r in got["rows"]],
                         [("long", "Twenty Nine Hours"), ("short", "Recent"), ("long", "Recent")])
        self.assertEqual(got["same"], {}, "different archive windows are not aliases")

    def test_aliases_survive_when_the_representative_changes(self):
        rows = [
            {"id": "first", "epg": "alias", "ar": 2, "x": True},
            {"id": "second", "epg": "alias", "ar": 2, "x": True},
            {"id": "preferred", "epg": "alias", "ar": 2, "x": False},
        ]
        guide = {"alias": [(NOW - 5 * H, NOW - 4 * H, "Alias Show", "")]}
        got = epg.past_listings(guide, rows, NOW, TAGGER)
        self.assertEqual([r[0] for r in got["rows"]], ["preferred"])
        self.assertEqual(got["same"], {"preferred": ["first", "second"]})

    def test_ended_only_and_grouped_by_title(self):
        rows = [{"id": "arc", "epg": "e", "ar": 2, "x": False}]
        guide = {"e": [
            (NOW - 6 * H, NOW - 5 * H, "Same Show", "Episode One"),
            (NOW + H, NOW + 2 * H, "Later", ""),
            (NOW - 4 * H, NOW - 3 * H, "Same Show", "Episode Two"),
            (NOW - H // 2, NOW + H // 2, "On Now", ""),
            (NOW - 2 * H, NOW, "Ends Now", ""),
        ]}
        got = epg.past_listings(guide, rows, NOW, TAGGER)
        self.assertEqual(got["kind"], "past")
        self.assertEqual(got["fields"], ["id", "t", "k", "a"])
        by_title = {r[1]: r for r in got["rows"]}
        self.assertEqual(set(by_title), {"Same Show", "Ends Now"}, "current and future shows stay out")
        self.assertEqual(by_title["Same Show"][3], [NOW - 6 * H, NOW - 5 * H, NOW - 4 * H, NOW - 3 * H])
        self.assertEqual([r[1] for r in got["rows"]], ["Same Show", "Ends Now"], "earliest airing first")
        k = by_title["Same Show"][2]
        self.assertTrue(k.startswith(TAGGER.tag("Same Show")[1]))
        self.assertIn("episode", k.split())
        self.assertIn("one", k.split())
        self.assertNotIn("episode", by_title["Ends Now"][2].split())

    def test_ar_cap_and_rounded_30_minute_cutoff(self):
        rows = [
            {"id": "low", "epg": "low", "ar": 1, "x": False},
            {"id": "two", "epg": "two", "ar": 2, "x": False},
        ]
        guide = {
            "low": [
                (NOW - 24 * H - 2400, NOW - 24 * H - 1800, "Before cutoff", ""),
                (NOW - 24 * H - 1200, NOW - 24 * H - 600, "Just inside cutoff", ""),
                (NOW - 5 * H, NOW - 4 * H, "Recent", ""),
            ],
            "two": [
                (NOW - 34 * H, NOW - 32 * H - 2400, "Older than 32h", ""),
                (NOW - 32 * H + 600, NOW - 31 * H, "Inside 32h", ""),
            ],
        }
        got = epg.past_listings(guide, rows, NOW, TAGGER)
        self.assertEqual([r[1] for r in got["rows"] if r[0] == "low"], ["Just inside cutoff", "Recent"])
        self.assertEqual([r[1] for r in got["rows"] if r[0] == "two"], ["Inside 32h"], "ar=2 is capped at 32 h, not 48")
        # Same rows anywhere in the same 30-minute bucket: the cutoff holds still.
        for started in (NOW + 100, NOW + 150):
            self.assertEqual(epg.past_listings(guide, rows, started, TAGGER), got)
        # Crossing into the next bucket moves the low channel's cutoff up by 30 minutes.
        later = epg.past_listings(guide, rows, NOW + 300, TAGGER)
        self.assertEqual([r[1] for r in later["rows"] if r[0] == "low"], ["Recent"])


if __name__ == "__main__":
    unittest.main()
