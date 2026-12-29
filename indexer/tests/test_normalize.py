import datetime as dt
import os
import sys
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from normalize import Tagger, fold, is_separator, parse_event, strip_tags, title_year  # noqa: E402

NOW = dt.datetime(2026, 10, 22, 12, 0, tzinfo=ZoneInfo("America/New_York"))
ET = ZoneInfo("America/New_York")


def et(month, day, hour, minute, year=2026):
    return int(dt.datetime(year, month, day, hour, minute, tzinfo=ET).timestamp())


class Events(unittest.TestCase):
    def test_peacock_with_language(self):
        e = parse_event("Peacock 02: USA vs. Kenya (Español) @ 22 Oct 01:45 PM ET", now=NOW)
        self.assertEqual((e["net"], e["slot"], e["title"], e["lang"]), ("Peacock", 2, "USA vs. Kenya", "es"))
        self.assertEqual(e["start"], et(10, 22, 13, 45))

    def test_raceday(self):
        e = parse_event("Peacock 02: RACEDAY LIVE: Seattle SMX @ 22 Oct 01:45 PM ET", now=NOW)
        self.assertEqual(e["title"], "RACEDAY LIVE: Seattle SMX")
        self.assertEqual(e["start"], et(10, 22, 13, 45))

    def test_time_only_and_other_zone(self):
        e = parse_event("NHL 05: Kraken vs Oilers @ 7:00 PM PT", now=NOW)
        self.assertEqual(e["title"], "Kraken vs Oilers")
        self.assertEqual(e["start"], et(10, 22, 22, 0))

    def test_matchup_at_sign_and_month_first(self):
        e = parse_event("ESPN+ 14: Kraken @ Oilers @ Oct 22 7:00PM ET", now=NOW)
        self.assertEqual((e["net"], e["title"]), ("ESPN+", "Kraken @ Oilers"))
        self.assertEqual(e["start"], et(10, 22, 19, 0))

    def test_placeholder(self):
        self.assertTrue(parse_event("Peacock 07: No Event Streaming", now=NOW)["placeholder"])
        self.assertTrue(parse_event("NFL 12 -", now=NOW)["placeholder"])

    def test_plain_channels_are_not_events(self):
        self.assertIsNone(parse_event("WFLA 8 - Tampa", now=NOW))
        self.assertIsNone(parse_event("Fox 5 New York", now=NOW))
        self.assertIsNone(parse_event("Sky Sports F1", now=NOW))

    def test_day_month_order(self):
        e = parse_event("DAZN 3: Verstappen Onboard (F1) | 24/10 13:00 ET", now=NOW)
        self.assertEqual(e["start"], et(10, 24, 13, 0))

    def test_year_rollover(self):
        e = parse_event("PPV 3: UFC 330 @ 2 Jan 10:00 PM ET", now=dt.datetime(2026, 12, 30, tzinfo=ET))
        self.assertEqual(e["start"], et(1, 2, 22, 0, year=2027))


class Names(unittest.TestCase):
    def test_strip_tags(self):
        self.assertEqual(strip_tags("US: ESPN ᶠᴴᴰ")[0], "ESPN")
        name, info = strip_tags("|UK| Sky Sports Main Event 4K (Backup)")
        self.assertEqual((name, info["country"], info["quality"], info["backup"]), ("Sky Sports Main Event", "uk", 4, True))
        self.assertEqual(strip_tags("ESPN - Live")[0], "ESPN - Live")

    def test_separators(self):
        self.assertTrue(is_separator("##### NHL #####"))
        self.assertTrue(is_separator("---- USA ----"))
        self.assertTrue(is_separator("★★★★★"))
        self.assertFalse(is_separator("NHL Network"))

    def test_movies(self):
        self.assertEqual(title_year("EN - Resident Evil: Afterlife (2010) [4K]")[:2], ("Resident Evil: Afterlife", 2010))
        self.assertEqual(title_year("|EN| Resident Evil 2002")[:2], ("Resident Evil", 2002))
        self.assertEqual(title_year("Blade Runner 2049 (2017)")[:2], ("Blade Runner 2049", 2017))

    def test_fold(self):
        self.assertEqual(fold("Résident Evil: Afterlife!"), "resident evil afterlife")


