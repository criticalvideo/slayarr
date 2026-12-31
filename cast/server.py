#!/usr/bin/env python3
"""Cast from the server: plays a video on a Chromecast, an AirPlay TV or a Roku on the server's own
network, from any browser anywhere. The phone (or laptop) only picks the TV and holds the
remote; the server tells the TV what to play, the TV fetches it from the server over the home
network, and it keeps playing when the phone locks or leaves.

Optional: the server runs fine without it (COMPOSE_PROFILES=cast turns it on). The gateway sends
/cast/* here. It needs to be on the TVs' network: host networking on a Linux box finds them by
mDNS (a Roku by SSDP). Docker Desktop (Mac, Windows) runs containers in a machine of its own that
never hears those announcements, so where nothing answers them the server sweeps the home network
for TVs itself, carefully (see "when nothing answers mDNS" below). CAST_DEVICES can still list
addresses or a subnet to look at as well. How a TV reaches the gateway: this machine's own address,
or in Docker the one a page at home was opened at (learn_home), or CAST_BASE when that's set.

Endpoints (all GET, optionally prefixed with /cast; every one but /health needs a key, not a
guest's timed one: K below, as key=K or the X-Key header):
  /health                          {devices: N, casts: M} (no key): how many TVs it knows and how many
                                   it is casting to
  /devices?key=K[&fresh=1]         the TVs: [{id, name, kind: chromecast|airplay|roku, model, state, title}];
                                   fresh=1 looks again first (a second or two; helpers in other houses
                                   are told to, and what they find is in the list the next time)
                                   a TV with a cast (below) also has cast: its status
                                   each also has: mac (for waking it: found, or given by /device_mac) or
                                   null; asleep: one we know that the last look didn't find; source
                                   (auto|manual), game_id and cast_id of its cast, or null; last_end: how its last
                                   cast ended, until the next one starts: {reason: user_stopped (here or at
                                   the TV)|ended|replaced|error|asleep (left paused too long), source,
                                   game_id, ref, at}, or null
                                   full: [{s, max, tvs: [{id, name, title}]}], the playlists whose every
                                   connection the casts are using (a provider allows so many streams at
                                   once): a play from one of these cuts a TV off, or isn't let in
  /room?key=K&kind=live|movie|episode|catchup&id=ID[&v=N]
                                   would playing this take a connection from a playlist the casts fill?
                                   {full: false}, or {full: true, s, max, tvs} as above. The page asks
                                   before it plays, so it can offer to stop a TV first
  POST /play?key=K&device=ID       a cast: the body is JSON {items: [{src, title, live, ref, skips, sub}], t}. The
                                   server plays items[0] from t on the TV and, when it ends, the next,
                                   with no phone around: a queue, a show's next episodes. src is a play
                                   link on this site (/idx/play/...), or the scoreboard's live HLS
                                   (/remux/ticker/<rule>/<token>/index.m3u8, played straight from us
                                   with no converter session); the server asks the converter for
                                   what the TV takes (its HLS for AirPlay and a Roku, its MP4 stream
                                   for a Chromecast). ref is the page's own note of what the item is, handed
                                   back as it came. skips ("SHOW/EPISODE", the indexer's /skips path, sent
                                   when the person has Skip intros and credits on): the server jumps the
                                   intro and recap as the players do, and at the credits starts the next.
                                   sub (the number of a text subtitle track, as the converter counts them:
                                   the one picked in the player): an AirPlay TV shows it on a movie or an
                                   episode (the playlist it's handed has that track turned on).
                                   Waits until the TV has it (or says no): the status
                                   Auto Cast (the indexer's) asks for more, all optional:
                                   source=auto&game_id=ID  kept with the cast, for /status and last_end
                                   cast_id=ID  the caller's own name for it ([A-Za-z0-9_-], 32 at most; anything
                                   else is dropped), in /status and /devices
                                   if_idle=1  only if nobody's using the TV (any of its lines): else 409 {busy: true, reason:
                                   slayarr_casting, title} or {busy: true, reason: external_app, app}
                                   replace_autocast=1  with if_idle: a cast that's source=auto may be replaced
                                   replace_cast_id=ID  with that: only if it's this one (or has no cast_id)
                                   wake=1  a TV that's asleep or off is woken first (Wake-on-LAN when its mac
                                   is known, a Roku's own PowerOn too), up to 12 s
                                   muted=1  for trying it: a Chromecast is muted before anything starts; 409
                                   {error: "fixed volume"} on one that can't be, and other TVs are refused
                                   volume=0..100  best-effort TV volume before it starts (a Chromecast's
                                   SET_VOLUME, then a Roku's/AirPlay's own volume control): skipped on a
                                   fixed-volume TV or one that can't set it; 400 {error: "volume must be
                                   0-100"} for anything else. Never stops a play
                                   409 without busy is a TV that couldn't be asked; 200 with state error is
                                   one that didn't play it
  POST /device_mac?key=K&device=ID the body is JSON {mac: "AA:BB:CC:DD:EE:FF"}: what to wake that TV by,
                                   whatever a look finds ("" forgets it): {id, mac}
  /play?key=K&device=ID&url=URL[&type=MIME][&live=1][&t=SEC][&title=..][&fmp4=1]
                                   one URL, as it is, from t (no cast kept: the page that asked is its
                                   remote). URLs on this site (/remux/, /idx/, /tv/) are given to the TV
                                   on the home network's address (CAST_BASE). Waits the same way
  /status?key=K&device=ID[&probe=1]
                                   {state: idle|loading|playing|paused|buffering|ended|error, time,
                                   duration, title, volume, muted, error}. A cast's adds {cast: true, i,
                                   n, next, ref, live, kind, name, done: [refs played to their end]}, and
                                   its time and duration are the video's own (a seek is v on that clock).
                                   Also mac, asleep, source, game_id, cast_id and last_end, as in /devices. probe=1
                                   asks the TV itself: busy, busy_reason (slayarr_casting|external_app),
                                   busy_app, standby, and volume as {level, muted, fixed} (a Chromecast's)
  /frame?key=K&device=ID&t=SEC     a small JPEG of what a cast is showing at second SEC of the video's
                                   clock (as /status gives it), for its remote; 204 when there's none to
                                   give, whatever the reason (never an error). From the converter, out
                                   of what it has already made for the TV
  /control?key=K&device=ID&op=play|pause|seek|stop|next|volume|mute[&v=VALUE][&cast_id=ID]
                                   seek: v seconds; volume: v 0..1 and mute: v 0|1 (a Chromecast, an
                                   AirPlay TV with a play queue, and a Roku TV; status has volume and
                                   muted for them);
                                   next: a cast's next item now.
                                   cast_id: only if that's the cast on it (/play's cast_id), else 409
  /railguns?key=OWNER[&id=ID&op=update|setup|name|restart|forget[&v=NAME]]
                                   the helpers ("railguns") heard from, for the owner: [{id, name, v (its
                                   program's version), online, heard, user (whose key it calls with), tvs,
                                   ops (the orders it takes), newest, setup}]. op tells one: update (look
                                   for a newer program now), setup (open its own Wi-Fi and set-up page),
                                   name (v: what its house is called), restart; forget drops it from the
                                   list. 400 says why not
  POST /helper?key=K&id=ID         a helper in another house calling in (helper.py): its TVs join /devices,
                                   named "TV (helper)", and the answer, held open until there is one, is
                                   what to do on them next (Chromecasts and AirPlay TVs). A TV there is handed the site's own address

Stdlib only. Chromecast: chromecast.py. AirPlay: airplay.py (and hap.py for AirPlay 2's pairing).
Roku: roku.py (Roku's own control port and the Media Assistant channel).
TVs in another house: helper.py.
"""

import base64
import concurrent.futures
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

import airplay
import chromecast
import helper
import roku

LISTEN = os.environ.get("LISTEN", "127.0.0.1:9195")
AUTH = os.environ.get("AUTH", "key").lower()
ACCESS_KEY = os.environ.get("ACCESS_KEY", "")
BASIC_AUTH = {u.strip() for u in os.environ.get("BASIC_AUTH", "").split(",") if ":" in u}
INDEXER_URL = os.environ.get("INDEXER_URL", "").rstrip("/")
# Addresses, host names or subnets (192.168.1.0/24) to look for TVs at, beside mDNS.
CAST_DEVICES = [x.strip() for x in os.environ.get("CAST_DEVICES", "").split(",") if x.strip()]
# How a TV reaches the gateway, e.g. http://192.168.1.10:8080. Default: this machine's address
# toward the TV and SITE_ADDRESS's port (when it's a port; a domain keeps the page's own URLs).
CAST_BASE = os.environ.get("CAST_BASE", "").rstrip("/")
SITE_ADDRESS = os.environ.get("SITE_ADDRESS", ":8080")
DATA_DIR = os.environ.get("DATA_DIR", "")  # where the TVs we know are kept (devices.json); "": only in memory
LOOK_EVERY = 60
SHUTDOWN_DRAIN = 5.0
OWN_PATHS = ("/remux/", "/idx/", "/tv/")
# The scoreboard's own live HLS: the rule and an opaque token, the playlist at a fixed name. No dots,
# no extra parts, no query: only these paths are handed to a TV in place of a provider stream.
TICKER_PATH = re.compile(r"/remux/ticker/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/index\.m3u8")


def log(*parts):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime())}.{int(time.time() * 1000) % 1000:03d}Z cast",
          scrub(" ".join(str(p) for p in parts)), flush=True)


# Anything that could carry a secret, out of a line before it's printed: query values that are keys
# or passes, a URL's own login, an Xtream stream path's login, and the headers a helper calls with.
_VALUE = r"[^&\s'\",){\]]"
_SECRETS = re.compile(r"(?i)(?P<d>^|[?&])(p|key|token|password|username|X-Plex-Token)=(?!\.\.\.)" + _VALUE + "+")
_USERINFO = re.compile(r"(?i)(?P<d>://)[^/\s@]+@")
_XTREAM = re.compile(r"(?i)(?P<d>/(?:live|movie|series|timeshift))/[^/\s]+/[^/\s]+/")
# A header's value to the end of what it can be ("Bearer abc.def.ghi" is all of it, "X-Key: a log after" just "a").
_HEADER = re.compile(r"(?i)\b(?P<d>X-Key|Authorization)\b(\s*[:=]\s*)(?!\.\.\.)[^\s,;]+(?:\s+(?![A-Za-z-]+\s*:)[^\s,;:]+)*")


def scrub(s):
    """A line with every secret in it masked: a value never reaches a log, whatever said it."""
    s = _SECRETS.sub(lambda m: m.group("d") + m.group(2) + "=…", s)
    s = _USERINFO.sub(lambda m: m.group("d") + "…@", s)
    s = _XTREAM.sub(lambda m: m.group("d") + "/…/…/", s)
    return _HEADER.sub(lambda m: m.group("d") + m.group(2) + "…", s)


# ---------------------------------------------------------------- debug logging, switched on any time
# Debug Logging Mode (the page's own switch, the indexer's /config): high-signal lines always, and
# with it on, where every player is against the clock. DEBUG_LOG starts the server one way or the
# other; the indexer's config is asked every 15 s beside it, so the switch works without a restart.
_DEBUG_ENV = os.environ.get("DEBUG_LOG", "0").strip().lower() in ("1", "true", "on", "yes")
_debug = {"on": _DEBUG_ENV, "until": 0.0, "checked": 0.0}


def debug_on():
    """On now: the indexer's switch (true, or until debug_until). Asked, it's that; never asked
    (or not heard from), DEBUG_LOG, and a timed one runs out by itself."""
    on, until, checked = _debug["on"], _debug["until"], _debug["checked"]
    if not checked:
        return _DEBUG_ENV
    if on and until and time.time() > until:
        return False
    return on


def answered(cfg):
    """The indexer's answer about debug logging ({debug, debug_until}, or none: it stopped answering):
    on from it, or DEBUG_LOG. A timed one runs out by itself, so nothing stays on after it stops."""
    if "debug" not in cfg:
        return bool(cfg)
    until = 0.0
    try:
        until = float(cfg.get("debug_until") or 0)
    except (TypeError, ValueError):
        pass
    on = cfg.get("debug") in (True, 1, "1", "true", "on") or bool(until) and time.time() < until
    now = debug_on()
    _debug.update(on=bool(on), until=until, checked=time.time())
    if debug_on() != now:
        log(f"debug logging {'on' if debug_on() else 'off'}")
    return True  # whether anyone answered


