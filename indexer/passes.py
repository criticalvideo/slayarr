"""This server's Premium: its pass, and the offer its owner is shown. Stdlib only.

The server makes a random id once. When the owner turns Premium on, our service (beside the sports
feed: SPORTS_FEED/pass/server) trades the id for a pass that lasts a week, and the server asks for
the next one halfway through, so an evening without the service changes nothing. The offer (free for
now, or a price and where to buy) comes from there too: it can change without this server being
updated. A pass set by hand (SPORTS_PASS) wins, and then nothing here asks for one.

File in DATA_DIR:
  premium.json  {"id": "<32 hex>", "on": true, "pass": "...", "offer": {...}}
"""

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

import sportsfeed
from access import atomic_write, load

EVERY = 6 * 3600     # how often the offer is asked for
RETRY = 600          # and again after no answer
RENEW = 3.5 * 86400  # a pass with less than this left is renewed
WORDS = {"title": 80, "text": 400, "button": 60, "price": 40}  # the offer's words, and the most of each kept


def ask(url, body=None):
    """(status, JSON) from our service. body: POST it."""
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"User-Agent": "slayarr", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read(1 << 16))
    except urllib.error.HTTPError as e:
        if e.code != 402:
            raise
        return 402, json.loads(e.read(1 << 16))


def offer_of(o):
    """The offer as the page may show it: short words, and an https link or none."""
    if not isinstance(o, dict):
        return {}
    out = {k: o[k][:most] for k, most in WORDS.items() if isinstance(o.get(k), str) and o[k].strip()}
    if o.get("free") is True:
        out["free"] = True
    buy = o.get("buy")
    try:
        if isinstance(buy, str) and len(buy) < 500 and urlsplit(buy).scheme == "https" and urlsplit(buy).hostname:
            out["buy"] = buy
    except ValueError:
        pass
    return out


class Premium:
    def __init__(self, data_dir, service, by_hand="", ask=ask, log=print):
        self.path, self.url, self.given, self.ask, self.log = os.path.join(data_dir, "premium.json"), service + "/pass/server", by_hand, ask, log
        self.lock = threading.Lock()  # one question at a time
        got = load(self.path, {})
        self.kept = got if isinstance(got, dict) else {}
        self.next = 0.0  # when to ask again
        self.silent = False  # it didn't answer last time (said once)

    @property
    def by_hand(self):
        """SPORTS_PASS, until it runs out."""
        return self.given if sportsfeed.premium_ok(self.given) else ""

    def token(self):
        return self.by_hand or self.kept.get("pass") or ""

    def _ask(self, turn_on):
        """Ask for a pass (turn_on, or it's on already and running out) or only the offer."""
        with self.lock:
            kept, now = dict(self.kept), time.time()
            renew = kept.get("on") and not sportsfeed.premium_ok(kept.get("pass"), now + RENEW)
            self.next = now + RETRY
            if turn_on or renew:
                if not kept.get("id"):
                    kept["id"] = secrets.token_hex(16)
                    self._keep(kept)  # before it's used: a pass (or a payment) belongs to it
                code, got = self.ask(self.url, {"id": kept["id"]})
            else:
                code, got = self.ask(self.url)
            got = got if isinstance(got, dict) else {}
            if code == 200 and sportsfeed.premium_ok(got.get("pass")):
                kept.update(on=True, **{"pass": got["pass"]})
            if "offer" in got:
                kept["offer"] = offer_of(got["offer"])
            self._keep(kept)
            self.next, self.silent = now + EVERY, False
            return code == 200 and sportsfeed.premium_ok(kept.get("pass"))

    def _keep(self, kept):
        if kept != self.kept:
            self.kept = dict(kept)
            atomic_write(self.path, kept)

    def turn_on(self):
        """The owner's button. Whether Premium is on now."""
        return True if self.by_hand else self._ask(True)

    def step(self):
        """Every so often: the next pass, and the offer as it is now."""
        if self.by_hand or time.time() < self.next:
            return
        try:
            self._ask(False)
        except Exception as e:  # noqa: BLE001 - the pass there is lasts days yet
            self.next = time.time() + RETRY
            if not self.silent:
                self.log(f"premium: no answer from the service ({type(e).__name__}: {e}); asking again every {RETRY // 60} minutes")
            self.silent = True

    def shown(self):
        """What the owner's page is told: the offer, and whether Premium was on and ran out."""
        if self.by_hand:
            return {}
        out = dict(self.kept.get("offer") or {})
        if out.get("buy") and self.kept.get("id"):  # so what's bought there is this server's
            out["buy"] += ("&" if "?" in out["buy"] else "?") + urlencode({"server": self.kept["id"]})
        if self.kept.get("on") and not sportsfeed.premium_ok(self.kept.get("pass")):
            out["ended"] = True
        return out
