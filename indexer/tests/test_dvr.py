"""DVR scheduling: airing padding, sports overtime/clock-only games, quota and retention,
restart recovery, connection gating, and the /dvr, /past and /play/dvr HTTP gates."""

import json
import math
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0", "FEATURE_DVR": "1", "DVR_MAX_GB": "", "DVR_KEEP_DAYS": ""})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import access  # noqa: E402
import dvr  # noqa: E402
import server  # noqa: E402

APP, ADMIN = "shared-key-for-tests", "admin-key-for-tests"
NOW = 1800000000
HOUR = 3600


class FakeBoard:
    def __init__(self):
        self.by_league = {}
        self.boom = set()

    def set(self, lg, games):
        self.by_league[lg] = list(games)

    def games(self, lg):
        if lg in self.boom:
            raise RuntimeError("feed down")
        return self.by_league.get(lg, [])


class FakeRemux:
    """In-memory stand-in for remux's /dvr endpoints."""

    def __init__(self):
        self.calls = []
        self.recordings = {}
        self.start_handler = None
        self.stop_handler = None
        self.delete_handler = None
        self.status_fail = False
        self.free = 500 * dvr.GB

    def status(self):
        return {"used_bytes": sum(int(r.get("bytes") or 0) for r in self.recordings.values()),
                "free_bytes": self.free, "recordings": self.recordings}

    def __call__(self, method, path, body):
        body = body or {}
        self.calls.append((method, path, body))
        if method == "GET" and path == "/dvr/status":
            if self.status_fail:
                return 0, {"error": "TimeoutError"}
            return 200, self.status()
        if method == "POST" and path == "/dvr/start":
            if self.start_handler:
                got = self.start_handler(body)
                if got is not None:
                    return got
            rid = body["rec_id"]
            self.recordings.setdefault(rid, {"status": "recording", "bytes": 0, "duration": 0.0,
                                             "growing": True, "segments": 0})
            return 200, {"ok": True, "status": "recording"}
        if method == "POST" and path == "/dvr/stop":
            if self.stop_handler:
                got = self.stop_handler(body)
                if got is not None:
                    return got
            rid = body.get("rec_id")
            rec = self.recordings.get(rid)
            if rec:
                rec.update(status="done" if rec.get("bytes") else "empty", growing=False)
                return 200, {"ok": True, "bytes": rec.get("bytes", 0), "duration": rec.get("duration", 0),
                             "status": rec["status"]}
            return 200, {"ok": True, "bytes": 0, "duration": 0, "status": "empty"}
        if method == "POST" and path == "/dvr/delete":
            if self.delete_handler:
                got = self.delete_handler(body)
                if got is not None:
                    return got
            self.recordings.pop(body.get("rec_id"), None)
            return 200, {"ok": True}
        return 404, {"error": "not found"}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.a = access.Access(tempfile.mkdtemp(), admin_key=ADMIN, app_key=APP, environ={})
        self.board = FakeBoard()
        self.remux = FakeRemux()
        self.live = [{"id": "ch1", "t": "ESPN", "epg": "espn.us", "ar": 2},
                     {"id": "ch2", "t": "TNT", "epg": "tnt.us", "ar": 0}]
        self.streams = {}
        self.src_obj = object()
        self.conns_calls = []
        self.full_val = False
        self.now_val = NOW
        self.d = self.make_dvr()

    def make_dvr(self, **kw):
        return dvr.Dvr(self.dir, self.a, self.board, auth_mode="key", remux_url="http://remux.invalid", port=9193,
                       max_bytes=kw.get("max_bytes", 100 * dvr.GB), keep_days=kw.get("keep_days", 14),
                       get_streams=lambda: self.streams, get_live=lambda: self.live,
                       provider_conns=self.conns, full=self.full, playlist=lambda cid, v=None: (self.src_obj, 0),
                       internal_pass=lambda uid=None: "admin.TESTPASS", http=self.remux, log=lambda *a: None,
                       now=lambda: self.now_val)

    def conns(self, fresh=False, src=None):
        self.conns_calls.append((fresh, src))
        return {"active": 0, "max": 4}

    def full(self, n, kind=None):
        return self.full_val

    def mom(self):
        key = self.a.add("mom")
        return self.a.who(key)

    def schedule(self, msg, who=None):
        who = who or self.a.who(APP)
        return self.d.command(who, msg)

    def calls(self, path):
        return [c for c in self.remux.calls if c[1] == path]


