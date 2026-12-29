"""Scheduling and watching over server-side recordings (DVR).

The indexer owns what is scheduled to record and when it should stop: TV and guide airings
with a 2 minute pre-pad and 5 minute post-pad, and sports games whose end is read from the
sports feed (the remux sidecar records the channel and writes the HLS files). Every change
is kept in DATA_DIR/dvr.json so a restart can resume a recording still in its window or
finish one that ended while the server was down.

Stdlib only.
"""

import json
import math
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from access import atomic_write, load

TICK = 15
PRE_PAD = 120
POST_PAD = 300
GB = 1024 ** 3
# Nothing is deleted to make room: the drive is the limit. Under START_FREE a recording doesn't
# begin, and under STOP_FREE one being made ends there, while there's still room to finish it (and
# for everything else on that drive).
START_FREE = 5 * GB
STOP_FREE = 2 * GB
DISK_FULL = "The server's disk is full"
GAME_GRACE = 15 * 60  # s after kickoff to find a game's channel before giving up

# Leagues whose games aren't tracked on the sports feed's clock (or aren't on ESPN at all):
# they record for a generous fixed time instead.
CLOCK_ONLY_LEAGUES = frozenset({
    "motogp", "moto2", "moto3", "imsa", "wec", "fe", "wsbk", "f2", "f3", "f1a", "f1academy",
    "supercars", "smx", "boxing",
})
CLOCK_ONLY_DURATIONS = {
    "motogp": 3 * 3600, "moto2": 150 * 60, "moto3": 150 * 60, "imsa": 6 * 3600, "wec": 6 * 3600,
    "fe": 150 * 60, "wsbk": 3 * 3600, "f2": 3 * 3600, "f3": 3 * 3600, "f1a": 150 * 60,
    "f1academy": 150 * 60, "supercars": 4 * 3600, "smx": 4 * 3600, "boxing": 4 * 3600,
}
BASKETBALL = frozenset({"nba", "ncaab", "wnba", "ncaaw", "ncaavb"})
SOCCER = frozenset({"mls", "epl", "ucl", "laliga", "bund", "seriea", "ligamx"})
RACING = frozenset({"f1", "indycar", "nascar", "nascar2", "nascar3", "motogp", "moto2", "moto3",
                    "imsa", "wec", "fe", "wsbk", "f2", "f3", "f1a", "f1academy", "supercars", "smx"})
FIGHTS = frozenset({"ufc", "pfl"})


def hard_cap(league):
    """The longest any game of this sport may record, in seconds."""
    lg = str(league or "").lower()
    if lg in ("nfl", "ncaaf"):
        return int(5.5 * 3600)
    if lg == "mlb":
        return 6 * 3600
    if lg in BASKETBALL or lg in SOCCER or lg == "nhl":
        return int(4.5 * 3600)
    if lg in FIGHTS:
        return 6 * 3600
    if lg in RACING:
        return 5 * 3600
    return 5 * 3600


def min_length(league):
    """How long a game must have run before a 'post' from the board is trusted without having
    seen it live (guards against a postponed or stale game)."""
    lg = str(league or "").lower()
    if lg in ("nfl", "ncaaf", "mlb"):
        return 3 * 3600
    if lg in BASKETBALL or lg in SOCCER or lg == "nhl" or lg in FIGHTS:
        return 2 * 3600
    if lg in RACING:
        return 3600
    return 2 * 3600


def clock_only_duration(league):
    """A generous fixed length for a clock-only league, never past its hard cap."""
    lg = str(league or "").lower()
    return min(CLOCK_ONLY_DURATIONS.get(lg, 4 * 3600), hard_cap(lg))


