import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sports  # noqa: E402
import sportsfeed  # noqa: E402


def team(abbr, location, name, short=None):
    """A team as the feed has it (ESPN's names for it), made ready for matching."""
    return sports.ready({"abbr": abbr, "name": short or location, "names": [f"{location} {name}", short or location, location, name]})


def game(gid, away, home, t=None):
    return {"id": gid, "lg": gid.split(":")[0], "t": t or T, "st": "pre", "a": away, "h": home}


SAT_NOON = "2026-10-24T16:00Z"
T = 1792857600  # SAT_NOON


def row(rid, title, start=T, net="ESPN+", cat=""):
    return {"id": rid, "t": title, "c": cat, "ev": [start, net, 1]}


class Feed(unittest.TestCase):
    def test_join_and_public(self):
        """The feed's three parts back into a game, and what the app gets of it."""
        teams = {"221": {"abbr": "PITT", "name": "Pitt", "names": ["Pittsburgh Panthers", "Pitt"]},
                 "2390": {"abbr": "MIA", "name": "Miami", "logo": "/i/teamlogos/ncaa/500/2390.png", "names": ["Miami Hurricanes"]}}
        schedule = [{"id": "ncaaf:7", "t": T, "st": "in", "tv": "ABC", "a": {"id": "221"}, "h": {"id": "2390", "rank": 1}}]
        live = {"ncaaf:7": {"d": "Q2 4:12", "o": "MIA -20.5", "a": {"score": "3"}, "h": {"score": "14"}}}
        g = sportsfeed.join(teams, schedule, live)[0]
        self.assertEqual((g["lg"], g["d"], g["o"], g["a"]["score"], g["h"]["rank"], g["h"]["logo"]),
                         ("ncaaf", "Q2 4:12", "MIA -20.5", "3", 1, "/i/teamlogos/ncaa/500/2390.png"))
        self.assertEqual((g["a"]["_names"], g["a"]["_abbr"]), (["pitt", "pittsburgh panthers"], "pitt"))
        out = sports.public(g, ["s1"])
        self.assertEqual(out["h"], {"id": "2390", "abbr": "MIA", "name": "Miami", "logo": "/i/teamlogos/ncaa/500/2390.png",
                                    "rank": 1, "score": "14"})
        self.assertEqual(out["s"], ["s1"])
        race = sportsfeed.join({}, [{"id": "f1:12", "t": T, "st": "pre", "r": {"ev": "United States GP", "ses": "Qualifying", "at": "Austin"}}], {})[0]
        self.assertNotIn("a", sports.public(race, []))


class Match(unittest.TestCase):
    games = [game("ncaaf:0", team("PITT", "Pittsburgh", "Panthers", "Pitt"), team("MIA", "Miami", "Hurricanes")),
             game("ncaaf:1", team("M-OH", "Miami (OH)", "RedHawks", "Miami OH"), team("OHIO", "Ohio", "Bobcats")),
             game("ncaab:0", team("PITT", "Pittsburgh", "Panthers", "Pitt"), team("MIA", "Miami", "Hurricanes"))]

    def test_either_order_ranks_and_notes(self):
        m = sports.match(self.games, [row("a", "#1 Miami vs. Pitt (Exhibition)"), row("b", "NCAA Football: Pittsburgh Panthers @ Miami")])
        self.assertEqual(m["ncaaf:0"], ["a", "b"])

    def test_longest_name_wins(self):
        m = sports.match(self.games, [row("c", "Miami OH vs Ohio")])
        self.assertEqual(m, {"ncaaf:1": ["c"]})

    def test_state_in_brackets(self):
        m = sports.match(self.games, [row("g", "Miami (OH) vs. Ohio"), row("h", "Pitt @ Miami (FL)")])
        self.assertEqual(m, {"ncaaf:1": ["g"], "ncaaf:0": ["h"]})

    def test_sport_word_breaks_ties(self):
        m = sports.match(self.games, [row("d", "Pitt vs Miami", cat="NCAA MEN's BASKETBALL")])
        self.assertEqual(m, {"ncaab:0": ["d"]})

    def test_volleyball_isnt_the_basketball_game(self):
        """The same two schools play volleyball and women's basketball the same night."""
        both = self.games + [game("ncaaw:0", team("PITT", "Pittsburgh", "Panthers", "Pitt"), team("MIA", "Miami", "Hurricanes")),
                             game("ncaavb:0", team("PITT", "Pittsburgh", "Panthers", "Pitt"), team("MIA", "Miami", "Hurricanes"))]
        m = sports.match(both, [row("v", "Pitt vs Miami", cat="NCAA Volleyball"), row("w", "Pitt vs Miami (WVB)"),
                                row("b", "Pitt vs Miami", cat="NCAA Women's Basketball")])
        self.assertEqual(m, {"ncaavb:0": ["v", "w"], "ncaaw:0": ["b"]})

    def test_time_window(self):
        bball = [g for g in self.games if g["lg"] == "ncaab"]
        self.assertEqual(sports.match(bball, [row("e", "Pitt vs Miami", start=T - 22 * 3600)]), {})
        # Football: a dateless "9:30am" listing two days early is still this week's game.
        self.assertEqual(sports.match(self.games, [row("f", "Pitt at Miami", start=T - 50 * 3600)]), {"ncaaf:0": ["f"]})


