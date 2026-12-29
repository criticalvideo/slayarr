"""Sports games matched to the live channels that show them. The games come from the sports
feed (sportsfeed.py reads it; the scrapers live with the feed): this is only the
matching, the part that depends on each provider's channel list.

Pure functions (no I/O), so the matching can be tested. web/sports.js is the same matching for
the apps with no server: a change here is a change there (`node web/sports.test.js` compares).
"""

import bisect
import re

from normalize import _MATCHUP, fold

SPORT = {"nfl": "football", "ncaaf": "football", "nba": "basketball", "ncaab": "basketball",
         "wnba": "basketball", "ncaaw": "basketball", "nhl": "hockey", "mlb": "baseball",
         "ncaavb": "volleyball"}
WOMEN = {"wnba", "ncaaw"}  # not volleyball: its streams seldom say "women's"
WINDOW = 3 * 3600  # a stream's listed start vs the game's
# Football teams meet once a week, so a stream listed as "9:30am Steelers at Saints" (no date:
# read as today) can still be Sunday's game. Baseball teams play three days running: not there.
WIDE = {"nfl": 3.5 * 86400, "ncaaf": 3.5 * 86400}


# Which series a stream is (title, category and service folded together), and words that
# rule a series out (F1 Academy isn't F1, Indy NXT isn't IndyCar).
SERIES = {
    "f1": (r"\bf1\b|formula 1\b|formula one", r"academy|formula [23]\b|\bf[23]\b"),
    "indycar": (r"\bindycar\b|\bindy ?500\b", r"\bnxt\b"),
    "nascar": (r"nascar cup|\bcup series\b", None),
    "nascar2": (r"o ?reilly auto parts series|\borap\b|\bxfinity series\b", None),
    "nascar3": (r"nascar.*truck|\btruck series\b", None),
    "motogp": (r"\bmoto ?gp\b", r"\bmoto ?[23]\b"),
    "moto2": (r"\bmoto ?2\b", None),
    "moto3": (r"\bmoto ?3\b", None),
    "imsa": (r"\bimsa\b|weathertech|rolex 24|petit le mans|12 hours of sebring",
             r"carrera cup|michelin pilot|vp racing|mustang|lamborghini|ferrari challenge|prototype challenge"),
    "wec": (r"\bwec\b|world endurance|\ble mans\b|\bhours of\b", r"le mans cup|european le mans|asian le mans|\belms\b|hours of sebring|rolex 24"),
    "fe": (r"formula e\b|\be ?prix\b", None),
    "wsbk": (r"world ?sbk|\bwsbk\b|world superbike|superbike world", None),
    "f2": (r"formula 2\b|\bf2\b", None),
    "f3": (r"formula 3\b|\bf3\b", None),
    "f1academy": (r"f1 academy", None),
    "supercars": (r"\bsupercars\b|bathurst 1000|gold coast 500", None),
    # Also SX, MX, Moto-X ("moto x" once folded): a bare "MX" is usually Mexico ("MX: ADN 40",
    # "Liga MX"), so MX counts only next to a class, AMA, Pro or the nationals.
    "smx": (r"super ?cross|\bsuper ?moto ?cross\b|\bmoto ?cross\b|\bmoto ?x\b|\bs?mx playoffs?\b|\bsmx\b|\b(?:[245]50 ?)?sx\b"
            r"|\b(?:ama|pro|[245]50) ?mx\b|\bmx (?:nationals|round|rd)\b",
            r"arenacross|endurocross|world supercross|\bwsx\b|\bmxgp\b|\bfim\b|des nations|\bliga mx\b"),
}
RACE_WINDOW = 3 * 3600
# Motocross rounds list only a day (the site's time is a placeholder noon).
WINDOWS = {"smx": 10 * 3600}
# One race a night, no sessions to tell apart.
NO_SESSIONS = {"smx"}