class Dvr:
    """Scheduled and finished recordings, in DATA_DIR/dvr.json.

    Record: {id, uid, kind ("airing"|"game"), title, channel_id, channel, v, game_id, league,
             start, stop, pre_pad, post_pad, status ("scheduled"|"recording"|"done"|"empty"|
             "failed"), bytes, duration, growing, segments, keep, error, created, finished,
             saw_in, post_since, conn_checked, started_at, cut (ended early: the disk was full),
             start_pending, stop_pending, delete_pending (intents persisted before remux calls)}
    """

    def __init__(self, data_dir, access, board, auth_mode="key", remux_url="", port=9193,
                 max_bytes=None, keep_days=None, pre_pad=PRE_PAD, post_pad=POST_PAD,
                 get_streams=None, get_live=None, provider_conns=None, full=None, playlist=None,
                 internal_pass=None, http=None, log=None, now=None):
        self.data_dir = data_dir
        self.access = access
        self.board = board
        self.auth_mode = (auth_mode or "key").lower()
        self.remux_url = (remux_url or "").rstrip("/")
        self.port = int(port)
        self.pre_pad = int(pre_pad)
        self.post_pad = int(post_pad)
        self.max_bytes = int(max_bytes) if max_bytes else None  # None: no limit
        self.keep_days = keep_days or None                      # None: kept until someone deletes it
        self.get_streams = get_streams or (lambda: {})
        self.get_live = get_live or (lambda: [])
        self.provider_conns = provider_conns or (lambda fresh=False, src=None: {})
        self.full = full or (lambda n, kind=None: False)
        self.playlist = playlist or (lambda channel_id, v=None: (None, None))
        self.internal_pass = internal_pass if callable(internal_pass) else (lambda: internal_pass or "")
        self.http = http
        self.log = log or (lambda *a: None)
        self._time = now or time.time
        self.lock = threading.RLock()
        self.file = os.path.join(data_dir, "dvr.json")
        try:
            os.makedirs(data_dir, exist_ok=True)
        except OSError:
            pass
        saved = load(self.file, {})
        recs = saved.get("recordings") if isinstance(saved, dict) else None
        self.records = recs if isinstance(recs, dict) else {}
        self.used_bytes = 0
        self.free_bytes = None  # on the recordings' drive; None: not known
        self.remux = {}  # last /dvr/status recordings
        self.status_ok = False

    # -- files and helpers

    def _save(self):
        try:
            atomic_write(self.file, {"recordings": self.records})
            return True
        except OSError as e:
            self.log(f"dvr: couldn't save: {e}")
            return False

    def _persist_flag(self, rec, field, value):
        """Set an intent and require it on disk before any remux call; false when the save failed."""
        old = rec.get(field)
        rec[field] = value
        if self._save():
            return True
        rec[field] = old
        rec["error"] = "Couldn't save the recording"
        self.log(f"dvr {str(rec.get('id') or '')[:6]}: couldn't save the recording")
        return False

    def _channel_name(self, channel_id):
        for r in self.get_live() or []:
            if isinstance(r, dict) and r.get("id") == channel_id:
                return str(r.get("t") or channel_id)
        return str(channel_id)

    def _request(self, method, path, body=None, timeout=5):
        if self.http:
            return self.http(method, path, body)
        if not self.remux_url:
            return 0, {"error": "REMUX_URL isn't set"}
        headers = {}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(self.remux_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw, status = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        except Exception as e:
            return 0, {"error": type(e).__name__}
        try:
            out = json.loads(raw) if raw else {}
        except ValueError:
            out = {}
        return status, out if isinstance(out, dict) else {}

    def _start_at(self, rec):
        return float(rec.get("start") or 0) - int(rec.get("pre_pad", self.pre_pad))

    def _end_at(self, rec):
        """When this recording's window ends without asking the board: an airing's stop + post-pad,
        a clock-only league's fixed length, or an ESPN game's hard cap."""
        start = float(rec.get("start") or 0)
        if rec.get("kind") == "game":
            lg = str(rec.get("league") or "").lower()
            if lg in CLOCK_ONLY_LEAGUES:
                return start + clock_only_duration(lg)
            return start + hard_cap(lg)
        return float(rec.get("stop") or start) + int(rec.get("post_pad", self.post_pad))

    def _live_src(self, rec):
        uid = rec.get("uid")
        try:
            p = self.internal_pass(uid) or ""
        except TypeError:  # a test or older caller offering no-arg internal_pass
            p = self.internal_pass() or ""
        q = "p=" + urllib.parse.quote(str(p), safe="")
        if rec.get("v") is not None:
            q += "&v=" + urllib.parse.quote(str(rec["v"]), safe="")
        cid = urllib.parse.quote(str(rec.get("channel_id") or ""), safe="")
        return f"http://127.0.0.1:{self.port}/idx/play/live/{cid}?{q}"

    def _board_game(self, league, game_id):
        if not league or not game_id or not self.board:
            return None
        try:
            for g in self.board.games(league) or []:
                if isinstance(g, dict) and g.get("id") == game_id:
                    return g
        except Exception as e:
            self.log(f"dvr: board {league}: {type(e).__name__}: {e}")
        return None

    def _resolve_channel(self, rec, now):
        """A future game's channel from the streams matched at start time; once set it stays."""
        if rec.get("channel_id"):
            return True
        try:
            streams = self.get_streams() or {}
        except Exception as e:
            self.log(f"dvr: game streams: {type(e).__name__}: {e}")
            streams = {}
        rows = streams.get(rec.get("game_id")) if isinstance(streams, dict) else None
        if rows:
            cid = str(rows[0])
            rec["channel_id"] = cid
            rec["channel"] = self._channel_name(cid)
            rec["channel_locked"] = int(now)
            return True
        return False

    # -- remux status, quota and retention

    def _refresh_status(self, now):
        status, data = self._request("GET", "/dvr/status")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("recordings"), dict):
            self.status_ok = False
            return False
        self.status_ok = True
        self.used_bytes = int(data.get("used_bytes") or 0)
        self.free_bytes = data.get("free_bytes")
        self.remux = data["recordings"]
        dirty = False
        for rid, st in self.remux.items():
            rec = self.records.get(rid)
            if not rec or not isinstance(st, dict):
                continue
            b = int(st.get("bytes") or 0)
            d = float(st.get("duration") or 0)
            growing = bool(st.get("growing"))
            seg = int(st.get("segments") or 0)
            if rec.get("bytes") != b:
                rec["bytes"], dirty = b, True
            if abs(float(rec.get("duration") or 0) - d) > 1e-6:
                rec["duration"], dirty = d, True
            if bool(rec.get("growing")) != growing:
                rec["growing"], dirty = growing, True
            if rec.get("segments") != seg:
                rec["segments"], dirty = seg, True
            if st.get("error") and rec.get("error") != st["error"]:
                rec["error"], dirty = str(st["error"])[:200], True
            rs = st.get("status")
            if rec.get("status") == "scheduled" and rs in ("recording", "interrupted"):
                # A start whose reply was lost (or a restart mid-start): the recording exists.
                rec["status"], rec["growing"] = "recording", growing
                rec["started_at"] = rec.get("started_at") or int(now)
                rec["start_pending"] = None
                dirty = True
            elif rec.get("status") == "scheduled" and rs in ("done", "empty"):
                rec["status"], rec["growing"] = rs, False
                rec["finished"] = rec.get("finished") or int(min(now, self._end_at(rec)))
                rec["start_pending"] = None
                rec["stop_pending"] = None
                dirty = True
            elif rs in ("done", "empty") and rec.get("status") == "recording":
                rec["status"], rec["growing"] = rs, False
                rec["finished"] = rec.get("finished") or int(min(now, self._end_at(rec)))
                rec["start_pending"] = None
                rec["stop_pending"] = None
                dirty = True
        if dirty:
            self._save()
        return True

    def _try_delete(self, rec, now):
        was_listed = rec["id"] in self.remux
        was_starting = bool(rec.get("start_pending"))
        try:
            status, data = self._request("POST", "/dvr/delete", {"rec_id": rec["id"]}, timeout=45)
        except Exception as e:
            status, data = 0, {"error": type(e).__name__}
        if status == 200 and data.get("ok", True) is not False:
            if was_starting:
                # A timed-out start may still be landing in remux after this delete; check it
                # didn't appear, and keep the delete intent if it did.
                rec["start_pending"] = None
                if not self._refresh_status(now):
                    rec["error"] = "Couldn't confirm the recording stayed deleted"
                    self._save()
                    return False
                was_listed = False  # used_bytes is fresh from that status now
                if rec["id"] in self.remux:
                    rec["error"] = "The recording started while it was being deleted"
                    self._save()
                    return False
            if was_listed:
                self.used_bytes = max(0, self.used_bytes - int(rec.get("bytes") or 0))
            self.remux.pop(rec["id"], None)
            self.records.pop(rec["id"], None)
            self._save()
            return True
        rec["error"] = str(data.get("error") or f"couldn't delete ({status})")[:200]
        self._save()
        return False

    def _mark_delete(self, rec, now):
        if not self._persist_flag(rec, "delete_pending", rec.get("delete_pending") or int(now)):
            return False
        return self._try_delete(rec, now)

    def _finish_pending_delete(self, rec, now):
        """Keep the delete intent until remux's serialized delete acknowledges it."""
        return self._mark_delete(rec, now)

    def _prune(self, now):
        """What the owner asked for, if anything: DVR_KEEP_DAYS and DVR_MAX_GB, both off unless
        they're set, and neither touches a kept recording. Expired finished recordings go first, then the oldest unpinned finished ones until there's room. Only acts on a
        fresh status snapshot and keeps a record until remux confirms the files are gone. An
        ambiguous delete stops pruning until a fresh status tells us what is actually left."""
        if not self.status_ok:
            return False
        dirty = False
        keep_secs = float(self.keep_days or 0) * 86400
        for rec in list(self.records.values()) if keep_secs else []:
            if rec.get("keep") or rec.get("status") not in ("done", "empty", "failed"):
                continue
            base = rec.get("finished") or rec.get("stop") or rec.get("start") or rec.get("created")
            if base and now - float(base) > keep_secs:
                ok = self._mark_delete(rec, now)
                dirty = True
                if not ok:
                    self._refresh_status(now)
                    return dirty
        while self.max_bytes and self.used_bytes > self.max_bytes:
            cands = [r for r in self.records.values()
                     if not r.get("keep") and r.get("status") in ("done", "empty")]
            cands.sort(key=lambda r: (r.get("finished") or r.get("stop") or r.get("created") or 0, r.get("id") or ""))
            if not cands:
                break
            rec = cands[0]
            if rec.get("id") not in self.records:
                continue
            ok = self._mark_delete(rec, now)
            dirty = True
            if not ok:
                self._refresh_status(now)  # may have deleted despite the timeout; don't prune again on stale bytes
                return dirty
        return dirty

    def _quota_check(self, now):
        """True if there is room, False if over the cap, None if remux status is unavailable
        (usage unknown: callers must not prune or start against the old snapshot)."""
        if not self._refresh_status(now):
            return None
        self._prune(now)
        return not self.max_bytes or self.used_bytes <= self.max_bytes

    def _disk_full(self, floor):
        return self.free_bytes is not None and self.free_bytes < floor

    def _cut_short(self, rec, now):
        """The drive is nearly full: what's recorded so far is finished and kept."""
        rec["cut"] = True  # saved with the stop's intent
        self.log(f"dvr {rec['id'][:6]}: stopped, the disk is full")
        return self._stop_recording(rec, now)

    # -- starting and stopping

    def _start_recording(self, rec, now):
        q = self._quota_check(now)
        if q is None:
            return False  # usage unknown: defer until remux status can be read
        if not q:
            rec.update(status="failed", error="Disk cap reached", growing=False, finished=int(now))
            rec["start_pending"] = None
            self._save()
            return False
        if rec.get("status") == "recording":  # going on after a restart
            if self._disk_full(STOP_FREE):
                self._cut_short(rec, now)
                return False
        elif self._disk_full(START_FREE):
            rec.update(status="failed", error=DISK_FULL, growing=False, finished=int(now))
            rec["start_pending"] = None
            self._save()
            return False
        if rec.get("kind") == "game" and not rec.get("channel_id"):
            self._resolve_channel(rec, now)
        cid = rec.get("channel_id")
        if not cid:
            if rec.get("kind") == "game" and now < float(rec.get("start") or 0) + GAME_GRACE:
                return False  # still waiting for the stream to be matched
            rec.update(status="failed", error="No stream found for game", growing=False, finished=int(now))
            rec["start_pending"] = None
            self._save()
            return False
        src_obj, n = None, None
        try:
            src_obj, n = self.playlist(cid, rec.get("v"))
        except Exception as e:
            self.log(f"dvr: playlist for {cid}: {type(e).__name__}: {e}")
        if src_obj is not None and not rec.get("conn_checked"):
            try:
                self.provider_conns(fresh=True, src=src_obj)
            except Exception as e:
                self.log(f"dvr: connections: {type(e).__name__}: {e}")
            rec["conn_checked"] = True
            self._save()
        new = True
        if src_obj is not None and n is not None:
            try:
                self.provider_conns(fresh=False, src=src_obj)
                if self.full(n, "live"):
                    new = False
            except Exception as e:
                self.log(f"dvr: connections: {type(e).__name__}: {e}")
        stop_at = max(self._end_at(rec), float(now) + 1)
        if not self._persist_flag(rec, "start_pending", rec.get("start_pending") or int(now)):
            return False
        body = {"rec_id": rec["id"], "src": self._live_src(rec), "stop_at": stop_at, "new": new}
        try:
            status, data = self._request("POST", "/dvr/start", body, timeout=10)
        except Exception as e:
            status, data = 0, {"error": type(e).__name__}
        if status == 200 and data.get("ok"):
            rec.update(status="recording", growing=True, error=None,
                       started_at=rec.get("started_at") or int(now))
            rec["start_pending"] = None
            self._save()
            return True
        if status in (409, 429):
            rec["start_pending"] = None
            self._save()
            return False  # remux definitely didn't start: wait for the channel or a free slot
        if status in (0, 500, 502, 503, 504):
            return False  # ambiguous or transient: keep the start intent to reconcile next tick
        rec.update(status="failed", error=str(data.get("error") or f"HTTP {status}")[:200],
                   growing=False, finished=int(now))
        rec["start_pending"] = None
        self._save()
        return False

    def _stop_recording(self, rec, now):
        if not self._persist_flag(rec, "stop_pending", rec.get("stop_pending") or int(now)):
            return False
        try:
            status, data = self._request("POST", "/dvr/stop", {"rec_id": rec["id"]}, timeout=45)
        except Exception as e:
            status, data = 0, {"error": type(e).__name__}
        if status == 200 and data.get("ok", True) is not False:
            rec["bytes"] = int(data.get("bytes") or rec.get("bytes") or 0)
            rec["duration"] = float(data.get("duration") or rec.get("duration") or 0)
            st = data.get("status")
            rec["status"] = st if st in ("done", "empty") else ("done" if rec.get("bytes") else "empty")
            rec["growing"] = False
            rec["finished"] = int(min(now, self._end_at(rec)))
            rec["start_pending"] = None
            rec["stop_pending"] = None
            if rec["status"] == "done":
                rec["error"] = None
            self._save()
            return True
        rec["error"] = str(data.get("error") or f"couldn't stop ({status})")[:200]
        self._save()
        return False

    def _should_stop(self, rec, now):
        if now >= self._end_at(rec):
            return True
        if rec.get("kind") != "game":
            return False
        lg = str(rec.get("league") or "").lower()
        if lg in CLOCK_ONLY_LEAGUES:
            return now >= float(rec.get("start") or 0) + clock_only_duration(lg)
        game = self._board_game(lg, rec.get("game_id"))
        if not isinstance(game, dict):
            return False  # missing game or feed error: unknown, keep recording
        st = game.get("st")
        if st == "in":
            if not rec.get("saw_in"):
                rec["saw_in"] = True
                self._save()
            if rec.get("post_since"):
                rec["post_since"] = None
                self._save()
            return False
        if st == "post":
            guard = bool(rec.get("saw_in")) or (now - float(rec.get("start") or 0) >= min_length(lg))
            if not guard:
                if rec.get("post_since"):  # a premature post hasn't qualified yet: no pad running
                    rec["post_since"] = None
                    self._save()
                return False
            if not rec.get("post_since"):
                rec["post_since"] = int(now)
                self._save()
            return now >= float(rec["post_since"]) + int(rec.get("post_pad", self.post_pad))
        if rec.get("post_since"):
            rec["post_since"] = None
            self._save()
        return False

    # -- public API

    def _public(self, rec):
        keys = ("id", "uid", "kind", "title", "channel_id", "channel", "game_id", "league",
                "start", "stop", "status", "bytes", "duration", "growing", "segments", "keep",
                "error", "created", "finished", "cut")
        return {k: rec.get(k) for k in keys}

    def find(self, rec_id):
        with self.lock:
            rec = self.records.get(rec_id)
            return dict(rec) if rec else None

    def about(self, rec):
        if not isinstance(rec, dict):
            rec = self.find(rec) or {}
        return {"id": rec.get("id"), "title": rec.get("title") or "",
                "channel": rec.get("channel") or rec.get("channel_id") or "",
                "duration": round(float(rec.get("duration") or 0), 3),
                "growing": bool(rec.get("growing")), "status": rec.get("status")}

    def describe(self, who):
        uid = (who or {}).get("id")
        admin = (who or {}).get("role") == "admin"
        with self.lock:
            recs = [self._public(r) for r in self.records.values() if admin or r.get("uid") == uid]
            recs.sort(key=lambda r: (r.get("start") or 0, r.get("created") or 0))
            return {"recordings": recs, "used_bytes": self.used_bytes, "max_bytes": self.max_bytes,
                    "keep_days": self.keep_days, "free_bytes": self.free_bytes}

    def _owned(self, who, rid):
        rec = self.records.get(rid)
        if not rec:
            raise KeyError(rid)
        if (who or {}).get("role") != "admin" and rec.get("uid") != (who or {}).get("id"):
            raise PermissionError("not your recording")
        return rec

    def schedule(self, who, msg, now=None):
        now = self._time() if now is None else float(now)
        if self.access.expires_of(who):
            raise PermissionError("DVR needs a permanent key (not a guest or timed invite)")
        uid = who["id"]
        air = msg.get("air") if isinstance(msg.get("air"), dict) else {}
        game = msg.get("game") if isinstance(msg.get("game"), dict) else {}
        game_id = str(msg.get("game_id") or game.get("id") or "").strip() or None
        league = str(msg.get("league") or msg.get("lg") or game.get("league") or game.get("lg") or "").strip().lower()
        if game_id and not league:
            league = str(game_id).split(":")[0].lower()
        raw_start = msg.get("start", msg.get("t", air.get("start", game.get("t"))))
        if raw_start is None and game_id and league:
            g = self._board_game(league, game_id)
            if g:
                raw_start = g.get("t")
        try:
            start = float(raw_start)
        except (TypeError, ValueError):
            raise ValueError("start must be a time (epoch seconds)") from None
        if not math.isfinite(start) or start <= 0:
            raise ValueError("start must be a time (epoch seconds)")
        channel_raw = msg.get("channel_id")
        if channel_raw in (None, ""):
            channel_raw = msg.get("channel")
        channel_id = None if channel_raw in (None, "") else str(channel_raw).strip()
        v_raw = msg.get("v")
        v = None
        if v_raw not in (None, ""):
            try:
                v = int(v_raw)
            except (TypeError, ValueError):
                raise ValueError("v must be a number") from None
        title = str(msg.get("title") or air.get("title") or game.get("title") or "").strip()[:200]
        if game_id:
            if not league:
                raise ValueError("league is required for a game")
            kind, stop = "game", None
        else:
            if not channel_id:
                raise ValueError("channel_id is required")
            kind = "airing"
            try:
                stop = float(msg.get("stop", msg.get("end", air.get("stop"))))
            except (TypeError, ValueError):
                raise ValueError("stop must be a time (epoch seconds)") from None
            if not math.isfinite(stop) or stop <= start:
                raise ValueError("stop must be after start")
        channel = self._channel_name(channel_id) if channel_id else ""
        title = title or channel or "Recording"
        with self.lock:
            q = self._quota_check(now)
            if q is False:
                raise ValueError("Disk cap reached")
            if self._disk_full(START_FREE):
                raise ValueError(DISK_FULL)
            rec_id = secrets.token_hex(16)
            while rec_id in self.records:
                rec_id = secrets.token_hex(16)
            rec = {
                "id": rec_id, "uid": uid, "kind": kind, "title": title,
                "channel_id": channel_id, "channel": channel, "v": v,
                "game_id": game_id, "league": league or None,
                "start": start, "stop": stop, "pre_pad": self.pre_pad, "post_pad": self.post_pad,
                "status": "scheduled", "bytes": 0, "duration": 0.0, "growing": False, "segments": 0,
                "keep": False, "error": None, "created": int(now), "finished": None,
                "saw_in": False, "post_since": None, "conn_checked": False,
                "start_pending": None, "stop_pending": None, "delete_pending": None,
            }
            self.records[rec_id] = rec
            if not self._save():
                self.records.pop(rec_id, None)
                raise OSError("couldn't save the recording")
            return self._public(rec)

    def command(self, who, msg):
        if not isinstance(msg, dict):
            raise ValueError("bad request")
        op = str(msg.get("op") or "").strip().lower()
        now = self._time()
        if op == "schedule":
            if self.access.expires_of(who):
                raise PermissionError("DVR needs a permanent key (not a guest or timed invite)")
            pub = self.schedule(who, msg, now)
            return {"ok": True, "id": pub["id"], "recording": pub, **self.describe(who)}
        if self.access.expires_of(who):
            raise PermissionError("DVR needs a permanent key (not a guest or timed invite)")
        rid = str(msg.get("id") or msg.get("rec_id") or msg.get("recording_id") or "").strip()
        if not rid:
            raise ValueError("id is required")
        with self.lock:
            rec = self._owned(who, rid)
            if op == "stop":
                was_scheduled = rec.get("status") == "scheduled"
                if was_scheduled:
                    # Cancelling a schedule must still clean up a start whose reply was lost.
                    self._refresh_status(now)
                    ok = self._mark_delete(rec, now)
                    out = {"ok": bool(ok), **self.describe(who)}
                    if not ok:
                        out["error"] = rec.get("error")
                    return out
                if rec.get("status") == "recording":
                    ok = self._stop_recording(rec, now)
                    out = {"ok": bool(ok), **self.describe(who)}
                    if not ok:
                        out["error"] = rec.get("error")
                    return out
                return {"ok": True, **self.describe(who)}
            if op == "delete":
                self._refresh_status(now)
                ok = self._finish_pending_delete(rec, now) if rec.get("delete_pending") else self._mark_delete(rec, now)
                out = {"ok": bool(ok), **self.describe(who)}
                if not ok:
                    out["error"] = rec.get("error")
                return out
            if op == "keep":
                rec["keep"] = bool(msg.get("keep", True))
                self._save()
                return {"ok": True, **self.describe(who)}
        raise ValueError("unknown op")

    # -- the daemon

    def reconcile(self, now=None):
        """On startup: resume recordings still inside their window (same rec_id), and finish on
        disk any recording whose window ended while the server was down."""
        now = self._time() if now is None else float(now)
        if not self.access.env["dvr"]:
            return
        with self.lock:
            if not self._refresh_status(now):
                return  # status unknown: don't cancel or mark anything missed
            for rec in list(self.records.values()):
                rid = rec.get("id")
                if rid not in self.records:
                    continue
                if rec.get("delete_pending"):
                    self._finish_pending_delete(rec, now)
                    continue
                st = rec.get("status")
                rem = self.remux.get(rid) if isinstance(self.remux.get(rid), dict) else None
                if st == "recording":
                    if rec.get("stop_pending"):
                        self._stop_recording(rec, now)
                        continue
                    if rem and rem.get("status") in ("done", "empty"):
                        rec["status"] = rem["status"]
                        rec["growing"] = False
                        rec["finished"] = rec.get("finished") or int(min(now, self._end_at(rec)))
                        rec["stop_pending"] = rec["start_pending"] = None
                        self._save()
                        continue
                    if now >= self._end_at(rec):
                        self._stop_recording(rec, now)
                        continue
                    if now < self._start_at(rec):
                        rec["status"], rec["growing"] = "scheduled", False
                        self._save()
                        continue
                    if rec.get("kind") == "game" and not rec.get("channel_id"):
                        if not self._resolve_channel(rec, now):
                            if now >= float(rec.get("start") or 0) + GAME_GRACE:
                                rec.update(status="failed", error="No stream found for game",
                                           growing=False, finished=int(now))
                                rec["start_pending"] = None
                                self._save()
                            continue
                    self._start_recording(rec, now)
                elif st == "scheduled":
                    if not self.access.on_for("dvr", rec.get("uid")):
                        continue  # switched off for everyone but the owner; one already recording finishes
                    if now >= self._end_at(rec):
                        # Status was fresh and showed no remux state for this ID: never started.
                        rec.update(status="failed", error="Missed", growing=False, finished=int(now))
                        rec["start_pending"] = None
                        self._save()
                    elif now >= self._start_at(rec):
                        if rec.get("kind") == "game" and not rec.get("channel_id"):
                            if not self._resolve_channel(rec, now):
                                if now >= float(rec.get("start") or 0) + GAME_GRACE:
                                    rec.update(status="failed", error="No stream found for game",
                                               growing=False, finished=int(now))
                                    rec["start_pending"] = None
                                    self._save()
                                continue
                        self._start_recording(rec, now)
            self._prune(now)

    def step(self, now=None):
        now = self._time() if now is None else float(now)
        if not self.access.env["dvr"]:
            return
        with self.lock:
            self._refresh_status(now)
            if self.status_ok:
                self._prune(now)
            recs = sorted(list(self.records.values()),
                          key=lambda r: (r.get("start") or 0, r.get("created") or 0, r.get("id") or ""))
            for rec in recs:
                if rec.get("id") not in self.records:
                    continue
                if rec.get("delete_pending"):
                    self._finish_pending_delete(rec, now)
                    continue
                st = rec.get("status")
                if st == "scheduled":
                    if not self.access.on_for("dvr", rec.get("uid")):
                        continue
                    if now < self._start_at(rec):
                        continue
                    if not self.status_ok:
                        continue  # remux state/usage unknown: don't start or mark missed
                    if now >= self._end_at(rec):
                        rec.update(status="failed", error="Missed", growing=False, finished=int(now))
                        rec["start_pending"] = None
                        self._save()
                        continue
                    if rec.get("kind") == "game" and not rec.get("channel_id"):
                        if self._resolve_channel(rec, now):
                            self._save()
                        elif now >= float(rec.get("start") or 0) + GAME_GRACE:
                            rec.update(status="failed", error="No stream found for game",
                                       growing=False, finished=int(now))
                            rec["start_pending"] = None
                            self._save()
                            continue
                        else:
                            continue
                    self._start_recording(rec, now)
                elif st == "recording":
                    if rec.get("stop_pending"):
                        self._stop_recording(rec, now)
                        continue
                    if self._should_stop(rec, now):
                        self._stop_recording(rec, now)
                        continue
                    if not self.status_ok:
                        continue  # unknown remux state: never resume on a stale snapshot
                    if self._disk_full(STOP_FREE):
                        self._cut_short(rec, now)
                        continue
                    rem = self.remux.get(rec["id"]) if isinstance(self.remux.get(rec["id"]), dict) else None
                    if rem is None or rem.get("status") == "interrupted":
                        if self._start_at(rec) <= now < self._end_at(rec):
                            self._start_recording(rec, now)


def loop(dvr, log_once=None, log=None):
    """Daemon thread body: reconciles once, then runs step() every 15 seconds."""
    try:
        dvr.reconcile()
    except Exception as e:
        if log_once:
            log_once("dvr reconcile", e)
        elif log:
            log(f"dvr reconcile: {type(e).__name__}: {e}")
    while True:
        try:
            dvr.step()
        except Exception as e:
            if log_once:
                log_once("dvr", e)
            elif log:
                log(f"dvr: {type(e).__name__}: {e}")
        time.sleep(TICK)
