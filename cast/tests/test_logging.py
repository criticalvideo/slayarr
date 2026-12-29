"""Debug Logging Mode, the cast container's own part: the lines it prints (what's in them, and what
never is), the state changes each protocol reader tells the cast, and the debug switch."""

import os
import re
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import airplay  # noqa: E402
import chromecast  # noqa: E402
import helper  # noqa: E402
import roku  # noqa: E402
import server  # noqa: E402
from test_cast import PLAY_TV, FakeAirPlayTV, FakeConverter, FakeRoku  # noqa: E402


class Lines(list):
    """log()'s prints, and nothing else's."""

    def __call__(self, *a, **k):
        self.append(" ".join(str(x) for x in a))


class Logged(unittest.TestCase):
    def setUp(self):
        for s in list(server.SESSIONS.values()):
            s.on_state = None  # a TV's own poller left running by a test before: off
        self.out = Lines()
        self.patch = patch.object(server, "print", self.out)
        self.patch.start()
        self.saved = dict(server._debug), server._DEBUG_ENV
        server._debug.update(on=False, until=0.0, checked=0.0)
        server._DEBUG_ENV = False

    def tearDown(self):
        self.patch.stop()
        server._debug.update(self.saved[0])
        server._DEBUG_ENV = self.saved[1]

    def waited(self, want, tries=400):
        for _ in range(tries):
            if want():
                return True
            time.sleep(0.01)
        return want()