class Racing(unittest.TestCase):
    sessions = [
        {"id": "f1:11", "lg": "f1", "t": 1792863000, "st": "post", "r": {"ev": "United States GP", "ses": "Practice 3", "at": "Austin"},
         "top": ["L. Hamilton", "M. Verstappen", "C. Leclerc"], "tv": "Apple TV"},
        {"id": "f1:12", "lg": "f1", "t": 1792875600, "st": "pre", "r": {"ev": "United States GP", "ses": "Qualifying", "at": "Austin"},
         "top": [], "tv": "Apple TV"},
        {"id": "nascar:9", "lg": "nascar", "t": 1792951200, "st": "pre", "r": {"ev": "Talladega", "ses": "Race", "at": ""},
         "top": [], "tv": "NBC, HBO Max"}]
    FP3, QUAL = 1792863000, 1792875600

    def test_session_words(self):
        self.assertEqual([sports.session_of(t) for t in (
            "formula 1 united states practice 3 main broadcast", "f1 sprint qualifying", "formula 1 qualifying",
            "f1 sprint", "nascar cup series yellawood 500", "formula 1 practice", "free practice 1", "qualifying 2",
            "feature race", "sprint race", "warm up motogp", "australiens grand prix uppvarmning motogp", "race 2")],
            ["Practice 3", "Sprint Qualifying", "Qualifying", "Sprint", "Race", "Practice", "Practice 1", "Qualifying 2",
             "Race", "Sprint", "Warm Up", "Warm Up", "Race 2"])
        self.assertTrue(sports.same_session("Qualifying", "Qualifying 2"))
        self.assertTrue(sports.same_session("Race", "Race 1"))
        self.assertFalse(sports.same_session("Race 2", "Race 1"))
        self.assertFalse(sports.same_session("Race", "Reverse Grid Race"))

    def test_match(self):
        live = [
            {"id": "a", "t": "AppleTV 01 | Formula 1: United States: Practice 3 - Main Broadcast", "ev": [self.FP3 - 1500, "Apple TV F1", 1]},
            {"id": "b", "t": "Formula 1 Timing Channel - United States Grand Prix Qualifying", "ev": [self.QUAL, "F1 TV", 2]},
            {"id": "c", "t": "F1 Academy: Race 2", "ev": [self.QUAL, "F1 TV", 3]},
            {"id": "d", "t": "NASCAR Cup Series Qualifying: YellaWood 500", "ev": [self.QUAL, "TSN+", 4]},  # no such session
            {"id": "n", "t": "NBC (EVENT ONLY)", "c": "Sports"},
            {"id": "n2", "t": "NBC Sports (Event Only)", "c": "Sports"},
            {"id": "hbo", "t": "HBO Max", "c": "Movies"},
        ]
        m = sports.match_racing(self.sessions, live)
        self.assertEqual(m, {"f1:11": ["a"], "f1:12": ["b"]})
        self.assertEqual(sports.network_streams(self.sessions, live, m), {"nascar:9": ["n"]})

    def test_guide(self):
        race = 1792951200
        live = [
            {"id": "cam", "t": "NASCAR Cup Series On-Board Camera: YellaWood 500 - Kyle Larson", "ev": [race, "TSN+", 1]},
            {"id": "ktuu", "t": "AK | Anchorage | NBC KTUU", "c": "USA | Local NBC", "epg": "NBCKTUU.us", "q": 2},
            {"id": "news", "t": "Tubi: KTVH News Helena", "c": "USA | Tubi TV", "epg": "nbc12ktvh.us", "q": 3},
            {"id": "cbs", "t": "AL | Huntsville | CBS WHNT", "c": "USA | Local CBS", "epg": "CBSWHNT.us"},
            {"id": "late", "t": "NBC Sports NOW", "c": "USA", "epg": "replays"},
        ]
        guide = {
            "NBCKTUU.us": [(race - 1800, race, "NASCAR Cup Series Countdown to Green", ""), (race, race + 14400, "NASCAR Cup Series : YellaWood 500 ᴸᶦᵛᵉ", "")],
            "nbc12ktvh.us": [(race, race + 14400, "NASCAR Cup Series", "")],
            "CBSWHNT.us": [(race, race + 10800, "NFL Football : Cleveland Browns at Tennessee Titans ᴸᶦᵛᵉ", "")],
            "replays": [(race + 86400, race + 90000, "NASCAR Cup Series : YellaWood 500", "")],
        }
        nfl = {"id": "nfl:1", "lg": "nfl", "t": race, "tv": "CBS",
               "a": team("CLE", "Cleveland", "Browns", "Browns"), "h": team("TEN", "Tennessee", "Titans", "Titans")}
        games = self.sessions + [nfl]
        on = sports.guide_streams(games, live, guide)
        self.assertEqual(on, {"nascar:9": ["ktuu", "news"], "nfl:1": ["cbs"]}, "the local NBC before a news feed on its guide")
        both, _ = sports.with_guide({"nascar:9": ["cam"]}, on, live)
        self.assertEqual(both["nascar:9"], ["ktuu", "news", "cam"], "the broadcast before one car's camera")
        self.assertEqual(sports.guide_streams(games, live, guide, "Helena")["nascar:9"], ["news", "ktuu"], "the home market first")

    def test_market(self):
        self.assertEqual([sports.in_market(t, m) for t, m in (
            ("IA | Des Moines | NBC WHO", "IA"), ("IA | Des Moines | NBC WHO", "des moines"), ("IA | Des Moines | NBC WHO", "MN"),
            ("Rapid City | NBC KNBN", "SD, Rapid City"), ("Rapid City | NBC KNBN", "SD"), ("CA | Bakersfield | NBC KGET", ""))],
            [1, 2, 0, 2, 0, 0])

    def test_locals(self):
        live = [{"id": f"l{n}", "t": f"S{n} | City {n} | NBC", "c": "USA | Local NBC"} for n in range(5)] + [
            {"id": "tubi", "t": "Tubi: KTVH News Helena", "c": "USA | Tubi TV"}]
        streams, local = sports.with_guide({}, {"g": ["l0", "l1", "l2", "tubi", "l3", "l4"]}, live)
        self.assertEqual((streams["g"], local["g"]), (["l0", "l1", "l2"], ["l3", "l4"]), "the rest: local stations only")


