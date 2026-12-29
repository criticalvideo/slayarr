"""TVs in another house. A helper there (a small board on that house's Wi-Fi: an ESP32 running
esp32-cast-sender) finds the house's Chromecasts, AirPlay TVs and Rokus and plays on them for us. It's behind that
house's router, so we can't call it: it calls here.

POST /helper?id=ID (a key, as every call here), the body what it knows:
    {name, wait, tvs: [{uid, name, kind, model, features}], states: {uid: status}, did: N, answer: status}
    (kind: chromecast, airplay or roku; features: an AirPlay TV's, as it advertises them. A Roku is
    only one that's ready, as roku.device() judges it: Permissive, with Media Assistant)
answered with what to do next, the call held open up to `wait` seconds until there is something:
    {} or {n, op: load|play|pause|seek|volume|mute|stop|scan, tv: uid, ...}
    (load, a URL to play: url, type, live, t, title, fmp4; play is "go on"; seek, volume, mute: v.
    A Roku is told load (url, t, title: the start is in the URL already, roku.Session.play), play,
    pause and stop; its seek is another load)
The helper does it and says so in its next call (did: n, answer: the TV's status after it).
An order counts as handed over when the next call says it's done (did: n). A call that doesn't (the
answer carrying the order was lost on its way: a stalled connection) gets it again. If no answer comes
in time, the page is told the helper didn't answer, and the order is dropped rather than done late.
A board that gives up on a call and calls again may still have the old one held here: it gives way.

A helper is a "railgun" to the people using it. Its owner sees them all (railguns(): the name, the
program's version `v` it sends with each call, when it last called, its TVs) and can tell one, with
no TV named: update (look for a newer program now), setup (open its own Wi-Fi network and set-up
page for a while), name (v: what the house is called, which the board keeps) and restart. Each
needs a program from the version in ORDERS on: an older one would take it for an order about a TV.
A board says `setup` in its calls while its own set-up network is up (from version 6).

The server keeps the list, the next episode and the converter (server.py's Cast); the helper only
does what chromecast.Session, airplay.Session and roku.Session do, one house away, and the sessions here have
their faces. The TV
fetches the video from the site's own address, as a friend's browser would.
"""

import hashlib
import json
import os
import re
import threading
import time
import urllib.request

import airplay
import chromecast

GONE_AFTER = 90     # a helper not heard from for this long: its TVs leave the list
ANSWER_WITHIN = 60  # a play waits on the TV starting its player; the rest are quick
HOLD = 30           # the longest a call is held open (proxies in front give up near 100 s)
ORDERS = {"update": 4, "setup": 4, "name": 4, "restart": 6}  # the first version of the board's program that takes each
FORGET_AFTER = 7 * 86400  # one not heard from for a week leaves the owner's list too
ID = re.compile(r"[A-Za-z0-9_-]{4,40}")

# Where the boards' program is published (what a board itself reads, every 6 hours): its version is
# shown beside each board's own, so the owner sees one that hasn't updated yet. "" to not look.
UPDATES = os.environ.get("RAILGUN_UPDATES", "https://slayarr.com/helper/firmware.json")
_newest = [0.0, 0]  # read at, the version

HELPERS = {}  # id -> Helper
LOCK = threading.Lock()


