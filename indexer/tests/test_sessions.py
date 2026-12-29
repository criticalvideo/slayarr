"""/admin/sessions: the sidecar's list with names, titles and what's on; the provider's other
connections; admin only; stop= goes to the sidecar."""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "XTREAM_URL": "http://provider.invalid", "XTREAM_USER": "u",
                   "XTREAM_PASS": "pw", "AUTH": "key", "APP_KEY": "shared-key-for-tests", "ADMIN_KEY": "admin-key-for-tests",
                   "FEATURE_KALSHI": "0"})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

APP, ADMIN = "shared-key-for-tests", "admin-key-for-tests"
SIDE = {"active": 2, "max": 4, "sessions": [
    {"id": "aaaa1111", "path": "hls", "src": {"kind": "live", "id": "ch1", "v": 1}, "uid": "app", "title": "from the player",
     "ip": "1.2.3.4", "ua": "iPhone app", "started": 100, "idle": 1, "bytes": 5000, "rate": 900000, "video": "copy",
     "audio": "aac", "fx": "", "dur": 0, "alive": True},
    {"id": "bbbb2222", "path": "ts", "src": {"kind": "movie", "id": "px1a2b3c4d_9", "v": 0}, "uid": "",
     "title": "Plex Movie", "ip": "5.6.7.8", "ua": "Mac Chrome", "started": 200, "idle": 30, "bytes": 10, "rate": 100,
     "video": "x264", "audio": "copy", "fx": "", "dur": 5400, "alive": True},
    {"id": "cccc3333", "path": "mp4", "src": {"host": "dp.example"}, "uid": "", "title": "", "ip": "9.9.9.9",
     "ua": "Chromecast", "started": 300, "idle": 0, "bytes": 0, "rate": 0, "video": "copy", "audio": "aac", "fx": "",
     "dur": 0, "alive": True}]}