WARMUP, RACE = 1792881600, 1792897200  # 2026-10-24 22:40 and 2026-10-25 03:00 UTC


class Schedules(unittest.TestCase):
    def test_motogp(self):
        ses = lambda n, name, t: {"id": f"motogp:{n}", "lg": "motogp", "t": t, "st": "pre",  # noqa: E731
                                  "r": {"ev": "Australian GP", "ses": name, "at": "Phillip Island Circuit"}}
        games = [ses(7, "Qualifying 2", 1792800900), ses(8, "Warm Up", WARMUP), ses(9, "Race", RACE)]
        live = [
            {"id": "w", "t": "Warm Up: MotoGP | Round 18 | Australia", "ev": [WARMUP, "MAX UK", 1]},
            {"id": "r", "t": "Australiens Grand Prix: Race (MotoGP)", "ev": [RACE, "ViaPlay SE", 2]},
            {"id": "m2", "t": "Race: Moto2 | Round 18 | Australia", "ev": [RACE - 3600, "MAX UK", 3]},
        ]
        self.assertEqual(sports.match_racing(games, live), {"motogp:8": ["w"], "motogp:9": ["r"]})

    def test_smx(self):
        games = [{"id": "smx:20270109", "lg": "smx", "t": 1799539200, "st": "pre",
                  "r": {"ev": "Supercross · Round 1", "ses": "Angel Stadium", "at": "Anaheim, CA"}}]
        live = [{"id": "a", "t": "Monster Energy AMA Supercross: Anaheim 1", "ev": [1799539200 - 1800, "Peacock", 1]},
                {"id": "b", "t": "World Supercross: Abu Dhabi", "ev": [1799539200, "FloRacing", 2]}]
        self.assertEqual(sports.match_racing(games, live), {"smx:20270109": ["a"]})

    def test_smx_short_names(self):
        t = 1799539200
        games = [{"id": "smx:1", "lg": "smx", "t": t, "r": {"ev": "Supercross · Round 1", "ses": "Angel Stadium", "at": ""}}]
        names = ["AMA SX: Anaheim 1", "450SX Main Event", "Moto-X Live", "MotoX Anaheim", "Super Cross Round 1",
                 "SMX Round 1", "Pro MX: Fox Raceway", "450 MX Motos", "MX Nationals: Hangtown", "Super Motocross"]
        not_it = ["MX: ADN 40", "MX: National Geographic", "Liga MX: America v Chivas", "MXGP of Spain", "WSX Round 1", "Motocross des Nations"]
        live = [{"id": n, "t": n, "ev": [t, "", 1]} for n in names + not_it]
        self.assertEqual(sports.match_racing(games, live), {"smx:1": names})



