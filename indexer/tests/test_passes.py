"""This server's Premium (passes.py): turning it on, renewing, running out, and our service away."""

import base64
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import passes  # noqa: E402

DAY = 86400
FREE = {"free": True, "title": "Free for now", "button": "Turn it on"}


def made(days):
    body = base64.urlsafe_b64encode(json.dumps({"can": ["sports"], "exp": time.time() + days * DAY}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


class Service:
    """Ours, as premium/server.mjs answers."""
    def __init__(self):
        self.offer, self.lasts, self.up, self.asked = FREE, 7, True, []

    def __call__(self, url, body=None):
        self.asked.append(body)
        if not self.up:
            raise urllib.error.URLError("down")
        if body is None:
            return 200, {"offer": self.offer}
        if self.offer.get("free") is not True:
            return 402, {"error": "no", "offer": self.offer}
        return 200, {"pass": made(self.lasts), "offer": self.offer}


class Passes(unittest.TestCase):
    def setUp(self):
        self.dir, self.service, self.said = tempfile.mkdtemp(), Service(), []

    def premium(self, by_hand=""):
        return passes.Premium(self.dir, "https://feed.invalid", by_hand, ask=self.service, log=self.said.append)

    def due(self, p):
        p.next = 0.0
        p.step()

    def test_the_offer_comes_without_an_id(self):
        p = self.premium()
        p.step()
        self.assertEqual(self.service.asked, [None])
        self.assertEqual(p.shown(), FREE)
        self.assertEqual(p.token(), "")
        p.step()  # not due
        self.assertEqual(len(self.service.asked), 1)

    def test_on_and_kept_over_a_restart(self):
        self.assertTrue(self.premium().turn_on())
        again = self.premium()
        self.assertTrue(passes.sportsfeed.premium_ok(again.token()))
        self.assertRegex(again.kept["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.service.asked, [{"id": again.kept["id"]}])
        self.assertEqual(os.stat(again.path).st_mode & 0o777, 0o600)

    def test_renewed_halfway_with_the_same_id(self):
        p = self.premium()
        p.turn_on()
        self.due(p)
        self.assertIsNone(self.service.asked[-1])  # plenty left: only the offer
        p.kept["pass"] = old = made(3)
        self.due(p)
        self.assertEqual(self.service.asked[-1], self.service.asked[0])
        self.assertNotEqual(p.token(), old)

    def test_no_answer_changes_nothing(self):
        p = self.premium()
        p.turn_on()
        p.kept["pass"] = old = made(1)
        self.service.up = False
        self.due(p)
        self.due(p)
        self.assertEqual(p.token(), old)
        self.assertEqual(len(self.said), 1)  # said once
        with self.assertRaises(urllib.error.URLError):
            p.turn_on()

    def test_charging_starts(self):
        p = self.premium()
        p.turn_on()
        self.service.offer = {"price": "$2.99 a month", "buy": "https://slayarr.com/buy?x=1"}
        p.kept["pass"] = made(1)
        self.due(p)
        self.assertTrue(passes.sportsfeed.premium_ok(p.token()))  # until it runs out
        self.assertNotIn("ended", p.shown())
        p.kept["pass"] = made(-1)
        self.assertEqual(p.shown(), {"price": "$2.99 a month", "buy": "https://slayarr.com/buy?x=1&server=" + p.kept["id"], "ended": True})
        self.assertFalse(p.turn_on())
        self.service.offer = FREE  # paid for, or free again: on by itself
        self.due(p)
        self.assertTrue(passes.sportsfeed.premium_ok(p.token()))

    def test_only_plain_words_and_https(self):
        self.assertEqual(passes.offer_of({"title": "x" * 999, "text": 5, "free": "yes", "buy": "javascript:alert(1)", "more": 1}), {"title": "x" * 80})
        for bad in ("http://x.com", "https://", "https://[", 7, None):
            self.assertNotIn("buy", passes.offer_of({"buy": bad}))
        self.assertEqual(passes.offer_of("free"), {})

    def test_a_pass_set_by_hand_wins_until_it_runs_out(self):
        hand = made(30)
        p = self.premium(hand)
        p.step()
        self.assertTrue(p.turn_on())
        self.assertEqual((self.service.asked, p.token(), p.shown()), ([], hand, {}))
        p = self.premium(made(-1))
        self.assertTrue(p.turn_on())
        self.assertTrue(passes.sportsfeed.premium_ok(p.token()))


if __name__ == "__main__":
    unittest.main()