class Describe(unittest.TestCase):
    def setUp(self):
        server.STATE.rows["live"] = [{"id": "ch1", "t": "ESPN", "epg": "espn.us"}]
        server.STATE.variants["live"] = {"ch1": [{"stream_id": 1, "quality": "FHD"}, {"stream_id": 2, "quality": "HD"}]}
        server.STATE.rows["movie"] = [{"id": "px1a2b3c4d_9", "t": "Dune", "y": 2021}]
        server.STATE.variants["movie"] = {"px1a2b3c4d_9": [{"plex": "/library/parts/1/file.mkv", "quality": "4K"}]}
        server.STATE.guide = {"espn.us": [(0, 1000, "SportsCenter", ""), (1000, 2000, "NFL", "Bears @ Packers")]}

    def test_merge(self):
        with mock.patch.object(server.ACCESS, "name_of", side_effect=lambda uid: {"app": "shared key"}[uid]):
            d = server.describe_sessions(SIDE, {"active": 3, "max": 4}, 1500)
        a, b, c = d["sessions"]
        self.assertEqual((a["who"], a["title"], a["now"], a["quality"]), ("shared key", "ESPN", "NFL: Bears @ Packers", "HD"))
        self.assertEqual((b["who"], b["title"], b["now"]), ("guest", "Dune (2021)", None))
        self.assertEqual((c["title"], c["kind"]), ("dp.example", "link"))
        self.assertEqual((d["streaming"], d["sidecar"], d["rate"]), (3, {"active": 2, "max": 4}, 900100))
        # Only the live channel is a provider stream (Plex and the pasted link aren't): 3 - 1.
        self.assertEqual(d["other"], 2)
        self.assertNotIn("uid", a)

    def test_no_provider_or_sidecar(self):
        d = server.describe_sessions({"error": "sidecar unreachable"}, {"error": "URLError"}, 0)
        self.assertEqual((d["streaming"], d["other"], d["sidecar"]), (0, None, {"error": "sidecar unreachable"}))

    def test_provider_counts_only(self):
        body = json.dumps({"user_info": {"username": "u", "password": "pw", "active_cons": "1", "max_connections": "4"}})

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self, *a):
                return body.encode()
        server._conns.clear()
        with mock.patch.object(server, "fetch", return_value=R()):
            self.assertEqual(server.provider_conns(), {"active": 1, "max": 4})
        server._conns.clear()
        with mock.patch.object(server, "fetch", side_effect=OSError("http://provider/?password=pw")):
            self.assertEqual(server.provider_conns(), {"error": "OSError"})

    def test_no_playlist_is_a_gap(self):
        # A new server, or one with only Plex: the once-a-minute count has nobody to ask, and
        # mustn't stop over it.
        with mock.patch.object(server, "SOURCES", []):
            self.assertEqual(server.provider_conns(fresh=True), {"error": "no playlist"})
            self.assertFalse(server.spare_connection())

    def test_pooled_provider_conns_and_expiry(self):
        src = server.Source(0, "Main", "http://a.invalid", "acct1", "pw1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "acct2", "pass": "pw2"},
            {"id": "e2", "server": "http://c.invalid", "user": "acct3", "pass": "pw3"},
            {"id": "e3", "server": "http://d.invalid", "user": "acct4", "pass": "pw4"},
            {"id": "e4", "server": "http://e.invalid", "user": "acct5", "pass": "pw5"},
        ])

        def resp(ui):
            body = json.dumps({"user_info": ui}).encode()

            class R:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    pass

                def read(self, *a):
                    return body
            return R()

        def fake_fetch(url, timeout=5):
            if "acct1" in url:
                return resp({"username": "acct1", "password": "pw1", "auth": 1, "active_cons": "1", "max_connections": "1", "exp_date": "4102444800"})
            if "acct2" in url:
                return resp({"username": "acct2", "password": "pw2", "auth": 1, "active_cons": "0", "max_connections": "2", "exp_date": None})
            if "acct3" in url:
                # Expired by exp_date in the past.
                return resp({"username": "acct3", "password": "pw3", "auth": 1, "active_cons": "0", "max_connections": "1", "exp_date": "1600000000"})
            if "acct4" in url:
                # Revoked by auth == 0.
                return resp({"username": "acct4", "password": "pw4", "auth": 0, "active_cons": "0", "max_connections": "2"})
            raise OSError("timeout on http://e.invalid/?password=pw5")

        server._conns.clear()
        server._leases.clear()
        with mock.patch.object(server, "SOURCES", [src]), mock.patch.object(server, "fetch", side_effect=fake_fetch):
            got = server.provider_conns(fresh=True)
            self.assertEqual((got["active"], got["max"]), (1, 3))
            self.assertEqual(got["logins"], [
                {"user": "acct1", "active": 1, "max": 1, "expired": False},
                {"user": "acct2", "active": 0, "max": 2, "expired": False},
                {"user": "acct3", "active": 0, "max": 0, "expired": True},
                {"user": "acct4", "active": 0, "max": 0, "expired": True},
                {"user": "acct5", "active": None, "max": None, "expired": False, "error": "OSError"},
            ])
            dumped = json.dumps(got)
            for secret in ("pw1", "pw2", "pw3", "pw4", "pw5", "a.invalid", "b.invalid", "c.invalid", "d.invalid", "e.invalid"):
                self.assertNotIn(secret, dumped)
            # describe_sessions passes provider["logins"] through intact.
            desc = server.describe_sessions(SIDE, got, 1500)
            self.assertEqual(desc["provider"]["logins"], got["logins"])
            # spare_connection: total_load=1, total_max=3 -> 1 + 2 <= 3 -> True!
            self.assertTrue(server.spare_connection())
            # Adding an active lease on acct2 raises total_load to 2 -> 2 + 2 <= 3 -> False!
            server._leases[(0, "watch1")] = {"idx": 1, "at": server.time.time()}
            self.assertFalse(server.spare_connection())
        server._conns.clear()
        server._leases.clear()

    def test_provider_conns_fetch_does_not_hold_lock(self):
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2"},
        ])
        entered, release = threading.Event(), threading.Event()

        def slow_fetch(url, timeout=5):
            if "u1" in url:
                entered.set()
                release.wait(2)
            body = json.dumps({"user_info": {"auth": 1, "active_cons": "0", "max_connections": "1"}}).encode()

            class R:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    pass

                def read(self, *a):
                    return body
            return R()

        server._conns.clear()
        server._leases.clear()
        with mock.patch.object(server, "SOURCES", [src]), mock.patch.object(server, "fetch", side_effect=slow_fetch):
            t = threading.Thread(target=server.provider_conns, kwargs={"fresh": True, "src": src})
            t.start()
            self.assertTrue(entered.wait(2))
            # While u1 is mid-HTTP-fetch, login_for must return immediately without blocking on _conns_lock.
            lg = server.login_for(src, "live", lease="quick")
            self.assertIn(lg.user, ("u1", "u2"))
            release.set()
            t.join(2)
        server._conns.clear()
        server._leases.clear()

    def test_reconcile_leases_and_fingerprint_lease(self):
        server._leases.clear()
        now = server.time.time()
        server._leases[(0, "alive1")] = {"idx": 0, "at": now - 60}
        server._leases[(0, "young1")] = {"idx": 0, "at": now - 2}   # within LEASE_GRACE
        server._leases[(0, "stale1")] = {"idx": 1, "at": now - 30}  # past LEASE_GRACE
        server._leases[(0, "fp-99-start")] = {"idx": 1, "at": now - 120, "local": True}  # indexer-owned
        server.reconcile_leases(["alive1"])
        self.assertIn((0, "alive1"), server._leases)
        self.assertIn((0, "young1"), server._leases)
        self.assertNotIn((0, "stale1"), server._leases)
        self.assertIn((0, "fp-99-start"), server._leases, "local fingerprint lease must not be evicted")

        # sidecar_fingerprint uses a per-part local lease that picks an idle login and drops in finally.
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2"},
        ])
        server._leases.clear()
        server._leases[(0, "watching")] = {"idx": 0, "at": now}
        seen = []

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self, *a):
                return b'{"fp": []}'

        def fake_open(url, timeout=330):
            # Reconciling mid-fingerprint even with empty remux leases must not evict our local lease.
            if (0, "fp-9001-start") in server._leases:
                server._leases[(0, "fp-9001-start")]["at"] = now - 60
            server.reconcile_leases([])
            seen.append((url, dict(server._leases)))
            return R()

        with mock.patch.object(server, "SOURCES", [src]), \
                mock.patch.object(server, "_refresh_conns_later"), \
                mock.patch.object(server.urllib.request, "urlopen", side_effect=fake_open):
            server.sidecar_fingerprint("9001", "mkv", "start", 60)
        self.assertIn("u2", seen[0][0])
        self.assertIn((0, "fp-9001-start"), seen[0][1])
        self.assertTrue(seen[0][1][(0, "fp-9001-start")].get("local"))
        self.assertNotIn((0, "fp-9001-start"), server._leases)
        server._leases.clear()

    def test_spare_ignores_live_only_extra_login(self):
        src = server.Source(0, "Main", "http://a.invalid", "u1", "p1", extra=[
            {"id": "e1", "server": "http://b.invalid", "user": "u2", "pass": "p2", "kinds": ["live"]},
        ])
        server._conns.clear()
        server._leases.clear()
        now = server.time.time()
        server._conns[(0, 0)] = {"at": now, "v": {"active": 1, "max": 1}}  # VOD-capable login is busy
        server._conns[(0, 1)] = {"at": now, "v": {"active": 0, "max": 2}}  # live-only login has 2 free
        with mock.patch.object(server, "SOURCES", [src]):
            self.assertFalse(server.spare_connection())  # default kind="series"
            self.assertFalse(server.spare_connection(kind="movie"))
            self.assertTrue(server.spare_connection(kind="live"))  # live has 1/3 -> 1 + 2 <= 3
        server._conns.clear()

    def test_usage_step_reconciles_leases_even_when_provider_errors(self):
        server._leases.clear()
        now = server.time.time()
        server._leases[(0, "stale-while-down")] = {"idx": 0, "at": now - 60}
        with mock.patch.object(server, "provider_conns", return_value={"error": "URLError"}), \
                mock.patch.object(server, "sidecar_sessions", side_effect=lambda: (server.reconcile_leases([]), {"sessions": [], "leases": []})[1]) as ss:
            server.usage_step()
        ss.assert_called_once()
        self.assertNotIn((0, "stale-while-down"), server._leases)