class Fights(unittest.TestCase):
    MAIN = 1793491200  # Sat 31 Oct 2026, 8pm ET
    card = [{"id": "ufc:1", "lg": "ufc", "t": MAIN - 3 * 3600, "st": "pre", "_k": "fight",
             "r": {"ev": "UFC Fight Night: Moicano vs. Nolan", "ses": "Prelims", "at": "Las Vegas, NV"}},
            {"id": "ufc:2", "lg": "ufc", "t": MAIN, "st": "pre", "_k": "fight",
             "r": {"ev": "UFC Fight Night: Moicano vs. Nolan", "ses": "Main Card", "at": "Las Vegas, NV"}},
            {"id": "ufc:9", "lg": "ufc", "t": MAIN - 7 * 86400, "st": "post", "_k": "fight",
             "r": {"ev": "UFC 333: Volkanovski vs. Evloev", "ses": "Main Card", "at": "Abu Dhabi"}},
            {"id": "boxing:10", "lg": "boxing", "t": MAIN - 9 * 3600, "st": "pre", "_k": "fight",
             "r": {"ev": "Canelo Álvarez vs Christian Mbilli", "ses": "", "at": "Riyadh"}}]

    def test_streams(self):
        """Titles from a real provider list: the part by its words, a card by its number when
        there's no time, and nothing for a press conference or a movie channel."""
        live = [{"id": "a", "t": "UFC Fight Night: Moicano vs Nolan", "ev": [self.MAIN, "ESPN+", 1]},
                {"id": "b", "t": "UFC Fight Night Prelims: Moicano vs. Nolan", "ev": [self.MAIN - 3 * 3600, "Paramount+", 2]},
                {"id": "c", "t": "UFC 333 Volkanovksi v Evloev (Special Feed)", "c": "Live Pay-Per View", "ev": [None, "LIVE EVENT"]},
                {"id": "d", "t": "Canelo vs. Mbilli: Press Conference", "ev": [self.MAIN - 50 * 3600, "DAZN UK", 32]},
                {"id": "e", "t": "Canelo vs. Mbilli", "ev": [self.MAIN - 10 * 3600, "DAZN CA", 3]},
                {"id": "f", "t": "24/7 Christopher Nolan", "ev": [self.MAIN, "Movies", 1]},
                {"id": "g", "t": "Nolan vs Smith", "ev": [self.MAIN, "Boxing", 1]},
                {"id": "h", "t": "Canelo vs. Mbilli: Weigh-In", "ev": [self.MAIN - 20 * 3600, "DAZN CA", 4]}]
        self.assertEqual(sports.match_fights(self.card, live), {"ufc:2": ["a"], "ufc:1": ["b"], "ufc:9": ["c"], "boxing:10": ["e"]})

    def test_public(self):
        g = {**self.card[1], "a": sports.ready({"id": "1", "name": "Moicano", "names": ["Renato Moicano"], "logo": "img/f1.png", "rec": "21-7-1"})}
        self.assertEqual(sports.public(g, [])["a"], {"id": "1", "name": "Moicano", "logo": "img/f1.png", "rec": "21-7-1"})

    def test_not_racing(self):
        """A card is shaped like a race weekend, but racing's matching leaves it alone."""
        self.assertEqual(sports.match_racing(self.card, [{"id": "a", "t": "UFC Fight Night: Moicano vs Nolan", "ev": [self.MAIN, "ESPN+", 1]}]), {})



