"""Jellyfin and Emby movies and shows as catalog rows, the way plex.py does Plex's. The two
servers speak the same API (Jellyfin began as a fork of Emby).

Pure functions (no I/O) so they can be tested; server.py fetches. Row ids are
"jf<n>_<item>" or "em<n>_<item>" (n: which server); images are "m:<server>:<item>", fetched
by the indexer with that server's key, so no key ever reaches the app.
"""

import re

from normalize import fold

QUALITY_LABEL = {4: "4K", 3: "FHD", 2: "HD", 1: "SD"}
ID = re.compile(r"((?:jf|em)\d)_([0-9A-Za-z-]+)")


def parse_id(rid):
    """'jf0_abc' -> ('jf0', 'abc'); None if it isn't one of theirs."""
    m = ID.fullmatch(rid or "")
    return (m[1], m[2]) if m else None


def _source(item):
    return (item.get("MediaSources") or [{}])[0]


def _quality(source):
    video = next((s for s in source.get("MediaStreams") or [] if s.get("Type") == "Video"), {})
    width = video.get("Width") or 0
    return 4 if width >= 3000 else 3 if width >= 1600 else 2 if width >= 1000 else 1 if width else 0


def _ext(source):
    """Container may be a list ("mov,mp4,m4a"): the one a file is usually called."""
    names = [c.strip().lower() for c in (source.get("Container") or "").split(",") if c.strip()]
    return "mp4" if "mp4" in names else names[0] if names else "mp4"


def slim(item):
    """Only what rows() needs: a big library is tens of MB as they send it."""
    src = _source(item)
    return {"Id": item.get("Id"), "Name": item.get("Name"), "ProductionYear": item.get("ProductionYear"),
            "DateCreated": item.get("DateCreated"), "img": bool((item.get("ImageTags") or {}).get("Primary")),
            "q": _quality(src), "ext": _ext(src)}


def _added(text):
    """'2025-03-04T05:06:07.0000000Z' -> a sortable number of seconds, near enough for "newest"."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", text or "")
    if not m:
        return 0
    y, mo, d, h, mi, s = map(int, m.groups())
    return (y - 1970) * 31556952 + (mo - 1) * 2629746 + (d - 1) * 86400 + h * 3600 + mi * 60 + s


def name(text, year):
    """Without a year it repeats at the end: Jellyfin names a show it found no match for after
    its folder, "Blender Shorts (2006)", where Emby says "Blender Shorts"."""
    text = (text or "").strip()
    return text[: -len(f" ({year})")].rstrip() if year and text.endswith(f"({year})") else text


def rows(sid, label, items, kind):
    """A library's /Items -> (rows, variants) shaped like catalog._vod_rows'. label: where it's
    from, e.g. "Jellyfin · Movies"."""
    out, variants = [], {}
    for it in items or []:
        title = name(it.get("Name"), it.get("ProductionYear"))
        if not fold(title) or not it.get("Id"):
            continue
        rid, q = f"{sid}_{it['Id']}", it.get("q") or 0
        out.append({"id": rid, "t": title, "y": it.get("ProductionYear"), "c": label, "k": sid[:2] == "jf" and "jellyfin" or "emby",
                    "l": None, "q": q, "a": _added(it.get("DateCreated")), "x": False, "n": 1,
                    "img": f"m:{sid}:{it['Id']}" if it.get("img") else None})
        variants[rid] = [{"ms": rid, **({"series_id": rid} if kind == "series" else {}), "quality": QUALITY_LABEL.get(q, ""),
                          "ext": it.get("ext") or "mp4", "lang": None, "label": label}]
    return out, variants


def seasons(sid, episodes):
    """A show's /Episodes -> {"seasons": [...]} like server.series_info's."""
    by = {}
    for e in episodes or []:
        ticks = e.get("RunTimeTicks")
        by.setdefault(e.get("ParentIndexNumber") or 0, []).append([
            f"{sid}_{e.get('Id')}", e.get("IndexNumber"), e.get("Name"), _ext(_source(e)),
            f"m:{sid}:{e['Id']}" if (e.get("ImageTags") or {}).get("Primary") else None,
            round(ticks / 600000000) or None if ticks else None,
            (e.get("Overview") or "").strip()[:1000] or None,
        ])
    return {"seasons": [{"n": n, "img": None, "eps": sorted(eps, key=lambda x: x[1] or 0)} for n, eps in sorted(by.items())]}
