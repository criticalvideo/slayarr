"""Unit tests for Phase 2 OAuth 2.1 (discovery, CIMD/SSRF, DCR, PKCE S256, oat./ort. tokens, revocation)."""

import base64
import hashlib
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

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
import oauth  # noqa: E402
import prefs  # noqa: E402
import server  # noqa: E402
import wantlist  # noqa: E402

ADMIN = "admin-key-for-tests"
APP = "shared-key-for-tests"
PUBLIC_HDRS = {"Host": "tv.example.com", "X-Slayarr-Gateway": "1", "Cf-Visitor": '{"scheme":"https"}'}


class _FakeSock:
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


def pkce_pair(verifier="v_" + "a" * 48):
    challenge = access.b64(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


class OAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.saved = {
            "ACCESS": server.ACCESS,
            "OAUTH": server.OAUTH,
            "LISTS": server.LISTS,
            "PREFS": server.PREFS,
            "CAST_URL": server.CAST_URL,
            "AUTH": server.AUTH,
            "APP_KEY": server.APP_KEY,
            "ADMIN_KEY": server.ADMIN_KEY,
            "rows": dict(server.STATE.rows),
            "variants": dict(server.STATE.variants),
            "search_index": dict(server.STATE.search_index),
        }

    @classmethod
    def tearDownClass(cls):
        s = cls.saved
        server.ACCESS = s["ACCESS"]
        server.OAUTH = s["OAUTH"]
        server.LISTS = s["LISTS"]
        server.PREFS = s["PREFS"]
        server.CAST_URL = s["CAST_URL"]
        server.AUTH = s["AUTH"]
        server.APP_KEY = s["APP_KEY"]
        server.ADMIN_KEY = s["ADMIN_KEY"]
        server.STATE.rows = s["rows"]
        server.STATE.variants = s["variants"]
        server.STATE.search_index = s["search_index"]

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=self.tmp)
        server.AUTH = "key"
        server.APP_KEY = APP
        server.ADMIN_KEY = ADMIN
        server.ACCESS = access.Access(self.dir, admin_key=ADMIN, app_key=APP, environ={})
        server.OAUTH = oauth.OAuth(self.dir, server.ACCESS)
        server.LISTS = wantlist.Lists(os.path.join(self.dir, "lists.json"))
        server.PREFS = prefs.Prefs(os.path.join(self.dir, "prefs.json"))
        server.CAST_URL = "http://cast.local:9195"
        server.STATE.rows = {
            "live": [{"id": "ch1", "t": "ESPN", "c": "Sports", "k": "sports", "q": 3, "l": "en", "x": False}],
            "movie": [{"id": "m1", "t": "The Departed", "y": 2006, "c": "Crime", "k": "crime", "q": 3, "l": "en", "x": False}],
            "series": [{"id": "s1", "t": "Breaking Bad", "y": 2008, "c": "Drama", "k": "drama", "q": 3, "l": "en", "x": False}],
        }
        server.STATE.variants = {
            "live": {"ch1": [{"stream_id": 1, "quality": "FHD"}]},
            "movie": {"m1": [{"stream_id": 2, "quality": "FHD", "ext": "mp4"}]},
        }
        server.STATE.search_index = {}

    def raw_req(self, path, method="GET", body=None, headers=None):
        if isinstance(body, dict):
            data = json.dumps(body).encode()
        elif isinstance(body, str):
            data = body.encode()
        elif body is None:
            data = b""
        else:
            data = body
        hdrs = {"Host": "tv.example.com", "Connection": "close", **(headers or {})}
        if body is not None and "Content-Length" not in hdrs:
            hdrs["Content-Length"] = str(len(data))
        lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs.items()] + ["", ""]
        sock = _FakeSock("\r\n".join(lines).encode("latin-1") + data)
        server.Handler(sock, ("127.0.0.1", 54321), None)
        resp = http.client.HTTPResponse(_RespSock(sock.written), method=method)
        resp.begin()
        raw = resp.read()
        ctype = resp.headers.get("Content-Type", "")
        if raw and "json" in ctype:
            parsed = json.loads(raw)
        elif raw:
            parsed = raw.decode("utf-8", "replace")
        else:
            parsed = None
        return resp.status, resp.headers, parsed

    def register_client(self, redirect_uri="https://claude.ai/api/mcp/auth_callback", name="Claude"):
        st, _, body = self.raw_req(
            "/idx/oauth/register",
            method="POST",
            body={"client_name": name, "redirect_uris": [redirect_uri]},
            headers={**PUBLIC_HDRS, "Content-Type": "application/json"},
        )
        self.assertEqual(st, 201, body)
        return body["client_id"]

    def authorize_and_exchange(self, key, client_id=None, redirect_uri="https://claude.ai/api/mcp/auth_callback",
                               resource="https://tv.example.com/mcp", state="xyz", auth_redirect=None):
        if not client_id:
            client_id = self.register_client(redirect_uri=redirect_uri)
        verifier, challenge = pkce_pair()
        q = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": auth_redirect or redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "scope": "slayarr offline_access",
            **({"resource": resource} if resource else {}),
        })
        st, hdrs, html_txt = self.raw_req(f"/idx/oauth/authorize?{q}", method="GET", headers=PUBLIC_HDRS)
        self.assertEqual(st, 200, html_txt)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]

        form = urllib.parse.urlencode({"csrf": csrf, "key": key, "action": "allow"})
        st, hdrs, _ = self.raw_req(
            "/idx/oauth/authorize",
            method="POST",
            body=form,
            headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 302)
        loc = urllib.parse.urlsplit(hdrs.get("Location"))
        rq = urllib.parse.parse_qs(loc.query)
        self.assertEqual(rq["state"], [state])
        code = rq["code"][0]

        tok_form = urllib.parse.urlencode({
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "client_id": client_id,
            "redirect_uri": auth_redirect or redirect_uri,
            **({"resource": resource} if resource else {}),
        })
        st, _, tok = self.raw_req(
            "/idx/oauth/token",
            method="POST",
            body=tok_form,
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )
        return st, tok, client_id, verifier, code

    # ---- 1. discovery & 401 WWW-Authenticate

    def test_discovery_and_www_authenticate(self):
        for p in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            st, hdrs, j = self.raw_req(p, headers=PUBLIC_HDRS)
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "*")
            self.assertEqual(j["resource"], "https://tv.example.com/mcp")
            self.assertEqual(j["authorization_servers"], ["https://tv.example.com"])

        for p in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration",
                  "/.well-known/oauth-authorization-server/mcp"):
            st, hdrs, j = self.raw_req(p, headers=PUBLIC_HDRS)
            self.assertEqual(st, 200)
            self.assertEqual(j["authorization_endpoint"], "https://tv.example.com/idx/oauth/authorize")
            self.assertEqual(j["token_endpoint"], "https://tv.example.com/idx/oauth/token")
            self.assertEqual(j["registration_endpoint"], "https://tv.example.com/idx/oauth/register")
            self.assertEqual(j["code_challenge_methods_supported"], ["S256"])
            self.assertTrue(j["client_id_metadata_document_supported"])

        # Missing token -> 401 with resource_metadata; invalid oat. -> error="invalid_token" without counting as guess.
        st, hdrs, _ = self.raw_req("/mcp", method="POST", body={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=PUBLIC_HDRS)
        self.assertEqual(st, 401)
        www = hdrs.get("WWW-Authenticate", "")
        self.assertIn('resource_metadata="https://tv.example.com/.well-known/oauth-protected-resource/mcp"', www)
        self.assertNotIn("invalid_token", www)

        for i in range(15):
            st, hdrs, _ = self.raw_req(
                "/mcp",
                method="POST",
                body={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers={**PUBLIC_HDRS, "Authorization": f"Bearer oat.admin.9999999999.deadbeef.bad{i}"},
            )
            self.assertEqual(st, 401)
            self.assertIn('error="invalid_token"', hdrs.get("WWW-Authenticate", ""))
        self.assertEqual(server.ACCESS.misses, {}, "bad OAuth tokens must never trigger raw-key lockout")

        # Feature mcp off -> discovery endpoints return 404.
        server.ACCESS.set_flag("mcp", False)
        self.assertEqual(self.raw_req("/.well-known/oauth-protected-resource", headers=PUBLIC_HDRS)[0], 404)
        self.assertEqual(self.raw_req("/.well-known/oauth-authorization-server", headers=PUBLIC_HDRS)[0], 404)

    # ---- 2. DCR registration & persistence

    def test_dcr_validation_persistence_and_cap(self):
        cid = self.register_client("http://127.0.0.1:4321/cb", name="Claude Code")
        self.assertTrue(cid.startswith("slc_"))
        path = os.path.join(self.dir, "oauth_clients.json")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        reloaded = oauth.OAuth(self.dir, server.ACCESS)
        self.assertIn(cid, reloaded.clients)

        for bad_uri in ("http://evil.example/cb", "javascript:alert(1)", "https://ok.example/cb#frag", "https://u:p@ok.example/cb"):
            st, _, _ = self.raw_req("/idx/oauth/register", method="POST",
                                     body={"redirect_uris": [bad_uri]}, headers=PUBLIC_HDRS)
            self.assertEqual(st, 400, bad_uri)

        # Client cap pruning.
        with mock.patch.object(oauth, "MAX_CLIENTS", 3):
            cids = [self.register_client(f"https://app.example/{i}") for i in range(4)]
        self.assertEqual(len(server.OAUTH.clients), 3)
        self.assertNotIn(cid, server.OAUTH.clients)
        self.assertIn(cids[-1], server.OAUTH.clients)

    # ---- 3. CIMD & strict SSRF guard

    def test_cimd_and_ssrf_guard(self):
        pub_resolver = lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

        class _FakeResp:
            def __init__(self, payload):
                self.b = io.BytesIO(payload)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self, n=-1):
                return self.b.read(n)

        doc = json.dumps({
            "client_id": "https://claude.ai/oauth/client.json",
            "client_name": "Claude",
            "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
            "token_endpoint_auth_method": "none",
        }).encode()
        opener = mock.Mock()
        opener.open.return_value = _FakeResp(doc)
        got = oauth.fetch_cimd("https://claude.ai/oauth/client.json", resolver=pub_resolver, opener=opener)
        self.assertEqual(got["client_name"], "Claude")

        # SSRF blocks private, loopback, link-local, CGNAT, and IPv4-mapped IPv6 addresses.
        for bad_ip in ("127.0.0.1", "10.0.0.5", "192.168.1.10", "172.16.0.1", "169.254.169.254", "::1", "fc00::1", "::ffff:127.0.0.1"):
            bad_res = lambda host, port, ip=bad_ip, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
            with self.assertRaises(ValueError, msg=bad_ip):
                oauth.fetch_cimd("https://evil.example/client.json", resolver=bad_res, opener=opener)

        # Reject non-HTTPS, IP literals, local names, root path, mismatched client_id, oversized doc.
        for bad_cid in ("http://claude.ai/c.json", "https://127.0.0.1/c.json", "https://localhost/c.json",
                        "https://nas.local/c.json", "https://claude.ai/"):
            with self.assertRaises(ValueError, msg=bad_cid):
                oauth.fetch_cimd(bad_cid, resolver=pub_resolver, opener=opener)

        mismatch = json.dumps({"client_id": "https://other.example/c.json", "redirect_uris": ["https://claude.ai/cb"]}).encode()
        opener.open.return_value = _FakeResp(mismatch)
        with self.assertRaises(ValueError):
            oauth.fetch_cimd("https://claude.ai/oauth/client.json", resolver=pub_resolver, opener=opener)

        opener.open.return_value = _FakeResp(b"x" * (oauth.CIMD_MAX_BYTES + 5))
        with self.assertRaises(ValueError):
            oauth.fetch_cimd("https://claude.ai/oauth/client.json", resolver=pub_resolver, opener=opener)

        # Verify CIMD integration + caching through authorize_get.
        calls = []

        def fake_cimd(cid):
            calls.append(cid)
            return {"client_id": cid, "client_name": "ChatGPT", "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"], "cimd": True}

        server.OAUTH = oauth.OAuth(self.dir, server.ACCESS, cimd_fetch=fake_cimd)
        _, ch = pkce_pair()
        q = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": "https://chatgpt.com/mcp-client.json",
            "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
            "code_challenge": ch,
            "code_challenge_method": "S256",
        })
        self.assertEqual(self.raw_req(f"/idx/oauth/authorize?{q}", headers=PUBLIC_HDRS)[0], 200)
        self.assertEqual(self.raw_req(f"/idx/oauth/authorize?{q}", headers=PUBLIC_HDRS)[0], 200)
        self.assertEqual(len(calls), 1, "CIMD document should be cached")

    # ---- 4. authorize page, XSS, CSRF, deny, wrong key, admin-only, loopback ports

    def test_authorize_ui_csrf_deny_and_gates(self):
        cid = self.register_client("http://127.0.0.1:9000/cb", name='<script>alert("xss")</script>')
        _, ch = pkce_pair()
        q = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "http://127.0.0.1:51234/cb",  # RFC 8252 dynamic loopback port
            "code_challenge": ch,
            "code_challenge_method": "S256",
            "state": "s1",
        })
        st, hdrs, page = self.raw_req(f"/idx/oauth/authorize?{q}", headers=PUBLIC_HDRS)
        self.assertEqual(st, 200)
        csp = hdrs.get("Content-Security-Policy", "")
        self.assertNotIn("form-action", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn('<script>alert("xss")</script>', page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("localStorage.getItem('key')", page)
        self.assertIn("HttpOnly; SameSite=Lax; Secure", hdrs.get("Set-Cookie", ""))
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]

        # Mismatched cookie fails even when Origin matches.
        st, _, _ = self.raw_req(
            "/idx/oauth/authorize", method="POST",
            body=urllib.parse.urlencode({"csrf": "wrong", "key": ADMIN, "action": "allow"}),
            headers={**PUBLIC_HDRS, "Cookie": cookie, "Origin": "https://tv.example.com", "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 400)

        # Cookie-less POST with missing or cross-site Origin fails (400), while same-origin succeeds (302).
        st, hdrs_c, _ = self.raw_req(f"/idx/oauth/authorize?{q}", headers=PUBLIC_HDRS)
        self.assertEqual(st, 200)
        csrf_no_cookie = hdrs_c.get("Set-Cookie", "").split(";")[0].split("=", 1)[1]
        for bad_hdrs in ({}, {"Origin": "https://evil.example"}):
            st_bad, _, _ = self.raw_req(
                "/idx/oauth/authorize", method="POST",
                body=urllib.parse.urlencode({"csrf": csrf_no_cookie, "key": ADMIN, "action": "allow"}),
                headers={**PUBLIC_HDRS, **bad_hdrs, "Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(st_bad, 400)
        st_ok, hdrs_ok, _ = self.raw_req(
            "/idx/oauth/authorize", method="POST",
            body=urllib.parse.urlencode({"csrf": csrf_no_cookie, "key": ADMIN, "action": "allow"}),
            headers={**PUBLIC_HDRS, "Origin": "https://tv.example.com", "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st_ok, 302)
        self.assertIn("code=oac_", hdrs_ok.get("Location", ""))

        # Fresh GET then Deny -> 302 error=access_denied.
        st, hdrs, _ = self.raw_req(f"/idx/oauth/authorize?{q}", headers=PUBLIC_HDRS)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        st, hdrs, _ = self.raw_req(
            "/idx/oauth/authorize", method="POST",
            body=urllib.parse.urlencode({"csrf": csrf, "action": "deny"}),
            headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 302)
        self.assertIn("error=access_denied", hdrs.get("Location"))

        # Wrong key re-renders 200 with error and fresh CSRF, then non-admin blocked while mcp_users is off.
        st, hdrs, _ = self.raw_req(f"/idx/oauth/authorize?{q}", headers=PUBLIC_HDRS)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        st, hdrs, page = self.raw_req(
            "/idx/oauth/authorize", method="POST",
            body=urllib.parse.urlencode({"csrf": csrf, "key": "nope", "action": "allow"}),
            headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 200)
        self.assertIn("Wrong or missing key", page)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        st, _, page = self.raw_req(
            "/idx/oauth/authorize", method="POST",
            body=urllib.parse.urlencode({"csrf": csrf, "key": APP, "action": "allow"}),
            headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 200)
        self.assertIn("admin-only", page)

        # Unregistered redirect URI returns 400 (never redirects!).
        bad_q = urllib.parse.urlencode({"response_type": "code", "client_id": cid, "redirect_uri": "https://evil.example/cb",
                                        "code_challenge": ch, "code_challenge_method": "S256"})
        self.assertEqual(self.raw_req(f"/idx/oauth/authorize?{bad_q}", headers=PUBLIC_HDRS)[0], 400)

    # ---- 5 & 6. Full PKCE flow, token checks, /mcp execution, endpoint isolation

    def test_pkce_flow_and_mcp_execution(self):
        st, tok, cid, verifier, code = self.authorize_and_exchange(ADMIN)
        self.assertEqual(st, 200, tok)
        at = tok["access_token"]
        rt = tok["refresh_token"]
        self.assertTrue(at.startswith("oat."))
        self.assertTrue(rt.startswith("ort."))
        self.assertGreater(tok["expires_in"], 3500)

        # Replay of single-use code fails.
        st2, _, err = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                                         "client_id": cid, "redirect_uri": "https://claude.ai/api/mcp/auth_callback"}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual((st2, err["error"]), (400, "invalid_grant"))

        # Bad PKCE verifier fails.
        cid2 = self.register_client()
        v2, c2 = pkce_pair("v_" + "b" * 48)
        st_g, hdrs, _ = self.raw_req("/idx/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": c2, "code_challenge_method": "S256",
        }), headers=PUBLIC_HDRS)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        _, hdrs, _ = self.raw_req("/idx/oauth/authorize", method="POST",
                                  body=urllib.parse.urlencode({"csrf": csrf, "key": ADMIN, "action": "allow"}),
                                  headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
        code2 = urllib.parse.parse_qs(urllib.parse.urlsplit(hdrs.get("Location")).query)["code"][0]
        st_bad, _, err_bad = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "authorization_code", "code": code2, "code_verifier": "wrong_" + "z" * 48,
                                         "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback"}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual((st_bad, err_bad["error"]), (400, "invalid_grant"))

        # Expired authorization code fails; mismatched resource fails at authorize and token endpoints.
        st_res, hdrs_res, _ = self.raw_req("/idx/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": c2, "code_challenge_method": "S256", "resource": "https://evil.example/mcp",
        }), headers=PUBLIC_HDRS)
        self.assertEqual(st_res, 302)
        self.assertIn("error=invalid_target", hdrs_res.get("Location"))

        _, hdrs, _ = self.raw_req("/idx/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": c2, "code_challenge_method": "S256", "resource": "https://tv.example.com/mcp",
        }), headers=PUBLIC_HDRS)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        _, hdrs, _ = self.raw_req("/idx/oauth/authorize", method="POST",
                                  body=urllib.parse.urlencode({"csrf": csrf, "key": ADMIN, "action": "allow"}),
                                  headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
        code3 = urllib.parse.parse_qs(urllib.parse.urlsplit(hdrs.get("Location")).query)["code"][0]
        st_mism, _, err_mism = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "authorization_code", "code": code3, "code_verifier": v2,
                                         "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                                         "resource": "https://other.example/mcp"}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual((st_mism, err_mism["error"]), (400, "invalid_target"))

        _, hdrs, _ = self.raw_req("/idx/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": c2, "code_challenge_method": "S256",
        }), headers=PUBLIC_HDRS)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        _, hdrs, _ = self.raw_req("/idx/oauth/authorize", method="POST",
                                  body=urllib.parse.urlencode({"csrf": csrf, "key": ADMIN, "action": "allow"}),
                                  headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
        code4 = urllib.parse.parse_qs(urllib.parse.urlsplit(hdrs.get("Location")).query)["code"][0]
        server.OAUTH.codes[code4]["exp"] = time.time() - 1
        st_exp, _, err_exp = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "authorization_code", "code": code4, "code_verifier": v2,
                                         "client_id": cid2, "redirect_uri": "https://claude.ai/api/mcp/auth_callback"}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual((st_exp, err_exp["error"]), (400, "invalid_grant"))

        # Use oat. token on /mcp (initialize, search, and play_on_tv).
        st, _, res = self.raw_req(
            "/mcp", method="POST",
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search", "arguments": {"query": "departed"}}},
            headers={**PUBLIC_HDRS, "Authorization": f"Bearer {at}"},
        )
        self.assertEqual(st, 200)
        found = json.loads(res["result"]["content"][0]["text"])["results"]
        self.assertEqual(found[0]["id"], "m1")

        seen_headers = []

        def fake_cast(req, timeout=15):
            seen_headers.append({k.lower(): v for k, v in req.header_items()})
            u = urllib.parse.urlsplit(req.full_url)
            if u.path == "/devices":
                return io.BytesIO(json.dumps({"devices": [{"id": "tv1", "name": "LR", "kind": "airplay", "state": "idle"}], "full": []}).encode())
            if u.path == "/room":
                return io.BytesIO(json.dumps({"full": False}).encode())
            if u.path == "/play":
                return io.BytesIO(json.dumps({"state": "playing", "title": "The Departed"}).encode())
            raise AssertionError(u.path)

        with mock.patch.object(mcp.urllib.request, "urlopen", side_effect=fake_cast):
            st, _, play_res = self.raw_req(
                "/mcp", method="POST",
                body={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                      "params": {"name": "play_on_tv", "arguments": {"tv": "tv1", "kind": "movie", "id": "m1"}}},
                headers={**PUBLIC_HDRS, "Authorization": f"Bearer {at}"},
            )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(play_res["result"]["content"][0]["text"])["ok"])
        self.assertEqual(seen_headers[-1]["x-key"], at)

        # Audience mismatch on a different Host rejects oat. token.
        st_aud, _, _ = self.raw_req(
            "/mcp", method="POST",
            body={"jsonrpc": "2.0", "id": 3, "method": "ping"},
            headers={"Host": "other.example.com", "X-Slayarr-Gateway": "1", "Authorization": f"Bearer {at}"},
        )
        self.assertEqual(st_aud, 401)

        # Raw-key endpoints must NEVER accept oat. tokens.
        self.assertEqual(self.raw_req("/idx/admin/users", headers={**PUBLIC_HDRS, "X-Key": at})[0], 401)
        self.assertEqual(self.raw_req("/idx/play/live/ch1", headers={"X-Key": at})[0], 403)

    # ---- 7. Refresh rotation & instant revocation

    def test_refresh_rotation_and_instant_revocation(self):
        server.ACCESS.set_flag("mcp_users", True)
        mom_key = server.ACCESS.add("mom")
        st, tok, cid, _, _ = self.authorize_and_exchange(mom_key)
        self.assertEqual(st, 200)
        at1, rt1 = tok["access_token"], tok["refresh_token"]

        # Refresh rotates rt1 -> at2 + rt2.
        st, _, tok2 = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt1, "client_id": cid}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 200, tok2)
        at2, rt2 = tok2["access_token"], tok2["refresh_token"]
        self.assertNotEqual(rt1, rt2)

        # Replaying old rt1 fails; wrong client_id fails.
        self.assertEqual(self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt1, "client_id": cid}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )[0], 400)
        self.assertEqual(self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt2, "client_id": "slc_other"}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )[0], 400)

        # Resetting or revoking mom's key instantly invalidates both access and refresh tokens!
        server.ACCESS.reset("mom")
        self.assertEqual(self.raw_req(
            "/mcp", method="POST", body={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={**PUBLIC_HDRS, "Authorization": f"Bearer {at2}"},
        )[0], 401)
        self.assertEqual(self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt2, "client_id": cid}),
            headers={**PUBLIC_HDRS, "Content-Type": "application/x-www-form-urlencoded"},
        )[0], 400)

        dad_key = server.ACCESS.add("dad")
        _, dtok, _, _, _ = self.authorize_and_exchange(dad_key)
        server.ACCESS.revoke("dad")
        self.assertEqual(self.raw_req(
            "/mcp", method="POST", body={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={**PUBLIC_HDRS, "Authorization": f"Bearer {dtok['access_token']}"},
        )[0], 401)

        # Timed guest key: expires caps token TTL, guest still cannot see/use TV tools.
        _, gkey = server.ACCESS.guest(300)
        st, gtok, _, _, _ = self.authorize_and_exchange(gkey)
        self.assertEqual(st, 200)
        self.assertLessEqual(gtok["expires_in"], 300)
        st, _, tools_res = self.raw_req(
            "/mcp", method="POST", body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**PUBLIC_HDRS, "Authorization": f"Bearer {gtok['access_token']}"},
        )
        self.assertEqual(st, 200)
        self.assertEqual([t["name"] for t in tools_res["result"]["tools"]],
                         ["search", "games", "episodes", "share_link", "watchlist"])

    # ---- 8. cast/ local /idx/config & /idx/skips compatibility

    def test_cast_local_config_and_skips(self):
        server.ACCESS.set_flag("mcp_users", True)
        mom_key = server.ACCESS.add("mom")
        _, tok, _, _, _ = self.authorize_and_exchange(mom_key)
        at = tok["access_token"]

        # Local caller (no forwarding headers): cast/server.py whose() expects "pass" in c and not c.get("expires").
        st, _, cfg = self.raw_req("/idx/config", headers={"Host": "127.0.0.1:9193", "X-Key": at})
        self.assertEqual(st, 200)
        self.assertEqual((cfg["role"], cfg["user"]), ("user", "mom"))
        self.assertIn("pass", cfg)
        self.assertFalse(cfg.get("expires"))

        # Timed guest via oat. has expires set, so cast/server.py whose() denies TV control.
        _, gkey = server.ACCESS.guest(600)
        _, gtok, _, _, _ = self.authorize_and_exchange(gkey)
        st, _, gcfg = self.raw_req("/idx/config", headers={"Host": "127.0.0.1:9193", "X-Key": gtok["access_token"]})
        self.assertEqual(st, 200)
        self.assertTrue(gcfg.get("expires"))

        # Remote caller (gateway/forwarded): oat. is ignored on /config (role guest).
        st, _, rcfg = self.raw_req("/idx/config", headers={**PUBLIC_HDRS, "X-Key": at})
        self.assertEqual((st, rcfg["role"]), (200, "guest"))

        # Local /skips accepts oat. token; remote /skips rejects oat. token.
        with mock.patch.object(server, "skip_jobs", return_value=None):
            st_loc, _, _ = self.raw_req("/idx/skips/s1/ep1", headers={"Host": "127.0.0.1:9193", "X-Key": at})
            self.assertEqual(st_loc, 404, "authenticated and reached skips handler")
            st_rem, _, _ = self.raw_req("/idx/skips/s1/ep1", headers={**PUBLIC_HDRS, "X-Key": at})
            self.assertEqual(st_rem, 401)

    # ---- 9. Secret scrubbing

    def test_scrub_masks_oauth_tokens_and_params(self):
        line = ("POST /idx/oauth/token?code=oac_secret123 "
                "code_verifier=ver_secret_abc&refresh_token=ort.admin.1900000000.abcd.jti.sig&"
                "access_token=oat.admin.1900000000.abcd.mac")
        cleaned = server.scrub(line)
        for secret in ("oac_secret123", "ver_secret_abc", "ort.admin.1900000000.abcd.jti.sig", "oat.admin.1900000000.abcd.mac"):
            self.assertNotIn(secret, cleaned)

    def test_token_root_resource_and_basic_client_id(self):
        cid = self.register_client()
        verifier, ch = pkce_pair("v_" + "c" * 48)
        st, hdrs, _ = self.raw_req("/idx/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": ch,
            "code_challenge_method": "S256",
            "resource": "https://tv.example.com",
        }), headers=PUBLIC_HDRS)
        self.assertEqual(st, 200)
        cookie = hdrs.get("Set-Cookie", "").split(";")[0]
        csrf = cookie.split("=", 1)[1]
        _, hdrs, _ = self.raw_req("/idx/oauth/authorize", method="POST",
                                  body=urllib.parse.urlencode({"csrf": csrf, "key": ADMIN, "action": "allow"}),
                                  headers={**PUBLIC_HDRS, "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(hdrs.get("Location")).query)["code"][0]

        basic = base64.b64encode(f"{cid}:".encode()).decode()
        st, _, tok = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "resource": "https://tv.example.com",
            }),
            headers={**PUBLIC_HDRS, "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st, 200, tok)
        st_r, _, tok_r = self.raw_req(
            "/idx/oauth/token", method="POST",
            body=urllib.parse.urlencode({
                "grant_type": "refresh_token",
                "refresh_token": tok["refresh_token"],
                "resource": "https://tv.example.com",
            }),
            headers={**PUBLIC_HDRS, "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st_r, 200, tok_r)


if __name__ == "__main__":
    unittest.main()
