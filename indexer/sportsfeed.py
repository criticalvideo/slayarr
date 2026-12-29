"""Reading the sports feed: every league's teams, schedule and live scores, joined
back into whole games for matching, plus odds and Kalshi passed through. The server never
asks ESPN, Kalshi or the rest itself; when the feed doesn't answer, the last copy stays (kept
on disk too). Stdlib only."""

import base64
import gzip
import json
import time
import urllib.error
import urllib.request

import sports

PARTS = ("teams", "schedule", "live")


def get(url, token=""):
    """token: a Premium pass, for live scores, odds and Kalshi (the feed's gate refuses them without
    one, once it's switched on)."""
    headers = {"Accept-Encoding": "gzip", "User-Agent": "slayarr", **({"Authorization": f"Bearer {token}"} if token else {})}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
    return json.loads(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)


def join(teams, schedule, live, kind=None):
    """The three parts of a league -> its games, whole: teams from the teams file, scores and
    lines from the live one. kind: the league's ("fight" cards are matched by sports.match_fights)."""
    games = []
    for s in schedule:
        now = live.get(s["id"]) or {}
        # The feed leaves out empty fields; the app has always had these.
        g = {"d": "", "tv": "", **({"top": []} if "r" in s else {}), **s,
             **{k: v for k, v in now.items() if k not in ("a", "h")}, "lg": s["id"].split(":")[0], "_k": kind}
        for side in ("a", "h"):
            if side in s:
                g[side] = sports.ready({**teams.get(s[side]["id"], {}), **s[side], **(now.get(side) or {})})
        games.append(g)
    return games


def premium_ok(token, now=None):
    """Whether a pass has sports and hasn't run out, by what it says. Not a check (the feed's gate
    checks it): this server only decides whether to ask for live scores, odds and Kalshi at all."""
    try:
        body = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
        return "sports" in body["can"] and body["exp"] > (now or time.time())
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False


class FeedBoard:
    """The leagues the feed carries (only those in wanted, when given), kept in step with it."""

    def __init__(self, url, wanted=(), load=lambda name: None, save=lambda name, data: None, log=print, get=get, token=""):
        self.url, self.wanted, self.save, self.log, self.get = url.rstrip("/"), list(wanted), save, log, get
        self.token = token  # the server's Premium pass (SPORTS_PASS), sent only for the premium parts
        saved = load("feed") or {}
        self.index, self.parts = saved.get("index") or {"leagues": {}}, saved.get("parts") or {}
        self.by_league = {lg: join(*(self.parts.get(lg, {}).get(p, [{}, None])[1] or {} for p in PARTS), kind=self.kind(lg))
                          for lg in self.parts}

    def leagues(self):
        """The league ids, in the feed's order."""
        return [lg for lg in self.index["leagues"] if not self.wanted or lg in self.wanted]

    def kind(self, lg):
        return (self.index["leagues"].get(lg) or {}).get("kind")

    def label(self, lg):
        return (self.index["leagues"].get(lg) or {}).get("label") or lg.upper()

    def games(self, league):
        return self.by_league.get(league) or []

    def odds(self, gid):
        """None when the league has no odds."""
        try:
            return self.premium(f"{self.url}/odds/{gid}.json")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def kalshi(self, gid):
        return self.premium(f"{self.url}/kalshi/{gid}.json")

    def sheet(self, gid):
        """A game's sheet (who starts, who's hurt, where it's on, the odds on a race's drivers), or
        None: the feed has no such game, or is one from before it had sheets."""
        try:
            return self.premium(f"{self.url}/sheet/{gid}.json")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def sheets(self):
        """Whether the feed has sheets (its index says)."""
        return bool(self.index.get("sheets"))

    def free(self, index=None, now=None):
        """Premium with no pass: the feed's index says until when ("free": epoch seconds), while
        we're testing. Live scores, odds and Kalshi are everyone's until then."""
        return ((self.index if index is None else index).get("free") or 0) > (now or time.time())

    def has_premium(self, index=None):
        """Whether to ask for live scores, odds and Kalshi at all: a pass that says so, or free."""
        return premium_ok(self.token) or self.free(index)

    def premium(self, url):
        if not self.has_premium():
            raise urllib.error.HTTPError(url, 402, "Premium", {}, None)  # as the feed's gate answers
        return self.get(url, self.token)

    def step(self, now=None):
        """Fetch whatever changed. -> the leagues whose games changed."""
        try:
            index = self.get(f"{self.url}/index.json")
        except Exception as e:
            self.log(f"sports feed: {type(e).__name__}: {e}")
            return set()
        changed = set()
        for lg in [lg for lg in self.parts if lg not in index.get("leagues", {})]:
            del self.parts[lg]  # the feed stopped carrying it
            self.by_league.pop(lg, None)
            changed.add(lg)
        for lg, entry in (index.get("leagues") or {}).items():
            if self.wanted and lg not in self.wanted:
                continue
            have = self.parts.setdefault(lg, {})
            try:
                for part in PARTS:
                    if part == "live" and not self.has_premium(index):
                        # No Premium: the games without scores, and nothing fetched for them.
                        if (have.get(part) or [None])[0] != "none":
                            have[part] = ["none", {}]
                            changed.add(lg)
                        continue
                    if (have.get(part) or [None])[0] != entry[part]:
                        try:
                            body = self.get(f"{self.url}/{entry[part]}", *([self.token] if part == "live" else []))
                        except urllib.error.HTTPError as e:
                            if e.code != 402:
                                raise
                            body = {"games": {}}  # no Premium: the games without scores, not stale ones
                        have[part] = [entry[part], body["teams" if part == "teams" else "games"]]
                        changed.add(lg)
            except Exception as e:
                self.log(f"sports feed {lg}: {type(e).__name__}: {e}")
                continue
            if lg in changed:
                self.by_league[lg] = join(*(have.get(p, [None, None])[1] or {} for p in PARTS), kind=entry.get("kind"))
        self.index = index
        if changed:
            self.save("feed", {"index": index, "parts": self.parts})
        return changed