# Whip-around and multiview channels (RedZone and the like), by league: shown over the league's
# games when enough of them are on (min), found by search any time. They're matched on the folded
# title alone. event_only: only a dated slot counts (a 24/7 channel of the same name isn't it).
_MV = r"\bmulti\s*view\b"
CHANNELS = {
    "nfl": [{"id": "redzone", "name": "NFL RedZone", "sub": "Whip-around", "min": 2, "re": r"\bred\s*zone\b"}],
    "mlb": [{"id": "big-inning", "name": "MLB Big Inning", "sub": "Whip-around", "min": 2,
             "re": r"\bbig\s*inning\b|\bmosaico\s+mlb\b|\bmlb\s+mosaico\b"}],
    "epl": [{"id": "goal-rush", "name": "Goal Rush", "sub": "Whip-around", "min": 2, "re": r"\bgoal\s*rush\b"}],
    "ucl": [{"id": "golazo-show", "name": "The Golazo Show", "sub": "Whip-around", "min": 2, "event_only": True,
             "re": r"\bgolazo\s+show\b"},
            {"id": "ucl-multiview", "name": "UCL Multiview", "sub": "Multiview", "min": 2,
             "re": r"(?:\bucl\b|\bchampions\s+league\b).*" + _MV + r"|" + _MV + r".*(?:\bucl\b|\bchampions\s+league\b)"}],
    "mls": [{"id": "mls-360", "name": "MLS 360", "sub": "Whip-around", "min": 2, "re": r"\bmls\s*360\b"}],
    "nba": [{"id": "nba-whiparound", "name": "NBA Whiparound", "sub": "Whip-around", "min": 2,
             "re": r"\bnba\b.*\b(?:whip\s*around|crunch\s*time)\b|\b(?:whip\s*around|crunch\s*time)\b.*\bnba\b"}],
    "nhl": [{"id": "frozen-frenzy", "name": "NHL Frozen Frenzy", "sub": "Whip-around", "min": 2, "re": r"\bfrozen\s*frenzy\b"}],
    "f1": [{"id": "f1-multiview", "name": "F1 Multiview", "sub": "Multiview", "min": 1,
            "re": r"(?:\bf1\b|\bformula\s*(?:1|one)\b|\bformel\s*1\b).*" + _MV + r"|" + _MV + r".*(?:\bf1\b|\bformula\s*(?:1|one)\b|\bformel\s*1\b)"}],
    "ufc": [{"id": "ufc-multiview", "name": "UFC Multiview", "sub": "Multiview", "min": 1,
             "re": r"\bufc\b.*" + _MV + r"|" + _MV + r".*\bufc\b"}],
    "nascar": [{"id": "nascar-multiview", "name": "NASCAR Multiview", "sub": "Multiview", "min": 1,
                "re": r"\bnascar\b.*" + _MV + r"|" + _MV + r".*\bnascar\b"}],
}
CHANNEL_WINDOW = 6 * 3600  # a dated slot counts when a game of the league starts this close to it


def league_channels(lg, games, live_rows, folded=None):
    """The league's whip-around channels with the streams that are them: [{id, name, sub, min, s}].
    Standing channels first, then dated slots near one of the league's games (so last week's
    "RedZone - Week 7" doesn't show). A channel with no streams is left out.
    folded: the rows' titles already folded, in the same order, to do it once for every league."""
    out = []
    rules = CHANNELS.get(lg, ())
    if rules and folded is None:
        folded = [fold(r.get("t", "")) for r in live_rows]
    for ch in rules:
        standing, dated, seen = [], [], set()
        for r, title in zip(live_rows, folded):
            if r["id"] in seen or not re.search(ch["re"], title):
                continue
            ev = r.get("ev")
            if ev and ev[0]:
                if any(abs(ev[0] - g["t"]) <= CHANNEL_WINDOW for g in games):
                    dated.append(r["id"])
                    seen.add(r["id"])
            elif not (ev or ch.get("event_only")):
                standing.append(r["id"])
                seen.add(r["id"])
        if standing or dated:
            out.append({"id": ch["id"], "name": ch["name"], "sub": ch["sub"], "min": ch["min"], "s": standing + dated})
    return out


