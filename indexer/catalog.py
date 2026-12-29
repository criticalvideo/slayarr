"""Builds the app's catalogs (live / movie / series) from raw Xtream lists.

Each catalog is a list of compact rows the phone downloads once and searches
locally; `variants` (the provider stream ids behind a row) stay on the server.
"""

import hashlib
import re

from normalize import (CATEGORY_COUNTRIES, LANG_WORDS, PLACEHOLDERS, fold, has_text, is_adult, is_separator, key, live_tags, parse_event,
                       provider_tags, strip_live_tag, strip_tags, title_year)

QUALITY_LABEL = {4: "4K", 3: "FHD", 2: "HD", 1: "SD", 0: ""}


def _id(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:10]


def _categories(cats):
    return {str(c.get("category_id")): strip_tags(c.get("category_name") or "")[0] for c in cats or []}


def _category_langs(cats):
    """The language a category's own code gives ("|FR| ✪ ANIMES" French), for names that say none.
    Not a code that is also another country, named after it: "AR| ARGENTINA" isn't Arabic."""
    out = {}
    for c in cats or []:
        name = c.get("category_name") or ""
        rest, info = strip_tags(name)
        code = re.match(r"\W*([A-Za-z]{2,4})\W", name)
        other = code and any(fold(rest).startswith(w) for w in CATEGORY_COUNTRIES.get(code[1].upper(), ()))
        # A language it names says more than its code: "|UK| ✪ ARABIC TV" is Arabic.
        text = f" {fold(rest)} "
        named = min(((text.find(f" {w} "), w) for w in LANG_WORDS if f" {w} " in text), default=None)
        out[str(c.get("category_id"))] = LANG_WORDS[named[1]] if named else None if other else info["lang"]
    return out


def _raw_categories(cats):
    """Category names as the provider wrote them: the context that settles what a code means."""
    return {str(c.get("category_id")): c.get("category_name") or "" for c in cats or []}


def _img(s, *keys):
    """Logo/poster URL from the provider entry; TMDB images shrink to a "t:/path" token
    (the app asks TMDB for a 92px thumbnail)."""
    for k in keys:
        u = (s.get(k) or "").strip()
        if u.startswith(("http://", "https://")):
            m = re.search(r"image\.tmdb\.org/t/p/[^/]+(/[^?#]+)", u)
            return "t:" + m[1] if m else u
    return None


def _hidden(lang, langs):
    """Rows in a language you didn't ask for stay searchable but sorted last / filtered."""
    return bool(langs) and lang is not None and lang not in langs


def build_live(cats, streams, tagger, langs=(), default_tz="America/New_York", now=None):
    """Returns (rows, variants). Channels that differ only in quality/backup merge
    into one row; event slots become rows with a start time; separators, empty
    event slots and adult channels are dropped."""
    cat_names, raw_cats, cat_langs = _categories(cats), _raw_categories(cats), _category_langs(cats)
    own = live_tags([s.get("name") or "" for s in streams or []])  # "MXC| ", "JOYN| ": this list's own
    groups = {}
    for s in streams or []:
        name = s.get("name") or ""
        if is_separator(name):
            continue
        cat = cat_names.get(str(s.get("category_id")), "")
        raw_cat = raw_cats.get(str(s.get("category_id")), "")
        if is_adult(raw_cat):
            continue
        sid = s.get("stream_id")
        event = parse_event(name, default_tz, now)
        if event:
            if event["placeholder"]:
                continue
            _, info = strip_tags(name, raw_cat)
            # Not the category's: games sit in other countries' sports categories ("IR | NIFL" is Ireland's).
            lang = event["lang"] or info["lang"]
            gkey = ("ev", key(event["title"]), event["start"], lang)
            title = event["title"]
            tag_text = title
        else:
            title, info = strip_tags(name, raw_cat)
            title = strip_live_tag(title, info, own)
            if not has_text(title) or fold(title) in PLACEHOLDERS:  # "DK | No Event"
                continue
            lang = info["lang"] or cat_langs.get(str(s.get("category_id")))
            gkey = ("ch", info["country"] or "", key(title))
            tag_text = title
        if info["adult"]:
            continue
        g = groups.get(gkey)
        if not g:
            # The event network ("NHL 05: ...") and category ("NHL Games") give league context.
            context = cat + " " + (event["net"] if event else "")
            tags, kw = tagger.tag(tag_text, context=context)
            mu = event and tagger.matchup(title, context)
            g = groups[gkey] = {
                "id": ("e" + str(sid)) if event else _id(*gkey),
                "t": title, "c": cat, "k": kw, "l": lang,
                "cc": info["country"], "q": 0,
                "ev": [event["start"], event["net"], event["slot"]] if event else None,
                # Games between two known teams: [league, abbr, name, abbr, name, away-at-home, note].
                "mu": [mu["league"], *[x for t in mu["teams"] for x in (t["abbr"].lower(), t["nick"])],
                       int(mu["at"]), mu["note"]] if mu else None,
                "epg": s.get("epg_channel_id") or None,
                "x": _hidden(lang, langs),
                "img": _img(s, "stream_icon"),
                "ar": 0,
                "variants": [],
            }
        # Catch-up: days of archive the provider keeps for this stream (0 = none).
        days = int(s.get("tv_archive_duration") or 0) if s.get("tv_archive") else 0
        g["variants"].append((info["quality"], not info["backup"], sid, days, not _hidden(lang, langs)))
        if g["x"] and not _hidden(lang, langs):
            # A copy in your language makes the row yours, as with films ("NBA" from a US list and an Arabic one).
            g.update(l=lang, x=False)
        g["ar"] = max(g["ar"], days)
        g["q"] = max(g["q"], info["quality"])
        g["epg"] = g["epg"] or s.get("epg_channel_id") or None

    rows, variants = [], {}
    for g in groups.values():
        # Your language first, then best quality, backups last.
        vs = sorted(g.pop("variants"), key=lambda v: (v[4], v[1], v[0]), reverse=True)
        variants[g["id"]] = [{"stream_id": v[2], "quality": QUALITY_LABEL[v[0]], **({"archive": v[3]} if v[3] else {})}
                             for v in vs]
        g["n"] = len(vs)
        rows.append(g)
    return rows, variants