class Airing(Base):
    def test_switched_off_for_everyone_but_the_owner(self):
        mom, owner = self.mom(), self.a.who(ADMIN)
        recs = [self.d.schedule(w, {"op": "schedule", "title": "Game", "channel_id": ch, "start": NOW, "stop": NOW + 3600}, now=NOW)
                for w, ch in ((mom, "ch1"), (owner, "ch2"))]
        self.a.set_flag("dvr", False)
        self.d.step(NOW)
        self.assertEqual([self.d.find(r["id"])["status"] for r in recs], ["scheduled", "recording"])
        self.a.set_flag("dvr", True)
        self.d.step(NOW)
        self.assertEqual(self.d.find(recs[0]["id"])["status"], "recording")
        self.a.set_flag("dvr", False)
        self.d.step(NOW + 2 * 3600)
        self.assertEqual(len(self.calls("/dvr/stop")), 2, "what was already recording still ends on time")
        locked = access.Access(tempfile.mkdtemp(), admin_key=ADMIN, environ={"FEATURE_DVR": "0"})
        self.assertFalse(locked.on_for("dvr", "admin"))

    def test_padding_start_stop_and_persistence(self):
        out = self.schedule({"op": "schedule", "title": "The Show", "channel_id": "ch1",
                             "start": NOW + 1000, "stop": NOW + 4600})
        rec = out["recording"]
        self.assertEqual((rec["kind"], rec["title"], rec["channel"], rec["status"]),
                         ("airing", "The Show", "ESPN", "scheduled"))
        self.assertEqual(rec["uid"], "app")
        self.assertEqual(len(rec["id"]), 32)
        self.d.step(NOW + 879)  # 1 s before 2 minute pre-pad
        self.assertEqual(self.calls("/dvr/start"), [])
        self.assertEqual(self.calls("/dvr/status")[0][0], "GET")
        self.d.step(NOW + 880)
        start = self.calls("/dvr/start")[0][2]
        self.assertEqual(start["rec_id"], rec["id"])
        self.assertEqual(start["stop_at"], NOW + 4600 + 300)
        self.assertEqual(start["src"], "http://127.0.0.1:9193/idx/play/live/ch1?p=admin.TESTPASS")
        self.assertTrue(start["new"])
        got = self.d.find(rec["id"])
        self.assertEqual((got["status"], got["growing"]), ("recording", True))
        # A second tick while recording doesn't start another recorder.
        self.d.step(NOW + 900)
        self.assertEqual(len(self.calls("/dvr/start")), 1)
        self.remux.recordings[rec["id"]].update(bytes=5000, duration=3600.0)
        self.d.step(NOW + 4600 + 299)
        self.assertEqual(self.calls("/dvr/stop"), [])
        self.d.step(NOW + 4600 + 300)
        self.assertEqual(len(self.calls("/dvr/stop")), 1)
        done = self.d.find(rec["id"])
        self.assertEqual((done["status"], done["growing"], done["bytes"], done["duration"]),
                         ("done", False, 5000, 3600.0))
        self.assertIsNotNone(done["finished"])
        again = self.make_dvr()
        self.assertEqual(again.find(rec["id"])["status"], "done", "saved across a restart")

    def test_ownership_keep_stop_delete_and_permanent_keys(self):
        rec = self.schedule({"op": "schedule", "title": "Mine", "channel_id": "ch1",
                             "start": NOW + 1000, "stop": NOW + 2000})["recording"]
        mom = self.mom()
        self.assertEqual(self.a.who("shared-key-for-tests")["id"], "app")
        self.assertEqual(self.d.describe(mom)["recordings"], [])
        self.assertEqual(len(self.d.describe(self.a.who(ADMIN))["recordings"]), 1)
        with self.assertRaises(PermissionError):
            self.d.command(mom, {"op": "keep", "id": rec["id"], "keep": True})
        with self.assertRaises(PermissionError):
            self.d.command(mom, {"op": "delete", "id": rec["id"]})
        with self.assertRaises(KeyError):
            self.d.command(self.a.who(ADMIN), {"op": "delete", "id": "0" * 32})
        out = self.d.command(self.a.who(ADMIN), {"op": "keep", "id": rec["id"], "keep": True})
        self.assertTrue(out["recordings"][0]["keep"])
        out = self.d.command(self.a.who(ADMIN), {"op": "stop", "id": rec["id"]})
        self.assertEqual(out["recordings"], [], "stopping a scheduled airing cancels it")
        timed_key = self.a.add("guest-timed", ttl=60)
        timed = self.a.who(timed_key)
        with self.assertRaises(PermissionError):
            self.d.command(timed, {"op": "schedule", "title": "x", "channel_id": "ch1",
                                   "start": NOW + 10, "stop": NOW + 20})
        rec2 = self.schedule({"op": "schedule", "title": "Delete me", "channel_id": "ch1",
                              "start": NOW + 10, "stop": NOW + 20})["recording"]
        self.d.command(self.a.who(APP), {"op": "delete", "id": rec2["id"]})
        self.assertIsNone(self.d.find(rec2["id"]))
        self.assertEqual(len(self.calls("/dvr/delete")), 2, "cancel still asks remux to remove anything recorded")

    def test_bad_schedule_inputs(self):
        who = self.a.who(APP)
        for msg, err in (
            ({"op": "schedule", "title": "x", "channel_id": "ch1", "start": "soon", "stop": NOW + 10},
             "start must be a time"),
            ({"op": "schedule", "title": "x", "channel_id": "ch1", "start": NOW + 10, "stop": NOW + 5},
             "stop must be after start"),
            ({"op": "schedule", "title": "x", "start": NOW + 10, "stop": NOW + 20}, "channel_id is required"),
            ({"op": "schedule", "title": "x", "channel_id": "ch1", "start": NOW + 10, "stop": NOW + 20}, None),
            ({"op": "schedule", "title": "x", "game_id": "nfl:1", "start": NOW + 10,
              "channel_id": "ch1"}, None),
        ):
            if err:
                with self.assertRaisesRegex(ValueError, err):
                    self.d.command(who, msg)
            else:
                self.d.command(who, msg)

    def test_v_is_preserved_on_play_url(self):
        rec = self.schedule({"op": "schedule", "title": "V", "channel_id": "ch1", "v": 1,
                             "start": NOW + 100, "stop": NOW + 200})["recording"]
        self.d.step(NOW + 0)
        start = self.calls("/dvr/start")[0][2]
        self.assertTrue(start["src"].endswith("/idx/play/live/ch1?p=admin.TESTPASS&v=1"))


class Games(Base):
    def game(self, gid="nfl:1", league="nfl", st="pre", t=None, **extra):
        g = {"id": gid, "lg": league, "st": st, "t": NOW + 10000 if t is None else t}
        g.update(extra)
        return g

    def test_future_game_resolves_channel_and_locks_it(self):
        kick = NOW + 10000
        self.board.set("nfl", [self.game(t=kick)])
        rec = self.schedule({"op": "schedule", "title": "Away @ Home", "game_id": "nfl:1", "league": "nfl",
                             "start": kick, "channel_id": None})["recording"]
        self.assertIsNone(rec["channel_id"])
        self.d.step(kick - 121)
        self.assertEqual(self.calls("/dvr/start"), [])
        self.d.step(kick - 120)  # stream not matched yet
        self.assertEqual(self.calls("/dvr/start"), [])
        self.assertEqual(self.d.find(rec["id"])["status"], "scheduled")
        self.streams = {"nfl:1": ["ch2"]}
        self.d.step(kick - 100)
        got = self.d.find(rec["id"])
        self.assertEqual((got["channel_id"], got["channel"], got["status"]), ("ch2", "TNT", "recording"))
        self.assertEqual(self.calls("/dvr/start")[0][2]["src"].split("?")[0], "http://127.0.0.1:9193/idx/play/live/ch2")
        self.streams = {"nfl:1": ["ch1"]}
        self.d.step(kick - 50)
        self.assertEqual(self.d.find(rec["id"])["channel_id"], "ch2", "locked once started")

    def test_no_stream_fails_cleanly_after_fifteen_minutes(self):
        kick = NOW + 10000
        self.board.set("nfl", [self.game(t=kick)])
        rec = self.schedule({"op": "schedule", "title": "No Stream", "game_id": "nfl:1", "league": "nfl",
                             "start": kick, "channel_id": None})["recording"]
        self.streams = {}
        self.d.step(kick - 120)
        self.d.step(kick + 15 * 60 - 1)
        self.assertEqual(self.d.find(rec["id"])["status"], "scheduled")
        self.d.step(kick + 15 * 60)
        got = self.d.find(rec["id"])
        self.assertEqual((got["status"], got["error"]), ("failed", "No stream found for game"))
        self.assertEqual(self.calls("/dvr/start"), [])

    def test_espn_overtime_post_pad_and_missing_game(self):
        kick = NOW + 10000
        game = self.game(st="in", t=kick, d="OT")
        self.board.set("nfl", [game])
        rec = self.schedule({"op": "schedule", "title": "NFL", "game_id": "nfl:1", "league": "nfl",
                             "start": kick, "channel_id": "ch1"})["recording"]
        self.d.step(kick - 120)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        # Live, even deep into overtime, never stops before the board says post (or the hard cap).
        self.d.step(kick + int(5.0 * HOUR))
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.assertTrue(self.d.find(rec["id"])["saw_in"])
        # Missing from the board: unknown, keep recording.
        self.board.boom.add("nfl")
        self.d.step(kick + int(5.2 * HOUR))
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        post_at = kick + int(5.3 * HOUR)
        self.board.boom.clear()
        self.board.set("nfl", [self.game(st="post", t=kick, d="Final")])
        self.d.step(post_at)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.d.step(post_at + 299)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.remux.recordings[rec["id"]]["bytes"] = 700
        self.d.step(post_at + 300)
        self.assertEqual(self.d.find(rec["id"])["status"], "done")

    def test_post_pad_waits_five_minutes_after_post(self):
        kick = NOW + 10000
        self.board.set("nfl", [self.game(st="in", t=kick)])
        rec = self.schedule({"op": "schedule", "title": "NFL", "game_id": "nfl:1", "league": "nfl",
                             "start": kick, "channel_id": "ch1"})["recording"]
        self.d.step(kick - 120)
        self.d.step(kick + 3600)
        post_at = kick + 3800
        self.board.set("nfl", [self.game(st="post", t=kick)])
        self.d.step(post_at)
        self.d.step(post_at + 299)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.remux.recordings[rec["id"]]["bytes"] = 900
        self.d.step(post_at + 300)
        self.assertEqual(self.d.find(rec["id"])["status"], "done")

    def test_postponed_post_needs_minimum_length_without_saw_in(self):
        kick = NOW + 10000
        self.board.set("nfl", [self.game(st="post", t=kick, d="Postponed")])
        rec = self.schedule({"op": "schedule", "title": "Postponed", "game_id": "nfl:1", "league": "nfl",
                             "start": kick, "channel_id": "ch1"})["recording"]
        self.d.step(kick - 120)
        self.d.step(kick + 3600)  # premature post for 1 h, not yet qualified (3 h NFL minimum)
        got = self.d.find(rec["id"])
        self.assertEqual((got["status"], got["saw_in"], got.get("post_since")), ("recording", False, None))
        self.remux.recordings[rec["id"]]["bytes"] = 400
        qualified = kick + dvr.min_length("nfl")
        self.d.step(qualified)  # post first qualifies now: the 5 minute pad starts here
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.d.step(qualified + 299)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.d.step(qualified + 300)
        self.assertEqual(self.d.find(rec["id"])["status"], "done")

    def test_hard_cap_stops_without_post(self):
        kick = NOW + 10000
        self.board.set("nfl", [self.game(st="in", t=kick)])
        rec = self.schedule({"op": "schedule", "title": "NFL", "game_id": "nfl:1", "league": "nfl",
                             "start": kick, "channel_id": "ch1"})["recording"]
        self.d.step(kick - 120)
        cap = kick + dvr.hard_cap("nfl")
        self.d.step(cap - 1)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.remux.recordings[rec["id"]]["bytes"] = 800
        self.d.step(cap)
        self.assertEqual(self.d.find(rec["id"])["status"], "done")

    def test_club_clock_only_leagues_use_fixed_duration_capped_by_hard_cap(self):
        self.assertEqual(dvr.CLOCK_ONLY_LEAGUES,
                         {"motogp", "moto2", "moto3", "imsa", "wec", "fe", "wsbk", "f2", "f3", "f1a", "f1academy",
                          "supercars", "smx", "boxing"})
        self.assertEqual(dvr.hard_cap("nfl"), int(5.5 * HOUR))
        self.assertEqual(dvr.hard_cap("mlb"), 6 * HOUR)
        self.assertEqual(dvr.hard_cap("nba"), int(4.5 * HOUR))
        self.assertEqual(dvr.hard_cap("ufc"), 6 * HOUR)
        self.assertEqual(dvr.clock_only_duration("wec"), 5 * HOUR, "capped by the motorsport hard cap")
        self.assertEqual(dvr.clock_only_duration("boxing"), 4 * HOUR)
        kick = NOW + 10000
        rec = self.schedule({"op": "schedule", "title": "Boxing Night", "game_id": "boxing:9", "league": "boxing",
                             "start": kick, "channel_id": "ch1"})["recording"]
        self.d.step(kick - 120)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        end = kick + dvr.clock_only_duration("boxing")
        self.d.step(end - 1)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.remux.recordings[rec["id"]]["bytes"] = 10
        self.d.step(end)
        self.assertEqual(self.d.find(rec["id"])["status"], "done")


