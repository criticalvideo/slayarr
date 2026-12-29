"""The server's sources: Xtream Codes playlists, Plex, Jellyfin and Emby, entered from the app by
the admin (Settings › Sources) and kept in DATA_DIR/sources.json, readable only by the server.
.env keeps the server's own settings; the first start after this was added copies any XTREAM*_,
PLEX_TOKEN, JELLYFIN*_ and EMBY*_ lines in once (they're ignored after that).

Each source: {id, kind, name, server, user, pass, token, who}. kind is xtream | plex | jellyfin |
emby; token is Plex's account token, or a Jellyfin / Emby sign-in (or API key); who is who that
sign-in is for. An Xtream Codes playlist can also have epgenius: an EPGenius list's link or the
list itself (epgenius.py), which can have the password in it too, and extra: additional logins
pooled under the same catalog ([{id, server, user, pass, kinds}]). Xtream Codes playlists are
numbered in their order here (the first is the main one).
What the page sees (public) never has a password, token or provider link in it.

The sign-ins are the apps' (SourceOps.swift / .kt): Plex's link code, Jellyfin's Quick Connect, or
a username and password, done here so the token stays on the server. Stdlib only."""

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request

KINDS = ("xtream", "plex", "jellyfin", "emby")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


class Failure(Exception):
    """Something to tell the admin, in plain words."""


def from_env(env):
    """The sources .env used to hold, for the one-time copy."""
    out = []
    for n in ["", "2", "3", "4", "5"]:
        e = f"XTREAM{n}_"
        if env.get(e + "URL") and env.get(e + "USER"):
            out.append({"kind": "xtream", "name": env.get(e + "NAME") or ("Main" if not n else f"Playlist {n}"),
                        "server": env[e + "URL"].rstrip("/"), "user": env[e + "USER"], "pass": env.get(e + "PASS", "")})
    if env.get("PLEX_TOKEN"):
        out.append({"kind": "plex", "name": "Plex", "token": env["PLEX_TOKEN"]})
    for kind in ("JELLYFIN", "EMBY"):
        for n in ["", "2", "3", "4", "5"]:
            e = f"{kind}{n}_"
            if env.get(e + "URL") and env.get(e + "KEY"):
                out.append({"kind": kind.lower(), "name": env.get(e + "NAME") or kind.title(), "server": env[e + "URL"].rstrip("/"),
                            "token": env[e + "KEY"]})
    for s in out:
        s["id"] = new_id()
    return out


def new_id():
    return secrets.token_hex(4)


def load(path, env):
    """The saved list; the first time, .env's lines, saved."""
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        got = from_env(env)
        save(path, got)
        return got


def save(path, sources):
    """Written whole, then moved into place, and only the server can read it (it holds passwords)."""
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(sources, f, indent=1)
    os.replace(tmp, path)


def public(sources):
    """For the page: no password, token or provider link."""
    return [{"n": s["id"], "kind": s["kind"], "name": s.get("name") or s["kind"].title(),
             "server": "" if s["kind"] == "plex" else s.get("server", ""),
             "user": s.get("user", "") if s["kind"] == "xtream" else s.get("who", ""),
             **({"epgenius": True} if s.get("epgenius") else {}),
             **({"extra": [{"id": x["id"], "server": x.get("server", ""), "user": x.get("user", ""),
                            "kinds": list(x.get("kinds") or ["live", "movie", "series"])}
                           for x in s["extra"]]} if s.get("extra") else {})}
            for s in sources]


def address(s):
    s = (s or "").strip().rstrip("/")
    return s if not s or "://" in s else "http://" + s