def _vod_rows(cats, items, tagger, langs, id_field, kind):
    cat_names, raw_cats, cat_langs = _categories(cats), _raw_categories(cats), _category_langs(cats)
    tags = provider_tags([s.get("name") or "" for s in items or []])  # "TOP - ", "4K-D+ - ": this list's own
    groups = {}
    for s in items or []:
        name = s.get("name") or ""
        if is_separator(name):
            continue
        raw_cat = raw_cats.get(str(s.get("category_id")), "")
        title, year, info = title_year(name, raw_cat, tags)
        info["lang"] = info["lang"] or cat_langs.get(str(s.get("category_id")))
        if not has_text(title) or info["adult"] or is_adult(raw_cat):
            continue
        tmdb = str(s.get("tmdb") or s.get("tmdb_id") or "").strip()
        gkey = ("tmdb", tmdb) if tmdb.isdigit() and tmdb != "0" else ("t", key(title), year or "")
        cat = cat_names.get(str(s.get("category_id")), "")
        g = groups.get(gkey)
        if not g:
            g = groups[gkey] = {
                "id": _id(kind, *gkey), "t": title, "y": year, "c": cat,
                "k": " ".join(sorted(set(fold(cat).split()) - set(fold(title).split()))),
                "l": info["lang"], "q": 0, "a": 0, "x": _hidden(info["lang"], langs), "variants": [],
                "img": _img(s, "stream_icon", "cover"),
            }
        try:
            added = int(s.get("added") or s.get("last_modified") or 0)
        except ValueError:
            added = 0
        g["a"] = max(g["a"], added)
        g["q"] = max(g["q"], info["quality"])
        g["y"] = g["y"] or year
        if g["x"] and not _hidden(info["lang"], langs):
            # Prefer a version in your language for the label and language.
            g.update(l=info["lang"], x=False)
        g["variants"].append({
            id_field: s.get(id_field), "quality": QUALITY_LABEL[info["quality"]],
            "ext": s.get("container_extension") or "mp4", "lang": info["lang"],
            "label": strip_tags(name)[0], **({"tmdb": tmdb} if gkey[0] == "tmdb" else {}),
        })
    _merge_yearless(groups, langs)
    rows, variants = [], {}
    for g in groups.values():
        vs = g.pop("variants")
        vs.sort(key=lambda v: (_hidden(v["lang"], langs), -{"4K": 4, "FHD": 3, "HD": 2, "SD": 1}.get(v["quality"], 0)))
        variants[g["id"]] = vs
        g["n"] = len(vs)
        rows.append(g)
    return rows, variants


def _merge_yearless(groups, langs):
    """A copy with no year and no TMDB id ("Die Hard") joins the one title it can only mean
    ("Die Hard (1988)", however many copies of that). With two years (The Office 2001, 2005)
    it stays on its own."""
    by_title = {}
    for gk, g in groups.items():
        by_title.setdefault(key(g["t"]), []).append(gk)
    for gk in [k for k in groups if k[0] == "t" and not k[2]]:
        others = [k for k in by_title.get(gk[1], []) if k != gk and k in groups]
        if not others or len({groups[k]["y"] for k in others}) != 1:
            continue
        # The biggest of them (by copies), the TMDB-matched one on a tie.
        target = max(others, key=lambda k: (len(groups[k]["variants"]), k[0] == "tmdb"))
        g, into = groups.pop(gk), groups[target]
        into["variants"] += g["variants"]
        into["a"], into["q"] = max(into["a"], g["a"]), max(into["q"], g["q"])
        if into["x"] and not g["x"]:  # prefer a version in your language for the label and language
            into.update(l=g["l"], x=False)


