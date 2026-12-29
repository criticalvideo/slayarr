"""Unit tests for the built-in MCP server (/mcp): protocol, auth, search, sports, links, and casting."""

import datetime as dt
import http.client
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.update({
    "DATA_DIR": tempfile.mkdtemp(),
    "XTREAM_URL": "http://provider.invalid",
    "XTREAM_USER": "u",
    "XTREAM_PASS": "pw",
    "AUTH": "key",
    "APP_KEY": "shared-key-for-tests",
    "ADMIN_KEY": "admin-key-for-tests",
    "FEATURE_KALSHI": "0",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import access  # noqa: E402
import mcp  # noqa: E402
import prefs  # noqa: E402
import server  # noqa: E402
import sports  # noqa: E402
import wantlist  # noqa: E402

ADMIN = "admin-key-for-tests"
APP = "shared-key-for-tests"


def team(abbr, location, name, short=None):
    return sports.ready({"abbr": abbr, "name": short or location, "names": [f"{location} {name}", short or location, location, name]})


class _FakeSock:
    """In-memory socket-like stream so server.Handler runs full HTTP/1.1 without TCP sockets."""

    def __init__(self, raw_req):
        self._r = io.BytesIO(raw_req)
        self._w = io.BytesIO()
        self.written = b""

    def makefile(self, mode, *_):
        if "r" in mode:
            return self._r
        buf, sock = self._w, self

        class _Writer(io.BufferedIOBase):
            def writable(self):
                return True

            def write(self, b):
                return buf.write(b)

            def flush(self):
                sock.written = buf.getvalue()

            def close(self):
                sock.written = buf.getvalue()
                super().close()

        return _Writer()

    def setsockopt(self, *a):
        pass

    def sendall(self, b):
        self._w.write(b)
        self.written = self._w.getvalue()

    def close(self):
        self.written = self._w.getvalue()


class _RespSock:
    def __init__(self, raw):
        self._buf = io.BytesIO(raw)

    def makefile(self, *_):
        return self._buf


class FakeCastState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.devices = [
            {"id": "tv_lr_ap", "name": "Living Room TV", "kind": "airplay", "model": "Vizio P65", "state": "idle", "title": ""},
            {"id": "tv_lr_cc", "name": "Living Room TV", "kind": "chromecast", "model": "Vizio P65", "state": "idle", "title": ""},
            {"id": "tv_br_rk", "name": "Bedroom TV", "kind": "roku", "model": "TCL Roku TV", "state": "playing", "title": "CNN"},
            {"id": "h1234567890", "name": "Dad's TV (Mom's)", "kind": "chromecast", "model": "Chromecast", "state": "idle", "title": ""},
        ]
        self.full = []
        self.room = {"full": False}
        self.plays = []
        self.controls = []
        self.headers_seen = []
        self.play_response = None
        self.control_response = None


FAKE_CAST = FakeCastState()
CAST_ORIGIN = "http://cast.local:9195"


def _cast_json(obj):
    return io.BytesIO(json.dumps(obj).encode())


def _cast_err(url, code, msg):
    return urllib.error.HTTPError(url, code, msg, {}, _cast_json({"error": msg}))


def fake_urlopen(req, timeout=15):
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    u = urllib.parse.urlsplit(url)
    if f"{u.scheme}://{u.netloc}" != CAST_ORIGIN:
        raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    FAKE_CAST.headers_seen.append({k.lower(): v for k, v in req.header_items()})
    q = urllib.parse.parse_qs(u.query)
    if req.get_method() == "GET":
        if u.path == "/devices":
            return _cast_json({"devices": list(FAKE_CAST.devices), "full": list(FAKE_CAST.full)})
        if u.path == "/room":
            return _cast_json(dict(FAKE_CAST.room))
        if u.path == "/control":
            tv = (q.get("device") or [""])[0]
            op = (q.get("op") or [""])[0]
            v = (q.get("v") or [None])[0]
            FAKE_CAST.controls.append({"device": tv, "op": op, "v": v})
            if FAKE_CAST.control_response is not None:
                return _cast_json(dict(FAKE_CAST.control_response))
            dev = next((d for d in FAKE_CAST.devices if d["id"] == tv), None)
            if not dev:
                raise _cast_err(url, 404, "no such TV (look again)")
            if op == "stop":
                dev["state"], dev["title"] = "idle", ""
                return _cast_json({"state": "idle"})
            if op == "pause":
                dev["state"] = "paused"
            elif op == "play":
                dev["state"] = "playing"
            return _cast_json({
                "state": dev["state"],
                "time": float(v) if op == "seek" and v is not None else 42.0,
                "duration": 3600.0,
                "title": dev["title"] or "Playing",
                "volume": float(v) if op == "volume" and v is not None else 0.7,
                "muted": (v == "1") if op == "mute" and v is not None else False,
            })
        raise _cast_err(url, 404, "not found")
    if req.get_method() == "POST" and u.path == "/play":
        tv = (q.get("device") or [""])[0]
        body = json.loads(req.data)
        FAKE_CAST.plays.append({"device": tv, "body": body})
        if FAKE_CAST.play_response is not None:
            return _cast_json(dict(FAKE_CAST.play_response))
        dev = next((d for d in FAKE_CAST.devices if d["id"] == tv), None)
        if not dev:
            raise _cast_err(url, 404, "no such TV")
        dev["state"] = "playing"
        dev["title"] = body["items"][0]["title"]
        return _cast_json({"state": "playing", "title": dev["title"], "time": body.get("t", 0.0)})
    raise _cast_err(url, 404, "not found")


class McpServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.saved = {
            "ACCESS": server.ACCESS,
            "LISTS": server.LISTS,
            "PREFS": server.PREFS,
            "CAST_URL": server.CAST_URL,
            "AUTH": server.AUTH,
            "APP_KEY": server.APP_KEY,
            "ADMIN_KEY": server.ADMIN_KEY,
            "ALLOWED_ORIGINS": set(server.ALLOWED_ORIGINS),
            "SPORTS_MARKET": server.SPORTS_MARKET,
            "rows": dict(server.STATE.rows),
            "variants": dict(server.STATE.variants),
            "guide": dict(server.STATE.guide),
            "user_aliases": dict(server.STATE.user_aliases),
            "search_index": dict(server.STATE.search_index),
            "game_streams": server.STATE.game_streams,
            "game_locals": dict(server.STATE.game_locals),
            "board_index": dict(server.BOARD.index),
            "board_by_league": dict(server.BOARD.by_league),
        }

    @classmethod
    def tearDownClass(cls):
        s = cls.saved
        server.ACCESS = s["ACCESS"]
        server.LISTS = s["LISTS"]
        server.PREFS = s["PREFS"]
        server.CAST_URL = s["CAST_URL"]
        server.AUTH = s["AUTH"]
        server.APP_KEY = s["APP_KEY"]
        server.ADMIN_KEY = s["ADMIN_KEY"]
        server.ALLOWED_ORIGINS = s["ALLOWED_ORIGINS"]
        server.SPORTS_MARKET = s["SPORTS_MARKET"]
        server.STATE.rows = s["rows"]
        server.STATE.variants = s["variants"]
        server.STATE.guide = s["guide"]
        server.STATE.user_aliases = s["user_aliases"]
        server.STATE.search_index = s["search_index"]
        server.STATE.game_streams = s["game_streams"]
        server.STATE.game_locals = s["game_locals"]
        server.BOARD.index = s["board_index"]
        server.BOARD.by_league = s["board_by_league"]

    def setUp(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        server.AUTH = "key"
        server.APP_KEY = APP
        server.ADMIN_KEY = ADMIN
        server.ACCESS = access.Access(d, admin_key=ADMIN, app_key=APP, environ={})
        server.LISTS = wantlist.Lists(os.path.join(d, "lists.json"))
        server.PREFS = prefs.Prefs(os.path.join(d, "prefs.json"))
        server.CAST_URL = CAST_ORIGIN
        server.ALLOWED_ORIGINS = {"app://local", "https://trusted.example"}
        server.SPORTS_MARKET = ""
        FAKE_CAST.reset()
        with mcp._EP_LOCK:
            mcp._EP_CACHE.clear()
        self._urlopen_patch = mock.patch.object(mcp.urllib.request, "urlopen", side_effect=fake_urlopen)
        self._urlopen_patch.start()
        self.addCleanup(self._urlopen_patch.stop)

        now = int(time.time())
        server.STATE.rows = {
            "live": [
                {"id": "ch_espn_pk", "t": "ESPN", "c": "Sports", "k": "sports", "q": 3, "l": "en", "x": False, "pk": 1, "epg": "espn.us", "ar": 3},
                {"id": "ch_espn_es", "t": "ESPN", "c": "Deportes", "k": "deportes", "q": 3, "l": "es", "x": True, "pk": 0, "epg": None, "ar": 0},
                {"id": "ch_espn2", "t": "ESPN 2", "c": "Sports", "k": "sports", "q": 2, "l": "en", "x": False, "epg": None, "ar": 0},
                {"id": "ch_sx", "t": "Supercross Live", "c": "Motorsports", "k": "motorsports", "q": 3, "l": "en", "x": False, "epg": None, "ar": 0},
                {"id": "ch_bad", "t": "Test\x00\x07Channel\nName", "c": "News\x1b", "k": "", "q": 1, "l": "en", "x": False, "epg": None, "ar": 0},
                {"id": "ch_utsa", "t": "UTSA at North Texas", "c": "NCAAF", "k": "ncaaf", "q": 3, "l": "en", "x": False, "ev": [now + 600, "ESPN+", 1], "ar": 2},
                {"id": "ch_epg", "t": "Local ABC", "c": "Locals", "k": "abc", "q": 3, "l": "en", "x": False, "epg": "abc.us", "ar": 1},
            ],
            "movie": [
                {"id": "m_jw1", "t": "John Wick", "y": 2014, "c": "Action", "k": "action", "q": 3, "l": "en", "x": False},
                {"id": "m_jw2", "t": "John Wick: Chapter 2", "y": 2017, "c": "Action", "k": "action", "q": 4, "l": "en", "x": False},
                {"id": "m_dep06", "t": "The Departed", "y": 2006, "c": "Crime", "k": "crime", "q": 3, "l": "en", "x": False},
                {"id": "m_dep70", "t": "The Departed", "y": 1970, "c": "Drama", "k": "drama", "q": 2, "l": "en", "x": False},
                {"id": "m_br", "t": "Blade Runner 2049", "y": 2017, "c": "Sci-Fi", "k": "scifi", "q": 4, "l": "en", "x": False},
                {"id": "m_br1", "t": "Blade Runner", "y": 1982, "c": "Sci-Fi", "k": "scifi", "q": 3, "l": "en", "x": False},
                {"id": "m_sm", "t": "Spider-Man", "y": 2002, "c": "Action", "k": "action", "q": 3, "l": "en", "x": False},
                {"id": "m_bs", "t": "Bloodsport", "y": 1988, "c": "Action", "k": "action", "q": 2, "l": "en", "x": False},
            ],
            "series": [
                {"id": "s_bb", "t": "Breaking Bad", "y": 2008, "c": "Drama", "k": "drama", "q": 3, "l": "en", "x": False},
            ],
        }
        server.STATE.variants = {
            "live": {
                "ch_espn_pk": [{"stream_id": 101, "quality": "FHD", "archive": 3}],
                "ch_espn2": [{"stream_id": 102, "quality": "HD"}],
                "ch_utsa": [{"stream_id": 103, "quality": "FHD", "archive": 2}],
                "ch_epg": [{"stream_id": 104, "quality": "FHD", "archive": 1}],
            },
            "movie": {
                "m_jw1": [{"stream_id": 201, "quality": "FHD", "ext": "mkv"}],
                "m_dep06": [{"stream_id": 202, "quality": "FHD", "ext": "mp4"}],
            },
            "series": {
                "s_bb": [{"series_id": 500, "quality": "FHD", "ext": "mkv"}],
            },
        }
        server.STATE.guide = {
            "espn.us": [(now - 1800, now + 1800, "SportsCenter", "Top Plays"), (now + 1800, now + 5400, "College GameDay", "")],
            "abc.us": [(now - 900, now + 2700, "NBA Countdown", "Celtics vs Lakers"), (now + 2700, now + 6300, "World News", "")],
        }
        server.STATE.user_aliases = {"smx": ["supercross"]}
        server.STATE.search_index = {}

        isu = team("ISU", "Iowa State", "Cyclones")
        ku = team("KU", "Kansas", "Jayhawks")
        bay = team("BAY", "Baylor", "Bears")
        iowa = team("IOWA", "Iowa", "Hawkeyes")
        server.BOARD.index = {
            "leagues": {
                "ncaab": {"label": "Men's College Basketball"},
                "ncaaw": {"label": "Women's College Basketball"},
                "ncaaf": {"label": "College Football"},
                "ufc": {"label": "UFC", "kind": "fight"},
                "f1": {"label": "Formula 1", "kind": "race"},
            }
        }
        server.BOARD.by_league = {
            "ncaab": [{
                "id": "ncaab:1", "lg": "ncaab", "t": now - 1800, "st": "in", "d": "2nd 11:20", "o": "ISU -2.5",
                "tv": "ESPN", "a": {**isu, "score": "54"}, "h": {**ku, "score": "51"},
            }],
            "ncaaw": [{
                "id": "ncaaw:2", "lg": "ncaaw", "t": now + 3600, "st": "pre", "o": "ISU -6.5",
                "tv": "ESPN 2", "a": dict(isu), "h": dict(bay),
            }],
            "ncaaf": [{
                "id": "ncaaf:3", "lg": "ncaaf", "t": now - 86400, "st": "post", "d": "Final",
                "tv": "ABC", "a": {**isu, "score": "27"}, "h": {**iowa, "score": "24"},
            }],
            "ufc": [{
                "id": "ufc:4", "lg": "ufc", "t": now + 7200, "st": "pre", "_k": "fight",
                "tv": "ESPN", "r": {"ev": "UFC 333: Volkanovski vs. Evloev", "ses": "Main Card"},
                "a": team("VOLK", "Alexander", "Volkanovski"), "h": team("EVLO", "Movsar", "Evloev"),
            }],
            "f1": [{
                "id": "f1:5", "lg": "f1", "t": now + 10800, "st": "pre",
                "tv": "ESPN", "r": {"ev": "Monaco Grand Prix", "ses": "Race", "at": "Monte Carlo"},
                "top": ["M. Verstappen", "L. Norris"],
            }],
        }
        server.STATE.game_streams = {
            "ncaab:1": ["ch_espn_pk"],
            "ncaaw:2": ["ch_espn2"],
            "ncaaf:3": ["ch_epg"],
            "ufc:4": ["ch_espn_pk"],
            "f1:5": ["ch_espn_pk"],
        }

    def raw_req(self, path="/mcp", method="POST", body=None, headers=None):
        data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
        hdrs = {"Host": "127.0.0.1:9193", "Connection": "close", **(headers or {})}
        if body is not None and "Content-Length" not in hdrs:
            hdrs["Content-Length"] = str(len(data))
        lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs.items()] + ["", ""]
        sock = _FakeSock("\r\n".join(lines).encode("latin-1") + data)
        server.Handler(sock, ("127.0.0.1", 54321), None)
        resp = http.client.HTTPResponse(_RespSock(sock.written), method=method)
        resp.begin()
        raw = resp.read()
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = raw.decode(errors="replace")
        return resp.status, resp.headers, parsed

    def rpc(self, method, params=None, key=ADMIN, path="/mcp", headers=None, req_id=1):
        h = {"Content-Type": "application/json", **(headers or {})}
        if key is not None:
            h["Authorization"] = f"Bearer {key}"
        payload = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            payload["id"] = req_id
        if params is not None:
            payload["params"] = params
        return self.raw_req(path=path, method="POST", body=payload, headers=h)

    def call_tool(self, name, arguments=None, key=ADMIN, headers=None):
        status, _, body = self.rpc("tools/call", {"name": name, "arguments": arguments or {}}, key=key, headers=headers)
        self.assertEqual(status, 200, body)
        res = body["result"]
        return res.get("isError", False), json.loads(res["content"][0]["text"])

    # ---- protocol, origin & auth

    def test_protocol_and_routes(self):
        for route in ("/mcp", "/idx/mcp"):
            st, _, body = self.rpc("initialize", {"protocolVersion": "2026-07-28"}, path=route)
            self.assertEqual(st, 200)
            self.assertEqual(body["result"]["protocolVersion"], "2026-07-28")
            self.assertEqual(body["result"]["serverInfo"]["name"], "slayarr")
            self.assertIn("airplay", body["result"]["instructions"].lower())

        st, _, body = self.rpc("notifications/initialized", req_id=None)
        self.assertEqual((st, body), (202, None))

        st, _, body = self.rpc("ping")
        self.assertEqual((st, body["result"]), (200, {}))

        st, _, body = self.rpc("nope/method")
        self.assertEqual((st, body["error"]["code"]), (400, -32601))

        st, _, body = self.raw_req("/mcp", "POST", b"{not json", {"Authorization": f"Bearer {ADMIN}", "Content-Type": "application/json"})
        self.assertEqual((st, body["error"]["code"]), (400, -32700))

        for m in ("GET", "DELETE"):
            st, hdrs, _ = self.raw_req("/mcp", method=m)
            self.assertEqual(st, 405)
            self.assertIn("POST", hdrs.get("Allow", ""))

    def test_origin_guard(self):
        st, _, _ = self.rpc("ping", headers={"Host": "tv.example.com", "Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _, _ = self.rpc("ping", headers={"Host": "tv.example.com", "Origin": "https://tv.example.com"})
        self.assertEqual(st, 200)
        st, _, _ = self.rpc("ping", headers={"Host": "tv.example.com", "Origin": "https://trusted.example"})
        self.assertEqual(st, 200)
        st, _, _ = self.raw_req("/mcp", method="GET", headers={"Host": "tv.example.com", "Origin": "https://evil.example"})
        self.assertEqual(st, 403)

    def test_auth_switches_and_guest_restrictions(self):
        st, hdrs, _ = self.rpc("ping", key=None)
        self.assertEqual(st, 401)
        self.assertIn("Bearer", hdrs.get("WWW-Authenticate", ""))

        st, _, _ = self.rpc("ping", key="wrong-key")
        self.assertEqual(st, 401)

        # Reject query-string keys even for admin.
        st, _, _ = self.rpc("ping", key=None, path=f"/mcp?key={ADMIN}")
        self.assertEqual(st, 400)

        # Default: mcp on, mcp_users off -> admin allowed, named user blocked (403).
        mom_key = server.ACCESS.add("mom")
        self.assertEqual(self.rpc("ping", key=ADMIN)[0], 200)
        self.assertEqual(self.rpc("ping", key=mom_key)[0], 403)

        # Enable mcp_users -> named user allowed; timed guest restricted to read-only + share_link + watchlist.
        server.ACCESS.set_flag("mcp_users", True)
        self.assertEqual(self.rpc("ping", key=mom_key)[0], 200)
        tools_list = self.rpc("tools/list", key=mom_key)[2]["result"]["tools"]
        names = [t["name"] for t in tools_list]
        self.assertEqual(names, ["search", "games", "episodes", "tvs", "play_on_tv", "tv_control", "share_link", "watchlist"])
        by_name = {t["name"]: t for t in tools_list}
        self.assertTrue(by_name["search"]["annotations"]["readOnlyHint"])
        self.assertFalse(by_name["play_on_tv"]["annotations"]["readOnlyHint"])

        _, guest_key = server.ACCESS.guest(3600)
        guest_names = [t["name"] for t in self.rpc("tools/list", key=guest_key)[2]["result"]["tools"]]
        self.assertEqual(guest_names, ["search", "games", "episodes", "share_link", "watchlist"])
        for tv_tool in ("tvs", "play_on_tv", "tv_control"):
            is_err, err = self.call_tool(tv_tool, {"tv": "tv_lr_ap", "kind": "movie", "id": "m_jw1", "op": "pause"}, key=guest_key)
            self.assertTrue(is_err)
            self.assertIn("guest", err["error"].lower())

        # Expired key -> 401.
        exp_key = server.ACCESS.add("expired_pal", ttl=60)
        server.ACCESS.users["expired_pal"]["expires"] = int(time.time()) - 1
        st, _, body = self.rpc("ping", key=exp_key)
        self.assertEqual((st, body.get("expired")), (401, True))

        # Feature mcp off -> everyone gets 403 including admin.
        server.ACCESS.set_flag("mcp", False)
        self.assertEqual(self.rpc("ping", key=ADMIN)[0], 403)

    # ---- search

    def test_search_ranking_aliases_year_squeezed_and_epg(self):
        err, res = self.call_tool("search", {"query": "john wick", "kind": "movie"})
        self.assertFalse(err)
        self.assertEqual([r["id"] for r in res["results"][:2]], ["m_jw1", "m_jw2"])

        # Year disambiguation vs year inside title.
        err, res = self.call_tool("search", {"query": "the departed 2006", "kind": "movie"})
        self.assertFalse(err)
        self.assertEqual(res["results"][0]["id"], "m_dep06")
        err, res = self.call_tool("search", {"query": "blade runner 2049", "kind": "movie"})
        self.assertFalse(err)
        self.assertEqual(res["results"][0]["id"], "m_br")

        # EPGenius pick and user's language before foreign-language exact match.
        err, res = self.call_tool("search", {"query": "espn", "kind": "live"})
        self.assertFalse(err)
        self.assertEqual(res["results"][0]["id"], "ch_espn_pk")
        self.assertTrue(res["results"][0]["pick"])
        self.assertEqual(res["results"][0]["now"], "SportsCenter: Top Plays")
        ids = [r["id"] for r in res["results"]]
        self.assertLess(ids.index("ch_espn2"), ids.index("ch_espn_es"))

        # Alias expansion ("smx" -> "supercross").
        err, res = self.call_tool("search", {"query": "smx"})
        self.assertFalse(err)
        self.assertEqual(res["results"][0]["id"], "ch_sx")

        # Squashed spacing & punctuation.
        self.assertEqual(self.call_tool("search", {"query": "breakingbad"})[1]["results"][0]["id"], "s_bb")
        self.assertEqual(self.call_tool("search", {"query": "spider man"})[1]["results"][0]["id"], "m_sm")

        # Live guide now/next matching.
        err, res = self.call_tool("search", {"query": "celtics", "kind": "live"})
        self.assertFalse(err)
        self.assertEqual(res["results"][0]["id"], "ch_epg")

        # Control character sanitization.
        err, res = self.call_tool("search", {"query": "test channel", "kind": "live"})
        self.assertFalse(err)
        self.assertEqual(res["results"][0]["title"], "Test Channel Name")
        self.assertEqual(res["results"][0]["category"], "News")

    # ---- games

    def test_games_across_leagues_channels_and_catchup(self):
        err, res = self.call_tool("games", {"query": "iowa state", "when": "all"})
        self.assertFalse(err)
        gs = res["games"]
        self.assertEqual(len(gs), 3)
        self.assertEqual([(g["league"], g["status"]) for g in gs], [("ncaab", "live"), ("ncaaw", "upcoming"), ("ncaaf", "final")])
        live_g = gs[0]
        self.assertEqual(live_g["score"], "ISU 54 - KU 51")
        self.assertEqual(live_g["odds"], "ISU -2.5")
        self.assertEqual(live_g["channels"][0], {
            "id": "ch_espn_pk", "title": "ESPN", "quality": "FHD", "pick": True,
            "now": "SportsCenter: Top Plays", "archive": True,
        })
        self.assertEqual(live_g["catchup_start"], live_g["start_epoch"])
        self.assertNotIn("catchup_start", gs[1])

        # Saved leagues rank ahead of other leagues when both upcoming.
        server.PREFS.set_leagues("admin", ["ncaaw"], ["ncaab", "ncaaw", "ncaaf", "ufc", "f1"])
        err, res = self.call_tool("games", {"when": "upcoming"})
        self.assertFalse(err)
        self.assertEqual(res["games"][0]["league"], "ncaaw")

        # Catch-up flag off omits catchup_start.
        server.ACCESS.set_flag("catchup", False)
        err, res = self.call_tool("games", {"query": "iowa state", "when": "live"})
        self.assertFalse(err)
        self.assertNotIn("catchup_start", res["games"][0])

        # Fight & race matching.
        self.assertEqual(self.call_tool("games", {"query": "ufc 333", "when": "all"})[1]["games"][0]["id"], "ufc:4")
        self.assertEqual(self.call_tool("games", {"query": "monaco", "when": "all"})[1]["games"][0]["id"], "f1:5")

        # Yesterday filter finds only yesterday's finished game, never live games that started before midnight.
        y = self.call_tool("games", {"query": "iowa state", "when": "yesterday"})[1]["games"]
        self.assertEqual([g["id"] for g in y], ["ncaaf:3"])

        # Midnight crossover: a live game starting 30m before midnight ET stays in today, not yesterday.
        mid_et = int(dt.datetime(2026, 12, 14, 0, 5, tzinfo=ZoneInfo("America/New_York")).timestamp())
        orig_t = server.BOARD.by_league["ncaab"][0]["t"]
        server.BOARD.by_league["ncaab"][0]["t"] = mid_et - 1800
        try:
            with mock.patch.object(mcp.time, "time", return_value=mid_et):
                y_cross = [g["id"] for g in self.call_tool("games", {"query": "iowa state", "when": "yesterday"})[1]["games"]]
                t_cross = [g["id"] for g in self.call_tool("games", {"query": "iowa state", "when": "today"})[1]["games"]]
        finally:
            server.BOARD.by_league["ncaab"][0]["t"] = orig_t
        self.assertNotIn("ncaab:1", y_cross)
        self.assertIn("ncaab:1", t_cross)

    # ---- episodes

    def test_episodes_and_cache(self):
        fake_info = {
            "seasons": [
                {"n": 1, "img": None, "eps": [
                    ["ep101", 1, "Breaking Bad - S01E01 - Pilot", "mkv", None, 58, "Walt starts cooking."],
                    ["ep102", 2, "Breaking Bad - S01E02 - Cat's in the Bag...", "mkv", None, 48, "Clean up."],
                ]},
                {"n": 2, "img": None, "eps": [
                    ["ep201", 1, "Seven Thirty-Seven", "mkv", None, 47, "Tuco returns."],
                ]},
            ]
        }
        with mock.patch.object(server.STATE, "series_info", return_value=fake_info):
            with mock.patch.object(server, "known_show", return_value=True):
                err, res = self.call_tool("episodes", {"id": "s_bb", "season": 1})
        self.assertFalse(err)
        self.assertEqual(len(res["seasons"]), 1)
        self.assertEqual(res["seasons"][0]["episodes"][0], {
            "id": "ep101", "number": 1, "title": "Pilot", "minutes": 58, "plot": "Walt starts cooking.",
        })
        self.assertEqual(mcp._ep_cached("ep102")["ext"], "mkv")

        err, _ = self.call_tool("episodes", {"id": "unknown_show"})
        self.assertTrue(err)

    # ---- share_link

    def test_share_link_formats_and_timed_passes(self):
        hdrs = {"Host": "tv.example.com", "X-Slayarr-Gateway": "1", "Cf-Visitor": '{"scheme":"https"}'}
        err, res = self.call_tool("share_link", {"kind": "live", "id": "ch_espn_pk", "for": "3h"}, headers=hdrs)
        self.assertFalse(err)
        self.assertTrue(res["url"].startswith("https://tv.example.com/tv/player/?"))
        self.assertNotIn(ADMIN, res["url"])
        self.assertNotIn("provider.invalid", res["url"])
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(res["url"]).query)
        self.assertEqual(q["mode"], ["remux"])
        self.assertEqual(q["art"], ["https://tv.example.com/idx/poster/live/ch_espn_pk"])
        play_u = urllib.parse.urlsplit(q["url"][0])
        self.assertEqual((play_u.scheme, play_u.netloc, play_u.path), ("https", "tv.example.com", "/idx/play/live/ch_espn_pk"))
        p = urllib.parse.parse_qs(play_u.query)["p"][0]
        self.assertEqual(server.ACCESS.pass_state(p, "live/ch_espn_pk"), ("admin", "ok"))
        self.assertEqual(server.ACCESS.pass_state(p, "movie/m_jw1"), (None, "bad"), "it plays that and nothing else")

        # Guest pass expiry caps share_link TTL.
        server.ACCESS.set_flag("mcp_users", True)
        _, gkey = server.ACCESS.guest(600)
        g_who = server.ACCESS.who(gkey)
        g_exp = server.ACCESS.expires_of(g_who)
        err, res = self.call_tool("share_link", {"kind": "movie", "id": "m_jw1", "for": "1w"}, key=gkey, headers=hdrs)
        self.assertFalse(err)
        self.assertLessEqual(res["expires"], g_exp)

        # Direct episode share preserves ext=mkv & show=s_bb when series_id is cached from episodes().
        fake_info = {"seasons": [{"n": 1, "img": None, "eps": [["ep101", 1, "Pilot", "mkv", None, 58, None]]}]}
        with mock.patch.object(server.STATE, "series_info", return_value=fake_info):
            with mock.patch.object(server, "known_show", return_value=True):
                self.call_tool("episodes", {"id": "s_bb"})
                err, res = self.call_tool("share_link", {"kind": "episode", "id": "ep101"}, headers=hdrs)
        self.assertFalse(err)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(res["url"]).query)
        self.assertEqual(q["show"], ["s_bb"])
        self.assertIn("ext=mkv", q["url"][0])

        # Catch-up share link.
        start_ts = int(time.time()) - 3600
        err, res = self.call_tool("share_link", {"kind": "catchup", "id": "ch_espn_pk", "start_epoch": start_ts}, headers=hdrs)
        self.assertFalse(err)
        self.assertIn("/idx/play/catchup/ch_espn_pk", urllib.parse.parse_qs(urllib.parse.urlsplit(res["url"]).query)["url"][0])

    # ---- watchlist

    def test_watchlist(self):
        err, res = self.call_tool("watchlist", {"op": "add", "text": "Bloodsport"})
        self.assertFalse(err)
        self.assertEqual(res["item"]["pick"]["id"], "m_bs")
        self.assertIn("movies", res["say"])
        wid = res["item"]["id"]

        err, res = self.call_tool("watchlist", {"op": "list"})
        self.assertEqual(len(res["items"]), 1)

        err, res = self.call_tool("watchlist", {"op": "done", "item_id": wid})
        self.assertFalse(err)
        self.assertTrue(res["item"].get("done"))

        err, res = self.call_tool("watchlist", {"op": "remove", "item_id": wid})
        self.assertFalse(err)
        self.assertEqual(res["items"], [])

        server.ACCESS.set_flag("list", False)
        self.assertNotIn("watchlist", [t["name"] for t in self.rpc("tools/list")[2]["result"]["tools"]])
        err, _ = self.call_tool("watchlist", {"op": "list"})
        self.assertTrue(err)

    # ---- tvs, play_on_tv, tv_control

    def test_tvs_lists_every_cast_method_separately(self):
        err, res = self.call_tool("tvs")
        self.assertFalse(err)
        lr = [t for t in res["tvs"] if t["name"] == "Living Room TV"]
        self.assertEqual({t["kind"] for t in lr}, {"airplay", "chromecast"})
        self.assertTrue(all("remote" not in t and "house" not in t for t in lr))
        remote = next(t for t in res["tvs"] if t["id"].startswith("h"))
        self.assertTrue(remote["remote"])
        self.assertEqual(remote["house"], "Mom's")

        # Unreachable cast server returns clear message without crashing.
        was = server.CAST_URL
        server.CAST_URL = "http://127.0.0.1:1"
        try:
            err, msg = self.call_tool("tvs")
            self.assertTrue(err)
            self.assertIn("isn't enabled", msg["error"].lower())
        finally:
            server.CAST_URL = was

    def test_play_on_tv_origin_confirmations_room_and_series_queue(self):
        hdrs = {"Host": "tv.example.com", "X-Slayarr-Gateway": "1"}
        err, res = self.call_tool("play_on_tv", {"tv": "tv_lr_ap", "kind": "live", "id": "ch_espn_pk"}, headers=hdrs)
        self.assertFalse(err)
        self.assertTrue(res["ok"])
        sent = FAKE_CAST.plays[-1]["body"]
        src = sent["items"][0]["src"]
        self.assertTrue(src.startswith("https://tv.example.com/idx/play/live/ch_espn_pk?p="))
        self.assertNotIn("127.0.0.1", src)
        self.assertEqual(FAKE_CAST.headers_seen[-1].get("x-key"), ADMIN)

        # Busy TV requires confirmation unless replace=true.
        err, res = self.call_tool("play_on_tv", {"tv": "tv_br_rk", "kind": "movie", "id": "m_jw1"}, headers=hdrs)
        self.assertFalse(err)
        self.assertFalse(res["ok"])
        self.assertTrue(res["needs_confirmation"])
        self.assertEqual(res["playing"], "CNN")

        err, res = self.call_tool("play_on_tv", {"tv": "tv_br_rk", "kind": "movie", "id": "m_jw1", "replace": True, "from_sec": 120}, headers=hdrs)
        self.assertFalse(err)
        self.assertTrue(res["ok"])
        self.assertEqual(FAKE_CAST.plays[-1]["body"]["t"], 120.0)

        # Connections full warning unless force=true or same TV is replacing itself.
        FAKE_CAST.room = {"full": True, "s": 0, "max": 1, "tvs": [{"id": "tv_br_rk", "name": "Bedroom TV", "title": "John Wick"}]}
        err, res = self.call_tool("play_on_tv", {"tv": "tv_lr_cc", "kind": "live", "id": "ch_espn_pk"}, headers=hdrs)
        self.assertFalse(err)
        self.assertFalse(res["ok"])
        self.assertTrue(res["connections_full"])

        # Same TV replacing itself succeeds without force=true.
        err, res = self.call_tool("play_on_tv", {"tv": "tv_br_rk", "kind": "live", "id": "ch_espn2", "replace": True}, headers=hdrs)
        self.assertFalse(err)
        self.assertTrue(res["ok"])

        # force=true overrides connection limit on another TV.
        err, res = self.call_tool("play_on_tv", {"tv": "tv_lr_cc", "kind": "live", "id": "ch_espn_pk", "force": True}, headers=hdrs)
        self.assertFalse(err)
        self.assertTrue(res["ok"])

        # Series playback queues remaining episodes with skips & ext=mkv.
        FAKE_CAST.room = {"full": False}
        fake_info = {
            "seasons": [
                {"n": 1, "img": None, "eps": [
                    ["ep1", 1, "Pilot", "mkv", None, 58, None],
                    ["ep2", 2, "Breaking Bad - S01E02 - Cat's in the Bag", "mkv", None, 48, None],
                    ["ep3", 3, "And the Bag's in the River", "mkv", None, 48, None],
                ]},
                {"n": 2, "img": None, "eps": [
                    ["ep4", 1, "Seven Thirty-Seven", "mkv", None, 47, None],
                ]},
            ]
        }
        with mock.patch.object(server.STATE, "series_info", return_value=fake_info):
            with mock.patch.object(server, "known_show", return_value=True):
                err, res = self.call_tool("play_on_tv", {"tv": "h1234567890", "kind": "series", "id": "s_bb", "season": 1, "episode": 2}, headers=hdrs)
                self.assertFalse(err)
                self.assertEqual(res["queued_after"], 2)
                items = FAKE_CAST.plays[-1]["body"]["items"]
                self.assertEqual([it["skips"] for it in items], ["s_bb/ep2", "s_bb/ep3", "s_bb/ep4"])
                self.assertIn("ext=mkv", items[0]["src"])
                self.assertEqual(items[0]["title"], "Breaking Bad S1E2 · Cat's in the Bag")

                # Direct kind="episode" after episodes() preserves ext=mkv, skips, and queues remaining episodes.
                self.call_tool("episodes", {"id": "s_bb"})
                err, res = self.call_tool("play_on_tv", {"tv": "tv_lr_ap", "kind": "episode", "id": "ep2", "replace": True}, headers=hdrs)
                self.assertFalse(err)
                self.assertEqual(res["queued_after"], 2)
                items = FAKE_CAST.plays[-1]["body"]["items"]
                self.assertEqual([it["skips"] for it in items], ["s_bb/ep2", "s_bb/ep3", "s_bb/ep4"])
                self.assertIn("ext=mkv", items[0]["src"])

                # Disabling skips omits "skips" from play_on_tv items.
                server.ACCESS.set_flag("skips", False)
                err, res = self.call_tool("play_on_tv", {"tv": "tv_lr_ap", "kind": "series", "id": "s_bb", "season": 1, "episode": 2, "replace": True}, headers=hdrs)
                self.assertFalse(err)
                items = FAKE_CAST.plays[-1]["body"]["items"]
                self.assertTrue(all("skips" not in it for it in items))

        # Catch-up playback sends live=False and start=.
        start_ts = int(time.time()) - 1800
        err, res = self.call_tool("play_on_tv", {"tv": "tv_lr_ap", "kind": "catchup", "id": "ch_espn_pk", "start_epoch": start_ts, "replace": True}, headers=hdrs)
        self.assertFalse(err)
        self.assertFalse(FAKE_CAST.plays[-1]["body"]["items"][0]["live"])
        self.assertIn(f"start={start_ts}", FAKE_CAST.plays[-1]["body"]["items"][0]["src"])

    def test_tv_control(self):
        err, res = self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "pause"})
        self.assertFalse(err)
        self.assertEqual(res["state"], "paused")

        err, res = self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "seek", "value": 95})
        self.assertFalse(err)
        self.assertEqual(res["time"], 95.0)

        err, res = self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "volume", "value": 0.4})
        self.assertFalse(err)
        self.assertEqual(res["volume"], 0.4)

        err, res = self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "mute", "value": True})
        self.assertFalse(err)
        self.assertTrue(res["muted"])

        err, res = self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "mute", "value": 0})
        self.assertFalse(err)
        self.assertFalse(res["muted"])

        err, res = self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "stop"})
        self.assertFalse(err)
        self.assertEqual(res["state"], "idle")

        self.assertTrue(self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "volume", "value": 1.5})[0])
        self.assertTrue(self.call_tool("tv_control", {"tv": "tv_br_rk", "op": "nope"})[0])


if __name__ == "__main__":
    unittest.main()
