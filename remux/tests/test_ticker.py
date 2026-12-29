"""Tests for the autocast sports scoreboard ticker (remux/ticker.py + server.py routes).

Covers failure cases first (overlapping requests, bad input, cancel, timeout, raster fallback),
then SVG contract (hero, live/upcoming, weather icons, no-weather, team colors, ±8px shift),
real ffmpeg/ffprobe TS HLS (H.264 + silent AAC, monotonic PTS across minute boundary), and
HTTP routing in remux/server.py (CORS *, token check, preview.png, zero MAX_SESSIONS slots).

Run: cd remux && python3 -m unittest discover -s tests -p test_ticker.py
"""

import base64
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("VIDEO_ENCODER", "x264")
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import server  # noqa: E402
import ticker  # noqa: E402

# Minimal valid 1x1 red PNG as a data URI for embedded logo tests.
TINY_PNG_B64 = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def sample_payload(mode="live"):
    """Fixture matching the indexer's GET /ticker/data?rule=<id> contract."""
    # Fixed timestamp: Sat Dec 26 2026 19:14:00 CST (America/Chicago)
    now_ts = 1798334040
    next_game = {
        "id": "nfl:401", "lg": "nfl", "t": now_ts + 16 * 60, "st": "pre",
        "d": "7:30 PM", "tv": "CBS", "o": "BAL -2.5 · O/U 48.5",
        "a": {"abbr": "KC", "name": "Chiefs", "score": "", "rank": None, "rec": "11-4",
              "color": "#E31837", "logo": TINY_PNG_B64},
        "h": {"abbr": "BAL", "name": "Ravens", "score": "", "rank": None, "rec": "10-5",
              "color": "#241773", "logo": TINY_PNG_B64},
    }
    live_games = [
        {
            "id": "nba:1", "lg": "nba", "t": now_ts - 3600, "st": "in",
            "d": "Q4 4:12", "tv": "ESPN",
            "a": {"abbr": "BOS", "name": "Celtics", "score": "94", "rank": None, "rec": "22-7",
                  "color": "#007A33", "logo": TINY_PNG_B64},
            "h": {"abbr": "NYK", "name": "Knicks", "score": "91", "rank": None, "rec": "19-10",
                  "color": "#006BB6", "logo": TINY_PNG_B64},
        },
        {
            "id": "nhl:2", "lg": "nhl", "t": now_ts - 2400, "st": "in",
            "d": "2ND 11:08", "tv": "TNT",
            "a": {"abbr": "DAL", "name": "Stars", "score": "3", "rank": None, "rec": "21-10",
                  "color": "#006847", "logo": ""},
            "h": {"abbr": "COL", "name": "Avalanche", "score": "2", "rank": None, "rec": "20-11",
                  "color": "#6F263D", "logo": ""},
        },
        {
            "id": "ncaab:3", "lg": "ncaab", "t": now_ts - 3000, "st": "in",
            "d": "2H 6:40", "tv": "ABC",
            "a": {"abbr": "DUKE", "name": "Duke", "score": "68", "rank": 4, "rec": "11-1",
                  "color": "#003087", "logo": ""},
            "h": {"abbr": "KU", "name": "Kansas", "score": "65", "rank": 9, "rec": "10-2",
                  "color": "#0051BA", "logo": ""},
        },
    ]
    upcoming_games = [
        {
            "id": "nfl:10", "lg": "nfl", "t": now_ts + 61 * 60, "st": "pre",
            "d": "8:15 PM", "tv": "NBC", "o": "BUF -3.5",
            "a": {"abbr": "BUF", "name": "Bills", "score": "", "rank": None, "rec": "11-4",
                  "color": "#00338D", "logo": ""},
            "h": {"abbr": "CIN", "name": "Bengals", "score": "", "rank": None, "rec": "8-7",
                  "color": "#FB4F14", "logo": ""},
        },
        {
            "id": "nba:11", "lg": "nba", "t": now_ts + 106 * 60, "st": "pre",
            "d": "9:00 PM", "tv": "ESPN", "o": "DEN -4.5",
            "a": {"abbr": "LAL", "name": "Lakers", "score": "", "rank": None, "rec": "17-12",
                  "color": "#552583", "logo": ""},
            "h": {"abbr": "DEN", "name": "Nuggets", "score": "", "rank": None, "rec": "18-11",
                  "color": "#0E2240", "logo": ""},
        },
        {
            "id": "nhl:12", "lg": "nhl", "t": now_ts + 136 * 60, "st": "pre",
            "d": "9:30 PM", "tv": "ESPN+", "o": "EDM -125",
            "a": {"abbr": "EDM", "name": "Oilers", "score": "", "rank": None, "rec": "22-11",
                  "color": "#041E42", "logo": ""},
            "h": {"abbr": "VGK", "name": "Golden Knights", "score": "", "rank": None, "rec": "23-9",
                  "color": "#B4975A", "logo": ""},
        },
    ]
    recent_games = [
        {
            "id": "nfl:99", "lg": "nfl", "t": now_ts - 14400, "st": "post",
            "d": "Final", "tv": "FOX",
            "a": {"abbr": "GB", "name": "Packers", "score": "27", "rank": None, "rec": "11-4",
                  "color": "#203731", "logo": ""},
            "h": {"abbr": "MIN", "name": "Vikings", "score": "24", "rank": None, "rec": "12-3",
                  "color": "#4F2683", "logo": ""},
        },
    ]
    weather = {"temp": 58, "unit": "F", "condition": "Partly cloudy", "icon": "partly", "city": "Austin"}

    if mode == "upcoming":
        return {
            "tz": "America/Chicago", "tv_name": "Living Room", "leagues": ["nfl", "nba", "nhl"],
            "next_game": next_game, "live": [], "upcoming": upcoming_games, "recent": recent_games,
            "weather": weather, "updated": now_ts,
        }
    if mode == "no-weather":
        return {
            "tz": "America/Chicago", "tv_name": "", "leagues": ["nfl", "nba"],
            "next_game": next_game, "live": live_games[:2], "upcoming": upcoming_games[:2], "recent": [],
            "weather": None, "updated": now_ts,
        }
    return {
        "tz": "America/Chicago", "tv_name": "Living Room", "leagues": ["nfl", "nba", "nhl", "ncaab"],
        "next_game": next_game, "live": live_games, "upcoming": upcoming_games, "recent": recent_games,
        "weather": weather, "updated": now_ts,
    }