class Tagging(unittest.TestCase):
    tagger = Tagger()

    def test_matchup_gets_league(self):
        tags, kw = self.tagger.tag("Kraken vs Oilers")
        self.assertIn("nhl", tags)
        self.assertIn("hockey", kw)
        self.assertIn("seattle", kw)

    def test_ambiguous_nicknames_resolved_by_opponent(self):
        tags, _ = self.tagger.tag("Kings vs Jets")
        self.assertEqual({t for t in tags if not t.startswith("team")}, {"nhl"})
        tags, _ = self.tagger.tag("Kings vs Lakers")
        self.assertEqual({t for t in tags if not t.startswith("team")}, {"nba"})

    def test_smx(self):
        tags, kw = self.tagger.tag("RACEDAY LIVE: Seattle SMX")
        self.assertIn("supercross", tags)
        self.assertIn("supercross", kw)
        self.assertNotIn("nhl", tags)  # "Seattle" alone isn't the Kraken

    def test_bare_nickname_needs_context(self):
        self.assertNotIn("nba", self.tagger.tag("Heat TV")[0])
        self.assertIn("nba", self.tagger.tag("Heat Live", context="NBA Games")[0])

    def test_junior_teams_are_not_pro(self):
        self.assertNotIn("nfl", self.tagger.tag("flohockey: 2026 Nepean Raiders vs Smiths Falls Bears (Home)")[0])

    def test_full_team_name(self):
        self.assertIn("team:nfl:sea", self.tagger.tag("Seattle Seahawks Postgame")[0])

    def test_user_alias(self):
        t = Tagger(extra_aliases={"hockey night": ["hnic"]})
        self.assertIn("hockey night", t.tag("HNIC Saturday")[1])


class Matchups(unittest.TestCase):
    tagger = Tagger()

    def mu(self, text, context=""):
        m = self.tagger.matchup(text, context)
        return m and (m["league"], [t["abbr"] for t in m["teams"]], m["at"], m["note"])

    def test_full_names_and_at(self):
        self.assertEqual(self.mu("NFL: Atlanta Falcons at Chicago Bears"), ("nfl", ["ATL", "CHI"], True, ""))

    def test_note_keeps_what_matters(self):
        self.assertEqual(self.mu("World Series - Game 1: Tampa Bay Rays at Milwaukee Brewers")[3], "World Series · Game 1")
        self.assertEqual(self.mu("NFL Football: Prime Vision Week 7 New England Patriots vs. Chicago Bears")[3], "Prime Vision Week 7")
        self.assertEqual(self.mu("Tampa Bay Lightning vs. Colorado Avalanche (Lightning Broadcast)")[3], "Lightning Broadcast")

    def test_nicknames_city_shorthand_and_context(self):
        self.assertEqual(self.mu("Lightning @ Avalanche")[:3], ("nhl", ["TBL", "COL"], True))
        self.assertEqual(self.mu("NY Rangers vs LA Kings")[1], ["NYR", "LAK"])
        self.assertIsNone(self.mu("Giants vs Cardinals"))  # NFL or MLB?
        self.assertEqual(self.mu("Giants at Cardinals", "NFL Backup")[0], "nfl")

    def test_other_teams_with_pro_nicknames(self):
        self.assertIsNone(self.mu("2026 Belleville Senators vs Wilkes-Barre/Scranton Penguins"))
        self.assertIsNone(self.mu("Queen Anne's County Lions vs Kent Island Buccaneers"))
        self.assertIsNone(self.mu("Austin FC II vs San Jose Earthquakes II"))
        self.assertIsNone(self.mu("Newcastle Jets vs. Macarthur FC"))

    def test_event_formats(self):
        e = parse_event("Peacock Live Events #10 | NFL: Atlanta Falcons at Chicago Bears - 8pm Eastern", now=NOW)
        self.assertEqual((e["net"], e["slot"], e["title"]), ("Peacock Live Events", 10, "NFL: Atlanta Falcons at Chicago Bears"))
        self.assertEqual(e["start"], et(10, 22, 20, 0))
        e = parse_event("NFL  | 11 - 4:25pm Packers at Lions", now=NOW)
        self.assertEqual((e["net"], e["title"]), ("NFL", "Packers at Lions"))
        e = parse_event("MAX UK 13: NWSL: Portland Thorns FC - North Carolina Courage @ 24 Oct 03:00 AM London", now=NOW)
        self.assertEqual(e["title"], "NWSL: Portland Thorns FC - North Carolina Courage")
        e = parse_event("TOD EN 31: MLB: Seattle Mariners Vs Texas Rangers @ 22 Oct 02:20 AM GMT-1", now=NOW)
        self.assertEqual(e["title"], "MLB: Seattle Mariners Vs Texas Rangers")
        self.assertEqual(e["start"], int(dt.datetime(2026, 10, 22, 3, 20, tzinfo=dt.timezone.utc).timestamp()))


if __name__ == "__main__":
    unittest.main()
