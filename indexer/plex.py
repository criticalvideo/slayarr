"""Plex movies and shows (your server and the ones shared with you) as catalog rows,
searched next to the provider's.

Pure functions (no I/O) so they can be tested; server.py fetches. Row ids are
"px<server>_<ratingKey>"; images are "p:<server>:/library/..." paths the indexer fetches
with that server's token, so no token ever reaches the app.
"""

import hashlib
import re

from normalize import fold

RES = {"4k": 4, "1080": 3, "720": 2}  # Plex videoResolution -> our quality (anything else: SD)
QUALITY_LABEL = {4: "4K", 3: "FHD", 2: "HD", 1: "SD"}
ID = re.compile(r"px([0-9a-f]{8})_(\d+)")


def server_id(client_identifier):
    return hashlib.sha1(client_identifier.encode()).hexdigest()[:8]


def parse_id(rid):
    """'px1a2b3c4d_123' -> ('1a2b3c4d', '123'); None if it isn't a Plex id."""
    m = ID.fullmatch(rid or "")
    return (m[1], m[2]) if m else None


def connections(resource, own_url=""):
    """Addresses to try for a server from plex.tv's /resources, best first: your own server
    at own_url (on this box), shared ones by their public address."""
    if resource.get("owned") and own_url:
        return [own_url]
    conns = sorted(resource.get("connections") or [], key=lambda c: (bool(c.get("relay")), bool(c.get("local"))))
    return [c["uri"] for c in conns if c.get("uri")]


def _media(item):
    """(quality, container, part key) of an item's first version."""
    media = (item.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    q = RES.get(str(media.get("videoResolution") or "").lower(), 1)
    return q, part.get("container") or media.get("container") or "mkv", part.get("key")


def slim(item):
    """Only what rows() needs: the big shared libraries are tens of MB as Plex sends them."""
    q, ext, part = _media(item)
    out = {k: item[k] for k in ("ratingKey", "title", "year", "addedAt", "thumb") if item.get(k)}
    if part:
        out["Media"] = [{"videoResolution": {4: "4k", 3: "1080", 2: "720"}.get(q, "sd"), "Part": [{"key": part, "container": ext}]}]
    return out


# What's new, as the phone asks (web/sources.js, mediaRows): a big shared Plex works each title
# out as it's asked (10 ms a movie, 20-40 a show, whatever fields, no faster several at once), so
# a whole library is minutes and what's new is a page or two. Newest first, 50 a page, until one
# older than the last read (an hour of slack for clocks); over 2,000 new, read it whole. Paged
# rather than filtered (addedAt>>=) so both behave the same.
PAGE, MOST_NEW, SLACK = 50, 2000, 3600


def whats_new(had, page, since):
    """A library's slim items after asking only for what's new, or None to read it whole.
    had: its items from the last read, in that read's order; page(start, size): Plex's
    MediaContainer for that many items, newest first; since: when the last read started.
    Titles already there are updated where they are, new ones go after them. A count that
    isn't Plex's totalSize means something was removed (or missed): read whole."""
    by = {it.get("ratingKey"): it for it in had}
    total, more, start = None, True, 0
    while more and start < MOST_NEW:
        mc = page(start, PAGE)
        got = mc.get("Metadata") or []
        total = mc.get("totalSize", total)
        more = len(got) == PAGE
        for it in got:
            if int(it.get("addedAt") or 0) < since - SLACK:
                more = False
            by[it.get("ratingKey")] = slim(it)
        start += PAGE
    if more or None in by or len(by) != total:
        return None
    return list(by.values())


def libraries(secs, owner, old, now, whole_every, read_all, read_page):
    """A server's movie and show libraries: ([[type, label, slim items], ...], what to keep for
    next time, the titles of libraries a check sent back to be read whole).
    secs: its /library/sections; owner: "Plex" for yours, else the server's name; old: the
    last read's {"sections", "read"} (None, or no "read" from before these checks: all whole);
    read_all(key): a library's items, all of them; read_page(key, start, size): see whats_new.
    Every library is read whole when the last whole read is whole_every old, catching what a
    check can't see (a title renamed, a file swapped for another quality, a year fixed)."""
    read = (old or {}).get("read")
    whole = not read or now - read.get("whole", 0) >= whole_every
    kept = {} if whole else dict(zip(read.get("keys") or [], old.get("sections") or []))
    out, keys, again = [], [], []
    for sec in secs or []:
        if sec.get("type") not in ("movie", "show"):
            continue
        key, was, items = sec["key"], kept.get(sec["key"]), None
        if was and was[0] == sec["type"]:
            items = whats_new(was[2], lambda start, size: read_page(key, start, size), read["at"])
            if items is None:
                again.append(sec.get("title") or key)
        if items is None:
            items = [slim(i) for i in read_all(key)]
        out.append([sec["type"], f"{owner} · {sec.get('title') or ''}", items])
        keys.append(key)
    return out, {"at": now, "whole": now if whole else read["whole"], "keys": keys}, again


def rows(sid, label, items, kind):
    """A section's /all listing -> (rows, variants) shaped like catalog._vod_rows'.
    label: where it's from, e.g. "Plex · Movies" or "Goblin Mode · TV Shows"."""
    out, variants = [], {}
    for it in items or []:
        title = it.get("title") or ""
        if not fold(title) or not it.get("ratingKey"):
            continue
        rid = f"px{sid}_{it['ratingKey']}"
        q, ext, part = _media(it) if kind == "movie" else (0, None, None)
        if kind == "movie" and not part:
            continue
        out.append({
            "id": rid, "t": title, "y": it.get("year"), "c": label,
            "k": "plex", "l": None, "q": q, "a": int(it.get("addedAt") or 0), "x": False, "n": 1,
            "img": f"p:{sid}:{it['thumb']}" if it.get("thumb") else None,
        })
        variants[rid] = [{"plex": part, "px": rid, **({"series_id": rid} if kind == "series" else {}),
                         "quality": QUALITY_LABEL.get(q, ""), "ext": ext, "lang": None, "label": label}]
    return out, variants


def seasons(sid, leaves):
    """A show's /allLeaves -> {"seasons": [...]} like server.series_info's; a season's "img"
    is its poster, for episodes without a still."""
    by, posters = {}, {}
    for e in leaves or []:
        _, ext, _ = _media(e)
        poster = e.get("parentThumb") or e.get("grandparentThumb")
        if poster:
            posters.setdefault(e.get("parentIndex") or 0, f"p:{sid}:{poster}")
        by.setdefault(e.get("parentIndex") or 0, []).append([
            f"px{sid}_{e.get('ratingKey')}", e.get("index"), e.get("title"), ext,
            f"p:{sid}:{e['thumb']}" if e.get("thumb") else None,
            round(e["duration"] / 60000) or None if e.get("duration") else None,
            (e.get("summary") or "").strip()[:1000] or None,
        ])
    return {"seasons": [{"n": n, "img": posters.get(n), "eps": sorted(eps, key=lambda x: x[1] or 0)} for n, eps in sorted(by.items())]}