def confthe():
    """The indexer's debug switch, asked every 15 s in the background: never in the way of an answer."""
    there = True
    while True:
        tried = time.time()
        try:
            cfg = ask(f"{INDEXER_URL}/config", 2, False) if INDEXER_URL else {}
        except ValueError:
            cfg = {}  # nobody to ask: DEBUG_LOG, and a switch that was due to run out, does
        if answered(cfg) != there:  # it answers again, or has stopped
            there = not there
            log(f"the indexer {'answers again' if there else 'is not answering'}: debug logging {'on' if debug_on() else 'off'}")
        time.sleep(max(5, 15 - (time.time() - tried)))


def dlog(*parts):
    """A debug line: only while the switch is on."""
    if debug_on():
        log("D", *parts)


chromecast.dlog = dlog  # for the parts that aren't this file's (helper.py's timings of a board's orders)


def redact(url):
    s = urlsplit(url)
    return urlunsplit((s.scheme, s.netloc, s.path, "…" if s.query else "", ""))


# ---------------------------------------------------------------- finding TVs: mDNS

TYPES = ("_googlecast._tcp.local", "_airplay._tcp.local")


def _qname(name):
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"


def _query(*questions):
    """A DNS query: (name, type) pairs."""
    return struct.pack(">6H", 0, 0, len(questions), 0, 0, 0) + b"".join(_qname(n) + struct.pack(">HH", t, 1) for n, t in questions)