class Quota(Base):
    def add_done(self, rid, bytes_, finished, keep=False):
        self.d.records[rid] = {"id": rid, "uid": "app", "kind": "airing", "title": rid, "channel_id": "ch1",
                               "channel": "ESPN", "start": finished - 100, "stop": finished, "pre_pad": 120,
                               "post_pad": 300, "status": "done", "bytes": bytes_, "duration": 10.0,
                               "growing": False, "segments": 1, "keep": keep, "error": None,
                               "created": finished - 100, "finished": finished}
        self.remux.recordings[rid] = {"status": "done", "bytes": bytes_, "duration": 10.0, "growing": False,
                                      "segments": 1}

    def test_retention_respects_keep_pin(self):
        self.add_done("a" * 32, 10, NOW - 15 * 86400, keep=False)
        self.add_done("b" * 32, 10, NOW - 15 * 86400, keep=True)
        self.add_done("c" * 32, 10, NOW - 86400, keep=False)
        self.d.step(NOW)
        self.assertIsNone(self.d.find("a" * 32), "expired finished recording is pruned")
        self.assertIsNotNone(self.d.find("b" * 32), "kept recording stays")
        self.assertIsNotNone(self.d.find("c" * 32))
        self.assertNotIn("a" * 32, self.remux.recordings)
        self.assertIn("b" * 32, self.remux.recordings)

    def test_nothing_goes_by_itself_without_limits(self):
        self.d = self.make_dvr(max_bytes=0, keep_days=0)
        self.add_done("a" * 32, 900 * dvr.GB, NOW - 900 * 86400)
        self.remux.free = 0
        self.d.reconcile(NOW)
        self.d.step(NOW)
        self.assertIsNotNone(self.d.find("a" * 32), "not old age, not size, not a full disk")
        self.assertEqual(self.calls("/dvr/delete"), [])
        got = self.d.describe(self.a.who(ADMIN))
        self.assertEqual((got["max_bytes"], got["keep_days"], got["free_bytes"]), (None, None, 0))

    def test_full_disk_starts_nothing_and_says_so(self):
        rec = self.d.schedule(self.a.who(APP), {"op": "schedule", "title": "Show", "channel_id": "ch1",
                                                "start": NOW, "stop": NOW + 1000}, now=NOW - 10)
        self.remux.free = dvr.START_FREE - 1
        self.d.step(NOW)
        got = self.d.find(rec["id"])
        self.assertEqual((got["status"], got["error"]), ("failed", "The server's disk is full"))
        self.assertEqual(self.calls("/dvr/start"), [])
        with self.assertRaisesRegex(ValueError, "disk is full"):
            self.d.command(self.a.who(APP), {"op": "schedule", "title": "New", "channel_id": "ch1",
                                             "start": NOW + 10, "stop": NOW + 20})

    def test_disk_filling_up_ends_a_recording_and_keeps_it(self):
        rec = self.d.schedule(self.a.who(APP), {"op": "schedule", "title": "Show", "channel_id": "ch1",
                                                "start": NOW, "stop": NOW + 1000}, now=NOW - 10)
        self.d.step(NOW)
        self.remux.recordings[rec["id"]]["bytes"] = 500
        self.remux.free = dvr.START_FREE - 1
        self.d.step(NOW + 15)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording", "still room to go on")
        self.remux.free = dvr.STOP_FREE - 1
        self.d.step(NOW + 30)
        got = self.d.find(rec["id"])
        self.assertEqual((got["status"], got["cut"], got["bytes"]), ("done", True, 500))
        self.d.step(NOW + 45)
        self.assertEqual(len(self.calls("/dvr/start")), 1, "it doesn't start again")

    def test_restart_on_a_full_disk_keeps_what_was_recorded(self):
        rec = self.d.schedule(self.a.who(APP), {"op": "schedule", "title": "Show", "channel_id": "ch1",
                                                "start": NOW, "stop": NOW + 1000}, now=NOW - 10)
        self.d.step(NOW)
        self.remux.recordings[rec["id"]].update(status="interrupted", growing=False, bytes=500)
        self.remux.free = 0
        self.d.reconcile(NOW + 30)
        self.assertEqual(self.d.find(rec["id"])["status"], "done")

    def test_disk_cap_prunes_oldest_non_kept_finished(self):
        d = self.make_dvr(max_bytes=1000)
        self.d = d
        self.add_done("a" * 32, 600, NOW - 300, keep=True)   # oldest, pinned
        self.add_done("b" * 32, 600, NOW - 200, keep=False)  # oldest unpinned
        self.add_done("c" * 32, 600, NOW - 100, keep=False)
        self.d.step(NOW)
        self.assertIsNotNone(self.d.find("a" * 32), "kept is never auto-pruned")
        self.assertIsNone(self.d.find("b" * 32), "oldest unpinned goes first")
        self.assertIsNone(self.d.find("c" * 32), "still over the cap, next oldest goes")
        self.assertLessEqual(self.d.used_bytes, 1000)
        self.assertIsNotNone(self.d.find("a" * 32))

    def test_schedule_refused_when_disk_cap_reached_with_only_kept(self):
        d = self.make_dvr(max_bytes=1000)
        self.d = d
        self.add_done("k" * 32, 2000, NOW - 100, keep=True)
        with self.assertRaisesRegex(ValueError, "Disk cap reached"):
            d.command(self.a.who(APP), {"op": "schedule", "title": "New", "channel_id": "ch1",
                                        "start": NOW + 10, "stop": NOW + 20})
        self.assertEqual(d.records["k" * 32]["status"], "done")

    def test_start_fails_if_still_over_cap_after_pruning(self):
        d = self.make_dvr(max_bytes=1000)
        self.d = d
        rec = d.schedule(self.a.who(APP), {"op": "schedule", "title": "Show", "channel_id": "ch1",
                                           "start": NOW, "stop": NOW + 1000}, now=NOW - 10)
        # Scheduled before the cap filled; at start time it refuses to record.
        self.add_done("k" * 32, 2000, NOW - 100, keep=True)
        d.step(NOW)
        got = d.find(rec["id"])
        self.assertEqual((got["status"], got["error"]), ("failed", "Disk cap reached"))
        self.assertEqual(self.calls("/dvr/start"), [])


