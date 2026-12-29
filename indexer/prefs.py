"""Settings that follow a key from device to device (the leagues on the sports tab, favorite teams).

File in DATA_DIR:
  prefs.json  {"<key id>": {"leagues": ["nfl", "nba"], "teams": ["nhl:DAL"]}}

Stdlib only.
"""

import re
import threading

from access import atomic_write, load

ID_RE = re.compile(r"^[a-z0-9]{1,16}$")
TEAM_RE = re.compile(r"^[a-z0-9]{1,16}:[A-Z0-9._-]{1,12}$")
MAX_LEAGUES = 64
MAX_TEAMS = 64


class Prefs:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.prefs = load(path, {})

    def get(self, uid):
        return dict(self.prefs.get(uid, {}))

    def set_leagues(self, uid, leagues, known):
        """Save uid's leagues (only ids in known, in known's order; [] is "none")."""
        want = {lg for lg in leagues if ID_RE.match(lg)}
        picked = [lg for lg in known if lg in want][:MAX_LEAGUES]
        with self.lock:
            self.prefs.setdefault(uid, {})["leagues"] = picked
            atomic_write(self.path, self.prefs)
        return picked

    def set_teams(self, uid, teams):
        """Save uid's favorite teams as "lg:ABBR" (lowercase league, uppercase abbr, no
        duplicates, 64 at most); [] clears them."""
        picked = []
        for raw in teams or ():
            if not isinstance(raw, str):
                continue
            lg, sep, abbr = raw.strip().partition(":")
            if not sep:
                continue
            item = f"{lg.strip().lower()}:{abbr.strip().upper()}"
            if not TEAM_RE.match(item) or item in picked:
                continue
            picked.append(item)
            if len(picked) >= MAX_TEAMS:
                break
        with self.lock:
            self.prefs.setdefault(uid, {})["teams"] = picked
            atomic_write(self.path, self.prefs)
        return picked
