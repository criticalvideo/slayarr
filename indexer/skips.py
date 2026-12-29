"""Skip intro / Skip credits: where an episode's intro, recap and end credits are.

Three sources, cheapest first:
  1. The databases (`lookup`), which cost the provider nothing:
     - SkipDB (skipdb.tv), open community timestamps by IMDb id, season and episode. Far better
       covered than TheIntroDB (2026-11-08: every DS9 episode tried, where TheIntroDB had none of
       their intros). The provider gives TMDB ids, so the IMDb id comes from Wikidata (free, no key).
     - TheIntroDB (api.theintrodb.org), by TMDB id, for what SkipDB lacks (and its length, to
       pick the right cut). Without a key only accepted timestamps come back; with TIDB_API_KEY
       your own submissions do too (pending ones as well), and the daily budget is bigger.
  2. A Plex server's own intro and credits markers, for Plex episodes.
  3. Listening, for provider episodes the database doesn't know (and only while allowed, a
     connection is spare and the day's budget lasts). Episodes of a season share their theme
     song and credits music: the sidecar fingerprints the audio of an episode's first and last
     minutes (Chromaprint, through ffmpeg), and the longest stretch where it sounds like a
     neighbouring episode is the intro (at the start) or the credits (at the end). The same
     idea as Jellyfin's Intro Skipper.

Results are kept per episode in DATA_DIR/skips.json ({id: {"intro": [a, b] or None, "recap":
..., "credits": [a, b or None (the end)] or None, "src", "at", "v"}}); fingerprints in
DATA_DIR/fp/<id>.json, so an episode is only listened to once.

Stdlib only.
"""

import collections
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

STEP = 4096 / 3 / 11025  # seconds per fingerprint point (Chromaprint's default algorithm)
MAX_BITS = 6            # points this close (differing bits of 32) sound the same
MAX_GAP = 3.5           # seconds of disagreement a matching stretch may contain
INTRO = (15, 150)       # an intro lasts this long (s)
CREDITS = (15, 480)
# The first 10 minutes (less for short episodes: a third): cold opens run long. DS9's theme starts
# anywhere from 2:50 to 5:10, and with 4 minutes two episodes often shared none of it.
INTRO_LEN = 600
CREDITS_LEN = 180       # and the last 3 (less for short episodes: a quarter)
VERSION = 3             # bump to look again at everything (2: the longer INTRO_LEN, 3: SkipDB)
RETRY = 3 * 86400       # ask the database again about an episode it didn't know after this
TIDB_URL = "https://api.theintrodb.org/v4/media"
SKIPDB_URL = "https://skipdb.tv/api/segments"
WIKIDATA_URL = "https://query.wikidata.org/sparql"
UA = "slayarr (skip intro lookups)"
TIDB_KEY = os.environ.get("TIDB_API_KEY", "").strip()


def windows(minutes):
    """How much of the start and end to listen to, for an episode this long (or None)."""
    d = (minutes or 0) * 60
    if not d:
        return INTRO_LEN, CREDITS_LEN
    return int(min(INTRO_LEN, d / 3)), int(min(CREDITS_LEN, d / 4))


# -- TheIntroDB and Plex

def _segment(xs, head):
    """The first real segment of a list of {start_ms, end_ms}, as [start, end] seconds. An
    intro or recap may leave out its start (the beginning), credits their end (None: the end of
    the episode); a zero-length one means "there isn't one"."""
    for x in xs or []:
        a, b = x.get("start_ms"), x.get("end_ms")
        if head:
            a = a or 0
            if b and b > a:
                return [round(a / 1000, 1), round(b / 1000, 1)]
        elif a and (b is None or b > a):
            return [round(a / 1000, 1), None if b is None else round(b / 1000, 1)]
    return None


def tidb_parse(d):
    out = {"intro": _segment(d.get("intro"), True), "recap": _segment(d.get("recap"), True),
           "credits": _segment(d.get("credits"), False)}
    return out if any(out.values()) else None


