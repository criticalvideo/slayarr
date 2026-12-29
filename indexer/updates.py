"""Is there a newer slayarr? Asked of GitHub's releases once a day, so the owner hears about it
(/config's "update", a line on the main page and Settings › Update slayarr). Stdlib only.

Only tells: updating is Docker's job (INSTALL.md). Nothing about this server or who uses it is
sent. UPDATE_CHECK=0 turns it off. A server built by hand has no release number and never asks.
"""

import json
import re
import time
import urllib.request

LATEST = "https://api.github.com/repos/criticalvideo/slayarr/releases/latest"
PAGE = "https://github.com/criticalvideo/slayarr/releases/tag/"
EVERY = 86400
RETRY = 3600  # after no answer


def numbers(v):
    """"v1.10.2" -> (1, 10, 2); None for anything else (a commit's name, a test build)."""
    m = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", v if isinstance(v, str) else "")
    return tuple(map(int, m.groups())) if m else None


def fetch():
    req = urllib.request.Request(LATEST, headers={"User-Agent": "slayarr", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read(1 << 20))


class Updates:
    def __init__(self, version_file, fetch=fetch):
        try:
            with open(version_file) as f:
                self.version = json.load(f)["commit"]  # the release's number, in a released image
        except (OSError, ValueError, KeyError, TypeError):
            self.version = ""
        self.fetch, self.latest = fetch, None

    def check(self):
        """Ask once. {"version", "notes", "url"} when there's a newer one, else None."""
        r = self.fetch()
        tag = r.get("tag_name") if isinstance(r, dict) else None
        new, mine = numbers(tag), numbers(self.version)
        self.latest = None
        if new and mine and new > mine:
            v = ".".join(map(str, new))
            self.latest = {"version": v, "notes": str(r.get("body") or "").strip()[:4000], "url": PAGE + "v" + v}
        return self.latest

    def loop(self, log):
        while numbers(self.version):
            try:
                was, new = self.latest, self.check()
                if new and new != was:
                    log(f"slayarr {new['version']} is out (this is {self.version}): {new['url']}")
                wait = EVERY
            except Exception as e:  # offline, or GitHub is: what it last said stands
                log(f"couldn't ask about a newer slayarr: {type(e).__name__}")
                wait = RETRY
            time.sleep(wait)