class PremiumFeed(unittest.TestCase):
    """The feed's gate asks for a pass on live scores, odds and Kalshi."""

    def board(self, token, refuse_live):
        import urllib.error
        files = {"index.json": {"leagues": {"nba": {"kind": "team", "teams": "t1", "schedule": "s1", "live": "l1"}}},
                 "t1": {"teams": {"1": {"name": "Celtics"}, "2": {"name": "Nets"}}},
                 "s1": {"games": [{"id": "nba:9", "t": 100, "a": {"id": "1"}, "h": {"id": "2"}}]},
                 "l1": {"games": {"nba:9": {"st": "in", "a": {"sc": 50}, "h": {"sc": 48}}}}}
        self.sent = []

        def get(url, token=None):
            name = url.rsplit("/", 1)[1]
            self.sent.append((name, token))
            if name == "l1" and refuse_live and not token:
                raise urllib.error.HTTPError(url, 402, "Premium", {}, None)
            return files[name]
        return sportsfeed.FeedBoard("https://feed", get=get, token=token)

    @staticmethod
    def pass_(exp, can=("sports",)):
        import base64, json, time
        body = base64.urlsafe_b64encode(json.dumps({"sub": "server:x", "can": list(can), "exp": time.time() + exp}).encode()).decode()
        return f"h.{body}.sig"

    def test_without_a_pass_the_games_come_without_scores_and_nothing_is_asked(self):
        for token in ("", self.pass_(-60), self.pass_(3600, ["offload"])):
            b = self.board(token, refuse_live=True)
            self.assertEqual(b.step(), {"nba"})
            g = b.games("nba")[0]
            self.assertEqual((g["id"], g.get("st"), g["a"].get("sc")), ("nba:9", None, None))
            self.assertNotIn("l1", dict(self.sent))
            with self.assertRaises(urllib.error.HTTPError):
                b.odds("nba:9")

    def test_while_the_feed_says_free_nobody_needs_a_pass(self):
        import time
        b = self.board("", refuse_live=False)
        files = b.get

        def get(url, token=None):
            out = files(url, token)
            return {**out, "free": time.time() + 3600} if url.endswith("index.json") else out
        b.get = get
        self.assertFalse(b.has_premium())
        b.step()
        self.assertEqual(b.games("nba")[0]["a"]["sc"], 50)  # the scores, from the first read on
        self.assertTrue(b.has_premium())
        b.index["free"] = time.time() - 1  # and when it's over, as before
        self.assertFalse(b.has_premium())

    def test_the_pass_goes_only_with_live_odds_and_kalshi(self):
        token = self.pass_(3600)
        b = self.board(token, refuse_live=True)
        b.step()
        self.assertEqual(b.games("nba")[0]["a"]["sc"], 50)
        self.assertEqual(dict(self.sent), {"index.json": None, "t1": None, "s1": None, "l1": token})

    def test_a_games_sheet_is_premium_and_the_new_fields_come_through(self):
        """Who starts and the playoff chance ride in the feed's own files; the sheet is asked for
        with the pass, and a feed from before sheets says it has none."""
        teams = {"1": {"name": "Oilers"}, "2": {"name": "Flyers"}}
        g = sportsfeed.join(teams, [{"id": "nhl:9", "t": 100, "a": {"id": "1"}, "h": {"id": "2", "sp": {"n": "D. Vladar", "p": "G", "ok": True}}}],
                            {"nhl:9": {"a": {"po": 62}, "h": {"po": 8}}})[0]
        out = sports.public(g, [])
        self.assertEqual((out["h"]["sp"], out["a"]["po"], out["h"]["po"]), ({"n": "D. Vladar", "p": "G", "ok": True}, 62, 8))
        race = sportsfeed.join({}, [{"id": "f1:1", "t": 100, "r": {"ev": "Las Vegas GP", "ses": "Race", "at": ""}}], {"f1:1": {"grid": ["Norris", "Russell"]}})[0]
        self.assertEqual(sports.public(race, [])["grid"], ["Norris", "Russell"])

        import urllib.error
        token = self.pass_(3600)
        b = self.board(token, refuse_live=False)
        b.step()
        self.assertFalse(b.sheets())
        b.index["sheets"] = True
        self.assertTrue(b.sheets())
        b.get = lambda url, token=None: self.sent.append((url, token)) or {"g": "nba:9", "tv": ["ESPN"]}
        self.assertEqual((b.sheet("nba:9"), self.sent[-1]), ({"g": "nba:9", "tv": ["ESPN"]}, ("https://feed/sheet/nba:9.json", token)))

        def gone(url, token=None):
            raise urllib.error.HTTPError(url, 404, "no such game", {}, None)
        b.get = gone
        self.assertIsNone(b.sheet("nba:404"))
        with self.assertRaises(urllib.error.HTTPError):
            self.board("", refuse_live=True).sheet("nba:9")  # no pass: not asked


