"""A paused film: /keep holds its session past HLS_IDLE without a provider connection, idle films
are kept to HLS_IDLE_MAX_BYTES of disk, and one that was let go only starts again when there's room
under MAX_SESSIONS. ffmpeg is a shell script here that writes the files it would.
Run like the others (see test_sessions.py)."""

import json
import os
import shutil
import struct
import subprocess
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

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
os.environ.setdefault("INDEXER_URL", "http://indexer.test/idx")  # as test_fx.py, whichever loads server first
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

INFO = {"video": {"stream": 0, "codec": "h264", "pix_fmt": "yuv420p", "width": 1920, "height": 1080},
        "audio": [{"index": 0, "stream": 1, "codec": "aac", "channels": 2, "default": True}],
        "subtitles": [], "duration": 1200.0, "start_time": 0.0}
SEGS = [(i * 2.0, i * 2.0 + 2.0) for i in range(600)]
MADE = 5  # segments a run makes before it hangs, still connected


def box(kind, body=b""):
    return struct.pack(">I4s", 8 + len(body), kind) + body


SEGMENT = box(b"ftyp") + box(b"moov") + box(b"moof") + box(b"mdat", b"video")
FFMPEG = ('i=$1; while [ $i -lt $(($1 + $2)) ]; do n=$(printf "r%03d_%05d.%s" $3 $i $4); cp "$5" "$n"; '
          'echo "$n,0,0" >> $(printf "r%03d.csv" $3); i=$((i + 1)); done; exec sleep 600')


