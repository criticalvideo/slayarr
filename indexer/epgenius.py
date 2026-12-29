"""EPGenius (epgenius.org): free, hand-made lists of a big provider's channels, each matched to
real listings. A user's list is a Google Drive file the service keeps up to date with their own
login, the link they'd paste into TiviMate; or, from its Manual setup, the list downloaded once
with DNS, USERNAME and PASSWORD in place of the login (no updates). An Xtream Codes playlist can
take either, the link or the list pasted whole, to fill in
what the provider lacks (we don't need the list's login or its groups: search does that):

- listings for channels the provider's own guide has none for, from the file the list names in its
  url-tvg header, without the filler Dispatcharr makes up for channels with no real listings;
- logos where the provider has none;
- his pick: of the copies a provider carries of a channel, the one he chose plays first, and its
  row ranks first in search among equals.

Channels are matched by the provider's stream id, the number at the end of each of the list's
links. The link carries the user's provider password, so it's kept like one. Pure functions."""

import datetime as dt
import gzip
import re
import urllib.parse
import xml.etree.ElementTree as ET

from epg import _when
from normalize import fold

PREFIX = "epgenius:"  # a listings id of its own, never taken for one of the provider's
ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def download_url(link):
    """A Google Drive share link -> the file itself (the link answers a web page). Others as they are."""
    link = (link or "").strip()
    u = urllib.parse.urlsplit(link)
    if (u.hostname or "").lower() in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        m = re.search(r"/d/([\w-]{10,})", u.path)
        fid = m.group(1) if m else (urllib.parse.parse_qs(u.query).get("id") or [""])[0]
        if fid:  # confirm=t: past the "can't scan this for viruses" page a big file gets
            return "https://drive.usercontent.google.com/download?" + urllib.parse.urlencode({"id": fid, "export": "download", "confirm": "t"})
    return link


def read_playlist(text):
    """An M3U -> (its listings link or None, {stream id: [listings id, logo]}). Only live channels:
    a link ending in a number ("/live/USER/PASS/946801.ts", or with no "/live/")."""
    lines = (text or "").lstrip("﻿").splitlines()
    if not lines or not lines[0].startswith("#EXTM3U"):
        return None, {}
    head = dict(ATTR.findall(lines[0]))
    tvg = (head.get("url-tvg") or head.get("x-tvg-url") or "").split(",")[0].strip() or None
    picks, info = {}, None
    for line in lines[1:]:
        line = line.strip()
        if line.startswith("#EXTINF"):
            info = dict(ATTR.findall(line))
        elif line and not line.startswith("#") and info is not None:
            path = urllib.parse.urlsplit(line).path
            m = re.search(r"/(\d+)(?:\.\w+)?$", path)
            if m and not re.search(r"/(movie|series)/", path):
                picks[m.group(1)] = [info.get("tvg-id") or "", info.get("tvg-logo") or ""]
            info = None
    return tvg, picks


def filler(title, desc, channel, categorized):
    """Listings made up for a channel with none: Dispatcharr's, with the channel's name as the title
    all day ("PROXIMOS EVENTOS"; "Counting Sheep - A PROXIMOS EVENTOS production for the
    sleepless"), an event's name until it's "Ended:"; and a guide's "Programa por determinar..."
    (to be decided). Real listings have a category, and these never do."""
    if categorized:
        return False
    t, d = fold(title), fold(desc)
    return bool((channel and channel in t) or (t and t in d) or "por determinar" in d or desc.lstrip().startswith("Ended:"))


def read_listings(stream, wanted=None, now=None, before=3 * 3600, after=72 * 3600, deep=frozenset(), deep_before=32 * 3600):
    """XMLTV (gzipped or not) -> {listings id: [(start, stop, title, sub)]}, as epg.parse, without filler.
    Channels in `deep` (catch-up archive channels) keep `deep_before` back instead of `before`."""
    head = stream.peek(2)[:2] if hasattr(stream, "peek") else b""
    if head == b"\x1f\x8b":
        stream = gzip.GzipFile(fileobj=stream)
    now = now or int(dt.datetime.now(dt.timezone.utc).timestamp())
    hi = now + after
    deep = deep or ()
    names, out, made_up = {}, {}, set()
    for _, el in ET.iterparse(stream, events=("end",)):
        if el.tag == "channel":
            names[el.get("id")] = fold(el.findtext("display-name") or "")
            el.clear()
            continue
        if el.tag != "programme":
            continue
        ch = el.get("channel")
        start, stop = _when(el.get("start")), _when(el.get("stop"))
        lo = now - (deep_before if ch in deep else before)
        if ch and start and stop and stop > lo and start < hi and (wanted is None or ch in wanted):
            title = (el.findtext("title") or "").strip()
            if title and filler(title, el.findtext("desc") or "", names.get(ch, ""), el.find("category") is not None):
                made_up.add((ch, title))
            elif title:
                out.setdefault(ch, []).append((start, stop, title, (el.findtext("sub-title") or "").strip()))
        el.clear()
    # A title made up once on a channel is made up all day ("UFC 09:", then "Early Bird Special -
    # Coffee not included", which doesn't say it).
    out = {ch: sorted(p for p in progs if (ch, p[2]) not in made_up) for ch, progs in out.items()}
    return {ch: progs for ch, progs in out.items() if progs}


def patch(streams, picks):
    """The provider's channels with the list's listings id where the provider gives none."""
    out = []
    for s in streams or []:
        p = picks.get(str(s.get("stream_id")))
        if p and p[0] and not s.get("epg_channel_id"):
            s = {**s, "epg_channel_id": PREFIX + p[0]}
        out.append(s)
    return out


def _pick(v, picks):
    return (picks.get(str(v.get("s", 0))) or {}).get(str(v.get("stream_id")))


def mark(rows, variants, picks):
    """His picks: a row holding one gets pk = 1, the copy he chose goes first, and his logo where
    the provider has none. picks: {playlist n: {stream id: [listings id, logo]}}."""
    for r in rows:
        vs = variants.get(r["id"]) or []
        chosen = [v for v in vs if _pick(v, picks)]
        if chosen:
            r["pk"] = 1
            variants[r["id"]] = chosen + [v for v in vs if v not in chosen]
            logo = _pick(chosen[0], picks)[1]
            if not r.get("img") and logo.startswith(("http://", "https://")):
                r["img"] = logo


def with_picks(payload, rows):
    """The live catalog with a "pk" field when there are picks (the parser's own fields stay as they are)."""
    if not any(r.get("pk") for r in rows):
        return payload
    return {**payload, "fields": payload["fields"] + ["pk"],
            "rows": [a + [1 if r.get("pk") else 0] for a, r in zip(payload["rows"], rows)]}


def fill(guide, rows, variants, picks, listings):
    """Puts the list's listings into guide for channels it has nothing for. listings: {playlist n:
    {listings id: [...]}}. Returns how many channels got them."""
    added = 0
    for r in rows:
        e = r.get("epg")
        if not e or r.get("ev") or guide.get(e):
            continue
        for v in variants.get(r["id"]) or ():
            p = _pick(v, picks)
            got = p and p[0] and (listings.get(str(v.get("s", 0))) or {}).get(p[0])
            if got:
                guide[e] = [tuple(x) for x in got]
                added += 1
                break
    return added