class TestTickerFailures(unittest.TestCase):
    """Failure cases: overlapping requests, bad input, cancel, timeout, fallback."""

    def test_overlapping_requests_deduplicate_render_and_encode(self):
        calls = {"fetch": 0, "encode": 0}
        barrier = threading.Event()

        def fake_fetch(rule_id, timeout=5.0):
            calls["fetch"] += 1
            return sample_payload("live")

        def fake_encode(png_bytes, pts_offset, seg_dur=6, seg_count=10, timeout=30.0, cancel=None,
                        ribbon=None, live_dot=None):
            calls["encode"] += 1
            calls["ribbon"] = ribbon
            calls["live_dot"] = live_dot
            barrier.wait(timeout=2.0)
            return [f"TS-{pts_offset}-{i}".encode() for i in range(seg_count)]

        def fake_raster(svg_text, data, now, timeout=10.0, cancel=None):
            return b"\x89PNG\r\n\x1a\nfake"

        now = 1798334040.0
        mgr = ticker.TickerManager(fetch_data=fake_fetch, rasterize=fake_raster, encode_minute=fake_encode,
                                   clock=lambda: now)
        seq = int(now // ticker.SEG_DUR)
        results = []
        errors = []

        def worker():
            try:
                results.append(mgr.segment("r_abc12345", seq))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        time.sleep(0.05)
        barrier.set()
        for t in threads:
            t.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 5)
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(calls["fetch"], 1)
        self.assertEqual(calls["encode"], 1)
        self.assertIsNotNone(calls["live_dot"])

    def test_bad_input_svg_is_valid_xml_and_safe(self):
        bad = {
            "tz": "Not/A_Real_Zone",
            "tv_name": "<script>alert('x')</script> & \"TV\"",
            "next_game": {
                "id": "nfl:bad", "lg": "nfl", "t": "not-a-number", "st": "pre",
                "d": "<b>soon</b>", "tv": "A&E", "o": "X < Y",
                "a": {"abbr": "A&B", "name": "Team <One>", "score": None, "rank": "bad",
                      "rec": "1-0", "color": "javascript:alert(1)", "logo": "http://evil.example/a.png"},
                "h": {"abbr": "C>D", "name": "Team \"Two\"", "score": None, "rank": 0,
                      "rec": None, "color": "#12", "logo": "file:///etc/passwd"},
            },
            "live": [
                {"id": "f1:1", "lg": "f1", "t": 1798334040, "st": "in", "d": "Lap 12",
                 "r": {"ev": "Monaco GP & Sprint", "ses": "Race", "at": "Monaco"}},
                "not-a-dict",
            ],
            "upcoming": None,
            "recent": [],
            "weather": {"temp": "bad", "unit": "K", "condition": "<rain>", "icon": "tornado", "city": "O'Hare"},
        }
        svg = ticker.render_svg(bad, now=1798334040.0)
        root = ET.fromstring(svg.encode("utf-8"))
        self.assertEqual(root.attrib["width"], "1920")
        self.assertEqual(root.attrib["height"], "1080")
        self.assertNotIn("http://evil.example", svg)
        self.assertNotIn("file:///etc/passwd", svg)
        self.assertNotIn("javascript:alert", svg)

    def test_bad_rule_id_and_out_of_window_segment_rejected(self):
        mgr = ticker.TickerManager(fetch_data=lambda r, timeout=5.0: sample_payload(),
                                   clock=lambda: 1798334040.0)
        for bad_rule in ("", "../etc", "a/b", "has space", "x" * 65):
            with self.assertRaises(ticker.TickerBadInput):
                mgr.playlist(bad_rule)
        cur_seq = int(1798334040.0 // ticker.SEG_DUR)
        with self.assertRaises(ticker.TickerNotFound):
            mgr.segment("r_abc12345", cur_seq - 50)
        with self.assertRaises(ticker.TickerNotFound):
            mgr.segment("r_abc12345", cur_seq + 50)
        with self.assertRaises(ticker.TickerNotFound):
            mgr.segment("r_abc12345", -1)

    def test_cancel_aborts_before_and_during_render(self):
        cancel = threading.Event()
        cancel.set()
        mgr = ticker.TickerManager(fetch_data=lambda r, timeout=5.0: sample_payload(),
                                   clock=lambda: 1798334040.0)
        with self.assertRaises(ticker.TickerCancelled):
            mgr.preview_png("r_abc12345", cancel=cancel)

        # Cancel while subprocess is running kills it promptly.
        started = threading.Event()
        cancel2 = threading.Event()

        real_popen = subprocess.Popen

        def slow_cmd(*args, **kwargs):
            started.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(30)"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def trigger():
            started.wait(timeout=2.0)
            cancel2.set()

        t = threading.Thread(target=trigger)
        t.start()
        t0 = time.monotonic()
        with mock.patch("subprocess.Popen", side_effect=slow_cmd):
            with self.assertRaises(ticker.TickerCancelled):
                ticker._run_cmd(["dummy"], timeout=10.0, cancel=cancel2)
        t.join(timeout=2.0)
        self.assertLess(time.monotonic() - t0, 3.0)

    def test_timeout_aborts_subprocess_and_fetch(self):
        t0 = time.monotonic()
        with self.assertRaises(ticker.TickerTimeout):
            ticker._run_cmd([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.2)
        self.assertLess(time.monotonic() - t0, 3.0)

        def hanging_fetch(rule_id, timeout=5.0):
            raise TimeoutError("indexer timed out")

        mgr = ticker.TickerManager(fetch_data=hanging_fetch, clock=lambda: 1798334040.0)
        with self.assertRaises(ticker.TickerUpstreamError):
            mgr.preview_png("r_abc12345")

    def test_rsvg_missing_falls_back_to_drawtext_png(self):
        data = sample_payload("live")
        svg = ticker.render_svg(data, now=1798334040.0)
        with mock.patch("shutil.which", return_value=None):
            png = ticker.rasterize_svg(svg, data, now=1798334040.0)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(png), 1000)

    def test_ribbon_bad_input_huge_list_empty_and_cancel_timeout(self):
        # Empty payload -> no ribbon, valid SVG, no crash
        empty_svg, cyc, sw = ticker.render_ribbon_svg({}, now=1798334040.0)
        self.assertIsNone(empty_svg)
        self.assertEqual((cyc, sw), (0, 0))
        ET.fromstring(ticker.render_svg({}, now=1798334040.0).encode("utf-8"))

        # Malicious/malformed record strings & long names on grid cards
        bad_rec = sample_payload("live")
        bad_rec["live"][0]["a"]["name"] = "North Carolina State Wolfpack <script>"
        bad_rec["live"][0]["a"]["rec"] = "18-6-1 & <bad>"
        bad_rec["live"][0]["a"]["rank"] = 12
        bad_rec["live"][0]["h"]["rec"] = None
        svg_bad = ticker.render_svg(bad_rec, now=1798334040.0)
        ET.fromstring(svg_bad.encode("utf-8"))
        self.assertNotIn("<script>", svg_bad)
        self.assertNotIn("<bad>", svg_bad)

        # Maximum-size payload (24 live + 24 upcoming + 24 recent + 1 distinct next_game = 73 games):
        # EVERY distinct game must appear in the ribbon, over the minutes, without dropping any tail items.
        def mk_max_game(prefix, idx, st):
            return {
                "id": f"{prefix}:{idx}", "lg": "ncaab" if prefix == "U" else "nba",
                "t": 1798334040 + idx * 600, "st": st,
                "d": f"Q4 {idx:02d}:00" if st == "in" else ("Final" if st == "post" else "8:00 PM"),
                "tv": "ESPN+",
                "a": {"abbr": f"{prefix}A{idx:02d}", "name": f"Away{idx}",
                      "score": "98" if st != "pre" else "", "rec": "15-6", "color": "#112233"},
                "h": {"abbr": f"{prefix}H{idx:02d}", "name": f"Home{idx}",
                      "score": "95" if st != "pre" else "", "rec": "14-7", "color": "#445566"},
            }

        max_payload = sample_payload("live")
        max_payload["live"] = [mk_max_game("L", i, "in") for i in range(24)]
        max_payload["upcoming"] = [mk_max_game("U", i, "pre") for i in range(24)]
        max_payload["recent"] = [mk_max_game("R", i, "post") for i in range(24)]
        max_payload["next_game"] = mk_max_game("N", 99, "pre")
        # A line this long is shown a part a minute, at a pace that can be read, and each part ends
        # with the start of the next: the minute change doesn't show.
        minutes = [ticker.render_ribbon_svg(max_payload, now=1798334040.0 + 60 * m) for m in range(12)]
        parts = next(n for n in range(2, 12) if minutes[n][0] == minutes[0][0])
        seen = ""
        for m in range(parts):
            rib_svg, cycle_w, strip_w = minutes[m]
            ET.fromstring(rib_svg.encode("utf-8"))
            self.assertEqual(strip_w, cycle_w + ticker.WIDTH)
            self.assertEqual((cycle_w % 2, strip_w % 2), (0, 0))
            loops, pps, _ = ticker.ribbon_scroll_params(cycle_w, 60, ticker.TICKER_FPS)
            self.assertEqual(loops, 1)
            self.assertTrue(60 < pps < 170, pps)
            part, after = rib_svg.split(f'<g transform="translate({cycle_w},0)">')
            after = after.split("</g></svg>")[0]
            self.assertTrue(minutes[m + 1][0].split('<g id="ribbon-cycle">')[1].startswith(after))
            seen += part
        # Verify all 73 distinct games (including all 24 finals and the distinct next_game) are present, once
        for name in [f"{p}{s}{i:02d}" for p in "LUR" for s in "AH" for i in range(24)] + ["NA99", "NH99"]:
            self.assertEqual(seen.count(f">{name}<"), 1, name)
        rib_svg, cycle_w, strip_w = minutes[0]
        # Integer seamless loop in 60s
        loops, pps, ppf = ticker.ribbon_scroll_params(cycle_w, 60, ticker.TICKER_FPS)
        self.assertGreaterEqual(loops, 1)
        x_end = (60 * ticker.TICKER_FPS * ppf) % cycle_w
        self.assertAlmostEqual(min(x_end, cycle_w - x_end), 0.0, places=5)

        # Cancel before rasterize_ribbon
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ticker.TickerCancelled):
            ticker.rasterize_ribbon(rib_svg, strip_w, cancel=cancel)

        # Cancel and timeout during encode_minute_ts with ribbon + live_dot
        with mock.patch("shutil.which", return_value=None):
            bg_png = ticker.rasterize_svg(svg_bad, bad_rec, now=1798334040.0)
            rib_png = ticker.rasterize_ribbon(rib_svg, strip_w)
        ribbon_info = (rib_png, cycle_w)
        with self.assertRaises(ticker.TickerCancelled):
            ticker.encode_minute_ts(bg_png, 0.0, seg_dur=6, seg_count=1,
                                    cancel=cancel, ribbon=ribbon_info, live_dot=(100, 446))
        with self.assertRaises(ticker.TickerTimeout):
            ticker.encode_minute_ts(bg_png, 0.0, seg_dur=6, seg_count=10,
                                    timeout=0.05, ribbon=ribbon_info, live_dot=(100, 446))


