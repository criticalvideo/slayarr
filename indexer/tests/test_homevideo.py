import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import homevideo  # noqa: E402


class HomeVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.asked, self.name, self.fails = [], "quiet-otter.lancert.dev", None

    def run_lancert(self, folder, *args):
        """lancert's program: writes a certificate, prints where, as v0.7.0 does."""
        self.asked.append(args)
        if self.fails:
            raise RuntimeError(self.fails)
        os.makedirs(folder, exist_ok=True)
        paths = [os.path.join(folder, n) for n in ("c.pem", "k.pem")]
        for p in paths:
            with open(p, "w") as f:
                f.write(f"{os.path.basename(p)} {len(self.asked)}")
        head = "Certificate renewed." if args == ("renew",) else "Certificate issued."
        return f"{head}\nHostname: {self.name}\nCertificate: {paths[0]}\nPrivate key: {paths[1]}\n"

    def new(self, **k):
        return homevideo.HomeVideo(self.tmp.name, run=self.run_lancert, log=lambda *_: None, **k)

    def finish(self, h):
        while h.busy:
            time.sleep(0.01)

    def served(self):
        try:
            with open(os.path.join(self.tmp.name, "homevideo", "fullchain.pem")) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def test_set_up_kept_and_turned_off(self):
        h = self.new()
        self.assertEqual(h.url, "")
        h.start(" 192.168.1.50 ")
        self.finish(h)
        self.assertEqual((h.url, h.err), ("https://quiet-otter.lancert.dev:8443", ""))
        self.assertEqual(self.asked, [("--accept-terms", "192.168.1.50")])
        self.assertEqual(self.served(), "c.pem 1")
        key = os.path.join(self.tmp.name, "homevideo", "privkey.pem")
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        again = self.new()  # the server started again
        self.assertEqual(again.url, h.url)
        self.assertEqual(again.off()["url"], "")
        self.assertIsNone(self.served())
        self.assertFalse(os.path.exists(key))

    def test_only_an_address_in_a_house(self):
        h = self.new()
        for ip in ("8.8.8.8", "127.0.0.1", "169.254.1.1", "--config-dir", "tv.example.com", "", "192.168.1.50 --x"):
            self.assertTrue(h.start(ip)["err"], ip)
        self.assertEqual(self.asked, [])

    def test_a_failure_is_said_and_can_be_tried_again(self):
        h, self.fails = self.new(), "lancert: rate limited"
        h.start("192.168.1.50")
        self.finish(h)
        self.assertEqual((h.url, h.err), ("", "lancert: rate limited"))
        self.fails = None
        h.start("192.168.1.50")
        self.finish(h)
        self.assertTrue(h.url and not h.err)

    def test_renewed(self):
        h = self.new()
        h.renew()
        self.assertEqual(self.asked, [], "nothing to renew yet")
        h.start("192.168.1.50")
        self.finish(h)
        h.renew()
        self.assertEqual(self.served(), "c.pem 2")
        self.name = "old-fox.lancert.dev"  # an address it had before
        h.renew()
        self.assertEqual(self.served(), "c.pem 2")

    def test_the_owners_own_address_and_a_domain(self):
        h = self.new(url="https://tv.home.example.com")
        self.assertEqual(h.url, "https://tv.home.example.com")
        self.assertTrue(h.start("192.168.1.50")["err"])
        self.assertTrue(self.new(site="tv.example.com").start("192.168.1.50")["err"])
        self.assertEqual(self.asked, [])

    def test_a_router_hiding_the_name(self):
        h, name = self.new(), "quiet-otter.lancert.dev"
        self.assertFalse(h.hidden(lambda n: False), "not set up")
        h.start("192.168.1.50")
        self.finish(h)
        self.assertTrue(h.hidden(lambda n: n != name))
        self.assertFalse(h.hidden(lambda n: True), "found: it's something else")
        self.assertFalse(h.hidden(lambda n: False), "no DNS at all")
        self.assertFalse(self.new(url="https://tv.home.example.com").hidden(lambda n: n == "lancert.dev"))

    def test_public_pages_remembered(self):
        h = self.new()
        h.page("https://tv.example.com")
        h.page("https://tv.example.com")
        self.assertEqual(self.new().pages, ["https://tv.example.com"])


if __name__ == "__main__":
    unittest.main()