def session_of(text):
    """Which session a racing stream title is, folded text -> "Practice 2", "Qualifying",
    "Sprint", "Race 1"... A number only when the text has one. The feed names sessions with the
    same function (its sources/base.py): keep the two the same."""
    num = lambda word: (lambda m: f" {m[1]}" if m else "")(re.search(rf"\b{word} ?([1-4])\b", text))  # noqa: E731
    if re.search(r"\bwarm ?up\b|uppvarmning", text):
        return "Warm Up"
    if re.search(r"sprint (?:qualifying|shootout)", text):
        return "Sprint Qualifying"
    if "hyperpole" in text:
        return "Hyperpole"
    if "shootout" in text:
        return "Shootout" + num("shootout")
    if "qualif" in text:
        return "Qualifying" + (num("qualifying") or num("q"))
    if re.search(r"\b(?:practice|fp ?\d|training)\b", text):
        return "Practice" + (num("practice") or num("fp"))
    if re.search(r"\bsprint\b", text):
        return "Sprint"
    if "reverse grid" in text:
        return "Reverse Grid Race"
    return "Race" + num("race")


def same_session(stream, sched):
    """A stream's session against a scheduled one: equal, or the stream doesn't say which
    of several ("Qualifying" for "Qualifying 2", "Race" for "Race 1")."""
    return stream == sched or (not stream[-1].isdigit() and sched.startswith(stream + " "))


def match_racing(games, live_rows, window=None):
    """{session id: [live row ids]}: event streams naming the series and the session, starting
    within RACE_WINDOW of it (the closest one wins). window: instead of the series' own."""
    sessions = [g for g in games if "r" in g]
    out = {}
    if not sessions:
        return out
    for r in live_rows:
        ev = r.get("ev")
        if not ev or not ev[0]:
            continue
        text = fold(f"{r['t']} {r.get('c') or ''} {ev[1]}")
        series = [lg for lg, (yes, no) in SERIES.items() if re.search(yes, text) and not (no and re.search(no, text))]
        if len(series) != 1:
            continue
        ses, near = session_of(text), window or WINDOWS.get(series[0], RACE_WINDOW)
        best = min((g for g in sessions if g["lg"] == series[0] and abs(g["t"] - ev[0]) <= near
                    and (series[0] in NO_SESSIONS or same_session(ses, g["r"]["ses"]))),
                   key=lambda g: abs(g["t"] - ev[0]), default=None)
        if best:
            out.setdefault(best["id"], []).append(r["id"])
    return out


# Fight cards: streams that name both fighters but aren't the fight.
NOT_THE_FIGHT = re.compile(r"press conference|weigh[ -]?ins?\b|face ?offs?\b|open workouts?|media day|countdown|embedded"
                           r"|preview|post ?fight|fight week|\bpodcast\b|\b24/7\b", re.I)
FIGHT_WINDOW = 8 * 3600  # a card runs for hours: a stream may be listed at the prelims or the main event
NOT_A_NAME = {"jr", "sr", "ii", "iii", "iv", "de", "da", "dos"}


def fight_keys(ev):
    """'UFC 333: Volkanovski vs. Evloev' -> ('ufc 333', [one side's name words], [the other's]);
    no number for an unnumbered card ('UFC Fight Night: ...', 'Canelo Álvarez vs Christian Mbilli')."""
    head, _, matchup = ev.rpartition(":")
    sides = re.split(r"\s+vs?\.?\s+", matchup or head, flags=re.I)
    words = [[w for w in fold(x).split() if w not in NOT_A_NAME and len(w) > 2] for x in sides]
    return (fold(head) if re.search(r"\d", head) else None,) + (tuple(words) if len(words) == 2 else ([], []))