class Sidecar(BaseHTTPRequestHandler):
    stopped = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        if "stop=" in self.path:
            Sidecar.stopped.append(self.path)
            code, body = (200, {"ok": True}) if "stop=aaaa1111" in self.path else (404, {"error": "no such session"})
        else:
            code, body = 200, SIDE
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Endpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.side = ThreadingHTTPServer(("127.0.0.1", 0), Sidecar)
        for s in (cls.httpd, cls.side):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/idx"
        cls.remux = mock.patch.object(server, "REMUX_URL", f"http://127.0.0.1:{cls.side.server_address[1]}")
        cls.conns = mock.patch.object(server, "provider_conns", return_value={"active": 1, "max": 4})
        cls.remux.start()
        cls.conns.start()

    @classmethod
    def tearDownClass(cls):
        cls.remux.stop()
        cls.conns.stop()
        cls.httpd.shutdown()
        cls.side.shutdown()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_admin_only(self):
        self.assertEqual(self.get(f"/admin/sessions?key={APP}"), (403, {"error": "admin only"}))
        self.assertEqual(self.get("/admin/sessions")[0], 401)
        self.assertEqual(self.get(f"/admin/sessions?key={APP}&stop=aaaa1111")[0], 403)
        status, d = self.get(f"/admin/sessions?key={ADMIN}")
        self.assertEqual((status, d["streaming"], d["provider"]), (200, 3, {"active": 1, "max": 4}))

    def test_stop(self):
        self.assertEqual(self.get(f"/admin/sessions?key={ADMIN}&stop=aaaa1111"), (200, {"ok": True}))
        self.assertEqual(self.get(f"/admin/sessions?key={ADMIN}&stop=zzzz9999")[0], 404)
        self.assertEqual(self.get(f"/admin/sessions?key={ADMIN}&stop=../x")[0], 400)
        self.assertEqual(len(Sidecar.stopped), 2)

    def test_sidecar_sessions_reconciles_leases(self):
        server._leases.clear()
        now = server.time.time()
        server._leases[(0, "aaaa1111")] = {"idx": 0, "at": now - 60}
        server._leases[(0, "dead9999")] = {"idx": 1, "at": now - 60}
        with mock.patch.dict(SIDE, {"leases": ["aaaa1111"]}):
            server.sidecar_sessions()
        self.assertIn((0, "aaaa1111"), server._leases)
        self.assertNotIn((0, "dead9999"), server._leases)
        server._leases.clear()


if __name__ == "__main__":
    unittest.main()