def parse_link(link):
    """An Xtream Codes link (get.php, player_api.php, xmltv.php, or a stream address) -> (server, user, pass)."""
    u = urllib.parse.urlsplit((link or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    server = f"{u.scheme}://{u.netloc.rsplit('@', 1)[-1]}"
    q = {k.lower(): v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    if q.get("username") and q.get("password"):
        if parts and parts[-1].endswith(".php"):
            server += "".join("/" + p for p in parts[:-1])  # a panel under a path keeps it
        return server, q["username"], q["password"]
    if len(parts) >= 4 and parts[0] in ("live", "movie", "series", "timeshift"):
        return server, parts[1], parts[2]
    if len(parts) == 3:
        return server, parts[0], parts[1]
    return None


def _call(url, method="GET", body=None, headers=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, method=method, headers={"Accept": "application/json", "User-Agent": UA, **(headers or {})})
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise Failure("wrong username or password" if e.code == 401 else f"it answered {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Failure("that server didn't answer: check the address") from None
    try:
        return json.loads(text) if text.strip() else {}
    except ValueError:
        return {}


def check_xtream(server, user, pw):
    """The panel answers user_info.auth = 1 for a good login."""
    j = _call(f"{server}/player_api.php?" + urllib.parse.urlencode({"username": user, "password": pw}))
    ui = (j or {}).get("user_info") or {}
    if str(ui.get("auth")) != "1":
        raise Failure("wrong username or password (the provider said no)")
    return ui


# Plex and Jellyfin / Emby want to know which device this is: the server, under one id it keeps.
def device(data_dir):
    path = os.path.join(data_dir, "device_id")
    try:
        with open(path) as f:
            return f.read().strip()
    except FileNotFoundError:
        d = secrets.token_hex(12)
        with open(path, "w") as f:
            f.write(d)
        return d


def plex_headers(dev):
    return {"X-Plex-Product": "slayarr", "X-Plex-Client-Identifier": dev}


def plex_code(dev):
    j = _call("https://plex.tv/api/v2/pins", "POST", None, plex_headers(dev))
    if not j.get("id") or not j.get("code"):
        raise Failure("plex.tv didn't give a code")
    link = f"https://app.plex.tv/auth#?clientID={dev}&code={j['code']}&context%5Bdevice%5D%5Bproduct%5D=slayarr"
    return j["id"], j["code"], link


def plex_token(dev, pin):
    try:
        return _call(f"https://plex.tv/api/v2/pins/{int(pin)}", headers=plex_headers(dev)).get("authToken") or None
    except Failure:
        return None


def check_plex(token):
    _call("https://plex.tv/api/v2/user", headers={"X-Plex-Token": token, "X-Plex-Client-Identifier": "slayarr"})


def mb_headers(dev):
    v = f'MediaBrowser Client="slayarr", Device="slayarr server", DeviceId="{dev}", Version="1.0"'
    return {"Authorization": v, "X-Emby-Authorization": v}


def quick_start(dev, server):
    try:
        j = _call(server + "/QuickConnect/Initiate", "POST", None, mb_headers(dev))
    except Failure:
        raise Failure("Quick Connect is off on that server, or it isn't Jellyfin") from None
    return j["Secret"], j["Code"]


def _login(j):
    if not j.get("AccessToken"):
        return None
    u = j.get("User") or {}
    return {"token": j["AccessToken"], "user": u.get("Id", ""), "who": u.get("Name", "")}


def quick_token(dev, server, secret):
    try:
        if not _call(server + "/QuickConnect/Connect?" + urllib.parse.urlencode({"Secret": secret}), headers=mb_headers(dev)).get("Authenticated"):
            return None
        return _login(_call(server + "/Users/AuthenticateWithQuickConnect", "POST", {"Secret": secret}, mb_headers(dev)))
    except Failure:
        return None


def password(dev, server, user, pw):
    got = _login(_call(server + "/Users/AuthenticateByName", "POST", {"Username": user, "Pw": pw}, mb_headers(dev)))
    if not got:
        raise Failure("wrong username or password")
    return got


def check_media(server, token):
    _call(f"{server}/System/Info?" + urllib.parse.urlencode({"api_key": token}))
