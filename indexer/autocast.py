"""Auto-casting live sports to a TV: favorite teams first, otherwise the most competitive game.

Two halves:
  - Pure scoring (score_game, pick_game, game_label, parse_period): no I/O, easy to test and port.
  - AutoCast: the per-key rule store (DATA_DIR/autocast.json), the runtime state (autocast_state.json)
    and the 15-second step that asks the cast server what is on the TV and starts/replaces a cast.
    A rule with "ticker" on shows the scoreboard (remux/ticker.py) whenever the TV is free in its
    active hours. That's a cast too, for the game "ticker:<rule id>", but it never ends by itself:
    whatever happens, it has to be tracked until it's stopped, or it's on that TV for good.

Stdlib only.
"""

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from access import atomic_write, load

CAST_RESOURCE = "http://127.0.0.1/cast"
DEFAULT_ORIGIN = "http://127.0.0.1:8080"
TICK = 15
BACKOFF = 300
MAX_STREAM_TRIES = 4
STATUS_KEYS = ("state", "active_game_id", "active_game_label", "active_started_at", "active_cast_id",
               "active_stream_id", "ticker_tv_id", "suppressed_day", "backoff_until", "last_action", "updated_at")
DEFAULT_STATUS = {"state": "idle", "active_game_id": None, "active_game_label": None, "active_started_at": None,
                  "active_cast_id": None, "active_stream_id": None, "ticker_tv_id": None, "suppressed_day": None, "backoff_until": 0,
                  "last_action": "Waiting for a game", "updated_at": 0}
TICKER = "ticker:"  # an active_game_id that's the scoreboard; ticker_tv_id: the TV it was last put on
NOTHING_ON = {"state": "idle", "active_game_id": None, "active_game_label": None, "active_started_at": None,
              "active_cast_id": None, "active_stream_id": None}
OVER_FOR = 600  # how long a finished game stays on when nothing comes after it
CAST_PLAYERS = ("Default Media Receiver", "Media Assistant")  # the apps our casts play in, as TVs call them
BASE_FAV = 100000.0
BASE_LIVE = 10000.0
ONE_SCORE = {"nhl": 1, "mlb": 1, "nba": 6, "ncaab": 6, "wnba": 6, "ncaaw": 6, "nfl": 8, "ncaaf": 8}
FINAL_PERIOD = {"nhl": 3, "nfl": 4, "ncaaf": 4, "nba": 4, "ncaab": 4, "wnba": 4, "ncaaw": 4, "mlb": 9}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
LG_RE = re.compile(r"^[a-z0-9]{1,16}$")


def _score(v):
    """A score as an int, or None when missing/garbled."""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _abbr(game, side, fallback):
    t = game.get(side) if isinstance(game.get(side), dict) else {}
    return str(t.get("abbr") or t.get("name") or fallback).strip()


def game_label(game):
    """Short label like "TOR @ BOS" (away @ home), with the score and period while live
    ("TOR @ BOS · 1-1 2nd"), for status lines, previews and the TV title."""
    base = f"{_abbr(game, 'a', 'Away')} @ {_abbr(game, 'h', 'Home')}"
    if game.get("st") == "in":
        a = game.get("a") if isinstance(game.get("a"), dict) else {}
        h = game.get("h") if isinstance(game.get("h"), dict) else {}
        sa, sh = _score(a.get("score")), _score(h.get("score"))
        if sa is not None and sh is not None:
            lg = str(game.get("lg") or str(game.get("id") or "").split(":")[0]).lower()
            period = parse_period(game.get("d"), lg)[0]
            return f"{base} · {sa}-{sh}" + (f" {period}" if period else "")
    return base


def _implied(odds):
    """American moneyline ("-147", "+142", 265) -> implied win probability, or None."""
    if odds is None or isinstance(odds, bool):
        return None
    try:
        v = float(str(odds).strip().replace("+", ""))
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    if v < 0:
        return (-v) / ((-v) + 100.0) if v <= -100 else None
    return 100.0 / (v + 100.0)


def _ml_favorite_prob(ml):
    """The favorite's implied win probability from a moneyline list ([away, home(, draw)])."""
    if not isinstance(ml, (list, tuple)) or len(ml) < 2:
        return None
    probs = [p for p in (_implied(x) for x in ml[:2]) if p is not None]
    return max(probs) if probs else None


def _stakes_bonus(game):
    """A small nudge for playoff-race (po) and ranked (rank) games."""
    a = game.get("a") if isinstance(game.get("a"), dict) else {}
    h = game.get("h") if isinstance(game.get("h"), dict) else {}
    bonus = 0.0
    if a.get("po") is not None or h.get("po") is not None:
        bonus += 60.0
        try:
            if max(float(a.get("po") or 0), float(h.get("po") or 0)) >= 20:
                bonus += 20.0
        except (TypeError, ValueError):
            pass
    if a.get("rank") or h.get("rank"):
        bonus += 60.0
    return bonus


def parse_period(d, lg=""):
    """The game's scoreboard text ("3rd 10:00", "OT", "Top 9th", "2nd 45'", "Q2 4:12") ->
    (label, period number, is_ot, is_final_period, is_late). Unreadable text gives Nones/False,
    never an exception."""
    text = str(d or "").strip()
    if not text:
        return None, None, False, False, False
    low = text.lower()
    lg = (lg or "").lower()
    final = FINAL_PERIOD.get(lg, 2)
    m = re.search(r"(?<![a-z0-9])(\d*)\s*(ot|so)(?![a-z0-9])", low)
    if m:
        num = int(m.group(1)) if m.group(1) else 1
        label = "SO" if m.group(2) == "so" else "OT"
        if num > 1:
            label = f"{num}{label}"
        return label, num, True, False, False
    if "halftime" in low or "half time" in low:
        return "2nd", 2, False, False, False
    m = re.search(r"\bq(?:uarter)?\s*([1-4])\b", low)
    if m:
        n = int(m.group(1))
        label = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}[n]
        return label, n, False, n >= final, n == final - 1
    m = re.search(r"\b(\d{1,2})(st|nd|rd|th)\b", low)
    if m:
        n = int(m.group(1))
        return f"{n}{m.group(2)}", n, False, n >= final, n == final - 1
    m = re.search(r"\b(\d{1,3})(?:\+\d{1,2})?'", low)
    if m:
        minute = int(m.group(1))
        if minute <= 45:
            return "1st", 1, False, False, False
        return "2nd", 2, False, minute >= 80, 60 <= minute < 80
    if "final" in low:
        return "Final", final, False, True, False
    return None, None, False, False, False