def match_fights(games, live_rows, window=None):
    """{card part id: [live row ids]}: event streams naming a card's main event (a word of each
    fighter's name, one of them a surname: "Canelo vs Mbilli") or its number ("UFC 333"), near
    its time, and not its weigh-in. Which part by its words (prelims), else the main card. A
    stream with no time counts only by the card's number, which is never reused."""
    cards = {}
    for g in games:
        if g.get("_k") == "fight" and "r" in g:
            cards.setdefault((g["lg"], g["r"]["ev"]), []).append(g)
    keys = {card: fight_keys(card[1]) for card in cards}
    out = {}
    for r in live_rows:
        ev = r.get("ev")
        if not ev or not cards or NOT_THE_FIGHT.search(r["t"]):
            continue
        text = f" {fold(r['t'] + ' ' + (r.get('c') or ''))} "
        has = lambda w: f" {w} " in text  # noqa: E731
        best = None
        for card, parts in cards.items():
            num, a, b = keys[card]
            named = a and b and ((has(a[-1]) and any(map(has, b))) or (has(b[-1]) and any(map(has, a))))
            if not (named or (num and has(num))):
                continue
            off = min(abs(g["t"] - ev[0]) for g in parts) if ev[0] else None
            if (off is None and not (num and has(num))) or (off is not None and off > (window or FIGHT_WINDOW)):
                continue
            if best is None or (off or 0) < best[0]:
                best = (off or 0, parts)
        if best:
            ses = "Early Prelims" if has("early prelims") else "Prelims" if has("prelims") or has("prelim") else "Main Card"
            parts = best[1]
            part = next((g for g in parts if g["r"]["ses"] == ses), None) or min(parts, key=lambda g: abs(g["t"] - (ev[0] or g["t"])))
            out.setdefault(part["id"], []).append(r["id"])
    return out


# Streaming services, not channels: a channel that happens to share the name (a French
# "Disney+") isn't the game.
# (Anything with a "+" in it, like ESPN+ or Paramount+, is one too.)
STREAMING = {"hulu", "peacock", "hbomax", "max", "primevideo", "primevideolocal", "appletv", "netflix",
             "youtube", "youtubetv", "dazn", "fubo", "victory", "f1tv"}


def network_streams(games, live_rows, streams):
    """Games with no event stream: the channel of a network showing it, when the provider
    has one named exactly that ("NBC (Event Only)" for NBC, "ESPN 2" for ESPN2)."""
    key = lambda t: re.sub(r"\bevent only\b|[^a-z0-9]", "", fold(t))  # noqa: E731
    channels = {}
    for r in sorted(live_rows, key=lambda r: bool(r.get("x"))):  # your language first
        if not r.get("ev"):
            channels.setdefault(key(r["t"]), []).append(r["id"])
    out = {}
    for g in games:
        if streams.get(g["id"]) or not g.get("tv"):
            continue
        ids = [i for n in g["tv"].split(", ") if key(n) not in STREAMING and "+" not in n
               for i in channels.get(key(n), [])[:1]]
        if ids:
            out[g["id"]] = ids
    return out


# A guide's times are the broadcast's own, so a listing this near the start is the game (not
# Tuesday's replay).
GUIDE_WINDOW = 90 * 60
GUIDE_MAX = 3
# Event streams that aren't the broadcast: one driver's car, a data feed.
# Cheap words a racing listing has before SERIES (on folded text) gets a look.
RACING_WORDS = re.compile(r"nascar|series|formula|\bf\d|indy|moto|imsa|weathertech|rolex|le mans|hours|endurance|prix"
                          r"|wec|superbike|sbk|supercars|bathurst|cross|\bs?mx\b|sx\b|racing", re.I)
ALT_FEED = re.compile(r"on-?board|in-?car|\bcam(?:era)?s?\b|driver ?tracker|\btiming\b|\bdata\b|multi ?view", re.I)


