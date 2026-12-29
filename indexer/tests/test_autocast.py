"""Auto Cast: the pure competitiveness scorer, the rule/state machine against a fake cast
server, and the /idx/prefs teams, /idx/sports/teams and /idx/autocast HTTP endpoints."""

import base64
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import access  # noqa: E402
import autocast  # noqa: E402
import prefs  # noqa: E402
import server  # noqa: E402

APP, ADMIN = "shared-key-for-tests", "admin-key-for-tests"
# 2026-12-25 03:00 UTC = 2026-12-24 21:00 in Chicago (UTC-6)
NOW = int(dt.datetime(2026, 12, 25, 3, 0, tzinfo=dt.timezone.utc).timestamp())


def team(abbr, score=None, **extra):
    t = {"id": abbr, "abbr": abbr, "name": abbr + " Team"}
    if score is not None:
        t["score"] = str(score)
    t.update(extra)
    return t


def game(gid, st="in", d="", sa=None, sh=None, a="AWY", h="HOM", t=None, **extra):
    g = {"id": gid, "lg": gid.split(":")[0], "st": st, "d": d, "a": team(a, sa), "h": team(h, sh)}
    if t is not None:
        g["t"] = t
    g.update(extra)
    return g


class FakeBoard:
    def __init__(self):
        self.by_league, self.kinds, self.labels, self.parts = {}, {}, {}, {}

    def set(self, lg, games=(), kind="team", label=None):
        self.by_league[lg] = list(games)
        self.kinds[lg] = kind
        self.labels[lg] = label or lg.upper()

    def leagues(self):
        return list(self.by_league)

    def games(self, lg):
        return self.by_league.get(lg, [])

    def kind(self, lg):
        return self.kinds.get(lg)

    def label(self, lg):
        return self.labels.get(lg) or lg.upper()


