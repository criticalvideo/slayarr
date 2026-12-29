"""A game's sheet is Premium: a cached sheet must not be served once the pass has run out."""
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

GID = "nfl:401"
SHEET = {"id": GID, "starters": ["a", "b"]}


def pass_token(exp, can=("sports",)):
    """A Premium pass as sportsfeed.premium_ok reads it (only the body matters here)."""
    body = base64.urlsafe_b64encode(json.dumps({"can": list(can), "exp": exp}).encode()).decode().rstrip("=")
    return f"head.{body}.sig"


class SheetGate(unittest.TestCase):
    def ask(self, token, index=None):
        """Run the handler's sheet() with a cached sheet for GID; -> (what json() got, feed calls)."""
        handler = mock.Mock()
        with mock.patch.object(server.BOARD, "token", token), \
                mock.patch.object(server.BOARD, "index", index or {}), \
                mock.patch.dict(server.SHEETS, {GID: (time.time(), SHEET)}, clear=True), \
                mock.patch.object(server.BOARD, "sheet", return_value=SHEET) as feed:
            server.Handler.sheet(handler, GID)
        return handler.json.call_args.args, feed

    def test_expired_pass_does_not_serve_cached_sheet(self):
        """The pass ran out a second ago: 402, and the feed is not asked (the cache is not used)."""
        args, feed = self.ask(pass_token(time.time() - 1))
        self.assertEqual(args[0], 402)
        self.assertEqual(args[1]["error"], "game sheets are Premium: Settings › slayarr Premium")
        feed.assert_not_called()

    def test_no_pass_does_not_serve_cached_sheet(self):
        args, feed = self.ask("")
        self.assertEqual(args[0], 402)
        feed.assert_not_called()

    def test_valid_pass_serves_cached_sheet(self):
        """A live pass and a fresh cache: the sheet comes from the cache, no upstream call."""
        args, feed = self.ask(pass_token(time.time() + 3600))
        self.assertEqual(args, (200, SHEET))
        feed.assert_not_called()

    def test_free_serves_cached_sheet(self):
        """Premium is free while testing (the feed's index says until when): cache still works."""
        args, feed = self.ask("", index={"free": time.time() + 3600})
        self.assertEqual(args, (200, SHEET))
        feed.assert_not_called()

    def ask_uncached(self, sheet):
        """Run the handler's sheet() with nothing cached; -> (the mock handler, what it kept)."""
        handler = mock.Mock()
        with mock.patch.object(server.BOARD, "token", pass_token(time.time() + 3600)), \
                mock.patch.object(server.BOARD, "index", {}), \
                mock.patch.dict(server.SHEETS, {}, clear=True), \
                mock.patch.object(server.BOARD, "sheet", return_value=sheet):
            server.Handler.sheet(handler, GID)
            kept = dict(server.SHEETS)
        return handler, kept

    def test_a_thin_sheet_is_passed_through_and_never_kept(self):
        """The feed is still fetching the game: the page draws what it has, and its quiet re-fetch
        must reach the feed again, not this cache."""
        pending = {**SHEET, "pending": True}
        handler, kept = self.ask_uncached(pending)
        self.assertEqual(kept, {})
        handler.json.assert_not_called()
        args, kwargs = handler.send.call_args
        self.assertEqual((args[0], json.loads(args[1])), (200, pending))
        self.assertEqual(kwargs["headers"], {"Cache-Control": "no-store"})

    def test_a_whole_sheet_is_kept(self):
        handler, kept = self.ask_uncached(SHEET)
        self.assertEqual((kept[GID][1], handler.json.call_args.args), (SHEET, (200, SHEET)))


if __name__ == "__main__":
    unittest.main()
