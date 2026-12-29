"""Minimal stdlib OAuth 2.1 server for MCP clients (claude.ai, ChatGPT, Grok, Claude Code).

Implements RFC 9728 protected-resource metadata, RFC 8414 / OIDC authorization-server
metadata, Client ID Metadata Documents (CIMD) with strict SSRF protection, Dynamic Client
Registration (DCR), PKCE (S256), RFC 8707 resource binding, and stateless HMAC-signed
access/refresh tokens bound to each user's key hash for instant revocation.

Stdlib only.
"""

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import access

ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
CODE_TTL = 60
CSRF_TTL = 600
MAX_CLIENTS = 200
MAX_CIMD_CACHE = 200
CIMD_TTL = 600
CIMD_MAX_BYTES = 32 * 1024
CIMD_TIMEOUT = 5
MAX_PENDING = 500
MAX_CODES = 500
MAX_USED_REFRESH = 5000
DCR_WINDOW = 600
DCR_MAX = 30

PKCE_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
CSRF_COOKIE = "slayarr_oauth_csrf"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa", ".localhost")


def clean_text(text, limit=80):
    s = " ".join(CTRL_RE.sub(" ", str(text or "")).split())
    return s[:limit] if limit and len(s) > limit else s


def canonical_resource(url):
    """Canonical resource URI (lowercase scheme+host, no trailing slash, no query/fragment), or ''."""
    s = (url or "").strip()
    if not s or len(s) > 2048 or CTRL_RE.search(s):
        return ""
    u = urllib.parse.urlsplit(s)
    if u.scheme.lower() not in ("http", "https") or not u.netloc or u.query or u.fragment:
        return ""
    try:
        _ = u.port
    except ValueError:
        return ""
    return urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), u.path.rstrip("/"), "", ""))


def valid_redirect_uri(uri):
    """Allow https:// URIs or loopback http:// URIs (no fragments, userinfo, or control chars)."""
    if not isinstance(uri, str) or not uri or len(uri) > 2048 or CTRL_RE.search(uri):
        return False
    u = urllib.parse.urlsplit(uri)
    if u.fragment or u.username is not None or u.password is not None:
        return False
    try:
        _ = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if not host:
        return False
    if u.scheme == "https":
        return True
    if u.scheme == "http":
        return host in LOOPBACK_HOSTS
    return False


def redirect_matches(registered_uris, candidate):
    """Exact match for https://; RFC 8252 loopback allows any port on 127.0.0.1 / localhost / ::1."""
    if not valid_redirect_uri(candidate):
        return False
    cu = urllib.parse.urlsplit(candidate)
    chost = (cu.hostname or "").lower()
    for reg in registered_uris or ():
        if reg == candidate:
            return True
        ru = urllib.parse.urlsplit(reg)
        rhost = (ru.hostname or "").lower()
        if (ru.scheme == "http" and cu.scheme == "http" and rhost in LOOPBACK_HOSTS
                and rhost == chost and ru.path == cu.path and ru.query == cu.query):
            return True
    return False


def is_public_ip(ip_str):
    """True only for globally routable public IPs (rejects private, loopback, link-local, CGNAT, etc.)."""
    try:
        ip = ipaddress.ip_address(str(ip_str))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local
                                      or ip.is_multicast or ip.is_reserved or ip.is_unspecified))


def is_cimd_id(client_id):
    """CIMD client_id must be a public https:// URL with a non-root path."""
    if not isinstance(client_id, str) or not client_id or len(client_id) > 2048 or CTRL_RE.search(client_id):
        return False
    u = urllib.parse.urlsplit(client_id)
    if u.scheme != "https" or not u.hostname or not u.path or u.path == "/":
        return False
    if u.username is not None or u.password is not None or u.fragment:
        return False
    try:
        _ = u.port
    except ValueError:
        return False
    host = u.hostname.lower()
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    if host == "localhost" or "." not in host or host.endswith(LOCAL_SUFFIXES):
        return False
    return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("redirects are not allowed when fetching client metadata")


