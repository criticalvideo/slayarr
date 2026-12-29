"""Who is calling, named user keys, play passes and feature switches.

Roles:
  admin   ADMIN_KEY (only the server owner; unlocks /users, /admin, /sessions)
  user    APP_KEY (the shared key, kept for existing devices), a named key the admin made
          (/users add mom), or a BASIC_AUTH login
  guest   anything else

Files in DATA_DIR:
  users.json     {"users": {"mom": {"id": "u1a2b3c4", "hash": sha256(key), "created": ts[, "expires": ts]}}}
                 (keys themselves are never stored: they're shown once, when made; a key with
                 expires stops working then, and is dropped a week later)
  settings.json  {"flags": {"kalshi": false}}: the admin's switches (missing = on), and "area":
                 what setup asked (langs, market), over the .env's
  owner.json     {"hash": sha256(key)}: the owner's key when it was made by claiming a new server
                 (no ADMIN_KEY in .env). Delete it and the server is nobody's again
  link_secret    32 random bytes that sign play passes (delete it to cut off every link)

Play passes ("<id>.<mac>", or "<id>.<expires>.<mac>" for a link that runs out) ride on play
links instead of a key: they name the key that made the link and stop working when that key is
revoked, reset, changed or runs out.

Feature switches: FEATURE_<NAME>=0 in .env turns one off for good; otherwise the admin can
switch it off and on for everyone.

Debug logging: DEBUG_LOG=1 in .env has the indexer (and remux, cast) keep the play-by-play
lines; /admin/debug turns them on for a while (12 h by default) or off without a restart. The
override lives in memory only, so a restart goes back to what .env says.

Stdlib only.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse

FLAGS = {
    "kalshi": "shows a win percentage graph of the Kalshi market",
    "server_audio": "clear voice, night mode, louder and EQ, done on the server so they work on TVs and phones too",
    "catchup": "rewind channels your provider keeps an archive of",
    "list": "save things for later, on the LIST tab",
    "together": "send links to create in-sync watch parties with friends",
    "skips": "buttons to skip them in episodes",
    "skips_listen": "when nobody has marked an episode's intro. Uses a spare provider connection, up to 20 episodes a day",
    "mcp": "Claude, ChatGPT and Grok can search, share links and control TVs",
    "mcp_users": "off: only the owner",
    "loading_card": "shows right away, instead of up to 20 seconds of waiting",
    "autocast": "puts live games on a TV by itself",
    "dvr": "off: only the owner can record shows and games on the server",
}
DEFAULT_OFF = {"mcp_users"}
OWNERS = {"dvr"}  # the switch is for everyone else: the owner has these unless FEATURE_*=0
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
OFF = {"0", "false", "off", "no"}
TTL_RE = re.compile(r"^(\d{1,4})\s*(m|min|mins|h|hr|hrs|hours?|d|days?|w|weeks?)?$")
TTL_UNIT = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
MAX_TTL = 365 * 86400
KEEP_EXPIRED = 7 * 86400  # an expired key stays on /users this long, then it's dropped


def parse_ttl(s):
    """"90m", "12h", "3d", "2w" or a bare number of hours -> seconds; ValueError otherwise."""
    m = TTL_RE.match((s or "").strip().lower())
    if not m or int(m[1]) == 0:
        raise ValueError("a time like 90m, 12h, 3d or 2w")
    secs = int(m[1]) * TTL_UNIT[(m[2] or "h")[0]]
    if secs > MAX_TTL:
        raise ValueError("a year at most")
    return secs


def env_flag(environ, name):
    """FEATURE_<NAME>: on unless 0/false/off/no."""
    return environ.get("FEATURE_" + name.upper(), "1").strip().lower() not in OFF


GUESSES, GUESS_SECS = 10, 600
ANY = "any"  # pass_state: any title's pass will do
ALL_GUESSES = 200  # from everywhere together


def check_owner_key(key):
    """An owner's key is chosen by a person, and it's all that stands between the internet and the
    server's settings: long enough not to be guessed in the tries who() allows."""
    if len(key) < 8:
        raise ValueError("at least 8 characters")
    if len(key) > 200 or any(ord(c) < 32 for c in key):
        raise ValueError("a line of ordinary characters, 200 at most")
    if len(set(key.lower())) < 4 or key.lower() in ("password", "slayarr1", "12345678", "123456789", "qwertyui", "changeme"):
        raise ValueError("something harder to guess")