def _name(data, i):
    labels, end = [], None
    for _ in range(128):
        n = data[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 == 0xC0:
            end = end or i + 2
            i = ((n & 0x3F) << 8) | data[i + 1]
            continue
        labels.append(data[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    return ".".join(labels), end or i


def parse_dns(data):
    """[(name, type, value)] of a DNS message: PTR -> name, SRV -> (port, target), TXT -> {k: v}, A -> ip."""
    out = []
    try:
        qd, an, ns, ar = struct.unpack(">4H", data[4:12])
        i = 12
        for _ in range(qd):
            i = _name(data, i)[1] + 4
        for _ in range(an + ns + ar):
            name, i = _name(data, i)
            t, _, _, n = struct.unpack(">HHIH", data[i:i + 10])
            i += 10
            rd, at = data[i:i + n], i
            i += n
            if t == 12:
                out.append((name, t, _name(data, at)[0]))
            elif t == 33:
                out.append((name, t, (struct.unpack(">H", rd[4:6])[0], _name(data, at + 6)[0])))
            elif t == 16:
                txt, j = {}, 0
                while j < len(rd):
                    k, _, v = rd[j + 1:j + 1 + rd[j]].decode("utf-8", "replace").partition("=")
                    txt[k.lower()] = v
                    j += 1 + rd[j]
                out.append((name, t, txt))
            elif t == 1 and n == 4:
                out.append((name, t, socket.inet_ntoa(rd)))
    except (IndexError, struct.error):
        pass
    return out


def mdns(timeout=1.5):
    """Ask the network who casts. A query from a port other than 5353 gets its answers sent
    straight back (RFC 6762's "legacy unicast"), so nothing else here needs that port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    s.settimeout(0.25)
    recs = {}  # (lowercased name, type) -> value; PTRs collected apart

    ptrs = set()

    def listen(until):
        while time.time() < until:
            try:
                data, _ = s.recvfrom(9000)
            except (socket.timeout, OSError):
                continue
            for name, t, v in parse_dns(data):
                if t == 12:
                    ptrs.add((name.lower(), v))
                else:
                    recs[(name.lower(), t)] = v
    try:
        q = _query(*((t, 12) for t in TYPES))
        for _ in range(2):
            s.sendto(q, ("224.0.0.251", 5353))
            listen(time.time() + timeout / 2)
        missing = [(inst, t) for _, inst in ptrs for t in (33, 16) if (inst.lower(), t) not in recs]
        missing += [(recs[(inst.lower(), 33)][1], 1) for _, inst in ptrs
                    if (inst.lower(), 33) in recs and (recs[(inst.lower(), 33)][1].lower(), 1) not in recs]
        if missing:
            s.sendto(_query(*missing[:30]), ("224.0.0.251", 5353))
            listen(time.time() + 0.7)
    except OSError as e:
        log("mdns:", e)
    finally:
        s.close()
    found = []
    for svc, inst in ptrs:
        srv, txt = recs.get((inst.lower(), 33)), recs.get((inst.lower(), 16), {})
        ip = srv and recs.get((srv[1].lower(), 1))
        if not ip:
            continue
        label = inst[:-len(svc) - 1] if inst.lower().endswith("." + svc) else inst.split(".")[0]
        if svc.startswith("_googlecast"):
            found.append(cast_device(ip, srv[0], txt.get("fn") or label, txt.get("md", ""), txt.get("id", "")))
        else:
            d = airplay_device(ip, srv[0], label, txt.get("model", ""), txt.get("deviceid", ""), airplay.features_of(txt.get("features", "0")))
            if d:
                found.append(d)
    return found


def cast_device(ip, port, name, model, uid, mac=""):
    return {"id": "c" + hashlib.sha1((uid.replace("-", "").lower() or name).encode()).hexdigest()[:10],
            "kind": "chromecast", "name": name, "model": model, "host": ip, "port": port, "mac": mac_of(mac)}


def airplay_device(ip, port, name, model, uid, features):
    if not features & (airplay.FEATURE_VIDEO | airplay.FEATURE_HLS):
        return None  # speakers (HomePods and such): no video
    return {"id": "a" + hashlib.sha1((uid.upper() or name).encode()).hexdigest()[:10],
            "kind": "airplay", "name": name, "model": model, "host": ip, "port": port, "features": features,
            "mac": mac_of(uid)}


def roku_device(d):
    return {"id": "r" + hashlib.sha1(d["uid"].encode()).hexdigest()[:10], "kind": "roku", "name": d["name"],
            "model": d["model"], "host": d["host"], "port": roku.PORT, "mac": mac_of(d.get("mac"))}


def rokus():
    """The Rokus found by SSDP that we can cast to (roku.py: Permissive, with Media Assistant)."""
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return [roku_device(d) for d in pool.map(roku.device, roku.find()) if d]


# ---------------------------------------------------------------- finding TVs: listed addresses

def _open(ip, port, timeout=1.0):
    try:
        socket.create_connection((ip, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def probe(ip):
    """What casts at this address: a Chromecast's name from its setup page (port 8008), an AirPlay
    receiver's from /info, a Roku's from its control port. Nothing that would show on the TV."""
    out = []
    if _open(ip, 8009):  # only what answers as a Chromecast: other things listen on 8009 too
        try:
            with urllib.request.urlopen(f"http://{ip}:8008/setup/eureka_info", timeout=2) as r:
                e = json.load(r)
            if e.get("name"):
                out.append(cast_device(ip, 8009, e["name"], "", e.get("ssdp_udn", ""), e.get("mac_address", "")))
        except (OSError, ValueError):
            pass
    if _open(ip, 7000):
        try:
            i = airplay.info(ip)
            d = airplay_device(ip, 7000, i.get("name") or ip, i.get("model", ""), i.get("deviceID", ""), airplay.features_of(i.get("features", 0)))
            if d:
                out.append(d)
        except (OSError, ValueError, airplay.AirPlayError):
            pass
    if _open(ip, roku.PORT):
        d = roku.device(ip)
        if d:
            out.append(roku_device(d))
    return out


def listed():
    ips = []
    for x in CAST_DEVICES:
        try:
            net = ipaddress.ip_network(x, strict=False)
            ips += [str(h) for h in list(net.hosts())[:1024]] if net.num_addresses > 1 else [str(net.network_address)]
        except ValueError:
            try:
                ips.append(socket.gethostbyname(x))
            except OSError:
                pass
    if not ips:
        return []
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        return [d for found in pool.map(probe, ips) for d in found]


# ---------------------------------------------------------------- finding TVs: when nothing answers mDNS
#
# Docker Desktop (Mac, Windows) runs containers inside a Linux machine of its own. Even with host
# networking, that's its network, not the house's Wi-Fi: the TVs' announcements (mDNS, SSDP) never
# reach it, the container's own address is the machine's (192.168.65.x), and every caller, a browser
# at home included, arrives as 127.0.0.1. What does get through is a connection to a TV's address.
# So where the announcements bring nothing, the server sweeps the home network itself, asking each
# address what probe() asks (the cast ports: 8009, 7000, 8060).
#
# A sweep every minute would look like a port scan to routers that watch for them (UniFi, Firewalla,
# eero Secure), so it's careful:
#   - Only ranges that are really here: a /24 is swept only if its usual router address answers
#     (ROUTERS; one connection each; an open port, since Docker Desktop answers "refused" for any
#     address on the Mac's own range, there or not, and a range that isn't here just times out).
#   - Rarely, and never twice within SWEEP_AFTER: when the server starts, when a TV it found stops
#     answering (a router reset gives TVs new addresses; so does a laptop going to sleep, hence the
#     wait), and when someone has asked for the TV list since the last one. A few times a day.
#   - In between, each minute's look asks again only the addresses it found TVs at, and keeps asking
#     one that's gone quiet for a day (KEEP_QUIET): a TV switched off, or one a sweep just missed,
#     is back within a minute of answering, not at the next sweep. Only a TV that answered since
#     the last sweep and then stops sets off a new one, so a TV left off doesn't, all night.
#   - Gently: SWEEP_AT_ONCE addresses at a time, and only from the background look, so nobody waits
#     on one. A TV that answered before and still answers isn't dropped because a sweep missed it.
# Measured from Docker Desktop on a Mac (2026-12-01): a /24 took 2 to 45 s. Its own networking is the
# limit, not the TVs or the router: sweeps run back to back made real TVs miss their second (one run
# found none of them) while the Mac itself reached them at once, and a few seconds' rest set it right.
# Spaced out, every sweep found every TV that was on. On Linux, where the announcements are heard,
# none of this runs.

ROUTERS = ("192.168.1.1", "192.168.0.1", "10.0.0.1", "10.0.1.1", "192.168.86.1", "192.168.68.1",
           "192.168.50.1", "192.168.4.1", "192.168.2.1", "192.168.8.1", "192.168.10.1", "10.1.10.1")
SWEEP_AFTER = 600  # at most one sweep in this long
SWEEP_AT_ONCE = 32
KEEP_QUIET = 86400  # how long an address a TV was at is still asked each minute after it goes quiet
SWEPT = {"at": 0.0, "asked": 0.0, "where": {}}  # the last sweep, the last ask, {address: when a TV last answered there}


def router_here(ip):
    for port in (53, 80, 443):  # DNS and the admin page: a router has one of them open
        try:
            socket.create_connection((ip, port), timeout=0.5).close()
            return True
        except OSError:
            pass
    return False


def home_ranges():
    """The /24s whose router answers: the only ones swept."""
    with concurrent.futures.ThreadPoolExecutor(len(ROUTERS)) as pool:
        here = list(pool.map(router_here, ROUTERS))
    return [str(ipaddress.ip_network(ip + "/24", strict=False)) for ip, up in zip(ROUTERS, here) if up]


def sweep():
    t, ranges = time.time(), home_ranges()
    ips = [str(h) for r in ranges for h in ipaddress.ip_network(r).hosts()]
    with concurrent.futures.ThreadPoolExecutor(SWEEP_AT_ONCE) as pool:
        found = [d for got in pool.map(probe, ips) for d in got]
    missed = [ip for ip in SWEPT["where"] if ip not in {d["host"] for d in found}]
    with concurrent.futures.ThreadPoolExecutor(16) as pool:  # missed but there all the same: kept
        found += [d for got in pool.map(probe, missed) for d in got]
    now = time.time()
    where = {ip: at for ip, at in SWEPT["where"].items() if now - at < KEEP_QUIET}  # quiet, still asked
    hosts = {d["host"] for d in found}
    where.update(dict.fromkeys(hosts, now))
    SWEPT.update(at=now, where=where)
    log(f"swept {', '.join(ranges) or 'nothing (no router answered)'} for TVs, as nothing answers mDNS here: "
        f"{len(hosts)} found in {now - t:.1f} s")
    return found


def swept(heard, may_sweep=True):
    """The TVs found without mDNS: a sweep when one is due (and may_sweep: only the background look
    sweeps), otherwise the addresses the last one found them at, asked again. Nothing where the
    announcements are heard (heard: what they brought)."""
    if heard:
        SWEPT["where"] = {}
        return []
    rested = time.time() - SWEPT["at"] > SWEEP_AFTER
    if may_sweep and (not SWEPT["at"] or rested and SWEPT["asked"] > SWEPT["at"]):
        return sweep()
    where = sorted(SWEPT["where"])
    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        got = list(pool.map(probe, where))
    now, gone = time.time(), False
    for ip, g in zip(where, got):
        if g:
            SWEPT["where"][ip] = now
        elif SWEPT["where"][ip] >= SWEPT["at"]:
            gone = True  # it answered since the last sweep and now doesn't
        elif now - SWEPT["where"][ip] > KEEP_QUIET:
            SWEPT["where"].pop(ip)
    if may_sweep and rested and gone:  # one has gone: the router may have moved it
        log("a TV found by the last sweep stopped answering: sweeping again")
        return sweep()
    return [d for g in got for d in g]


# ---------------------------------------------------------------- the TVs we know

DEVICES = {}   # id -> device; its mac is what wakes it, asleep: the last look didn't find it
SESSIONS = {}  # id -> chromecast.Session | airplay.Session | roku.Session
LOOKED = [0.0]
LOOK_LOCK = threading.Lock()

# The TVs we know are kept on disk, so one that's off is still there to be woken after a restart. Not
# a helper's: it says itself what it has.
KEPT = ("id", "kind", "name", "model", "host", "port", "features", "mac", "mac_given")
SAVE_LOCK = threading.Lock()
_saved = [""]  # what devices.json has


def load_devices():
    if not DATA_DIR:
        return
    try:
        with open(os.path.join(DATA_DIR, "devices.json"), encoding="utf-8") as f:
            kept = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        return log("couldn't read the TVs kept:", e)
    for d in kept if isinstance(kept, list) else []:
        if (isinstance(d, dict) and all(isinstance(d.get(k), str) for k in ("id", "name", "model", "host"))
                and d.get("kind") in ("chromecast", "airplay", "roku") and isinstance(d.get("port"), int)):
            DEVICES.setdefault(d["id"], {k: d[k] for k in KEPT if k in d} | {"asleep": True})


def save_devices():
    """Written when it has changed, whole or not at all. Nowhere to write: they're in memory, as before."""
    if not DATA_DIR:
        return
    with SAVE_LOCK:
        kept = [{k: d[k] for k in KEPT if k in d} for d in list(DEVICES.values()) if not d.get("helper")]
        text = json.dumps(sorted(kept, key=lambda d: d["id"]), indent=1)
        if text == _saved[0]:
            return
        _saved[0] = text  # also when it fails: said once, and tried again when something changes
        path = os.path.join(DATA_DIR, "devices.json")
        try:
            with open(path + ".new", "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(path + ".new", path)
        except OSError as e:
            log("couldn't keep the TVs:", e)


def look(may_sweep=False):
    """may_sweep: the background look, which nobody waits on (swept). A request that comes while a
    look is under way (it may be sweeping, which takes a while) doesn't wait: what's known will do."""
    if not LOOK_LOCK.acquire(blocking=may_sweep):
        return []
    try:
        return _look(may_sweep)
    finally:
        LOOK_LOCK.release()


def _look(may_sweep):
    with concurrent.futures.ThreadPoolExecutor(3) as pool:  # side by side: a fresh list waits on the slowest
        heard, mine = pool.submit(lambda: mdns() + rokus()), pool.submit(listed)
        heard = heard.result()
        found = heard + mine.result() + swept(heard, may_sweep)
    # A TV that takes more than one way (a Roku: its own and AirPlay; a Vizio: Chromecast and
    # AirPlay) has a line for each: which one to use is the person's pick, never ours.
    near = arp()
    for d in found:
        old = DEVICES.get(d["id"])
        if old and old.get("mac_given"):
            d.update(mac=old["mac"], mac_given=True)
        else:
            d["mac"] = d.get("mac") or old and old.get("mac") or near.get(d["host"])
        DEVICES[d["id"]] = d
        s = SESSIONS.get(d["id"])
        if s and (not old or old["host"] != d["host"]) and s.status().get("state") in ("idle", "error", "ended"):
            SESSIONS.pop(d["id"], None)  # it moved: a fresh session finds it at its new address
    seen = {d["id"] for d in found}
    for d in list(DEVICES.values()):
        if not d.get("helper"):
            d["asleep"] = d["id"] not in seen
    save_devices()
    LOOKED[0] = time.time()
    return found


def keep_looking():
    """Every minute: what TVs are here. A line only when that changes (an unchanged list is noise); that
    a look happened at all is for debug."""
    had = set()
    while True:
        try:
            look(may_sweep=True)
            names = {d["name"] for d in DEVICES.values()}
            if names != had:
                log(f"TVs: {', '.join('+' + x for x in sorted(names - had))}"
                    f"{', ' if names - had and had - names else ''}{', '.join('-' + x for x in sorted(had - names))}")
                had = names
            dlog(f"looked: {len(DEVICES)} TVs")
        except Exception as e:  # noqa: BLE001 - keep looking whatever happened
            log("look failed:", e)
        time.sleep(LOOK_EVERY)


def away():
    """The TVs helpers in other houses have (helper.py) join the ones here, and leave when their
    helper hasn't called for a while, unless something of ours is on them."""
    theirs = {d["id"]: d for d in helper.devices()}
    for i in [i for i, d in DEVICES.items() if d.get("helper") and i not in theirs and i not in CASTS]:
        DEVICES.pop(i, None)
        SESSIONS.pop(i, None)
    DEVICES.update(theirs)


# ---------------------------------------------------------------- waking a TV, and whether it's in use

ARP = "/proc/net/arp"  # Linux's own list of who's at which address
WAKE_FOR = 12.0  # how long a TV gets to answer after it's told to wake
OURS = ("Default Media Receiver", "Media Assistant")  # the players our casts run in, as the TVs call them
ON = ("loading", "playing", "paused", "buffering")


def mac_of(text):
    """"AA:BB:CC:DD:EE:FF" of anything that is one network card's address, or None."""
    s = str(text or "").strip().upper()
    if not re.fullmatch(r"([0-9A-F]{2}[:-]?){5}[0-9A-F]{2}", s):
        return None
    b = bytes.fromhex(re.sub("[:-]", "", s))
    return None if b[0] & 1 or not any(b) else ":".join(f"{x:02X}" for x in b)  # a group's address, or none


def arp():
    """{address: mac} of what this machine has talked to lately; {} where there's no such list."""
    try:
        with open(ARP, encoding="ascii", errors="replace") as f:
            rows = [ln.split() for ln in f.readlines()[1:]]
    except OSError:
        return {}
    return {r[0]: mac_of(r[3]) for r in rows if len(r) > 3 and mac_of(r[3])}


def magic_packet(mac):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


def wake_on_lan(mac, host):
    """To everyone on this network, and everyone on the TV's own range (a router may pass that on)."""
    to = ["255.255.255.255"]
    try:
        to.append(str(ipaddress.IPv4Network(host + "/24", strict=False).broadcast_address))
    except ValueError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for ip in to:
            try:
                s.sendto(magic_packet(mac), (ip, 9))
            except OSError as e:
                dlog(f"wake {ip}: {e}")


def wake(dev):
    """A TV that's asleep or off, on again if it can be: told each second until it answers, WAKE_FOR at
    most. The play that follows is what turns the screen on (a Chromecast's over HDMI)."""
    if dev.get("helper"):
        return  # not on this network
    # Known limit: a step's time is the longest silence it waits out, so a TV that trickles its answer can take it past WAKE_FOR.
    until, off, there, on = time.time() + WAKE_FOR, bool(dev.get("asleep")), False, False
    left = lambda most: max(0.01, min(most, until - time.time()))  # noqa: E731 - no step outlasts WAKE_FOR
    while not on and time.time() < until:
        there = _open(dev["host"], dev["port"], left(1.0))
        if there:
            try:  # a Roku can answer with its screen off; a Chromecast on standby is turned on by the play itself
                on = not probe_busy(dev, left(3.0))["standby"] or dev["kind"] != "roku"
                if not on:
                    roku.power_on(dev["host"], dev["port"], left(3.0))
            except (OSError, chromecast.CastError, roku.RokuError):
                pass  # just up, and not answering yet
        off = off or not on
        if off and dev.get("mac"):
            wake_on_lan(dev["mac"], dev["host"])
        if not on:
            time.sleep(max(0.0, min(1.0, until - time.time())))
    if there:
        dev["asleep"] = False
    if off:
        log(f"{dev['name']}: {'woken' if on else 'did not wake'}")


def probe_busy(dev, timeout=3.0):
    """What the TV itself says: {busy, app, standby, volume: {level, muted, fixed}}. A helper's TVs
    can't be asked: not busy, as far as we know."""
    ask_it = {"chromecast": chromecast.probe, "roku": roku.probe}.get(dev["kind"], airplay.probe)
    st = {} if dev.get("helper") else ask_it(dev["host"], dev["port"], timeout)
    return {"busy": False, "app": None, "standby": None, "volume": {"level": None, "muted": None, "fixed": None}} | st


def same_tv(a, b):
    """Two lines of one TV (a Vizio's Chromecast and AirPlay): one network card, or both found at one
    address by the last look (an address kept from before may be another TV's by now)."""
    if a["id"] == b["id"] or a.get("helper") or b.get("helper"):
        return False
    return bool(a.get("mac")) and a["mac"] == b.get("mac") or a["host"] == b["host"] and not a.get("asleep") and not b.get("asleep")


def casting(dev, replace=False, replace_id=""):
    """Why a play that asked for a free TV can't have this one, going by what we put on it (on any of
    its lines), or None. replace: an automatic cast on this very line may go (replace_id: only that
    one, where the cast has an id)."""
    for d in (dev, *(x for x in list(DEVICES.values()) if same_tv(x, dev))):
        c, s = CASTS.get(d["id"]), SESSIONS.get(d["id"])
        if c and d is dev and replace and c.source == "auto" and (not replace_id or not c.cast_id or c.cast_id == replace_id):
            continue
        st = c.status() if c else s.status() if s else {}
        urls = list(STARTING.get(d["id"], {}).values())
        if c or st.get("state") in ON or urls:
            return {"busy": True, "reason": "slayarr_casting", "title": urls and urls[-1] or st.get("title", "")}
    return None


def in_use(dev, replace=False, replace_id=""):
    """The same, and by what the TV says is on it."""
    why, c = casting(dev, replace, replace_id), CASTS.get(dev["id"])
    if why or c and not (c.asleep or c.gave):
        return why  # an automatic cast that may be replaced: it's our own player that's up
    p = probe_busy(dev)
    if p["busy"] and not (c and p["app"] in OURS):  # c: its TV left, or its channel stopped. Its player may still be up
        return {"busy": True, "reason": "external_app", "app": p["app"]}
    return None


def about(dev):
    """What /devices and /status say of a TV beside what's playing."""
    c = CASTS.get(dev["id"])
    return {"mac": dev.get("mac"), "asleep": bool(dev.get("asleep")) and not c, "source": c.source if c else None,
            "game_id": c.game_id if c else None, "cast_id": c.cast_id if c else None, "last_end": LAST_END.get(dev["id"])}


def session(dev):
    s = SESSIONS.get(dev["id"])
    if not s and dev.get("helper"):
        s = SESSIONS[dev["id"]] = helper.session(dev)
    if not s:
        s = SESSIONS[dev["id"]] = (chromecast.Session(dev["host"], dev["port"], dev["name"]) if dev["kind"] == "chromecast"
                                   else roku.Session(dev["host"], dev["name"]) if dev["kind"] == "roku"
                                   else airplay.Session(dev["host"], dev["port"], dev.get("features", 0), dev["name"]))
    return s


def base_for(dev):
    """How the TV reaches the gateway (see CAST_BASE). A TV in another house reaches it as the
    page did: no home address is any use to it."""
    if dev.get("helper"):
        return ""
    if CAST_BASE:
        return CAST_BASE
    m = re.fullmatch(r"(?:[\w.-]*:)?(\d+)|:(\d+)", SITE_ADDRESS.strip())
    if not m:
        return ""
    ip = own_address(dev["host"])
    if not ip or not same_net(ip, dev["host"]):
        # Not on the TV's network: in Docker's own, or on another one in the house. An address someone
        # opened slayarr at is known to work at home; the TV's own network's first, then the latest.
        homes = [h for h in HOMES if same_net(h, dev["host"])] or HOMES
        if homes:
            return f"http://{homes[0]}"
        if ip and in_docker(ip):
            raise NoWayHome("The TV can't reach slayarr yet. Open slayarr once at this server's address at home "
                            "(like http://192.168.1.50:8080, not localhost), then cast again.")
    return f"http://{ip}:{m[1] or m[2]}" if ip else ""


# In Docker the server only knows its address inside Docker (172.17.0.2), which no TV can reach. The
# address a signed-in page at home reached it at is one that works, so those are remembered, the
# latest first ("192.168.1.50:8080"), and kept on disk: the next cast may be asked for from outside.
HOMES = []
DOCKER_NETS = [ipaddress.ip_network(n) for n in ("172.16.0.0/12", "192.168.65.0/24")]  # Linux's, Docker Desktop's


class NoWayHome(ValueError):
    """No address of ours a TV could fetch from."""


def own_address(host):
    """This machine's (or container's) address on the way to host."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def same_net(a, b):
    """Whether two addresses (a port or not) share their first three numbers, as in one home network."""
    a, b = (x.partition(":")[0].split(".") for x in (a, b))
    return len(a) == 4 and a[:3] == b[:3]


def in_docker(ip):
    return os.path.exists("/.dockerenv") and any(ipaddress.ip_address(ip) in n for n in DOCKER_NETS)


def home_file():
    return os.path.join(DATA_DIR, "home.json")


def load_homes():
    try:
        with open(home_file(), encoding="utf-8") as f:
            HOMES[:] = [h for h in json.load(f) if isinstance(h, str) and home_host(h)][:4]
    except (OSError, ValueError, TypeError):
        pass  # none yet, or not readable: learned again the next time a page is opened at home


def home_host(host):
    """host if it's an address in a house (a private IPv4 address, a port or not), else ""."""
    m = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3})(?::\d{1,5})?", host or "")
    try:
        ip = ipaddress.ip_address(m[1]) if m else None
    except ValueError:
        return ""
    return host if ip and ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified) else ""


def learn_home(headers):
    """Remember where a page at home reached us. Only over plain http, as the TV will be told:
    browsers send Sec-Fetch-Site only to https (and localhost)."""
    h = home_host(headers.get("Host"))
    if not h or headers.get("Sec-Fetch-Site") or HOMES[:1] == [h]:
        return
    HOMES[:] = [h, *(x for x in HOMES if x != h)][:4]
    if DATA_DIR:
        try:
            with open(home_file() + ".new", "w", encoding="utf-8") as f:
                json.dump(HOMES, f)
            os.replace(home_file() + ".new", home_file())
        except OSError as e:
            log("couldn't keep the address at home:", e)


def for_tv(url, dev):
    """Our own URLs go to the TV on the home network's address; anything else as it is. So does
    a link of ours inside one (the sidecar's src=): the sidecar takes links on the site a request
    came in on without a key, and the TV has no key."""
    s = urlsplit(url)
    base = base_for(dev)
    if not base or not s.path.startswith(OWN_PATHS):
        return url

    def ours(v):
        u = urlsplit(v)
        return base + urlunsplit(("", "", u.path, u.query, "")) if u.netloc == s.netloc and u.path.startswith(OWN_PATHS) else v
    query = urlencode([(k, ours(v)) for k, v in parse_qsl(s.query, keep_blank_values=True)])
    return base + urlunsplit(("", "", s.path, query, ""))


# ---------------------------------------------------------------- keys

_known = {}  # sha256(key) -> (checked at, good?, role, name)


def whose(key, asker=""):
    """(good?, role, name) of a key, as the indexer sees it. Good: a named key or the admin key,
    not a guest's timed one (cached: a minute, 10 s if not). A guest can watch a share link, not
    take over the TV in the house. asker: who sent it, so the indexer counts wrong ones as theirs."""
    if not (INDEXER_URL and key):
        return False, "", ""
    h = (asker, hashlib.sha256(key.encode()).hexdigest())
    hit = _known.get(h)
    if hit and time.time() - hit[0] < (60 if hit[1] else 10):
        return hit[1:]
    good, role, name = False, "", ""
    try:
        req = urllib.request.Request(INDEXER_URL + "/config", headers={"X-Key": key, "X-Slayarr-For": asker})
        with urllib.request.urlopen(req, timeout=3) as r:
            c = json.load(r)
        good, role, name = "pass" in c and not c.get("expires"), str(c.get("role") or ""), str(c.get("user") or "")
    except Exception:  # noqa: BLE001
        pass
    if len(_known) > 500:
        _known.clear()
    _known[h] = (time.time(), good, role, name)
    return good, role, name


# ---------------------------------------------------------------- casts: a TV's list, played by the server

CASTS = {}  # device id -> Cast
CLAIM = threading.Lock()  # a TV changes hands under this: whether it's free and whose it is now, in one go. Never held over the network
STARTING = {}  # device id -> {a token of each GET /play that's putting one URL on it: its title} (those keep no cast)
LAST_END = {}  # device id -> how its last cast ended (Cast.ended), until the next one starts
WATCH_EVERY = 2.0
ASLEEP_FOR = 12 * 3600  # how long a cast whose TV left while paused waits for Play
PAUSED_FOR = ASLEEP_FOR  # how long a cast left continuously paused is ended as asleep
KEEP_EVERY = 180  # ping /remux/keep this often while paused
KEEP_MAX = 7200  # stop pinging after this long continuously paused (2 h)
HOLD_EVERY, HOLD_FOR = 5, 60  # a cast the converter couldn't take (hold): how often it's tried again, and how long
HOLDING, HELD = "The server is busy or restarting. Trying again.", "The server was busy or restarting. Play tries again."
GAVE_FOR = 600  # how long a channel the provider stopped sending waits for Play, its note on the remote
SNAPSHOT_IN = 2.0  # debug: how long after a rebuffer begins the converter is asked what it had
NO_HEVC = set()  # the Rokus that said they can't play HEVC: the converter makes them H.264


def marks_for(path, key):
    """An episode's intro, recap and credits from the indexer (/skips/SHOW/EPISODE), asked as the
    person who cast it: {intro: [a, b], recap, credits: [a, b or None], pending}."""
    req = urllib.request.Request(f"{INDEXER_URL}/skips/{path}", headers={"X-Key": key})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def takes(kind, ident, v=""):
    """The playlist a play link takes one of the provider's connections on, and how many that
    playlist allows at once: {s, max}, the indexer's /conn. {} when it takes none (Plex, Jellyfin,
    Emby) or the limit isn't known: then nothing here counts it."""
    if not INDEXER_URL or kind not in ("live", "movie", "episode", "catchup") or not re.fullmatch(r"[\w-]+", ident or ""):
        return {}
    try:
        with urllib.request.urlopen(f"{INDEXER_URL}/conn/{kind}/{ident}" + (f"?{urlencode({'v': v})}" if v else ""), timeout=3) as r:
            j = json.load(r)
        return {"s": int(j["s"]), "max": int(j["max"])} if j.get("max") else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def takes_link(src):
    u = urlsplit(src)
    m = re.fullmatch(r"/idx/play/(\w+)/([\w-]+)", u.path)
    return takes(m[1], m[2], dict(parse_qsl(u.query)).get("v", "")) if m else {}


def filled():
    """The playlists whose every connection the casts are using: [{s, max, tvs: [{id, name, title}]}].
    One more stream from one of these cuts a TV off or isn't let in (the provider decides which),
    so a page asks before it plays (/room). Only the casts are counted: they're what's known for
    sure, where the provider's own count is a minute old and has the asking phone's stream in it."""
    by = {}
    for c in list(CASTS.values()):
        if c.conn:
            by.setdefault(c.conn["s"], []).append(c)
    return [{"s": n, "max": cs[-1].conn["max"],
             "tvs": [{"id": c.dev["id"], "name": c.dev["name"], "title": str(c.items[c.i].get("title") or "")} for c in cs]}
            for n, cs in by.items() if len(cs) >= cs[-1].conn["max"]]


class Busy(ValueError):
    """The converter can't take it now but may in a moment: it's restarting, or its places are full."""


def ask(url, timeout=20, header=True):
    """The converter's answer (JSON), or ValueError with what it said (Busy: worth asking again). Asked under our own name:
    for a TV in another house the converter is reached the way the page was, and a server behind
    Cloudflare turns away Python's default one (403, its error 1010). header=False: a plain GET (the
    indexer's /config, which a name changes nothing for and a key is never sent to)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "slayarr"} if header else {}), timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            why = json.load(e).get("error")
        except Exception:  # noqa: BLE001
            why = None
        # A 502 with no word of the converter's is the gateway's: the converter behind it is down.
        kind = Busy if e.code in (429, 503) or e.code in (502, 504) and not why else ValueError
        raise kind(f"the converter said: {why or f'HTTP {e.code}'}") from None
    except (OSError, ValueError) as e:
        if isinstance(getattr(e, "reason", e), ConnectionError):  # refused or dropped, not slow: it's down
            raise Busy(f"couldn't reach the converter: {e}") from None
        raise ValueError(f"couldn't reach the converter: {e}") from None


class Cast:
    """What the server is playing on one TV: a list (the first, then what was queued or a show's next
    episodes), the one that's on, and what a remote needs to show it and seek in it. The TV's session
    (SESSIONS) only knows the one URL it was handed. This starts the next when one ends, so a queue or
    a show plays on with every phone asleep, and any page that asks can pick the remote up."""

    def __init__(self, dev, items, key="", source="manual", game_id=None, muted=False, cast_id=None, volume=None):
        self.dev, self.items, self.i = dev, items, 0
        self.source, self.game_id = source, game_id  # auto: Auto Cast put it on, for that game
        self.cast_id = cast_id  # what whoever put it on calls it, so it only ever replaces its own
        self.volume = None if muted else volume  # best-effort volume (0-100) before a non-muted start
        self.quiet = {"muted": True} if muted else ({"volume": volume} if volume is not None else {})  # a Chromecast, muted/volume before it starts
        self.key = key        # whose cast it is: the indexer is asked for skips as them (never logged)
        self.marks = {}       # the intro, recap and credits of the one that's on, once known
        self.skipped = set()  # the parts already jumped: once each, so going back to watch one works
        self.offset, self.reload, self.duration, self.sid, self.base = 0.0, False, 0.0, "", ""
        self.again = None     # a Roku's seek: the same playlist handed again, from there (seek_roku)
        self.played = self.starting = False
        self.since, self.want = 0.0, 0.0  # when the one that's on was started, and from where
        self.seen = {}   # the TV's last word while it played: how far it got
        self.done = []   # refs that played to their end, for a page to mark watched
        self.conn = {}   # the provider connection the one that's on takes: {s, max} (takes), or {}
        self.note = ""   # one that wouldn't start and was passed over, or why a channel stopped
        # When the converter gave up on a live channel the provider stopped sending (over: provider):
        # the TV shows its last card and the cast waits here, stopped, with the note, for Play or Stop.
        self.gave = 0.0
        # A TV left paused quits its player by itself (a Chromecast after about 20 minutes). That
        # isn't the end of the cast: it waits here, at `rest` on the video's clock, and Play starts
        # it again from there. asleep: when the TV left (0: it hasn't).
        # Also a cast the converter couldn't take (hold): tried again by itself until `until`.
        self.asleep, self.rest, self.length = 0.0, 0.0, 0.0
        self.until, self.tried = 0.0, 0.0
        self.paused_at, self.kept_at, self.keep_stopped = 0.0, 0.0, False  # pause keepalive (/remux/keep)
        self.retried = False  # whether the current item already used its once-only mid-playback restart
        self.lock = threading.RLock()
        # Debug Logging Mode (see dlog): a label for this cast's lines (never our sid's), and what it
        # has done: how long the words held, the rebuffers, the errors.
        self.label = uuid.uuid4().hex[:6]
        self.st, self.st_at, self.st_prev = "", 0.0, ""  # the TV's last word, since when, and the one before
        self.flaps, self.flapped = [], 0.0          # state changes in the last minute, and the last summary's time
        self.playing_s, self.rebuffers, self.rebuffer_s, self.longest, self.errors = 0.0, 0, 0.0, 0.0, 0
        self.buffer_from, self.rebuffer = 0.0, False  # when a buffering began (or just ended), and if it was one
        self.last_sample, self.samples = 0.0, []   # debug: when it last said where the TV was, and the last two

    def start(self, i, t=0.0, retry=False):
        """Item i on the TV from t seconds. Returns the status; state error if it wouldn't start, with
        busy when the converter couldn't take it now and the cast waits for it (hold)."""
        with self.lock:
            first = not self.since
            long = (self.duration or (self.seen.get("duration") or self.length or -self.offset) + self.offset) if i == self.i else 0.0
            self.starting, self.played, self.seen, self.since, self.want = True, False, {}, time.time(), t
            self.asleep = self.gave = self.until = 0.0
            self.retried = retry
            self.paused_at, self.kept_at, self.keep_stopped = 0.0, 0.0, False
            self.marks, self.skipped = {}, set()
            self.st, self.st_at, self.st_prev, self.rebuffer = "", 0.0, "", False
            try:
                st = self._start(i, t)
                if st.get("state") != "error" and self.dev["kind"] != "chromecast" and self.volume is not None:
                    try:  # best-effort, as for a Chromecast: a TV without volume still plays
                        session(self.dev).control("volume", self.volume / 100.0)
                    except Exception as e:  # noqa: BLE001
                        log(f"[{self.label}] {self.dev['name']}: volume {self.volume} skipped ({e})")
                if st.get("state") != "error" and CASTS.get(self.dev["id"]) is self:
                    LAST_END.pop(self.dev["id"], None)
                    if self.note in (HOLDING, HELD):
                        self.note = ""
                if st.get("state") != "error" and self.items[i].get("skips") and self.key:
                    threading.Thread(target=self._marks, args=(i, self.since), daemon=True).start()
                return st
            except Busy as e:
                if first or CASTS.get(self.dev["id"]) is not self:  # whoever is putting it on is told
                    return {"state": "error", "error": str(e)}
                self.hold(t, long, str(e))
                return {"state": "error", "error": HOLDING, "busy": True}
            except (ValueError, KeyError, OSError, airplay.AirPlayError, chromecast.CastError, roku.RokuError) as e:
                return {"state": "error", "error": str(e)}
            finally:
                self.starting = False

    def hold(self, t, long, why):
        """The converter is restarting or full. That isn't the end of the cast: it waits at t with all
        that's after it, as one the TV left while paused, and is tried again for a minute; then Play does."""
        now = time.time()
        self.asleep, self.rest, self.length = now, t, max(0.0, long - self.offset)
        self.until, self.tried, self.note = now + HOLD_FOR, now, HOLDING
        log(f"[{self.label}] {self.dev['name']}: {self.items[self.i].get('title')!r} waits at {t:.0f}s: {why}")
        self.free()

    def _still_ours(self):
        """Asked right before the TV is handed anything: getting it ready takes the converter a while, and
        what was cast there meanwhile keeps the TV."""
        if CASTS.get(self.dev["id"]) is not self:
            raise ValueError("something else was cast to it")

    def _start(self, i, t):
        self.free()
        self.i, item = i, self.items[i]
        # A new label for what's started now, and what's been done with the cast so far said first.
        self.label = uuid.uuid4().hex[:6]
        self.conn = takes_link(item["src"])
        src = urlsplit(item["src"])
        ticker = bool(TICKER_PATH.fullmatch(src.path))
        dvr = "/play/dvr/" in src.path
        if ticker:
            item["live"] = True  # the scoreboard is a live playlist, whatever the caller called it
        elif dvr:
            item["live"] = False  # a recording isn't a channel, whatever the page called it
        live, title = bool(item.get("live")), str(item.get("title") or "")[:120]
        # The converter and the TV are both reached on the home network's address when we know it.
        self.base = base = base_for(self.dev) or urlunsplit((src.scheme, src.netloc, "", "", ""))
        link = base + urlunsplit(("", "", src.path, src.query, ""))
        remux = lambda path, q: f"{base}/remux/{path}?{urlencode(q)}"  # noqa: E731
        s = session(self.dev)
        s.on_state = self._state
        s.dlog = dlog
        self.duration, self.again = 0.0, None
        if ticker:
            # The scoreboard is the converter's own live HLS: nothing to prepare (no hls/start, no
            # session of ours to stop), and the TV plays it straight from us.
            self.sid = ""
            self.offset, self.reload = 0.0, False
            url = base + src.path
            log(f"[{self.label}] cast to {self.dev['name']} ({self.dev['kind']}): {title!r} (scoreboard)")
            self._still_ours()
            if self.dev["kind"] == "chromecast":
                return s.play(url, "application/x-mpegurl", True, 0.0, title, **self.quiet)
            return s.play(url, 0.0, title)
        if self.dev["kind"] == "roku":
            return self._roku(s, i, t, link, remux, live, title)
        if self.dev["kind"] == "chromecast" and (dvr or (live and item.get("fill", True))):
            # A channel goes as the converter's live HLS, as a Roku gets it (MPEG-TS, H.264), so it gets
            # the card when the provider stops sending: its MP4 stream only froze, and a dead provider
            # was a frozen picture forever (onn, 2026-12-02). The Chromecast plays it as it does a Roku's.
            # A DVR recording is HLS too, played as a VOD from where it's asked (growing or finished).
            self.sid = "tv" + secrets.token_hex(5)
            self.offset, self.reload = 0.0, False
            q = {"src": link, "sid": self.sid, "tag": self.label, "audio": -1, "hevc": 0, "ts": 1, "fill": 1, "title": title, **({} if dvr else sound(item))}
            if dvr:
                q["t"] = f"{t:.3f}"
            r = ask(remux("hls/start", q), 75)
            self.sid = r.get("sid") or self.sid
            if dvr:
                self.duration = 0.0 if r.get("growing") else float(r.get("duration") or 0)
            log(f"[{self.label}] cast to {self.dev['name']} (chromecast): {title!r} "
                + (f"at {t:.0f}s" if dvr else "live") + f", {len(self.items) - i - 1} after it")
            self._still_ours()
            return s.play(f"{base}/remux/{r['playlist']}", "application/x-mpegurl",
                          False if dvr else True, t if dvr else 0.0, title, **self.quiet)
        if self.dev["kind"] == "chromecast":
            # The converter's MP4 stream, H.264, started where it's asked: a seek loads it again.
            self.sid = "cast" + secrets.token_hex(5)
            self.offset, self.reload = (0.0, False) if live else (t, True)
            # frames=1: the converter keeps what a picture of it needs as it goes by (frame, for a remote).
            url = remux("stream", {"src": link, "sid": self.sid, "tag": self.label, "t": f"{self.offset:.3f}", "audio": -1, "hevc": 0, "fmt": "mp4", "title": title, "frames": 1, **sound(item)})
            if not live:
                self._length(remux("probe", {"src": link, "hevc": 0}), needed=True)
            log(f"[{self.label}] cast to {self.dev['name']} (chromecast): {title!r} at {t:.0f}s, {len(self.items) - i - 1} after it")
            self._still_ours()
            return s.play(url, "video/mp4", live, 0.0, title, **self.quiet)
        # AirPlay takes only HLS. A movie with a keyframe index comes whole (vod): the TV starts at t
        # and seeks in it. Otherwise it's made from t on, and a seek starts it again.
        self.sid = "tv" + secrets.token_hex(5)
        q = {"src": link, "sid": self.sid, "tag": self.label, "audio": -1, "hevc": 1, "title": title, "fill": int(item.get("fill", True)), **({} if dvr else sound(item))}
        if not live:
            q["t"] = f"{t:.3f}"
        r = ask(remux("hls/start", q), 75)
        self.sid = r.get("sid") or self.sid
        vod = bool(r.get("vod"))
        if dvr:
            # Growing: leave duration to the TV, which updates it as the recording grows; finished: known.
            self.duration = 0.0 if r.get("growing") else float(r.get("duration") or 0)
        self.offset = 0.0 if vod or live else float(r.get("start") or t)
        self.reload = not vod and not live
        if self.reload:
            self._length(remux("probe", {"src": link, "hevc": 1}))
        # The subtitles picked in the player: nothing of ours draws on the TV, so the playlist it's
        # handed has that track turned on (the converter's index.m3u8?sub=). tv=1: a TV from another
        # maker than Apple (no /play: the play queue), which takes HDR behind such a playlist too.
        show = ""
        if vod and "sub" in item:
            show = "?" + urlencode({"sub": item["sub"], **({} if self.dev.get("features", 0) & airplay.FEATURE_VIDEO else {"tv": 1})})
        log(f"[{self.label}] cast to {self.dev['name']} (airplay): {title!r} at {t:.0f}s, {len(self.items) - i - 1} after it"
            + (f", subtitles {item['sub']}" if show else ""))
        self._still_ours()
        return s.play(f"{base}/remux/{r['playlist']}{show}", t if vod else 0.0, title)

    def _roku(self, s, i, t, link, remux, live, title):
        """A Roku takes HLS, as AirPlay does, but in MPEG-TS segments (ts=1): the converter's fMP4, with
        the sound in the same segments, plays on a Roku with no sound at all (heard on a Hisense,
        2026-12-01), and copied HEVC in MPEG-TS plays with it. A movie with a keyframe index comes whole, and the
        playlist says where to begin (the converter's ?start=, EXT-X-START): Media Assistant takes no
        start of its own, so a seek hands it the playlist again from there. HEVC is copied until the
        TV says it can't play it (a 1080p Roku can't); then it's started again in H.264, and that TV
        gets H.264 from then on."""
        hevc = self.dev["id"] not in NO_HEVC
        self.sid = "tv" + secrets.token_hex(5)
        q = {"src": link, "sid": self.sid, "tag": self.label, "audio": -1, "hevc": int(hevc), "ts": 1, "title": title,
             "fill": int(self.items[i].get("fill", True)),
             **({} if "/play/dvr/" in link else sound(self.items[i]))}
        if not live:
            q["t"] = f"{t:.3f}"
        r = ask(remux("hls/start", q), 75)
        self.sid = r.get("sid") or self.sid
        vod = bool(r.get("vod"))
        self.offset = 0.0 if vod or live else float(r.get("start") or t)
        self.reload = not vod and not live
        if self.reload:
            self._length(remux("probe", {"src": link, "hevc": int(hevc)}))
        playlist = f"{self.base}/remux/{r['playlist']}"
        if vod:
            self.again = lambda at: s.play(f"{playlist}?{urlencode({'start': f'{at:.3f}'})}", at, title)
        log(f"[{self.label}] cast to {self.dev['name']} (roku): {title!r} at {t:.0f}s, {len(self.items) - i - 1} after it")
        self._still_ours()
        st = self.again(t) if vod else s.play(playlist, 0.0, title)
        if hevc and st.get("state") == "error" and re.search(r"HEVC|H\.?265", st.get("error") or "", re.I):
            NO_HEVC.add(self.dev["id"])
            log(f"[{self.label}] {self.dev['name']}: can't play HEVC; again in H.264")
            return self._start(i, t)
        return st

    def seek_roku(self, at):
        """A Roku's seek (self.again): loading to the page meanwhile, not a stop to the watcher."""
        self.starting, self.want = True, at
        try:
            st = self.again(at)
        finally:
            self.starting = False
        if st.get("state") == "error":
            raise ValueError(st.get("error") or "the TV didn't take it")

    def _marks(self, i, since, tries=0):
        """Where this episode's intro, recap and credits are. Not found yet (the server still has to
        listen to it): asked again each minute, eight times, as the players do."""
        try:
            m = marks_for(self.items[i]["skips"], self.key)
        except (OSError, ValueError):
            return
        if self.since != since or self.i != i or CASTS.get(self.dev["id"]) is not self:
            return  # something else is on by now
        self.marks = {k: m[k] for k in ("recap", "intro", "credits") if m.get(k)}
        if m.get("pending") and tries < 8:
            t = threading.Timer(60, self._marks, (i, since, tries + 1))
            t.daemon = True
            t.start()

    def skip(self, t, d):
        """Called while it plays, at t of d seconds: jumps a recap or an intro it has just come to,
        and at the credits goes on to the next one (credits that run to the end, as the players
        judge it: within 10 s). With nothing after it, or a scene after the credits, it jumps them."""
        for part in ("recap", "intro", "credits"):
            m = self.marks.get(part)
            if not m or part in self.skipped or not (m[0] <= t < (m[1] if m[1] is not None else d) - 2):
                continue
            self.skipped.add(part)
            to = m[1] if m[1] is not None else d
            if part == "credits" and to >= d - 10 and self.i + 1 < len(self.items):
                log(f"[{self.label}] {self.dev['name']}: the credits of {self.items[self.i].get('title')!r} at {t:.0f}s: on to the next")
                self.done.append(self.items[self.i].get("ref"))
                return self.advance()
            log(f"[{self.label}] {self.dev['name']}: skipped the {part}: {t:.0f}s to {min(to, d - 1):.0f}s")
            return self.control("seek", min(to, d - 1))

    def _length(self, probe, needed=False):
        """How long it is, from the converter: a TV handed a stream only knows as far as it has.
        needed: nothing else asks the converter before the TV does, so its being down is said."""
        try:
            self.duration = float(ask(probe, 30).get("duration") or 0)
        except Busy:
            if needed:
                raise
        except ValueError:
            pass

    def frame(self, t):
        """A small JPEG of what's on at second t of the video's clock, from the converter (out of
        the HLS it made for an AirPlay TV, or what it kept of a Chromecast's stream as it went by),
        or None: a cast that's starting or that the TV left, and anything going wrong on the way.
        A remote shows it or shows nothing. The TV isn't asked anything."""
        sid, base = self.sid, self.base
        if not sid or not base or self.starting or self.asleep or not t == t:
            return None
        try:
            req = urllib.request.Request(f"{base}/remux/hls/{sid}/frame.jpg?{urlencode({'t': f'{max(0.0, t - self.offset):.1f}'})}",
                                         headers={"User-Agent": "slayarr"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = r.read(1 << 20) if r.status == 200 else b""
        except (OSError, ValueError):
            return None
        return data if data[:2] == b"\xff\xd8" else None

    def free(self):
        """The converter's session for the last one goes: it holds a connection to the provider."""
        sid, self.sid = self.sid, ""
        if sid and self.base:
            try:
                ask(f"{self.base}/remux/stop?{urlencode({'sid': sid})}", 5)
            except ValueError:
                pass

    def provider_gone(self):
        """The converter ended this channel's playlist because the provider sent nothing (its over).
        Raises Busy when the converter itself is down."""
        if not self.sid or not self.base:
            return False
        try:
            return ask(f"{self.base}/remux/session?{urlencode({'sid': self.sid})}", 5).get("over") == "provider"
        except Busy:
            raise
        except ValueError:
            return False

    def status(self):
        s = SESSIONS.get(self.dev["id"])
        st = dict(s.status() if s else {"state": "idle"})
        st.pop("why", None)
        item = self.items[self.i]
        if self.starting:  # the TV's word is still about the last one
            st = {"state": "loading", "time": self.want - self.offset}
        elif self.asleep:  # the TV has left; to a remote it's still paused where it was
            st = {"state": "paused", "time": self.rest - self.offset, "duration": self.length}
        elif self.gave:
            st = {"state": "ended", "time": 0}
        st["time"] = (st.get("time") or 0) + self.offset
        st["duration"] = self.duration or ((st.get("duration") or 0) + self.offset if st.get("duration") else 0)
        after = self.items[self.i + 1] if self.i + 1 < len(self.items) else None
        st.update(cast=True, title=str(item.get("title") or ""), live=bool(item.get("live")), ref=item.get("ref"), skips=bool(item.get("skips")),
                  i=self.i, n=len(self.items), next=str(after.get("title") or "") if after else "",
                  kind=self.dev["kind"], name=self.dev["name"], done=self.done)
        if self.note:
            st["note"] = self.note
        return st

    def control(self, op, value=None):
        with self.lock:
            live = bool(self.items[self.i].get("live"))
            if self.gave and op not in ("play", "stop", "next"):
                return
            if self.gave and op == "play":  # try the provider again
                st = self.start(self.i)
                if st.get("state") == "error":
                    raise ValueError(st.get("error") or "the TV didn't take it")
            elif op == "next":
                if self.i + 1 < len(self.items):
                    self.advance()
            elif self.asleep and op in ("play", "seek"):
                # The TV left while it was paused: start it again where it was (or where asked).
                st = self.start(self.i, 0.0 if live else max(0.0, float(value)) if op == "seek" else self.rest)
                if st.get("state") == "error":
                    raise ValueError(st.get("error") or "the TV didn't take it")
            elif self.asleep and op != "stop":
                pass
            elif op == "seek" and live:
                pass
            elif op == "seek" and self.again:
                self.seek_roku(max(0.0, float(value)))
            elif op == "seek" and self.reload:
                st = self.start(self.i, max(0.0, float(value)))
                if st.get("state") == "error":
                    raise ValueError(st.get("error") or "the TV didn't take it")
            elif op == "seek":
                session(self.dev).control("seek", max(0.0, float(value) - self.offset))
            elif op == "stop":
                self.end(reason="user_stopped")
            else:
                session(self.dev).control(op, value)
            if op in ("play", "pause", "seek", "stop"):
                log(f"[{self.label}] {self.dev['name']}: {op}" + (f" to {float(value):.0f}s" if op == "seek" else ""))

    def ended(self, reason):
        """Kept for whoever put it on (last_end in /devices and /status)."""
        LAST_END[self.dev["id"]] = {"reason": reason, "source": self.source, "game_id": self.game_id,
                                    "ref": self.items[self.i].get("ref"), "at": time.time()}

    def end(self, tell_tv=True, reason="ended"):
        """Over: the TV is let go (unless it already left), the converter's session freed."""
        with CLAIM:
            ours = CASTS.get(self.dev["id"]) is self  # not when another has replaced it meanwhile: the TV is that one's
            if ours:
                CASTS.pop(self.dev["id"], None)
                self.ended(reason)
        log(self._summary("ended"))
        s = SESSIONS.get(self.dev["id"])
        if tell_tv and ours and s:
            try:
                s.control("stop")
            except (airplay.AirPlayError, chromecast.CastError, roku.RokuError, OSError):
                pass
        self.free()

    def advance(self, reason="ended"):
        """The next one that will start; none left ends the cast (reason: how the last one went)."""
        with self.lock:
            for j in range(self.i + 1, len(self.items)):
                if CASTS.get(self.dev["id"]) is not self:
                    return  # stopped, or something else was cast there meanwhile
                st = self.start(j)
                if st.get("state") != "error" or st.get("busy"):
                    return
                reason = "error"
                self.note = f"couldn't play {self.items[j].get('title') or 'one'}: {st.get('error') or 'the TV refused it'}"
                log(f"[{self.label}] {self.dev['name']}: {self.note}")
            log(f"[{self.label}] {self.dev['name']}: nothing more to cast")
            self.end(reason=reason)

    def _summary(self, how):
        """One line on how the cast has gone so far: the TV, what played of it, the rebuffers, the errors."""
        d = self.duration or self.seen.get("duration") or 0
        pct = f"playing {min(99, round(100 * (self.seen.get('time') or 0) / d))}%, " if d else ""
        for_s = time.time() - self.since if self.since else 0
        return (f"[{self.label}] {self.dev['name']}: {self.items[self.i].get('title') or 'that one'!r} {how} after "
                f"{for_s // 60:.0f}m{for_s % 60:02.0f}s: {pct}{self.rebuffers} rebuffers (longest {self.longest:.1f}s), "
                f"{self.errors} errors")

    def _state(self, raw):
        """The TV's own word, as its protocol reader says it (on_state, raw=True): every change of state,
        straight away, and a rebuffer snapshots the converter off this thread. A cast that changes state
        more than ten times a minute is flapping: one line a minute then, its rebuffers counted."""
        curr, prev, now = raw.get("state", ""), self.st, time.time()
        if curr == prev:
            return
        held = now - self.st_at if self.st_at else 0
        if curr == "buffering":  # it began: how long it lasts is known when it's over
            self.buffer_from = now
            self.rebuffer = bool(prev) and prev not in ("idle", "ended", "error")  # past the start: a rebuffer
        showed = held
        if prev == "buffering":  # it's over: a rebuffer's length, unless it's the wait before the start
            took = now - self.buffer_from if self.buffer_from else 0
            showed = took if self.rebuffer else held
            self.buffer_from, was = 0.0, self.rebuffer
            self.rebuffer = False
            self.longest = max(self.longest, took) if was else self.longest
            self.rebuffers, self.rebuffer_s = (self.rebuffers + 1, self.rebuffer_s + took) if was else (self.rebuffers, self.rebuffer_s)
        self.st, self.st_at, self.st_prev = curr, now, prev
        if curr == "error":
            self.errors += 1
        self.flaps.append(now)
        self.flaps = [x for x in self.flaps if now - x < 60]
        if len(self.flaps) > 10:
            if now - self.flapped >= 60:
                self.flapped = now
                self.flaps = [now]
                log(f"[{self.label}] {self.dev['name']}: flapping: {self.rebuffers} rebuffers (longest {self.longest:.1f}s) "
                    f"in the last minute, now {curr}")
            return
        what = "rebuffer" if curr == "buffering" and self.rebuffer else "startup" if curr == "buffering" else curr
        if curr in ("idle", "ended") and raw.get("idle_reason"):
            what += f" ({raw['idle_reason']})"
        if raw.get("error"):
            what += f": {raw['error']}"
        # On recovery: how long the state it's out of held (after a rebuffer, how long that took).
        back = f" after {showed:.1f}s {prev}" if prev and curr in ("playing", "buffering") and showed >= 0.5 else ""
        pos = raw.get("time")
        log(f"[{self.label}] {self.dev['name']} ({self.dev['kind']}): {prev or 'start'} -> {what}"
            + (f" at {float(pos):.0f}s" if isinstance(pos, (int, float)) else "") + back)
        if what == "rebuffer" and self.sid:
            threading.Thread(target=self._snapshot, daemon=True).start()

    def _snapshot(self):
        """Debug: what the converter had for this rebuffer, a moment in (never in the way: its own thread)."""
        sid, base = self.sid, self.base
        if not sid or not base:
            return
        time.sleep(SNAPSHOT_IN)
        try:
            got = ask(f"{base}/remux/session?{urlencode({'sid': sid})}", 2).get("fill") or {}
        except ValueError:
            return
        dlog(f"[{self.label}] rebuffer: " + " ".join(f"{k}={got.get(k)}" for k in
                                                    ("since_poll", "since_seg", "last_seg", "in_hand", "listed", "reserve")))

    def tick(self):
        """Every couple of seconds: has the one that's on ended? Then the next. Stopped at the TV
        (its remote, or someone cast something else to it)? Then the cast is over. The cast's lock
        holds from sampling the TV's status through the transition, so a concurrent control() or
        start() can't slip a newer load in under a stale status. A cast being started or controlled
        is left for the next look: one TV's slow start never holds up the others. The converter is
        asked to keep a paused one after the lock is let go, so a slow answer never holds up a
        remote; its answer counts only for the same session, still in the same pause."""
        if not self.lock.acquire(blocking=False):
            return
        try:
            keep = self._tick()
        finally:
            self.lock.release()
        if keep:
            sid, base, paused_at = keep
            try:
                asked = ask(f"{base}/remux/keep?sid={sid}", 5)
            except ValueError:
                return  # a slow or missing converter never stops the cast
            if not (isinstance(asked, dict) and asked.get("held") is False):
                return
            if not self.lock.acquire(blocking=False):
                return  # being started or controlled: if it's still paused after, the next keep asks again
            try:  # start() zeroes paused_at, so the same one means the same load too
                if not self.starting and self.sid == sid and self.paused_at == paused_at:
                    self.keep_stopped = True
            finally:
                self.lock.release()

    def _tick(self):
        """tick()'s look at the TV, under the lock. Returns (sid, base, paused_at) when the converter
        is due a keep for a paused one, else None."""
        if self.starting or CASTS.get(self.dev["id"]) is not self:
            return
        if self.gave:
            if time.time() - self.gave > GAVE_FOR:
                log(f"[{self.label}] {self.dev['name']}: stopped by the provider {GAVE_FOR // 60} min ago, the cast is over")
                self.end(tell_tv=False, reason="error")
            return
        if self.asleep:
            if time.time() - self.asleep > ASLEEP_FOR:
                log(f"[{self.label}] {self.dev['name']}: left paused too long")
                self.end(tell_tv=False, reason="asleep")
            elif self.until and time.time() - self.tried >= HOLD_EVERY:
                until = self.until
                if time.time() > until:
                    self.until, self.note = 0.0, HELD
                    return
                st = self.start(self.i, self.rest, retry=True)
                if st.get("busy"):
                    self.until = until
                elif st.get("state") == "error":
                    self.note = f"{self.items[self.i].get('title') or 'that one'} stopped: {st.get('error') or 'an error'}"
                    log(f"[{self.label}] {self.dev['name']}: {self.note}")
                    self.advance("error")
            return
        s = SESSIONS.get(self.dev["id"])
        st = s.status() if s else {"state": "idle"}
        state = st.get("state")
        if state in ("playing", "paused", "buffering"):
            self.played, self.seen = True, st
            t = st.get("time") or 0
            d = self.duration or ((st.get("duration") or 0) + self.offset if st.get("duration") else 0)
            now, keep = time.time(), None
            if state == "paused":
                if not self.paused_at:
                    self.paused_at, self.kept_at, self.keep_stopped = now, 0.0, False
                if now - self.paused_at >= PAUSED_FOR:
                    log(f"[{self.label}] {self.dev['name']}: paused too long ({PAUSED_FOR // 3600}h), the cast is over")
                    return self.end(reason="asleep")
                if (not self.items[self.i].get("live") and not self.reload and self.sid and self.base
                        and not self.keep_stopped and now - self.paused_at < KEEP_MAX
                        and now - self.kept_at >= KEEP_EVERY):
                    self.kept_at, keep = now, (self.sid, self.base, self.paused_at)
            else:
                self.paused_at, self.kept_at, self.keep_stopped = 0.0, 0.0, False
            if state == "playing" and self.marks and d and not self.items[self.i].get("live"):
                self.skip(t + self.offset, d)
            if time.time() - self.last_sample >= 30:  # debug: where it is against the wall clock
                self.last_sample = time.time()
                raw = getattr(s, "state", {}) or {}
                sample = (raw.get("time"), time.time())
                age = sample[1] - raw["at"] if raw.get("at") else 0
                drift = ""
                if self.samples and isinstance(sample[0], (int, float)) and isinstance(self.samples[-1][0], (int, float)):
                    drift = f" (last 30s: {sample[0] - self.samples[-1][0]:+.1f}s against {sample[1] - self.samples[-1][1]:.1f}s)"
                dlog(f"[{self.label}] {self.dev['name']} pos={sample[0]}s wall={sample[1] - self.since:.0f}s "
                     f"state={raw.get('state')} age={age:.1f}s{drift}")
                self.samples = (self.samples + [sample])[-2:]
                if hasattr(s, "poll_status"):
                    s.poll_status()
            return keep
        if not self.played and state != "error":
            if time.time() - self.since < 90:
                return
            state, st = "error", {"error": "the TV never started it"}
        # An Apple TV says only that it stopped: within the last 2% (20 s at least) counts as the end.
        t, d = (self.seen.get("time") or 0) + self.offset, self.duration or (self.seen.get("duration") or 0) + self.offset
        if self.source == "auto" and state == "idle" and st.get("idle_reason") in ("CANCELLED", "INTERRUPTED", "CLOSE"):
            # Someone stopped it, the Chromecast says: that counts even when the provider has gone too.
            log(f"[{self.label}] {self.dev['name']}: stopped at the TV ({st['idle_reason']})")
            return self.end(tell_tv=False, reason="user_stopped")
        ended = state == "ended" or (state == "idle" and d > 0 and not self.items[self.i].get("live") and t >= d - max(20.0, d * 0.02))
        gone = False
        if self.items[self.i].get("live") and state in ("ended", "idle", "error"):
            try:
                gone = self.provider_gone()
            except Busy as e:  # not for idle: that's how a TV says someone stopped it
                if state != "idle" and self.played:
                    return self.hold(0.0, 0.0, str(e))
        if gone:
            # The converter gave up: the provider sent nothing for minutes, and the TV showed a card
            # saying so. Starting it again would only do the same: it waits for Play here.
            self.gave = time.time()
            self.note = "Your provider stopped sending it. Play tries again."
            log(f"[{self.label}] {self.dev['name']}: {self.items[self.i].get('title')!r}: the provider stopped sending it; not started again")
            return self.free()
        why = f" ({st['why']}, at {t:.0f}s)" if st.get("why") else ""
        if ended and self.items[self.i].get("live") and time.time() - self.since > 60:
            # A channel doesn't end: the converter lost the provider and closed its list, and the
            # TV played to that end. Put it back on (not within a minute of the last time, so a
            # channel that's really gone isn't tried forever).
            log(f"[{self.label}] {self.dev['name']}: {self.items[self.i].get('title')!r} stopped though it's live{why}: starting it again")
            st = self.start(self.i)
            if st.get("state") != "error" or st.get("busy"):
                return
        if ended:
            self.done.append(self.items[self.i].get("ref"))
            log(f"[{self.label}] {self.dev['name']}: {self.items[self.i].get('title')!r} ended")
            return self.advance("error" if self.items[self.i].get("live") else "ended")  # a channel only ends by breaking
        if self.seen.get("state") == "paused" and not (self.source == "auto" and state == "idle"):
            # (An automatic cast is over when the TV says it stopped, paused or not: a TV that quits by
            # itself says the same, and putting a game back on after someone's Stop is the worse mistake.)
            # Paused, and now the TV has left its player or dropped us: not an end. The converter's
            # session goes meanwhile (it holds a connection to the provider).
            self.asleep, self.rest = self.paused_at or time.time(), t
            self.length = (self.seen.get("duration") or 0) if not self.duration else 0.0
            log(f"[{self.label}] {self.dev['name']}: left while paused at {t:.0f}s; Play starts it again there")
            return self.free()
        if state == "error" and not self.items[self.i].get("live") and self.played and not self.retried:
            # The session was lost anyway (converter restarted, evicted, paused past its hold): try
            # the same item once from where it was before giving up or skipping to the next one.
            pos = max(0.0, t if t > 0 else self.want)
            log(f"[{self.label}] {self.dev['name']}: {self.items[self.i].get('title')!r} stopped at {pos:.0f}s: starting it again from there")
            try:
                again = self.start(self.i, pos, retry=True)
            except Exception as e:  # noqa: BLE001 - a failed retry still falls through to advance/end
                self.retried = True
                again = {"state": "error", "error": str(e)}
            if again.get("state") != "error" or again.get("busy"):
                return
        if state == "error" and self.i + 1 < len(self.items):
            self.note = f"{self.items[self.i].get('title') or 'that one'} stopped: {st.get('error') or 'an error'}"
            log(f"[{self.label}] {self.dev['name']}: {self.note}")
            return self.advance("error")
        log(f"[{self.label}] {self.dev['name']}: {'stopped at the TV' + why if state == 'idle' else st.get('error') or state}")
        self.end(tell_tv=False, reason="user_stopped" if state == "idle" else "error")


def keep_watching():
    while True:
        time.sleep(WATCH_EVERY)
        for c in list(CASTS.values()):
            try:
                c.tick()
            except Exception as e:  # noqa: BLE001 - one TV's trouble isn't another's
                log("cast watch failed:", e)


def cast_items(body):
    """The items of a POST /play, checked: each a play link of ours (only those are handed to the
    converter), at most 200."""
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("items: a list of what to play")
    out = []
    for it in items[:200]:
        src = urlsplit(str((it or {}).get("src") or "")) if isinstance(it, dict) else None
        if not src or src.scheme not in ("http", "https") or not (
                src.path.startswith("/idx/play/") or (TICKER_PATH.fullmatch(src.path) and not src.query and not src.fragment)):
            raise ValueError("each item's src must be a play link or scoreboard playlist on this server")
        skips, sub = str(it.get("skips") or ""), it.get("sub")
        out.append({"src": it["src"], "title": str(it.get("title") or "")[:200], "live": bool(it.get("live")), "ref": it.get("ref"),
                    "skips": skips if re.fullmatch(r"[\w-]+/[\w-]+", skips) else "", "fill": it.get("fill") != 0,
                    **({"sub": sub} if type(sub) is int and 0 <= sub < 100 else {}), **sound(it)})
    return out


def sound(it):
    """An item's audio effects as the converter takes them (fx=, eq=); anything else is left out."""
    fx, eq = str(it.get("fx") or ""), str(it.get("eq") or "")
    return {**({"fx": fx} if re.fullmatch(r"(?:boost[369]|level|voice)(?:,(?:boost[369]|level|voice)){0,2}", fx) else {}),
            **({"eq": eq} if re.fullmatch(r"-?\d{1,2}(?:,-?\d{1,2}){9}", eq) else {})}


# ---------------------------------------------------------------- the HTTP side

class DrainingHTTPServer(ThreadingHTTPServer):
    """Only in-flight work holds up shutdown, never an idle keep-alive connection."""

    daemon_threads = True
    block_on_close = False

    def __init__(self, address, handler):
        self._requests = threading.Condition()
        self._active = 0
        self._stopping = False
        super().__init__(address, handler)

    def stop_accepting(self):
        with self._requests:
            self._stopping = True

    def admit_request(self):
        with self._requests:
            if self._stopping:
                return False
            self._active += 1
            return True

    def request_finished(self):
        with self._requests:
            self._active -= 1
            self._requests.notify_all()

    def drain(self, seconds):
        with self._requests:
            self._requests.wait_for(lambda: not self._active, seconds)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "slayarr-cast"

    def log_message(self, *a):
        pass

    def parse_request(self):
        parsed = super().parse_request()
        if not parsed:
            return False
        # A request with a body is the last on its connection. Whatever of it isn't read would be taken
        # for the next request, one the gateway never saw: a stranger's, looking like this machine's own.
        if (self.headers.get("Content-Length") or "0").strip() != "0" or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        if hasattr(self.server, "admit_request"):
            if not self.server.admit_request():
                self.close_connection = True
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return False
            self._in_flight = True
        return True

    def end_headers(self):
        # Said, so the gateway doesn't send the next one down it.
        if getattr(self, "close_connection", False) and not any(h.lower().startswith(b"connection:") for h in self._headers_buffer):
            self.send_header("Connection", "close")
        super().end_headers()

    def handle_one_request(self):
        self._in_flight = False
        try:
            super().handle_one_request()
        finally:
            if self._in_flight:
                self._in_flight = False
                self.server.request_finished()

    def json(self, code, obj):
        body = json.dumps(obj).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")  # the apps' pages (app://local) ask from another origin
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            dlog("a page went away before its answer")  # a helper that stopped calling: not a fault
            self.close_connection = True

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Key")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            self.body = json.loads(self.rfile.read(n)) if 0 < n <= 512 * 1024 else None
        except ValueError:
            self.body = None
        if not isinstance(self.body, dict):
            return self.json(400, {"error": "a JSON body is needed"})
        try:
            self.do_GET()
        finally:
            self.body = None  # the connection is kept: its next request has its own

    def trusted(self, q):
        if AUTH == "none":
            return True
        if AUTH == "basic":
            h = self.headers.get("Authorization") or ""
            try:
                return h.startswith("Basic ") and base64.b64decode(h[6:]).decode() in BASIC_AUTH
            except ValueError:
                return False
        key = self.headers.get("X-Key") or (q.get("key") or [""])[0]
        if ACCESS_KEY and hmac.compare_digest(key.encode(), ACCESS_KEY.encode()):
            return True
        return whose(key, self.asker())[0]

    def asker(self):
        """Who's asking, for the indexer (its caller()): the proxies' word for it, then the gateway's."""
        return ", ".join(x for x in (self.headers.get("X-Slayarr-Forwarded"), self.headers.get("X-Forwarded-For")) if x)[:400]

    def caller(self, q):
        """(the owner?, the name of whose key this is). With no keys at all, everyone is the owner."""
        key = self.headers.get("X-Key") or (q.get("key") or [""])[0]
        if AUTH != "key":
            return True, ""
        if INDEXER_URL:  # it knows the owner's key from a shared one, which is anybody's
            _, role, name = whose(key, self.asker())
            return role == "admin", name
        return bool(ACCESS_KEY and hmac.compare_digest(key.encode(), ACCESS_KEY.encode())), ""

    def do_GET(self):
        u = urlsplit(self.path)
        path = u.path[len("/cast"):] if u.path.startswith("/cast/") else u.path
        q = parse_qs(u.query)
        q_blank = parse_qs(u.query, keep_blank_values=True)  # volume= is present (and invalid), not omitted
        arg = lambda k, d="": (q.get(k) or [d])[0]
        if path == "/health":
            return self.json(200, {"devices": len(DEVICES), "casts": len(CASTS)})
        if not self.trusted(q):
            return self.json(401, {"error": "a key is needed"})
        learn_home(self.headers)
        if path == "/helper":
            body = getattr(self, "body", None)
            if body is None or not helper.ID.fullmatch(arg("id")):
                return self.json(400, {"error": "a helper posts JSON, with its id"})
            try:
                return self.json(200, helper.told(arg("id"), body, self.caller(q)[1]))
            except (ValueError, TypeError) as e:
                return self.json(400, {"error": str(e)})
        if path == "/railguns":
            if not self.caller(q)[0]:
                return self.json(403, {"error": "the owner's only"})
            if arg("op"):
                try:
                    helper.tell(arg("id"), arg("op"), arg("v"))
                except ValueError as e:
                    return self.json(400, {"error": str(e)})
                log(f"railgun {arg('id')}: {arg('op')}")
            return self.json(200, {"railguns": helper.railguns()})
        away()
        if path == "/devices":
            SWEPT["asked"] = time.time()  # someone wants TVs: a sweep may be due (swept)
            if arg("fresh") == "1":
                helper.look()
            if arg("fresh") == "1" or time.time() - LOOKED[0] > LOOK_EVERY * 2:
                look()
            out = []
            for d in sorted(list(DEVICES.values()), key=lambda d: (d["name"].lower(), d["kind"])):
                c = CASTS.get(d["id"])
                st = c.status() if c else SESSIONS[d["id"]].status() if d["id"] in SESSIONS else {"state": "idle"}
                out.append({k: d[k] for k in ("id", "name", "kind", "model")} | {"state": st.get("state"), "title": st.get("title", "")}
                           | about(d) | ({"cast": st} if c else {}))
            return self.json(200, {"devices": out, "full": filled()})
        if path == "/room":
            t = takes(arg("kind"), arg("id"), arg("v"))
            hit = next((f for f in filled() if t and f["s"] == t["s"]), None)
            return self.json(200, {"full": True, **hit} if hit else {"full": False})
        dev = DEVICES.get(arg("device"))
        if path == "/frame":
            data = None
            try:
                c = CASTS.get(dev["id"]) if dev else None
                data = c.frame(float(arg("t", "0") or 0)) if c else None
            except Exception:  # noqa: BLE001 - a picture is never worth an error
                pass
            self.send_response(200 if data else 204)
            if data:
                self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data or b"")))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if data:
                self.wfile.write(data)
            return
        if path in ("/play", "/status", "/control", "/device_mac") and not dev:
            return self.json(404, {"error": "no such TV (look again)"})
        try:
            body = getattr(self, "body", None)
            if path == "/play" and body is not None:
                items = cast_items(body)
                try:
                    t = max(0.0, float(body.get("t") or 0))
                    if t == float("inf"):
                        raise ValueError
                except (ValueError, TypeError, OverflowError):
                    return self.json(400, {"error": "t must be a number"})
                if "volume" in q_blank:
                    try:
                        volume = int(q_blank["volume"][0])
                        if not 0 <= volume <= 100:
                            raise ValueError
                    except (TypeError, ValueError):
                        return self.json(400, {"error": "volume must be 0-100"})
                else:
                    volume = None
                if_idle, replace, muted = (arg(k) == "1" for k in ("if_idle", "replace_autocast", "muted"))
                busy = in_use(dev, replace, arg("replace_cast_id")) if if_idle else None
                if not busy and arg("wake") == "1":
                    wake(dev)
                    dev = DEVICES.get(dev["id"], dev)  # a look may have found it somewhere else meanwhile
                if not busy and muted:
                    if dev["kind"] != "chromecast" or dev.get("helper"):
                        return self.json(409, {"error": "only a Chromecast here can be muted first"})
                    if probe_busy(dev)["volume"]["fixed"]:
                        return self.json(409, {"error": "fixed volume"})
                if not busy and if_idle and (muted or arg("wake") == "1"):  # it may have woken into an app, or been cast to
                    busy = in_use(dev, replace, arg("replace_cast_id"))
                c = Cast(dev, items, self.headers.get("X-Key") or arg("key"),
                         "auto" if arg("source") == "auto" else "manual", arg("game_id")[:100] or None, muted,
                         arg("cast_id") if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", arg("cast_id")) else None, volume=volume)
                with CLAIM:  # everything's been asked, which took a while: is it still free (or still the one to replace)?
                    busy = busy or (casting(dev, replace, arg("replace_cast_id")) if if_idle else None)
                    old = None if busy else CASTS.get(dev["id"])
                    if not busy:
                        CASTS[dev["id"]] = c
                    if old:
                        old.ended("replaced")
                if busy:
                    dlog(f"{dev['name']}: in use ({busy.get('app') or busy.get('title') or busy['reason']}), left alone")
                    return self.json(409, busy)
                try:
                    if old:
                        old.free()
                    st = c.start(0, t)
                except Exception as e:  # noqa: BLE001 - whatever it was, the TV isn't left taken (c.end, below)
                    st = {"state": "error", "error": str(e) or type(e).__name__}
                if st.get("state") == "error":
                    log(f"  {dev['name']}: {st.get('error')}")
                    c.end(reason="error")
                    return self.json(200, st)
                return self.json(200, c.status())
            if path == "/play":
                url = arg("url")
                if urlsplit(url).scheme not in ("http", "https"):
                    return self.json(400, {"error": "url must be http(s)"})
                try:
                    t = max(0.0, float(arg("t", "0") or 0))
                except ValueError:
                    return self.json(400, {"error": "t must be a number"})
                try:
                    tv_url = for_tv(url, dev)
                except NoWayHome as e:
                    return self.json(200, {"state": "error", "error": str(e)})
                title = arg("title")[:120]
                log(f"play on {dev['name']} ({dev['kind']}): {redact(tv_url)} at {t:.0f}s")
                with CLAIM:
                    old = CASTS.pop(dev["id"], None)  # one URL from a page that is its own remote: no cast kept
                    token = object()  # this request's own: another may be putting something on it too
                    STARTING.setdefault(dev["id"], {})[token] = title
                    if old:
                        old.ended("replaced")
                try:
                    if old:
                        old.free()
                    s = session(dev)
                    if dev["kind"] == "chromecast":
                        st = s.play(tv_url, arg("type", "video/mp4"), arg("live") == "1", t, title, arg("fmp4") == "1")
                    elif dev["kind"] == "roku":  # it begins where the URL says (it takes no start of its own)
                        st = s.play(tv_url, 0.0, title)
                    else:
                        st = s.play(tv_url, 0.0 if arg("live") == "1" else t, title)
                finally:
                    with CLAIM:
                        STARTING[dev["id"]].pop(token)
                        if not STARTING[dev["id"]]:
                            del STARTING[dev["id"]]
                if st.get("state") == "error":
                    log(f"  {dev['name']}: {st.get('error')}")
                return self.json(200, s.status())
            c = CASTS.get(dev["id"]) if dev else None
            if path == "/status":
                s = SESSIONS.get(dev["id"])
                st = dict(c.status() if c else s.status() if s else {"state": "idle"}) | about(dev)
                if arg("probe") == "1":
                    ours, p = casting(dev), probe_busy(dev)
                    st.update(busy=bool(ours) or p["busy"], busy_app=None if ours else p["app"], standby=p["standby"], volume=p["volume"],
                              busy_reason=ours["reason"] if ours else "external_app" if p["busy"] else None)
                return self.json(200, st)
            if path == "/device_mac":
                mac = str((body or {}).get("mac", "?")).strip()
                if dev.get("helper"):
                    return self.json(400, {"error": "a TV in another house can't be woken from here"})
                if mac and not mac_of(mac):
                    return self.json(400, {"error": "mac: AA:BB:CC:DD:EE:FF, or nothing to forget it"})
                dev.update(mac=mac_of(mac), mac_given=bool(mac))
                save_devices()
                return self.json(200, {"id": dev["id"], "mac": dev["mac"]})
            if path == "/control":
                op = arg("op")
                if op not in ("play", "pause", "seek", "stop", "next", "volume", "mute"):
                    return self.json(400, {"error": "unknown op"})
                if "cast_id" in q_blank and not (c and c.cast_id == q_blank["cast_id"][0]):
                    return self.json(409, {"error": "that cast isn't on it"})
                if c:
                    v = arg("v")
                    c.control(op, float(v) if op in ("seek", "volume") and v else (v == "1" if op == "mute" else None))
                    c = CASTS.get(dev["id"])
                    return self.json(200, c.status() if c else {"state": "idle"})
                s = SESSIONS.get(dev["id"])
                if not s or op == "next":
                    return self.json(200, s.status() if s else {"state": "idle"})
                v = arg("v")
                value = float(v) if op in ("seek", "volume") and v else (v == "1" if op == "mute" else None)
                s.control(op, value)
                return self.json(200, s.status())
        except (airplay.AirPlayError, chromecast.CastError, roku.RokuError, ValueError, OSError) as e:
            return self.json(409, {"error": str(e)})
        self.json(404, {"error": "not found"})


def main():
    host, _, port = LISTEN.rpartition(":")
    httpd = DrainingHTTPServer((host or "127.0.0.1", int(port)), Handler)
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        if stopping:
            os._exit(0)
        stopping = True
        httpd.stop_accepting()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    # Shared shutdown pattern: a signal only starts a small thread calling shutdown() (never from
    # serve_forever's own thread: deadlock). When serve_forever returns, close the listener and wait
    # at most 5 s total for in-flight requests (never idle keep-alive connections). A second signal
    # exits immediately. Nothing waits on the network or tells a TV to stop; handling and background
    # threads are daemons, and server_close never joins them.
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    load_devices()
    load_homes()
    threading.Thread(target=keep_looking, daemon=True).start()
    threading.Thread(target=keep_watching, daemon=True).start()
    threading.Thread(target=confthe, daemon=True).start()
    log(f"cast: listening on {LISTEN}" + (f", also looking at {', '.join(CAST_DEVICES)}" if CAST_DEVICES else "")
        + f", debug logging {'on' if debug_on() else 'off'}")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        httpd.drain(SHUTDOWN_DRAIN)


if __name__ == "__main__":
    main()