class Helper:
    def __init__(self, hid):
        self.id, self.name, self.heard = hid, "", 0.0
        self.v, self.user = 0, ""  # its program's version, and whose key it calls with
        self.setup = None          # its own set-up network: True up, False asked for and not up, None not open
        self.tvs = {}      # uid -> {uid, name, kind, model}
        self.states = {}   # uid -> the TV's status as last told, and when ("at")
        self.todo = []     # orders not handed over yet
        self.out = None    # the order in the last answer, until the next call says it's done
        self.calls = 0     # the newest call: one held here from before gives way to it
        self.answers = {}  # n -> the status after it, for the orders someone waits on
        self.waiting = set()
        self.n = 0
        self.cond = threading.Condition()

    def gone(self):
        return time.time() - self.heard > GONE_AFTER

    def told(self, body, user=""):
        """What the helper knows now; an answer wakes whoever asked."""
        with self.cond:
            self.heard = time.time()
            self.name = str(body.get("name") or "")[:40]
            self.v = body["v"] if isinstance(body.get("v"), int) and not isinstance(body["v"], bool) else 0
            self.user = str(user or "")[:60]
            self.setup = body["setup"] if isinstance(body.get("setup"), bool) else None
            if isinstance(body.get("tvs"), list):
                self.tvs = {str(t["uid"]): t for t in body["tvs"][:50] if isinstance(t, dict) and t.get("uid") and t.get("name")}
            if isinstance(body.get("states"), dict):
                self.states = {str(u): dict(s, at=self.heard) for u, s in body["states"].items() if isinstance(s, dict)}
            if body.get("did") in self.waiting:
                self.answers[body["did"]] = body.get("answer") if isinstance(body.get("answer"), dict) else {}
            if self.out and body.get("did") != self.out["n"]:
                self.todo.insert(0, self.out)  # it never got there: again
            self.out = None
            self.calls += 1
            self.cond.notify_all()
            return self.calls

    def next(self, wait, call=None):
        """The next order, or {} when the wait runs out or a newer call has come."""
        until = time.time() + max(0.0, min(float(wait or 0), HOLD))
        with self.cond:
            while not self.todo and (call is None or call == self.calls):
                left = until - time.time()
                if left <= 0:
                    break
                self.cond.wait(left)
            self.heard = time.time()  # it was on the line all the while
            if not self.todo or call is not None and call != self.calls:
                return {}
            self.out = self.todo.pop(0)
            return self.out

    def ask(self, order, timeout=ANSWER_WITHIN):
        """Hand an order over and wait for the helper to say it's done: the TV's status then."""
        with self.cond:
            if self.gone():
                raise chromecast.CastError(f"{self.name or 'the helper'} isn't answering")
            self.n += 1
            order = dict(order, n=self.n)
            self.todo.append(order)
            self.waiting.add(order["n"])
            self.cond.notify_all()
            asked = time.time()
            until = asked + timeout
            try:
                while order["n"] not in self.answers:
                    left = until - time.time()
                    if left <= 0:
                        if order in self.todo:
                            self.todo.remove(order)
                        if self.out is order:
                            self.out = None  # not done late either: the page has been told it wasn't
                        self._timing(f"railgun {self.id}: order #{order['n']} never answered ({timeout:.0f}s)")
                        raise chromecast.CastError(f"{self.name or 'the helper'} didn't answer")
                    self.cond.wait(left)
            finally:
                self.waiting.discard(order["n"])
            answer = self.answers.pop(order["n"])
            self._timing(f"railgun {self.id}: order #{order['n']} done after {time.time() - asked:.2f}s")
            if order.get("tv"):
                self.states[order["tv"]] = dict(answer, at=time.time())
            return answer

    def _timing(self, line):
        """A debug line, when the server's debug logging is on (it is, chromecast.py's dlog is): how
        long a board took to call for an order and to say it's done. Never the order's own words."""
        log = getattr(chromecast, "dlog", None)
        if log:
            log(line)


def told(hid, body, user=""):
    """A helper's call: note what it says, and answer with its next order. user: whose key it used."""
    with LOCK:
        for old in [i for i, x in HELPERS.items() if time.time() - x.heard > FORGET_AFTER]:
            del HELPERS[old]
        h = HELPERS.get(hid)
        if not h:
            if len(HELPERS) >= 50:
                raise ValueError("too many helpers")
            h = HELPERS[hid] = Helper(hid)
    call = h.told(body, user)
    return h.next(body.get("wait"), call)


def newest():
    """The newest version of the boards' program that's out, or 0 when that can't be had. Asked at
    most once an hour (10 minutes after a miss), and never for long: the list doesn't wait on it."""
    if UPDATES and time.time() - _newest[0] > (3600 if _newest[1] else 600):
        _newest[0] = time.time()
        try:
            req = urllib.request.Request(UPDATES, headers={"User-Agent": "slayarr"})
            with urllib.request.urlopen(req, timeout=3) as r:
                v = json.load(r).get("version")
            _newest[1] = v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
        except Exception:  # noqa: BLE001 - only a hint beside the version
            _newest[1] = 0
    return _newest[1]


def railguns():
    """Every helper heard from, for the owner's list: [{id, name, v, online, heard (seconds ago),
    user (whose key it calls with), tvs: [{name, kind}], ops (the orders its program takes),
    newest (a newer version of its program is out: that one), setup (its own set-up network is
    up: true; false: asked for, and it didn't come up)}]."""
    now, out = time.time(), newest() if HELPERS else 0
    return [{"id": h.id, "name": h.name, "v": h.v, "online": not h.gone(), "heard": int(now - h.heard), "user": h.user,
             "ops": [op for op, v in ORDERS.items() if h.v >= v], **({"newest": out} if h.v and out > h.v else {}),
             **({"setup": h.setup} if h.setup is not None and not h.gone() else {}),
             "tvs": [{"name": str(t["name"])[:60], "kind": str(t.get("kind") or "")} for t in h.tvs.values()]}
            for h in sorted(HELPERS.values(), key=lambda h: (h.name.lower(), h.id))]


