"""The indexer's HTTP gate: roles, /config, admin endpoints, and who may resolve play links."""

import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

APP, ADMIN = "shared-key-for-tests", "admin-key-for-tests"


class Gate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"
        server.STATE.variants["live"] = {"abc": [{"stream_id": 7, "quality": 3}]}
        server.BOARD.index = {"leagues": {"nfl": {"label": "NFL"}, "nba": {"label": "NBA"}}}

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def get(self, path, headers=None, post=None):
        req = urllib.request.Request(self.base + path, headers=headers or {}, data=None if post is None else json.dumps(post).encode())

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            with urllib.request.build_opener(NoRedirect).open(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                return e.code, json.loads(body or b"null")
            except ValueError:
                return e.code, body

    def test_whose_guess_it_is(self):
        h = server.Handler.__new__(server.Handler)

        def caller(peer="127.0.0.1", **headers):
            h.client_address, h.headers = (peer, 1), {k.replace("_", "-"): v for k, v in headers.items()}
            return h.caller()
        gate = {"X_Slayarr_Gateway": "1"}
        self.assertEqual(caller(**gate, X_Forwarded_For="203.0.113.9"), "203.0.113.9")
        # Straight to an open port: what they wrote themselves isn't believed.
        self.assertEqual(caller(**gate, X_Forwarded_For="203.0.113.9", X_Slayarr_Forwarded="1.2.3.4", X_Slayarr_For="5.6.7.8",
                                Cf_Connecting_Ip="9.9.9.9"), "203.0.113.9")
        # Through a tunnel or proxy at home: who that saw, its last word.
        self.assertEqual(caller(**gate, X_Forwarded_For="127.0.0.1", X_Slayarr_Forwarded="1.2.3.4, 203.0.113.9"), "203.0.113.9")
        self.assertEqual(caller(**gate, X_Forwarded_For="192.168.1.7"), "192.168.1.7")
        self.assertEqual(caller(**gate, X_Forwarded_For="2001:db8:1:2:3::4"), "2001:db8:1:2::/64")  # one house has them all
        # The sidecar and the cast server say who asked them.
        self.assertEqual(caller(X_Slayarr_For="1.2.3.4, 203.0.113.9, 127.0.0.1"), "203.0.113.9")
        self.assertEqual(caller(), "127.0.0.1")

    def test_a_request_hidden_in_anothers_body_is_never_read(self):
        import socket
        inner = b'POST /idx/owner HTTP/1.1\r\nHost: x\r\nContent-Length: 23\r\n\r\n{"key":"attackerkey99"}'
        outer = f"HTTP/1.1\r\nHost: x\r\nX-Slayarr-Gateway: 1\r\nContent-Length: {len(inner)}\r\n\r\n".encode()
        chunked = b"HTTP/1.1\r\nHost: x\r\nX-Slayarr-Gateway: 1\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n" % len(inner)
        with mock.patch.object(server.ACCESS, "set_owner_key", side_effect=AssertionError("taken over")) as took:
            for line in (b"POST /idx/x ", b"GET /idx/x ", b"GET /idx/config ", b"OPTIONS /idx/x ", b"POST /idx/mcp "):
                for head in (outer, chunked):
                    with socket.create_connection(self.httpd.server_address, timeout=5) as s:
                        s.sendall(line + head + inner)
                        got = b""
                        try:
                            while more := s.recv(65536):
                                got += more
                        except ConnectionResetError:
                            pass
                    self.assertLessEqual(got.count(b"HTTP/1.1 "), 1, line)
            took.assert_not_called()

    def test_a_pass_is_checked_on_its_own(self):
        p = self.get(f"/config?key={APP}")[1]["pass"]
        self.assertEqual(self.get(f"/play/ok?p={p}")[0], 200)
        self.assertEqual(self.get("/play/ok?p=u1.bad")[0], 403)
        self.assertEqual(self.get("/play/ok")[0], 403)

    def test_a_friend_cant_look_around_the_house(self):
        png = (b"1", "image/svg+xml")  # not really: get() reads JSON
        real, names = server.socket.getaddrinfo, {"tv.lan": "192.168.1.9", "cam.lan": "192.168.1.8", "pics.example": "93.184.216.34"}

        def where(host, port, *a, **k):  # with a port it's this test connecting
            return real(host, port, *a, **k) if port else [(0, 0, 0, "", (names.get(host, host), 0))]
        with mock.patch.object(server, "picture", return_value=png), mock.patch.object(server.socket, "getaddrinfo", where), \
             mock.patch.dict(server.STATE.rows, {"live": [{"id": "abc", "img": "http://tv.lan/1.png"}]}), \
             mock.patch.dict(server._ours, {"at": 0.0, "hosts": set()}):
            see = lambda u, key=APP: self.get(f"/img?u={u}&key={key}")[0]  # noqa: E731
            self.assertEqual(see("http://pics.example/a.png"), 200)
            self.assertEqual(see("http://tv.lan/2.png"), 200)  # where the playlist's own pictures are
            for u in ("http://cam.lan/", "http://127.0.0.1:9192/sessions", "http://[::1]/", "http://[::ffff:192.168.1.1]/", "http://169.254.169.254/"):
                self.assertEqual(see(u), 403, u)
            self.assertEqual(see("http://cam.lan/", ADMIN), 200)
            with urllib.request.urlopen(f"{self.base}/img?u=http://pics.example/a.svg&key={APP}") as r:
                self.assertIn("sandbox", r.headers["Content-Security-Policy"])

    def test_a_big_body_isnt_read_before_the_key(self):
        import socket
        for path in ("/idx/admin/debug", "/idx/admin/sources"):
            with socket.create_connection(self.httpd.server_address, timeout=3) as s:
                s.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nX-Slayarr-Gateway: 1\r\nContent-Length: 16000000\r\n\r\n".encode())
                self.assertIn(b" 403 ", s.recv(200), path)  # answered with nothing sent

    def test_config_roles(self):
        status, c = self.get("/config")
        self.assertEqual((status, c["role"]), (200, "guest"))
        self.assertNotIn("pass", c)
        self.assertEqual(self.get(f"/config?key={APP}")[1]["role"], "user")
        self.assertIn("pass", self.get(f"/config?key={APP}")[1])
        c = self.get("/config", {"X-Key": ADMIN})[1]
        self.assertEqual(c["role"], "admin")
        self.assertFalse(c["flags"]["kalshi"])
        self.assertIn("admin", c)
        self.assertEqual(self.get("/config?key=wrong")[1]["role"], "guest")

    def test_another_sites_page_cant_claim_it(self):
        with mock.patch.object(server.ACCESS, "claim", side_effect=AssertionError("claimed")):
            self.assertEqual(self.get("/claim", {"Origin": "https://evil.example", "Host": "192.168.1.20:8080"}, post={"key": "theirs now"})[0], 403)
            self.assertEqual(self.get("/claim", {"Origin": "null"}, post={"key": "theirs now"})[0], 403)
        with mock.patch.object(server.ACCESS, "claim", return_value="k"):
            self.assertEqual(self.get("/claim", {"Origin": "http://192.168.1.20:8080", "Host": "192.168.1.20:8080"}, post={"key": "mine now"})[0], 200)

    def test_a_new_server_is_claimed_once_from_home(self):
        """Nobody's until its first visitor at home; anyone coming in from outside needs the code."""
        was, server.ACCESS = server.ACCESS, server.access.Access(tempfile.mkdtemp(), environ={})
        gate = {"X-Slayarr-Gateway": "1"}
        try:
            self.assertEqual(self.get("/config")[1]["claim"], "home")
            self.assertEqual(self.get("/config", {**gate, "X-Forwarded-For": "192.168.1.7", "Host": "192.168.1.20:8080"})[1]["claim"], "home")
            self.assertEqual(self.get("/config", {**gate, "X-Forwarded-For": "192.168.1.7", "Host": "nas:8080"})[1]["claim"], "home")
            for outside in ({"Cf-Connecting-Ip": "8.8.4.4"},                                      # a tunnel
                            {**gate, "X-Forwarded-For": "8.8.4.4", "Host": "192.168.1.20:8080"},   # a forwarded port
                            {**gate, "X-Forwarded-For": "192.168.1.7", "Host": "tv.example.com"},      # a public name
                            {**gate, "X-Forwarded-For": "192.168.1.2", "X-Slayarr-Forwarded": "8.8.4.4"},  # another proxy in front
                            {**gate, "X-Forwarded-For": "100.101.102.103", "Host": "192.168.1.20:8080"},       # a VPN's addresses
                            {**gate, "X-Forwarded-For": "192.168.65.1", "Host": "192.168.1.20:8080"}):         # Docker Desktop: everyone
                self.assertEqual(self.get("/config", outside)[1]["claim"], "code", outside)
            with mock.patch.object(server, "GATEWAY", "172.17.0.1"):  # Docker's own network on Linux: its end of it
                self.assertEqual(self.get("/config", {**gate, "X-Forwarded-For": "172.17.0.1", "Host": "localhost:8080"})[1]["claim"], "code")
                self.assertEqual(self.get("/config", {**gate, "X-Forwarded-For": "192.168.1.7", "Host": "192.168.1.20:8080"})[1]["claim"], "home")
            self.assertEqual(self.get("/claim", post={"key": "short"})[0], 400)  # a chosen key has to be worth having
            status, r = self.get("/claim", {"Cf-Connecting-Ip": "8.8.4.4"}, post={})
            self.assertEqual((status, r.get("code")), (403, True))
            self.assertEqual(self.get("/claim", {"Cf-Connecting-Ip": "8.8.4.4"}, post={"code": "0000-0000"})[0], 403)
            status, r = self.get("/claim", post={"key": "the cat sat"})
            self.assertEqual((status, r["key"]), (200, "the cat sat"))
            c = self.get("/config", {"X-Key": r["key"]})[1]
            self.assertEqual(c["role"], "admin")
            self.assertNotIn("claim", c)
            self.assertIn("area", c)
            self.assertEqual(self.get("/claim", post={})[0], 409)
            self.assertNotIn("claim", self.get("/config")[1])
            # Another key: from the owner, or from the machine itself (the owner-key command), nobody else.
            self.assertEqual(self.get("/owner", gate, post={"key": "someone else's"})[0], 403)
            self.assertEqual(self.get("/owner", {**gate, "X-Key": "the cat sat"}, post={"key": "a second one"})[0], 200)
            self.assertEqual(self.get("/owner", post={"key": "a third one"})[0], 200)
            self.assertEqual(self.get("/config", {"X-Key": "a third one"})[1]["role"], "admin")
            self.assertEqual(self.get("/config", {"X-Key": "the cat sat"})[1]["role"], "guest")
        finally:
            server.ACCESS = was

    def test_the_code_claims_from_outside(self):
        was, server.ACCESS = server.ACCESS, server.access.Access(tempfile.mkdtemp(), environ={})
        try:
            status, r = self.get("/claim", {"Cf-Connecting-Ip": "8.8.4.4"}, post={"code": server.ACCESS.setup_code.lower()})
            self.assertEqual(status, 200)
            self.assertEqual(self.get("/config", {"X-Key": r["key"]})[1]["role"], "admin")
        finally:
            server.ACCESS = was

    def test_a_server_with_keys_cant_be_claimed(self):
        self.assertNotIn("claim", self.get("/config")[1])
        self.assertEqual(self.get("/claim", post={})[0], 409)

    def test_area(self):
        was = (server.LANGS, server.SPORTS_MARKET, dict(server.ACCESS.area))
        try:
            self.assertEqual(self.get(f"/admin/area?key={APP}&market=Austin")[0], 403)
            status, a = self.get("/admin/area?market=TX,%20San%20Antonio&adult=1&langs=en,es,nonsense1", {"X-Key": ADMIN})
            self.assertEqual((status, a), (200, {"langs": ["en", "es"], "market": "TX, San Antonio"}))
            self.assertEqual(self.get("/config", {"X-Key": ADMIN})[1]["area"], a)
            self.assertEqual(self.get("/admin/area?market=", {"X-Key": ADMIN})[1]["market"], "")
        finally:
            server.LANGS, server.SPORTS_MARKET = was[:2]
            server.ACCESS.area = was[2]

    def test_admin_only(self):
        self.assertEqual(self.get(f"/admin/users?key={APP}")[0], 403)
        self.assertEqual(self.get("/admin/users")[0], 401)
        status, j = self.get(f"/admin/users?key={ADMIN}&add=mom")
        self.assertEqual(status, 200)
        mom = j["key"]
        self.assertNotEqual(self.get(f"/now?key={mom}")[0], 401)
        listing = self.get(f"/admin/users?key={ADMIN}")[1]
        self.assertEqual([u["name"] for u in listing["users"]], ["mom"])
        self.assertNotIn(mom, json.dumps(listing))
        self.get(f"/admin/users?key={ADMIN}&revoke=mom")
        self.assertEqual(self.get(f"/now?key={mom}")[0], 401)
        self.assertEqual(self.get(f"/admin/flags?key={ADMIN}&set=kalshi&on=1")[0], 409, "locked off in .env")
        self.assertEqual(self.get(f"/admin/flags?key={ADMIN}&set=catchup&on=0")[1]["catchup"]["on"], False)
        self.assertEqual(self.get(f"/admin/flags?key={ADMIN}&set=catchup&on=1")[1]["catchup"]["on"], True)
        self.assertEqual(self.get(f"/aliases?key={APP}&add=x&to=y")[0], 403, "aliases are the admin's")

    def test_list(self):
        server.STATE.rows["movie"] = [{"id": "m1", "t": "Bloodsport", "y": 1988}]
        self.assertEqual(self.get("/list?add=x")[0], 401)
        status, j = self.get("/list?add=add%20bloodsport%20to%20slayarr", {"X-Key": APP})
        self.assertEqual((status, j["item"]["pick"]["id"], j["say"]), (200, "m1", "Added Bloodsport (1988). It's in your movies."))
        req = urllib.request.Request(self.base + "/list?add=Shrek&fmt=text", headers={"X-Key": APP})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertTrue(r.read().decode().startswith("Added Shrek."))
        items = self.get("/list", {"X-Key": APP})[1]["items"]
        self.assertEqual([i["text"] for i in items], ["Shrek", "add bloodsport to slayarr"])
        self.assertEqual(self.get("/list", {"X-Key": ADMIN})[1]["items"], [], "the admin has their own list")
        self.assertEqual(self.get(f"/list?pick={items[0]['id']}&k=movie&id=nope", {"X-Key": APP})[0], 404)
        j = self.get(f"/list?pick={items[0]['id']}&k=movie&id=m1", {"X-Key": APP})[1]
        self.assertEqual(j["items"][0]["pick"]["t"], "Bloodsport (1988)")
        j = self.get(f"/list?done={items[0]['id']}&on=1", {"X-Key": APP})[1]
        self.assertIn("done", j["items"][0])
        self.assertEqual(len(self.get(f"/list?remove={items[0]['id']}", {"X-Key": APP})[1]["items"]), 1)
        self.assertEqual(self.get(f"/list?remove={items[0]['id']}", {"X-Key": APP})[0], 404)

    def test_play_gate(self):
        p = self.get(f"/config?key={APP}")[1]["pass"]
        self.assertEqual(self.get("/play/live/abc")[0], 403, "no pass")
        self.assertEqual(self.get("/play/live/abc?p=app.forged")[0], 403)
        self.assertEqual(self.get(f"/play/live/abc?key={APP}")[0], 403, "the shared key alone doesn't hand out the provider URL")
        for h in ("X-Forwarded-For", "Cf-Connecting-Ip", "X-Slayarr-Gateway"):
            self.assertEqual(self.get(f"/play/live/abc?p={p}", {h: "1.2.3.4"})[0], 403, f"forwarded ({h}) isn't the sidecar")
        self.assertEqual(self.get(f"/play/live/abc?p={p}")[0], 302, "the sidecar with a valid pass")
        self.assertEqual(self.get(f"/play/live/nope?p={p}")[0], 404)
        self.assertEqual(self.get(f"/play/live/abc?key={ADMIN}", {"X-Forwarded-For": "1.2.3.4"})[0], 302, "the admin key works anywhere")
        k = self.get(f"/admin/users?key={ADMIN}&add=dad")[1]["key"]
        dad = self.get(f"/config?key={k}")[1]["pass"]
        self.assertEqual(self.get(f"/play/live/abc?p={dad}")[0], 302)
        self.get(f"/admin/users?key={ADMIN}&revoke=dad")
        self.assertEqual(self.get(f"/play/live/abc?p={dad}")[0], 403, "revoking a key ends its links")

    def test_where_a_link_plays_from(self):
        """A shared link's player asks with its pass (no key); a stranger can't ask."""
        p = self.get(f"/config?key={APP}")[1]["pass"]
        self.assertEqual(self.get("/from/live/abc?p=app.forged")[0], 403)
        status, j = self.get(f"/from/live/abc?p={p}", {"X-Forwarded-For": "1.2.3.4"})
        self.assertEqual((status, set(j)), (200, {"from"}), "anyone with the link, not only the sidecar")
        self.assertEqual(self.get(f"/from/live/abc?key={APP}")[0], 200)
        self.assertIsNone(self.get(f"/from/live/nope?p={p}")[1]["from"])

    def test_spare_is_local_only(self):
        status, j = self.get("/spare")
        self.assertEqual(status, 200)
        self.assertIs(j["spare"], False, "the provider can't be asked here: no spare")
        for h in ("X-Forwarded-For", "Cf-Connecting-Ip", "X-Slayarr-Gateway"):
            self.assertEqual(self.get("/spare", {h: "1.2.3.4"})[0], 403, h)

    def test_lease_drop_is_local_only(self):
        server._leases.clear()
        server._leases[(0, "feed-1")] = {"idx": 0, "at": server.time.time()}
        server._leases[(0, "feed-2")] = {"idx": 1, "at": server.time.time()}
        for h in ("X-Forwarded-For", "Cf-Connecting-Ip", "X-Slayarr-Gateway"):
            self.assertEqual(self.get("/lease?drop=feed-1", {h: "1.2.3.4"})[0], 403, h)
            self.assertEqual(self.get("/lease?drop=feed-1", {h: "1.2.3.4"}, post={})[0], 403, h)
        self.assertIn((0, "feed-1"), server._leases)
        self.assertEqual(self.get("/lease?drop=feed-1"), (200, {"ok": True}))
        self.assertNotIn((0, "feed-1"), server._leases)
        self.assertEqual(self.get("/lease?drop=feed-2", post={}), (200, {"ok": True}))
        self.assertNotIn((0, "feed-2"), server._leases)

    def test_play_passes_lease_to_pool(self):
        p = self.get(f"/config?key={APP}")[1]["pass"]
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2"},
        ])
        server._conns.clear()
        server._leases.clear()
        with mock.patch.object(server, "SOURCES", [src]), mock.patch.object(server, "_refresh_conns_later"):
            self.assertEqual(self.get(f"/play/live/abc?p={p}&lease=L1")[0], 302)
            self.assertEqual(self.get(f"/play/live/abc?p={p}&lease=L2")[0], 302)
            self.assertEqual(server._leases[(0, "L1")]["idx"], 0)
            self.assertEqual(server._leases[(0, "L2")]["idx"], 1)
        server._leases.clear()

    def test_play_keeps_same_lease_on_iptv_over_plex(self):
        p = self.get(f"/config?key={APP}")[1]["pass"]
        src = server.Source(0, "Main", "http://iptv.invalid", "u1", "p1")
        movie = [{"stream_id": 42, "ext": "mp4"}, {"plex": "/library/parts/1/file.mkv", "px": "px0a1b2c3d_9"}]
        server._conns.clear()
        server._leases.clear()
        server._conns[(0, 0)] = {"at": server.time.time(), "v": {"active": 0, "max": 1}}

        def loc(path):
            req = urllib.request.Request(self.base + path)

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            try:
                urllib.request.build_opener(NoRedirect).open(req, timeout=5)
                return None
            except urllib.error.HTTPError as e:
                return e.code, e.headers.get("Location")

        with mock.patch.object(server, "SOURCES", [src]), \
                mock.patch.dict(server.STATE.variants, {"movie": {"m1": movie}}), \
                mock.patch.dict(server.PLEX, {"0a1b2c3d": {"uri": "http://plex.invalid", "token": "t", "name": "Plex", "owned": True}}):
            c1, u1 = loc(f"/play/movie/m1?p={p}&lease=sid1")
            c2, u2 = loc(f"/play/movie/m1?p={p}&lease=sid1")
            c3, u3 = loc(f"/play/movie/m1?p={p}&lease=sid2")
        self.assertEqual((c1, c2, c3), (302, 302, 302))
        self.assertIn("iptv.invalid", u1)
        self.assertIn("iptv.invalid", u2)
        self.assertIn("plex.invalid", u3)
        server._conns.clear()
        server._leases.clear()

    def test_prefs(self):
        self.assertEqual(self.get("/prefs?leagues=nfl")[0], 401)
        self.assertEqual(self.get(f"/config?key={APP}")[1]["prefs"], {})
        k = self.get(f"/admin/users?key={ADMIN}&add=fan")[1]["key"]
        self.assertEqual(self.get(f"/prefs?key={k}&leagues=nba,bogus,nfl")[1], {"leagues": ["nfl", "nba"]}, "known ones, in order")
        self.assertEqual(self.get(f"/config?key={k}")[1]["prefs"]["leagues"], ["nfl", "nba"], "follows the key")
        self.assertEqual(self.get(f"/prefs?key={APP}")[1], {}, "each key has its own")
        self.assertEqual(self.get(f"/prefs?key={k}&leagues=")[1], {"leagues": []}, "none is a choice")
        self.get(f"/admin/users?key={ADMIN}&revoke=fan")

    def test_a_share_link_plays_its_own_title_only(self):
        mk = lambda q: self.get(f"/pass?key={APP}&{q}")  # noqa: E731
        status, j = mk("kind=live&id=abc")
        self.assertEqual((status, j["expires"]), (200, None))
        p = j["pass"]
        self.assertEqual(self.get(f"/play/live/abc?p={p}")[0], 302)
        self.assertEqual(self.get(f"/play/ok?for=live/abc&p={p}")[0], 200)
        self.assertEqual(self.get(f"/play/ok?for=catchup/abc&p={p}")[0], 200, "its recent recording is the same channel")
        self.assertEqual(self.get(f"/from/live/abc?p={p}")[0], 200)
        for path in ("/play/live/other", "/play/movie/abc", "/play/episode/12", "/play/dvr/" + "0" * 32, "/from/movie/abc", "/play/ok"):
            self.assertEqual(self.get(f"{path}?p={p}")[0], 403, path)
        for bad in (p.replace("live-abc", "live-other"), p.replace("live-abc", "movie-abc"), p.replace(".live-abc", ""),
                    p.replace(".0.live-abc", ""), p.replace(".0.", ".9999999999.")):
            for path in ("/play/live/abc", "/play/live/other", "/play/movie/abc"):
                self.assertEqual(self.get(f"{path}?p={bad}")[0], 403, bad)
        self.assertNotEqual(self.get(f"/room/{'r' * 16}/info?p={p}")[0], 403, "watch together takes it")
        timed = mk("kind=live&id=abc&for=2h")[1]
        self.assertAlmostEqual(timed["expires"], server.time.time() + 7200, delta=5)
        self.assertEqual(self.get(f"/play/live/abc?p={timed['pass']}")[0], 302)
        ended = server.ACCESS.play_pass(server.ACCESS.who(APP), int(server.time.time()) - 1, "live/abc")
        self.assertTrue(self.get(f"/play/live/abc?p={ended}")[1].get("expired"))
        for q in ("kind=live", "kind=nope&id=abc", "kind=live&id=a/b", ""):
            self.assertEqual(mk(q)[0], 400, q)
        self.assertEqual(self.get("/pass?kind=live&id=abc")[0], 401)
        self.assertEqual(self.get(f"/catalog/live?p={p}")[0], 401, "and none of the app")

    def test_links_that_run_out(self):
        self.assertEqual(self.get(f"/pass?key={APP}&for=soon")[0], 400)
        status, j = self.get(f"/pass?key={APP}&for=2h")
        self.assertEqual(status, 200)
        self.assertAlmostEqual(j["expires"], server.time.time() + 7200, delta=5)
        self.assertEqual(self.get(f"/play/live/abc?p={j['pass']}")[0], 302)
        old = server.ACCESS.play_pass(server.ACCESS.who(APP), int(server.time.time()) - 1)
        status, j = self.get(f"/play/live/abc?p={old}")
        self.assertEqual((status, j.get("expired")), (403, True))

        status, j = self.get(f"/admin/users?key={ADMIN}&guest=1h")
        self.assertTrue(j["name"].startswith("guest-") and j["expires"])
        g = j["key"]
        self.assertEqual(self.get(f"/config?key={g}")[1]["expires"], j["expires"])
        self.assertLessEqual(self.get(f"/pass?key={g}&for=1w")[1]["expires"], j["expires"], "never outlives its key")
        server.ACCESS.users[j["name"]]["expires"] = int(server.time.time()) - 1
        status, e = self.get(f"/now?key={g}")
        self.assertEqual((status, e["expired"]), (401, True))
        self.assertTrue(self.get(f"/config?key={g}")[1]["expired"])
        self.assertEqual(self.get(f"/admin/users?key={ADMIN}&add=kid&for=nope")[0], 400)


if __name__ == "__main__":
    unittest.main()
