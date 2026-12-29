"""Team logos from ESPN's public team lists, matched to the teams in aliases.json.

The matching is pure (testable); fetching and caching happen in server.py.
"""

import urllib.parse

from normalize import fold

# aliases.json league id -> ESPN site API path.
ESPN_LEAGUES = {
    "nfl": "football/nfl", "nba": "basketball/nba", "nhl": "hockey/nhl",
    "mlb": "baseball/mlb", "mls": "soccer/usa.1",
}
TEAMS_URL = "https://site.api.espn.com/apis/site/v2/sports/{}/teams?limit=200"
# ESPN's resizer: a 500px logo shrinks to a few KB.
RESIZED = "https://a.espncdn.com/combiner/i?img={}&w={size}&h={size}"


def _logo_path(team):
    """Path of the logo drawn for dark backgrounds, else the default one."""
    logos = team.get("logos") or []
    def pick(want):
        for lg in logos:
            rel = set(lg.get("rel") or [])
            if want <= rel and "scoreboard" not in rel and lg.get("href"):
                return urllib.parse.urlsplit(lg["href"]).path
    return pick({"full", "dark"}) or pick({"full", "default"}) or pick({"full"})


def match(league, espn_payload, size=64):
    """{our abbr: logo URL or None} for one league, from ESPN's /teams response."""
    from normalize import Tagger  # aliases.json is the source of our teams
    ours = Tagger().leagues[league]["teams"]
    theirs = [t["team"] for s in espn_payload.get("sports", []) for lg in s.get("leagues", [])
              for t in lg.get("teams", [])]
    out = {}
    for abbr, city, nick, *extra in ours:
        names = {fold(nick), fold(f"{city} {nick}"), *(fold(e) for e in extra)}
        found = None
        for t in theirs:
            theirs_names = {fold(t.get(k)) for k in ("displayName", "name", "shortDisplayName", "nickname")}
            same_city = fold(t.get("location")) == fold(city) or fold(city) in fold(t.get("displayName"))
            if names & theirs_names and (same_city or fold(nick) in theirs_names):
                found = t
                if same_city:
                    break
        if not found:
            found = next((t for t in theirs if fold(t.get("abbreviation")) == fold(abbr)), None)
        path = found and _logo_path(found)
        out[abbr.lower()] = RESIZED.format(path, size=size) if path else None
    return out