def tidb(tmdb, season, episode, minutes=None, timeout=8):
    """TheIntroDB's timestamps for an episode, or None when nobody has submitted any.
    minutes: its length, so a longer cut gets its own times (far off, the usual cut's)."""
    q = {"tmdb_id": tmdb, "season": season, "episode": episode}
    if minutes:
        q["duration_ms"] = int(minutes * 60000)
    headers = {"Accept": "application/json", "User-Agent": "slayarr"}
    if TIDB_KEY:
        headers["Authorization"] = "Bearer " + TIDB_KEY
    req = urllib.request.Request(f"{TIDB_URL}?{urllib.parse.urlencode(q)}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return tidb_parse(json.load(r))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError(f"TheIntroDB {e.code}") from None


def _get_json(url, q, timeout, headers=None):
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(q)}",
                                 headers={"Accept": "application/json", "User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


_imdb = {}  # TMDB TV id -> (IMDb id or None, when asked)


def imdb_id(tmdb, timeout=8):
    """A show's IMDb id from its TMDB TV id (Wikidata), remembered; None when Wikidata has none
    (asked again after a day)."""
    hit = _imdb.get(str(tmdb))
    if hit and (hit[0] or time.time() - hit[1] < 86400):
        return hit[0]
    if not re.fullmatch(r"\d+", str(tmdb)):
        return None
    q = f'SELECT ?imdb WHERE {{ ?s wdt:P4983 "{tmdb}"; wdt:P345 ?imdb }} LIMIT 1'
    rows = _get_json(WIKIDATA_URL, {"query": q}, timeout, {"Accept": "application/sparql-results+json"})["results"]["bindings"]
    got = rows[0]["imdb"]["value"] if rows and rows[0]["imdb"]["value"].startswith("tt") else None
    _imdb[str(tmdb)] = (got, time.time())
    return got


def skipdb_parse(d):
    seg = d.get("segments") or {}
    pick = lambda k: [seg[k]] if seg.get(k) and seg[k].get("match") != "out-of-range" else []  # noqa: E731
    out = {"intro": _segment(pick("intro"), True), "recap": _segment(pick("recap"), True),
           "credits": _segment(pick("outro"), False)}
    return out if any(out.values()) else None


def skipdb(imdb, season, episode, timeout=8):
    """SkipDB's timestamps for an episode, or None. No duration: ours is in whole minutes, and
    SkipDB would shift its times to fit it (a skip button seconds early)."""
    try:
        return skipdb_parse(_get_json(SKIPDB_URL, {"imdb_id": imdb, "season": season, "episode": episode,
                                                   "adjust": "none"}, timeout))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError(f"SkipDB {e.code}") from None


LONG_CREDITS = 180  # s: database credits longer than this are taken for a bad submission


def _sane(got, minutes):
    """Leaves out database credits over LONG_CREDITS: with "Skip intros and credits" on they'd skip
    the ending. SkipDB has DS9's His Way at 6 minutes and Valiant at 4.4 (its other episodes:
    about 1, as listening finds). Listening finds them instead."""
    c = got and got.get("credits")
    if c and (c[1] or (minutes or 0) * 60 or c[0]) - c[0] > LONG_CREDITS:
        got = dict(got, credits=None)
    return got


def lookup(tmdb, season, episode, minutes=None):
    """The databases' intro, recap and credits for an episode: SkipDB first, TheIntroDB for
    what it lacks; None when neither has anything (an error only when nothing was learnt).
    "again" (the error) comes with an answer that lacks its intro or credits because one of them
    couldn't be asked: Curb S1E5 was kept without its intro after one failed SkipDB lookup."""
    got, err = {}, None
    asks = (lambda: (lambda i: i and skipdb(i, season, episode))(imdb_id(tmdb)),
            lambda: tidb(tmdb, season, episode, minutes))
    for ask in asks:
        if got.get("intro") and got.get("credits"):
            break
        try:
            more = _sane(ask(), minutes) or {}
        except Exception as e:
            err = err or e
            continue
        got = {k: got.get(k) or more.get(k) for k in ("intro", "recap", "credits")}
    if any(got.values()):
        if err and not (got.get("intro") and got.get("credits")):
            got["again"] = f"{type(err).__name__}: {err}"
        return got
    if err:
        raise err
    return None


def plex_parse(markers):
    """A Plex item's Marker list (ms offsets) -> intro and credits, or None without any."""
    out = {"intro": None, "recap": None, "credits": None}
    for m in markers or []:
        kind, a, b = m.get("type"), m.get("startTimeOffset"), m.get("endTimeOffset")
        if kind in ("intro", "credits") and a is not None and b and b > a and not out[kind]:
            out[kind] = [round(a / 1000, 1), round(b / 1000, 1)]
    return out if any(out.values()) else None


# -- listening

def _popcount(x):
    return bin(x).count("1")


def _shifts(a, b, top=6):
    """The likeliest offsets (in points) of b against a: where identical points line up."""
    where = {}
    for j, v in enumerate(b):
        where.setdefault(v, []).append(j)
    votes = {}
    for i, v in enumerate(a):
        for j in where.get(v, ())[:8]:  # silence repeats one value: don't let it vote a thousand times
            votes[j - i] = votes.get(j - i, 0) + 1
    return [s for s, n in sorted(votes.items(), key=lambda kv: -kv[1])[:top] if n >= 3]


def _runs(a, b, shift, gap):
    """Matching stretches with b shifted by shift: [(start in a, end in a)] in points."""
    out, start, last = [], None, None
    for i in range(max(0, -shift), min(len(a), len(b) - shift)):
        if _popcount(a[i] ^ b[i + shift]) <= MAX_BITS:
            if start is None or i - last > gap:
                if start is not None:
                    out.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        out.append((start, last + 1))
    return out


def match(a, b, span):
    """The longest stretch a and b share, as ((a0, a1), (b0, b1)) in seconds from the start of
    each fingerprint, if it lasts span[0]..span[1] seconds; else None."""
    gap = int(MAX_GAP / STEP)
    best = None
    for s in _shifts(a, b):
        for i0, i1 in _runs(a, b, s, gap):
            if best is None or i1 - i0 > best[2] - best[1]:
                best = (s, i0, i1)
    if not best:
        return None
    s, i0, i1 = best
    if not span[0] <= (i1 - i0) * STEP <= span[1]:
        return None
    r = lambda x: round(x * STEP, 1)  # noqa: E731
    return (r(i0), r(i1)), (r(i0 + s), r(i1 + s))


def partial(got):
    """The databases knew the episode but not its intro or credits (TheIntroDB often has only
    credits: DS9's In the Pale Moonlight; `_sane` leaves out credits too long to trust). Listening
    may still find them. Or a database couldn't be asked ("again"): it's asked on the next play,
    whatever listening found meanwhile."""
    return bool(got) and bool(got.get("again") or got.get("src") == "db" and not (got.get("intro") and got.get("credits")))


def find(prints, ep, others):
    """Intro and credits of ep, from its fingerprints and its neighbours' (prints[id] =
    {"start": [...], "end": [...], "end_at": s, "dur": s}). The longest agreement wins."""
    me = prints[ep]
    out = {"intro": None, "recap": None, "credits": None}
    for o in others:
        p = prints.get(o)
        if not p:
            continue
        got = match(me["start"], p["start"], INTRO)
        if got and (not out["intro"] or got[0][1] - got[0][0] > out["intro"][1] - out["intro"][0]):
            out["intro"] = list(got[0])
        got = match(me["end"], p["end"], CREDITS)
        if got:
            a, b = me["end_at"] + got[0][0], me["end_at"] + got[0][1]
            if me["dur"] - b < 4:
                b = me["dur"]  # credits to the end: Skip credits finishes the episode
            if not out["credits"] or b - a > out["credits"][1] - out["credits"][0]:
                out["credits"] = [round(a, 1), round(b, 1)]
    return out


class Skips:
    """The stored answers and fingerprints, and one background worker that fills them in.

    A job: {"ep", "ext", "minutes", "look" (asks the database or Plex: -> result or None; or
    None), "src" (what look asks), "others" ([(id, ext, minutes)]: neighbours to listen to it
    against, if it comes to that)}."""

    def __init__(self, data_dir, fingerprint, listen, log=print, per_day=20):
        """fingerprint(ep, ext, part, seconds) -> {"fp": [...], "at": s, "dur": s};
        listen() -> "ok", "busy" (no provider connection to spare: wait) or "off";
        per_day: episodes listened to at most in any 24 hours."""
        self.path = os.path.join(data_dir, "skips.json")
        self.fp_dir = os.path.join(data_dir, "fp")
        os.makedirs(self.fp_dir, exist_ok=True)
        self.fingerprint, self.listen, self.log, self.per_day = fingerprint, listen, log, per_day
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.queue = []
        self.asked = {}  # ep -> when the database didn't know it
        self.failed = {}  # ep -> when listening failed (not again for a day)
        self.heard = collections.deque()  # when each episode was listened to, for per_day
        try:
            with open(self.path, encoding="utf-8") as f:
                self.found = json.load(f)
        except (OSError, ValueError):
            self.found = {}

    def start(self):
        threading.Thread(target=self._work, daemon=True).start()

    def get(self, ep):
        x = self.found.get(str(ep))
        return x if x and x.get("v") == VERSION else None

    def has_prints(self, ep):
        return os.path.exists(os.path.join(self.fp_dir, f"{ep}.json"))

    def _save(self, ep, got, src):
        got = {"intro": got.get("intro"), "recap": got.get("recap"), "credits": got.get("credits"),
               "src": src, "v": VERSION, "at": int(time.time()), **({"again": 1} if got.get("again") else {})}
        with self.lock:
            self.found[ep] = got
            with open(self.path + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(self.found, fh)
            os.replace(self.path + ".tmp", self.path)
        self.log(f"skips {ep} ({src}): intro {got['intro']} recap {got['recap']} credits {got['credits']}")
        return got

    def look(self, job):
        """Ask the database (or Plex) about job's episode: the stored result, or None."""
        ep, had = job["ep"], self.get(job["ep"])
        if had and not (had.get("again") and job.get("look")):
            return had
        if not job.get("look") or time.time() - self.asked.get(ep, 0) < RETRY:
            return None
        try:
            got = job["look"]()
        except Exception as e:
            self.log(f"skips {ep}: {type(e).__name__}: {e}")
            return had  # asked again next time
        if not got:
            self.asked[ep] = time.time()
            return had
        if got.get("again"):
            self.log(f"skips {ep}: one database couldn't be asked ({got['again']}): asking again next time")
            if had:  # still half an answer: what listening found since stays
                return had
        return self._save(ep, got, job.get("src", "db"))

    def want(self, job):
        """Find job's episode's markers soon."""
        with self.lock:
            ep = job["ep"]
            if ((self.get(ep) and not partial(self.get(ep))) or any(q["ep"] == ep for q in self.queue) or len(self.queue) >= 20
                    or not job.get("others") and time.time() - self.asked.get(ep, 0) < RETRY):
                return
            self.queue.append(job)
        self.wake.set()

    def busy(self):
        with self.lock:
            return [q["ep"] for q in self.queue]

    def _budget(self, n):
        """True if n more episodes can be listened to today."""
        while self.heard and time.time() - self.heard[0] > 86400:
            self.heard.popleft()
        return len(self.heard) + n <= self.per_day

    def _prints(self, ep, ext, minutes):
        f = os.path.join(self.fp_dir, f"{ep}.json")
        head, tail = windows(minutes)
        try:
            with open(f, encoding="utf-8") as fh:
                p = json.load(fh)
            if p.get("head", 240) >= head:  # older ones heard only the first 4 minutes
                return p
        except (OSError, ValueError):
            pass
        self.heard.append(time.time())
        s = self.fingerprint(ep, ext, "start", head)
        e = self.fingerprint(ep, ext, "end", tail)
        p = {"start": s["fp"], "end": e["fp"], "end_at": e["at"], "dur": e["dur"], "head": head}
        with open(f + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(p, fh)
        os.replace(f + ".tmp", f)
        return p

    def _done(self, ep):
        with self.lock:
            self.queue = [q for q in self.queue if q["ep"] != ep]

    def _work(self):
        while True:
            self.wake.wait(60)
            self.wake.clear()
            waiting = set()  # jobs waiting for a connection or the budget, until the next round
            while True:
                with self.lock:
                    job = next((q for q in self.queue if q["ep"] not in waiting), None)
                if not job:
                    break
                ep = job["ep"]
                got = self.look(job)
                if (got and not partial(got)) or not job.get("others") or time.time() - self.failed.get(ep, 0) < 86400:
                    self._done(ep)
                    continue
                eps = [(ep, job["ext"], job["minutes"])] + job["others"]
                state = self.listen()
                if state == "off":
                    self._done(ep)
                    continue
                if state == "busy" or not self._budget(sum(not self.has_prints(x[0]) for x in eps)):
                    waiting.add(ep)
                    continue
                try:
                    prints = {x[0]: self._prints(*x) for x in eps}
                    heard = find(prints, ep, [x[0] for x in job["others"]])
                    # What the database had stays; listening fills in the rest.
                    self._save(ep, {**{k: (got or {}).get(k) or heard[k] for k in heard}, "again": (got or {}).get("again")},
                               "db+listen" if got else "listen")
                except Exception as e:
                    self.failed[ep] = time.time()
                    self.log(f"skips {ep}: {type(e).__name__}: {e}")
                self._done(ep)