def in_market(title, market):
    """How surely a channel is in a home market ("IA", "Des Moines", or both: "IA, Des Moines"):
    2 its city, 1 its state ("IA | Des Moines | NBC WHO"), 0 neither."""
    best = 0
    for m in (market or "").split(","):
        m = m.strip()
        if re.fullmatch(r"[A-Za-z]{2}", m):
            best = max(best, int(title.upper().startswith(m.upper() + " |")))
        elif fold(m) and f" {fold(m)} " in f" {fold(title)} ":
            best = 2
    return best


def guide_streams(games, live_rows, guide, market=None):
    """{game id: [live row ids], best first}: channels whose guide lists the game near its start
    ("NFL Football : Chiefs at Seahawks", "NASCAR Cup Series : YellaWood 500"). The home
    market's first, then the game's networks: a local NBC, not a news feed that shares its guide.
    guide: {epg id: [(start, stop, title, sub)]}."""
    near = lambda times, t: (lambda i: i < len(times) and times[i] <= t + GUIDE_WINDOW)(  # noqa: E731
        bisect.bisect_left(times, t - GUIDE_WINDOW))
    races, teams = sorted(g["t"] for g in games if "r" in g), sorted(g["t"] for g in games if "r" not in g)
    # The same show on two hundred locals is one listing to match: {(title, start, category): row ids}.
    listings, rows = {}, {}
    for r in live_rows:
        if r.get("ev") or not r.get("epg"):
            continue
        rows[r["id"]] = r
        for start, _, title, sub in guide.get(r["epg"]) or ():
            if near(races, start) or near(teams, start):
                listings.setdefault((f"{title}: {sub}" if sub else title, start, r.get("c") or ""), []).append(r["id"])
    keyed = [{"id": n, "t": t, "c": c, "ev": [start, ""]} for n, (t, start, c) in enumerate(listings)]
    ids_of = list(listings.values())
    found = {**match([g for g in games if "r" not in g], [k for k in keyed if near(teams, k["ev"][0])], GUIDE_WINDOW),
             **match_racing(games, [k for k in keyed if near(races, k["ev"][0]) and RACING_WORDS.search(k["t"])], GUIDE_WINDOW),
             **match_fights(games, [k for k in keyed if near(races, k["ev"][0])], GUIDE_WINDOW)}
    found = {gid: [i for n in ns for i in ids_of[n]] for gid, ns in found.items()}
    tv = {g["id"]: [fold(n) for n in (g.get("tv") or "").split(", ") if fold(n)] for g in games}
    out = {}
    for gid, ids in found.items():
        on = lambda text: any(re.search(rf"\b{re.escape(n)}\b", fold(text or "")) for n in tv[gid])  # noqa: E731
        rank = lambda i: (bool(rows[i].get("x")), -in_market(rows[i]["t"], market), not on(rows[i].get("c")), not on(rows[i]["t"]),  # noqa: E731
                          bool(re.search(r"\bnews\b", fold(rows[i]["t"]))), -(rows[i].get("q") or 0), rows[i]["t"], i)  # the id last: the same order every time
        out[gid] = sorted(set(ids), key=rank)
    return out


def with_guide(streams, on_guide, live_rows):
    """(streams, locals): each game's event streams with its first GUIDE_MAX guide channels (the
    broadcast before one car's camera), and the other local stations showing it, for the app
    to find your own among ({game id: [ids]})."""
    alt = {r["id"] for r in live_rows if r.get("ev") and ALT_FEED.search(r["t"])}
    local = {r["id"] for r in live_rows if not r.get("ev") and re.search(r"\blocal\b", fold(r.get("c") or ""))}
    out, more = dict(streams), {}
    for gid, ids in on_guide.items():
        ev = streams.get(gid) or []
        ids = [i for i in ids if i not in ev]
        out[gid] = [i for i in ev if i not in alt] + ids[:GUIDE_MAX] + [i for i in ev if i in alt]
        if any(i in local for i in ids[GUIDE_MAX:]):
            more[gid] = [i for i in ids[GUIDE_MAX:] if i in local]
    return out, more