def new_code():
    """A setup code to read out of the log and type: "A1B2-C3D4"."""
    return "-".join(secrets.token_hex(2).upper() for _ in range(2))


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def resource_hash(resource):
    """Canonical 12-hex-char hash of an OAuth resource URI (lowercase scheme+host, no trailing slash)."""
    s = (resource or "").strip()
    if not s:
        return ""
    u = urllib.parse.urlsplit(s)
    if u.scheme not in ("http", "https") or not u.netloc:
        return ""
    canon = urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), u.path.rstrip("/"), "", ""))
    return hashlib.sha256(canon.encode()).hexdigest()[:12]


def atomic_write(path, obj):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def one_title(what):
    """What a share link's pass is for: a channel and its recent recording (catch-up) are one title."""
    kind, _, ident = what.partition("/")
    return f"{'live' if kind == 'catchup' else kind}/{ident}"


class Access:
    def __init__(self, data_dir, admin_key="", app_key="", basic=(), environ=None):
        environ = os.environ if environ is None else environ
        self.users_file = os.path.join(data_dir, "users.json")
        self.settings_file = os.path.join(data_dir, "settings.json")
        self.lock = threading.Lock()
        self.owner_file = os.path.join(data_dir, "owner.json")
        self.admin_hash = digest(admin_key) if admin_key else load(self.owner_file, {}).get("hash")
        self.env_admin = bool(admin_key)
        # Guessing: only so many keys it has never seen may be wrong in a while (who()).
        self.good, self.bad, self.misses = set(), {}, {}  # by (address, key's hash); misses: address -> times
        self.app_hash = digest(app_key) if app_key else None
        # BASIC_AUTH logins: "b-<user>" -> hash of "user:pass" (a changed password ends its passes)
        self.basic = {"b-" + login.split(":", 1)[0]: digest(login) for login in basic}
        self.env = {f: env_flag(environ, f) for f in FLAGS}
        # Debug logging: .env's DEBUG_LOG by default; set_debug() overrides it until a restart.
        self.debug_env = environ.get("DEBUG_LOG", "0").strip().lower() in ("1", "true", "on", "yes")
        self.debug_override = None  # None: .env's; True: on until debug_until; False: off
        self.debug_until = None     # epoch s, with debug_override True
        self.users = load(self.users_file, {}).get("users", {})
        saved = load(self.settings_file, {})
        self.overrides = saved.get("flags", {})
        self.area = saved.get("area", {})
        # For claiming a new server from outside its home network: printed in the log, and
        # replaced after a few wrong guesses.
        self.setup_code, self.wrong = new_code(), 0
        self.seen = {}  # id -> last request (memory only)
        secret_file = os.path.join(data_dir, "link_secret")
        try:
            with open(secret_file, "rb") as f:
                self.secret = f.read()
        except FileNotFoundError:
            self.secret = secrets.token_bytes(32)
            fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(self.secret)

    # -- a new server's owner

    def unowned(self):
        """A new server: no admin, no shared key, no named keys, no logins. Its first visitor from
        the home network becomes the owner (claim)."""
        return not (self.admin_hash or self.app_hash or self.users or self.basic)

    def claim(self, code=None, home=False, key=""):
        """Make the caller the owner -> the admin key (only its hash is kept): the one they chose,
        or one made here and shown this once.
        home: the caller is on the server's own network; anyone else needs the setup code."""
        key = (key or "").strip()
        if key:
            check_owner_key(key)
        with self.lock:
            if not self.unowned():
                raise PermissionError("this server already has an owner")
            typed = (code or "").strip().upper().replace("-", "").encode()
            if not home and not typed:
                raise LookupError("type the setup code from the server's log")
            if not home and not hmac.compare_digest(typed, self.setup_code.replace("-", "").encode()):
                self.wrong += 1
                if self.wrong >= 5:
                    self.setup_code, self.wrong = new_code(), 0
                    raise LookupError("too many wrong codes: there's a new one in the server's log")
                raise LookupError("that isn't the setup code in the server's log")
            key = key or secrets.token_urlsafe(24)
            self.admin_hash = digest(key)
            atomic_write(self.owner_file, {"hash": self.admin_hash, "claimed": int(time.time())})
        return key

    def set_owner_key(self, key):
        """A new owner's key, for one who lost theirs (the owner-key command on the server) or wants
        another (Settings). Not where ADMIN_KEY is set: that one is the key, and wins."""
        key = (key or "").strip()
        check_owner_key(key)
        if self.env_admin:
            raise PermissionError("the owner's key is ADMIN_KEY in the server's settings: change it there")
        with self.lock:
            self.admin_hash = digest(key)
            atomic_write(self.owner_file, {"hash": self.admin_hash, "claimed": int(time.time())})
            self.bad = {k: t for k, t in self.bad.items() if k[1] != self.admin_hash}  # typed wrong a minute ago, perhaps: it's right now

    # -- who

    def who(self, key, addr=""):
        """{role, id, name, hash} for a key, or None. Every candidate is compared, no early exit.
        addr: who's asking, for slowing down guesses."""
        if not key:
            return None
        if key.startswith(("oat.", "ort.")):
            return None  # OAuth tokens are checked by who_oauth(), never counted as raw-key guesses
        h = digest(key)
        # People choose their own keys now, so guessing has to be slow: GUESSES new wrong keys in
        # GUESS_SECS, and after that a key not seen before isn't looked at until they've passed.
        # Counted for each address on its own: a stranger's guesses don't keep anyone else out, and
        # a key in use elsewhere isn't let through for the one guessing (or they'd know it's right).
        # Keys already used from there carry on. A wrong key sent over and over counts once, and an
        # invite that ran out isn't a guess at all: phones left open on one ask all day, and enough
        # of them would otherwise keep a whole house out after a restart.
        now, at = time.time(), (addr, h)
        if at not in self.good and (at in self.bad or self.guessing(addr)):
            return None
        found = None
        if self.admin_hash and hmac.compare_digest(h, self.admin_hash):
            found = {"role": "admin", "id": "admin", "name": "admin", "hash": h}
        if self.app_hash and hmac.compare_digest(h, self.app_hash):
            found = found or {"role": "user", "id": "app", "name": "shared key", "hash": h}
        now = time.time()
        for name, u in list(self.users.items()):
            if hmac.compare_digest(h, u["hash"]) and u.get("expires", now + 1) > now:
                found = found or {"role": "user", "id": u["id"], "name": name, "hash": h}
        if found:
            self.seen[found["id"]] = int(time.time())
            if len(self.good) > 20000:
                self.good.clear()
            self.good.add(at)
        else:
            ran_out = any(hmac.compare_digest(h, u["hash"]) for u in list(self.users.values()))
            if at not in self.good and not ran_out:
                if len(self.misses) > 5000:
                    self.misses = {a: ts for a, ts in list(self.misses.items()) if now - ts[-1] < GUESS_SECS}
                self.misses.setdefault(addr, []).append(now)  # a new wrong key; one that was good and is gone isn't a guess
                if len(self.bad) > 5000:
                    self.bad.clear()
                self.bad[at] = now
            self.good.discard(at)
        return found

    def guessing(self, addr=""):
        """True while new keys from addr aren't being looked at (too many wrong ones just now)."""
        late = time.time() - GUESS_SECS
        if len([t for t in self.misses.get(addr, ())[-GUESSES:] if t > late]) >= GUESSES:
            return True
        # Behind some proxies an address is only what the caller wrote, so all of them together have a limit too.
        return sum(t > late for ts in list(self.misses.values()) for t in ts[-GUESSES:]) >= ALL_GUESSES

    def expired(self, key):
        """True for a named key that ran out (so the app can say so, not just "wrong key")."""
        h = digest(key or "")
        return any(hmac.compare_digest(h, u["hash"]) and u.get("expires", time.time() + 1) <= time.time()
                   for u in list(self.users.values()))

    def who_basic(self, login):
        """A BASIC_AUTH "user:pass" that is on the list -> a user."""
        uid = "b-" + login.split(":", 1)[0]
        h = digest(login)
        if uid in self.basic and hmac.compare_digest(h, self.basic[uid]):
            self.seen[uid] = int(time.time())
            return {"role": "user", "id": uid, "name": uid[2:], "hash": h}
        return None

    def name_of(self, uid):
        if uid == "admin":
            return "admin"
        if uid == "app":
            return "shared key"
        if uid.startswith("b-"):
            return uid[2:]
        return next((n for n, u in list(self.users.items()) if u["id"] == uid), uid)

    def user_by_id(self, uid, allow_anon=False):
        """Current active identity for uid ({role, id, name, hash, expires}), or None."""
        now = time.time()
        if uid == "admin" and self.admin_hash:
            return {"role": "admin", "id": "admin", "name": "admin", "hash": self.admin_hash, "expires": None}
        if uid == "app" and self.app_hash:
            return {"role": "user", "id": "app", "name": "shared key", "hash": self.app_hash, "expires": None}
        if uid.startswith("b-") and uid in self.basic:
            return {"role": "user", "id": uid, "name": uid[2:], "hash": self.basic[uid], "expires": None}
        if allow_anon and uid == "anon":
            return {"role": "user", "id": "anon", "name": "anyone", "hash": "", "expires": None}
        for name, u in list(self.users.items()):
            if u.get("id") == uid:
                if u.get("expires", now + 1) <= now:
                    return None
                return {"role": "user", "id": uid, "name": name, "hash": u["hash"], "expires": u.get("expires")}
        return None

    def mint_oauth_access(self, who, resource, ttl=3600):
        """Signed stateless access token: oat.<uid>.<exp>.<rhash>.<mac>."""
        rhash = resource_hash(resource)
        if not rhash:
            raise ValueError("valid resource URI is required")
        exp = int(time.time()) + int(ttl)
        key_ends = who.get("expires") if "expires" in who else self.expires_of(who)
        if key_ends:
            exp = min(exp, int(key_ends))
        mac = hmac.new(self.secret, f"oat|{who['id']}|{who['hash']}|{exp}|{rhash}".encode(), "sha256").digest()
        return f"oat.{who['id']}.{exp}.{rhash}.{b64(mac[:24])}"

    def who_oauth(self, token, resource=None, allow_anon=False):
        """Verify an oat. token (optionally bound to resource); returns {role, id, name, hash, oauth} or None."""
        parts = (token or "").split(".")
        if len(parts) != 5:
            return None
        prefix, uid, exp_s, rhash, mac = parts
        if prefix != "oat" or not uid or not exp_s.isdigit() or not rhash or not mac:
            return None
        exp = int(exp_s)
        if exp <= time.time():
            return None
        u = self.user_by_id(uid, allow_anon=allow_anon)
        if not u:
            return None
        if resource is not None:
            want_r = resource_hash(resource)
            if not want_r or not hmac.compare_digest(rhash, want_r):
                return None
        expected = b64(hmac.new(self.secret, f"oat|{u['id']}|{u['hash']}|{exp}|{rhash}".encode(), "sha256").digest()[:24])
        if not hmac.compare_digest(mac, expected):
            return None
        self.seen[u["id"]] = int(time.time())
        return {"role": u["role"], "id": u["id"], "name": u["name"], "hash": u["hash"], "oauth": True}

    # -- named keys (admin)

    def add(self, name, ttl=None):
        """A new key for name (ttl: seconds until it stops working, None = for good)."""
        name = (name or "").strip().lower()
        if not NAME_RE.match(name):
            raise ValueError("names are 1-32 letters, digits, - or _")
        with self.lock:
            self._prune()
            if name in self.users:
                raise ValueError(f"{name} already has a key (/users reset {name} makes a new one)")
            key = secrets.token_urlsafe(18)
            now = int(time.time())
            self.users[name] = {"id": "u" + secrets.token_hex(4), "hash": digest(key), "created": now}
            if ttl:
                self.users[name]["expires"] = now + int(ttl)
            self._save_users()
        return key  # the only time it is ever shown

    def guest(self, ttl):
        """A key for someone you don't need to name: guest-xxxx, running out after ttl seconds."""
        while True:
            name = "guest-" + secrets.token_hex(2)
            if name not in self.users:
                return name, self.add(name, ttl)

    def expires(self, name):
        return self.users.get(name, {}).get("expires")

    def expires_of(self, who):
        """When this caller's key runs out (epoch s), or None."""
        return next((u.get("expires") for u in list(self.users.values()) if u["id"] == who["id"]), None)

    def _prune(self):
        cut = time.time() - KEEP_EXPIRED
        for n in [n for n, u in self.users.items() if u.get("expires", cut + 1) < cut]:
            del self.users[n]

    def reset(self, name):
        with self.lock:
            if name not in self.users:
                raise KeyError(name)
            key = secrets.token_urlsafe(18)
            self.users[name]["hash"] = digest(key)  # the old key, its invites and its links stop working
            self._save_users()
        return key

    def revoke(self, name):
        with self.lock:
            if self.users.pop(name, None) is None:
                raise KeyError(name)
            self._save_users()

    def listing(self):
        return [{"name": n, "created": u["created"], "seen": self.seen.get(u["id"]), "expires": u.get("expires")}
                for n, u in sorted(self.users.items())]

    def _save_users(self):
        atomic_write(self.users_file, {"users": self.users})

    # -- play passes

    def play_pass(self, who, expires=None, only=None):
        """who's pass; expires (epoch s) makes one that stops working then. only ("movie/ID"): for a
        share link, one that plays that and nothing else: "uid.expires or 0.movie-ID.mac"."""
        if only:
            only, exp = one_title(only), int(expires or 0)
            mac = hmac.new(self.secret, f"play|{who['id']}|{who['hash']}|{exp}|{only}".encode(), "sha256").digest()
            return f"{who['id']}.{exp}.{only.replace('/', '-', 1)}.{b64(mac[:16])}"
        exp = f"|{int(expires)}" if expires else ""
        mac = hmac.new(self.secret, f"play|{who['id']}|{who['hash']}{exp}".encode(), "sha256").digest()
        return f"{who['id']}.{int(expires)}.{b64(mac[:16])}" if expires else f"{who['id']}.{b64(mac[:16])}"

    def pass_state(self, p, what=None):
        """(uid, "ok") for a good pass, else (None, "bad" | "expired"). what: the title it's shown for
        ("movie/ID"), or ANY where any good pass will do. A share link's is for one title, so asked
        without saying which, it's no good."""
        parts, only = (p or "").split("."), None
        if len(parts) == 4:
            only = parts.pop(2).replace("-", "/", 1)
            if what != ANY and (not what or one_title(what) != only):
                return None, "bad"
        if len(parts) == 2:
            (uid, mac), exp = parts, None
        elif len(parts) == 3:
            uid, exp, mac = parts
        else:
            return None, "bad"
        now = time.time()
        user = next((u for u in list(self.users.values()) if u["id"] == uid), None)
        h = {"admin": self.admin_hash, "app": self.app_hash}.get(uid) or self.basic.get(uid) or (user or {}).get("hash")
        if not h or not mac or (exp is not None and not exp.isdigit()):
            return None, "bad"
        good = self.play_pass({"id": uid, "hash": h}, int(exp) if exp else None, only).rsplit(".", 1)[1]
        if not hmac.compare_digest(mac, good):
            return None, "bad"
        if (exp and int(exp) and int(exp) <= now) or (user and user.get("expires", now + 1) <= now):
            return None, "expired"
        return uid, "ok"

    def check_pass(self, p, what=None):
        """The id of the key that made this pass, or None (bad, ran out, or that key is gone)."""
        return self.pass_state(p, what)[0]

    # -- feature switches

    def flags(self):
        return {f: self.env[f] and self.overrides.get(f, f not in DEFAULT_OFF) for f in FLAGS}

    def on(self, name):
        return self.flags()[name]

    def on_for(self, name, uid):
        """on(), for one key: the owner keeps what's in OWNERS."""
        return self.env[name] if uid == "admin" and name in OWNERS else self.on(name)

    def flag_detail(self):
        flags = self.flags()
        return {f: {"on": flags[f], "env": self.env[f], "about": FLAGS[f]} for f in FLAGS}

    def set_flag(self, name, on):
        if name not in FLAGS:
            raise KeyError(name)
        if on and not self.env[name]:
            raise PermissionError(f"FEATURE_{name.upper()}=0 in .env: turn it on there first")
        with self.lock:
            self.overrides[name] = bool(on)
            self._save_settings()

    def set_area(self, **changes):
        """What setup asked (langs, market): kept over the .env's."""
        with self.lock:
            self.area.update(changes)
            self._save_settings()

    # -- debug logging

    def set_debug(self, on, secs=None):
        """Debug logging on for secs (12 h by default, 24 h at most) or off until a restart."""
        with self.lock:
            if on:
                secs = min(max(int(secs or 12 * 3600), 60), 24 * 3600)
                self.debug_override, self.debug_until = True, int(time.time()) + secs
            else:
                self.debug_override, self.debug_until = False, None

    def debug_on(self):
        if self.debug_override is True:
            if time.time() < (self.debug_until or 0):
                return True
            with self.lock:  # ran out: back to .env's
                self.debug_override = self.debug_until = None
            return self.debug_env
        if self.debug_override is False:
            return False
        return self.debug_env

    def debug_state(self):
        on = self.debug_on()
        with self.lock:  # debug_on() may just have cleared it
            return {"on": on, "until": self.debug_until if self.debug_override is True else None, "env": self.debug_env}

    def _save_settings(self):
        atomic_write(self.settings_file, {"flags": self.overrides, "area": self.area})