class TestTickerArtworkAndHLS(unittest.TestCase):
    """Contract tests: SVG elements, shift, token, and real ffmpeg/ffprobe TS HLS."""

    def test_token_check(self):
        tok = ticker.make_token("r_1234abcd", "my-secret")
        self.assertRegex(tok, r"^[0-9a-f]{24}$")
        self.assertTrue(ticker.check_token("r_1234abcd", tok, "my-secret"))
        self.assertFalse(ticker.check_token("r_1234abcd", tok, "other-secret"))
        self.assertFalse(ticker.check_token("r_other000", tok, "my-secret"))
        self.assertFalse(ticker.check_token("r_1234abcd", "bad", "my-secret"))
        # Empty signing secret must be rejected (never fail open)
        with self.assertRaises(ValueError):
            ticker.make_token("r_1234abcd", "")
        with self.assertRaises(ValueError):
            ticker.make_token("r_1234abcd", b"")
        import hashlib, hmac
        empty_mac = hmac.new(b"", b"ticker:r_1234abcd", hashlib.sha256).hexdigest()[:24]
        self.assertFalse(ticker.check_token("r_1234abcd", empty_mac, ""))
        self.assertFalse(ticker.check_token("r_1234abcd", empty_mac, b""))

    def test_pixel_shift_within_8px_and_moves_each_minute(self):
        seen = set()
        for m in range(60):
            dx, dy = ticker.pixel_shift(m)
            self.assertGreaterEqual(dx, -8)
            self.assertLessEqual(dx, 8)
            self.assertGreaterEqual(dy, -8)
            self.assertLessEqual(dy, 8)
            seen.add((dx, dy))
        self.assertGreater(len(seen), 8)

    def test_svg_modes_and_all_weather_icons(self):
        for mode in ("live", "upcoming", "no-weather"):
            svg = ticker.render_svg(sample_payload(mode), now=1798334040.0)
            ET.fromstring(svg.encode("utf-8"))
            self.assertIn("data:image/svg+xml;base64,", svg)
            self.assertIn(ticker._BRAND_LOGO_URI, svg)
            self.assertNotIn(">SLAYARR</text>", svg)
            self.assertNotIn(">1/1</text>", svg)
            self.assertIn("CHIEFS", svg)
            self.assertIn("RAVENS", svg)
            if mode == "no-weather":
                self.assertNotIn("AUSTIN", svg)
                self.assertNotIn("58°F", svg)
            else:
                self.assertIn("AUSTIN", svg)
                self.assertIn("58°F", svg)
            if mode == "live":
                self.assertIn(TINY_PNG_B64, svg)
                self.assertIn("#E31837", svg)
                self.assertIn("#241773", svg)
                # Team records on 2x3 grid cards
                self.assertIn("22-7", svg)
                self.assertIn("19-10", svg)
                self.assertIn("21-10", svg)
                self.assertIn("20-11", svg)
                self.assertIn("11-1", svg)
                self.assertIn("10-2", svg)
                self.assertIn("23-9", svg)

        for icon in ("sun", "partly", "cloud", "rain", "snow", "storm", "fog"):
            d = sample_payload("live")
            d["weather"]["icon"] = icon
            svg = ticker.render_svg(d, now=1798334040.0)
            ET.fromstring(svg.encode("utf-8"))

    def test_grid_card_records_and_truncation(self):
        payload = sample_payload("live")
        payload["live"][0]["a"]["name"] = "Golden Knights Extra Long"
        payload["live"][0]["a"]["rec"] = "8-6-1"
        payload["live"][0]["h"]["name"] = "Avalanche"
        payload["live"][0]["h"]["rec"] = "20-11-3"
        svg = ticker.render_svg(payload, now=1798334040.0)
        ET.fromstring(svg.encode("utf-8"))
        self.assertIn("8-6-1", svg)
        self.assertIn("20-11-3", svg)
        # Long name should be truncated cleanly with ellipsis before the score
        self.assertNotIn("Golden Knights Extra Long", svg)
        self.assertIn("…", svg)
        # Short name should remain intact beside its record
        self.assertIn("Avalanche", svg)

    def test_ribbon_svg_and_seamless_minute_loop(self):
        payload = sample_payload("live")
        rib_svg, cycle_w, strip_w = ticker.render_ribbon_svg(payload, now=1798334040.0)
        self.assertIsNotNone(rib_svg)
        ET.fromstring(rib_svg.encode("utf-8"))
        self.assertGreaterEqual(cycle_w, ticker.WIDTH)
        self.assertEqual(strip_w, cycle_w + ticker.WIDTH)
        # Contains all games across live, upcoming, recent
        for abbr in ("BOS", "NYK", "DAL", "COL", "DUKE", "KU", "BUF", "CIN", "LAL", "DEN", "EDM", "VGK", "GB", "MIN"):
            self.assertIn(abbr, rib_svg)
        # Contains team color dots
        self.assertIn("#007A33", rib_svg)
        self.assertIn("#006BB6", rib_svg)

        # Seamless loop math across the 60s minute boundary
        total_dur = ticker.SEG_DUR * ticker.SEGS_PER_MIN
        loops, px_per_sec, px_per_frame = ticker.ribbon_scroll_params(cycle_w, total_dur, ticker.TICKER_FPS)
        self.assertGreaterEqual(loops, 1)
        self.assertIsInstance(loops, int)
        total_frames = total_dur * ticker.TICKER_FPS
        # Frame 0 of minute M and frame 0 of minute M+1 (frame total_frames) land at the exact same x (0.0)
        x_start = (0 * px_per_frame) % cycle_w
        x_end = (total_frames * px_per_frame) % cycle_w
        self.assertAlmostEqual(x_start, 0.0, places=6)
        self.assertAlmostEqual(min(x_end, cycle_w - x_end), 0.0, places=6)
        # Last frame of minute M is exactly one frame-step before cycle_w
        x_last = ((total_frames - 1) * px_per_frame) % cycle_w
        self.assertAlmostEqual(cycle_w - x_last, px_per_frame, places=4)

        # Preview SVG includes ribbon snapshot; video background SVG omits static ribbon text
        svg_preview = ticker.render_svg(payload, now=1798334040.0, include_ribbon=True)
        svg_bg = ticker.render_svg(payload, now=1798334040.0, include_ribbon=False)
        ET.fromstring(svg_preview.encode("utf-8"))
        ET.fromstring(svg_bg.encode("utf-8"))
        self.assertIn("ribbon-cycle", svg_preview)
        self.assertNotIn("ribbon-cycle", svg_bg)

        # Inter opentype path is in the fallback font search list
        self.assertIn("/usr/share/fonts/opentype/inter/Inter-Bold.otf", ticker._FALLBACK_FONT_CANDIDATES)

        # LIVE dot pulse only activates when live games exist
        seen_dots = []

        def cap_encode(png_bytes, pts_offset, seg_dur=6, seg_count=10, timeout=30.0, cancel=None,
                       ribbon=None, live_dot=None):
            seen_dots.append(live_dot)
            return [b"TS"] * seg_count

        mgr_up = ticker.TickerManager(
            fetch_data=lambda r, timeout=5.0: sample_payload("upcoming"),
            rasterize=lambda *a, **k: b"\x89PNG\r\n\x1a\nfake",
            encode_minute=cap_encode,
            clock=lambda: 1798334040.0,
        )
        mgr_up.playlist("r_nolive01")
        self.assertEqual(seen_dots, [None])

    def test_svg_paginates_columns_by_minute_with_page_badge(self):
        now_base = 1798334040.0  # minute_idx = 29972234; align to % 3 == 0 below
        m0 = (int(now_base // 60) // 3) * 3

        def mk_game(prefix, idx, st):
            return {
                "id": f"{prefix}:{idx}", "lg": "nhl", "t": m0 * 60 + idx * 600, "st": st,
                "d": f"P2 {idx}:00" if st == "in" else ("Final" if st == "post" else "8:00 PM"),
                "tv": "ESPN",
                "a": {"abbr": f"A{idx}", "name": f"{prefix}Away{idx}", "score": "2" if st != "pre" else "",
                      "rank": None, "rec": "10-5", "color": "#112233", "logo": ""},
                "h": {"abbr": f"H{idx}", "name": f"{prefix}Home{idx}", "score": "1" if st != "pre" else "",
                      "rank": None, "rec": "9-6", "color": "#445566", "logo": ""},
            }

        payload = sample_payload("live")
        payload["live"] = [mk_game("Live", i, "in") for i in range(1, 8)]          # 7 -> 3 pages (3, 3, 1)
        payload["upcoming"] = [mk_game("Next", i, "pre") for i in range(1, 9)]     # 8 -> 3 pages (3, 3, 2)

        # Page 1/3 (minute m0)
        svg0 = ticker.render_svg(payload, now=m0 * 60.0)
        ET.fromstring(svg0.encode("utf-8"))
        self.assertEqual(svg0.count(">1/3</text>"), 2)
        self.assertIn("LiveAway1", svg0)
        self.assertIn("LiveAway3", svg0)
        self.assertNotIn("LiveAway4", svg0)
        self.assertIn("NextAway1", svg0)
        self.assertNotIn("NextAway4", svg0)

        # Page 2/3 (minute m0 + 1)
        svg1 = ticker.render_svg(payload, now=(m0 + 1) * 60.0)
        ET.fromstring(svg1.encode("utf-8"))
        self.assertEqual(svg1.count(">2/3</text>"), 2)
        self.assertNotIn("LiveAway1", svg1)
        self.assertIn("LiveAway4", svg1)
        self.assertIn("LiveAway6", svg1)
        self.assertNotIn("LiveAway7", svg1)
        self.assertIn("NextAway4", svg1)
        self.assertIn("NextAway6", svg1)

        # Page 3/3 (minute m0 + 2)
        svg2 = ticker.render_svg(payload, now=(m0 + 2) * 60.0)
        ET.fromstring(svg2.encode("utf-8"))
        self.assertEqual(svg2.count(">3/3</text>"), 2)
        self.assertIn("LiveAway7", svg2)
        self.assertNotIn("LiveAway6", svg2)
        self.assertIn("NextAway7", svg2)
        self.assertIn("NextAway8", svg2)

        # Wraps back to page 1/3 (minute m0 + 3)
        svg3 = ticker.render_svg(payload, now=(m0 + 3) * 60.0)
        self.assertEqual(svg3.count(">1/3</text>"), 2)
        self.assertIn("LiveAway1", svg3)

        # Recent-finals fallback in left column also paginates
        payload_recent = sample_payload("upcoming")
        payload_recent["recent"] = [mk_game("Fin", i, "post") for i in range(1, 5)]  # 4 -> 2 pages
        m_even = (m0 // 2) * 2
        svgr0 = ticker.render_svg(payload_recent, now=m_even * 60.0)
        svgr1 = ticker.render_svg(payload_recent, now=(m_even + 1) * 60.0)
        self.assertIn(">1/2</text>", svgr0)
        self.assertIn("FinAway1", svgr0)
        self.assertNotIn("FinAway4", svgr0)
        self.assertIn(">2/2</text>", svgr1)
        self.assertIn("FinAway4", svgr1)
        self.assertNotIn("FinAway1", svgr1)

    def test_hls_ts_ffprobe_and_monotonic_pts_across_minute_boundary(self):
        # Clock at 1798334094 (54s into minute -> seq ends in 9; next seq 6s later is new minute!)
        t_box = [1798334094.0]
        mgr = ticker.TickerManager(fetch_data=lambda r, timeout=5.0: sample_payload("live"),
                                   clock=lambda: t_box[0])
        pl1 = mgr.playlist("r_test0001")
        self.assertIn("#EXTM3U", pl1)
        self.assertIn("#EXT-X-TARGETDURATION:6", pl1)
        seq1 = int(t_box[0] // ticker.SEG_DUR)
        self.assertIn(f"seg{seq1}.ts", pl1)

        seg_a = mgr.segment("r_test0001", seq1)
        # Advance 6 seconds into the next minute
        t_box[0] += ticker.SEG_DUR
        pl2 = mgr.playlist("r_test0001")
        seq2 = int(t_box[0] // ticker.SEG_DUR)
        self.assertEqual(seq2, seq1 + 1)
        self.assertIn(f"seg{seq2}.ts", pl2)
        self.assertNotEqual(pl1, pl2)

        seg_b = mgr.segment("r_test0001", seq2)

        # Verify both segments with ffprobe: H.264 1920x1080 + AAC 48kHz + monotonic PTS
        with tempfile.TemporaryDirectory() as td:
            starts = []
            for idx, blob in enumerate((seg_a, seg_b)):
                p = os.path.join(td, f"s{idx}.ts")
                with open(p, "wb") as f:
                    f.write(blob)
                out = subprocess.check_output([
                    "ffprobe", "-v", "error", "-print_format", "json",
                    "-show_streams", "-show_format", p
                ]).decode()
                info = json.loads(out)
                codecs = {s["codec_type"]: s for s in info["streams"]}
                self.assertEqual(codecs["video"]["codec_name"], "h264")
                self.assertEqual(codecs["video"]["width"], 1920)
                self.assertEqual(codecs["video"]["height"], 1080)
                self.assertEqual(codecs["audio"]["codec_name"], "aac")
                self.assertEqual(int(codecs["audio"]["sample_rate"]), 48000)
                dur = float(info["format"]["duration"])
                self.assertGreater(dur, 5.5)
                self.assertLess(dur, 6.5)
                starts.append(float(info["format"]["start_time"]))
            # Second segment (in the next minute) must advance PTS monotonically by ~6s
            self.assertGreater(starts[1], starts[0] + 5.0)
            self.assertLess(starts[1], starts[0] + 7.0)

        # Zero MAX_SESSIONS slots used
        with server._sessions_lock:
            self.assertEqual(server.active_count(), 0)

    def test_cold_start_across_minute_boundary_all_segments_continuous(self):
        # Cold start 12s into a minute (slot 2): initial 5-segment playlist advertises
        # 2 segments from the previous minute and 3 from the current minute. Every advertised
        # segment must be fetchable with continuous monotonic PTS (no ~24h backward jump).
        now = 1798334112.0  # 1798334100 + 12 (slot 2 of minute 29972235)
        mgr = ticker.TickerManager(fetch_data=lambda r, timeout=5.0: sample_payload("live"),
                                   clock=lambda: now)
        pl = mgr.playlist("r_cold0001")
        segs = [ln.strip() for ln in pl.splitlines() if ln.strip().endswith(".ts")]
        self.assertEqual(len(segs), ticker.WINDOW)
        seqs = [int(ticker.SEG_RE.fullmatch(s)[1]) for s in segs]
        # Confirm the playlist genuinely spans the minute boundary
        self.assertEqual(seqs[0] // ticker.SEGS_PER_MIN + 1, seqs[-1] // ticker.SEGS_PER_MIN)

        with tempfile.TemporaryDirectory() as td:
            starts = []
            for seq in seqs:
                blob = mgr.segment("r_cold0001", seq)
                p = os.path.join(td, f"seg{seq}.ts")
                with open(p, "wb") as f:
                    f.write(blob)
                out = subprocess.check_output([
                    "ffprobe", "-v", "error", "-print_format", "json",
                    "-show_format", p
                ]).decode()
                starts.append(float(json.loads(out)["format"]["start_time"]))
            for i in range(1, len(starts)):
                delta = starts[i] - starts[i - 1]
                self.assertGreater(delta, 5.0, f"non-monotonic PTS jump at index {i}: {starts}")
                self.assertLess(delta, 7.0, f"PTS gap too large at index {i}: {starts}")

    def test_restart_keeps_timestamps_continuous_across_consecutive_minutes(self):
        # Simulate a converter restart: manager 1 serves minute M, then a brand-new manager 2
        # serves minute M+1. Timestamps must keep rising seamlessly across the boundary.
        t1 = 1798334094.0  # slot 9 (last segment) of minute 29972234
        t2 = t1 + ticker.SEG_DUR  # slot 0 (first segment) of minute 29972235
        mgr1 = ticker.TickerManager(fetch_data=lambda r, timeout=5.0: sample_payload("live"),
                                    clock=lambda: t1)
        mgr2 = ticker.TickerManager(fetch_data=lambda r, timeout=5.0: sample_payload("live"),
                                    clock=lambda: t2)
        seq1 = int(t1 // ticker.SEG_DUR)
        seq2 = int(t2 // ticker.SEG_DUR)
        self.assertEqual(seq2, seq1 + 1)
        self.assertEqual(seq1 // ticker.SEGS_PER_MIN + 1, seq2 // ticker.SEGS_PER_MIN)

        seg1 = mgr1.segment("r_restart1", seq1)
        seg2 = mgr2.segment("r_restart1", seq2)

        with tempfile.TemporaryDirectory() as td:
            starts = []
            for seq, blob in ((seq1, seg1), (seq2, seg2)):
                p = os.path.join(td, f"seg{seq}.ts")
                with open(p, "wb") as f:
                    f.write(blob)
                out = subprocess.check_output([
                    "ffprobe", "-v", "error", "-print_format", "json",
                    "-show_format", p
                ]).decode()
                starts.append(float(json.loads(out)["format"]["start_time"]))
            delta = starts[1] - starts[0]
            self.assertGreater(delta, 5.0, f"PTS jumped across restart: {starts}")
            self.assertLess(delta, 7.0, f"PTS gap across restart: {starts}")

    def test_playing_tv_survives_an_indexer_outage_and_the_token_still_fails_closed(self):
        rule, secret = "r_outage01", b"link-secret"
        tok = ticker.make_token(rule, secret)
        idx = {"now": 1798334100.0, "mode": "ok", "secret": secret}

        def fetch(r, timeout=5.0):
            if idx["mode"] == "down":
                raise ticker.TickerUpstreamError("connection refused")
            if idx["mode"] == "gone":
                raise ticker.TickerNotFound("no such rule")
            return dict(sample_payload("live"), token=ticker.make_token(r, idx["secret"]))

        mgr = ticker.TickerManager(fetch_data=fetch, clock=lambda: idx["now"],
                                   rasterize=lambda *a, **k: b"png",
                                   encode_minute=lambda *a, **k: [b"G"] * ticker.SEGS_PER_MIN)
        mgr.playlist(rule, token=tok)

        # Indexer down, more than 60s after the token was checked
        idx["mode"] = "down"
        idx["now"] += 61
        cached = int(idx["now"] // ticker.SEG_DUR) - 1  # in the minute already made
        self.assertEqual(mgr.segment(rule, cached, token=tok), b"G")
        for _ in range(3):
            self.assertIn(".ts", mgr.playlist(rule, token=tok))
            self.assertEqual(mgr.segment(rule, int(idx["now"] // ticker.SEG_DUR), token=tok), b"G")
            idx["now"] += 60

        # No video for a wrong token or a rule never seen, cached segments included
        seq = int(idx["now"] // ticker.SEG_DUR)
        for r, t in ((rule, "deadbeef" * 3), ("r_never001", ticker.make_token("r_never001", secret))):
            with self.assertRaises(ticker.TickerError):
                mgr.playlist(r, token=t)
            with self.assertRaises(ticker.TickerError):
                mgr.segment(r, seq - 10, token=t)

        # The rule is deleted: it stops, and stays stopped when the indexer goes down again
        idx["mode"] = "gone"
        with self.assertRaises(ticker.TickerNotFound):
            mgr.playlist(rule, token=tok)
        idx["mode"] = "down"
        with self.assertRaises(ticker.TickerError):
            mgr.playlist(rule, token=tok)
        with self.assertRaises(ticker.TickerError):
            mgr.segment(rule, seq - 10, token=tok)

        # The link secret changed while this minute's video is cached: the new token works at once
        # and the old one doesn't, and it stays that way when the indexer is down over a new minute
        idx["mode"] = "ok"
        mgr.playlist(rule, token=tok)
        idx["secret"] = b"new-secret"
        new_tok = ticker.make_token(rule, b"new-secret")
        self.assertIn(".ts", mgr.playlist(rule, token=new_tok))
        with self.assertRaises(ticker.TickerForbidden):
            mgr.playlist(rule, token=tok)
        idx["mode"] = "down"
        for _ in range(2):
            idx["now"] += 60
            self.assertIn(".ts", mgr.playlist(rule, token=new_tok))
            with self.assertRaises(ticker.TickerError):
                mgr.playlist(rule, token=tok)
            self.assertIn(".ts", mgr.playlist(rule, token=new_tok))


class TestTickerHTTPRoutes(unittest.TestCase):
    """Integration tests for remux/server.py /ticker/... routes."""

    LINK_SECRET = b"indexer-link-secret-32-bytes!!!!"

    @classmethod
    def setUpClass(cls):
        # Fake local indexer serving /idx/ticker/data?rule=<id>
        link_secret = cls.LINK_SECRET

        class FakeIdx(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                from urllib.parse import parse_qs, urlsplit
                rule = (parse_qs(urlsplit(self.path).query).get("rule") or [""])[0]
                if rule == "r_missing":
                    self.send_response(404)
                    self.end_headers()
                    return
                payload = sample_payload("live")
                if rule != "r_notoken":
                    payload["token"] = ticker.make_token(rule, link_secret)
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        cls.idx_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeIdx)
        cls.idx_port = cls.idx_srv.server_address[1]
        threading.Thread(target=cls.idx_srv.serve_forever, daemon=True).start()

        cls.remux_srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.remux_port = cls.remux_srv.server_address[1]
        threading.Thread(target=cls.remux_srv.serve_forever, daemon=True).start()

        cls._orig_idx = server.INDEXER_URL
        cls._orig_key = server.ACCESS_KEY
        server.INDEXER_URL = f"http://127.0.0.1:{cls.idx_port}/idx"
        server.ACCESS_KEY = ""  # default compose value: APP_KEY unset

    @classmethod
    def tearDownClass(cls):
        server.INDEXER_URL = cls._orig_idx
        server.ACCESS_KEY = cls._orig_key
        cls.remux_srv.shutdown()
        cls.idx_srv.shutdown()

    def _get(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.remux_port, timeout=30)
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        hdrs = dict(resp.getheaders())
        conn.close()
        return resp.status, hdrs, body

    def test_hls_playlist_segment_cors_and_auth(self):
        import hashlib, hmac
        rule = "r_http0001"
        tok = ticker.make_token(rule, self.LINK_SECRET)

        # With APP_KEY / ACCESS_KEY unset (""), an empty-key HMAC must be rejected (403)
        empty_mac = hmac.new(b"", f"ticker:{rule}".encode(), hashlib.sha256).hexdigest()[:24]
        st, _, _ = self._get(f"/remux/ticker/{rule}/{empty_mac}/index.m3u8",
                             headers={"X-Slayarr-Gateway": "1"})
        self.assertEqual(st, 403)

        # Arbitrary bad token -> 403
        st, _, _ = self._get(f"/remux/ticker/{rule}/deadbeef/index.m3u8")
        self.assertEqual(st, 403)

        # Missing token in indexer payload -> fail closed (403)
        st, _, _ = self._get(f"/remux/ticker/r_notoken/{tok}/index.m3u8")
        self.assertEqual(st, 403)

        # Valid indexer-issued token, external (via gateway header), no login -> 200 + CORS *
        st, hdrs, body = self._get(f"/remux/ticker/{rule}/{tok}/index.m3u8",
                                   headers={"X-Slayarr-Gateway": "1"})
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("mpegurl", hdrs.get("Content-Type", ""))
        text = body.decode()
        segs = [ln.strip() for ln in text.splitlines() if ln.strip().endswith(".ts")]
        self.assertGreaterEqual(len(segs), 3)

        # Fetch last segment -> 200 + CORS * + MPEG-TS sync byte 0x47
        st, hdrs, seg_body = self._get(f"/remux/ticker/{rule}/{tok}/{segs[-1]}",
                                       headers={"X-Slayarr-Gateway": "1"})
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(hdrs.get("Content-Type"), "video/mp2t")
        self.assertTrue(seg_body.startswith(b"\x47"))

        # Missing rule on indexer -> 404
        tok_miss = ticker.make_token("r_missing", self.LINK_SECRET)
        st, _, _ = self._get(f"/remux/ticker/r_missing/{tok_miss}/index.m3u8")
        self.assertEqual(st, 404)

    def test_preview_png_local_vs_external(self):
        # Local caller -> 200 PNG
        st, hdrs, body = self._get("/remux/ticker/preview.png?rule=r_http0001")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        self.assertTrue(body.startswith(b"\x89PNG\r\n\x1a\n"))

        # External caller without key -> 403
        st, _, _ = self._get("/remux/ticker/preview.png?rule=r_http0001",
                             headers={"X-Slayarr-Gateway": "1"})
        self.assertEqual(st, 403)

        # Bad rule param -> 400
        st, _, _ = self._get("/remux/ticker/preview.png?rule=../bad")
        self.assertEqual(st, 400)


if __name__ == "__main__":
    unittest.main()