# ---------------------------------------------------------------- matching to streams

def _clean_side(text):
    """'#7 Providence (Exhibition)' -> 'providence'. A state in brackets is part of the name:
    'Miami (OH)' -> 'miami oh' (ESPN's "Miami OH"; plain "Miami" is the other one)."""
    text = re.sub(r"\(([A-Za-z]{2})\)", r" \1 ", text)
    text = re.sub(r"\(.*?\)|\[.*?\]|#\d+|\bno\.\s*\d+\b", " ", text)
    return " " + fold(text) + " "


def _side_score(side, team):
    """How well one side of a stream title names a team: words in the longest name that
    appears in it (0 = not this team)."""
    best = 0
    for n in team["_names"]:
        if f" {n} " in side:
            best = max(best, len(n.split()))
    if not best and team["_abbr"] and side.strip() == team["_abbr"]:
        best = 1
    return best


def _hint_bonus(text, league):
    """Small nudges from words in the stream's name and category ('Women', 'Football')."""
    women = bool(re.search(r"\bwomen|\bwomens\b|\(w\)|\bwbb\b|\bncaaw|\bwnba", text))
    bonus = 1 if (league in WOMEN) == women else -1
    sport, volley = SPORT.get(league), bool(re.search(r"volleyball|\bwvb\b", text))
    if sport and (sport in text or sport == "volleyball" and volley):
        bonus += 1
    # The same two schools often play volleyball and basketball the same night: a stream that
    # says volleyball isn't the basketball game.
    if volley and sport != "volleyball":
        bonus -= 2
    return bonus


def match(games, live_rows, window=None):
    """{game id: [live row ids]}: event streams whose title names both teams of a game
    (either order) and whose start is within WINDOW of the game's (window: instead of it and WIDE)."""
    games = sorted(games, key=lambda g: g["t"])
    times = [g["t"] for g in games]
    out = {}
    for r in live_rows:
        ev = r.get("ev")
        if not ev or not ev[0]:
            continue
        sides = _MATCHUP.split(r["t"])
        if len(sides) != 2:
            continue
        # "World Series - Game 1: Rays at Brewers": only what follows the last ':' is a team.
        a, b = _clean_side(sides[0].rsplit(":", 1)[-1]), _clean_side(sides[1])
        context = fold(f"{r['t']} {r.get('c') or ''} {ev[1]}") + " " + r["t"].lower()
        best, best_score = None, 0
        span = window or max(WIDE.values(), default=WINDOW)
        lo, hi = bisect.bisect_left(times, ev[0] - span), bisect.bisect_right(times, ev[0] + span)
        for g in games[lo:hi]:
            near = window or WIDE.get(g["lg"], WINDOW)
            if abs(g["t"] - ev[0]) > near:
                continue
            for x, y in ((g["a"], g["h"]), (g["h"], g["a"])):
                sa, sb = _side_score(a, x), _side_score(b, y)
                if sa and sb:
                    score = sa + sb + _hint_bonus(context, g["lg"]) - abs(g["t"] - ev[0]) / near
                    if score > best_score:
                        best, best_score = g, score
        if best:
            out.setdefault(best["id"], []).append(r["id"])
    return out


def ready(team):
    """A team from the feed, with what matching needs: its names folded (_names, _abbr)."""
    names = {fold(n) for n in team.get("names") or []} | {fold(team.get("name"))}
    return {**team, "_names": sorted(n for n in names if n), "_abbr": fold(team.get("abbr"))}


def public(game, streams, local=None):
    """A game as the app gets it: no matching internals, plus its stream ids (and lc: other
    local stations showing it)."""
    strip = lambda t: {k: v for k, v in t.items() if not k.startswith("_") and k != "names"}  # noqa: E731
    more = {"lc": local} if local else {}
    sides = {k: strip(game[k]) for k in ("a", "h") if k in game}  # teams, or a fight's headline bout
    return {**strip(game), **sides, "s": streams, **more}
