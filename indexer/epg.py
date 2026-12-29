"""XMLTV guide: streamed parse (provider guides can be hundreds of MB) keeping
only a window around now, plus the "on now / next" rows the app searches."""

import bisect
import datetime as dt
import gzip
import xml.etree.ElementTree as ET

from normalize import fold


def _when(value):
    """'20261022134500 -0400' -> epoch seconds."""
    value = (value or "").strip()
    try:
        base = dt.datetime.strptime(value[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    offset = value[14:].strip()
    tz = dt.timezone.utc
    if len(offset) == 5 and offset[0] in "+-" and offset[1:].isdigit():
        sign = 1 if offset[0] == "+" else -1
        tz = dt.timezone(sign * dt.timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5])))
    return int(base.replace(tzinfo=tz).timestamp())


def parse(stream, wanted=None, now=None, before=3 * 3600, after=72 * 3600, deep=frozenset(), deep_before=32 * 3600):
    """Read XMLTV from a binary stream. Returns {channel_id: [(start, stop, title, sub), ...]}
    sorted by start, limited to [now - before, now + after] and to `wanted` channel ids.
    Channels in `deep` (catch-up archive channels) keep `deep_before` back instead of `before`."""
    head = stream.peek(2)[:2] if hasattr(stream, "peek") else b""
    if head == b"\x1f\x8b":
        stream = gzip.GzipFile(fileobj=stream)
    now = now or int(dt.datetime.now(dt.timezone.utc).timestamp())
    hi = now + after
    deep = deep or ()
    guide = {}
    for _, el in ET.iterparse(stream, events=("end",)):
        if el.tag != "programme":
            if el.tag == "channel":
                el.clear()
            continue
        ch = el.get("channel")
        start, stop = _when(el.get("start")), _when(el.get("stop"))
        lo = now - (deep_before if ch in deep else before)
        if ch and start and stop and stop > lo and start < hi and (wanted is None or ch in wanted):
            title = (el.findtext("title") or "").strip()
            sub = (el.findtext("sub-title") or "").strip()
            if title:
                guide.setdefault(ch, []).append((start, stop, title, sub))
        el.clear()
    for progs in guide.values():
        progs.sort()
    return guide


def merge_past(prev_guide, fresh_guide, deep, now, deep_before=32 * 3600):
    """Keep ended programmes from the last guide for deep (archive) channels when a provider's
    XMLTV drops older entries between syncs: within `deep_before`, deduplicated by
    (start, stop, title) and sorted. Returns a new guide; the inputs are left as they are."""
    out = {ch: list(progs) for ch, progs in fresh_guide.items()}
    lo = now - deep_before
    for ch in deep or ():
        old = prev_guide.get(ch)
        if not old:
            continue
        have = {(p[0], p[1], p[2]) for p in out.get(ch, ())}
        extra = []
        for p in old:
            key = (p[0], p[1], p[2])
            if p[1] <= now and p[1] >= lo and key not in have:
                have.add(key)
                extra.append(tuple(p))
        if extra:
            out[ch] = sorted(out.get(ch, []) + extra)
    return out


def now_next(guide, live_rows, tagger, now):
    """One row per live channel with guide data: [id, now title, ends, next title, starts, keywords]."""
    out = []
    for row in live_rows:
        progs = guide.get(row.get("epg") or "")
        if not progs or row.get("ev"):
            continue
        i = bisect.bisect_right([p[0] for p in progs], now) - 1
        cur = progs[i] if i >= 0 and progs[i][1] > now else None
        nxt = progs[i + 1] if i + 1 < len(progs) else None
        if not cur and not nxt:
            continue
        text = " ".join(p[2] + " " + p[3] for p in (cur, nxt) if p)
        _, kw = tagger.tag(text, context=row.get("c", ""))
        out.append([
            row["id"],
            (cur[2] + (f": {cur[3]}" if cur[3] else "")) if cur else None, cur[1] if cur else None,
            (nxt[2] + (f": {nxt[3]}" if nxt[3] else "")) if nxt else None, nxt[0] if nxt else None,
            " ".join(sorted(set(kw.split()) | set(fold(text).split()))),
        ])
    return out