class Films(unittest.TestCase):
    """A converter with room for one stream, and films to play on it."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.sample = os.path.join(self.tmp, "sample")
        with open(self.sample, "wb") as f:
            f.write(SEGMENT)
        self.runs = []  # (folder, first segment) of every ffmpeg started
        self.made = MADE
        for p in (
            mock.patch.object(server, "MAX_SESSIONS", 1),
            mock.patch.object(server, "HLS_DIR", os.path.join(self.tmp, "hls")),
            mock.patch.object(server.Handler, "resolve_src", lambda h, q: (q.get("src") or [""])[0]),
            mock.patch.object(server, "ffprobe", lambda url: dict(INFO)),
            mock.patch.object(server, "keyframe_index", lambda url: [0.0]),
            mock.patch.object(server.keyframes, "plan_segments", lambda *a, **k: SEGS),
            mock.patch.object(server, "build_vod_cmd", self.command),
            mock.patch.object(server, "drop_lease", lambda sid: None),
        ):
            p.start()
            self.addCleanup(p.stop)
        server._sessions.clear()
        server._direct_slots.clear()
        self.addCleanup(self.end)

    def end(self):
        for s in list(server._sessions.values()):
            server.retire(s)
        server._sessions.clear()
        left = set(server._direct_slots)
        server._direct_slots.clear()
        self.assertEqual(left, set())  # every place taken for a start was given back
        self.assertEqual((server._starting, server._closing), ([], []))

    def command(self, url, info, segs, j, audio, sub, hevc, folder, tag, aac=False, fx=None, piped=False, ts=False):
        if tag:
            self.runs.append((os.path.basename(folder), j))
        script = f'cd "$0" || exit 1; {FFMPEG}'
        return ["sh", "-c", script, folder, str(j), str(self.made), str(tag), "ts" if ts else "mp4", self.sample], "copy", None, "copy"

    def raw(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def get(self, path):
        status, body = self.raw(path)
        return status, json.loads(body)

    def film(self, sid, **extra):
        q = urllib.parse.urlencode({"src": f"http://src/{sid}.mkv", "sid": sid, **extra})
        status, body = self.get("/hls/start?" + q)
        self.assertEqual(status, 200, body)
        return server._sessions[sid]

    def paused(self, sid, **extra):
        """A film that played its first segments, then was paused past VOD_LET_GO."""
        s = self.film(sid, **extra)
        ext = "ts" if extra.get("ts") else "m4s"
        for i in range(MADE):
            self.assertEqual(self.raw(f"/remux/hls/{sid}/seg{i:05d}.{ext}")[0], 200)
        server.reap_once(now=s.last + server.VOD_LET_GO + 1)
        self.assertFalse(server.running(s))
        return s

    def on(self):
        """How many of the sessions' ffmpegs are running."""
        return sum(1 for s in server._sessions.values() if server.running(s))

    def together(self, *calls):
        """Runs the calls at the same moment; their answers in order."""
        out, gate = [None] * len(calls), threading.Barrier(len(calls))

        def one(k, call):
            gate.wait()
            out[k] = call()
        threads = [threading.Thread(target=one, args=x, daemon=True) for x in enumerate(calls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
            self.assertFalse(t.is_alive(), "stuck")
        return out


class Keep(Films):
    def bare(self, sid, **facts):
        s = server.Session(sid, None, None, tempfile.mkdtemp(dir=self.tmp), label=facts.pop("label", None))
        for k, v in facts.items():
            setattr(s, k, v)
        server._sessions[sid] = s
        return s

    def recording(self, sid, caller):
        return self.bare(sid, local_dvr="a" * 32, dvr_for=caller, keep_files=True)

    def test_a_paused_film_is_held_without_its_connection(self):
        s = self.film("film")
        proc, last = s.proc, s.last
        self.assertEqual(server.active_count(), 1)
        self.assertEqual(self.get("/remux/keep?sid=film"), (200, {"ok": True, "held": True}))
        self.assertEqual(s.last, last)
        server.reap_once(now=last + server.VOD_LET_GO + 1)
        self.assertIsNotNone(proc.poll())  # held or not, the provider connection goes
        self.assertEqual(server.active_count(), 0)
        s.last = last = time.time() - server.HLS_IDLE - 60
        self.assertEqual(self.get("/remux/hls/keep?sid=film"), (200, {"ok": True, "held": True}))
        server.reap_once()
        self.assertIs(server._sessions.get("film"), s)
        self.assertEqual(s.last, last)
        self.assertEqual(self.raw("/remux/hls/film/seg00002.m4s")[0], 200)  # and it plays on

    def test_goes_once_nobody_asks_to_keep_it(self):
        s = self.paused("film")
        self.get("/keep?sid=film")
        folder = s.hls_dir
        s.last -= 30
        server.reap_once(now=s.held + server.HLS_IDLE - 1)
        self.assertIn("film", server._sessions)
        server.reap_once(now=s.held + server.HLS_IDLE + 1)
        self.assertNotIn("film", server._sessions)
        self.assertFalse(os.path.exists(folder))

    def test_never_kept_goes_as_before(self):
        s = self.paused("film")
        server.reap_once(now=s.last + server.HLS_IDLE + 1)
        self.assertNotIn("film", server._sessions)

    def test_not_past_the_longest_hold(self):
        s = self.paused("film")
        s.last = time.time() - server.HLS_HOLD_MAX + 30
        self.assertEqual(self.get("/keep?sid=film")[1], {"ok": True, "held": True})
        held = s.held
        s.last -= 60
        self.assertEqual(self.get("/keep?sid=film"), (200, {"ok": False, "held": False, "expired": True}))
        self.assertEqual(s.held, held)
        server.reap_once()  # asked for a moment ago, and still too long
        self.assertNotIn("film", server._sessions)

    def test_a_recording_by_either_sid(self):
        s = self.recording("madehere", "tvsid")
        for sid in ("madehere", "tvsid"):
            s.held = 0.0
            self.assertEqual(self.get(f"/keep?sid={sid}"), (200, {"ok": True, "held": True}))
            self.assertGreater(s.held, 0)
        s.last -= server.HLS_IDLE + 60
        server.reap_once()
        self.assertIn("madehere", server._sessions)
        server.reap_once(now=s.held + server.HLS_IDLE + 1)
        self.assertNotIn("madehere", server._sessions)
        self.assertTrue(os.path.isdir(s.hls_dir))  # the recording itself stays

    def test_never_a_channel_or_a_growing_playlist(self):
        self.bare("channel", fill=mock.Mock(stopped=False, feed=None))
        self.bare("growing")
        server._sessions["stream"] = server.Session("stream", None, None)
        for sid in ("channel", "growing", "stream"):
            s = server._sessions[sid]
            self.assertEqual(self.get(f"/keep?sid={sid}"), (200, {"ok": False, "held": False}))
            self.assertEqual(s.held, 0.0)
        s = server._sessions["growing"]
        s.held = time.time()  # even so
        s.last -= server.HLS_IDLE + 1
        server.reap_once()
        self.assertNotIn("growing", server._sessions)

    def test_a_channel_is_expired_by_nothing(self):
        s = self.bare("growing")
        s.last -= server.HLS_HOLD_MAX + 1
        self.assertEqual(self.get("/keep?sid=growing"), (200, {"ok": False, "held": False}))

    def test_no_such_session(self):
        self.recording("madehere", "").label = "news7a"
        for q in ("", "?sid=", "?sid=nobody", "?sid=news7a", "?label=news7a", "?sid=../etc", "?sid=" + "a" * 65):
            self.assertEqual(self.get("/remux/keep" + q)[0], 404, q)
        self.assertEqual(self.get("/keep?sid=nobody")[1]["error"], "no such session")

    def test_a_sid_with_a_newline_isnt_one(self):
        s = self.recording("madehere\n", "tvsid\n")  # only what's asked is checked: it must not get to these
        for sid in ("madehere%0A", "tvsid%0A"):
            self.assertEqual(self.get("/remux/keep?sid=" + sid)[0], 404, sid)
        self.assertEqual(s.held, 0.0)


class Disk(Films):
    """HLS_IDLE_MAX_BYTES over the films nobody's fetching from."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(server, "HLS_IDLE_MAX_BYTES", 2500)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()

    def film_of(self, sid, idle, size=1000, **facts):
        folder = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(folder, "r001_00000.ts"), "wb") as f:
            f.truncate(size)
        s = server.Session(sid, None, None, folder)
        s.vod = server.VodHls(s, folder, SEGS, None)
        s.last = self.now - idle
        for k, v in facts.items():
            setattr(s, k, v)
        server._sessions[sid] = s
        return s

    def left(self):
        server.reap_once(now=self.now)
        return sorted(server._sessions)

    def test_oldest_first_until_it_fits(self):
        old = self.film_of("a", 400)
        self.film_of("b", 300)
        self.film_of("c", 200)
        self.film_of("d", 100)
        self.assertEqual(self.left(), ["c", "d"])
        self.assertFalse(os.path.exists(old.hls_dir))

    def test_under_the_limit_nothing_goes(self):
        self.film_of("a", 400)
        self.film_of("b", 300)
        self.assertEqual(self.left(), ["a", "b"])

    def test_held_ones_count_too(self):
        self.film_of("a", 3000, held=self.now - 10)
        self.film_of("b", 200, held=self.now - 10)
        self.film_of("c", 100, held=self.now - 10)
        self.assertEqual(self.left(), ["b", "c"])

    def test_never_one_being_watched_from_whats_made(self):
        # Back from a pause it plays minutes of made segments before ffmpeg starts again.
        s = self.film_of("watched", server.VOD_LET_GO - 5, 9000)
        self.assertFalse(server.running(s))
        self.film_of("a", 100)
        self.assertEqual(self.left(), ["a", "watched"])

    def test_never_one_thats_running(self):
        s = self.film_of("running", 100, 9000, proc=mock.Mock(poll=lambda: None))
        self.film_of("a", 100)
        self.assertEqual(self.left(), ["a", "running"])
        s.proc = None

    def test_never_a_recording(self):
        s = self.film_of("rec", 400, 9000, keep_files=True)
        self.film_of("a", 100)
        self.assertEqual(self.left(), ["a", "rec"])
        self.assertTrue(os.path.isdir(s.hls_dir))

    def test_not_one_resumed_while_they_were_measured(self):
        back = self.film_of("a", 400)
        self.film_of("b", 300)
        self.film_of("c", 200)
        measure = server._dir_bytes

        def resumed(path):
            back.last = self.now
            return measure(path)
        with mock.patch.object(server, "_dir_bytes", resumed):
            self.assertEqual(self.left(), ["a", "b", "c"])  # what's idle fits without it

    def test_zero_is_no_limit(self):
        self.film_of("a", 400, 90000)
        with mock.patch.object(server, "HLS_IDLE_MAX_BYTES", 0):
            self.assertEqual(self.left(), ["a"])

    def test_a_folder_thats_gone(self):
        self.assertEqual(server._dir_bytes(os.path.join(self.tmp, "nowhere")), 0)


class Room(Films):
    """MAX_SESSIONS=1: a provider that allows one connection."""

    def test_the_first_start_doesnt_count_itself(self):
        s = self.film("a")
        self.assertTrue(server.running(s))
        self.assertEqual(self.runs, [("a", 0)])
        self.film("a", t=100)  # the same player elsewhere in it
        self.assertEqual(self.runs[1:], [("a", 50)])

    def test_the_first_start_with_a_place_of_its_own(self):
        # hls_vod called without the caller's slot takes one itself.
        h = mock.Mock(headers={}, client_ip=lambda: "")
        folder = tempfile.mkdtemp(dir=self.tmp)
        server.Handler.hls_vod(h, {}, "http://src/a.mkv", "a", dict(INFO), SEGS, 0, 0, None, False, folder, False)
        self.assertEqual(h.reply.call_args.args[0], 200)
        self.assertEqual(len(self.runs), 1)
        h.fail.assert_not_called()

    def test_back_from_a_pause_with_someone_else_on(self):
        a = self.paused("a")
        b = self.film("b")
        before = list(self.runs)
        self.assertEqual(self.raw("/remux/hls/a/seg00001.m4s")[0], 200)  # made before the pause
        self.assertEqual(self.raw(f"/remux/hls/a/seg{MADE - 1:05d}.m4s")[0], 200)  # none left after it: still fine
        self.assertEqual(self.raw("/remux/hls/a/init.mp4")[0], 200)
        self.assertEqual(self.get(f"/remux/hls/a/seg{MADE:05d}.m4s"), (429, {"error": "too many streams", "detail": None}))
        self.assertEqual(self.runs, before)
        self.assertFalse(server.running(a))
        self.assertTrue(server.running(b))
        self.get("/remux/hls/stop?sid=b")
        self.assertEqual(self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0], 200)
        self.assertEqual(self.runs, before + [("a", MADE)])

    def test_refused_in_every_kind_of_file(self):
        self.paused("roku", ts=1)
        a = self.paused("a")
        a.vod.init, a.vod.done = None, {}  # let go before its first segment was fetched
        shutil.rmtree(a.hls_dir)
        os.makedirs(a.hls_dir)
        self.film("b")
        before = list(self.runs)
        for name in ("a/init.mp4", "a/seg00000.m4s", f"roku/seg{MADE:05d}.ts"):
            self.assertEqual(self.raw(f"/remux/hls/{name}")[0], 429, name)
        self.assertEqual(self.raw("/remux/hls/roku/seg00001.ts")[0], 200)
        self.assertEqual(self.runs, before)

    def test_takes_the_place_of_someone_whos_gone(self):
        a = self.paused("a")
        b = self.film("b")
        b.last -= server.IDLE_EVICT + 1
        self.assertEqual(self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0], 200)
        self.assertNotIn("b", server._sessions)
        self.assertIsNotNone(b.proc.poll())
        self.assertTrue(server.running(a))

    def test_a_restart_while_a_request_waits(self):
        # The run ends with a request waiting on it (segment's own restart), its place taken.
        a = self.film("a")
        for i in range(MADE):
            self.raw(f"/remux/hls/a/seg{i:05d}.m4s")
        got = []
        t = threading.Thread(target=lambda: got.append(self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0]), daemon=True)
        t.start()
        time.sleep(0.5)
        self.assertEqual(got, [])
        server._direct_slots.add("someone")
        try:
            a.vod.let_go()
            t.join(10)
        finally:
            server._direct_slots.discard("someone")
        self.assertEqual(got, [429])
        self.assertEqual(len(self.runs), 1)

    def test_that_restart_with_room(self):
        a = self.film("a")
        for i in range(MADE):
            a.vod.segment(i)
        got = []
        t = threading.Thread(target=lambda: got.append(a.vod.segment(MADE)), daemon=True)
        t.start()
        time.sleep(0.4)
        a.vod.let_go()
        t.join(10)
        self.assertTrue(got and got[0])
        self.assertEqual(self.runs, [("a", 0), ("a", MADE)])


class Overlap(Films):
    """Restarts that meet: the place is looked for with no lock held, so others can come by then."""

    def slowly(self, hold=0.3):
        """Makes taking a place slow, so the ones meeting there really do."""
        real = server.hold_place

        def slow(sess):
            time.sleep(hold / 2)
            real(sess)
            time.sleep(hold / 2)
        p = mock.patch.object(server, "hold_place", slow)
        p.start()
        self.addCleanup(p.stop)

    def test_one_player_asking_twice_isnt_refused_by_itself(self):
        a = self.paused("a")
        self.slowly()
        got = self.together(*[lambda: self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0]] * 4)
        self.assertEqual(got, [200] * 4)
        self.assertEqual(self.runs, [("a", 0), ("a", MADE)])  # one start for all of them
        self.assertEqual(self.on(), 1)
        self.assertTrue(server.running(a))

    def test_two_films_and_one_place(self):
        self.paused("a")
        self.paused("b")
        self.slowly()
        got = self.together(*[lambda x=x: self.raw(f"/remux/hls/{x}/seg{MADE:05d}.m4s")[0] for x in "ab"])
        self.assertEqual(sorted(got), [200, 429])
        self.assertEqual(self.on(), 1)
        self.assertEqual(len(self.runs), 3)

    def test_stopped_while_it_starts_again(self):
        # The TV leaves in that moment: an ffmpeg started after that would be nobody's to stop.
        a = self.paused("a")
        self.slowly(1.0)
        got = self.together(lambda: self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0],
                            lambda: (time.sleep(0.3), self.get("/remux/hls/stop?sid=a"))[1][0])
        self.assertEqual(got, [502, 200])
        self.assertIsNotNone(a.proc.poll())
        self.assertEqual(len(self.runs), 1)

    def test_a_start_that_fails_gives_its_place_back(self):
        a = self.paused("a")
        with mock.patch.object(subprocess, "Popen", side_effect=OSError("no more processes")):
            with self.assertRaises(OSError):
                a.vod.segment(MADE)
        self.assertEqual(server._direct_slots, set())
        self.assertEqual(self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0], 200)

    def test_the_lock_is_free_while_it_looks_for_a_place(self):
        a = self.paused("a")
        free = []

        def look(sess):
            free.append(a.vod.lock.acquire(timeout=1))
            a.vod.lock.release()
            self.assertIs(sess, a)
            raise server.TooManyStreamsError(1, 1)
        with mock.patch.object(server, "hold_place", look):
            with self.assertRaises(server.TooManyStreamsError):
                a.vod.segment(MADE)
        self.assertEqual(free, [True])

    def test_a_seek_keeps_its_place(self):
        # Between its old ffmpeg stopped and the new one started, the place is still this film's.
        a = self.film("a")
        old, seen = a.proc, []

        def between(url, t, within=0.0):  # _start looks for a jump right there
            seen.append(old.poll() is not None)
            try:
                server.reserve_direct_slot("other")
                server.release_direct_slot("other")
                seen.append("taken")
            except server.TooManyStreamsError:
                seen.append("refused")
        with mock.patch.object(server, "jump_to", between):
            self.assertEqual(self.raw("/remux/hls/a/seg00300.m4s")[0], 200)
        self.assertEqual(seen, [True, "refused"])
        self.assertEqual(self.on(), 1)

    def test_a_start_is_one_place_not_two(self):
        # Its ffmpeg is on and its place still held: with room for two, someone else gets the second.
        a = self.film("a")
        real, got = server.watch_stderr, []

        def started(sess, proc, *more):
            real(sess, proc, *more)
            server.reserve_direct_slot("other")
            server.release_direct_slot("other")
            got.append(server.running(sess))
        with mock.patch.object(server, "MAX_SESSIONS", 2), mock.patch.object(server, "watch_stderr", started):
            self.assertEqual(self.raw("/remux/hls/a/seg00300.m4s")[0], 200)  # a seek
            a.vod.let_go()
            self.assertEqual(self.raw("/remux/hls/a/seg00400.m4s")[0], 200)  # back from a pause
            self.get("/remux/hls/stop?sid=a")
            self.film("b")  # a first start
        self.assertEqual(got, [True] * 3)


class Closing(Films):
    """A session on its way out: no longer anyone's to fetch from, but its connection isn't closed yet."""

    def held_up(self):
        """stop_proc waits: (it began, let it go on)."""
        began, go, real = threading.Event(), threading.Event(), server.stop_proc
        self.addCleanup(go.set)

        def slow(proc, now=False):
            began.set()
            go.wait(20)
            real(proc, now)
        p = mock.patch.object(server, "stop_proc", slow)
        p.start()
        self.addCleanup(p.stop)
        return began, go

    def closing(self, sid, how):
        """A film whose ffmpeg is on, being ended by how(film): (its ffmpeg, let it close, the thread)."""
        s = self.film(sid)
        began, go = self.held_up()
        t = threading.Thread(target=how, args=(s,), daemon=True)
        t.start()
        self.assertTrue(began.wait(10))
        return s.proc, go, t

    def late(self, s):  # the reaper comes by long after: never let go, its ffmpeg still on
        server.reap_once(now=s.last + server.HLS_IDLE + 1)

    def test_a_late_reaper_keeps_it_counted_until_its_closed(self):
        a = self.paused("a")
        proc, go, t = self.closing("b", lambda s: (setattr(a, "last", s.last + server.HLS_IDLE), self.late(s)))
        self.assertNotIn("b", server._sessions)
        self.assertEqual(self.raw("/remux/hls/b/seg00001.m4s")[0], 404)
        self.assertEqual(server.active_count(), 1)
        got = []
        t2 = threading.Thread(target=lambda: got.append((self.raw(f"/remux/hls/a/seg{MADE:05d}.m4s")[0], proc.poll())), daemon=True)
        t2.start()
        time.sleep(0.4)
        self.assertEqual(len(self.runs), 2)  # it waits, and nothing's started
        self.assertIsNone(proc.poll())
        go.set()
        t2.join(10)
        t.join(10)
        self.assertEqual(got[0][0], 200)
        self.assertIsNotNone(got[0][1])
        self.assertEqual(self.runs[2:], [("a", MADE)])

    def test_the_same_for_a_stop_and_a_new_film(self):
        proc, go, t = self.closing("a", lambda s: self.get("/remux/hls/stop?sid=a"))
        threading.Timer(0.3, go.set).start()
        self.film("b")  # not refused: it waits for the other to close
        self.assertIsNotNone(proc.poll())
        t.join(10)

    def test_a_channel_waits_for_it_too(self):
        proc, go, t = self.closing("a", self.late)
        threading.Timer(0.3, go.set).start()
        self.addCleanup(server._raw_channels.clear)
        ch = mock.Mock(stopped=False, subscribers=set())
        ch.start.side_effect = lambda: self.assertIsNotNone(proc.poll())
        with mock.patch.object(server.ingest, "RawChannel", return_value=ch):
            self.assertEqual(server.get_or_start_raw("http://src/idx/play/live/x", "tv", check_limit=True), (ch, False))
        ch.start.assert_called_once_with()
        t.join(10)

    def test_not_forever(self):
        proc, go, t = self.closing("a", self.late)
        with mock.patch.object(server, "CLOSE_WAIT", 0.2):
            self.assertEqual(self.get("/remux/hls/start?src=http://src/b.mkv&sid=b")[0], 429)
        self.assertIsNone(proc.poll())
        go.set()
        t.join(10)

    def test_nobody_else_is_ended_for_it(self):
        with mock.patch.object(server, "MAX_SESSIONS", 2):
            c = self.film("c")
            c.last += server.HLS_IDLE  # not the reaper's to end
            proc, go, t = self.closing("a", self.late)
            c.last = time.time() - server.IDLE_EVICT - 1  # idle, but its place isn't needed
            threading.Timer(0.3, go.set).start()
            self.film("b")
            self.assertIn("c", server._sessions)
            t.join(10)

    def test_its_place_comes_free_when_ending_it_fails(self):
        s = self.film("a")
        with mock.patch.object(s.vod, "close", side_effect=OSError("no")):
            with self.assertRaises(OSError):
                server.retire(server.take_session("a"))
        self.assertEqual(server._closing, [])
        s.vod.close()

    def test_a_party_stays_when_someone_stops(self):
        s = self.film("a")
        s.party = True
        self.assertEqual(self.get("/hls/stop?sid=a")[0], 200)
        self.assertIs(server._sessions["a"], s)
        self.assertTrue(server.running(s))


class BackInTime(Films):
    def test_resumed_after_the_reaper_looked(self):
        # The pass finds both idle, and ends the other one first: meanwhile this one plays again.
        with mock.patch.object(server, "MAX_SESSIONS", 2):
            a, b = self.film("a"), self.film("b")
            now = time.time()
            a.last, b.last = now - server.VOD_LET_GO - 1, now - server.HLS_IDLE - 1
            real = server.retire

            def meanwhile(s, *more):
                self.assertIs(s, b)
                self.assertEqual(self.raw("/remux/hls/a/seg00001.m4s")[0], 200)
                real(s, *more)
            with mock.patch.object(server, "retire", meanwhile):
                server.reap_once(now=now)
        self.assertTrue(server.running(a))
        self.assertEqual(self.runs.count(("a", 0)), 1)

    def test_replaced_after_the_reaper_looked(self):
        a = self.film("a")
        a.last -= server.VOD_LET_GO + 1
        let_go, seen = server.VodHls.let_go, []

        def meanwhile(v, *more):
            server._sessions["a"] = server.Session("a", None, None)  # its sid is another's now
            try:
                let_go(v, *more)
                seen.append(v._alive())
            finally:
                server._sessions["a"] = a
        with mock.patch.object(server.VodHls, "let_go", meanwhile):
            server.reap_once()
        self.assertEqual(seen, [True])


if __name__ == "__main__":
    unittest.main()
