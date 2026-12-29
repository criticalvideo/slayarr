import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import together  # noqa: E402


def drain(m):
    out = []
    while not m.queue.empty():
        out.append(m.queue.get_nowait())
    return out


class Rooms(unittest.TestCase):
    def setUp(self):
        self.rooms = together.Rooms()
        self.create = {"title": "Landman", "art": "", "link": "", "playing": True, "pos": 100.0}

    def test_join(self):
        self.assertIsNone(self.rooms.join("abcdefghij", "u1", "Sam", now=0), "no room, nothing to make it from")
        room, sam = self.rooms.join("abcdefghij", "u1", "Sam", now=0, create=self.create)
        self.assertEqual(room.position(10), 110, "playing: the position moves")
        _, alex = self.rooms.join("abcdefghij", "u2", " <b>Alex</b> ", now=10, buffering=True)
        s = drain(sam)[-1]
        self.assertEqual([p["n"] for p in s["people"]], ["Sam", "bAlex/b"])
        self.assertEqual(s["hold"], ["u2"], "a new viewer loads first")
        self.assertEqual(room.position(20), 110, "held: the position waits")
        self.rooms.act("abcdefghij", "u2", "ready", now=20)
        self.assertEqual(room.position(25), 115, "and goes on from where it stopped")
        self.rooms.leave("abcdefghij", "u2", alex, now=30)
        self.assertEqual([p["n"] for p in self.rooms.snapshot("abcdefghij", now=30)["people"]], ["Sam"])
        self.assertEqual(self.rooms.join("abcdefghij", "u9", "", now=30)[1].name, "Guest")

    def test_ops(self):
        room, sam = self.rooms.join("abcdefghij", "u1", "Sam", now=0, create=self.create)
        self.rooms.join("abcdefghij", "u2", "Alex", now=0)
        self.rooms.act("abcdefghij", "u2", "pause", t=104.5, now=5)
        s = drain(sam)[-1]
        self.assertEqual((s["playing"], s["pos"], s["op"], s["name"], s["seq"]), (False, 104.5, "pause", "Alex", 1))
        self.assertEqual(room.position(60), 104.5, "paused: it stays")
        self.rooms.act("abcdefghij", "u1", "buffer", now=61)
        self.assertEqual(room.hold, {}, "nothing to hold while paused")
        self.rooms.act("abcdefghij", "u1", "seek", t=600, now=62)
        self.rooms.act("abcdefghij", "u1", "play", now=63)
        self.assertEqual(room.position(73), 610)
        self.assertFalse(self.rooms.act("abcdefghij", "u3", "play"), "not in the room")
        self.assertFalse(self.rooms.act("abcdefghij", "u1", "dance"))

    def test_hold_timeout(self):
        room, _ = self.rooms.join("abcdefghij", "u1", "Sam", now=0, create=self.create)
        self.rooms.join("abcdefghij", "u2", "Alex", now=0, buffering=True)
        self.rooms.tick(now=together.HOLD_MAX - 1)
        self.assertIn("u2", room.hold)
        self.rooms.tick(now=together.HOLD_MAX + 1)
        self.assertEqual(room.hold, {}, "the others don't wait forever")
        self.assertAlmostEqual(room.position(together.HOLD_MAX + 2), 101)

    def test_reactions_and_reconnects(self):
        room, sam = self.rooms.join("abcdefghij", "u1", "Sam", now=0, create=self.create)
        self.assertTrue(self.rooms.act("abcdefghij", "u1", "react", emoji="🔥", now=1))
        self.assertFalse(self.rooms.act("abcdefghij", "u1", "react", emoji="🔥", now=1.1), "too fast")
        self.assertFalse(self.rooms.act("abcdefghij", "u1", "react", emoji="<script>", now=5))
        self.assertEqual(drain(sam)[-1], {"type": "react", "u": "u1", "n": "Sam", "e": "🔥"})
        _, again = self.rooms.join("abcdefghij", "u1", "Sam", now=2)
        self.rooms.leave("abcdefghij", "u1", sam, now=3)  # the old connection closing late
        self.assertIn("u1", room.members, "doesn't take the new connection with it")
        self.rooms.leave("abcdefghij", "u1", again, now=4)
        self.assertEqual(self.rooms.tick(now=4 + together.EMPTY_CLOSE + 1), [room], "empty rooms close")
        self.assertIsNone(self.rooms.get("abcdefghij"))


if __name__ == "__main__":
    unittest.main()
