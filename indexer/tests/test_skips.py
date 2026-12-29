import json
import os
import random
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import skips  # noqa: E402

PER_S = 1 / skips.STEP


def noise(rng, n):
    return [rng.getrandbits(32) for _ in range(n)]


def blur(rng, xs):
    """The same sound in another encode: a bit or two different here and there."""
    return [x ^ (1 << rng.randrange(32)) if rng.random() < 0.3 else x for x in xs]


def pts(s):
    return int(s * PER_S)


class Skips(unittest.TestCase):
    def setUp(self):
        rng = self.rng = random.Random(7)
        theme, credits = noise(rng, pts(45)), noise(rng, pts(60))
        # Episode a: 1 s cold open, then the theme. b: a 30 s cold open first.
        self.a_start = noise(rng, pts(1)) + theme + noise(rng, pts(254))
        self.b_start = noise(rng, pts(30)) + blur(rng, theme) + noise(rng, pts(225))
        # Credits: a's run to the end; b has a post-credits scene.
        self.a_end = noise(rng, pts(360)) + credits
        self.b_end = noise(rng, pts(330)) + blur(rng, credits) + noise(rng, pts(30))

    def test_match(self):
        (a0, a1), (b0, b1) = skips.match(self.a_start, self.b_start, skips.INTRO)
        self.assertAlmostEqual(a0, 1, delta=0.5)
        self.assertAlmostEqual(a1, 46, delta=0.5)
        self.assertAlmostEqual(b0, 30, delta=0.5)
        self.assertIsNone(skips.match(self.a_start, noise(self.rng, len(self.b_start)), skips.INTRO), "nothing shared")

    def test_find(self):
        prints = {"a": {"start": self.a_start, "end": self.a_end, "end_at": 1000, "dur": 1000 + 420 * skips.STEP * PER_S},
                  "b": {"start": self.b_start, "end": self.b_end, "end_at": 2000, "dur": 2420}}
        got = skips.find(prints, "a", ["b", "missing"])
        self.assertAlmostEqual(got["intro"][1], 46, delta=0.5)
        self.assertEqual(got["credits"][1], prints["a"]["dur"], "to the end: finishes the episode")
        self.assertAlmostEqual(got["credits"][0], 1360, delta=0.5)
        got = skips.find(prints, "b", ["a"])
        self.assertAlmostEqual(got["credits"][1], 2390, delta=0.5, msg="stops before the post-credits scene")

    def worker(self, d, listen="ok", per_day=20, look=None):
        self.calls = []

        def fp(ep, ext, part, seconds):
            self.calls.append((ep, part))
            if part == "start":
                return {"fp": self.a_start if ep == "1" else self.b_start, "at": 0, "dur": 1500}
            return {"fp": self.a_end if ep == "1" else self.b_end, "at": 1080, "dur": 1500}

        s = skips.Skips(d, fp, lambda: listen, log=lambda *_: None, per_day=per_day)
        job = lambda ep, other: {"ep": ep, "ext": "mkv", "minutes": 25, "look": look, "others": [(other, "mkv", 25)]}  # noqa: E731
        return s, job

    def run_jobs(self, s, *jobs):
        for j in jobs:
            s.want(j)
        s.start()
        s.wake.set()
        for _ in range(100):
            if not s.busy():
                break
            time.sleep(0.05)

    def test_listen(self):
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d)
            self.run_jobs(s, job("1", "2"), job("2", "1"))
            self.assertAlmostEqual(s.get("1")["intro"][0], 1, delta=0.5)
            self.assertAlmostEqual(s.get("2")["intro"][0], 30, delta=0.5)
            self.assertEqual(s.get("1")["src"], "listen")
            self.assertEqual(len(self.calls), 4, "each episode listened to once")
            self.assertTrue(skips.Skips(d, None, lambda: "off").get("1"), "kept on disk")

    def test_database_first(self):
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d, look=lambda: {"intro": [0, 50], "credits": [1400, None]})
            self.run_jobs(s, job("1", "2"))
            self.assertEqual(s.get("1")["intro"], [0, 50])
            self.assertEqual(s.get("1")["src"], "db")
            self.assertEqual(self.calls, [], "the provider isn't touched")

    def test_database_without_intro_listens_for_it(self):
        # TheIntroDB often has only the credits (DS9's In the Pale Moonlight): listen for the intro,
        # keep its credits, and don't listen again once that's done.
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d, look=lambda: {"credits": [1400, None]})
            self.assertTrue(skips.partial(s.look(job("1", "2"))))
            self.run_jobs(s, job("1", "2"))
            got = s.get("1")
            self.assertAlmostEqual(got["intro"][0], 1, delta=0.5)
            self.assertEqual(got["credits"], [1400, None], "the database's credits stay")
            self.assertEqual(got["src"], "db+listen")
            self.assertFalse(skips.partial(got))
            self.assertTrue(skips.partial({"intro": [1, 50], "credits": None, "src": "db"}), "credits missing: listen too")
            calls = len(self.calls)
            self.run_jobs(s, job("1", "2"))
            self.assertEqual(len(self.calls), calls, "not listened to again")

    def test_a_database_that_couldnt_be_asked_is_asked_again(self):
        # Curb S1E5: SkipDB's lookup failed once, TheIntroDB had only the credits, and the 12 s intro
        # (too short to hear) was never found. The next play asks again.
        with tempfile.TemporaryDirectory() as d:
            answers = [{"credits": [1400, None], "again": "TimeoutError: timed out"}] + [{"intro": [0, 12], "credits": [1400, 1460]}]
            asks = []
            s, job = self.worker(d, look=lambda: asks.append(1) or dict(answers[len(asks) - 1]))
            self.run_jobs(s, job("1", "2"))
            got = s.get("1")
            self.assertEqual((got["src"], got["again"]), ("db+listen", 1), "listened meanwhile, still to ask")
            self.assertTrue(skips.partial(got), "though listening found an intro")
            self.assertEqual(s.look(job("1", "2"))["intro"], [0, 12], "the next play: the database's own")
            self.assertEqual(s.get("1")["src"], "db")
            self.assertNotIn("again", s.get("1"))
            n = len(asks)
            s.look(job("1", "2"))
            self.assertEqual(len(asks), n, "a whole answer isn't asked for again")
        saved = skips.imdb_id, skips.skipdb, skips.tidb
        try:
            skips.imdb_id = lambda t: (_ for _ in ()).throw(TimeoutError("timed out"))
            skips.tidb = lambda *a: {"intro": None, "recap": None, "credits": [1400, None]}
            self.assertIn("again", skips.lookup(4546, 1, 5))
            skips.tidb = lambda *a: {"intro": [0, 12], "recap": None, "credits": [1400, None]}
            self.assertNotIn("again", skips.lookup(4546, 1, 5), "nothing missing: nothing to ask again")
        finally:
            skips.imdb_id, skips.skipdb, skips.tidb = saved

    def test_old_short_prints_are_heard_again(self):
        # Fingerprints from before the 10-minute window only covered 4: a cold open hid the theme.
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d)
            with open(os.path.join(s.fp_dir, "2.json"), "w") as f:
                json.dump({"start": self.b_start[:10], "end": self.b_end, "end_at": 1080, "dur": 1500}, f)
            self.run_jobs(s, job("1", "2"))
            self.assertIn(("2", "start"), self.calls)
            self.assertAlmostEqual(s.get("1")["intro"][0], 1, delta=0.5)

    def test_off_busy_and_budget(self):
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d, listen="off", look=lambda: None)
            self.run_jobs(s, job("1", "2"))
            self.assertEqual((s.busy(), self.calls, s.get("1")), ([], [], None), "listening off: dropped")
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d, listen="busy")
            s.want(job("1", "2"))
            s.start()
            s.wake.set()
            time.sleep(0.3)
            self.assertEqual((s.busy(), self.calls), (["1"], []), "no spare connection: waits")
        with tempfile.TemporaryDirectory() as d:
            s, job = self.worker(d, per_day=1)
            self.run_jobs(s, job("1", "2"))
            time.sleep(0.2)
            self.assertEqual((s.busy(), self.calls), (["1"], []), "a job needing two episodes waits past a budget of one")

    def test_parse(self):
        got = skips.tidb_parse({"intro": [{"start_ms": None, "end_ms": 23000}], "recap": [{"start_ms": 0, "end_ms": 0}],
                                "credits": [{"start_ms": 5801777, "end_ms": None}]})
        self.assertEqual(got, {"intro": [0, 23.0], "recap": None, "credits": [5801.8, None]})
        self.assertIsNone(skips.tidb_parse({"intro": [], "credits": [{"start_ms": 0, "end_ms": 0}]}), "nothing usable")
        got = skips.plex_parse([{"type": "credits", "startTimeOffset": 2590148, "endTimeOffset": 2626832},
                                {"type": "intro", "startTimeOffset": 179633, "endTimeOffset": 232710},
                                {"type": "commercial", "startTimeOffset": 1, "endTimeOffset": 2}])
        self.assertEqual(got, {"intro": [179.6, 232.7], "recap": None, "credits": [2590.1, 2626.8]})
        self.assertIsNone(skips.plex_parse([]))

    def test_skipdb_parse(self):
        got = skips.skipdb_parse({"segments": {"intro": {"start_ms": 170400, "end_ms": 282400, "match": "agnostic"},
                                               "recap": None, "preview": None,
                                               "outro": {"start_ms": 2659000, "end_ms": 2716000, "match": "agnostic"}}})
        self.assertEqual(got, {"intro": [170.4, 282.4], "recap": None, "credits": [2659.0, 2716.0]})
        far = {"segments": {"intro": {"start_ms": 1, "end_ms": 9000, "match": "out-of-range"}, "outro": None}}
        self.assertIsNone(skips.skipdb_parse(far), "another cut's times aren't used")

    def test_lookup_skipdb_first_theintrodb_fills_in(self):
        asked = []
        def use(sdb, tdb):
            skips.imdb_id = lambda t: asked.append("wikidata") or "tt1"
            skips.skipdb = lambda *a: asked.append("skipdb") or sdb
            skips.tidb = lambda *a: asked.append("tidb") or tdb
        saved = skips.imdb_id, skips.skipdb, skips.tidb
        try:
            use({"intro": [1, 50], "credits": [900, None]}, {"intro": [2, 60]})
            self.assertEqual(skips.lookup(580, 6, 19)["intro"], [1, 50])
            self.assertNotIn("tidb", asked, "SkipDB had both: TheIntroDB isn't asked")
            use({"intro": None, "credits": [900, None]}, {"intro": [2, 60], "credits": [800, None]})
            self.assertEqual(skips.lookup(580, 6, 19), {"intro": [2, 60], "recap": None, "credits": [900, None]})
            use(None, None)
            self.assertIsNone(skips.lookup(580, 6, 19))
            use(None, {"intro": [2, 60]})
            skips.skipdb = lambda *a: (_ for _ in ()).throw(RuntimeError("SkipDB 500"))
            self.assertEqual(skips.lookup(580, 6, 19)["intro"], [2, 60], "one down: the other still answers")
            use({"intro": [1, 50], "credits": [2356, 2716]}, {"credits": [2660, None]})
            self.assertEqual(skips.lookup(580, 6, 20, 45)["credits"], [2660, None], "6 minutes of credits: not trusted")
            use({"intro": [1, 50], "credits": [2356, None]}, None)
            self.assertIsNone(skips.lookup(580, 6, 20, 45)["credits"], "to the end, 6 minutes before it")
        finally:
            skips.imdb_id, skips.skipdb, skips.tidb = saved


if __name__ == "__main__":
    unittest.main()