class Channels(unittest.TestCase):
    """Whip-around channels (RedZone and the like): matched on the title, dated slots only near a game."""

    def found(self, lg, rows, games=()):
        return {c["id"]: c["s"] for c in sports.league_channels(lg, list(games), rows)}

    def standing(self, rid, title):
        return {"id": rid, "t": title, "c": "", "ev": None}

    def test_standing_channels(self):
        rows = [self.standing("a", "NFL RedZone"), self.standing("b", "NFL Red Zone HD"), self.standing("c", "US| NFL Network")]
        self.assertEqual(self.found("nfl", rows), {"redzone": ["a", "b"]})
        self.assertEqual(self.found("nfl", []), {})
        self.assertEqual(self.found("nhl", rows), {})
        out = sports.league_channels("mlb", [], [self.standing("m", "MLB Big Inning")])
        self.assertEqual(out, [{"id": "big-inning", "name": "MLB Big Inning", "sub": "Whip-around", "min": 2, "s": ["m"]}])

    def test_each_league(self):
        cases = {"mlb": ["MLB Big Inning", "Mosaico MLB", "MLB Mosaico"], "epl": ["EPL Goal Rush", "Goal Rush: Multi View"],
                 "ucl": ["UCL Multi View 1", "Champions League Multiview", "Multi-View UCL"], "mls": ["MLS 360", "MLS360"],
                 "nba": ["NBA Whiparound", "NBA Crunch Time", "NBA CrunchTime", "Whip Around NBA"], "nhl": ["NHL Frozen Frenzy"],
                 "f1": ["F1 Multiview", "Formula One: Multi-View", "Formel 1 Multi View"], "ufc": ["UFC Multi View"],
                 "nascar": ["NASCAR Multiview"]}
        for lg, titles in cases.items():
            for title in titles:
                self.assertTrue(self.found(lg, [self.standing("x", title)]), (lg, title))

    def test_lookalikes(self):
        for lg, title in [("mlb", "Mosaico Deportes"), ("ucl", "CBS Sports Golazo Network"), ("ucl", "Golazo Matchday-Serie A"),
                          ("ucl", "The Golazo Show"), ("mls", "Sportsnet 360"), ("mls", "Eurosport 360"), ("mls", "TOD 360"),
                          ("mls", "ESPN+ 360 (360p)"), ("nba", "NWSL Whiparound"), ("nba", "Syracuse Crunch"),
                          ("f1", "UFC Multiview"), ("ufc", "F1 Multiview")]:
            self.assertEqual(self.found(lg, [self.standing("x", title)]), {}, (lg, title))

    def test_dated_slots(self):
        near = game("nfl:1", {}, {}, T)
        rows = [self.standing("a", "NFL RedZone"), row("b", "NFL RedZone Sunday", T + 3600), row("c", "NFL RedZone - Week 7", T - 7 * 86400),
                row("d", "NFL RedZone - Week 9", T + 14 * 86400)]
        self.assertEqual(self.found("nfl", rows, [near]), {"redzone": ["a", "b"]})
        self.assertEqual(self.found("nfl", rows), {"redzone": ["a"]})  # no games: no slot
        # Standing channels come first however the rows are ordered, and a row is in once.
        self.assertEqual(self.found("nfl", [rows[1], rows[1], rows[0]], [near]), {"redzone": ["a", "b"]})

    def test_event_only(self):
        rows = [self.standing("a", "The Golazo Show"), row("b", "The Golazo Show: Matchday 4", T)]
        self.assertEqual(self.found("ucl", rows, [game("ucl:1", {}, {}, T)]), {"golazo-show": ["b"]})
        self.assertEqual(self.found("ucl", rows, [game("ucl:1", {}, {}, T + 86400)]), {})


if __name__ == "__main__":
    unittest.main()