def tell(hid, op, value=""):
    """An order for the board itself, not a TV: update, setup, name (value: the name), restart; or forget,
    which only drops it from the list (cutting it off is revoking its key). Nobody waits for it:
    the board's next call shows what came of it. ValueError says why not."""
    with LOCK:
        h = HELPERS.get(hid)
        if op == "forget" and h:
            del HELPERS[hid]
            return
    if not h:
        raise ValueError("no such railgun")
    if op not in ORDERS:
        raise ValueError("unknown order")
    name = " ".join(str(value or "").split())[:40]
    if op == "name" and not name:
        raise ValueError("a name is needed")
    if h.gone():
        raise ValueError(f"{h.name or 'it'} isn't calling in right now")
    if h.v < ORDERS[op]:
        raise ValueError(f"its program (version {h.v}) is too old for that: it updates itself within 6 hours of a newer one coming out")
    with h.cond:
        h.n += 1
        h.todo.append({"op": op, "n": h.n, **({"v": name} if op == "name" else {})})
        h.cond.notify_all()


def look():
    """Have every helper look for TVs again (some seconds: nobody waits, the list has them next time)."""
    for h in list(HELPERS.values()):
        with h.cond:
            if not h.gone() and not any(o["op"] == "scan" for o in h.todo):
                h.n += 1
                h.todo.append({"op": "scan", "n": h.n})
                h.cond.notify_all()


def devices():
    """The TVs of the helpers we're hearing from, as server.py lists its own."""
    out = []
    for h in list(HELPERS.values()):
        if h.gone():
            continue
        for uid, t in h.tvs.items():
            kind, features = t.get("kind"), airplay.features_of(t.get("features") or 0)
            if kind not in ("chromecast", "airplay", "roku") or kind == "airplay" and not features & (airplay.FEATURE_VIDEO | airplay.FEATURE_HLS):
                continue  # speakers (HomePods and such): no video
            out.append({"id": "h" + hashlib.sha1(f"{h.id}/{kind}/{uid}".encode()).hexdigest()[:10], "kind": kind,
                        "name": f"{str(t['name'])[:60]} ({h.name})" if h.name else str(t["name"])[:60],
                        "model": str(t.get("model") or "")[:60], "host": "", "port": 0, "helper": h.id, "uid": uid,
                        # A helper plays through the play queue only, so the server treats its AirPlay
                        # TVs as ones without /play (bit 0 off), whatever they say.
                        **({"features": features & ~airplay.FEATURE_VIDEO} if kind == "airplay" else {})})
    return out


def session(dev):
    return (AirSession if dev["kind"] in ("airplay", "roku") else Session)(dev["helper"], dev["uid"], dev["name"])


class Session:
    """A Chromecast at a helper's, with chromecast.Session's face."""

    def __init__(self, hid, uid, name=""):
        self.hid, self.uid, self.name = hid, uid, name

    def _helper(self):
        h = HELPERS.get(self.hid)
        if not h:
            raise chromecast.CastError("that TV's helper isn't around")
        return h

    def play(self, url, ctype="video/mp4", live=False, start=0.0, title="", fmp4=False):
        return self._load(url=url, type=ctype, live=bool(live), t=float(start), title=title, fmp4=bool(fmp4))

    def _load(self, **what):
        try:
            self._helper().ask({"op": "load", "tv": self.uid, **what})
        except chromecast.CastError as e:
            return {"state": "error", "error": f"couldn't cast to {self.name}: {e}"}
        return self.status()

    def control(self, op, value=None):
        self._helper().ask({"op": op, "tv": self.uid, "v": value}, 15)
        return self.status()

    def stop(self):
        self.control("stop")

    def close(self):
        pass

    def status(self):
        h = HELPERS.get(self.hid)
        st = dict(h.states.get(self.uid) or {"state": "idle"}) if h else {"state": "idle"}
        at = st.pop("at", 0)
        if (not h or h.gone()) and st.get("state") not in ("idle", "ended", "error"):
            return {"state": "error", "error": f"lost touch with {h.name if h and h.name else 'the helper'}"}
        if st.get("state") == "playing" and at:  # it's told now and then
            st["time"] = (st.get("time") or 0) + time.time() - at
        return st


class AirSession(Session):
    """An AirPlay TV or a Roku at a helper's, with airplay.Session's (and roku.Session's) face."""

    def play(self, url, start=0.0, title=""):
        return self._load(url=url, t=float(start), title=title)
