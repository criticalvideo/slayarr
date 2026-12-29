import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import wantlist  # noqa: E402

ROWS = {
    "movie": [{"id": "m1", "t": "Bloodsport", "y": 1988}, {"id": "px1", "t": "Bloodsport", "y": 1988},
              {"id": "m2", "t": "Dune", "y": 1984}, {"id": "m3", "t": "Dune", "y": 2021},
              {"id": "m4", "t": "Landman", "y": 2009}],
    "series": [{"id": "s1", "t": "Landman", "y": 2024}, {"id": "s2", "t": "Shrek's Swamp Stories"}],
}


class Match(unittest.TestCase):
    def pick(self, text, note=None):
        found = wantlist.match(text, note, ROWS)
        return found["id"] if isinstance(found, dict) else found and found[0]

    def test_names(self):
        self.assertEqual(self.pick("Bloodsport"), "m1", "the provider's copy before Plex's")
        self.assertEqual(self.pick("blood sport"), "m1")
        self.assertEqual(self.pick("add bloodsport to slayarr"), "m1")
        self.assertEqual(self.pick("Dune 2021"), "m3")
        self.assertEqual(self.pick("dune"), "ambiguous")
        self.assertEqual(self.pick("Landman"), "ambiguous")
        self.assertEqual(self.pick("landman the show"), "s1")
        self.assertEqual(self.pick("Landman season 2"), "s1")
        self.assertEqual(self.pick("the movie landman"), "m4")
        self.assertIsNone(self.pick("the statham beekeeper one"))

    def test_clip_titles(self):
        self.assertEqual(self.pick("", "Bloodsport (1988) - Kumite Final Fight Scene | Movieclips"), "m1")
        self.assertEqual(self.pick("", "Landman | Official Trailer | Paramount+"), "ambiguous")

    def test_reply(self):
        item = {"text": "bloodsport"}
        self.assertEqual(wantlist.reply(item, wantlist.match("bloodsport", None, ROWS)), "Added Bloodsport (1988). It's in your movies.")
        self.assertIn("isn't in the library", wantlist.reply({"text": "xyz"}, None))


class Store(unittest.TestCase):
    def test_lifecycle(self):
        path = os.path.join(tempfile.mkdtemp(), "lists.json")
        lists = wantlist.Lists(path)
        a = lists.add("me", "  Bloodsport  ")
        lists.add("mom", "Shrek")
        self.assertEqual([i["text"] for i in lists.get("me")], ["Bloodsport"], "one list per key")
        pick = {"k": "movie", "id": "m1", "t": "Bloodsport (1988)"}
        b = lists.add("me", "bloodsport", pick=pick)
        again = lists.add("me", "Bloodsport 1988", pick=pick)
        self.assertEqual((again["id"], again["dup"]), (b["id"], True))
        self.assertEqual(wantlist.reply(again, pick), "Bloodsport (1988) is already on your list.")
        lists.remove("me", b["id"])
        lists.update("me", a["id"], done=True)
        self.assertIn("done", wantlist.Lists(path).get("me")[0], "saved to disk")
        lists.update("me", a["id"], done=False, pick={"k": "none"})
        self.assertNotIn("done", lists.get("me")[0])
        lists.remove("me", a["id"])
        self.assertEqual(lists.get("me"), [])
        with self.assertRaises(KeyError):
            lists.remove("me", a["id"])
        with self.assertRaises(ValueError):
            lists.add("me", "   ")


if __name__ == "__main__":
    unittest.main()