def score_game(game, fav_teams, now, lead_minutes=5):
    """Score one game -> (score, reason, favorite) or None when it isn't eligible.

    Eligible: live ("in") or pregame starting within lead_minutes. Same sport teams only:
    racing ("r") and fights (no team abbreviations) give None. Favorite-team games always
    rank above non-favorite ones; live ranks well above pregame within each tier."""
    if not isinstance(game, dict):
        return None
    st = game.get("st")
    if st not in ("in", "pre"):
        return None
    a, h = game.get("a"), game.get("h")
    if not isinstance(a, dict) or not isinstance(h, dict):
        return None
    if not a.get("abbr") or not h.get("abbr"):
        return None
    if "r" in game or game.get("_k") == "fight":
        return None
    lg = str(game.get("lg") or str(game.get("id") or "").split(":")[0]).lower()
    favs = {str(x).strip().lower() for x in (fav_teams or ()) if x}
    a_abbr, h_abbr = str(a["abbr"]).strip(), str(h["abbr"]).strip()
    fav_sides = [s for s, ab in (("a", a_abbr), ("h", h_abbr)) if f"{lg}:{ab}".lower() in favs]
    favorite = bool(fav_sides)
    if st == "pre":
        try:
            start = float(game.get("t") or 0)
        except (TypeError, ValueError):
            return None
        delta = start - now
        if not (0 <= delta <= lead_minutes * 60):
            return None
    one = ONE_SCORE.get(lg, 1)
    stakes = _stakes_bonus(game)
    if st == "pre":
        fav_prob = _ml_favorite_prob(game.get("ml"))
        if fav_prob is not None:
            closeness = min(300.0, max(0.0, 300.0 * (1.0 - (fav_prob - 0.5) / 0.5)))
            reason = f"Close pregame matchup ({round(fav_prob * 100)}%)"
        else:
            closeness, reason = 0.0, "Pregame matchup"
        if favorite:
            ab = a_abbr if fav_sides[0] == "a" else h_abbr
            reason = f"Favorite team ({ab})"
        return round((BASE_FAV if favorite else 0.0) + closeness + stakes, 2), reason, favorite

    sa, sh = _score(a.get("score")), _score(h.get("score"))
    if sa is None or sh is None:
        return None
    diff = abs(sa - sh)
    units = diff / float(one)
    if diff == 0:
        closeness = 400.0
    elif units <= 1:
        closeness = 280.0
    elif units <= 2:
        closeness = 140.0
    elif units <= 3:
        closeness = 50.0
    else:
        closeness = 0.0
    label, _num, is_ot, is_final, is_late = parse_period(game.get("d"), lg)
    late = 0.0
    if units <= 1:
        if is_ot:
            late = 900.0
        elif is_final:
            late = 450.0
        elif is_late:
            late = 120.0
    comeback = 180.0 if game.get("note") else 0.0
    score = (BASE_FAV if favorite else 0.0) + BASE_LIVE + closeness + late + comeback + stakes
    if favorite:
        ab = a_abbr if fav_sides[0] == "a" else h_abbr
        reason = f"Favorite team ({ab})"
    elif diff == 0:
        if is_ot and label:
            reason = f"{label} tied {sa}-{sh}"
        elif label:
            reason = f"Tied {sa}-{sh} in {label}"
        else:
            reason = f"Tied {sa}-{sh}"
    elif units <= 1:
        word = "goal" if (lg == "nhl" or lg not in ONE_SCORE) else "run" if lg == "mlb" else "point"
        base = f"{diff}-{word} game"
        reason = f"{base} in {label}" if label else base
    else:
        base = f"{a_abbr} {sa}-{sh} {h_abbr}"
        reason = f"{base} in {label}" if label else base
    return round(score, 2), reason, favorite


def pick_game(games, game_streams, leagues, fav_teams, now, lead_minutes=5):
    """Best eligible game among the chosen leagues that has a live channel ->
    (best_game, stream_row_id, reason, is_favorite, ranked_candidates), or all None/[]."""
    wanted = {str(lg).lower() for lg in (leagues or ())}
    streams = game_streams or {}
    ranked = []
    for g in games or ():
        if not isinstance(g, dict):
            continue
        lg = str(g.get("lg") or str(g.get("id") or "").split(":")[0]).lower()
        if wanted and lg not in wanted:
            continue
        rows = streams.get(g.get("id"))
        if not rows:
            continue
        scored = score_game(g, fav_teams, now, lead_minutes)
        if not scored:
            continue
        score, reason, fav = scored
        cand = {"id": g.get("id"), "label": game_label(g), "score": score,
                "reason": reason, "favorite": fav, "live": g.get("st") == "in",
                "stream_ids": list(rows)}
        ranked.append((score, cand, g, rows[0]))
    ranked.sort(key=lambda x: (-x[0], x[2].get("t") or 0, str(x[1]["id"])))
    candidates = [c for _, c, _, _ in ranked]
    if not ranked:
        return None, None, None, False, []
    _, best_c, best_g, stream_id = ranked[0]
    return best_g, stream_id, best_c["reason"], best_c["favorite"], candidates


def next_game(games, game_streams, leagues, now):
    """The soonest scheduled game ahead, or None."""
    wanted = {str(lg).lower() for lg in (leagues or ())}
    out = None
    for g in games or ():
        if not isinstance(g, dict) or g.get("st") != "pre":
            continue
        lg = str(g.get("lg") or str(g.get("id") or "").split(":")[0]).lower()
        if wanted and lg not in wanted:
            continue
        try:
            start = float(g.get("t") or 0)
        except (TypeError, ValueError):
            continue
        if start <= now:
            continue
        if out is None or start < out[0]:
            out = (start, g)
    return out[1] if out else None


def scoreboard(games, game_streams, fav_teams, now, tz):
    """The games on the scoreboard: {next_game, live, upcoming, recent}, up to 24 of each (what
    the scoreboard renderer pages through in groups of 3). next_game: the soonest this TV would
    get, so a team game, one with a channel first. upcoming: the rest of today's; recent:
    finals from the last day."""
    games = [g for g in games or () if isinstance(g, dict) and g.get("id")]
    start = lambda g: _score(g.get("t")) or 0  # noqa: E731
    teams = [g for g in games if g.get("st") == "pre" and score_game({**g, "t": now}, (), now)]
    nxt = (next_game([g for g in teams if (game_streams or {}).get(g["id"])], game_streams, (), now)
           or next_game(teams, game_streams, (), now))
    today = dt.datetime.fromtimestamp(now, tz).date()
    live = sorted((g for g in games if g.get("st") == "in"),
                  key=lambda g: (-(score_game(g, fav_teams, now) or (0,))[0], start(g)))
    upcoming = sorted((g for g in games if g.get("st") == "pre" and g is not nxt and start(g) > now
                       and dt.datetime.fromtimestamp(start(g), tz).date() == today), key=start)
    recent = sorted((g for g in games if g.get("st") == "post" and start(g) > now - 86400), key=start, reverse=True)
    return {"next_game": nxt, "live": live[:24], "upcoming": upcoming[:24], "recent": recent[:24]}