class TestLines(Logged):
    def test_a_line_says_when_it_is_and_what_made_it(self):
        server.log("hello")
        self.assertRegex(self.out[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z cast hello$")

    def test_secrets_never_reach_a_line(self):
        for said, secret in [
            ("GET /cast/play?device=x&key=SUPERSECRET&t=3", "SUPERSECRET"),
            ("https://tv.example/idx/play/movie/77?p=PASSPASS&t=3", "PASSPASS"),
            ("http://someone:pass@10.0.0.5/remux/x", "someone"),
            ("https://prov.example/get.php?username=bob&password=hunter2", "bob"),
            ("https://prov.example/get.php?username=bob&password=hunter2", "hunter2"),
            ("http://prov.example/live/12345/ABCDEF/999.ts?token=zzz", "12345"),
            ("http://prov.example/live/12345/ABCDEF/999.ts", "ABCDEF"),
            ("provider http://prov.example/movie/bob/hunter2/12.mkv", "bob"),
            ("X-Key=SECRET1 /helper", "SECRET1"),
            ("X-Key: SECRET2 /helper", "SECRET2"),
            ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
            ("X-Plex-Token=abcdef123456", "abcdef123456"),
        ]:
            line = server.scrub(said)
            self.assertNotIn(secret, line, (said, line))
            self.assertIn("…", line, (said, line))

    def test_the_converter_s_own_fields_are_not_taken_for_secrets(self):
        said = "D [abc123] rebuffer: since_poll=1 since_seg=2 reserve=3.0"
        self.assertEqual(server.scrub(said), said)

    def test_dlog_is_only_while_debug_is_on(self):
        server.dlog("quiet")
        self.assertEqual(list(self.out), [])
        server._debug.update(on=True, until=time.time() + 60, checked=time.time())
        server.dlog("loud")
        self.assertTrue(self.out[-1].endswith("cast D loud"), self.out)

    def test_the_env_or_a_timed_switch_with_debug_log_unset(self):
        server._DEBUG_ENV = True
        self.assertTrue(server.debug_on())  # never asked: DEBUG_LOG
        server._debug.update(checked=time.time(), on=False)  # asked: the indexer's answer
        self.assertFalse(server.debug_on())
        server._DEBUG_ENV = False
        server._debug.update(on=True, until=time.time() - 1)
        self.assertFalse(server.debug_on())  # its time is up: not stuck on
        server._debug.update(until=time.time() + 60)
        self.assertTrue(server.debug_on())

    def test_a_timed_switch_runs_out_when_the_indexer_stops_answering(self):
        # The indexer said "on until then". It stops answering: nothing changes, and it still ends.
        server._debug.update(on=True, until=time.time() + 0.2, checked=time.time())
        self.assertTrue(server.debug_on())
        time.sleep(0.25)
        server.answered({})  # no one answered
        self.assertFalse(server.debug_on())
        server.answered({"debug": "1", "debug_until": time.time() - 1})  # the indexer: until then
        self.assertFalse(server.debug_on())
        server.answered({"debug": True})
        self.assertTrue(server.debug_on())

    def test_an_indexer_without_debug_field_keeps_debug_env_on(self):
        server._DEBUG_ENV = True
        self.assertTrue(server.debug_on())
        self.assertTrue(server.answered({"role": "guest"}))
        self.assertTrue(server.debug_on())

    def test_a_page_that_went_away_is_not_a_traceback(self):
        class Gone:
            def write(self, body):
                raise BrokenPipeError(32, "Broken pipe")

        class Answers:
            close_connection = False

            def send_response(self, *a):
                pass

            def send_header(self, *a):
                pass

            def end_headers(self):
                pass
        h = server.Handler.__new__(server.Handler)
        h.wfile, h.headers, h.rfile = Gone(), {}, Answers()
        h.requestline, h.command, h.request_version = "GET /health HTTP/1.1", "GET", "HTTP/1.1"
        h.json(200, {"devices": 0, "casts": 0})  # it comes back, quietly
        self.assertTrue(h.close_connection)


class TestStates(Logged):
    """Each protocol reader tells the cast every state it comes to, once, and nothing else."""

    def got(self, session):
        got = []
        session.on_state = lambda st: got.append(st)
        return got

    def test_chromecast_says_each_change_once(self):
        s = chromecast.Session("127.0.0.1")
        got = self.got(s)
        s._media({"playerState": "PLAYING", "currentTime": 10, "mediaSessionId": 3})
        self.assertTrue(self.waited(lambda: len(got) == 1))
        s._media({"playerState": "PLAYING", "currentTime": 12})  # the same word again: not a change
        s._media({"playerState": "BUFFERING", "currentTime": 12})
        s._media({"playerState": "PLAYING", "currentTime": 13})
        self.assertTrue(self.waited(lambda: len(got) == 3))
        time.sleep(0.05)
        self.assertEqual([st["state"] for st in got], ["playing", "buffering", "playing"])
        self.assertEqual(got[-1]["time"], 13)  # its own position, not ours extrapolated

    def test_airplay_polling_its_volume_is_no_state(self):
        # The poll answers {volume: 9}: a callback given it for every field took "volume" for "state".
        s = airplay.Session("127.0.0.1", 1, PLAY_TV, "Fake TV")
        got = self.got(s)
        s._set(state="playing", time=5)
        s._set(**{"volume": 9})
        self.assertTrue(self.waited(lambda: len(got) == 1))
        time.sleep(0.05)
        self.assertEqual([st["state"] for st in got], ["playing"])
        self.assertEqual(s.state["volume"], 9)

    def test_roku_says_each_change_once(self):
        s = roku.Session("127.0.0.1", "Fake Roku")
        got = self.got(s)
        for st in ("buffering", "playing", "paused", "playing"):
            s._set(state=st, time=1)
        self.assertTrue(self.waited(lambda: len(got) == 4))
        time.sleep(0.05)
        self.assertEqual([st["state"] for st in got], ["buffering", "playing", "paused", "playing"])


class TestCast(Logged):
    """A cast on a fake TV: its lines, its stats, its label, what the converter is asked."""

    def setUp(self):
        super().setUp()
        airplay.POLL = 0.02
        self.short = server.SNAPSHOT_IN
        server.SNAPSHOT_IN = 0.1  # not 2 s: it's a wait, and the line comes after it
        self.conv, self.tv = FakeConverter(), FakeAirPlayTV()
        self.dev = {"id": "tv1", "name": "Fake TV", "kind": "airplay", "host": "127.0.0.1", "port": self.tv.port,
                    "features": self.tv.features, "model": ""}
        self.base_for, server.base_for = server.base_for, lambda dev: self.conv.base
        server.CASTS.clear()
        server.SESSIONS.clear()
        self.items = server.cast_items({"items": [{"src": "https://tv.example/idx/play/movie/one?p=pass", "title": "One", "ref": {"id": "one"}}]})
        self.c = server.CASTS["tv1"] = server.Cast(self.dev, self.items)
        self.st = self.c.start(0)

    def tearDown(self):
        server.base_for, server.SNAPSHOT_IN = self.base_for, self.short
        for s in server.SESSIONS.values():
            s.close()
        server.SESSIONS.clear()
        server.CASTS.clear()
        super().tearDown()

    def quiet_tv(self):
        """The TV's own poller off: what the test says is what's on."""
        for s in server.SESSIONS.values():
            s.on_state = None

    def mine(self):
        return [ln for ln in self.out if f"[{self.c.label}]" in ln]

    def test_the_label_is_on_a_new_line_and_the_sid_is_never_there(self):
        c = self.c
        self.assertRegex(c.label, r"^[0-9a-f]{6}$")
        self.assertEqual(self.conv.asked("/remux/hls/start")[0]["tag"], c.label)
        c.seen = {"time": 1, "duration": 600}
        self.quiet_tv()
        self.waited(lambda: c.st == "playing", tries=80)
        c._state({"state": "paused", "time": 2})
        c.control("pause")
        c.end(tell_tv=False)
        lines = [ln for ln in self.mine() if "[D]" not in ln]
        self.assertTrue(any("cast to Fake TV" in ln for ln in lines), self.out)
        self.assertTrue(any("-> paused" in ln for ln in lines), lines)
        self.assertTrue(any(": pause" in ln for ln in lines), lines)
        self.assertFalse(any(c.sid and c.sid in ln for ln in self.out), self.out)  # never the sid

    def test_startup_then_a_rebuffer_then_how_long_it_took(self):
        c = self.c
        self.quiet_tv()
        c._state({"state": "idle", "idle_reason": "INTERRUPTED", "time": 0})
        c._state({"state": "buffering", "time": 30})
        c._state({"state": "playing", "time": 30})
        c.played = True
        c._state({"state": "buffering", "time": 33})
        time.sleep(0.61)  # a rebuffer of about 0.6 s
        c._state({"state": "playing", "time": 34})
        lines = self.mine()
        self.assertTrue(any("-> startup" in ln for ln in lines), lines)  # the first buffering is the start
        self.assertTrue(any("-> rebuffer" in ln for ln in lines), lines)
        self.assertTrue(any(re.search(r"buffering -> playing .*after 0\.[56]s buffering", ln) for ln in lines), lines)
        self.assertEqual((c.rebuffers, c.errors), (1, 0))
        self.assertGreaterEqual(c.longest, 0.5)

    def test_a_flapping_tv_is_one_line_a_minute(self):
        c = self.c
        c._state({"state": "playing", "time": 1})
        for i in range(40):
            c._state({"state": "buffering" if i % 2 else "playing", "time": 2 + i})
        time.sleep(0.1)
        flapping = [ln for ln in self.out if "flapping" in ln]
        self.assertEqual(len(flapping), 1, self.out)
        self.assertIn("rebuffers", flapping[0])

    def test_a_rebuffer_asks_the_converter_what_it_had(self):
        c = self.c
        self.quiet_tv()
        server._debug.update(on=True, until=time.time() + 60, checked=time.time())
        c._state({"state": "buffering", "time": 0})
        c._state({"state": "playing", "time": 1})
        c.played = True
        c._state({"state": "buffering", "time": 3})
        got = self.waited(lambda: any("rebuffer:" in ln for ln in self.out), tries=400)
        self.assertTrue(got, (c.label, c.sid, c.base, c.st, server.debug_on(), self.mine()))
        self.assertIn("reserve=", [ln for ln in self.out if "rebuffer:" in ln][0])
        self.assertTrue(any(re.search(r"D \[.*\] rebuffer: .*reserve=", ln) for ln in self.out), self.out)

    def test_a_finished_cast_says_how_it_went(self):
        c = self.c
        c.seen = {"time": 300, "duration": 600}
        c._state({"state": "playing", "time": 1})
        c._state({"state": "buffering", "time": 2})
        c._state({"state": "error", "error": "the TV stopped", "time": 2})
        c.end(tell_tv=False)
        line = [ln for ln in self.out if "ended after" in ln][0]
        self.assertIn(f"[{c.label}] Fake TV: 'One' ended after", line)
        self.assertIn("1 rebuffers", line)
        self.assertIn("1 errors", line)
        self.assertIn("playing 50%", line)

    def test_debug_samples_where_the_tv_is_against_the_clock(self):
        c = self.c
        self.assertTrue(self.waited(lambda: c.st == "playing", tries=80))
        server._debug.update(on=True, until=time.time() + 60, checked=time.time())
        self.quiet_tv()
        c.last_sample, c.played = 0.0, True
        c.tick()
        self.assertTrue(any(re.search(r"D \[.*\] Fake TV pos=.*state=playing", ln) for ln in self.out), self.out)


class TestRokuStates(Logged):
    def test_a_roku_playing_tells_the_cast(self):
        poll, port = roku.Session.POLL, roku.PORT
        roku.Session.POLL = 0.05
        tv = FakeRoku()
        roku.PORT = tv.port
        conv = FakeConverter()
        base_for, server.base_for = server.base_for, lambda dev: conv.base
        try:
            dev = server.roku_device(roku.device("127.0.0.1"))
            items = server.cast_items({"items": [{"src": "https://tv.example/idx/play/movie/one?p=pass", "title": "One"}]})
            c = server.CASTS[dev["id"]] = server.Cast(dev, items)
            c.start(0)
            self.assertTrue(self.waited(lambda: any("(roku)" in ln for ln in self.out), tries=100), self.out)
        finally:
            server.base_for = base_for
            server.CASTS.clear()
            for s in server.SESSIONS.values():
                s.close()
            server.SESSIONS.clear()
            roku.Session.POLL, roku.PORT = poll, port


class TestHelpTimings(Logged):
    def test_a_helper_s_order_is_timed_in_debug_and_never_its_words(self):
        server._debug.update(on=True, until=time.time() + 60, checked=time.time())
        h = helper.Helper("board0001")
        h.told({"name": "Billy"})  # it called in a moment ago
        timer = threading.Timer(0.05, lambda: h.told({"did": 1, "answer": {"state": "playing", "title": "a secret show"}}))
        timer.daemon = True
        timer.start()
        h.ask({"tv": "abc"}, timeout=2)
        lines = [ln for ln in self.out if "railgun board0001" in ln]
        self.assertTrue(any("done after" in ln for ln in lines), self.out)
        self.assertFalse(any("secret" in ln for ln in self.out), self.out)  # never the answer


class TestQuietLooking(Logged):
    def test_looking_says_nothing_while_the_tvs_are_the_same(self):
        """A line only when the TVs change, and one that says a look happened (debug only)."""
        real = server.look, dict(server.DEVICES), server.time.sleep
        rounds = []
        had = {"a": {"id": "a", "name": "Living Room TV 2", "kind": "chromecast"}}

        class Stop(Exception):
            pass

        def look(may_sweep=False):
            rounds.append(1)
            return list(server.DEVICES.values())

        def sleep(n):
            if len(rounds) >= 3:
                raise Stop
        server.time.sleep, server.look = sleep, look
        server.DEVICES.clear()
        server.DEVICES.update(had)
        try:
            try:
                server.keep_looking()
            except Stop:
                pass
            # new to it: a line (once), and the next looks unchanged: nothing more
            self.assertEqual(len(self.out), 1, self.out)
            self.assertIn("+Living Room TV 2", self.out[0])
            self.assertFalse(any("looked:" in ln for ln in self.out), self.out)  # that's debug's
        finally:
            server.look, server.time.sleep = real[0], real[2]
            server.DEVICES.clear()
            server.DEVICES.update(real[1])


if __name__ == "__main__":
    unittest.main()