def fetch_cimd(client_id, resolver=socket.getaddrinfo, opener=None):
    """Fetch and validate a Client ID Metadata Document with strict SSRF checks."""
    if not is_cimd_id(client_id):
        raise ValueError("invalid client_id metadata URL")
    u = urllib.parse.urlsplit(client_id)
    try:
        addrs = resolver(u.hostname, u.port or 443, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f"could not resolve client metadata host: {e}") from None
    if not addrs or not all(is_public_ip(info[4][0]) for info in addrs):
        raise ValueError("client metadata host resolves to a non-public address")

    op = opener or urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(client_id, headers={"User-Agent": "slayarr", "Accept": "application/json"})
    try:
        with op.open(req, timeout=CIMD_TIMEOUT) as r:
            raw = r.read(CIMD_MAX_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ValueError(f"could not fetch client metadata: {e}") from None
    if len(raw) > CIMD_MAX_BYTES:
        raise ValueError("client metadata document is too large")
    try:
        doc = json.loads(raw)
    except ValueError:
        raise ValueError("client metadata is not valid JSON") from None
    if not isinstance(doc, dict) or doc.get("client_id") != client_id:
        raise ValueError("client_id mismatch in metadata document")
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not (1 <= len(uris) <= 20) or not all(valid_redirect_uri(x) for x in uris):
        raise ValueError("invalid redirect_uris in client metadata")
    auth_method = doc.get("token_endpoint_auth_method")
    if auth_method is not None and auth_method != "none":
        raise ValueError("only public clients (token_endpoint_auth_method='none') are supported")
    return {
        "client_id": client_id,
        "client_name": clean_text(doc.get("client_name") or u.hostname, 80),
        "redirect_uris": list(uris),
        "cimd": True,
    }


def _append_query(url, extra):
    u = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    pairs.extend((k, v) for k, v in extra.items() if v is not None)
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, urllib.parse.urlencode(pairs), ""))