def in_window(rule, local):
    """Active hours in the rule's local time; blank means all day, and overnight windows
    like 18:00-02:00 work."""
    ws = str(rule.get("window_start") or "").strip()
    we = str(rule.get("window_end") or "").strip()
    if not ws and not we:
        return True

    def mins(s, default):
        if not s:
            return default
        try:
            h, m = s.split(":")
            return int(h) * 60 + int(m)
        except (ValueError, AttributeError):
            return default
    start, end = mins(ws, 0), mins(we, 24 * 60)
    cur = local.hour * 60 + local.minute
    if ws and we and start > end:
        return cur >= start or cur < end
    if ws and we and start == end:
        return True
    return start <= cur < end


class AutoCast:
    """Auto-cast rules per key and the state machine that follows them.

    rules: id -> {id, uid, enabled, tv_id, tv_name, leagues, window_start, window_end, tz,
                  lead_minutes, mac, volume, ticker, city, origin, created}
    state: id -> {state, active_game_id, active_game_label, active_started_at, suppressed_day,
                  backoff_until, last_action, updated_at}
    """

    def __init__(self, data_dir, access, board, cast_url, auth_mode="key", basic_auth=(), event_tz="America/New_York",
                 prefs=None, origin=DEFAULT_ORIGIN, get_streams=None, no_room=None, log=None):
        self.data_dir = data_dir
        self.access = access
        self.board = board
        self.cast_url = (cast_url or "").rstrip("/")
        self.auth_mode = (auth_mode or "key").lower()
        self.basic_auth = set(basic_auth or ())
        self.event_tz = event_tz
        self.prefs = prefs
        self.origin = (origin or DEFAULT_ORIGIN).rstrip("/")
        self.get_streams = get_streams or (lambda: {})
        self.no_room = no_room or (lambda channel_id: False)  # would this channel need a connection the provider hasn't got?
        self.log = log or (lambda *a: None)
        self.lock = threading.RLock()
        self.rules_file = os.path.join(data_dir, "autocast.json")
        self.state_file = os.path.join(data_dir, "autocast_state.json")
        try:
            os.makedirs(data_dir, exist_ok=True)
        except OSError:
            pass
        saved = load(self.rules_file, {})
        self.rules = saved.get("rules") if isinstance(saved, dict) and isinstance(saved.get("rules"), dict) else {}
        saved_states = load(self.state_file, {})
        self.states = saved_states if isinstance(saved_states, dict) else {}
        self._tokens = {}  # uid -> (token, exp, key hash)
        # rule id -> when a scoreboard that wouldn't play may be tried again. Not backoff_until: a
        # game never waits for the scoreboard's trouble.
        self._ticker_wait = {}
        self._over = {}  # rule id -> (cast id, when we first saw its game was over)

    # -- files

    def _save_rules(self):
        try:
            atomic_write(self.rules_file, {"rules": self.rules})
        except OSError as e:
            self.log(f"autocast: couldn't save rules: {e}")

    def _save_states(self):
        try:
            atomic_write(self.state_file, self.states)
        except OSError as e:
            self.log(f"autocast: couldn't save state: {e}")

    # -- status helpers

    def status(self, rid):
        with self.lock:
            st = self.states.get(rid) or {}
            return {k: st.get(k, DEFAULT_STATUS[k]) for k in STATUS_KEYS}

    def _set_status(self, rid, now, **changes):
        with self.lock:
            old = self.states.get(rid) or {}
            base = {k: old.get(k, DEFAULT_STATUS[k]) for k in STATUS_KEYS}
            changed = {k: v for k, v in changes.items() if base.get(k) != v}
            if not changed:
                return False
            base.update(changed)
            base["updated_at"] = now
            self.states[rid] = base
            self._save_states()
            return True

    def _clear_pause(self, rid, now):
        st = self.status(rid)
        changes = {}
        if st.get("suppressed_day") is not None:
            changes["suppressed_day"] = None
            if st.get("state") == "suppressed":
                changes.update(state="idle", last_action="Waiting for a game")
        if st.get("backoff_until"):
            changes["backoff_until"] = 0
        if changes:
            self._set_status(rid, now, **changes)

    def _rule_of(self, uid, rid):
        rule = self.rules.get(rid)
        if not rule or rule.get("uid") != uid:
            raise KeyError(rid)
        return rule

    def _tz(self, rule):
        try:
            return ZoneInfo(str(rule.get("tz") or self.event_tz))
        except (ValueError, KeyError):
            try:
                return ZoneInfo(self.event_tz)
            except (ValueError, KeyError):
                return dt.timezone.utc

    # -- API (called by server.py)

    def describe(self, who):
        uid = who["id"]
        with self.lock:
            rules = [dict(r) for r in self.rules.values() if r.get("uid") == uid]
        out = []
        for r in rules:
            out.append({k: r.get(k) for k in ("id", "enabled", "tv_id", "tv_name", "leagues", "window_start",
                                               "window_end", "tz", "lead_minutes", "mac", "volume")}
                       | {"ticker": bool(r.get("ticker")), "city": r.get("city") or "", "status": self.status(r["id"])})
        teams = (self.prefs.get(uid).get("teams") or []) if self.prefs else []
        return {"enabled": bool(self.access.on("autocast")), "teams": teams, "rules": out}

    def save_rule(self, who, rule, origin=""):
        if not isinstance(rule, dict):
            raise ValueError("rule must be an object")
        uid = who["id"]
        tv_id = str(rule.get("tv_id") or "").strip()
        if not tv_id:
            raise ValueError("pick a TV")
        tv_name = str(rule.get("tv_name") or "").strip()[:120]
        leagues = []
        for lg in rule.get("leagues") or ():
            lg = str(lg or "").strip().lower()
            if LG_RE.match(lg) and lg not in leagues:
                leagues.append(lg)
        if not leagues:
            raise ValueError("pick at least one league")
        ws = str(rule.get("window_start") or "").strip()
        we = str(rule.get("window_end") or "").strip()
        for name, val in (("window_start", ws), ("window_end", we)):
            if val and not TIME_RE.match(val):
                raise ValueError(f"{name} must be HH:MM")
        tz = str(rule.get("tz") or "").strip()
        try:
            if not tz:
                raise KeyError
            ZoneInfo(tz)
        except (ValueError, KeyError):
            tz = self.event_tz
        try:
            lead = int(rule.get("lead_minutes", 5))
        except (TypeError, ValueError):
            lead = 5
        lead = max(0, min(lead, 180))
        mac_raw = rule.get("mac")
        mac_forward = str(mac_raw).strip() if mac_raw is not None else None
        mac = mac_forward or None
        vol_raw = rule.get("volume")
        if vol_raw is None or (isinstance(vol_raw, str) and not vol_raw.strip()):
            volume = None
        else:
            try:
                if isinstance(vol_raw, bool):
                    raise ValueError
                if isinstance(vol_raw, float) and not vol_raw.is_integer():
                    raise ValueError
                volume = int(vol_raw)
                if not 0 <= volume <= 100:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError("volume must be 0-100") from None
        enabled = bool(rule.get("enabled", True))
        if not isinstance(rule.get("ticker", False), bool):
            raise ValueError("ticker must be true or false")
        with self.lock:
            rid = str(rule.get("id") or "").strip()
            old = self.rules.get(rid) if rid else None
            if old and old.get("uid") != uid:
                raise PermissionError("not your rule")
            if not old:
                rid = "r_" + secrets.token_hex(4)
                while rid in self.rules:
                    rid = "r_" + secrets.token_hex(4)
                old = {"created": int(time.time())}
            city_raw = rule.get("city", old.get("city", ""))
            city = str(city_raw if city_raw is not None else "").strip()[:80]
            new = {**old, "id": rid, "uid": uid, "enabled": enabled, "tv_id": tv_id, "tv_name": tv_name,
                   "leagues": leagues, "window_start": ws, "window_end": we, "tz": tz, "lead_minutes": lead,
                   "mac": mac, "volume": volume,
                   # left out by a page from before it existed: as it was
                   "ticker": rule.get("ticker", bool(old.get("ticker"))), "city": city,
                   "origin": (origin or self.origin).rstrip("/")}
        if mac_forward is not None and self.cast_url:
            self._set_cast_mac(who, tv_id, mac_forward)
        with self.lock:
            self.rules[rid] = new
            self._ticker_wait.pop(rid, None)
            self._save_rules()
            saved = dict(new)
        return saved

    def _set_cast_mac(self, who, tv_id, mac):
        q = urllib.parse.urlencode({"device": tv_id})
        try:
            status, data = self._cast_request(f"/device_mac?{q}", who, method="POST", body={"mac": mac}, timeout=10)
        except Exception as e:
            self.log(f"autocast: couldn't save MAC on cast: {type(e).__name__}: {e}")
            return
        if status == 400:
            raise ValueError(str(data.get("error") or "bad MAC"))
        if status != 200:
            self.log(f"autocast: cast refused MAC (HTTP {status})")

    def command(self, who, msg, origin=""):
        if not isinstance(msg, dict):
            raise ValueError("bad request")
        uid = who["id"]
        op = str(msg.get("op") or "").strip().lower()
        if op == "save":
            self.save_rule(who, msg.get("rule") or {}, origin)
            return self.describe(who)
        if op == "delete":
            rid = str(msg.get("id") or "").strip()
            if not rid:
                raise ValueError("id is required")
            with self.lock:
                self._rule_of(uid, rid)
                del self.rules[rid]
                self._save_rules()
                self.states.pop(rid, None)
                self._save_states()
            return self.describe(who)
        if op == "toggle":
            rid = str(msg.get("id") or "").strip()
            if not rid:
                raise ValueError("id is required")
            enabled = bool(msg.get("enabled"))
            with self.lock:
                rule = self._rule_of(uid, rid)
                rule["enabled"] = enabled
                self._save_rules()
            if enabled:
                self._clear_pause(rid, time.time())
            return self.describe(who)
        if op == "resume":
            rid = str(msg.get("id") or "").strip()
            now = time.time()
            with self.lock:
                if rid:
                    self._rule_of(uid, rid)
                    ids = [rid]
                else:
                    ids = [r["id"] for r in self.rules.values() if r.get("uid") == uid]
            for i in ids:
                self._clear_pause(i, now)
            return self.describe(who)
        if op == "teams":
            if self.prefs is None:
                raise ValueError("prefs unavailable")
            teams = msg.get("teams")
            self.prefs.set_teams(uid, teams if isinstance(teams, list) else [])
            return self.describe(who)
        if op == "preview":
            return self.preview(who, msg)
        if op == "test":
            return self.test_cast(who, msg)
        raise ValueError("unknown op")

    def test_cast(self, who, msg):
        """Cast a live channel now through the same path a real pick takes, with no game needed."""
        now = time.time()
        uid = who["id"]
        rid = str(msg.get("id") or "").strip()
        with self.lock:
            if rid:
                rule = dict(self._rule_of(uid, rid))
            else:
                mine = [r for r in self.rules.values() if r.get("uid") == uid]
                if not mine:
                    raise ValueError("no rule")
                rule = dict(mine[0])
        if not rule.get("tv_id"):
            raise ValueError("no TV configured")
        import server  # lazily: server imports this module
        live = [r for r in (server.STATE.rows.get("live") or []) if isinstance(r, dict)]
        by_id = {r.get("id"): r for r in live}
        stream_id = str(msg.get("stream_id") or "").strip()
        if stream_id and stream_id not in by_id:
            stream_id = ""
        title = str((by_id.get(stream_id) or {}).get("t") or "")
        if not stream_id:
            streams = server.STATE.game_streams or {}
            for lg in rule.get("leagues") or ():
                for g in self.board.games(lg):
                    rows = streams.get(g.get("id"))
                    if rows and g.get("st") != "post":
                        stream_id = rows[0]
                        title = title or str((by_id.get(stream_id) or {}).get("t") or game_label(g))
                        break
                if stream_id:
                    break
        if not stream_id and live:
            sports = ("ESPN", "NHL", "TSN", "Sportsnet", "FS1", "TNT", "TBS", "NBC", "CBS", "FOX", "ABC")
            row = next((r for r in live if any(k.lower() in str(r.get("t") or "").lower() for k in sports)), live[0])
            stream_id, title = row.get("id"), str(row.get("t") or "")
        if not stream_id:
            raise ValueError("no live channel available")
        title = title or str(stream_id)
        self._set_status(rule["id"], now, backoff_until=0)
        picked = {"gid": "sim:test", "label": f"Test cast ({title})", "reason": "Test cast",
                  "stream_id": stream_id, "favorite": False}
        st = self.status(rule["id"])
        over_ticker = str(st.get("active_game_id") or "").startswith(TICKER)
        if over_ticker and st.get("ticker_tv_id") != rule["tv_id"]:
            self._step_rule(rule, now)  # the rule was just moved here: the scoreboard stops on the old TV first
            over_ticker = False
        ok = self._start_cast(rule, who, picked, now, replace=over_ticker, preserve_on_busy=True)
        st = self.status(rule["id"])
        result = "casting" if ok else ("busy" if "TV busy" in str(st.get("last_action") or "") else "error")
        return {"ok": True, "result": result, "status": st, "channel": title}

    def preview(self, who, msg, now=None):
        now = time.time() if now is None else float(now)
        uid = who["id"]
        rid = str(msg.get("id") or "").strip()
        if rid:
            with self.lock:
                rule = dict(self._rule_of(uid, rid))
            leagues = list(rule.get("leagues") or [])
            lead = rule.get("lead_minutes", 5)
        else:
            leagues = []
            for lg in msg.get("leagues") or []:
                lg = str(lg or "").strip().lower()
                if LG_RE.match(lg) and lg not in leagues:
                    leagues.append(lg)
            try:
                lead = int(msg.get("lead_minutes", 5))
            except (TypeError, ValueError):
                lead = 5
        favs = (self.prefs.get(uid).get("teams") if self.prefs else None) or []
        streams = self.get_streams() or {}
        games = [g for lg in leagues for g in self.board.games(lg)]
        best, stream_id, _reason, _fav, ranked = pick_game(games, streams, leagues, favs, now, lead_minutes=lead)
        nxt = next_game(games, streams, leagues, now)
        pick = None
        if best:
            pick = next((c for c in ranked if c["id"] == best.get("id")), None)
            if pick is not None:
                pick = {**pick, "stream_id": stream_id,
                        "stream_ids": list(streams.get(best.get("id")) or [stream_id])}
        return {"pick": pick, "next": ({"id": nxt.get("id"), "label": game_label(nxt), "t": nxt.get("t")} if nxt else None),
                "candidates": ranked}

    # -- cast/ requests

    def _auth_headers(self, who):
        if self.auth_mode == "basic":
            login = ""
            name = (who or {}).get("name") or ""
            if name:
                login = next((x for x in sorted(self.basic_auth) if x.split(":", 1)[0] == name), "")
            login = login or (sorted(self.basic_auth)[0] if self.basic_auth else "")
            return {"Authorization": "Basic " + base64.b64encode(login.encode()).decode()} if login else {}
        if self.auth_mode != "key":
            return {}
        if not who or not who.get("id") or not who.get("hash"):
            return {}
        now = time.time()
        with self.lock:
            hit = self._tokens.get(who["id"])
            if hit and hit[1] - now > 300 and hit[2] == who.get("hash"):
                return {"X-Key": hit[0]}
        token = self.access.mint_oauth_access(who, CAST_RESOURCE, ttl=3600)
        try:
            exp = int(token.split(".")[2])
        except (IndexError, ValueError):
            exp = int(now) + 3600
        with self.lock:
            self._tokens[who["id"]] = (token, exp, who.get("hash"))
        return {"X-Key": token}

    def _cast_request(self, path, who, method="GET", body=None, timeout=10):
        if not self.cast_url:
            raise OSError("CAST_URL isn't set")
        headers = self._auth_headers(who)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(self.cast_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw, status = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        try:
            out = json.loads(raw) if raw else {}
        except ValueError:
            out = {}
        return status, out if isinstance(out, dict) else {"value": out}

    # -- the state machine

    def step(self, now=None):
        """One tick across every enabled rule. Writes state only when something changed."""
        now = time.time() if now is None else float(now)
        if not self.cast_url:
            return
        on, rules = self.access.on("autocast"), []
        with self.lock:
            for r in self.rules.values():
                active = str(self.status(r["id"]).get("active_game_id") or "")
                # A scoreboard is seen to whatever was switched off: it has to be stopped.
                if active.startswith(TICKER) or on and (r.get("enabled") or active.startswith("sim:")):
                    rules.append({**r, "enabled": bool(on and r.get("enabled"))})
        for rule in rules:
            try:
                self._step_rule(rule, now)
            except Exception as e:  # one bad rule never stops the others or the daemon
                self.log(f"autocast {rule.get('id')}: {type(e).__name__}: {e}")

    def _find_game(self, gid):
        for lg in self.board.leagues():
            for g in self.board.games(lg):
                if g.get("id") == gid:
                    return g
        return None

    def _fav_teams(self, uid):
        return (self.prefs.get(uid).get("teams") if self.prefs else None) or []

    def _pick(self, rule, now):
        uid = rule["uid"]
        leagues = list(rule.get("leagues") or [])
        favs = self._fav_teams(uid)
        streams = self.get_streams() or {}
        games = [g for lg in leagues for g in self.board.games(lg)]
        best, stream_id, reason, fav, ranked = pick_game(games, streams, leagues, favs, now,
                                                          lead_minutes=rule.get("lead_minutes", 5))
        if not best:
            return None
        rows = streams.get(best.get("id")) or [stream_id]
        return {"game": best, "gid": best.get("id"), "stream_id": stream_id, "stream_ids": list(rows),
                "reason": reason, "favorite": fav, "label": game_label(best), "candidates": ranked}

    def _is_favorite(self, game, favs):
        lg = str(game.get("lg") or str(game.get("id") or "").split(":")[0]).lower()
        wanted = {str(x).strip().lower() for x in (favs or ()) if x}
        for side in ("a", "h"):
            t = game.get(side) if isinstance(game.get(side), dict) else {}
            ab = str(t.get("abbr") or "").strip().lower()
            if ab and f"{lg}:{ab}" in wanted:
                return True
        return False

    def _next_action(self, rule, now):
        leagues = list(rule.get("leagues") or [])
        streams = self.get_streams() or {}
        games = [g for lg in leagues for g in self.board.games(lg)]
        nxt = next_game(games, streams, leagues, now)
        if not nxt:
            return "Waiting for a game"
        tz = self._tz(rule)
        when, today = dt.datetime.fromtimestamp(float(nxt.get("t") or 0), tz), dt.datetime.fromtimestamp(now, tz)
        hour = when.strftime("%I:%M %p").lstrip("0")
        days = (when.date() - today.date()).days
        if days:  # a day's name says which one only within the week
            hour = (when.strftime("%a ") if days < 7 else when.strftime("%b ") + f"{when.day}, ") + hour
        lg = str(nxt.get("lg") or str(nxt.get("id") or "").split(":")[0])
        label = lg.upper()
        try:
            label = self.board.label(lg) or label
        except Exception:
            pass
        return f"Waiting for next {label} game ({hour})"

    def _step_rule(self, rule, now):
        rid = rule["id"]
        uid = rule.get("uid")
        who = self.access.user_by_id(uid, allow_anon=(self.auth_mode == "none"))
        if not who or self.access.expires_of(who):
            return
        tz = self._tz(rule)
        local = dt.datetime.fromtimestamp(now, tz)
        today = local.strftime("%Y-%m-%d")
        st = self.status(rid)
        if st.get("suppressed_day") and st["suppressed_day"] != today:
            changes = {"suppressed_day": None}
            if st.get("state") == "suppressed":
                changes.update(state="idle", last_action="Waiting for a game")
            self._set_status(rid, now, **changes)
            st = self.status(rid)
        if st.get("backoff_until") and now >= st["backoff_until"]:
            self._set_status(rid, now, backoff_until=0)
            st = self.status(rid)
        suppressed_today = st.get("suppressed_day") == today
        if suppressed_today and not str(st.get("active_game_id") or "").startswith("sim:"):
            self._set_status(rid, now, last_action="Paused for today — you stopped it")
            return

        if st.get("active_game_id"):
            if not self._step_active(rule, who, st, now, today, tz):
                return
            st = self.status(rid)

        if st.get("suppressed_day") == today:
            changes = {"last_action": "Paused for today — you stopped it"}
            if not st.get("active_game_id") and st.get("state") != "suppressed":
                changes["state"] = "suppressed"
            self._set_status(rid, now, **changes)
            return
        if not rule.get("enabled"):
            return
        if not in_window(rule, local):
            self._set_status(rid, now, last_action="Outside active hours")
            return
        if st.get("backoff_until", 0) > now:
            return
        picked = self._pick(rule, now)
        if picked:
            self._start_cast(rule, who, picked, now, replace=False)
        elif self._ticker_due(rule, now):
            self._show_ticker(rule, who, now)
        else:
            self._set_status(rid, now, last_action=self._next_action(rule, now))

    # -- the scoreboard

    def ticker_token(self, rid):
        """What's in the scoreboard's address (remux/ticker.py has the same rule): it stands in for a
        key, for that rule's scoreboard only, and never changes."""
        return hmac.new(self.access.secret, f"{TICKER}{rid}".encode(), hashlib.sha256).hexdigest()[:24]

    def ticker_rule(self, rid):
        """The rule a scoreboard is drawn for, or None: no such rule, or its key was taken away. Such a
        rule counts as gone: its links stop working, and nothing else would stop its scoreboard (a
        step does nothing for a key that's gone)."""
        with self.lock:
            rule = dict(self.rules.get(rid) or {})
        return rule if rule and self.access.user_by_id(rule.get("uid"), allow_anon=(self.auth_mode == "none")) else None

    def ticker_games(self, rule, now):
        """scoreboard() for a rule."""
        return scoreboard([g for lg in rule.get("leagues") or () for g in self.board.games(lg)], self.get_streams(),
                          self._fav_teams(rule["uid"]), now, self._tz(rule))

    def _ticker_due(self, rule, now):
        return bool(rule.get("ticker")) and self._ticker_wait.get(rule["id"], 0) <= now

    def _ticker_over(self, rule, st, local):
        """Why the scoreboard that's on should be stopped, or ""."""
        if not rule.get("enabled") or not rule.get("ticker"):
            return "Scoreboard switched off"
        if not in_window(rule, local):
            return "Outside active hours"
        return "" if st.get("ticker_tv_id") == rule["tv_id"] else "Scoreboard moving to the other TV"

    def _show_ticker(self, rule, who, now, restarted=False):
        """The scoreboard on a TV nobody's using. One that's off stays off: only a game turns a TV on.
        restarted: the cast server was, and the TV may still be playing the scoreboard by itself."""
        rid, gid = rule["id"], TICKER + rule["id"]
        try:
            status, tv = self._cast_request("/status?" + urllib.parse.urlencode({"device": rule["tv_id"], "probe": "1"}),
                                            who, timeout=20)
        except Exception as e:
            status, tv = type(e).__name__, {}
        app, anyway = tv.get("busy_app"), False
        if status != 200:
            self._set_status(rid, now, last_action=f"Couldn't ask the TV ({status})")
            return
        if tv.get("cast") and tv.get("source") == "auto" and tv.get("game_id") == gid:
            # Ours, put on just before this server went down: it's followed again.
            self._set_status(rid, now, state="casting", active_game_id=gid, active_game_label="Scoreboard",
                             active_started_at=now, active_cast_id=tv.get("cast_id"), ticker_tv_id=rule["tv_id"],
                             last_action="Casting Scoreboard")
            return
        if tv.get("standby"):
            self._set_status(rid, now, last_action="The TV is off")
            return
        if tv.get("busy"):
            anyway = restarted and not tv.get("cast") and app in CAST_PLAYERS
            if not anyway:
                self._set_status(rid, now, last_action=f"Skipped — TV busy ({app or tv.get('title') or 'in use'})")
                return
        self._start_cast(rule, who, {**self._ticker_pick(rule), "anyway": anyway}, now, replace=False)

    def _ticker_pick(self, rule):
        """The scoreboard as _start_cast takes a game."""
        origin = (rule.get("origin") or self.origin or DEFAULT_ORIGIN).rstrip("/")
        return {"gid": TICKER + rule["id"], "label": "Scoreboard", "reason": "until the next game", "stream_id": None,
                "src": f"{origin}/remux/ticker/{rule['id']}/{self.ticker_token(rule['id'])}/index.m3u8"}

    def _stop_ours(self, rule, who, st, now, why):
        """Stops what we put on (the scoreboard, or a game that's over), and only that: cast_id, for a
        cast put on since we looked. If that didn't work it's still ours, and asked again next time."""
        ticker = str(st.get("active_game_id") or "").startswith(TICKER)
        q = urllib.parse.urlencode({"device": (st.get("ticker_tv_id") if ticker else None) or rule["tv_id"], "op": "stop",
                                    "cast_id": st.get("active_cast_id") or ""})
        try:
            status, _ = self._cast_request(f"/control?{q}", who, timeout=20)
        except Exception as e:
            status = type(e).__name__
        if status == 200:
            self._set_status(rule["id"], now, **NOTHING_ON, last_action=why)
        else:
            self._set_status(rule["id"], now, last_action=f"Couldn't stop the {'scoreboard' if ticker else 'finished game'} ({status})")

    def _step_active(self, rule, who, st, now, today, tz):
        """Handle a tracked cast. True means our cast is gone (ended/None) and the idle
        path may pick a new game in the same tick."""
        rid = rule["id"]
        active_id = st["active_game_id"]
        ticker = active_id.startswith(TICKER)
        over = self._ticker_over(rule, st, dt.datetime.fromtimestamp(now, tz)) if ticker else ""
        tv_id = (st.get("ticker_tv_id") if ticker else None) or rule["tv_id"]
        backoff = {} if ticker else {"backoff_until": now + BACKOFF}  # a game never waits for the scoreboard's trouble
        q = urllib.parse.urlencode({"device": tv_id})
        try:
            status, data = self._cast_request(f"/status?{q}", who, timeout=10)
        except Exception as e:
            self._set_status(rid, now, **backoff, last_action=f"Cast status failed: {type(e).__name__}")
            return False
        if status == 404 and over:  # that TV is gone, and it wasn't to have the scoreboard any more
            self._set_status(rid, now, **NOTHING_ON, last_action=over)
            return True
        if status != 200:
            self._set_status(rid, now, **backoff, last_action=f"Cast status error (HTTP {status})")
            return False
        if not data.get("cast"):
            le = data.get("last_end") if isinstance(data.get("last_end"), dict) else {}
            reason = le.get("reason")
            started = st.get("active_started_at") or 0
            try:
                ended_at = float(le.get("at") or 0)
            except (TypeError, ValueError):
                ended_at = 0.0
            stop_day = ""
            if ended_at:
                try:
                    stop_day = dt.datetime.fromtimestamp(ended_at, tz).strftime("%Y-%m-%d")
                except (OverflowError, OSError, ValueError):
                    stop_day = ""
            if (reason == "user_stopped" and le.get("source") == "auto" and le.get("game_id") == active_id
                    and ended_at >= started - 1 and stop_day == today and not over):  # over: we stopped it
                self._set_status(rid, now, suppressed_day=today, active_game_id=None, active_game_label=None,
                                 active_started_at=None, active_cast_id=None, active_stream_id=None, state="suppressed",
                                 last_action="Paused for today — you stopped it")
                return False
            if reason == "replaced":
                self._set_status(rid, now, active_game_id=None, active_game_label=None, active_started_at=None,
                                 active_cast_id=None, active_stream_id=None, state="idle",
                                 last_action="Stopped — another cast took the TV")
                return False
            if ticker and reason in ("error", "asleep"):
                if not over:
                    self._ticker_wait[rid] = now + BACKOFF
                self._set_status(rid, now, **NOTHING_ON, last_action=f"Scoreboard stopped ({reason}) — will retry in 5 min")
                return True
            if reason == "error":
                game = self._find_game(active_id)
                if le.get("source") == "auto" and le.get("game_id") == active_id and game and game.get("st") == "post":
                    # Live channels that finished often end as "error": the game is over, so pick
                    # the next one now instead of backing off for five minutes.
                    self._set_status(rid, now, active_game_id=None, active_game_label=None,
                                     active_started_at=None, active_cast_id=None, active_stream_id=None,
                                     state="idle")
                    return True
                self._set_status(rid, now, active_game_id=None, active_game_label=None, active_started_at=None,
                                 active_cast_id=None, active_stream_id=None, state="idle", backoff_until=now + BACKOFF,
                                 last_action="Cast stopped (error) — will retry in 5 min")
                return False
            if reason == "asleep":
                self._set_status(rid, now, active_game_id=None, active_game_label=None, active_started_at=None,
                                 active_cast_id=None, active_stream_id=None, state="idle", backoff_until=now + BACKOFF,
                                 last_action="Cast stopped (asleep) — will retry in 5 min")
                return False
            # ended, or None after a cast restart: go idle and look for the next game now
            self._set_status(rid, now, active_game_id=None, active_game_label=None, active_started_at=None,
                             active_cast_id=None, active_stream_id=None, state="idle")
            if ticker and not le and not over:
                # A cast that ends always says how, so the cast server has restarted. It tells no TV to
                # stop, and a scoreboard would play on alone for good, looking like someone's app.
                self._show_ticker(rule, who, now, restarted=True)
                return False
            return True

        # The cast on the TV must be the one this rule started: another auto-cast may have
        # taken the TV since the last poll, and replacing that one would undo its choice.
        # /status has cast_id; a server from before it only says source and game_id.
        cid = st.get("active_cast_id")
        cid_cur = data.get("cast_id")
        ours = (data.get("source") == "auto" and data.get("game_id") == active_id
                and (not cid or cid_cur in (None, "") or cid_cur == cid))
        if not ours:
            self._set_status(rid, now, active_game_id=None, active_game_label=None, active_started_at=None,
                             active_cast_id=None, active_stream_id=None, state="idle",
                             last_action="Stopped — another cast took the TV")
            return False
        # Only a saved id matching /status proves this is the cast this rule started.
        # Without a saved id (or without one on /status) identity is unverifiable: hold the
        # game and poll for stops, but replacements use the plain if_idle guard so a busy TV
        # is skipped instead of replaced.
        verified = bool(cid and cid_cur and cid == cid_cur)

        local = dt.datetime.fromtimestamp(now, tz)
        can_auto = bool(rule.get("enabled")) and st.get("suppressed_day") != today
        if ticker:
            if over:
                self._stop_ours(rule, who, st, now, over)
            elif st.get("backoff_until", 0) <= now:
                picked = self._pick(rule, now)
                if picked:
                    self._start_cast(rule, who, picked, now, replace=verified)
            return False
        sim = active_id.startswith("sim:")  # a test cast isn't a game: keep tracking until stopped/replaced
        game = None if sim else self._find_game(active_id)
        if not sim and (not game or game.get("st") == "post"):
            # Over for a while, by the feed's word (one it only lost may still be on), and nobody has
            # queued anything after it: it's stopped, or it would hold a stream all night.
            done = False
            if game and verified and (data.get("n") or 1) <= 1:
                seen = self._over.get(rid)
                if not seen or seen[0] != cid:
                    seen = self._over[rid] = (cid, now)
                done = now - seen[1] >= OVER_FOR
            if done and not (can_auto and in_window(rule, local) and self._pick(rule, now)):
                self._stop_ours(rule, who, st, now, "Game over: stopped")
                return False
            if st.get("backoff_until", 0) > now or not can_auto:
                return False
            picked = self._pick(rule, now)
            if picked:
                if not in_window(rule, local):
                    self._set_status(rid, now, last_action="Outside active hours")
                    return False
                self._start_cast(rule, who, picked, now, replace=verified)
            elif game and verified and in_window(rule, local) and self._ticker_due(rule, now):
                # Only a game the feed says is over: one it lost for a moment is still being watched.
                self._start_cast(rule, who, self._ticker_pick(rule), now, replace=True)
            else:
                self._set_status(rid, now, last_action="Game ended — waiting for next game")
            return False
        self._over.pop(rid, None)
        favs = self._fav_teams(rule["uid"])
        if can_auto and (sim or not self._is_favorite(game, favs)) and st.get("backoff_until", 0) <= now:
            picked = self._pick(rule, now)
            if picked and picked["favorite"] and in_window(rule, local):
                self._start_cast(rule, who, picked, now, replace=verified)
                return False
        if sim:
            return False
        label = game_label(game)
        if label != st.get("active_game_label"):
            self._set_status(rid, now, active_game_label=label, last_action=f"Casting {label}")
        return False

    def _start_cast(self, rule, who, picked, now, replace, preserve_on_busy=False):
        rid = rule["id"]
        gid, label, reason = picked["gid"], picked["label"], picked["reason"]
        ticker = gid.startswith(TICKER)
        old_cid = self.status(rid).get("active_cast_id") if replace else None
        pass_val = ""
        if self.auth_mode != "none" and who.get("hash"):
            pass_val = self.access.play_pass(who)
        origin = (rule.get("origin") or self.origin or DEFAULT_ORIGIN).rstrip("/")
        raw_ids = picked.get("stream_ids") or [picked["stream_id"]]
        stream_ids = []
        for sid in raw_ids:
            if sid and sid not in stream_ids:
                stream_ids.append(sid)
        stream_ids = stream_ids[:MAX_STREAM_TRIES] or [picked["stream_id"]]
        # A game we're replacing gives its connection back; the scoreboard never had one. A test is
        # someone asking for it now.
        asks = not ticker and not gid.startswith("sim:") and (
            not replace or str(self.status(rid).get("active_game_id") or "").startswith(TICKER))
        err = ""
        for stream_id in stream_ids:
            if asks and self.no_room(stream_id):
                continue
            new_cid = "c_" + secrets.token_hex(8)
            src = picked.get("src") or f"{origin}/idx/play/live/{stream_id}" + (f"?p={pass_val}" if pass_val else "")
            params = {"device": rule["tv_id"], "if_idle": "1", "wake": "1", "source": "auto", "game_id": gid,
                      "cast_id": new_cid}
            if ticker:  # silent, and never turns a TV on
                del params["wake"]
                if picked.get("anyway"):
                    del params["if_idle"]
            elif rule.get("volume") is not None:
                params["volume"] = rule["volume"]
            if replace:
                params["replace_autocast"] = "1"
                if old_cid:
                    params["replace_cast_id"] = old_cid
            body = {"items": [{"src": src, "title": label, "live": True,
                               "ref": None if ticker else {"kind": "live", "id": stream_id, "title": label}}], "t": 0}
            try:
                status, data = self._cast_request(f"/play?{urllib.parse.urlencode(params)}", who,
                                                  method="POST", body=body, timeout=90)
            except Exception as e:
                if ticker:  # it may be on all the same: it's ours until the TV says otherwise
                    self._set_status(rid, now, state="casting", active_game_id=gid, active_game_label=label,
                                     active_started_at=now, active_cast_id=new_cid, active_stream_id=None,
                                     ticker_tv_id=rule["tv_id"], last_action=f"No answer from the TV: {type(e).__name__}")
                    return False
                self._set_status(rid, now, state="idle", backoff_until=now + BACKOFF,
                                 last_action=f"Could not start: {type(e).__name__}")
                return False
            if status == 200 and data.get("state") != "error":
                self._set_status(rid, now, **({"ticker_tv_id": rule["tv_id"]} if ticker else {}),
                                 state="casting", active_game_id=gid, active_game_label=label,
                                 active_started_at=now, active_cast_id=new_cid, active_stream_id=stream_id,
                                 backoff_until=0,
                                 last_action=f"Casting {label} ({reason})")
                return True
            if status == 409 and data.get("busy") is True:
                cur = self.status(rid)
                busy = f"Skipped — TV busy ({data.get('app') or data.get('title') or 'in use'})"
                if preserve_on_busy and not replace and cur.get("active_game_id"):
                    # The tracked cast may still be the one on the TV: keep it and let the next poll tell.
                    self._set_status(rid, now, last_action=busy)
                else:
                    changes = {"state": "idle", "last_action": busy}
                    if replace or cur.get("active_game_id"):
                        changes.update(active_game_id=None, active_game_label=None, active_started_at=None,
                                       active_cast_id=None, active_stream_id=None)
                    self._set_status(rid, now, **changes)
                return False
            err = data.get("error") or data.get("reason") or (data.get("state") if data.get("state") == "error" else "") \
                or f"HTTP {status}"
            if ticker:
                self._ticker_wait[rid] = now + BACKOFF
                self._set_status(rid, now, **NOTHING_ON, last_action=f"Could not start: {str(err)[:120]}")
                return False
            low = str(err).lower()
            if "converter" in low:
                # The converter (or its link to the provider) failed, not the TV: try the next channel.
                continue
            if status == 404 or any(x in low for x in ("did not wake", "couldn't reach", "couldn't connect",
                                                       "no such tv")):
                self._set_status(rid, now, state="idle", backoff_until=now + BACKOFF,
                                 last_action=f"Could not start: {str(err)[:120]}")
                return False
            # A channel that won't start: try the game's next matched channel.
        if not err:  # nothing was tried: every copy needs a connection that's in use, so no TV was touched
            self._set_status(rid, now, last_action=f"Waiting for a free stream for {label}")
            return False
        self._set_status(rid, now, state="idle", backoff_until=now + BACKOFF,
                         last_action=f"Could not start: {str(err)[:120]}")
        return False


def loop(autocast, log_once=None, log=None):
    """Dedicated daemon thread body: runs step() every 15 seconds, never letting a slow TV
    call block live sports refreshes."""
    while True:
        try:
            autocast.step()
        except Exception as e:
            if log_once:
                log_once("autocast", e)
            elif log:
                log(f"autocast: {type(e).__name__}: {e}")
        time.sleep(TICK)