class Reliability(Base):
    def add_done(self, rid, bytes_, finished, keep=False):
        self.d.records[rid] = {"id": rid, "uid": "app", "kind": "airing", "title": rid, "channel_id": "ch1",
                               "channel": "ESPN", "start": finished - 100, "stop": finished, "pre_pad": 120,
                               "post_pad": 300, "status": "done", "bytes": bytes_, "duration": 10.0,
                               "growing": False, "segments": 1, "keep": keep, "error": None,
                               "created": finished - 100, "finished": finished,
                               "start_pending": None, "stop_pending": None, "delete_pending": None}
        self.remux.recordings[rid] = {"status": "done", "bytes": bytes_, "duration": 10.0, "growing": False,
                                      "segments": 1}

    def test_failed_stop_is_persisted_and_interrupted_recording_finalizes(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.step(NOW)
        self.assertEqual(self.d.find(rid)["status"], "recording")
        self.remux.stop_handler = lambda body: (0, {"error": "TimeoutError"})
        out = self.d.command(self.a.who(APP), {"op": "stop", "id": rid})
        self.assertFalse(out["ok"], "a stop that didn't finish doesn't report success")
        got = self.d.find(rid)
        self.assertEqual(got["status"], "recording")
        self.assertTrue(got.get("stop_pending"))
        with open(self.d.file) as f:
            self.assertTrue(json.load(f)["recordings"][rid].get("stop_pending"), "stop intent saved")
        # A restart sees interrupted media: it must finish the stop, never resume into a new run.
        self.remux.recordings[rid] = {"status": "interrupted", "bytes": 50, "duration": 2.0,
                                      "growing": False, "segments": 1}
        self.remux.stop_handler = None
        self.remux.calls.clear()
        restarted = self.make_dvr()
        restarted.reconcile(NOW + 10)
        self.assertEqual([c[1] for c in self.remux.calls if c[0] == "POST"], ["/dvr/stop"])
        done = restarted.find(rid)
        self.assertEqual((done["status"], done.get("stop_pending")), ("done", None))

    def test_delete_failure_keeps_owner_record_until_remux_confirms(self):
        rid = "1" * 32
        self.add_done(rid, 500, NOW - 100)
        self.remux.delete_handler = lambda body: (0, {"error": "TimeoutError"})
        out = self.d.command(self.a.who(APP), {"op": "delete", "id": rid})
        self.assertFalse(out["ok"], "a delete that didn't finish doesn't report success")
        got = self.d.find(rid)
        self.assertIsNotNone(got, "the record stays while remux still has the files")
        self.assertTrue(got.get("delete_pending"))
        self.assertIn(rid, self.remux.recordings)
        with open(self.d.file) as f:
            self.assertTrue(json.load(f)["recordings"][rid].get("delete_pending"), "delete intent saved")
        # Retention also retries the pending delete but keeps the record while remux fails.
        self.d.step(NOW + 15 * 86400 + 1)
        self.assertIsNotNone(self.d.find(rid))
        self.assertIn(rid, self.remux.recordings)
        self.remux.delete_handler = None
        self.d.step(NOW + 15 * 86400 + 2)
        self.assertIsNone(self.d.find(rid))
        self.assertNotIn(rid, self.remux.recordings)
        self.assertEqual(self.d.used_bytes, 0)

    def test_ambiguous_stop_timeout_reconciled_by_status(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.step(NOW)

        def stop_finishes_but_reply_lost(body):
            self.remux.recordings[rid].update(status="done", bytes=70, duration=3.0, growing=False)
            return 0, {"error": "TimeoutError"}

        self.remux.stop_handler = stop_finishes_but_reply_lost
        out = self.d.command(self.a.who(APP), {"op": "stop", "id": rid})
        self.assertFalse(out["ok"])
        self.assertTrue(self.d.find(rid).get("stop_pending"))
        self.remux.calls.clear()
        self.remux.stop_handler = None
        self.d.step(NOW + 15)
        got = self.d.find(rid)
        self.assertEqual((got["status"], got.get("stop_pending")), ("done", None))
        self.assertEqual([c for c in self.remux.calls if c[1] == "/dvr/stop"], [],
                         "status already shows it stopped: no second stop needed")

    def test_absent_status_does_not_confirm_delete_until_delete_ack(self):
        rid = "2" * 32
        self.add_done(rid, 300, NOW - 100)

        def delete_times_out_but_removes(body):
            self.remux.recordings.pop(body.get("rec_id"), None)
            return 0, {"error": "TimeoutError"}

        self.remux.delete_handler = delete_times_out_but_removes
        out = self.d.command(self.a.who(APP), {"op": "delete", "id": rid})
        self.assertFalse(out["ok"])
        self.assertTrue(self.d.find(rid).get("delete_pending"))
        # Remux already removed it while its reply was lost; a status that omits the ID still isn't
        # confirmation until the serialized delete itself acknowledges it.
        self.assertNotIn(rid, self.remux.recordings)
        self.d.step(NOW + 15)
        self.assertIsNotNone(self.d.find(rid), "missing status entry alone must not drop the record")
        self.assertTrue(self.d.find(rid).get("delete_pending"))
        self.assertEqual(len([c for c in self.remux.calls if c[1] == "/dvr/delete"]), 2)
        self.remux.delete_handler = None
        self.d.step(NOW + 30)
        self.assertIsNone(self.d.find(rid), "confirmed once delete acknowledges")
        self.assertEqual(len([c for c in self.remux.calls if c[1] == "/dvr/delete"]), 3)

    def test_delete_handles_outstanding_start_before_confirming(self):
        rec = self.schedule({"op": "schedule", "title": "Future", "channel_id": "ch1",
                             "start": NOW + 100, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.records[rid]["start_pending"] = NOW - 5
        self.d._save()
        self.remux.delete_handler = lambda body: (0, {"error": "TimeoutError"})
        out = self.d.command(self.a.who(APP), {"op": "delete", "id": rid})
        self.assertFalse(out["ok"])
        self.assertIsNotNone(self.d.find(rid))
        # The timed-out start lands in remux after the first delete attempt.
        self.remux.recordings[rid] = {"status": "recording", "bytes": 120, "duration": 2.0,
                                      "growing": True, "segments": 1}
        self.remux.delete_handler = None
        self.remux.calls.clear()
        self.d.step(NOW + 15)
        self.assertEqual(self.d.find(rid), None)
        self.assertNotIn(rid, self.remux.recordings)
        self.assertEqual([c[1] for c in self.remux.calls if c[0] == "POST"], ["/dvr/delete"],
                         "delete is acknowledged after reconciling the outstanding start")

    def test_delete_keeps_intent_if_start_lands_during_delete_ack(self):
        rec = self.schedule({"op": "schedule", "title": "Future", "channel_id": "ch1",
                             "start": NOW + 100, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.records[rid]["start_pending"] = NOW - 5
        self.d._save()

        def delete_acks_but_start_lands(body):
            self.remux.recordings[body["rec_id"]] = {"status": "recording", "bytes": 100, "duration": 2.0,
                                                     "growing": True, "segments": 1}
            return 200, {"ok": True}

        self.remux.delete_handler = delete_acks_but_start_lands
        out = self.d.command(self.a.who(APP), {"op": "delete", "id": rid})
        self.assertFalse(out["ok"])
        got = self.d.find(rid)
        self.assertIsNotNone(got, "an outstanding start that landed is not forgotten")
        self.assertEqual(got["status"], "recording")
        self.assertTrue(got.get("delete_pending"))
        self.remux.delete_handler = None
        self.d.step(NOW + 15)
        self.assertIsNone(self.d.find(rid))
        self.assertNotIn(rid, self.remux.recordings)

    def test_ambiguous_quota_delete_stops_before_next_recording(self):
        d = self.make_dvr(max_bytes=1000)
        self.d = d
        old, new = "a" * 32, "b" * 32
        self.add_done(old, 600, NOW - 200)
        self.add_done(new, 600, NOW - 100)
        calls = []

        def delete_old_removes_but_times_out(body):
            calls.append(body.get("rec_id"))
            if body.get("rec_id") == old:
                self.remux.recordings.pop(old, None)
            return 0, {"error": "TimeoutError"}

        self.remux.delete_handler = delete_old_removes_but_times_out
        self.assertTrue(d._refresh_status(NOW))
        self.assertEqual(d.used_bytes, 1200)
        d._prune(NOW)
        self.assertEqual(calls, [old], "only the oldest was attempted before recalculating")
        self.assertIn(new, self.remux.recordings, "the next recording must not be deleted on stale usage")
        self.assertIsNotNone(d.find(new))
        self.assertTrue(d.find(old).get("delete_pending"))
        self.assertEqual(d.used_bytes, 600, "fresh status after the ambiguous delete shows room")

    def test_failed_save_blocks_start_until_intent_saved(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        with mock.patch.object(dvr, "atomic_write", side_effect=OSError("disk full")):
            self.d.step(NOW)
        self.assertEqual(self.calls("/dvr/start"), [], "start must not be sent without the saved intent")
        got = self.d.find(rid)
        self.assertEqual(got["status"], "scheduled")
        self.assertIsNone(got.get("start_pending"))
        self.assertIn("save", got["error"].lower())
        self.d.step(NOW + 15)
        self.assertEqual(self.d.find(rid)["status"], "recording")

    def test_failed_save_blocks_stop_until_intent_saved(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.step(NOW)
        self.remux.recordings[rid]["bytes"] = 100
        with mock.patch.object(dvr, "atomic_write", side_effect=OSError("disk full")):
            out = self.d.command(self.a.who(APP), {"op": "stop", "id": rid})
        self.assertFalse(out["ok"])
        self.assertIn("save", out["error"].lower())
        self.assertEqual(self.calls("/dvr/stop"), [], "stop must not be sent without the saved intent")
        got = self.d.find(rid)
        self.assertEqual(got["status"], "recording")
        self.assertIsNone(got.get("stop_pending"))
        out = self.d.command(self.a.who(APP), {"op": "stop", "id": rid})
        self.assertTrue(out["ok"])
        self.assertEqual(self.d.find(rid)["status"], "done")

    def test_failed_save_blocks_delete_until_intent_saved(self):
        rid = "4" * 32
        self.add_done(rid, 300, NOW - 100)
        with mock.patch.object(dvr, "atomic_write", side_effect=OSError("disk full")):
            out = self.d.command(self.a.who(APP), {"op": "delete", "id": rid})
        self.assertFalse(out["ok"])
        self.assertIn("save", out["error"].lower())
        self.assertEqual(self.calls("/dvr/delete"), [], "delete must not be sent without the saved intent")
        got = self.d.find(rid)
        self.assertIsNotNone(got)
        self.assertIsNone(got.get("delete_pending"))
        out = self.d.command(self.a.who(APP), {"op": "delete", "id": rid})
        self.assertTrue(out["ok"])
        self.assertIsNone(self.d.find(rid))
        self.assertEqual(len(self.calls("/dvr/delete")), 1)

    def test_start_intent_saved_before_request_and_reconciled_active(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        seen = {}

        def start_timeout(body):
            with open(self.d.file) as f:
                seen["saved"] = json.load(f)["recordings"][rid]
            self.remux.recordings[rid] = {"status": "recording", "bytes": 100, "duration": 2.0,
                                          "growing": True, "segments": 1}
            return 0, {"error": "TimeoutError"}

        self.remux.start_handler = start_timeout
        self.d.step(NOW)
        got = self.d.find(rid)
        self.assertEqual(got["status"], "scheduled")
        self.assertTrue(got.get("start_pending"))
        self.assertTrue(seen["saved"].get("start_pending"), "start intent persisted before /dvr/start")
        # Startup after the window, with the committed recording active in remux: stop it, don't miss it.
        self.remux.start_handler = None
        self.remux.calls.clear()
        restarted = self.make_dvr()
        restarted.reconcile(NOW + 1000 + 300 + 10)
        self.assertEqual([c[1] for c in self.remux.calls if c[0] == "POST"], ["/dvr/stop"])
        done = restarted.find(rid)
        self.assertEqual((done["status"], done["error"]), ("done", None))

    def test_reconcile_interrupted_scheduled_state_finalizes_not_missed(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.records[rid]["start_pending"] = NOW - 5
        self.d._save()
        self.remux.recordings[rid] = {"status": "interrupted", "bytes": 60, "duration": 4.0,
                                      "growing": False, "segments": 1}
        self.remux.calls.clear()
        restarted = self.make_dvr()
        restarted.reconcile(NOW + 2000)
        self.assertEqual([c[1] for c in self.remux.calls if c[0] == "POST"], ["/dvr/stop"])
        got = restarted.find(rid)
        self.assertEqual((got["status"], got["error"]), ("done", None))

    def test_reconcile_terminal_state_prevents_missed(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.remux.recordings[rid] = {"status": "done", "bytes": 80, "duration": 5.0,
                                      "growing": False, "segments": 1}
        self.remux.calls.clear()
        restarted = self.make_dvr()
        restarted.reconcile(NOW + 2000)
        got = restarted.find(rid)
        self.assertEqual((got["status"], got["error"]), ("done", None))
        self.assertEqual([c[1] for c in self.remux.calls if c[0] == "POST"], [])

    def test_cancel_scheduled_reconciles_remux_and_keeps_record_on_delete_failure(self):
        rec = self.schedule({"op": "schedule", "title": "Future", "channel_id": "ch1",
                             "start": NOW + 100, "stop": NOW + 1000})["recording"]
        rid = rec["id"]
        self.d.records[rid]["start_pending"] = NOW - 5
        self.d._save()
        self.remux.recordings[rid] = {"status": "recording", "bytes": 200, "duration": 3.0,
                                      "growing": True, "segments": 1}
        self.remux.delete_handler = lambda body: (0, {"error": "TimeoutError"})
        self.remux.calls.clear()
        out = self.d.command(self.a.who(APP), {"op": "stop", "id": rid})
        self.assertFalse(out["ok"])
        self.assertEqual([c[1] for c in self.remux.calls], ["/dvr/status", "/dvr/delete"],
                         "cancel checks remux and asks it to remove a committed recording")
        got = self.d.find(rid)
        self.assertIsNotNone(got)
        self.assertEqual(got["status"], "recording", "reconciled to the committed start")
        self.assertTrue(got.get("delete_pending"))
        self.remux.delete_handler = None
        self.d.step(NOW + 15)
        self.assertIsNone(self.d.find(rid))
        self.assertNotIn(rid, self.remux.recordings)

    def test_status_failure_blocks_prune_and_defers_start(self):
        d = self.make_dvr(max_bytes=1000)
        self.d = d
        rec = d.schedule(self.a.who(APP), {"op": "schedule", "title": "New", "channel_id": "ch1",
                                           "start": NOW, "stop": NOW + 1000}, now=NOW - 1)
        rid = rec["id"]
        old = "a" * 32
        self.add_done(old, 2000, NOW - 100)
        self.assertTrue(d._refresh_status(NOW - 1), "old snapshot saw 2000 bytes over the cap")
        self.assertEqual(d.used_bytes, 2000)
        self.remux.status_fail = True
        self.remux.calls.clear()
        d.step(NOW)
        self.assertEqual([c for c in self.remux.calls if c[1] == "/dvr/delete"], [], "no prune on stale bytes")
        self.assertIsNotNone(d.find(old))
        self.assertIn(old, self.remux.recordings)
        got = d.find(rid)
        self.assertEqual((got["status"], got["error"]), ("scheduled", None), "start deferred while usage unknown")
        self.assertEqual([c for c in self.remux.calls if c[1] == "/dvr/start"], [])
        # The pre-start check itself also defers rather than pruning from the stale snapshot.
        self.assertFalse(d._start_recording(got, NOW))
        self.assertEqual(d.find(rid)["status"], "scheduled")
        self.assertEqual([c for c in self.remux.calls if c[1] == "/dvr/delete"], [])
        # Disk usage dropped below the cap once status works: start proceeds, the old file stays.
        self.remux.recordings[old]["bytes"] = 500
        self.remux.status_fail = False
        d.step(NOW + 15)
        self.assertEqual(d.find(rid)["status"], "recording")
        self.assertIsNotNone(d.find(old))


class ConnectionsAndRestart(Base):
    def test_connection_gating_fresh_once_then_cached_and_new_false(self):
        self.full_val = True
        replies = [(409, {"error": "the channel isn't open"}), (200, {"ok": True, "status": "recording"})]
        self.remux.start_handler = lambda body: replies.pop(0) if replies else None
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        self.d.step(NOW)
        self.assertEqual(self.d.find(rec["id"])["status"], "scheduled", "409 retries cleanly")
        self.assertEqual([c[0] for c in self.conns_calls], [True, False])
        self.assertIs(self.conns_calls[0][1], self.src_obj)
        self.assertFalse(self.calls("/dvr/start")[0][2]["new"])
        self.d.step(NOW + 15)
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")
        self.assertEqual([c[0] for c in self.conns_calls], [True, False, False], "fresh check only once")
        self.assertEqual(len(self.calls("/dvr/start")), 2)

    def test_new_true_when_provider_has_room(self):
        rec = self.schedule({"op": "schedule", "title": "Show", "channel_id": "ch1",
                             "start": NOW, "stop": NOW + 1000})["recording"]
        self.d.step(NOW)
        self.assertTrue(self.calls("/dvr/start")[0][2]["new"])
        self.assertEqual(self.d.find(rec["id"])["status"], "recording")

    def test_restart_resumes_within_window_and_finalizes_past_window(self):
        rec = self.schedule({"op": "schedule", "title": "Still on", "channel_id": "ch1",
                             "start": NOW - 500, "stop": NOW + 500})["recording"]
        self.d.step(NOW - 120)
        self.assertTrue(self.d.find(rec["id"])["status"] == "recording")
        # The sidecar restarted: the recording is interrupted on disk, still inside its window.
        self.remux.recordings[rec["id"]] = {"status": "interrupted", "bytes": 123, "duration": 4.0,
                                            "growing": False, "segments": 1}
        restarted = self.make_dvr()
        restarted.reconcile(NOW)
        self.assertEqual(self.calls("/dvr/start")[-1][2]["rec_id"], rec["id"])
        self.assertEqual(restarted.find(rec["id"])["status"], "recording")
        # It ended while the server was down: finalize it on disk with /dvr/stop, don't restart it.
        self.remux.calls.clear()
        self.remux.recordings[rec["id"]] = {"status": "interrupted", "bytes": 321, "duration": 12.0,
                                            "growing": False, "segments": 2}
        late = self.make_dvr()
        late.reconcile(NOW + 1000)
        self.assertEqual([c[1] for c in self.remux.calls if c[0] == "POST"], ["/dvr/stop"])
        got = late.find(rec["id"])
        self.assertEqual((got["status"], got["growing"], got["bytes"]), ("done", False, 321))

    def test_restart_does_not_resume_finished_recording(self):
        rec = self.schedule({"op": "schedule", "title": "Done", "channel_id": "ch1",
                             "start": NOW - 500, "stop": NOW + 500})["recording"]
        self.d.step(NOW - 120)
        self.remux.recordings[rec["id"]] = {"status": "done", "bytes": 99, "duration": 20.0,
                                            "growing": False, "segments": 2}
        restarted = self.make_dvr()
        restarted.reconcile(NOW)
        self.assertEqual(self.calls("/dvr/start")[-1][2]["rec_id"], rec["id"])  # from the first start
        self.assertEqual([c for c in self.remux.calls if c[1] == "/dvr/stop"], [])
        got = restarted.find(rec["id"])
        self.assertEqual((got["status"], got["bytes"]), ("done", 99))


class Endpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"
        cls.dir = tempfile.mkdtemp()
        cls.board = FakeBoard()
        cls.remux = FakeRemux()
        cls.live = [{"id": "ch1", "t": "ESPN", "epg": "espn.us", "ar": 2}]
        cls.d = dvr.Dvr(cls.dir, server.ACCESS, cls.board, remux_url="http://remux.invalid", port=9193,
                        max_bytes=100 * dvr.GB, keep_days=14, get_streams=lambda: {}, get_live=lambda: cls.live,
                        provider_conns=lambda fresh=False, src=None: {"active": 0, "max": 4},
                        full=lambda n, kind=None: False, playlist=lambda cid, v=None: (None, None),
                        internal_pass=lambda: "admin.TESTPASS", http=cls.remux, now=lambda: NOW)
        cls.patch = mock.patch.object(server, "DVR", cls.d)
        cls.patch.start()
        cls.bob_key = server.ACCESS.add("bob")
        cls.bob = server.ACCESS.who(cls.bob_key)
        cls.app = server.ACCESS.who(APP)
        cls.app_pass = server.ACCESS.play_pass(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        cls.httpd.shutdown()
        server.ACCESS.revoke("bob")

    def request(self, method, path, headers=None, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw, code = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, code = e.read(), e.code
        try:
            return code, json.loads(raw or b"null")
        except ValueError:
            return code, raw

    def get(self, path, headers=None):
        return self.request("GET", path, headers)

    def post(self, path, body, headers=None):
        return self.request("POST", path, headers, body)

    def test_play_dvr_auth_and_shape(self):
        rec = self.d.schedule(self.app, {"op": "schedule", "title": "My Recording", "channel_id": "ch1",
                                         "start": NOW, "stop": NOW + 600}, now=NOW - 500)
        rid = rec["id"]
        body = {"playlist": "/dvr/should/not/leak.m3u8"}
        q = urllib.parse.urlencode({"p": self.app_pass})
        code, got = self.get(f"/play/dvr/{rid}?{q}")
        self.assertEqual(code, 200)
        self.assertEqual(set(got), {"id", "title", "channel", "duration", "growing", "status"})
        self.assertEqual((got["id"], got["title"], got["channel"], got["status"]),
                         (rid, "My Recording", "ESPN", "scheduled"))
        self.assertNotIn("path", json.dumps(got))
        self.assertEqual(self.get(f"/play/dvr/{rid}?p=bad")[0], 403)
        self.assertEqual(self.get(f"/play/dvr/{rid}?p={urllib.parse.quote(self.app_pass)}",
                                  {"X-Forwarded-For": "1.2.3.4"})[0], 403, "local callers only")
        bob_pass = server.ACCESS.play_pass(self.bob)
        self.assertEqual(self.get(f"/play/dvr/{rid}?p={urllib.parse.quote(bob_pass)}")[0], 403,
                         "someone else's pass can't play it")
        self.assertEqual(self.get(f"/play/dvr/{rid}", {"X-Key": ADMIN})[0], 200, "admin key")
        self.assertEqual(self.get(f"/play/dvr/{rid}", {"X-Key": ADMIN, "X-Forwarded-For": "1.2.3.4"})[0], 200)
        self.assertEqual(self.get(f"/play/dvr/{'0' * 32}?p={urllib.parse.quote(self.app_pass)}")[0], 404)
        server.ACCESS.set_flag("dvr", False)
        try:
            self.assertEqual(self.get(f"/play/dvr/{rid}?p={urllib.parse.quote(self.app_pass)}")[0], 403)
        finally:
            server.ACCESS.set_flag("dvr", True)
        # Revoking the owner's key cuts off its link.
        carol_key = server.ACCESS.add("carol")
        carol = server.ACCESS.who(carol_key)
        carol_pass = server.ACCESS.play_pass(carol)
        crec = self.d.schedule(carol, {"op": "schedule", "title": "Carol's", "channel_id": "ch1",
                                       "start": NOW, "stop": NOW + 600}, now=NOW - 500)
        self.assertEqual(self.get(f"/play/dvr/{crec['id']}?p={urllib.parse.quote(carol_pass)}")[0], 200)
        server.ACCESS.revoke("carol")
        self.assertEqual(self.get(f"/play/dvr/{crec['id']}?p={urllib.parse.quote(carol_pass)}")[0], 403)

    def test_dvr_get_and_post_ownership(self):
        self.assertEqual(self.get("/dvr")[0], 401, "guest key needed")
        code, got = self.post("/dvr", {"op": "schedule", "title": "Bob's", "channel_id": "ch1",
                                       "start": NOW + 100, "stop": NOW + 600}, {"X-Key": self.bob_key})
        self.assertEqual(code, 200)
        rid = got["id"]
        self.assertEqual(code, 200)
        bob_list = self.get("/dvr", {"X-Key": self.bob_key})[1]
        self.assertEqual([r["id"] for r in bob_list["recordings"]], [rid])
        self.assertEqual(set(bob_list), {"recordings", "used_bytes", "free_bytes", "max_bytes", "keep_days"})
        app_list = self.get(f"/dvr?key={APP}")[1]
        self.assertNotIn(rid, [r["id"] for r in app_list["recordings"]], "each key sees only its own")
        admin_list = self.get("/dvr", {"X-Key": ADMIN})[1]
        self.assertIn(rid, [r["id"] for r in admin_list["recordings"]])
        self.assertEqual(self.post("/dvr", {"op": "stop", "id": rid}, {"X-Key": APP})[0], 403)
        # unknown op on a real recording is 400; a missing one is 404
        self.assertEqual(self.post("/dvr", {"op": "nope", "id": rid}, {"X-Key": self.bob_key})[0], 400)
        self.assertEqual(self.post("/dvr", {"op": "delete", "id": rid}, {"X-Key": self.bob_key})[0], 200)
        self.assertNotIn(rid, [r["id"] for r in self.get("/dvr", {"X-Key": self.bob_key})[1]["recordings"]])
        timed_key = server.ACCESS.add("timed-dvr", ttl=60)
        try:
            code, body = self.post("/dvr", {"op": "schedule", "title": "Timed", "channel_id": "ch1",
                                            "start": NOW + 100, "stop": NOW + 600}, {"X-Key": timed_key})
            self.assertEqual(code, 403)
            self.assertIn("permanent", body["error"])
        finally:
            server.ACCESS.revoke("timed-dvr")
        self.assertEqual(self.post("/dvr", {"op": "delete", "id": "0" * 32}, {"X-Key": APP})[0], 404)

    def test_failed_stop_and_delete_report_failure_over_http(self):
        rec = self.d.schedule(self.app, {"op": "schedule", "title": "Slow stop", "channel_id": "ch1",
                                         "start": NOW, "stop": NOW + 1000}, now=NOW - 1)
        rid = rec["id"]
        self.d._refresh_status(NOW)
        self.d._start_recording(self.d.records[rid], NOW)
        self.remux.recordings[rid]["bytes"] = 100
        self.remux.stop_handler = lambda body: (0, {"error": "TimeoutError"})
        try:
            code, body = self.post("/dvr", {"op": "stop", "id": rid}, {"X-Key": APP})
            self.assertEqual(code, 502)
            self.assertFalse(body["ok"])
            self.assertIn(rid, [r["id"] for r in body["recordings"]])
            self.assertTrue(self.d.find(rid).get("stop_pending"))
            self.remux.stop_handler = None
            self.d.step(NOW + 10)
            self.assertEqual(self.d.find(rid)["status"], "done")
            self.remux.delete_handler = lambda body: (0, {"error": "TimeoutError"})
            code, body = self.post("/dvr", {"op": "delete", "id": rid}, {"X-Key": APP})
            self.assertEqual(code, 502)
            self.assertFalse(body["ok"])
            self.assertIn(rid, [r["id"] for r in body["recordings"]])
            self.remux.delete_handler = None
            code, body = self.post("/dvr", {"op": "delete", "id": rid}, {"X-Key": APP})
            self.assertEqual((code, body["ok"]), (200, True))
            self.assertNotIn(rid, [r["id"] for r in body["recordings"]])
        finally:
            self.remux.stop_handler = self.remux.delete_handler = None
        server.ACCESS.set_flag("dvr", False)
        try:
            self.assertEqual(self.get("/dvr", {"X-Key": APP})[0], 403)
            self.assertEqual(self.post("/dvr", {"op": "keep", "id": rid}, {"X-Key": APP})[0], 403)
        finally:
            server.ACCESS.set_flag("dvr", True)

    def test_from_and_sessions_know_dvr(self):
        rec = self.d.schedule(self.app, {"op": "schedule", "title": "Holiday Show", "channel_id": "ch1",
                                         "start": NOW, "stop": NOW + 600}, now=NOW - 500)
        rid = rec["id"]
        q = urllib.parse.urlencode({"p": self.app_pass})
        self.assertEqual(self.get(f"/from/dvr/{rid}?{q}"), (200, {"from": "DVR"}))
        side = {"active": 1, "max": 4, "sessions": [
            {"id": "dddd4444", "path": "hls", "src": {"kind": "dvr", "id": rid}, "uid": "app", "title": "",
             "ip": "1.2.3.4", "ua": "iPhone app", "started": 100, "idle": 0, "bytes": 100, "rate": 1000,
             "video": "copy", "audio": "aac", "fx": "", "dur": 0, "alive": True}]}
        desc = server.describe_sessions(side, {"active": 1, "max": 4}, NOW)
        self.assertEqual(desc["sessions"][0]["title"], "Holiday Show")
        self.assertEqual(desc["other"], 1, "a DVR recording isn't one of the provider's sessions")

    def test_past_route_and_snapshot(self):
        old_snap, old_guide = dict(server.STATE.snapshots), server.STATE.guide
        old_rows = server.STATE.rows.get("live")
        old_tagger = server.STATE.tagger
        try:
            server.STATE.rows["live"] = [{"id": "ch1", "t": "ESPN", "epg": "espn.us", "ar": 2},
                                         {"id": "ch2", "t": "TNT", "epg": "epgenius:7", "ar": 1}]
            self.assertEqual(server.STATE.archive_epg_ids(), {"espn.us", "epgenius:7"})
            server.STATE.guide = {"espn.us": [(NOW - 5 * HOUR, NOW - 4 * HOUR, "Past ESPN Show", "")],
                                  "epgenius:7": [(NOW - 30 * HOUR, NOW - 29 * HOUR, "Too Old TNT", ""),
                                                 (NOW - 2 * HOUR, NOW - HOUR, "Past TNT Show", "")]}
            with mock.patch.object(server, "now_ts", lambda: NOW):
                server.STATE.build_past()
            code, body = self.get(f"/past?key={APP}")
            self.assertEqual(code, 200)
            self.assertEqual(body["kind"], "past")
            titles = {r[1] for r in body["rows"]}
            self.assertIn("Past ESPN Show", titles)
            self.assertIn("Past TNT Show", titles)
            self.assertNotIn("Too Old TNT", titles, "ar=1 only keeps 24 h")
            server.ACCESS.set_flag("catchup", False)
            self.assertEqual(self.get(f"/past?key={APP}")[0], 403)
        finally:
            server.ACCESS.set_flag("catchup", True)
            server.STATE.snapshots, server.STATE.guide = old_snap, old_guide
            if old_rows is None:
                server.STATE.rows.pop("live", None)
            else:
                server.STATE.rows["live"] = old_rows
            server.STATE.tagger = old_tagger

    def test_dvr_helper_sources(self):
        # internal pass is a valid pass for a key on this server.
        p = server.internal_play_pass()
        self.assertTrue(server.ACCESS.pass_state(p)[0])
        old_rows, old_variants = server.STATE.rows.get("live"), dict(server.STATE.variants.get("live") or {})
        try:
            server.STATE.rows["live"] = self.live
            server.STATE.variants["live"] = {"ch1": [{"stream_id": 1, "quality": "HD", "s": 0}]}
            src, n = server.dvr_playlist("ch1", None)
            self.assertEqual(n, 0)
            self.assertIs(src, server.SOURCES[0] if server.SOURCES else None)
        finally:
            if old_rows is None:
                server.STATE.rows.pop("live", None)
            else:
                server.STATE.rows["live"] = old_rows
            server.STATE.variants["live"] = old_variants


class BasicAuth(unittest.TestCase):
    def test_internal_play_pass_resolves_basic_owner_identity(self):
        d = tempfile.mkdtemp()
        a = access.Access(d, basic={"me:pw"}, environ={})
        who = a.who_basic("me:pw")
        self.assertEqual(who["id"], "b-me")
        was_auth, was_access, was_basic = server.AUTH, server.ACCESS, server.BASIC_AUTH
        server.AUTH, server.BASIC_AUTH = "basic", {"me:pw"}
        server.ACCESS = a
        try:
            p = server.internal_play_pass(who["id"])
            self.assertEqual(a.pass_state(p), ("b-me", "ok"), "Basic user gets a pass for the recorder")
            # A Basic-only server with no admin/app/named key also resolves a fallback pass.
            fallback = server.internal_play_pass()
            self.assertEqual(a.pass_state(fallback), ("b-me", "ok"))
            # The DVR builds its channel URL with the scheduling owner's pass.
            seen = []
            remux = FakeRemux()
            dvr_obj = dvr.Dvr(tempfile.mkdtemp(), a, FakeBoard(), remux_url="http://remux.invalid", port=9193,
                              max_bytes=100 * dvr.GB, keep_days=14, get_live=lambda: [{"id": "ch1", "t": "ESPN"}],
                              internal_pass=lambda uid=None: seen.append(uid) or server.internal_play_pass(uid),
                              http=remux, now=lambda: NOW)
            rec = dvr_obj.schedule(who, {"op": "schedule", "title": "Basic", "channel_id": "ch1",
                                         "start": NOW, "stop": NOW + 100}, now=NOW)
            dvr_obj.step(NOW)
            start = [c for c in remux.calls if c[1] == "/dvr/start"][0][2]
            self.assertIn(who["id"], seen)
            got_pass = urllib.parse.parse_qs(urllib.parse.urlsplit(start["src"]).query)["p"][0]
            self.assertEqual(a.pass_state(got_pass), ("b-me", "ok"))
            self.assertEqual(dvr_obj.find(rec["id"])["status"], "recording")
        finally:
            server.AUTH, server.ACCESS, server.BASIC_AUTH = was_auth, was_access, was_basic


if __name__ == "__main__":
    unittest.main()