def listings(guide, live_rows, now, tagger=None):
    """Everything on the guide from now on, for search on the device ("nxt" on a Thursday finds
    Saturday's race): one row per title per channel, [channel row id, title, keywords, [start,
    stop, start, stop, ...]], soonest first. A guide several channels share (the same channel on
    two playlists, or in two qualities) is listed under the first one in your language; "same"
    names the others, so a guide of picked channels finds theirs too."""
    first, same = {}, {}
    for r in live_rows:
        e = r.get("epg")
        if not e or r.get("ev") or e not in guide:
            continue
        if e not in first or (first[e].get("x") and not r.get("x")):
            if e in first:
                same.setdefault(r["id"], []).append(first[e]["id"])
            first[e] = r
        else:
            same.setdefault(first[e]["id"], []).append(r["id"])
    # Keep "same" keyed by the row the listings are under.
    under = {e: r["id"] for e, r in first.items()}
    same = {rid: ids for rid, ids in same.items() if rid in under.values()}
    kws, out = {}, []
    for e, row in first.items():
        by_title = {}
        for start, stop, title, sub in guide[e]:
            if stop <= now:
                continue
            got = by_title.get(title)
            if got is None:
                if title not in kws:
                    kws[title] = tagger.tag(title)[1] if tagger else ""
                got = by_title[title] = [row["id"], title, kws[title], []]
            if sub and len(got[2]) < 400:
                words = set(got[2].split())
                got[2] = " ".join([*got[2].split(), *[w for w in dict.fromkeys(fold(sub).split()) if w not in words]])
            got[3] += [start, stop]
        out += by_title.values()
    out.sort(key=lambda x: x[3][0])
    return {"kind": "listings", "fields": ["id", "t", "k", "a"], "rows": out, "same": same}


def past_listings(guide, live_rows, now, tagger=None):
    """Shows that have ended on channels with a catch-up archive, for rewind and past search:
    the same compact shape as listings(), [channel row id, title, keywords, [start, stop, ...]],
    from the earliest airing. A channel keeps min(ar days, 32 hours) back, its cutoff rounded
    down to a 30-minute boundary so the same guide gives the same rows for half an hour. Only
    archive rows are listed or named in "same"."""
    first, same = {}, {}
    for r in live_rows:
        e, ar = r.get("epg"), r.get("ar") or 0
        if not e or r.get("ev") or e not in guide or not ar > 0:
            continue
        # Channels with different archive days can't share the same past rows: group by the
        # EPG id and the effective window so a shorter archive never hides a longer sibling's.
        key = (e, min(ar * 24, 32))
        if key not in first:
            first[key] = r
        elif first[key].get("x") and not r.get("x"):
            old = first[key]
            aliases = same.pop(old["id"], [])
            same[r["id"]] = [old["id"], *aliases]
            first[key] = r
        else:
            same.setdefault(first[key]["id"], []).append(r["id"])
    under = {r["id"] for r in first.values()}
    same = {rid: ids for rid, ids in same.items() if rid in under}
    kws, out = {}, []
    for row in first.values():
        e = row["epg"]
        cutoff = ((now - min((row.get("ar") or 0) * 24, 32) * 3600) // 1800) * 1800
        by_title = {}
        for start, stop, title, sub in guide[e]:
            if stop > now or stop < cutoff:
                continue
            got = by_title.get(title)
            if got is None:
                if title not in kws:
                    kws[title] = tagger.tag(title)[1] if tagger else ""
                got = by_title[title] = [row["id"], title, kws[title], []]
            if sub and len(got[2]) < 400:
                words = set(got[2].split())
                got[2] = " ".join([*got[2].split(), *[w for w in dict.fromkeys(fold(sub).split()) if w not in words]])
            got[3] += [start, stop]
        out += by_title.values()
    out.sort(key=lambda x: x[3][0])
    return {"kind": "past", "fields": ["id", "t", "k", "a"], "rows": out, "same": same}