def _parse_cookie(header, name):
    for part in (header or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k.strip() == name:
            return v.strip()
    return ""


def _csrf_cookie(nonce, origin, max_age=CSRF_TTL):
    sec = "; Secure" if origin.startswith("https://") else ""
    return f"{CSRF_COOKIE}={nonce}; Path=/; Max-Age={int(max_age)}; HttpOnly; SameSite=Lax{sec}"


def _security_headers():
    return {
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'",
    }


def _error_page(message):
    msg = html.escape(clean_text(message, 240))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>slayarr · OAuth error</title>
<style>
:root{{color-scheme:dark}}body{{margin:0;background:#000;color:#d9dde3;font:15px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;display:grid;place-items:center;min-height:100vh;padding:24px}}
main{{max-width:440px;width:100%;border:1px solid #2a2e35;border-radius:10px;padding:24px;background:#090b0d}}
h1{{margin:0 0 12px;font-size:16px;color:#ff6b62;font-weight:500}}p{{margin:0;color:#d9dde3}}
</style></head><body><main><h1>couldn&apos;t authorize</h1><p>{msg}</p></main></body></html>""".encode("utf-8")


def _auth_page(client_name, redirect_host, csrf, origin, auth_mode="key", error=""):
    cname = html.escape(clean_text(client_name, 80))
    rhost = html.escape(clean_text(redirect_host, 120))
    err_html = f'<div class="err">{html.escape(clean_text(error, 200))}</div>' if error else ""
    key_field = (
        '<p class="dim">Server access is open (AUTH=none): click Allow to connect.</p>'
        if auth_mode == "none"
        else """<label for="key">YOUR SLAYARR KEY</label>
<input id="key" name="key" type="password" autocomplete="current-password" placeholder="paste your key" autofocus required />
<button type="button" id="fill" class="ghost" hidden>Use key saved in this browser</button>"""
    )
    fill_js = (
        ""
        if auth_mode == "none"
        else """<script>
try {
  var raw = localStorage.getItem('key');
  var k = raw ? JSON.parse(raw) : '';
  if (typeof k === 'string' && k) {
    var b = document.getElementById('fill');
    var inp = document.getElementById('key');
    b.hidden = false;
    b.onclick = function() { inp.value = k; document.getElementById('allow').focus(); };
  }
} catch (e) {}
</script>"""
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>authorize · slayarr</title>
<style>
:root{{color-scheme:dark}}*{{box-sizing:border-box}}
body{{margin:0;background:#000;color:#d9dde3;font:15px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;display:grid;place-items:center;min-height:100vh;padding:20px}}
main{{max-width:440px;width:100%;border:1px solid #2a2e35;border-radius:12px;padding:24px;background:#080a0c}}
.brand{{color:#7cf5c6;font-size:13px;letter-spacing:.08em;text-transform:uppercase;margin-bottom:10px}}
h1{{margin:0 0 8px;font-size:18px;font-weight:500;color:#fff}}
.dim{{color:#737a86;font-size:13px;margin:0 0 18px}}
.err{{background:rgba(255,107,98,.12);border:1px solid rgba(255,107,98,.4);color:#ff6b62;padding:10px 12px;border-radius:8px;margin-bottom:14px;font-size:13px}}
label{{display:block;font-size:11px;letter-spacing:.08em;color:#737a86;margin-bottom:6px}}
input{{width:100%;padding:11px 12px;border-radius:8px;border:1px solid #2a2e35;background:#000;color:#fff;font:inherit;margin-bottom:10px}}
input:focus{{outline:none;border-color:#7cf5c6}}
.ghost{{width:100%;padding:8px 12px;border-radius:8px;border:1px solid #2a2e35;background:#11161a;color:#7cf5c6;font:inherit;font-size:13px;cursor:pointer;margin-bottom:14px}}
.row{{display:flex;gap:10px;margin-top:8px}}
button.allow{{flex:1;padding:11px 14px;border-radius:8px;border:0;background:#7cf5c6;color:#000;font:inherit;font-weight:500;cursor:pointer}}
button.deny{{padding:11px 14px;border-radius:8px;border:1px solid #2a2e35;background:none;color:#737a86;font:inherit;cursor:pointer}}
</style></head><body><main>
<div class="brand">slayarr · mcp</div>
<h1>Allow {cname}?</h1>
<p class="dim">Grants assistant access to search, sports, share links, watch list, and TV playback on this server. Redirects to {rhost}.</p>
{err_html}
<form method="post" action="/idx/oauth/authorize">
<input type="hidden" name="csrf" value="{html.escape(csrf)}" />
{key_field}
<div class="row">
<button type="submit" name="action" value="deny" class="deny" formnovalidate>Deny</button>
<button type="submit" id="allow" name="action" value="allow" class="allow">Allow</button>
</div>
</form>
{fill_js}
</main></body></html>""".encode("utf-8")


class OAuth:
    def __init__(self, data_dir, access_obj, resolver=socket.getaddrinfo, cimd_fetch=None):
        self.access = access_obj
        self.clients_file = os.path.join(data_dir, "oauth_clients.json")
        self.lock = threading.Lock()
        self.clients = access.load(self.clients_file, {}).get("clients", {})
        self.resolver = resolver
        self.cimd_fetch = cimd_fetch or (lambda cid: fetch_cimd(cid, resolver=self.resolver))
        self.cimd_cache = {}     # client_id -> (fetched_at, client_dict)
        self.pending = {}        # csrf -> pending auth request dict
        self.codes = {}          # auth code -> code entry dict
        self.used_refresh = {}   # jti -> exp
        self.reg_times = []      # DCR timestamps for rate limiting

    # -- discovery

    def protected_resource(self, origin):
        return {
            "resource": f"{origin}/mcp",
            "authorization_servers": [origin],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["slayarr", "offline_access"],
        }

    def authorization_server(self, origin):
        return {
            "issuer": origin,
            "authorization_endpoint": f"{origin}/idx/oauth/authorize",
            "token_endpoint": f"{origin}/idx/oauth/token",
            "registration_endpoint": f"{origin}/idx/oauth/register",
            "scopes_supported": ["slayarr", "offline_access"],
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "client_id_metadata_document_supported": True,
        }

    # -- DCR & CIMD client resolution

    def register(self, raw_body):
        now = int(time.time())
        with self.lock:
            self.reg_times = [t for t in self.reg_times if now - t < DCR_WINDOW]
            if len(self.reg_times) >= DCR_MAX:
                return 429, {"error": "too_many_requests", "error_description": "too many client registrations just now"}
        try:
            body = raw_body if isinstance(raw_body, dict) else json.loads(raw_body)
        except ValueError:
            return 400, {"error": "invalid_client_metadata", "error_description": "JSON body is required"}
        if not isinstance(body, dict):
            return 400, {"error": "invalid_client_metadata", "error_description": "JSON object is required"}

        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not (1 <= len(uris) <= 10) or not all(valid_redirect_uri(u) for u in uris):
            return 400, {"error": "invalid_redirect_uri", "error_description": "redirect_uris must be 1..10 valid https or loopback http URIs"}
        auth_method = body.get("token_endpoint_auth_method")
        if auth_method is not None and auth_method != "none":
            return 400, {"error": "invalid_client_metadata", "error_description": "token_endpoint_auth_method must be none"}
        grant_types = body.get("grant_types")
        if grant_types is not None and (not isinstance(grant_types, list) or any(g not in ("authorization_code", "refresh_token") for g in grant_types)):
            return 400, {"error": "invalid_client_metadata", "error_description": "unsupported grant_types"}
        response_types = body.get("response_types")
        if response_types is not None and (not isinstance(response_types, list) or any(r != "code" for r in response_types)):
            return 400, {"error": "invalid_client_metadata", "error_description": "unsupported response_types"}

        cid = "slc_" + secrets.token_hex(12)
        cname = clean_text(body.get("client_name") or "MCP client", 80) or "MCP client"
        entry = {"client_id": cid, "client_name": cname, "redirect_uris": list(uris), "created": now}
        with self.lock:
            self.reg_times.append(now)
            self.clients[cid] = entry
            if len(self.clients) > MAX_CLIENTS:
                oldest = sorted(self.clients, key=lambda k: self.clients[k].get("created", 0))
                for k in oldest[:len(self.clients) - MAX_CLIENTS]:
                    del self.clients[k]
            access.atomic_write(self.clients_file, {"clients": self.clients})

        return 201, {
            "client_id": cid,
            "client_name": cname,
            "redirect_uris": list(uris),
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "client_id_issued_at": now,
        }

    def resolve_client(self, client_id, redirect_uri):
        with self.lock:
            c = self.clients.get(client_id)
        if c:
            if not redirect_matches(c.get("redirect_uris"), redirect_uri):
                raise ValueError("redirect_uri is not registered for this client")
            return c

        if is_cimd_id(client_id):
            now = time.time()
            with self.lock:
                hit = self.cimd_cache.get(client_id)
            if hit and now - hit[0] < CIMD_TTL:
                doc = hit[1]
            else:
                doc = self.cimd_fetch(client_id)
                with self.lock:
                    if len(self.cimd_cache) >= MAX_CIMD_CACHE:
                        oldest = min(self.cimd_cache, key=lambda k: self.cimd_cache[k][0])
                        self.cimd_cache.pop(oldest, None)
                    self.cimd_cache[client_id] = (now, doc)
            if not redirect_matches(doc.get("redirect_uris"), redirect_uri):
                raise ValueError("redirect_uri is not listed in client metadata")
            return doc

        raise ValueError("unknown client_id")

    # -- authorization endpoint

    def _issue_pending(self, data, origin, auth_mode="key", error=""):
        now = time.time()
        csrf = secrets.token_urlsafe(24)
        with self.lock:
            for k in [k for k, v in self.pending.items() if v["exp"] <= now]:
                del self.pending[k]
            if len(self.pending) >= MAX_PENDING:
                oldest = min(self.pending, key=lambda k: self.pending[k]["exp"])
                self.pending.pop(oldest, None)
            self.pending[csrf] = {**data, "exp": now + CSRF_TTL}
        rhost = urllib.parse.urlsplit(data["redirect_uri"]).netloc
        html_body = _auth_page(data["client_name"], rhost, csrf, origin, auth_mode=auth_mode, error=error)
        hdrs = {**_security_headers(), "Set-Cookie": _csrf_cookie(csrf, origin, CSRF_TTL)}
        return 200, html_body, hdrs

    def authorize_get(self, q, origin, auth_mode="key"):
        arg = lambda k: (q.get(k) or [""])[0]
        client_id = arg("client_id").strip()
        redirect_uri = arg("redirect_uri").strip()
        response_type = arg("response_type").strip()
        if not client_id or not redirect_uri or not valid_redirect_uri(redirect_uri):
            return 400, _error_page("Missing or invalid client_id or redirect_uri."), _security_headers()
        try:
            client = self.resolve_client(client_id, redirect_uri)
        except ValueError as e:
            return 400, _error_page(str(e)), _security_headers()

        state = arg("state")
        err_redir = lambda err, desc: (
            302, b"",
            {**_security_headers(), "Location": _append_query(redirect_uri, {"error": err, "error_description": desc, **({"state": state} if state else {})})},
        )
        if response_type != "code":
            return err_redir("unsupported_response_type", "response_type must be code")
        if not self.access.on("mcp"):
            return err_redir("access_denied", "MCP is switched off on this server")

        code_challenge = arg("code_challenge").strip()
        if arg("code_challenge_method").strip() != "S256" or not CHALLENGE_RE.match(code_challenge):
            return err_redir("invalid_request", "PKCE S256 code_challenge is required")

        expected_mcp = canonical_resource(f"{origin}/mcp")
        expected_root = canonical_resource(origin)
        res_arg = arg("resource").strip()
        if res_arg:
            canon_r = canonical_resource(res_arg)
            if not canon_r or canon_r not in (expected_mcp, expected_root):
                return err_redir("invalid_target", "resource does not match this server")

        scope = " ".join((arg("scope") or "slayarr offline_access").split())[:120] or "slayarr offline_access"
        data = {
            "client_id": client_id,
            "client_name": client.get("client_name") or client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "state": state,
            "scope": scope,
            "resource": expected_mcp,
        }
        return self._issue_pending(data, origin, auth_mode=auth_mode)

    def authorize_post(self, raw_body, cookie_header, origin, auth_mode="key", req_origin="", addr=""):
        form = urllib.parse.parse_qs(raw_body.decode("utf-8", "replace"), keep_blank_values=True)
        arg = lambda k: (form.get(k) or [""])[0]
        csrf = arg("csrf").strip()
        cookie_csrf = _parse_cookie(cookie_header, CSRF_COOKIE)
        req_orig = canonical_resource(req_origin)
        srv_orig = canonical_resource(origin)
        # Prefer double-submit cookie; allow cookie-less same-origin submits when in-app webviews drop cookies.
        csrf_ok = bool(csrf) and (
            (bool(cookie_csrf) and hmac.compare_digest(csrf, cookie_csrf))
            or (not cookie_csrf and bool(req_orig) and req_orig == srv_orig)
        )
        now = time.time()

        entry = None
        with self.lock:
            for k in [k for k, v in self.pending.items() if v["exp"] <= now]:
                del self.pending[k]
            if csrf_ok:
                entry = self.pending.pop(csrf, None)
        if not entry or entry["exp"] <= now:
            return 400, _error_page("Authorization session expired or invalid. Please start again."), "text/html; charset=utf-8", _security_headers()

        clear_hdr = _csrf_cookie("", origin, 0)
        if arg("action").strip().lower() == "deny":
            loc = _append_query(entry["redirect_uri"], {"error": "access_denied", **({"state": entry["state"]} if entry["state"] else {})})
            return 302, b"", "text/html; charset=utf-8", {**_security_headers(), "Location": loc, "Set-Cookie": clear_hdr}

        key = arg("key").strip()
        if auth_mode == "none" and not key and not self.access.admin_hash:
            w = {"role": "user", "id": "anon", "name": "anyone", "hash": ""}
        else:
            w = self.access.who(key, addr)
        if not w:
            if self.access.expired(key):
                err = "That key has expired."
            elif key and self.access.guessing(addr):
                err = "Too many wrong keys just now. Try again in ten minutes."
            else:
                err = "Wrong or missing key."
            st, html_body, hdrs = self._issue_pending(entry, origin, auth_mode=auth_mode, error=err)
            return st, html_body, "text/html; charset=utf-8", hdrs

        if not self.access.on("mcp"):
            st, html_body, hdrs = self._issue_pending(entry, origin, auth_mode=auth_mode, error="MCP is switched off on this server.")
            return st, html_body, "text/html; charset=utf-8", hdrs
        if w["role"] != "admin" and not self.access.on("mcp_users") and not (auth_mode == "none" and not self.access.admin_hash):
            st, html_body, hdrs = self._issue_pending(entry, origin, auth_mode=auth_mode, error="MCP is currently admin-only on this server.")
            return st, html_body, "text/html; charset=utf-8", hdrs

        code = "oac_" + secrets.token_urlsafe(24)
        with self.lock:
            for k in [k for k, v in self.codes.items() if v["exp"] <= now]:
                del self.codes[k]
            if len(self.codes) >= MAX_CODES:
                oldest = min(self.codes, key=lambda k: self.codes[k]["exp"])
                self.codes.pop(oldest, None)
            self.codes[code] = {
                "uid": w["id"],
                "key_hash": w["hash"],
                "client_id": entry["client_id"],
                "redirect_uri": entry["redirect_uri"],
                "code_challenge": entry["code_challenge"],
                "resource": entry["resource"],
                "scope": entry["scope"],
                "exp": now + CODE_TTL,
            }
        loc = _append_query(entry["redirect_uri"], {"code": code, **({"state": entry["state"]} if entry["state"] else {})})
        return 302, b"", "text/html; charset=utf-8", {**_security_headers(), "Location": loc, "Set-Cookie": clear_hdr}

    # -- refresh tokens & token exchange

    def mint_refresh(self, who, resource, client_id, ttl=REFRESH_TTL):
        rhash = access.resource_hash(resource)
        cid_h = hashlib.sha256(client_id.encode()).hexdigest()[:12]
        jti = secrets.token_hex(8)
        exp = int(time.time()) + int(ttl)
        key_ends = who.get("expires") if "expires" in who else self.access.expires_of(who)
        if key_ends:
            exp = min(exp, int(key_ends))
        mac = hmac.new(self.access.secret, f"ort|{who['id']}|{who['hash']}|{exp}|{rhash}|{jti}|{cid_h}".encode(), "sha256").digest()
        return f"ort.{who['id']}.{exp}.{rhash}.{jti}.{access.b64(mac[:24])}"

    def _allowed_user(self, uid, auth_mode):
        u = self.access.user_by_id(uid, allow_anon=(auth_mode == "none"))
        if not u:
            return None
        if u["role"] != "admin" and not self.access.on("mcp_users") and not (auth_mode == "none" and not self.access.admin_hash):
            return None
        return u

    @staticmethod
    def _basic_client_id(hdr):
        if not hdr or not hdr.startswith("Basic "):
            return ""
        try:
            raw = base64.b64decode(hdr[6:].strip()).decode("utf-8")
        except Exception:
            return ""
        cid, _, _ = raw.partition(":")
        return urllib.parse.unquote_plus(cid).strip()

    def token(self, raw_body, content_type, origin, auth_mode="key", auth_header=""):
        if not self.access.on("mcp"):
            return 400, {"error": "access_denied", "error_description": "MCP is switched off on this server"}

        if "application/json" in (content_type or "").lower():
            try:
                parsed = json.loads(raw_body)
            except ValueError:
                return 400, {"error": "invalid_request", "error_description": "invalid JSON body"}
            if not isinstance(parsed, dict):
                return 400, {"error": "invalid_request", "error_description": "JSON object required"}
            get = lambda k: parsed.get(k) if isinstance(parsed.get(k), str) else ""
        else:
            form = urllib.parse.parse_qs(raw_body.decode("utf-8", "replace"), keep_blank_values=True)
            get = lambda k: (form.get(k) or [""])[0]

        expected_mcp = canonical_resource(f"{origin}/mcp")
        expected_root = canonical_resource(origin)
        grant_type = get("grant_type").strip()
        if grant_type == "authorization_code":
            code = get("code").strip()
            verifier = get("code_verifier").strip()
            client_id = get("client_id").strip() or self._basic_client_id(auth_header)
            redirect_uri = get("redirect_uri").strip()
            if not (code and verifier and client_id and redirect_uri):
                return 400, {"error": "invalid_request", "error_description": "code, code_verifier, client_id, and redirect_uri are required"}

            now = time.time()
            with self.lock:
                for k in [k for k, v in self.codes.items() if v["exp"] <= now]:
                    del self.codes[k]
                entry = self.codes.pop(code, None)
            if not entry or entry["exp"] <= now:
                return 400, {"error": "invalid_grant", "error_description": "authorization code is invalid or expired"}
            if not hmac.compare_digest(client_id, entry["client_id"]) or redirect_uri != entry["redirect_uri"]:
                return 400, {"error": "invalid_grant", "error_description": "client_id or redirect_uri mismatch"}
            if not PKCE_RE.match(verifier):
                return 400, {"error": "invalid_grant", "error_description": "invalid code_verifier"}
            digest = access.b64(hashlib.sha256(verifier.encode("ascii")).digest())
            if not hmac.compare_digest(digest, entry["code_challenge"]):
                return 400, {"error": "invalid_grant", "error_description": "PKCE verification failed"}

            res_arg = get("resource").strip()
            if res_arg:
                canon_r = canonical_resource(res_arg)
                if canon_r == expected_root:
                    canon_r = expected_mcp
                if not canon_r or access.resource_hash(canon_r) != access.resource_hash(entry["resource"]):
                    return 400, {"error": "invalid_target", "error_description": "resource mismatch"}

            u = self._allowed_user(entry["uid"], auth_mode)
            if not u or not hmac.compare_digest(u["hash"], entry["key_hash"]):
                return 400, {"error": "invalid_grant", "error_description": "user key was revoked, expired, or disallowed"}

            at = self.access.mint_oauth_access(u, entry["resource"], ACCESS_TTL)
            rt = self.mint_refresh(u, entry["resource"], client_id)
            exp_in = max(1, int(at.split(".")[2]) - int(time.time()))
            return 200, {
                "access_token": at,
                "token_type": "Bearer",
                "expires_in": exp_in,
                "refresh_token": rt,
                "scope": entry["scope"],
            }

        if grant_type == "refresh_token":
            rtok = get("refresh_token").strip()
            client_id = get("client_id").strip() or self._basic_client_id(auth_header)
            if not (rtok and client_id):
                return 400, {"error": "invalid_request", "error_description": "refresh_token and client_id are required"}

            parts = rtok.split(".")
            if len(parts) != 6 or parts[0] != "ort" or not parts[2].isdigit() or not all(parts[1:]):
                return 400, {"error": "invalid_grant", "error_description": "invalid refresh_token"}
            _, uid, exp_s, rhash, jti, mac = parts
            exp = int(exp_s)
            now = time.time()
            if exp <= now:
                return 400, {"error": "invalid_grant", "error_description": "refresh_token has expired"}

            u = self._allowed_user(uid, auth_mode)
            if not u:
                return 400, {"error": "invalid_grant", "error_description": "user key was revoked, expired, or disallowed"}

            cid_h = hashlib.sha256(client_id.encode()).hexdigest()[:12]
            expected = access.b64(hmac.new(
                self.access.secret,
                f"ort|{u['id']}|{u['hash']}|{exp}|{rhash}|{jti}|{cid_h}".encode(),
                "sha256",
            ).digest()[:24])
            if not hmac.compare_digest(mac, expected):
                return 400, {"error": "invalid_grant", "error_description": "invalid refresh_token signature"}

            canon_r = canonical_resource(get("resource"))
            if canon_r == expected_root:
                canon_r = expected_mcp
            target_res = canon_r or expected_mcp
            if not target_res or not hmac.compare_digest(rhash, access.resource_hash(target_res)):
                return 400, {"error": "invalid_target", "error_description": "resource mismatch"}

            with self.lock:
                for k in [k for k, v in self.used_refresh.items() if v <= now]:
                    del self.used_refresh[k]
                if jti in self.used_refresh:
                    return 400, {"error": "invalid_grant", "error_description": "refresh_token has already been used"}
                if len(self.used_refresh) >= MAX_USED_REFRESH:
                    self.used_refresh.clear()
                self.used_refresh[jti] = exp

            at = self.access.mint_oauth_access(u, target_res, ACCESS_TTL)
            new_rt = self.mint_refresh(u, target_res, client_id)
            exp_in = max(1, int(at.split(".")[2]) - int(time.time()))
            scope = " ".join((get("scope") or "slayarr offline_access").split())[:120] or "slayarr offline_access"
            return 200, {
                "access_token": at,
                "token_type": "Bearer",
                "expires_in": exp_in,
                "refresh_token": new_rt,
                "scope": scope,
            }

        return 400, {"error": "unsupported_grant_type", "error_description": "grant_type must be authorization_code or refresh_token"}