class FakeCast:
    """A tiny cast server: records every request and answers what the test queues.
    It models T1's cast identity: /play stores cast_id/source/game_id, /status reports it,
    and replace_autocast=1 only replaces an auto cast whose cast_id matches replace_cast_id."""

    def __init__(self):
        self.calls, self.status, self.play_responses, self.mac_responses = [], {}, [], []
        self.started, self.control_responses, self.now = {}, [], NOW
        outer = self

        def current(dev):
            if dev in outer.status:
                return outer.status[dev]
            return outer.started.get(dev) or {"cast": False, "last_end": None}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _handle(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                body = json.loads(raw) if raw else None
                parts = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(parts.query)
                outer.calls.append({"method": method, "path": parts.path, "q": q, "body": body,
                                    "headers": dict(self.headers)})
                code, out = None, None
                if parts.path == "/status":
                    code, out = 200, current((q.get("device") or [""])[0])
                elif parts.path == "/play":
                    dev = (q.get("device") or [""])[0]
                    if q.get("if_idle") == ["1"]:
                        cur = current(dev)
                        if cur.get("cast"):
                            replace = q.get("replace_autocast") == ["1"]
                            want = (q.get("replace_cast_id") or [None])[0]
                            ok = (replace and cur.get("source") == "auto"
                                  and (cur.get("cast_id") in (None, "") or cur.get("cast_id") == want))
                            if not ok:
                                code, out = 409, {"busy": True, "reason": "slayarr_casting",
                                                  "title": cur.get("title", "")}
                    if code is None:
                        code, out = outer.play_responses.pop(0) if outer.play_responses else (200, {"state": "playing"})
                    if code == 200 and out.get("state") != "error":
                        outer.status.pop(dev, None)
                        outer.started[dev] = {
                            "cast": True, "state": out.get("state") or "playing",
                            "source": (q.get("source") or ["manual"])[0],
                            "game_id": (q.get("game_id") or [None])[0],
                            "cast_id": (q.get("cast_id") or [None])[0],
                            "title": out.get("title", ""),
                        }
                elif parts.path == "/control":  # as the real one: a stop asked for here is "user_stopped" too
                    code, out = outer.control_responses.pop(0) if outer.control_responses else (200, {"state": "idle"})
                    dev = (q.get("device") or [""])[0]
                    cur = current(dev)
                    if q.get("cast_id", [cur.get("cast_id")]) != [cur.get("cast_id")]:
                        code, out = 409, {"error": "that cast isn't on it"}
                    if code == 200 and q.get("op") == ["stop"] and cur.get("cast"):
                        outer.status.pop(dev, None)
                        outer.started[dev] = {"cast": False, "last_end": {
                            "reason": "user_stopped", "source": cur.get("source"), "game_id": cur.get("game_id"), "at": outer.now}}
                elif parts.path == "/device_mac":
                    code, out = outer.mac_responses.pop(0) if outer.mac_responses else (200, {"mac": (body or {}).get("mac")})
                else:
                    code, out = 404, {"error": "not found"}
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def plays(self):
        return [c for c in self.calls if c["path"] == "/play"]

    def stops(self):
        return [c["q"]["device"][0] for c in self.calls if c["path"] == "/control" and c["q"]["op"] == ["stop"]]

    def current(self, dev="tv1"):
        return self.status[dev] if dev in self.status else self.started.get(dev) or {"cast": False, "last_end": None}


class Scoring(unittest.TestCase):
    def test_favorite_beats_closer_non_favorite(self):
        fav = game("nhl:1", "in", "1st 10:00", 0, 3, a="DAL", h="EDM")
        close = game("nhl:2", "in", "OT", 2, 2, a="TOR", h="BOS")
        sf, rf, ff = autocast.score_game(fav, ["nhl:DAL"], NOW)
        sn, rn, fn = autocast.score_game(close, ["nhl:DAL"], NOW)
        self.assertTrue(ff and not fn)
        self.assertEqual(rf, "Favorite team (DAL)")
        self.assertGreater(sf, sn)
        best, sid, reason, is_fav, ranked = autocast.pick_game([fav, close], {"nhl:1": ["a"], "nhl:2": ["b"]},
                                                              ["nhl"], ["nhl:DAL"], NOW)
        self.assertEqual((best["id"], sid, is_fav, ranked[0]["id"]), ("nhl:1", "a", True, "nhl:1"))

    def test_one_goal_third_beats_three_goal_first(self):
        close = game("nhl:1", "in", "3rd 10:00", 1, 0, a="TOR", h="BOS")
        blowout = game("nhl:2", "in", "1st 10:00", 3, 0, a="CGY", h="EDM")
        s1, r1, _ = autocast.score_game(close, [], NOW)
        s2, _, _ = autocast.score_game(blowout, [], NOW)
        self.assertEqual(r1, "1-goal game in 3rd")
        self.assertGreater(s1, s2)

    def test_ot_beats_regulation_and_reasons(self):
        ot = game("nhl:1", "in", "OT", 2, 2, a="TOR", h="BOS")
        reg = game("nhl:2", "in", "2nd 15:00", 1, 1, a="CGY", h="EDM")
        s1, r1, _ = autocast.score_game(ot, [], NOW)
        s2, r2, _ = autocast.score_game(reg, [], NOW)
        self.assertEqual(r1, "OT tied 2-2")
        self.assertEqual(r2, "Tied 1-1 in 2nd")
        self.assertGreater(s1, s2)
        for d, label, is_ot, is_final in [("2OT", "2OT", True, False), ("SO", "SO", True, False), ("Top 9th", "9th", False, True),
                                          ("Q4 2:00", "4th", False, True), ("2nd 45'", "2nd", False, True), ("???", None, False, False)]:
            got = autocast.parse_period(d, "mlb" if "9th" in d else "nhl" if "OT" in d else "nba" if "Q4" in d else "soccer")
            self.assertEqual((got[0], got[2], got[3]), (label, is_ot, is_final), d)

    def test_tied_tiebreak_by_pregame_moneyline(self):
        even = game("nhl:1", "pre", t=NOW + 60, a="TOR", h="BOS", ml=["-110", "+100"])
        lopsided = game("nhl:2", "pre", t=NOW + 60, a="CGY", h="EDM", ml=["-500", "+400"])
        s1, r1, _ = autocast.score_game(even, [], NOW)
        s2, r2, _ = autocast.score_game(lopsided, [], NOW)
        self.assertEqual(r1, "Close pregame matchup (52%)")
        self.assertGreater(s1, s2)
        self.assertIn("83%", r2)

    def test_pre_lead_minutes_cutoff_and_post_excluded(self):
        self.assertIsNotNone(autocast.score_game(game("nhl:1", "pre", t=NOW + 5 * 60, a="TOR", h="BOS"), [], NOW, 5))
        self.assertIsNotNone(autocast.score_game(game("nhl:1", "pre", t=NOW + 300, a="TOR", h="BOS"), [], NOW, 5))
        self.assertIsNone(autocast.score_game(game("nhl:1", "pre", t=NOW + 301, a="TOR", h="BOS"), [], NOW, 5))
        self.assertIsNone(autocast.score_game(game("nhl:1", "pre", t=NOW - 1, a="TOR", h="BOS"), [], NOW, 5))
        self.assertIsNone(autocast.score_game(game("nhl:1", "post", "Final", 2, 1, a="TOR", h="BOS"), [], NOW, 5))

    def test_non_team_and_missing_score_ignored(self):
        self.assertIsNone(autocast.score_game({"id": "f1:1", "lg": "f1", "st": "in", "r": {"ev": "GP"}}, [], NOW))
        self.assertIsNone(autocast.score_game({"id": "ufc:1", "lg": "ufc", "st": "in", "a": {"name": "A"}, "h": {"name": "B"}}, [], NOW))
        self.assertIsNone(autocast.score_game(game("nhl:1", "in", "1st", None, 0, a="TOR", h="BOS"), [], NOW))

    def test_pick_filters_leagues_and_streams(self):
        a = game("nhl:1", "in", "1st", 1, 1, a="TOR", h="BOS")
        b = game("nfl:2", "in", "4th", 14, 14, a="DAL", h="PHI")
        c = game("nhl:3", "in", "OT", 2, 2, a="CGY", h="EDM")
        best, sid, reason, fav, ranked = autocast.pick_game([a, b, c], {"nhl:1": ["r1"], "nfl:2": ["r2"]}, ["nhl"], [], NOW)
        self.assertEqual((best["id"], sid), ("nhl:1", "r1"))
        self.assertEqual([x["id"] for x in ranked], ["nhl:1"], "no stream for nhl:3 and nfl isn't chosen")

    def test_window_including_overnight(self):
        r = {"window_start": "18:00", "window_end": "02:00"}
        at = lambda h, m=0: dt.datetime(2026, 12, 25, h, m, tzinfo=dt.timezone.utc)
        self.assertTrue(autocast.in_window(r, at(23)))
        self.assertTrue(autocast.in_window(r, at(1, 30)))
        self.assertFalse(autocast.in_window(r, at(12)))
        self.assertFalse(autocast.in_window(r, at(2)))
        self.assertTrue(autocast.in_window({"window_start": "", "window_end": ""}, at(12)))


class Engine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cast = FakeCast()
        self.access = access.Access(self.tmp, app_key="app-key-for-tests-123", environ={})
        self.who = self.access.who("app-key-for-tests-123")
        self.board = FakeBoard()
        self.streams = {}
        self.prefs = prefs.Prefs(os.path.join(self.tmp, "prefs.json"))
        self.logs = []
        self.ac = autocast.AutoCast(self.tmp, self.access, self.board, self.cast.url, auth_mode="key",
                                    event_tz="America/New_York", prefs=self.prefs, origin="http://192.168.1.50:8080",
                                    get_streams=lambda: self.streams, log=lambda *a: self.logs.append(a))

    def tearDown(self):
        self.cast.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_rule(self, **kw):
        rule = {"tv_id": "tv1", "tv_name": "Living Room TV", "leagues": ["nhl"], "window_start": "",
                "window_end": "", "tz": "America/Chicago", "lead_minutes": 5, "enabled": True}
        rule.update(kw)
        return self.ac.save_rule(self.who, rule, "http://192.168.1.50:8080")

    def status(self, rid):
        return next(r["status"] for r in self.ac.describe(self.who)["rules"] if r["id"] == rid)

    def spare(self):
        """A separate engine + fake cast for a sub-case that starts from a clean state."""
        tmp = tempfile.mkdtemp()
        cast = FakeCast()
        acc = access.Access(tmp, app_key="app-key-for-tests-123", environ={})
        who = acc.who("app-key-for-tests-123")
        board = FakeBoard()
        streams = {}
        pf = prefs.Prefs(os.path.join(tmp, "prefs.json"))
        ac = autocast.AutoCast(tmp, acc, board, cast.url, auth_mode="key", prefs=pf,
                               get_streams=lambda: streams, log=lambda *a: None)

        def done():
            cast.close()
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(done)
        return types.SimpleNamespace(ac=ac, cast=cast, access=acc, who=who, board=board, streams=streams, prefs=pf)

    @staticmethod
    def save_on(e, **kw):
        rule = {"tv_id": "tv1", "tv_name": "TV", "leagues": ["nhl"], "window_start": "", "window_end": "",
                "tz": "America/Chicago", "lead_minutes": 5, "enabled": True}
        rule.update(kw)
        return e.ac.save_rule(e.who, rule, "http://192.168.1.50:8080")["id"]

    def test_starts_cast_with_minted_oat_token_and_holds(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS", t=NOW - 900)])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        self.assertEqual(self.logs, [])
        plays = self.cast.plays()
        self.assertEqual(len(plays), 1)
        p = plays[0]
        self.assertEqual((p["method"], p["q"]["device"], p["q"]["if_idle"], p["q"]["wake"], p["q"]["source"], p["q"]["game_id"]),
                         ("POST", ["tv1"], ["1"], ["1"], ["auto"], ["nhl:1"]))
        self.assertNotIn("replace_autocast", p["q"])
        self.assertTrue(p["q"]["cast_id"][0].startswith("c_"))
        self.assertNotIn("replace_cast_id", p["q"])
        token = p["headers"].get("X-Key")
        self.assertTrue(token.startswith("oat."), token)
        self.assertTrue(self.access.who_oauth(token, resource="http://127.0.0.1/cast"))
        item = p["body"]["items"][0]
        self.assertEqual((item["title"], item["live"], item["ref"]),
                         ("TOR @ BOS · 1-1 2nd", True, {"kind": "live", "id": "row1", "title": "TOR @ BOS · 1-1 2nd"}))
        self.assertTrue(item["src"].startswith("http://192.168.1.50:8080/idx/play/live/row1?p="))
        self.assertEqual(self.access.pass_state(item["src"].split("?p=")[1])[1], "ok")
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], st["active_game_label"], st["updated_at"]),
                         ("casting", "nhl:1", "TOR @ BOS · 1-1 2nd", NOW))
        self.assertEqual(st["active_cast_id"], p["q"]["cast_id"][0])
        self.assertIn("Casting TOR @ BOS · 1-1 2nd", st["last_action"])
        with open(os.path.join(self.tmp, "autocast_state.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved[rid]["state"], "casting")
        self.assertEqual(saved[rid]["active_cast_id"], p["q"]["cast_id"][0])
        # Still live on the TV: no second play, and the state file isn't rewritten every tick.
        with open(os.path.join(self.tmp, "autocast_state.json")) as f:
            before = f.read()
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 1)
        with open(os.path.join(self.tmp, "autocast_state.json")) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.status(rid)["updated_at"], NOW)

    def test_skips_busy_without_suppressing_and_tries_again(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(409, {"busy": True, "reason": "external_app", "app": "Netflix"}), (200, {"state": "playing"})]
        self.ac.step(NOW)
        st = self.status(rid)
        self.assertEqual((st["state"], st["suppressed_day"], st["backoff_until"]), ("idle", None, 0))
        self.assertEqual(st["last_action"], "Skipped — TV busy (Netflix)")
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 2)
        self.assertEqual(self.status(rid)["state"], "casting")

    def test_backs_off_on_error_state_and_non_busy_409(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "error", "error": "no video"})]
        self.ac.step(NOW)
        st = self.status(rid)
        self.assertEqual((st["state"], st["backoff_until"]), ("idle", NOW + 300))
        self.assertIn("no video", st["last_action"])
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 1, "backoff holds before retrying")
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 301)
        self.assertEqual(len(self.cast.plays()), 2)
        self.assertEqual(self.status(rid)["state"], "casting")

    def test_stream_fallback_tries_next_matched_channel_with_fresh_cast_id(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1", "row2"]
        self.cast.play_responses = [
            (200, {"state": "error", "error": "the converter said: could not read the source"}),
            (200, {"state": "playing"}),
        ]
        self.ac.step(NOW)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 2)
        self.assertEqual(plays[0]["body"]["items"][0]["ref"]["id"], "row1")
        self.assertEqual(plays[1]["body"]["items"][0]["ref"]["id"], "row2")
        self.assertNotEqual(plays[0]["q"]["cast_id"][0], plays[1]["q"]["cast_id"][0])
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], st["active_cast_id"], st["active_stream_id"],
                          st["backoff_until"]),
                         ("casting", "nhl:1", plays[1]["q"]["cast_id"][0], "row2", 0))
        with open(os.path.join(self.tmp, "autocast_state.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved[rid]["active_stream_id"], "row2")

    def test_stream_fallback_continues_on_converter_reach_error(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1", "row2"]
        self.cast.play_responses = [
            (200, {"state": "error", "error": "couldn't reach the converter: timed out"}),
            (200, {"state": "playing"}),
        ]
        self.ac.step(NOW)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 2)
        self.assertEqual(plays[1]["body"]["items"][0]["ref"]["id"], "row2")
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_stream_id"], st["backoff_until"]), ("casting", "row2", 0))

    def test_stream_fallback_stops_immediately_when_tv_busy(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1", "row2"]
        self.cast.play_responses = [(409, {"busy": True, "reason": "external_app", "app": "Netflix"}),
                                    (200, {"state": "playing"})]
        self.ac.step(NOW)
        self.assertEqual(len(self.cast.plays()), 1)
        st = self.status(rid)
        self.assertEqual((st["state"], st["last_action"], st["backoff_until"]),
                         ("idle", "Skipped — TV busy (Netflix)", 0))

    def test_stream_fallback_stops_immediately_on_tv_unreachable(self):
        for resp in ((200, {"state": "error", "error": "TV did not wake"}),
                     (404, {"error": "no such TV"})):
            with self.subTest(resp=resp):
                e = self.spare()
                rid = self.save_on(e)
                e.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
                e.streams["nhl:1"] = ["row1", "row2"]
                e.cast.play_responses = [resp, (200, {"state": "playing"})]
                e.ac.step(NOW)
                self.assertEqual(len(e.cast.plays()), 1)
                st = e.ac.status(rid)
                self.assertEqual((st["state"], st["backoff_until"]), ("idle", NOW + 300))
                self.assertIn("Could not start:", st["last_action"])

    def test_stream_fallback_caps_at_four_attempts_then_backs_off(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1", "row2", "row3", "row4", "row5"]
        err = (200, {"state": "error", "error": "the converter said: could not read the source"})
        self.cast.play_responses = [err, err, err, err, (200, {"state": "playing"})]
        self.ac.step(NOW)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 4)
        self.assertEqual([p["body"]["items"][0]["ref"]["id"] for p in plays], ["row1", "row2", "row3", "row4"])
        st = self.status(rid)
        self.assertEqual((st["state"], st["backoff_until"]), ("idle", NOW + 300))
        self.assertIn("could not read the source", st["last_action"])

    def test_non_busy_409_backs_off(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(409, {"error": "fixed volume"})]
        self.ac.step(NOW)
        st = self.status(rid)
        self.assertEqual((st["state"], st["backoff_until"], st["suppressed_day"]), ("idle", NOW + 300, None))
        self.assertIn("fixed volume", st["last_action"])

    def test_holds_game_while_live_updates_label_and_preempts_for_favorite(self):
        rid = self.add_rule()["id"]
        g1 = game("nhl:1", "in", "1st 5:00", 1, 1, a="TOR", h="BOS")
        self.board.set("nhl", [g1])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        old_cast_id = self.cast.current("tv1")["cast_id"]
        # A closer non-favorite game appears: stay put.
        self.board.set("nhl", [g1, game("nhl:2", "in", "OT", 2, 2, a="CGY", h="EDM")])
        self.streams["nhl:2"] = ["row2"]
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 1)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:1")
        # Score changes: label updates without a new cast.
        self.board.by_league["nhl"][0] = game("nhl:1", "in", "2nd 12:00", 2, 1, a="TOR", h="BOS")
        self.ac.step(NOW + 30)
        self.assertEqual(len(self.cast.plays()), 1)
        self.assertEqual(self.status(rid)["active_game_label"], "TOR @ BOS · 2-1 2nd")
        # A favorite team's game starts: preempt with replace_autocast=1.
        self.prefs.set_teams("app", ["nhl:DAL"])
        fav = game("nhl:3", "pre", t=NOW + 30 + 120, a="DAL", h="EDM")
        self.board.by_league["nhl"].append(fav)
        self.streams["nhl:3"] = ["row3"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 40)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 2)
        self.assertEqual((plays[1]["q"]["game_id"], plays[1]["q"].get("replace_autocast"),
                          plays[1]["q"].get("replace_cast_id")), (["nhl:3"], ["1"], [old_cast_id]))
        self.assertNotEqual(plays[1]["q"]["cast_id"][0], old_cast_id)
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], st["active_cast_id"]),
                         ("casting", "nhl:3", plays[1]["q"]["cast_id"][0]))

    def test_stays_ready_across_post_gap_and_advances_with_replace(self):
        rid = self.add_rule()["id"]
        g1 = game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")
        self.board.set("nhl", [g1])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        old_cast_id = self.cast.current("tv1")["cast_id"]
        self.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 1)
        st = self.status(rid)
        self.assertEqual((st["active_game_id"], st["last_action"]), ("nhl:1", "Game ended — waiting for next game"))
        # Ten minutes later the next game is within the 5-minute lead window: advance, replacing our own cast.
        g2 = game("nhl:2", "pre", t=NOW + 360, a="CGY", h="EDM")
        self.board.by_league["nhl"].append(g2)
        self.streams["nhl:2"] = ["row2"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 15 + 240)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 2)
        self.assertEqual((plays[1]["q"]["game_id"], plays[1]["q"].get("replace_autocast"),
                          plays[1]["q"].get("replace_cast_id")), (["nhl:2"], ["1"], [old_cast_id]))
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")

    def finished(self, e=None, **kw):
        """A rule whose game is on the TV and then over: (engine, rule id)."""
        e = e or self.spare()
        rid = self.save_on(e, **kw)
        e.board.set("nhl", [game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")])
        e.streams["nhl:1"] = ["row1"]
        e.ac.step(NOW)
        e.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
        e.ac.step(NOW + 15)
        return e, rid

    def test_a_finished_game_is_stopped_after_a_while_without_pausing_the_day(self):
        e, rid = self.finished()
        cid = e.cast.current("tv1")["cast_id"]
        e.ac.step(NOW + 600)
        self.assertEqual(e.cast.stops(), [], "people see the end of it")
        e.ac.step(NOW + 615)
        self.assertEqual([c["q"]["cast_id"] for c in e.cast.calls if c["path"] == "/control"], [[cid]])
        st = e.ac.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], st["suppressed_day"], st["last_action"]),
                         ("idle", None, None, "Game over: stopped"))
        e.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
        e.streams["nhl:2"] = ["row2"]
        e.ac.step(NOW + 630)
        self.assertEqual(e.ac.status(rid)["active_game_id"], "nhl:2", "tonight's next game still comes on")

    def test_a_finished_game_stays_when_the_feed_lost_it_or_something_is_queued(self):
        e, rid = self.finished()
        e.board.set("nhl", [])
        e.ac.step(NOW + 700)
        self.assertEqual((e.cast.stops(), e.ac.status(rid)["active_game_id"]), ([], "nhl:1"))
        e, rid = self.finished()
        e.cast.current("tv1")["n"] = 2
        e.ac.step(NOW + 700)
        self.assertEqual((e.cast.stops(), e.ac.status(rid)["active_game_id"]), ([], "nhl:1"))

    def test_a_finished_game_is_stopped_when_its_hours_are_over(self):
        e, rid = self.finished(window_start="18:00", window_end="21:05")  # NOW is 21:00 there
        e.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
        e.streams["nhl:2"] = ["row2"]
        e.ac.step(NOW + 700)
        self.assertEqual((len(e.cast.stops()), len(e.cast.plays())), (1, 1))

    def test_waits_for_a_free_stream_and_starts_when_there_is_one(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1", "row2"]
        full = {"row1", "row2"}
        self.ac.no_room = lambda ch: ch in full
        self.ac.step(NOW)
        st = self.status(rid)
        self.assertEqual((self.cast.plays(), st["last_action"], st["backoff_until"]),
                         ([], "Waiting for a free stream for TOR @ BOS · 1-1 2nd", 0))
        full.discard("row2")  # another playlist has room: that copy
        self.ac.step(NOW + 15)
        self.assertEqual(self.status(rid)["active_stream_id"], "row2")
        # The next game takes the finished one's place, and its connection: nothing to wait for.
        full.update(("row2", "row3"))
        self.board.by_league["nhl"] = [game("nhl:1", "post", "Final", 3, 1), game("nhl:2", "in", "1st", 0, 0)]
        self.streams["nhl:2"] = ["row3"]
        self.ac.step(NOW + 30)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")

    def test_a_scoreboard_stays_while_a_game_waits_for_a_free_stream(self):
        rid = self.add_rule(ticker=True)["id"]
        self.ac.step(NOW)
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.ac.no_room = lambda ch: True
        self.ac.step(NOW + 15)
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], len(self.cast.plays())), ("casting", "ticker:" + rid, 1))

    def test_the_next_game_says_its_day_when_it_isnt_today(self):
        rid = self.add_rule()["id"]  # NOW is Thursday Dec 24, 21:00 in Chicago
        for ahead, says in ((3600, "10:00 PM"), (86400, "Fri 9:00 PM"), (4 * 86400, "Mon 9:00 PM"), (8 * 86400, "Jan 1, 9:00 PM")):
            self.board.set("nhl", [game("nhl:1", "pre", t=NOW + ahead)])
            self.ac.step(NOW)
            self.assertTrue(self.status(rid)["last_action"].endswith(f"game ({says})"), self.status(rid)["last_action"])

    def test_user_stopped_suppresses_for_rule_local_day_not_utc(self):
        rid = self.add_rule(tz="America/Chicago")["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "nhl:1", "at": NOW + 5}}
        self.ac.step(NOW + 10)
        st = self.status(rid)
        self.assertEqual((st["state"], st["suppressed_day"], st["active_game_id"]), ("suppressed", "2026-12-24", None))
        self.assertNotEqual(st["suppressed_day"], "2026-12-25", "Chicago is still on Dec 24 at 03:10 UTC")
        self.assertEqual(st["last_action"], "Paused for today — you stopped it")
        # Many ticks later the same local day: no new cast.
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 600)
        self.assertEqual(len(self.cast.plays()), 1)
        # After local midnight (06:00 UTC in Chicago): suppression clears and it casts again.
        midnight_plus = int(dt.datetime(2026, 12, 25, 6, 5, tzinfo=dt.timezone.utc).timestamp())
        self.ac.step(midnight_plus)
        self.assertEqual(len(self.cast.plays()), 2)
        st = self.status(rid)
        self.assertIsNone(st["suppressed_day"])
        self.assertEqual(st["state"], "casting")

    def test_resume_clears_suppression_and_stale_last_end_is_ignored(self):
        rid = self.add_rule(tz="America/Chicago")["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "nhl:1", "at": NOW + 5}}
        self.ac.step(NOW + 10)
        self.assertEqual(self.status(rid)["state"], "suppressed")
        out = self.ac.command(self.who, {"op": "resume", "id": rid}, "")
        self.assertEqual((out["rules"][0]["status"]["suppressed_day"], out["rules"][0]["status"]["state"]), (None, "idle"))
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 20)
        self.assertEqual(len(self.cast.plays()), 2)
        self.assertEqual(self.status(rid)["state"], "casting")
        # A stale user_stopped last_end (older than this cast) is ignored: it casts again.
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "nhl:1", "at": NOW - 100}}
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 30)
        self.assertEqual(len(self.cast.plays()), 3)
        st = self.status(rid)
        self.assertIsNone(st["suppressed_day"])
        self.assertEqual((st["state"], st["active_started_at"]), ("casting", NOW + 30))

    def test_replaced_error_asleep_and_none_disappearance(self):
        for reason, expect_backoff, same_tick_play in (("replaced", 0, False), ("error", 300, False),
                                                       ("asleep", 300, False), (None, 0, True)):
            with self.subTest(reason=reason):
                # Fresh engine per case.
                tmp = tempfile.mkdtemp()
                try:
                    cast = FakeCast()
                    acc = access.Access(tmp, app_key="app-key-for-tests-123", environ={})
                    who = acc.who("app-key-for-tests-123")
                    board = FakeBoard()
                    board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
                    streams = {"nhl:1": ["row1"]}
                    pf = prefs.Prefs(os.path.join(tmp, "prefs.json"))
                    ac = autocast.AutoCast(tmp, acc, board, cast.url, auth_mode="key", prefs=pf,
                                           get_streams=lambda: streams, log=lambda *a: None)
                    rid = ac.save_rule(who, {"tv_id": "tv1", "tv_name": "TV", "leagues": ["nhl"], "tz": "America/Chicago"},
                                       "http://x")["id"]
                    cast.play_responses = [(200, {"state": "playing"})]
                    ac.step(NOW)
                    self.assertEqual(len(cast.plays()), 1)
                    cast.status["tv1"] = {"cast": False, "last_end": ({"reason": reason, "source": "auto", "game_id": "nhl:1"} if reason else None)}
                    cast.play_responses = [(200, {"state": "playing"})]
                    ac.step(NOW + 15)
                    st = ac.status(rid)
                    self.assertEqual(st["active_game_id"], "nhl:1" if same_tick_play else None)
                    self.assertEqual(st["state"], "casting" if same_tick_play else "idle")
                    self.assertEqual(len(cast.plays()), 2 if same_tick_play else 1)
                    backoff = (st["backoff_until"] - (NOW + 15)) if st["backoff_until"] else 0
                    self.assertEqual(backoff, expect_backoff)
                    if reason == "error":
                        self.assertIn("error", st["last_action"])
                    if reason == "replaced":
                        self.assertIn("another cast", st["last_action"])
                finally:
                    cast.close()
                    shutil.rmtree(tmp, ignore_errors=True)

    def test_basic_auth_header_and_window_skips(self):
        tmp = tempfile.mkdtemp()
        try:
            cast = FakeCast()
            acc = access.Access(tmp, basic=["alice:secret123"], environ={})
            who = acc.who_basic("alice:secret123")
            board = FakeBoard()
            board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
            streams = {"nhl:1": ["row1"]}
            ac = autocast.AutoCast(tmp, acc, board, cast.url, auth_mode="basic", basic_auth={"alice:secret123"},
                                   prefs=prefs.Prefs(os.path.join(tmp, "prefs.json")),
                                   get_streams=lambda: streams, log=lambda *a: None)
            rid = ac.save_rule(who, {"tv_id": "tv1", "tv_name": "TV", "leagues": ["nhl"], "tz": "America/Chicago",
                                     "window_start": "09:00", "window_end": "23:30"}, "http://x")["id"]
            # 03:00 UTC is 21:00 the day before in Chicago: inside 09:00-23:30.
            ac.step(NOW)
            self.assertEqual(len(cast.plays()), 1)
            self.assertEqual(cast.plays()[0]["headers"].get("Authorization"),
                             "Basic " + base64.b64encode(b"alice:secret123").decode())
            # 14:00 UTC is 08:00 in Chicago: outside the window.
            early = int(dt.datetime(2026, 12, 25, 14, 0, tzinfo=dt.timezone.utc).timestamp())
            ac.status  # state remains casting; clear active to test the idle window check
            ac._set_status(rid, early, active_game_id=None, active_game_label=None, active_started_at=None, state="idle")
            ac.step(early)
            self.assertEqual(len(cast.plays()), 1)
            self.assertEqual(ac.status(rid)["last_action"], "Outside active hours")
        finally:
            cast.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_another_casts_takeover_is_not_treated_as_ours(self):
        """Another auto-cast takes the TV between polls: the stale rule must not replace it."""
        for other in ({"game_id": "nhl:9", "cast_id": "c_other"}, {"game_id": "nhl:1", "cast_id": "c_other"}):
            with self.subTest(other=other):
                e = self.spare()
                rid = self.save_on(e)
                e.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
                e.streams["nhl:1"] = ["row1"]
                e.cast.play_responses = [(200, {"state": "playing"})]
                e.ac.step(NOW)
                self.assertEqual(len(e.cast.plays()), 1)
                e.cast.status["tv1"] = {"cast": True, "state": "playing", "source": "auto",
                                        "title": "Other cast", **other}
                e.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 2, 1, a="TOR", h="BOS")
                e.board.by_league["nhl"].append(game("nhl:2", "in", "2nd 1:00", 1, 1, a="CGY", h="EDM"))
                e.streams["nhl:2"] = ["row2"]
                e.cast.play_responses = [(200, {"state": "playing"})]
                e.ac.step(NOW + 15)
                st = e.ac.status(rid)
                self.assertEqual(len(e.cast.plays()), 1, "never replace a cast this rule didn't start")
                self.assertIsNone(st["active_game_id"])
                self.assertIsNone(st["active_cast_id"])
                self.assertEqual(st["state"], "idle")
                self.assertIn("another cast", st["last_action"])
                self.assertIsNone(st["suppressed_day"])

    def test_identity_falls_back_to_game_and_source_without_cast_id(self):
        """A cast server from before cast_id only says source and game_id."""
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        self.cast.status["tv1"] = {"cast": True, "state": "playing", "source": "auto", "game_id": "nhl:1"}
        self.ac.step(NOW + 15)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:1")
        self.cast.status["tv1"] = {"cast": True, "state": "playing", "source": "manual", "game_id": "nhl:1"}
        self.ac.step(NOW + 30)
        self.assertIsNone(self.status(rid)["active_game_id"])
        self.assertIn("another cast", self.status(rid)["last_action"])

    def test_same_game_takeover_without_cast_id_is_skipped_not_replaced(self):
        """Without cast_id on /status identity can't be verified: replacements use plain if_idle=1,
        so another rule's cast of the SAME game is skipped as busy, never replaced."""
        for mode in ("post", "favorite"):
            with self.subTest(mode=mode):
                e = self.spare()
                rid = self.save_on(e)
                if mode == "favorite":
                    e.prefs.set_teams("app", ["nhl:DAL"])
                e.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
                e.streams["nhl:1"] = ["row1"]
                e.cast.play_responses = [(200, {"state": "playing"})]
                e.ac.step(NOW)
                old_cast_id = e.cast.current("tv1")["cast_id"]
                # Another rule's cast of the same game took the TV, without a cast_id on /status.
                e.cast.status["tv1"] = {"cast": True, "state": "playing", "source": "auto",
                                        "game_id": "nhl:1", "title": "Other rule's cast"}
                if mode == "post":
                    e.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
                    e.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
                else:
                    e.board.by_league["nhl"].append(game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM"))
                e.streams["nhl:2"] = ["row2"]
                e.cast.play_responses = [(200, {"state": "playing"})]
                e.ac.step(NOW + 15)
                plays = e.cast.plays()
                self.assertEqual(len(plays), 2)
                q = plays[1]["q"]
                self.assertEqual(q["if_idle"], ["1"])
                self.assertNotIn("replace_autocast", q)
                self.assertNotIn("replace_cast_id", q)
                self.assertEqual(q["game_id"], ["nhl:2"])
                self.assertNotEqual(q["cast_id"][0], old_cast_id)
                st = e.ac.status(rid)
                self.assertEqual((st["state"], st["active_game_id"], st["active_cast_id"]), ("idle", None, None))
                self.assertEqual(st["last_action"], "Skipped — TV busy (Other rule's cast)")
                self.assertIsNone(st["suppressed_day"])
                self.assertEqual(e.cast.current("tv1")["title"], "Other rule's cast")

    def test_no_saved_cast_id_never_adopts_or_replaces_another_casts_same_game(self):
        """A tracked rule with no saved active_cast_id must not adopt /status's cast_id; with
        another rule's id for the same game, both replacement paths use plain if_idle=1."""
        for mode in ("post", "favorite"):
            with self.subTest(mode=mode):
                e = self.spare()
                rid = self.save_on(e)
                if mode == "favorite":
                    e.prefs.set_teams("app", ["nhl:DAL"])
                e.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
                e.streams["nhl:1"] = ["row1"]
                e.cast.play_responses = [(200, {"state": "playing"})]
                e.ac.step(NOW)
                old_cast_id = e.cast.current("tv1")["cast_id"]
                # The tracked rule lost its saved cast id (e.g. state from before cast_id).
                e.ac._set_status(rid, NOW + 1, active_cast_id=None)
                e.cast.status["tv1"] = {"cast": True, "state": "playing", "source": "auto",
                                        "game_id": "nhl:1", "cast_id": "c_other",
                                        "title": "Other rule's cast"}
                # While the game is still live it holds and does not adopt c_other.
                e.ac.step(NOW + 15)
                st = e.ac.status(rid)
                self.assertEqual((st["state"], st["active_game_id"], st["active_cast_id"]),
                                 ("casting", "nhl:1", None))
                self.assertEqual(len(e.cast.plays()), 1)
                if mode == "post":
                    e.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
                    e.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
                else:
                    e.board.by_league["nhl"].append(game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM"))
                e.streams["nhl:2"] = ["row2"]
                e.cast.play_responses = [(200, {"state": "playing"})]
                e.ac.step(NOW + 30)
                plays = e.cast.plays()
                self.assertEqual(len(plays), 2)
                q = plays[1]["q"]
                self.assertEqual(q["if_idle"], ["1"])
                self.assertNotIn("replace_autocast", q)
                self.assertNotIn("replace_cast_id", q)
                self.assertEqual(q["game_id"], ["nhl:2"])
                self.assertNotEqual(q["cast_id"][0], old_cast_id)
                st = e.ac.status(rid)
                self.assertEqual((st["state"], st["active_game_id"], st["active_cast_id"]), ("idle", None, None))
                self.assertEqual(st["last_action"], "Skipped — TV busy (Other rule's cast)")
                self.assertIsNone(st["suppressed_day"])
                self.assertEqual(e.cast.current("tv1")["title"], "Other rule's cast")

    def test_error_on_finished_game_picks_next_without_backoff(self):
        rid = self.add_rule()["id"]
        self.board.set("nhl", [game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        # The channel finished: the feed marks it post and T1 ends the cast as "error".
        self.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
        self.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
        self.streams["nhl:2"] = ["row2"]
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "error", "source": "auto",
                                                               "game_id": "nhl:1", "at": NOW + 5}}
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW + 10)
        st = self.status(rid)
        self.assertEqual(len(self.cast.plays()), 2)
        self.assertEqual((st["state"], st["active_game_id"], st["backoff_until"]), ("casting", "nhl:2", 0))
        # A non-matching error while the game is post still backs off.
        e = self.spare()
        rid2 = self.save_on(e)
        e.board.set("nhl", [game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")])
        e.streams["nhl:1"] = ["row1"]
        e.cast.play_responses = [(200, {"state": "playing"})]
        e.ac.step(NOW)
        e.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
        e.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
        e.streams["nhl:2"] = ["row2"]
        e.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "error", "source": "auto",
                                                            "game_id": "nhl:999", "at": NOW + 5}}
        e.cast.play_responses = [(200, {"state": "playing"})]
        e.ac.step(NOW + 10)
        st = e.ac.status(rid2)
        self.assertEqual((len(e.cast.plays()), st["backoff_until"], st["active_game_id"]),
                         (1, NOW + 10 + 300, None))

    def test_post_advance_waits_for_active_hours_but_stop_is_still_seen(self):
        rid = self.add_rule(window_start="09:00", window_end="23:30")["id"]
        start = int(dt.datetime(2026, 12, 24, 23, 0, tzinfo=ZoneInfo("America/Chicago")).timestamp())
        late = start + 45 * 60  # 23:45 local
        morning = int(dt.datetime(2026, 12, 25, 9, 5, tzinfo=ZoneInfo("America/Chicago")).timestamp())
        self.board.set("nhl", [game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(start)
        old_cast_id = self.cast.current("tv1")["cast_id"]
        self.board.by_league["nhl"][0] = game("nhl:1", "post", "Final", 3, 1, a="TOR", h="BOS")
        self.board.by_league["nhl"].append(game("nhl:2", "in", "1st", 0, 0, a="CGY", h="EDM"))
        self.streams["nhl:2"] = ["row2"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(late)
        st = self.status(rid)
        self.assertEqual(len(self.cast.plays()), 1, "no new game outside active hours")
        self.assertEqual((st["active_game_id"], st["last_action"]), ("nhl:1", "Outside active hours"))
        # Next morning the window is open: advance, replacing our own cast.
        self.ac.step(morning)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 2)
        self.assertEqual((plays[1]["q"]["game_id"], plays[1]["q"].get("replace_autocast"),
                          plays[1]["q"].get("replace_cast_id")), (["nhl:2"], ["1"], [old_cast_id]))
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")
        # A stop outside hours is still polled and suppresses today.
        e = self.spare()
        rid2 = self.save_on(e, window_start="09:00", window_end="23:30")
        e.board.set("nhl", [game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")])
        e.streams["nhl:1"] = ["row1"]
        e.cast.play_responses = [(200, {"state": "playing"})]
        e.ac.step(start)
        e.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                            "game_id": "nhl:1", "at": late - 60}}
        e.ac.step(late)
        st = e.ac.status(rid2)
        self.assertEqual((st["state"], st["suppressed_day"]), ("suppressed", "2026-12-24"))

    def test_rule_volume_validation_and_passed_to_play(self):
        for raw, want in ((40, 40), ("40", 40), ("", None), (None, None)):
            rid = self.add_rule(volume=raw)["id"]
            rule = next(r for r in self.ac.describe(self.who)["rules"] if r["id"] == rid)
            self.assertEqual(rule["volume"], want)
        for bad in (101, -1, "abc", 40.5, True):
            with self.assertRaises(ValueError):
                self.add_rule(volume=bad)
        rule = self.add_rule(volume=40)
        with open(os.path.join(self.tmp, "autocast.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved["rules"][rule["id"]]["volume"], 40)
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(NOW)
        self.assertEqual(self.cast.plays()[0]["q"]["volume"], ["40"])
        # Without a volume set, /play isn't asked to change it.
        e = self.spare()
        self.save_on(e)
        e.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        e.streams["nhl:1"] = ["row1"]
        e.cast.play_responses = [(200, {"state": "playing"})]
        e.ac.step(NOW)
        self.assertNotIn("volume", e.cast.plays()[0]["q"])

    def test_rule_city_default_trim_max_and_kept_when_omitted(self):
        self.assertEqual(self.add_rule()["city"], "")
        r = self.add_rule(city="  Des Moines, IA  ")
        self.assertEqual(r["city"], "Des Moines, IA")
        with open(os.path.join(self.tmp, "autocast.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved["rules"][r["id"]]["city"], "Des Moines, IA")
        self.assertEqual(next(x for x in self.ac.describe(self.who)["rules"] if x["id"] == r["id"])["city"],
                         "Des Moines, IA")
        # A page from before the field existed doesn't wipe a saved city.
        again = self.add_rule(id=r["id"], tv_name="New name")
        self.assertEqual(again["city"], "Des Moines, IA")
        long_city = "x" * 100
        self.assertEqual(self.add_rule(city=long_city)["city"], "x" * 80)
        self.assertEqual(self.add_rule(city=None)["city"], "")

    def state_live(self, live, streams=None):
        """Set server.STATE for a test cast, restoring it afterwards."""
        old_live, old_streams = server.STATE.rows.get("live"), server.STATE.game_streams

        def restore():
            if old_live is None:
                server.STATE.rows.pop("live", None)
            else:
                server.STATE.rows["live"] = old_live
            server.STATE.game_streams = old_streams
        self.addCleanup(restore)
        server.STATE.rows["live"] = live
        server.STATE.game_streams = streams

    def test_test_cast_runs_with_no_game_empty_hours_and_disabled_rule(self):
        self.state_live([{"id": "rowA", "t": "Random Movie"}, {"id": "rowB", "t": "ESPN HD"}])
        rid = self.add_rule(volume=40, window_start="09:00", window_end="10:00", enabled=False)["id"]
        self.ac._set_status(rid, NOW, backoff_until=NOW + 300)
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        self.assertTrue(out["ok"])
        self.assertEqual((out["result"], out["channel"], out["status"]["state"], out["status"]["active_game_id"],
                          out["status"]["backoff_until"]), ("casting", "ESPN HD", "casting", "sim:test", 0))
        self.assertEqual(out["status"]["active_game_label"], "Test cast (ESPN HD)")
        p = self.cast.plays()[0]
        self.assertEqual((p["q"]["game_id"], p["q"]["if_idle"], p["q"]["wake"], p["q"]["source"], p["q"]["volume"]),
                         (["sim:test"], ["1"], ["1"], ["auto"], ["40"]))
        item = p["body"]["items"][0]
        self.assertEqual((item["title"], item["live"], item["ref"]),
                         ("Test cast (ESPN HD)", True, {"kind": "live", "id": "rowB", "title": "Test cast (ESPN HD)"}))
        # An explicit stream_id wins; omitting id uses the first rule, and a busy TV is reported as busy.
        self.cast.started.pop("tv1", None)
        self.cast.play_responses = [(200, {"state": "playing"})]
        out = self.ac.command(self.who, {"op": "test", "stream_id": "rowA"})
        self.assertEqual((out["result"], out["channel"]), ("casting", "Random Movie"))
        self.assertEqual(self.cast.plays()[-1]["q"]["game_id"], ["sim:test"])
        out = self.ac.command(self.who, {"op": "test"})  # the TV is casting now: if_idle makes it busy
        self.assertEqual(out["result"], "busy")
        self.assertIn("TV busy", out["status"]["last_action"])
        self.assertEqual((out["status"]["state"], out["status"]["active_game_id"]), ("casting", "sim:test"))
        self.assertEqual(len(self.cast.plays()), 3)  # the busy try is a /play call too

    def test_busy_test_cast_keeps_owning_its_playing_cast(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule()["id"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        cid = out["status"]["active_cast_id"]
        started = out["status"]["active_started_at"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        self.assertEqual(out["result"], "busy")
        self.assertEqual((out["status"]["state"], out["status"]["active_game_id"], out["status"]["active_cast_id"]),
                         ("casting", "sim:test", cid))
        # The kept ownership lets the next poll see a favorite game and preempt it.
        self.prefs.set_teams("app", ["nhl:DAL"])
        self.board.set("nhl", [game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM")])
        self.streams["nhl:2"] = ["row2"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(started + 15)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 3)
        self.assertEqual((plays[-1]["q"]["game_id"], plays[-1]["q"].get("replace_autocast"),
                          plays[-1]["q"].get("replace_cast_id")), (["nhl:2"], ["1"], [cid]))
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")

    def test_busy_test_cast_still_sees_a_remote_stop(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule(tz="America/Chicago")["id"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        started = out["status"]["active_started_at"]
        self.ac.command(self.who, {"op": "test", "id": rid})  # busy; must not erase ownership
        stop_at = started + 1
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "sim:test", "at": stop_at}}
        self.ac.step(stop_at)
        st = self.status(rid)
        self.assertEqual((st["state"], st["suppressed_day"], st["active_game_id"]),
                         ("suppressed", dt.datetime.fromtimestamp(stop_at, ZoneInfo("America/Chicago")).strftime("%Y-%m-%d"), None))

    def test_disabled_rule_test_cast_is_polled_and_never_auto_starts(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule(enabled=False, tz="America/Chicago")["id"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        self.assertEqual(out["result"], "casting")
        started = out["status"]["active_started_at"]
        self.ac.step(started + 15)
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], len(self.cast.plays())), ("casting", "sim:test", 1))
        # A favorite game doesn't preempt a disabled rule's test cast.
        self.prefs.set_teams("app", ["nhl:DAL"])
        self.board.set("nhl", [game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM")])
        self.streams["nhl:2"] = ["row2"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(started + 30)
        self.assertEqual((len(self.cast.plays()), self.status(rid)["active_game_id"]), (1, "sim:test"))
        stop_at = started + 1
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "sim:test", "at": stop_at}}
        self.ac.step(stop_at)
        st = self.status(rid)
        self.assertEqual((st["state"], st["suppressed_day"], st["active_game_id"]),
                         ("suppressed", dt.datetime.fromtimestamp(stop_at, ZoneInfo("America/Chicago")).strftime("%Y-%m-%d"), None))

    def test_disabled_rule_test_cast_cleanup_clears_and_stays_idle(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule(enabled=False)["id"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        started = out["status"]["active_started_at"]
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["rowgame"]
        self.cast.status["tv1"] = {"cast": False, "last_end": None}
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(started + 15)
        st = self.status(rid)
        self.assertEqual((st["active_game_id"], st["state"], len(self.cast.plays())), (None, "idle", 1))

    def test_same_day_suppressed_rule_test_cast_is_polled_but_not_auto(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule(tz="America/Chicago")["id"]
        now = int(time.time())
        today = dt.datetime.fromtimestamp(now, ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
        self.ac._set_status(rid, now, state="suppressed", suppressed_day=today,
                           last_action="Paused for today — you stopped it")
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        self.assertEqual((out["result"], out["status"]["suppressed_day"]), ("casting", today))
        started = out["status"]["active_started_at"]
        self.ac.step(started + 15)
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_id"], st["suppressed_day"], len(self.cast.plays())),
                         ("casting", "sim:test", today, 1))
        # A favorite game doesn't preempt while suppressed today.
        self.prefs.set_teams("app", ["nhl:DAL"])
        self.board.set("nhl", [game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM")])
        self.streams["nhl:2"] = ["row2"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(started + 30)
        self.assertEqual((len(self.cast.plays()), self.status(rid)["active_game_id"]), (1, "sim:test"))
        # A remote stop is recognized, keeping today's suppression.
        stop_at = started + 1
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "sim:test", "at": stop_at}}
        self.ac.step(stop_at)
        st = self.status(rid)
        self.assertEqual((st["state"], st["suppressed_day"], st["active_game_id"]), ("suppressed", today, None))

    def test_test_cast_stays_tracked_and_favorite_preempts(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule()["id"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        self.assertEqual(out["result"], "casting")
        started = out["status"]["active_started_at"]
        old_cast_id = self.cast.current("tv1")["cast_id"]
        for i in (1, 2):
            t = started + 15 * i
            self.ac.step(t)
            st = self.status(rid)
            self.assertEqual((st["state"], st["active_game_id"], st["active_game_label"],
                              st["last_action"].startswith("Casting Test cast ("), len(self.cast.plays())),
                             ("casting", "sim:test", "Test cast (ESPN HD)", True, 1))
        self.prefs.set_teams("app", ["nhl:DAL"])
        self.board.set("nhl", [game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM")])
        self.streams["nhl:2"] = ["row2"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(started + 40)
        plays = self.cast.plays()
        self.assertEqual(len(plays), 2)
        self.assertEqual((plays[1]["q"]["game_id"], plays[1]["q"].get("replace_autocast"),
                          plays[1]["q"].get("replace_cast_id")), (["nhl:2"], ["1"], [old_cast_id]))
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")

    def test_test_cast_stopped_at_tv_suppresses_for_today(self):
        self.state_live([{"id": "row1", "t": "ESPN HD"}])
        rid = self.add_rule(tz="America/Chicago")["id"]
        out = self.ac.command(self.who, {"op": "test", "id": rid})
        started = out["status"]["active_started_at"]
        stop_at = started + 1
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "sim:test", "at": stop_at}}
        self.ac.step(stop_at)
        st = self.status(rid)
        self.assertEqual((st["state"], st["suppressed_day"], st["active_game_id"]),
                         ("suppressed", dt.datetime.fromtimestamp(stop_at, ZoneInfo("America/Chicago")).strftime("%Y-%m-%d"), None))
        self.assertEqual(st["last_action"], "Paused for today — you stopped it")
        self.ac.step(stop_at + 30)
        self.assertEqual(len(self.cast.plays()), 1, "no new cast after a stop today")

    def test_favorite_preemption_waits_for_active_hours(self):
        rid = self.add_rule(window_start="09:00", window_end="23:30")["id"]
        start = int(dt.datetime(2026, 12, 24, 23, 0, tzinfo=ZoneInfo("America/Chicago")).timestamp())
        late = start + 45 * 60  # 23:45 local
        morning = int(dt.datetime(2026, 12, 25, 9, 5, tzinfo=ZoneInfo("America/Chicago")).timestamp())
        self.prefs.set_teams("app", ["nhl:DAL"])
        self.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(start)
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.board.by_league["nhl"].append(game("nhl:2", "in", "1st 2:00", 0, 0, a="DAL", h="EDM"))
        self.streams["nhl:2"] = ["row2"]
        self.ac.step(late)
        st = self.status(rid)
        self.assertEqual(len(self.cast.plays()), 1, "no favorite preemption outside active hours")
        self.assertEqual(st["active_game_id"], "nhl:1")
        self.ac.step(morning)
        self.assertEqual(len(self.cast.plays()), 2)
        self.assertEqual(self.cast.plays()[1]["q"]["game_id"], ["nhl:2"])
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")

    def test_stop_before_midnight_does_not_suppress_next_day(self):
        rid = self.add_rule(tz="America/Chicago")["id"]
        tz = ZoneInfo("America/Chicago")
        start = int(dt.datetime(2026, 12, 24, 23, 30, tzinfo=tz).timestamp())
        stopped = int(dt.datetime(2026, 12, 24, 23, 59, tzinfo=tz).timestamp())
        just_after = int(dt.datetime(2026, 12, 25, 0, 1, tzinfo=tz).timestamp())
        self.board.set("nhl", [game("nhl:1", "in", "3rd 1:00", 2, 1, a="TOR", h="BOS")])
        self.streams["nhl:1"] = ["row1"]
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(start)
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "nhl:1", "at": stopped}}
        self.cast.play_responses = [(200, {"state": "playing"})]
        self.ac.step(just_after)
        st = self.status(rid)
        self.assertEqual(len(self.cast.plays()), 2, "a new day is not suppressed by yesterday's stop")
        self.assertIsNone(st["suppressed_day"])
        self.assertEqual((st["state"], st["active_game_id"], st["active_started_at"]),
                         ("casting", "nhl:1", just_after))


class NoRoom(unittest.TestCase):
    """server.no_room: Auto Cast's look at the provider's connections before it starts a channel."""

    def ask(self, full=True, playing=(), playlist=("src", 0)):
        import server
        with mock.patch.object(server, "dvr_playlist", return_value=playlist), \
                mock.patch.object(server, "provider_conns"), mock.patch.object(server, "full", return_value=full), \
                mock.patch.object(server, "sidecar_sessions", return_value={"sessions": [{"src": s} for s in playing]}):
            return server.no_room("row1")

    def test_only_a_new_connection_a_full_playlist_hasnt_got(self):
        self.assertTrue(self.ask())
        self.assertFalse(self.ask(full=False))
        self.assertTrue(self.ask(playing=[{"kind": "live", "id": "row2"}, {"kind": "movie", "id": "row1"}, {}]))
        self.assertFalse(self.ask(playing=[{"kind": "live", "id": "row1"}]), "someone's watching it here: they share it")
        self.assertFalse(self.ask(playlist=(None, None)), "Plex and the like take none")


class Ticker(unittest.TestCase):
    """The scoreboard between games: on when the TV is free, out of a game's way, and never left behind."""
    setUp, tearDown, add_rule, status = Engine.setUp, Engine.tearDown, Engine.add_rule, Engine.status

    def on(self, **kw):
        """A rule with the scoreboard on, and the scoreboard on the TV."""
        rid = self.add_rule(ticker=True, **kw)["id"]
        self.ac.step(NOW)
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid)
        return rid

    def live(self, gid="nhl:1", **kw):
        g = game(gid, "in", "2nd 5:00", 1, 1, a="TOR", h="BOS", t=NOW - 900, **kw)
        self.board.set("nhl", [g])
        self.streams[gid] = ["row1"]
        return g

    def lose_answers(self, path):
        """The cast server does what it's asked at path, but its answer never gets here."""
        real = self.ac._cast_request

        def ask(p, *a, **kw):
            out = real(p, *a, **kw)
            if p.startswith(path):
                raise TimeoutError("timed out")
            return out
        self.ac._cast_request = ask
        self.addCleanup(lambda: self.ac.__dict__.pop("_cast_request", None))
        return lambda: self.ac.__dict__.pop("_cast_request", None)

    def test_off_unless_asked_for_and_kept_by_an_older_page(self):
        rid = self.add_rule()["id"]
        self.assertIs(self.ac.describe(self.who)["rules"][0]["ticker"], False)
        self.ac.step(NOW)
        self.assertEqual(self.cast.calls, [], "no game and no scoreboard: the TV isn't even asked")
        self.add_rule(id=rid, ticker=True)
        self.assertIs(self.ac.describe(self.who)["rules"][0]["ticker"], True)
        self.add_rule(id=rid)  # a page from before the switch saves the rule without it
        self.assertIs(self.ac.describe(self.who)["rules"][0]["ticker"], True)
        for bad in ("false", 1, None, []):
            with self.assertRaises(ValueError):
                self.add_rule(id=rid, ticker=bad)

    def test_idle_tv_gets_the_scoreboard_once(self):
        rid = self.on(volume=30)
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 1)
        p = self.cast.plays()[0]
        item = p["body"]["items"][0]
        self.assertEqual(item["src"], f"http://192.168.1.50:8080/remux/ticker/{rid}/{self.ac.ticker_token(rid)}/index.m3u8")
        self.assertEqual((item["title"], item["live"], item["ref"]), ("Scoreboard", True, None))
        self.assertEqual((p["q"]["game_id"], p["q"]["source"], p["q"]["if_idle"]), (["ticker:" + rid], ["auto"], ["1"]))
        self.assertNotIn("wake", p["q"], "it never turns a TV on")
        self.assertNotIn("volume", p["q"], "it has no sound")
        st = self.status(rid)
        self.assertEqual((st["state"], st["active_game_label"], st["active_stream_id"]), ("casting", "Scoreboard", None))
        self.assertEqual(self.logs, [])

    def test_busy_sleeping_or_silent_tv_is_left_alone(self):
        rid = self.add_rule(ticker=True)["id"]
        for says, action in (({"busy": True, "busy_app": "Netflix"}, "Skipped — TV busy (Netflix)"),
                             ({"standby": True}, "The TV is off")):
            self.cast.status["tv1"] = {"cast": False, "last_end": None, **says}
            self.ac.step(NOW)
            self.assertEqual((self.cast.plays(), self.status(rid)["last_action"]), ([], action))
        with mock.patch.object(self.ac, "_cast_request", return_value=(409, {"error": "didn't say"})):
            self.ac.step(NOW + 15)
        self.assertEqual(self.cast.plays(), [])
        # Someone took it between the look and the play: the cast server says no.
        self.cast.status.clear()
        self.cast.play_responses = [(409, {"busy": True, "app": "YouTube"})]
        self.ac.step(NOW + 30)
        st = self.status(rid)
        self.assertEqual((st["active_game_id"], st["suppressed_day"], st["last_action"]), (None, None, "Skipped — TV busy (YouTube)"))
        self.ac.step(NOW + 45)
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid, "free again: no wait")

    def test_game_replaces_it_at_once_and_it_comes_back_after(self):
        rid = self.on()
        shown = self.status(rid)["active_cast_id"]
        g = self.live()
        self.ac.step(NOW + 15)
        p = self.cast.plays()[-1]
        self.assertEqual((p["q"]["game_id"], p["q"]["replace_autocast"], p["q"]["replace_cast_id"]), (["nhl:1"], ["1"], [shown]))
        self.assertEqual((self.status(rid)["active_game_id"], self.status(rid)["suppressed_day"]), ("nhl:1", None))
        played = self.status(rid)["active_cast_id"]
        self.board.set("nhl", [])  # the feed lost the game for a moment: it's still being watched
        self.ac.step(NOW + 30)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:1")
        self.board.set("nhl", [{**g, "st": "post"}])
        self.ac.step(NOW + 45)
        p = self.cast.plays()[-1]
        self.assertEqual((p["q"]["game_id"], p["q"]["replace_autocast"], p["q"]["replace_cast_id"]),
                         (["ticker:" + rid], ["1"], [played]))
        self.assertEqual((self.status(rid)["active_game_id"], self.cast.stops()), ("ticker:" + rid, []))

    def test_next_game_goes_before_the_scoreboard(self):
        rid = self.add_rule(ticker=True)["id"]
        g = self.live()
        self.ac.step(NOW)
        self.board.set("nhl", [{**g, "st": "post"}, game("nhl:2", "pre", t=NOW + 60)])
        self.streams["nhl:2"] = ["row2"]
        self.ac.step(NOW + 15)
        self.assertEqual([p["q"]["game_id"][0] for p in self.cast.plays()], ["nhl:1", "nhl:2"])
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:2")

    def test_without_the_switch_a_finished_game_stays_as_before(self):
        rid = self.add_rule()["id"]
        g = self.live()
        self.ac.step(NOW)
        self.board.set("nhl", [{**g, "st": "post"}])
        self.ac.step(NOW + 15)
        self.assertEqual(len(self.cast.plays()), 1)
        self.assertEqual(self.status(rid)["last_action"], "Game ended — waiting for next game")

    def test_stopped_at_the_tv_pauses_today_only(self):
        rid = self.on()
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "user_stopped", "source": "auto",
                                                               "game_id": "ticker:" + rid, "at": NOW + 5}}
        self.ac.step(NOW + 15)
        self.assertEqual((self.status(rid)["state"], self.status(rid)["suppressed_day"]), ("suppressed", "2026-12-24"))
        self.live()
        self.ac.step(NOW + 30)
        self.assertEqual(len(self.cast.plays()), 1, "neither it nor a game comes back today")
        self.ac.step(NOW + 86400)
        self.assertEqual(len(self.cast.plays()), 2)

    def test_window_end_stops_it_without_pausing(self):
        rid = self.on(window_start="18:00", window_end="21:30")  # NOW is 21:00 there
        self.cast.now = NOW + 1800
        self.cast.control_responses = [(409, {"error": "the TV didn't answer"})]
        self.ac.step(NOW + 1800)
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid, "not stopped yet: asked again next time")
        self.ac.step(NOW + 1815)
        st = self.status(rid)
        self.assertEqual((self.cast.stops(), st["active_game_id"], st["state"], st["suppressed_day"], st["last_action"]),
                         (["tv1", "tv1"], None, "idle", None, "Outside active hours"))
        self.ac.step(NOW + 1830)
        self.assertEqual((len(self.cast.plays()), self.status(rid)["suppressed_day"]), (1, None))
        self.ac.step(NOW + 86400 - 3600)
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid, "back tomorrow")

    def test_stop_whose_answer_was_lost_does_not_pause(self):
        rid = self.on(window_start="18:00", window_end="21:30")
        self.cast.now = NOW + 1800
        self.lose_answers("/control")
        self.ac.step(NOW + 1800)
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid)
        self.ac.step(NOW + 1815)  # the TV is free, "stopped by someone": by us
        self.assertEqual((self.status(rid)["active_game_id"], self.status(rid)["suppressed_day"]), (None, None))

    def test_start_whose_answer_was_lost_is_still_ours(self):
        rid = self.add_rule(ticker=True)["id"]
        back = self.lose_answers("/play")
        self.ac.step(NOW)
        back()
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid)
        self.live()
        self.ac.step(NOW + 15)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:1", "a game isn't kept off by our own scoreboard")

    def test_scoreboard_forgotten_in_a_restart_is_taken_back(self):
        rid = self.on()
        self.ac.states.clear()  # the indexer went down while it was being put on
        self.ac.step(NOW + 15)
        self.assertEqual((self.status(rid)["active_game_id"], len(self.cast.plays())), ("ticker:" + rid, 1))

    def test_cast_server_restart_puts_it_back_over_itself(self):
        rid = self.on()
        # The restarted server knows of no cast; the TV plays on, in our player.
        self.cast.status["tv1"] = {"cast": False, "last_end": None, "busy": True, "busy_app": "Default Media Receiver"}
        self.ac.step(NOW + 15)
        self.assertNotIn("if_idle", self.cast.plays()[-1]["q"])
        self.assertEqual((len(self.cast.plays()), self.status(rid)["active_game_id"]), (2, "ticker:" + rid))
        # The same, but someone's app is on the TV by now.
        self.cast.status["tv1"] = {"cast": False, "last_end": None, "busy": True, "busy_app": "Netflix"}
        self.ac.step(NOW + 30)
        self.assertEqual((len(self.cast.plays()), self.status(rid)["active_game_id"]), (2, None))

    def test_switched_off_stops_it_whoever_switched(self):
        for how in ("rule", "ticker", "feature"):
            with self.subTest(how):
                self.cast.calls.clear()
                self.cast.started.clear()
                self.ac.rules.clear()
                self.ac.states.clear()
                rid = self.on()
                flag = mock.patch.object(self.access, "on", return_value=False)
                if how == "rule":
                    self.ac.command(self.who, {"op": "toggle", "id": rid, "enabled": False})
                elif how == "ticker":
                    self.add_rule(id=rid, ticker=False)
                else:
                    flag.start()
                self.ac.step(NOW + 15)
                self.ac.step(NOW + 30)
                if how == "feature":
                    flag.stop()
                st = self.status(rid)
                self.assertEqual((self.cast.stops(), len(self.cast.plays()), st["active_game_id"], st["suppressed_day"]),
                                 (["tv1"], 1, None, None))

    def test_rule_moved_to_another_tv_leaves_nothing_behind(self):
        rid = self.on()
        self.add_rule(id=rid, ticker=True, tv_id="tv2")
        self.ac.step(NOW + 15)
        self.assertEqual(self.cast.stops(), ["tv1"])
        self.ac.step(NOW + 30)
        self.assertTrue(self.cast.current("tv2")["cast"])
        self.assertFalse(self.cast.current("tv1")["cast"])

    def test_someone_elses_cast_is_never_stopped(self):
        rid = self.on(window_start="18:00", window_end="21:30")
        self.cast.status["tv1"] = {"cast": True, "source": "manual", "game_id": None, "cast_id": None, "title": "The Departed"}
        self.ac.step(NOW + 1800)
        self.assertEqual((self.cast.stops(), self.status(rid)["active_game_id"]), ([], None))

    def test_cast_started_between_the_look_and_the_stop_plays_on(self):
        rid = self.on(window_start="18:00", window_end="21:30")
        theirs = {"cast": True, "source": "manual", "game_id": None, "cast_id": None, "title": "The Departed"}
        real = self.ac._cast_request

        def ask(path, *a, **kw):
            out = real(path, *a, **kw)
            if path.startswith("/status"):
                self.cast.status["tv1"] = theirs
            return out
        with mock.patch.object(self.ac, "_cast_request", ask):
            self.ac.step(NOW + 1800)
            self.assertEqual((self.cast.stops(), self.cast.current()), (["tv1"], theirs))
            self.ac.step(NOW + 1815)
        self.assertEqual((self.cast.stops(), self.cast.current(), self.status(rid)["active_game_id"]), (["tv1"], theirs, None))

    def test_its_trouble_never_holds_up_a_game(self):
        rid = self.add_rule(ticker=True)["id"]
        self.cast.play_responses = [(200, {"state": "error", "error": "couldn't connect"})]
        self.ac.step(NOW)
        self.ac.step(NOW + 15)
        self.assertEqual((len(self.cast.plays()), self.status(rid)["backoff_until"]), (1, 0), "itself, it waits")
        self.ac.step(NOW + 301)
        self.assertEqual(self.status(rid)["active_game_id"], "ticker:" + rid)
        self.cast.status["tv1"] = {"cast": False, "last_end": {"reason": "error", "source": "auto", "game_id": "ticker:" + rid,
                                                               "at": NOW + 310}}
        self.ac.step(NOW + 316)
        self.assertEqual(len(self.cast.plays()), 2)
        self.live()
        self.ac.step(NOW + 331)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:1")

    def test_cast_status_blip_never_holds_up_a_game(self):
        rid = self.on()
        with mock.patch.object(self.ac, "_cast_request", side_effect=TimeoutError("timed out")):
            self.ac.step(NOW + 15)
        self.live()
        self.ac.step(NOW + 30)
        self.assertEqual(self.status(rid)["active_game_id"], "nhl:1")

    def test_test_button_goes_over_the_scoreboard(self):
        rid = self.on()
        self.live()
        with mock.patch.object(server.STATE, "rows", {"live": [{"id": "row1", "t": "ESPN"}]}):
            out = self.ac.command(self.who, {"op": "test", "id": rid})
        self.assertEqual((out["result"], self.status(rid)["active_game_id"]), ("casting", "sim:test"))

    def test_what_it_shows(self):
        tz = ZoneInfo("America/Chicago")  # NOW is 21:00
        games = [game("nhl:1", "in", "3rd", 1, 5), game("nhl:2", "in", "3rd", 2, 2, a="DAL"),
                 game("nhl:3", "pre", t=NOW + 600), game("nhl:4", "pre", t=NOW + 1200), game("nhl:5", "pre", t=NOW + 1800),
                 game("nhl:6", "pre", t=NOW + 5 * 3600), game("nhl:7", "post", "Final", 3, 1, t=NOW - 9000),
                 game("nhl:8", "post", "Final", 3, 1, t=NOW - 7200), game("nhl:9", "post", "Final", 3, 1, t=NOW - 2 * 86400),
                 {"id": "f1:1", "lg": "f1", "st": "pre", "t": NOW + 60, "r": {"ev": "GP"}}, None, {}]
        out = autocast.scoreboard(games, {"nhl:4": ["row4"], "f1:1": ["row9"]}, ["nhl:DAL"], NOW, tz)
        ids = {k: [g["id"] for g in v] for k, v in out.items() if k != "next_game"}
        self.assertEqual(out["next_game"]["id"], "nhl:4", "the first a channel here has, and never a race")
        self.assertEqual(ids, {"live": ["nhl:2", "nhl:1"], "upcoming": ["f1:1", "nhl:3", "nhl:5"], "recent": ["nhl:8", "nhl:7"]})
        self.assertEqual(autocast.scoreboard([], None, None, NOW, tz), {"next_game": None, "live": [], "upcoming": [], "recent": []})

    def test_more_than_three_games_per_list(self):
        """A busy slate reaches the scoreboard: all games are returned, capped at 24, not 3."""
        tz = ZoneInfo("America/Chicago")  # NOW is 21:00
        live = [game(f"nhl:{i}", "in", "2nd", 1, 1) for i in range(1, 6)]
        upcoming = [game(f"nfl:{i}", "pre", t=NOW + i * 60, a=f"T{i}", h=f"H{i}") for i in range(1, 6)]
        finals = [game(f"mlb:{i}", "post", "Final", 3, 1, t=NOW - i * 60, a=f"T{i}", h=f"H{i}") for i in range(1, 6)]
        out = autocast.scoreboard(live + upcoming + finals, {}, [], NOW, tz)
        self.assertEqual(out["next_game"]["id"], "nfl:1", "the soonest game is next_game, not in upcoming")
        for key, want in (("live", live), ("upcoming", upcoming[1:]), ("recent", finals)):
            self.assertEqual([g["id"] for g in out[key]], [g["id"] for g in want])
        over = [game(f"nhl:{i}", "in", "2nd", 1, 1) for i in range(1, 26)]
        self.assertEqual(len(autocast.scoreboard(over, {}, [], NOW, tz)["live"]), 24)


class Endpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"
        cls.tmp = tempfile.mkdtemp()
        cls.saved = (server.PREFS, server.BOARD, server.AUTOCAST)
        cls.cast = FakeCast()
        cls.board = FakeBoard()
        cls.streams = {"nhl:1": ["row1"]}
        cls.board.set("nhl", [game("nhl:1", "in", "2nd 5:00", 1, 1, a="TOR", h="BOS"),
                              game("nhl:9", "pre", t=int(time.time()) + 3600, a="STL", h="COL")],
                      kind="team", label="NHL")
        cls.board.set("f1", [], kind="race", label="F1")
        cls.board.set("nba", [game("nba:7", "pre", t=int(time.time()) + 60, a="LAL", h="BOS")], kind="team", label="NBA")
        cls.board.parts["nhl"] = {"teams": ["v1", {
            "1": {"abbr": "DAL", "name": "Dallas Stars", "logo": "img/dal.png"},
            "2": {"abbr": "EDM", "name": "Edmonton Oilers"},
            "3": {"name": "No Abbr"},
        }]}
        cls.prefs = prefs.Prefs(os.path.join(cls.tmp, "prefs.json"))
        server.PREFS = cls.prefs
        server.BOARD = cls.board
        server.AUTOCAST = autocast.AutoCast(cls.tmp, server.ACCESS, cls.board, cls.cast.url, auth_mode="key",
                                            event_tz=server.EVENT_TZ, prefs=cls.prefs, get_streams=lambda: cls.streams,
                                            log=lambda *a: None)
        cls.fan = server.ACCESS.add("acfan")
        cls.timed = server.ACCESS.add("actimed", ttl=3600)
        cls.guest_name, cls.guest = server.ACCESS.guest(3600)

    @classmethod
    def tearDownClass(cls):
        server.PREFS, server.BOARD, server.AUTOCAST = cls.saved
        for name in ("fan", "timed", "guest_name"):
            nm = getattr(cls, name)
            try:
                server.ACCESS.revoke(nm)
            except KeyError:
                pass
        cls.cast.close()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path, headers=None, post=None):
        req = urllib.request.Request(self.base + path, headers=headers or {},
                                     data=None if post is None else json.dumps(post).encode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                return e.code, json.loads(body or b"null")
            except ValueError:
                return e.code, body

    def test_prefs_teams(self):
        h = {"X-Key": self.fan}
        self.assertEqual(self.get("/prefs?teams=nfl")[0], 401)
        status, j = self.get("/prefs?teams=nhl:DAL,bad,nhl:dal,nfl:buf", h)
        self.assertEqual((status, j), (200, {"teams": ["nhl:DAL", "nfl:BUF"]}))
        self.assertEqual(self.get("/prefs", h)[1], {"teams": ["nhl:DAL", "nfl:BUF"]})
        self.assertEqual(self.get("/prefs?teams=", h)[1], {"teams": []}, "teams= clears them")

    def test_sports_teams(self):
        h = {"X-Key": self.fan}
        status, j = self.get("/sports/teams", h)
        self.assertEqual(status, 200)
        self.assertEqual(list(j["teams"]), ["nhl", "nba"], "team leagues only; f1 is a race league")
        self.assertEqual(j["teams"]["nhl"], [
            {"id": "1", "abbr": "DAL", "name": "Dallas Stars", "logo": "img/dal.png"},
            {"id": "2", "abbr": "EDM", "name": "Edmonton Oilers", "logo": ""},
        ])
        self.assertEqual([t["abbr"] for t in j["teams"]["nba"]], ["BOS", "LAL"], "fallback to games, sorted by name")
        self.assertEqual(list(self.get("/sports/teams?lg=nhl", h)[1]["teams"]), ["nhl"])
        self.assertEqual(self.get("/sports/teams?lg=f1", h)[1]["teams"], {})

    def test_autocast_guest_and_timed_keys_rejected(self):
        self.assertEqual(self.get("/autocast")[0], 401)
        self.assertEqual(self.get("/autocast", {"X-Key": self.guest})[0], 403)
        self.assertEqual(self.get("/autocast", {"X-Key": self.timed})[0], 403)
        self.assertEqual(self.get("/autocast", {"X-Key": self.guest}, post={"op": "save", "rule": {}})[0], 403)
        self.assertEqual(self.get("/autocast", post={"op": "save", "rule": {}})[0], 401)

    def test_autocast_save_toggle_resume_preview_delete(self):
        h = {"X-Key": self.fan}
        status, j = self.get("/autocast", h)
        self.assertEqual((status, j["enabled"], j["teams"], j["rules"]), (200, True, [], []))
        status, j = self.get("/autocast", h, post={"op": "save", "rule": {
            "tv_id": "tv1", "tv_name": "Living Room TV", "leagues": ["nhl"], "window_start": "09:00",
            "window_end": "23:30", "tz": "Not/AZone", "lead_minutes": 5, "mac": "AA:BB:CC:DD:EE:FF"}})
        self.assertEqual(status, 200)
        self.assertEqual(len(j["rules"]), 1)
        rule = j["rules"][0]
        rid = rule["id"]
        self.assertTrue(rid.startswith("r_"))
        self.assertEqual((rule["tz"], rule["mac"], rule["enabled"]), (server.EVENT_TZ, "AA:BB:CC:DD:EE:FF", True))
        self.assertEqual(rule["status"]["state"], "idle")
        self.assertIn("active_game_id", rule["status"])
        self.assertEqual(self.cast.calls[-1]["path"], "/device_mac")
        self.assertEqual((self.cast.calls[-1]["q"]["device"], self.cast.calls[-1]["body"]), (["tv1"], {"mac": "AA:BB:CC:DD:EE:FF"}))
        self.assertEqual(self.get("/autocast", {"X-Key": APP})[1]["rules"], [], "rules are per key")
        # toggle off and on
        j = self.get("/autocast", h, post={"op": "toggle", "id": rid, "enabled": False})[1]
        self.assertFalse(j["rules"][0]["enabled"])
        j = self.get("/autocast", h, post={"op": "toggle", "id": rid, "enabled": True})[1]
        self.assertTrue(j["rules"][0]["enabled"])
        # teams + preview
        j = self.get("/autocast", h, post={"op": "teams", "teams": ["nhl:DAL", "bad", "nhl:dal"]})[1]
        self.assertEqual(j["teams"], ["nhl:DAL"])
        status, j = self.get("/autocast", h, post={"op": "preview", "id": rid})
        self.assertEqual(status, 200)
        self.assertEqual(j["pick"]["id"], "nhl:1")
        self.assertEqual(j["pick"]["reason"], "Tied 1-1 in 2nd")
        self.assertEqual(j["pick"]["label"], "TOR @ BOS · 1-1 2nd")
        self.assertEqual(j["pick"]["stream_id"], "row1")
        self.assertEqual(set(j["candidates"][0]), {"id", "label", "score", "reason", "favorite", "live", "stream_ids"})
        nhl_future = server.BOARD.games("nhl")[1]
        self.assertEqual(j["next"], {"id": "nhl:9", "label": "STL @ COL", "t": nhl_future["t"]})
        self.assertEqual(self.get("/autocast", h, post={"op": "preview", "leagues": ["nhl"]})[1]["pick"]["id"], "nhl:1")
        self.assertEqual(self.get("/autocast", h, post={"op": "preview", "id": "r_nope"})[0], 404)
        # resume clears today's suppression and backoff
        server.AUTOCAST._set_status(rid, time.time(), suppressed_day="2026-12-24", state="suppressed",
                                    backoff_until=time.time() + 100, last_action="Paused for today — you stopped it")
        st = self.get("/autocast", h)[1]["rules"][0]["status"]
        self.assertEqual((st["state"], st["suppressed_day"]), ("suppressed", "2026-12-24"))
        j = self.get("/autocast", h, post={"op": "resume", "id": rid})[1]
        st = j["rules"][0]["status"]
        self.assertEqual((st["state"], st["suppressed_day"], st["backoff_until"]), ("idle", None, 0))
        # bad ops / validation
        self.assertEqual(self.get("/autocast", h, post={"op": "save", "rule": {"leagues": ["nhl"]}})[0], 400)
        self.assertEqual(self.get("/autocast", h, post={"op": "save", "rule": {"tv_id": "tv1", "leagues": ["nhl"],
                                                                               "window_start": "25:00"}})[0], 400)
        self.assertEqual(self.get("/autocast", h, post={"op": "nope"})[0], 400)
        # delete
        j = self.get("/autocast", h, post={"op": "delete", "id": rid})[1]
        self.assertEqual(j["rules"], [])
        self.assertEqual(self.get("/autocast", h, post={"op": "delete", "id": rid})[0], 404)

    def ticker_rule(self):
        h = {"X-Key": self.fan}
        rid = self.get("/autocast", h, post={"op": "save", "rule": {"tv_id": "tv9", "tv_name": "Bar", "leagues": ["nhl"],
                                                                    "tz": "America/Chicago", "ticker": True}})[1]["rules"][-1]["id"]
        self.addCleanup(lambda: self.get("/autocast", h, post={"op": "delete", "id": rid}))
        return rid

    def test_ticker_data_only_for_the_converter_here(self):
        rid = self.ticker_rule()
        for header in ("X-Slayarr-Gateway", "X-Forwarded-For", "Cf-Connecting-Ip"):
            self.assertEqual(self.get("/ticker/data?rule=" + rid, {header: "1", "X-Key": ADMIN})[0], 403, header)
        for bad in ("", "?rule=", "?rule=r_nope", "?rule=../../etc"):
            self.assertEqual(self.get("/ticker/data" + bad)[0], 404, bad)

    def test_ticker_data_is_what_the_converter_draws(self):
        """The real /ticker/data through the real remux/ticker.py: its token, its shape, its logos."""
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "remux", "ticker.py")
        spec = importlib.util.spec_from_file_location("remux_ticker", path)
        ticker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ticker)
        rid, png = self.ticker_rule(), b"\x89PNG\r\n\x1a\nlogo"
        games = [game("nhl:1", "in", "2nd 5:00", 1, 3, a="TOR", h="BOS"),
                 game("nhl:9", "pre", t=int(time.time()) + 60, a="STL", h="COL", tv="ESPN")]
        games[1]["a"].update(logo="img/0123456789abcdef.png", color="#002F87", names=["x"], _names=["x"])
        sky = {"temp": 41, "unit": "F", "condition": "Clear", "icon": "sun", "city": "Des Moines"}
        with mock.patch.dict(self.board.by_league, {"nhl": games}), mock.patch.object(server.weather, "get", return_value=sky), \
                mock.patch.object(server, "picture", return_value=(png, "image/png")) as asked:
            status, data = self.get("/ticker/data?rule=" + rid)
        self.assertEqual(status, 200)
        asked.assert_called_once_with(server.SPORTS_FEED + "/img/0123456789abcdef.png")
        self.assertEqual((data["tz"], data["tv_name"], data["leagues"], data["weather"]), ("America/Chicago", "Bar", ["NHL"], sky))
        logo = "data:image/png;base64," + base64.b64encode(png).decode()
        self.assertEqual(data["next_game"]["a"], {"abbr": "STL", "name": "STL Team", "color": "#002F87", "logo": logo})
        self.assertTrue(ticker.check_token(rid, data["token"], server.ACCESS.secret))
        svg = ticker.render_svg(data)
        for text in (logo, "#002F87", "STL TEAM", "BOS Team", "41°F", "DES MOINES", "BAR · SCOREBOARD"):
            self.assertIn(text, svg)

    def test_ticker_data_uses_rule_city_or_market(self):
        h = {"X-Key": self.fan}
        rid = self.ticker_rule()
        with mock.patch.object(server, "SPORTS_MARKET", "IA, Des Moines"), \
                mock.patch.object(server.weather, "get", return_value=None) as sky:
            self.assertEqual(self.get("/ticker/data?rule=" + rid)[0], 200)
            self.assertEqual(sky.call_args[0][0], "IA, Des Moines")
        status, j = self.get("/autocast", h, post={"op": "save", "rule": {
            "id": rid, "tv_id": "tv9", "tv_name": "Bar", "leagues": ["nhl"], "tz": "America/Chicago",
            "ticker": True, "city": "Des Moines, IA"}})
        self.assertEqual((status, j["rules"][0]["city"]), (200, "Des Moines, IA"))
        with mock.patch.object(server, "SPORTS_MARKET", "IA, Des Moines"), \
                mock.patch.object(server.weather, "get", return_value=None) as sky:
            self.assertEqual(self.get("/ticker/data?rule=" + rid)[0], 200)
            self.assertEqual(sky.call_args[0][0], "Des Moines, IA")

    def test_ticker_data_never_waits_for_a_slow_picture_or_sky(self):
        rid, go, calls = self.ticker_rule(), threading.Event(), []
        self.addCleanup(go.set)

        def slow(*a):
            calls.append(a)
            go.wait(20)
            return {"temp": 1}
        games = [game("nhl:1", "in", "2nd", 1, 3)]
        games[0]["a"]["logo"] = "img/0123456789abcdef.png"
        with mock.patch.dict(self.board.by_league, {"nhl": games}), mock.patch.object(server, "TICKER_WAIT", 0.3), \
                mock.patch.object(server.weather, "get", slow), mock.patch.object(server, "picture", slow):
            began, got = time.time(), []
            both = [threading.Thread(target=lambda: got.append(self.get("/ticker/data?rule=" + rid))) for _ in range(2)]
            for t in both:
                t.start()
            for t in both:
                t.join()
            self.assertLess(time.time() - began, 3)
            for status, data in got:
                self.assertEqual((status, data["weather"], data["live"][0]["a"].get("logo")), (200, None, None))
            self.assertEqual((len(got), len(calls)), (2, 2), "one picture and one sky, not asked for twice")

    def test_ticker_data_with_a_broken_picture_and_no_sky(self):
        rid, games = self.ticker_rule(), [game("nhl:1", "in", "2nd", 1, 3)]
        games[0]["a"]["logo"], games[0]["h"]["logo"] = "img/0123456789abcdef.png", "file:///etc/passwd"
        with mock.patch.dict(self.board.by_league, {"nhl": games}), mock.patch.object(server.weather, "get", side_effect=OSError), \
                mock.patch.object(server, "picture", side_effect=OSError("gone")) as asked:
            status, data = self.get("/ticker/data?rule=" + rid)
        self.assertEqual((status, data["weather"], [data["live"][0][k].get("logo") for k in "ah"]), (200, None, [None, None]))
        asked.assert_called_once()

    def test_ticker_data_goes_with_its_key(self):
        rid = self.ticker_rule()
        with mock.patch.object(server.ACCESS, "user_by_id", return_value=None):
            self.assertEqual(self.get("/ticker/data?rule=" + rid)[0], 404)

    def test_image_carries_every_module_the_indexer_imports(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "Dockerfile")) as f:
            copied = next(ln for ln in f if ln.startswith("COPY access.py")).split()
        with open(os.path.join(here, "server.py")) as f:
            wanted = {m + ".py" for m in re.findall(r"^import (\w+)$", f.read(), re.M)}
        self.assertEqual({m for m in wanted if os.path.exists(os.path.join(here, m))} - set(copied), set())

    def test_autocast_bad_mac_not_saved(self):
        h = {"X-Key": self.fan}
        self.cast.mac_responses = [(400, {"error": "bad mac"})]
        status, j = self.get("/autocast", h, post={"op": "save", "rule": {
            "tv_id": "tv1", "leagues": ["nhl"], "mac": "nope"}})
        self.assertEqual((status, j.get("error")), (400, "bad mac"))
        self.assertEqual(self.get("/autocast", h)[1]["rules"], [])

    def test_autocast_feature_off(self):
        with mock.patch.dict(server.ACCESS.env, {"autocast": False}):
            status, j = self.get("/autocast", {"X-Key": self.fan})
            self.assertEqual((status, j.get("flag")), (403, "autocast"))
            self.assertEqual(self.get("/autocast", {"X-Key": self.fan}, post={"op": "preview", "leagues": ["nhl"]})[0], 403)


if __name__ == "__main__":
    unittest.main()
