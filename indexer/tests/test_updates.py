import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import updates  # noqa: E402


class UpdatesTest(unittest.TestCase):
    def at(self, version, tag, body="Faster."):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "version.json")
            with open(p, "w") as f:
                json.dump({"commit": version, "date": "x"}, f)
            return updates.Updates(p, fetch=lambda: {"tag_name": tag, "body": body, "html_url": "javascript:alert(1)"})

    def test_a_newer_release_is_told(self):
        got = self.at("0.9.0", "v0.10.0").check()
        self.assertEqual(got, {"version": "0.10.0", "notes": "Faster.", "url": updates.PAGE + "v0.10.0"})

    def test_not_the_same_an_older_or_a_nonsense_one(self):
        for mine, tag in (("0.2.0", "v0.2.0"), ("0.3.0", "v0.2.9"), ("0.2.0", "nightly"), ("0.2.0", None), ("1586161", "v9.0.0")):
            self.assertIsNone(self.at(mine, tag).check(), (mine, tag))

    def test_a_server_built_by_hand_never_asks(self):
        u = updates.Updates("/nowhere/version.json", fetch=lambda: self.fail("asked"))
        u.loop(print)
        self.at("1586161", "v9.0.0").loop(print)

    def test_gone_once_updated(self):
        u = self.at("0.2.0", "v0.3.0")
        self.assertTrue(u.check())
        u.version = "0.3.0"
        self.assertIsNone(u.check())


if __name__ == "__main__":
    unittest.main()