def build_movies(cats, streams, tagger, langs=()):
    return _vod_rows(cats, streams, tagger, langs, "stream_id", "movie")


def build_series(cats, series, tagger, langs=()):
    return _vod_rows(cats, series, tagger, langs, "series_id", "series")


QUALITY_FIRST = {"FHD": 0, "HD": 1, "": 2, "4K": 3, "SD": 4}


def fastest_first(variants, langs=()):
    """The copy that starts soonest goes first: your language, then 1080p, 720p and copies that
    don't say (usually one of those) ahead of 4K, which is slow to load; SD only when that's all
    there is. Otherwise the order they came, the main playlist first."""
    return sorted(variants, key=lambda v: (_hidden(v.get("lang"), langs), QUALITY_FIRST.get(v.get("quality") or "", 2)))


def merge_vod(lists, langs=()):
    """Movies or shows from several sources as one catalog: lists is [(rows, variants, source)],
    the main playlist first so its row ids stay put. A title in two sources is one row with
    every copy behind it. Rows from one list are never merged here: the list's own build decided."""
    rows, variants, by_id, by_title, seen_in = [], {}, {}, {}, {}
    title_of = lambda r: (key(r["t"]), r.get("y") or "")  # noqa: E731
    for i, (rs, vs, source) in enumerate(lists):
        for r in rs:
            got = [{**v, "s": source} if source else v for v in vs.get(r["id"]) or []]
            into = by_id.get(r["id"]) or (by_title.get(title_of(r)) if r.get("y") else None)
            if into is not None and i not in seen_in[into["id"]]:
                _join(into, r)
                variants[into["id"]] += got
                seen_in[into["id"]].add(i)
                continue
            r = dict(r)
            rows.append(r)
            variants[r["id"]] = got
            seen_in[r["id"]] = {i}
            by_id[r["id"]] = r
            by_title.setdefault(title_of(r), r)
    _join_yearless(rows, variants, seen_in)
    for r in rows:
        variants[r["id"]] = fastest_first(variants[r["id"]], langs)
        r["n"] = len(variants[r["id"]])
    return rows, variants


def _join(into, r):
    into["a"], into["q"] = max(into.get("a") or 0, r.get("a") or 0), max(into.get("q") or 0, r.get("q") or 0)
    into["y"] = into.get("y") or r.get("y")
    into["img"] = into.get("img") or r.get("img")
    into["k"] = " ".join(dict.fromkeys(f"{into.get('k') or ''} {r.get('k') or ''}".split()))
    if into.get("x") and not r.get("x"):
        into.update(l=r.get("l"), x=False)


def _join_yearless(rows, variants, seen_in):
    """As _merge_yearless, across sources: "Die Hard" with no year from one playlist joins the
    one "Die Hard (1988)" from another. With two years it stays on its own."""
    by_title = {}
    for r in rows:
        by_title.setdefault(key(r["t"]), []).append(r)
    gone = set()
    for r in rows:
        if r.get("y"):
            continue
        others = [o for o in by_title[key(r["t"])] if o is not r and o.get("y")]
        if len({o["y"] for o in others}) != 1:
            continue
        into = next((o for o in others if not seen_in[o["id"]] & seen_in[r["id"]]), None)
        if into is None:
            continue
        _join(into, r)
        variants[into["id"]] += variants.pop(r["id"])
        seen_in[into["id"]] |= seen_in[r["id"]]
        gone.add(r["id"])
    rows[:] = [r for r in rows if r["id"] not in gone]


def join_live(lists):
    """Channels from several playlists, one after the other: they aren't merged across playlists
    (their names don't line up, and a wrong merge is worse than a duplicate). Another playlist's
    rows get "s<n>_" before their id: the id says which playlist it's from, and the app labels it."""
    rows, variants = [], {}
    for rs, vs, source in lists:
        for r in rs:
            rid = f"s{source}_{r['id']}" if source else r["id"]
            rows.append({**r, "id": rid} if source else r)
            variants[rid] = [{**v, "s": source} for v in vs[r["id"]]] if source else vs[r["id"]]
    return rows, variants


FIELDS = {
    "live": ["id", "t", "c", "k", "l", "cc", "q", "n", "ev", "x", "mu", "ar"],
    "movie": ["id", "t", "y", "c", "k", "l", "q", "n", "a", "x"],
    "series": ["id", "t", "y", "c", "k", "l", "q", "n", "a", "x"],
}


def compact(kind, rows):
    """{'fields': [...], 'rows': [[...], ...]}: about half the size of a list of objects."""
    fields = FIELDS[kind]
    return {"kind": kind, "fields": fields,
            "rows": [[r.get(f) if f != "x" else int(bool(r.get(f))) for f in fields] for r in rows]}
