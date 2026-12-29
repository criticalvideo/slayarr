"""Built-in MCP server (Streamable HTTP JSON-RPC 2.0) for AI assistants.

Wraps the indexer's in-memory catalogs, sports board, watch lists, play passes and
cast server behind eight small tools so assistants like Claude, ChatGPT and Grok can
find channels, games, movies or shows, share play-pass links, and cast to TVs.

Stdlib only.
"""

import bisect
import datetime as dt
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import catalog
import sports
import wantlist
from access import parse_ttl
from normalize import fold

VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_VERSION = "2025-11-25"
MAX_EP_CACHE = 5000
MAX_QUEUE = 50

INSTRUCTIONS = (
    "Use `games` first for live sports and scores (falling back to `search` with kind='live' "
    "if a sport or event is not on the schedule). Call `tvs` before `play_on_tv` to discover "
    "available TVs and device IDs. A physical TV often exposes multiple cast methods (such as "
    "`airplay`, `chromecast`, and `roku`) as separate entries — never guess or auto-pick a cast "
    "method if multiple entries match and the user has not stated a preference; ask once which "
    "they want. TVs without `remote` are at the server's home; TVs with `remote: true` and "
    "`house` (named 'TV Name (House)') are at another house (a friend, neighbor, or family "
    "member's home) connected via a slayarr railgun — cast to them the same way when the user "
    "names that house or person, and prefer local TVs when the user says 'my' TV without naming "
    "another house. If `play_on_tv` returns `needs_confirmation` or `connections_full`, confirm "
    "with the user before retrying with `replace=true` or `force=true`."
)

# Whole-word equivalents matching web/engine.js.
ALT = {}
for _set in (
    "dr doctor", "st saint", "st state", "mt mount", "ft fort", "mr mister", "vs versus", "pt part", "1 one",
    "2 ii two", "3 iii three", "4 iv four", "5 v five", "6 vi six", "7 vii seven", "8 viii eight",
    "9 ix nine", "10 x ten", "11 xi eleven", "12 xii twelve",
):
    _words = _set.split()
    for _w in _words:
        ALT.setdefault(_w, []).extend(b for b in _words if b != _w)

ARTICLE = {"the", "a", "an"}
UNDER = {100: 74, 95: 74, 90: 73, 85: 73, 80: 72, 75: 71, 60: 59, 50: 49}
YEAR_RE = re.compile(r"^(?:19|20)\d\d$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
EP_PREFIX_RE = re.compile(r"\b(?:s\d{1,3}\s*e\d{1,4}|\d{1,2}x\d{2,3})\b[\s\-–—:|.]*", re.I)
EP_NUM_RE = re.compile(r"^\s*(?:e|ep\.?|episode)\s*\d{1,4}\s*[\-–—:|.]+", re.I)
URL_RE = re.compile(r"https?://\S+")

_EP_CACHE = {}  # ep_id -> {"series_id", "series_title", "season", "number", "title", "ext"}
_EP_LOCK = threading.Lock()


class ToolError(Exception):
    """A domain or input problem returned to the model as a tool error (isError: true)."""


def clean_text(text, limit=160):
    """Strip control characters from untrusted provider text and cap its length."""
    s = " ".join(CTRL_RE.sub(" ", str(text or "")).split())
    return s[:limit] if limit and len(s) > limit else s


def origin_allowed(origin, self_origin, allowed_origins=()):
    """Reject cross-site browser requests (DNS rebinding guard); clients with no Origin pass."""
    if not origin:
        return True
    norm = origin.strip().rstrip("/").lower()
    if self_origin and norm == self_origin.strip().rstrip("/").lower():
        return True
    return norm in {str(o).strip().rstrip("/").lower() for o in (allowed_origins or ()) if o}


def _ep_name(title):
    """An episode's own title without repeated show/season-episode prefixes (as web/index.html)."""
    t = str(title or "")
    m = EP_PREFIX_RE.search(t)
    if m:
        t = t[m.end():]
    return EP_NUM_RE.sub("", t).strip() or None


def _cache_episodes(series_row_id, series_title, info):
    """Remember episode -> series mapping and extension from an episodes lookup."""
    with _EP_LOCK:
        if len(_EP_CACHE) > MAX_EP_CACHE:
            _EP_CACHE.clear()
        for s in info.get("seasons") or ():
            s_num = s.get("n")
            for ep in s.get("eps") or ():
                if not ep or ep[0] is None:
                    continue
                _EP_CACHE[str(ep[0])] = {
                    "series_id": series_row_id,
                    "series_title": series_title,
                    "season": s_num,
                    "number": ep[1],
                    "title": ep[2],
                    "ext": ep[3] or "mp4",
                }


def _ep_cached(ep_id):
    with _EP_LOCK:
        got = _EP_CACHE.get(str(ep_id))
        return dict(got) if got else None


def _int_or_str(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip()
    return int(s) if s.isdigit() else (s or None)


def _same_num(a, b):
    ia, ib = _int_or_str(a), _int_or_str(b)
    if ia is None or ib is None:
        return False
    return ia == ib or str(ia).lower() == str(ib).lower()


# ---------------------------------------------------------------- search index & ranking

def build_search_index(rows):
    """Pre-compute folded and squeezed forms for fast on-server search."""
    out = []
    cat_cache = {}
    for r in rows or ():
        tf = fold(r.get("t") or "")
        sc = tf.replace(" ", "") if " " in tf else tf
        c = r.get("c") or ""
        if c not in cat_cache:
            cat_cache[c] = fold(c)
        cf = cat_cache[c]
        k = r.get("k") or ""
        kf = k if k and k.isascii() and k.replace(" ", "").isalnum() and k == k.lower() else fold(k)
        af = " ".join(p for p in (tf, kf, cf) if p)
        out.append((tf, sc, af, r))
    return out


def _get_index(state, kind):
    rows = state.rows.get(kind) or []
    cached = getattr(state, "search_index", {}).get(kind)
    if cached and cached[0] is rows and cached[1] == len(rows):
        return cached[2]
    idx = build_search_index(rows)
    if hasattr(state, "search_index"):
        state.search_index[kind] = (rows, len(rows), idx)
    return idx


def _word_at(text, tok):
    i = text.find(tok)
    while i >= 0:
        if i == 0 or text[i - 1] == " ":
            return i
        i = text.find(tok, i + 1)
    return -1


def _starts_of(tf):
    ws, n = [], 0
    for w in tf.split(" "):
        ws.append(n)
        n += len(w)
    return ws


def _squeezed_at(sc, tf, starts_box, tok, alts):
    i = sc.find(tok)
    if i < 0 and not alts:
        return -1
    if starts_box[0] is None:
        starts_box[0] = _starts_of(tf)
    starts = starts_box[0]
    while i >= 0:
        if i in starts:
            return i
        i = sc.find(tok, i + 1)
    if alts:
        n_starts = len(starts)
        for a in alts:
            alen = len(a)
            for k in range(n_starts):
                start = starts[k]
                end = starts[k + 1] if k + 1 < n_starts else len(sc)
                if end - start == alen and sc.startswith(a, start):
                    return start
    return -1


def _score_entry(tf, sc, af, qf, toks, qc):
    """Score one indexed row against a folded query (0 = no match)."""
    if tf == qf or sc == qc:
        return 100
    if tf.startswith(qf) or sc.startswith(qc):
        return 90
    lead = 3 if tf.startswith("the ") else 2 if tf.startswith("an ") else 1 if tf.startswith("a ") else 0
    if lead:
        if tf.startswith(qf, lead + 1):
            return 95 if len(tf) == lead + 1 + len(qf) else 85
        if sc.startswith(qc, lead):
            return 95 if len(sc) == lead + len(qc) else 85

    starts_box = [None]
    pos, end, ordered, all_ok = -1, -1, True, True
    for tok in toks:
        i = _squeezed_at(sc, tf, starts_box, tok, ALT.get(tok))
        if i < 0 and end >= 0 and sc.startswith(tok, end):
            i = end
        if i < 0:
            all_ok = False
            break
        if i < pos:
            ordered = False
        pos, end = i, i + len(tok)
    if all_ok:
        return 80 if ordered else 75
    if all(len(tok) > 2 and tok in tf for tok in toks):
        return 60
    if all(_word_at(af, tok) >= 0 for tok in toks):
        return 50
    return 0


def _score_with_bare(tf, sc, af, qf, toks, qc, bare_qf, bare_toks, bare_qc):
    s = _score_entry(tf, sc, af, qf, toks, qc)
    if bare_toks:
        bs = UNDER.get(_score_entry(tf, sc, af, bare_qf, bare_toks, bare_qc), 0)
        if bs > s:
            s = bs
    return s


def _expand_aliases(qf, toks, user_aliases):
    """Yield folded alias target strings for the full query or any token."""
    if not user_aliases:
        return []
    folded_map = {}
    for k, vals in user_aliases.items():
        kf = fold(k)
        if kf and vals:
            folded_map[kf] = [fold(v) for v in vals if fold(v)]
    out = []
    if qf in folded_map:
        out.extend(folded_map[qf])
    for i, tok in enumerate(toks):
        if tok in folded_map:
            for rep in folded_map[tok]:
                merged = " ".join([*toks[:i], rep, *toks[i + 1:]]).strip()
                if merged and merged not in out:
                    out.append(merged)
    return out


def _epg_now_next(guide, row, now_s):
    """(now_title, next_title) for a non-event live channel with guide data."""
    if not guide or row.get("ev") or not row.get("epg"):
        return None, None
    progs = guide.get(row["epg"])
    if not progs:
        return None, None
    i = bisect.bisect_right([p[0] for p in progs], now_s) - 1
    cur = progs[i] if i >= 0 and progs[i][1] > now_s else None
    nxt = progs[i + 1] if i + 1 < len(progs) else None
    fmt = lambda p: clean_text(f"{p[2]}: {p[3]}" if p[3] else p[2], 140) if p else None
    return fmt(cur), fmt(nxt)


# ---------------------------------------------------------------- tool handlers

def tool_search(args, ctx):
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required.")
    kind = args.get("kind")
    if kind is not None and kind not in ("live", "movie", "series"):
        raise ToolError("kind must be one of: live, movie, series.")
    try:
        limit = int(args.get("limit", 8))
    except (TypeError, ValueError):
        raise ToolError("limit must be an integer.")
    limit = max(1, min(15, limit))

    qf = fold(query)
    if not qf:
        raise ToolError("query must contain letters or numbers.")
    toks = qf.split()
    qc = qf.replace(" ", "")
    bare_toks = toks[1:] if len(toks) > 1 and toks[0] in ARTICLE else None
    bare_qf = " ".join(bare_toks) if bare_toks else ""
    bare_qc = bare_qf.replace(" ", "") if bare_toks else ""

    want_year = None
    title_toks = None
    if len(toks) > 1:
        year_toks = [t for t in toks if YEAR_RE.match(t)]
        if len(year_toks) == 1:
            rem = [t for t in toks if t != year_toks[0]]
            if rem:
                want_year = int(year_toks[0])
                title_toks = rem
    if title_toks:
        y_qf = " ".join(title_toks)
        y_qc = y_qf.replace(" ", "")
        y_bare = title_toks[1:] if len(title_toks) > 1 and title_toks[0] in ARTICLE else None
        y_bqf = " ".join(y_bare) if y_bare else ""
        y_bqc = y_bqf.replace(" ", "") if y_bare else ""

    alias_queries = [
        (aq, aq.split(), aq.replace(" ", ""))
        for aq in _expand_aliases(qf, toks, ctx["state"].user_aliases)
    ]

    state = ctx["state"]
    now_s = int(time.time())
    kinds = (kind,) if kind else ("live", "movie", "series")
    hits = []

    for k in kinds:
        for tf, sc, af, r in _get_index(state, k):
            s = _score_with_bare(tf, sc, af, qf, toks, qc, bare_qf, bare_toks, bare_qc)
            if want_year and r.get("y") == want_year:
                ys = _score_with_bare(tf, sc, af, y_qf, title_toks, y_qc, y_bqf, y_bare, y_bqc)
                if ys > 0:
                    s = max(s, ys + 5)
            for aqf, atoks, aqc in alias_queries:
                as_ = _score_entry(tf, sc, af, aqf, atoks, aqc)
                if as_ > 0:
                    s = max(s, as_ - 1 if as_ > 50 else as_)

            now_t = next_t = None
            if k == "live":
                now_t, next_t = _epg_now_next(state.guide, r, now_s)
                if s == 0:
                    now_f = fold(now_t) if now_t else ""
                    next_f = fold(next_t) if next_t else ""
                    if now_f and all(_word_at(now_f, tok) >= 0 or (len(tok) > 2 and tok in now_f) for tok in toks):
                        s = 45
                    elif next_f and all(_word_at(next_f, tok) >= 0 or (len(tok) > 2 and tok in next_f) for tok in toks):
                        s = 40
            if s <= 0:
                continue
            hits.append((
                s,
                not r.get("x"),
                bool(r.get("pk")),
                r.get("q") or 0,
                -len(tf),
                r.get("t") or "",
                k,
                r,
                now_t,
                next_t,
            ))

    hits.sort(key=lambda h: (not h[1], -h[0], not h[2], -h[3], -h[4], h[5].lower()))
    # Break exact score/priority ties alphabetically by title.
    results = []
    for _, _, _, _, _, _, k, r, now_t, next_t in hits[:limit]:
        item = {"kind": k, "id": r["id"], "title": clean_text(r.get("t") or "")}
        if r.get("y"):
            item["year"] = r["y"]
        q_label = catalog.QUALITY_LABEL.get(r.get("q") or 0, "")
        if q_label:
            item["quality"] = q_label
        if r.get("l"):
            item["lang"] = r["l"]
        if r.get("pk"):
            item["pick"] = True
        if r.get("c"):
            item["category"] = clean_text(r["c"], 80)
        if k == "live" and r.get("ar"):
            item["archive"] = True
        if now_t:
            item["now"] = now_t
        if next_t:
            item["next"] = next_t
        results.append(item)
    return {"results": results}


def _match_sports_on_the_fly(all_games, state, market=None):
    """Fallback matching when BOARD/rows were populated directly without build_sports."""
    live = state.rows.get("live") or []
    if not live or not all_games:
        return {}
    streams = {
        **sports.match([g for g in all_games if "r" not in g], live),
        **sports.match_racing(all_games, live),
        **sports.match_fights(all_games, live),
    }
    on_guide = sports.guide_streams(all_games, live, state.guide, market)
    streams, _ = sports.with_guide(streams, on_guide, live)
    streams.update(sports.network_streams(all_games, live, streams))
    return streams


def _game_haystack(g, board):
    parts = [g.get("lg"), board.label(g.get("lg") or ""), sports.SPORT.get(g.get("lg") or "", ""), g.get("tv")]
    for side in ("a", "h"):
        t = g.get(side)
        if isinstance(t, dict):
            parts.extend((t.get("name"), t.get("sn"), t.get("abbr"), *(t.get("names") or ()), *(t.get("_names") or ()), t.get("_abbr")))
    r = g.get("r")
    if isinstance(r, dict):
        parts.extend((r.get("ev"), r.get("ses"), r.get("at"), r.get("v")))
    for top in g.get("top") or ():
        parts.append(top)
    return fold(" ".join(str(p) for p in parts if p))


def _game_matchup(g):
    a, h, r = g.get("a"), g.get("h"), g.get("r")
    if isinstance(r, dict) and r.get("ev"):
        ev = clean_text(r["ev"], 140)
        ses = clean_text(r.get("ses") or "", 60)
        title = f"{ev} · {ses}" if ses and ses.lower() not in ev.lower() else ev
        if isinstance(a, dict) and isinstance(h, dict):
            an = clean_text(a.get("name") or a.get("abbr") or "", 60)
            hn = clean_text(h.get("name") or h.get("abbr") or "", 60)
            if an and hn and an.lower() not in title.lower() and hn.lower() not in title.lower():
                title = f"{title} ({an} vs {hn})"
        return title
    if isinstance(a, dict) and isinstance(h, dict):
        an = clean_text(a.get("name") or a.get("abbr") or "", 80)
        hn = clean_text(h.get("name") or h.get("abbr") or "", 80)
        return f"{an} at {hn}"
    return clean_text(g.get("id") or "")


def tool_games(args, ctx):
    query = str(args.get("query") or "").strip()
    when_explicit = "when" in args and args.get("when") is not None
    when = str(args.get("when") or "today").strip().lower()
    if when not in ("live", "today", "yesterday", "upcoming", "all"):
        raise ToolError("when must be one of: live, today, yesterday, upcoming, all.")
    league_filter = str(args.get("league") or "").strip().lower() or None
    try:
        limit = int(args.get("limit", 15))
    except (TypeError, ValueError):
        raise ToolError("limit must be an integer.")
    limit = max(1, min(30, limit))

    board, state, access = ctx["board"], ctx["state"], ctx["access"]
    try:
        tz = ZoneInfo(ctx["event_tz"])
    except Exception:  # noqa: BLE001
        tz = dt.timezone.utc

    now_s = int(time.time())
    today_dt = dt.datetime.fromtimestamp(now_s, tz).replace(hour=0, minute=0, second=0, microsecond=0)
    today_start = today_dt.timestamp()
    tomorrow_start = (today_dt + dt.timedelta(days=1)).timestamp()
    yesterday_start = (today_dt - dt.timedelta(days=1)).timestamp()

    leagues = board.leagues()
    if league_filter:
        leagues = [lg for lg in leagues if lg.lower() == league_filter]
    all_games = [g for lg in leagues for g in board.games(lg)]

    q_toks = fold(query).split() if query else []
    saved = set((ctx["prefs"].get(ctx["who"]["id"]).get("leagues") if ctx.get("who") else None) or ctx["sports_default"])

    def in_window(g, w):
        st, gt = g.get("st"), g.get("t") or 0
        if w == "live":
            return st == "in"
        if w == "today":
            return st == "in" or today_start <= gt < tomorrow_start
        if w == "yesterday":
            return st != "in" and yesterday_start <= gt < today_start
        if w == "upcoming":
            return st == "pre"
        return True

    def matches_query(g):
        if not q_toks:
            return True
        hay = _game_haystack(g, board)
        padded = f" {hay} "
        sq = hay.replace(" ", "")
        return all((f" {tok}" in padded) or (len(tok) > 3 and tok in sq) for tok in q_toks)

    candidates = [g for g in all_games if matches_query(g)]
    matched = [g for g in candidates if in_window(g, when)]
    used_window = when
    if not matched and q_toks and not when_explicit and when == "today" and candidates:
        matched = candidates
        used_window = "all"

    streams = state.game_streams
    if streams is None:
        all_board_games = all_games if not league_filter else [g for lg in board.leagues() for g in board.games(lg)]
        streams = _match_sports_on_the_fly(all_board_games, state, ctx.get("sports_market"))

    live_by_id = {r["id"]: r for r in (state.rows.get("live") or ())}
    st_rank = {"in": 0, "pre": 1, "post": 2}
    matched.sort(key=lambda g: (
        st_rank.get(g.get("st"), 3),
        g.get("lg") not in saved,
        not streams.get(g["id"]),
        g.get("t") or 0,
    ))

    status_map = {"in": "live", "pre": "upcoming", "post": "final"}
    catchup_on = access.on("catchup")
    out = []
    for g in matched[:limit]:
        channels = []
        for cid in (streams.get(g["id"]) or ())[:8]:
            row = live_by_id.get(cid)
            if not row:
                continue
            ch = {"id": row["id"], "title": clean_text(row.get("t") or "")}
            ql = catalog.QUALITY_LABEL.get(row.get("q") or 0, "")
            if ql:
                ch["quality"] = ql
            if row.get("pk"):
                ch["pick"] = True
            now_t, _ = _epg_now_next(state.guide, row, now_s)
            if now_t:
                ch["now"] = now_t
            ch["archive"] = bool(row.get("ar"))
            channels.append(ch)

        a, h = g.get("a"), g.get("h")
        score = None
        if isinstance(a, dict) and isinstance(h, dict) and ("score" in a or "score" in h):
            an = clean_text(a.get("abbr") or a.get("name") or "Away", 24)
            hn = clean_text(h.get("abbr") or h.get("name") or "Home", 24)
            score = f"{an} {a.get('score', '0')} - {hn} {h.get('score', '0')}"

        item = {
            "id": g["id"],
            "league": g.get("lg"),
            "league_label": clean_text(board.label(g.get("lg") or ""), 80),
            "matchup": _game_matchup(g),
            "status": status_map.get(g.get("st"), g.get("st") or "upcoming"),
            "start": dt.datetime.fromtimestamp(g.get("t") or 0, tz).isoformat(timespec="minutes"),
            "start_epoch": int(g.get("t") or 0),
            "tv": clean_text(g.get("tv") or "", 120),
            "channels": channels,
        }
        if g.get("d"):
            item["clock"] = clean_text(g["d"], 60)
        if score:
            item["score"] = score
        if g.get("o"):
            item["odds"] = clean_text(g["o"], 80)
        if catchup_on and g.get("st") in ("in", "post") and any(c["archive"] for c in channels):
            item["catchup_start"] = int(g.get("t") or 0)
        out.append(item)

    res = {"games": out}
    if used_window != when:
        res["window"] = used_window
    return res


def _series_info_for_row(series_row_id, ctx):
    state = ctx["state"]
    sids = ctx["show_ids"](series_row_id)
    sid = sids[0]
    if not ctx["known_show"](sid):
        raise ToolError(f"Unknown series id: {series_row_id}")
    info = state.series_info(sid)
    row = next((r for r in (state.rows.get("series") or ()) if r["id"] == series_row_id), None)
    series_title = clean_text((row or {}).get("t") or series_row_id)
    _cache_episodes(series_row_id, series_title, info)
    return series_title, info


def tool_episodes(args, ctx):
    series_row_id = str(args.get("id") or "").strip()
    if not series_row_id:
        raise ToolError("id (series row id) is required.")
    season_arg = args.get("season")
    if season_arg is not None and isinstance(season_arg, bool):
        raise ToolError("season must be a season number.")

    series_title, info = _series_info_for_row(series_row_id, ctx)
    all_seasons = info.get("seasons") or []
    if season_arg is not None:
        picked = [s for s in all_seasons if _same_num(s.get("n"), season_arg)]
        if not picked:
            avail = [s.get("n") for s in all_seasons]
            raise ToolError(f"Season {season_arg} not found. Available seasons: {avail}")
        all_seasons = picked

    total_eps = sum(len(s.get("eps") or ()) for s in all_seasons)
    include_plots = season_arg is not None or total_eps <= 50

    seasons_out = []
    for s in all_seasons:
        eps_out = []
        for ep in s.get("eps") or ():
            ep_id, ep_num, ep_raw_title, _, _, minutes, plot = (list(ep) + [None] * 7)[:7]
            ep_title = clean_text(_ep_name(ep_raw_title) or ep_raw_title or f"Episode {ep_num}")
            entry = {
                "id": str(ep_id),
                "number": _int_or_str(ep_num),
                "title": ep_title,
            }
            if minutes:
                entry["minutes"] = minutes
            if include_plots and plot:
                entry["plot"] = clean_text(plot, 240)
            eps_out.append(entry)
        seasons_out.append({"season": _int_or_str(s.get("n")), "episodes": eps_out})

    res = {"id": series_row_id, "title": series_title, "seasons": seasons_out}
    if not include_plots:
        res["note"] = "Pass season=<N> to include episode plots."
    return res


# ---------------------------------------------------------------- cast helpers & playback

def _cast_request(ctx, path, method="GET", body=None, timeout=15):
    url = ctx["cast_url"] + path
    headers = {**ctx["cast_auth"]}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            err = json.loads(raw).get("error") or f"HTTP {e.code}"
        except Exception:  # noqa: BLE001
            err = f"HTTP {e.code}"
        raise ToolError(clean_text(err, 240)) from None
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            raise ToolError("Cast request timed out while waiting on the TV.") from None
        raise ToolError("Server casting isn't enabled on this server (cast service not reachable).") from None
    except TimeoutError:
        raise ToolError("Cast request timed out while waiting on the TV.") from None
    except OSError:
        raise ToolError("Server casting isn't enabled on this server (cast service not reachable).") from None


def _resolve_target(args, ctx, allow_queue=True):
    """Validate target media and build cast/share descriptors using ctx['origin']."""
    kind = str(args.get("kind") or "").strip().lower()
    if kind not in ("live", "movie", "series", "episode", "catchup"):
        raise ToolError("kind must be one of: live, movie, series, episode, catchup.")
    ident = str(args.get("id") or "").strip()
    if not ident:
        raise ToolError("id is required.")

    state, access = ctx["state"], ctx["access"]
    title_override = str(args.get("title") or "").strip() or None

    if kind == "live":
        row = next((r for r in (state.rows.get("live") or ()) if r["id"] == ident), None)
        if not row and ident not in (state.variants.get("live") or {}):
            raise ToolError(f"Unknown live channel: {ident}")
        title = clean_text(title_override or (row or {}).get("t") or ident)
        return {
            "play_kind": "live", "play_id": ident, "title": title, "live": True,
            "room_kind": "live", "room_id": ident, "show_id": None, "start_epoch": None,
            "queue": [{"kind": "live", "id": ident, "title": title, "live": True, "ext": None, "skips": ""}],
        }

    if kind == "catchup":
        if not access.on("catchup"):
            raise ToolError("Catch-up is switched off on this server.")
        try:
            start_epoch = int(args.get("start_epoch") or 0)
        except (TypeError, ValueError):
            raise ToolError("start_epoch must be a Unix timestamp in seconds.")
        if start_epoch <= 0:
            raise ToolError("start_epoch is required for catchup.")
        vs = state.variants.get("live", {}).get(ident) or []
        if not any(v.get("archive") for v in vs):
            raise ToolError("This channel has no catch-up archive.")
        row = next((r for r in (state.rows.get("live") or ()) if r["id"] == ident), None)
        title = clean_text(title_override or (row or {}).get("t") or ident)
        return {
            "play_kind": "catchup", "play_id": ident, "title": title, "live": False,
            "room_kind": "catchup", "room_id": ident, "show_id": None, "start_epoch": start_epoch,
            "queue": [{"kind": "catchup", "id": ident, "title": title, "live": False, "ext": None, "skips": "", "start_epoch": start_epoch}],
        }

    if kind == "movie":
        row = next((r for r in (state.rows.get("movie") or ()) if r["id"] == ident), None)
        if not row and ident not in (state.variants.get("movie") or {}):
            raise ToolError(f"Unknown movie: {ident}")
        title = clean_text(title_override or (row or {}).get("t") or ident)
        return {
            "play_kind": "movie", "play_id": ident, "title": title, "live": False,
            "room_kind": "movie", "room_id": ident, "show_id": None, "start_epoch": None,
            "queue": [{"kind": "movie", "id": ident, "title": title, "live": False, "ext": None, "skips": ""}],
        }

    # series or episode
    skips_on = access.on("skips")
    if kind == "series":
        series_title, info = _series_info_for_row(ident, ctx)
        flat = [(s.get("n"), ep) for s in (info.get("seasons") or ()) for ep in (s.get("eps") or ())]
        if not flat:
            raise ToolError("No episodes found for this series.")
        season_arg, ep_arg = args.get("season"), args.get("episode")
        idx = None
        if season_arg is not None and ep_arg is not None:
            idx = next((i for i, (sn, ep) in enumerate(flat) if _same_num(sn, season_arg) and _same_num(ep[1], ep_arg)), None)
            if idx is None:
                raise ToolError(f"Season {season_arg} episode {ep_arg} not found.")
        elif season_arg is not None:
            idx = next((i for i, (sn, _) in enumerate(flat) if _same_num(sn, season_arg)), None)
            if idx is None:
                raise ToolError(f"Season {season_arg} not found.")
        elif ep_arg is not None:
            idx = next((i for i, (_, ep) in enumerate(flat) if _same_num(ep[1], ep_arg)), None)
            if idx is None:
                raise ToolError(f"Episode {ep_arg} not found.")
        else:
            idx = 0
        show_id = ident
    else:
        cached = _ep_cached(ident)
        show_id = str(args.get("series_id") or (cached or {}).get("series_id") or "").strip() or None
        flat, idx, series_title = None, 0, (cached or {}).get("series_title") or ""
        if show_id:
            try:
                series_title, info = _series_info_for_row(show_id, ctx)
                flat = [(s.get("n"), ep) for s in (info.get("seasons") or ()) for ep in (s.get("eps") or ())]
                found_idx = next((i for i, (_, ep) in enumerate(flat) if str(ep[0]) == ident), None)
                if found_idx is None:
                    flat = None
                else:
                    idx = found_idx
            except ToolError:
                flat = None
        if flat is None:
            if not re.fullmatch(r"[\w-]+", ident):
                raise ToolError(f"Bad episode id: {ident}")
            ep_ext = (cached or {}).get("ext") or "mp4"
            if cached and cached.get("season") is not None and cached.get("number") is not None:
                ep_sub = _ep_name(cached.get("title"))
                ep_lbl = f"S{cached['season']}E{cached['number']}"
                default_title = f"{series_title} {ep_lbl}" + (f" · {ep_sub}" if ep_sub else "")
            else:
                default_title = (cached or {}).get("title") or ident
            title = clean_text(title_override or default_title)
            skips = f"{show_id}/{ident}" if show_id and skips_on else ""
            return {
                "play_kind": "episode", "play_id": ident, "title": title, "live": False,
                "room_kind": "episode", "room_id": ident, "show_id": show_id, "start_epoch": None,
                "queue": [{"kind": "episode", "id": ident, "title": title, "live": False, "ext": ep_ext, "skips": skips}],
            }

    slice_end = idx + (MAX_QUEUE if allow_queue else 1)
    queue = []
    for n, (s_num, ep) in enumerate(flat[idx:slice_end]):
        ep_id, ep_num, ep_raw_title, ep_ext = str(ep[0]), ep[1], ep[2], (ep[3] or "mp4")
        ep_sub = _ep_name(ep_raw_title)
        lbl = f"S{s_num}E{ep_num}" if ep_num is not None else f"S{s_num}"
        t_str = clean_text(title_override if n == 0 and title_override else f"{series_title} {lbl}" + (f" · {ep_sub}" if ep_sub else ""))
        queue.append({
            "kind": "episode",
            "id": ep_id,
            "title": t_str,
            "live": False,
            "ext": ep_ext,
            "skips": f"{show_id}/{ep_id}" if show_id and skips_on else "",
        })
    first = queue[0]
    return {
        "play_kind": "episode", "play_id": first["id"], "title": first["title"], "live": False,
        "room_kind": "episode", "room_id": first["id"], "show_id": show_id, "start_epoch": None,
        "queue": queue,
    }


def _play_src(origin, entry, pass_val):
    q = []
    if entry.get("ext"):
        q.append(("ext", entry["ext"]))
    if entry.get("start_epoch"):
        q.append(("start", str(entry["start_epoch"])))
    if pass_val:
        q.append(("p", pass_val))
    qs = urllib.parse.urlencode(q)
    return f"{origin}/idx/play/{entry['kind']}/{entry['id']}" + (f"?{qs}" if qs else "")


def tool_tvs(args, ctx):
    fresh = bool(args.get("fresh"))
    resp = _cast_request(ctx, "/devices?fresh=1" if fresh else "/devices", timeout=15)
    out = []
    for d in resp.get("devices") or ():
        entry = {
            "id": d["id"],
            "name": clean_text(d.get("name") or ""),
            "kind": d.get("kind"),
            "model": clean_text(d.get("model") or ""),
            "state": d.get("state") or "idle",
            "title": clean_text(d.get("title") or ""),
        }
        if str(d.get("id") or "").startswith("h"):
            entry["remote"] = True
            m = re.search(r"\s+\(([^()]+)\)$", entry["name"])
            if m:
                entry["house"] = m.group(1)
        out.append(entry)
    return {"tvs": out, "full": resp.get("full") or []}


def tool_play_on_tv(args, ctx):
    tv_id = str(args.get("tv") or "").strip()
    if not tv_id:
        raise ToolError("tv (device id from `tvs`) is required.")
    try:
        from_sec = max(0.0, float(args.get("from_sec") or 0.0))
    except (TypeError, ValueError):
        raise ToolError("from_sec must be a number of seconds.")

    resolved = _resolve_target(args, ctx, allow_queue=True)
    devs = _cast_request(ctx, "/devices", timeout=10).get("devices") or []
    dev = next((d for d in devs if d.get("id") == tv_id), None)
    if not dev:
        raise ToolError("No such TV. Call tvs(fresh=true) to refresh.")

    if dev.get("state") in ("playing", "paused", "buffering") and not bool(args.get("replace")):
        return {
            "ok": False,
            "needs_confirmation": True,
            "tv": dev["id"],
            "tv_name": clean_text(dev.get("name") or ""),
            "tv_kind": dev.get("kind"),
            "state": dev.get("state"),
            "playing": clean_text(dev.get("title") or "something"),
            "message": "This TV is already active. Ask the user to confirm before calling play_on_tv again with replace=true.",
        }

    room_q = urllib.parse.urlencode({"kind": resolved["room_kind"], "id": resolved["room_id"]})
    room = _cast_request(ctx, f"/room?{room_q}", timeout=5)
    if room.get("full") and not bool(args.get("force")):
        active_ids = {t.get("id") for t in (room.get("tvs") or ()) if isinstance(t, dict)}
        if tv_id not in active_ids:
            return {
                "ok": False,
                "connections_full": True,
                "max": room.get("max"),
                "tvs": room.get("tvs") or [],
                "message": "All provider connections for this playlist are in use. Ask the user whether to stop another TV first or pass force=true.",
            }

    who = ctx["who"]
    pass_val = ctx["access"].play_pass(who) if who.get("hash") else ""
    items = []
    for entry in resolved["queue"]:
        it = {
            "src": _play_src(ctx["origin"], entry, pass_val),
            "title": entry["title"],
            "live": entry["live"],
            "ref": {"kind": entry["kind"], "id": entry["id"], "title": entry["title"]},
        }
        if entry.get("skips"):
            it["skips"] = entry["skips"]
        items.append(it)

    play_q = urllib.parse.urlencode({"device": tv_id})
    t_start = 0.0 if items[0]["live"] else from_sec
    st = _cast_request(ctx, f"/play?{play_q}", method="POST", body={"items": items, "t": t_start}, timeout=90)
    if st.get("state") == "error":
        raise ToolError(clean_text(st.get("error") or "The TV could not start playback.", 240))

    res = {
        "ok": True,
        "tv": dev["id"],
        "tv_name": clean_text(dev.get("name") or ""),
        "tv_kind": dev.get("kind"),
        "state": st.get("state") or "playing",
        "title": clean_text(st.get("title") or items[0]["title"]),
    }
    if len(items) > 1:
        res["queued_after"] = len(items) - 1
    return res


def tool_tv_control(args, ctx):
    tv_id = str(args.get("tv") or "").strip()
    if not tv_id:
        raise ToolError("tv (device id) is required.")
    op = str(args.get("op") or "").strip().lower()
    if op not in ("play", "pause", "seek", "stop", "next", "volume", "mute"):
        raise ToolError("op must be one of: play, pause, seek, stop, next, volume, mute.")

    params = [("device", tv_id), ("op", op)]
    val = args.get("value")
    if op == "seek":
        try:
            sec = float(val)
        except (TypeError, ValueError):
            raise ToolError("value (seconds >= 0) is required for seek.")
        if sec < 0:
            raise ToolError("seek value must be >= 0.")
        params.append(("v", f"{sec:.3f}".rstrip("0").rstrip(".")))
    elif op == "volume":
        try:
            vol = float(val)
        except (TypeError, ValueError):
            raise ToolError("value (0.0 to 1.0) is required for volume.")
        if not (0.0 <= vol <= 1.0):
            raise ToolError("volume must be between 0 and 1.")
        params.append(("v", f"{vol:.3f}".rstrip("0").rstrip(".")))
    elif op == "mute":
        if val is None:
            raise ToolError("value (true/false or 1/0) is required for mute.")
        if isinstance(val, bool):
            m = val
        elif str(val).strip().lower() in ("1", "true", "on", "yes"):
            m = True
        elif str(val).strip().lower() in ("0", "false", "off", "no"):
            m = False
        else:
            raise ToolError("mute value must be true/false or 1/0.")
        params.append(("v", "1" if m else "0"))

    timeout = 90 if op in ("play", "seek", "next") else 15
    st = _cast_request(ctx, "/control?" + urllib.parse.urlencode(params), timeout=timeout)
    out = {"tv": tv_id, "state": st.get("state") or "idle"}
    for key in ("time", "duration", "volume", "muted"):
        if st.get(key) is not None:
            out[key] = st[key]
    for key in ("title", "next", "note"):
        if st.get(key):
            out[key] = clean_text(st[key])
    return out


def tool_share_link(args, ctx):
    resolved = _resolve_target(args, ctx, allow_queue=False)
    entry = resolved["queue"][0]
    who, access = ctx["who"], ctx["access"]
    only = f"{resolved['play_kind']}/{resolved['play_id']}"  # the link plays this and nothing else
    ttl_arg = str(args.get("for") or "").strip()

    key_ends = access.expires_of(who) if who.get("hash") else None
    if ttl_arg:
        if not who.get("hash"):
            raise ToolError("Timed share links aren't available when server auth is off.")
        try:
            secs = parse_ttl(ttl_arg)
        except ValueError as e:
            raise ToolError(str(e))
        expires = int(time.time()) + secs
        if key_ends:
            expires = min(expires, key_ends)
        pass_val = access.play_pass(who, expires, only)
    else:
        expires = key_ends
        pass_val = access.play_pass(who, None, only) if who.get("hash") else ""

    origin = ctx["origin"]
    play_url = _play_src(origin, entry, pass_val)
    show_id = resolved["show_id"]
    play_kind, play_id = resolved["play_kind"], resolved["play_id"]

    player_q = [("url", play_url), ("title", resolved["title"]), ("mode", "remux")]
    if play_kind != "episode" or show_id:
        art_path = f"series/{show_id}" if show_id else f"{'live' if play_kind == 'catchup' else play_kind}/{play_id}"
        player_q.append(("art", f"{origin}/idx/poster/{art_path}"))
    if show_id and play_kind == "episode":
        player_q.append(("show", show_id))

    url = f"{origin}/tv/player/?{urllib.parse.urlencode(player_q)}"
    out = {"url": url, "title": resolved["title"]}
    if expires:
        out["expires"] = int(expires)
    return out


def tool_watchlist(args, ctx):
    op = str(args.get("op") or "list").strip().lower()
    if op not in ("list", "add", "done", "remove"):
        raise ToolError("op must be one of: list, add, done, remove.")

    uid = ctx["who"]["id"]
    lists, state = ctx["lists"], ctx["state"]

    if op == "list":
        return {"items": lists.get(uid)}
    try:
        if op == "add":
            raw_text = str(args.get("text") or "").strip()
            if not raw_text:
                raise ToolError("text is required for op='add'.")
            url = None
            m = URL_RE.search(raw_text)
            if m:
                url = m[0]
                raw_text = (raw_text[:m.start()] + raw_text[m.end():]).strip()
            note = ctx["clip_title"](url) if url else None
            found = wantlist.match(raw_text, note, state.rows)
            item = lists.add(uid, raw_text, url, note, found if isinstance(found, dict) else None)
            return {"item": item, "say": wantlist.reply(item, found), "items": lists.get(uid)}
        item_id = str(args.get("item_id") or "").strip()
        if not item_id:
            raise ToolError("item_id is required.")
        if op == "done":
            done_val = args.get("done", True)
            if isinstance(done_val, str):
                done_val = done_val.strip().lower() not in ("0", "false", "off", "no")
            item = lists.update(uid, item_id, done=bool(done_val))
            return {"item": item, "items": lists.get(uid)}
        lists.remove(uid, item_id)
        return {"ok": True, "items": lists.get(uid)}
    except ValueError as e:
        raise ToolError(str(e))
    except KeyError:
        raise ToolError("Item not found on your watch list.")


# ---------------------------------------------------------------- tool registry & JSON-RPC dispatch

TOOLS = [
    {
        "name": "search",
        "description": "Search live TV channels (including what is on now and next), movies, and TV series on this slayarr server.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Title, channel, show, or keyword to search for."},
                "kind": {"type": "string", "enum": ["live", "movie", "series"], "description": "Optional catalog filter."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 15, "description": "Max results to return (default 8, max 15)."},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": tool_search,
    },
    {
        "name": "games",
        "description": "Find sports games, races, and fights across all leagues, with status, scores, odds, resolved live channel objects, and catch-up start times.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional team, school, mascot, abbreviation, fighter, driver, or league."},
                "when": {"type": "string", "enum": ["live", "today", "yesterday", "upcoming", "all"], "description": "Time window (default 'today')."},
                "league": {"type": "string", "description": "Optional league code such as nfl, ncaaf, nba, ncaab, ncaaw, nhl, mlb, f1, ufc."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Max games to return (default 15, max 30)."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": tool_games,
    },
    {
        "name": "episodes",
        "description": "List seasons and episodes for a TV series row ID, including episode IDs needed to play or share a specific episode.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Series row ID from `search`."},
                "season": {"type": "integer", "description": "Optional season number to filter by and include episode plots."},
            },
            "required": ["id"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": tool_episodes,
    },
    {
        "name": "tvs",
        "description": (
            "List TVs available for server-side casting. Every cast method (`roku`, `airplay`, `chromecast`) "
            "is listed as its own entry with its own `id`. If more than one entry matches a TV name and the user "
            "did not say which method to use, ask the user once instead of guessing. Entries without `remote` are "
            "at the server's home; entries with `remote: true` and `house` (shown as 'TV Name (House)') are TVs "
            "at another house connected via a slayarr railgun and can be cast to directly when requested."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "fresh": {"type": "boolean", "description": "Rescan the network for TVs before returning (default false)."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": tool_tvs,
    },
    {
        "name": "play_on_tv",
        "description": (
            "Start playing a live channel, movie, series/episode, or catch-up recording on a TV. "
            "For `series`, queues remaining episodes automatically with skip markers when enabled. "
            "Ask the user to confirm before passing `replace=true` if `needs_confirmation` is returned, "
            "or `force=true` if `connections_full` is returned."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tv": {"type": "string", "description": "Device ID from `tvs`."},
                "kind": {"type": "string", "enum": ["live", "movie", "series", "episode", "catchup"]},
                "id": {"type": "string", "description": "Channel, movie, series, or episode ID."},
                "series_id": {"type": "string", "description": "Optional series row ID when passing kind='episode' directly."},
                "season": {"type": "integer", "description": "Season number (with kind='series')."},
                "episode": {"type": "integer", "description": "Episode number (with kind='series')."},
                "from_sec": {"type": "number", "minimum": 0, "description": "Start position in seconds for non-live playback."},
                "start_epoch": {"type": "integer", "description": "Unix timestamp in seconds when kind='catchup'."},
                "title": {"type": "string", "description": "Optional display title override."},
                "replace": {"type": "boolean", "description": "Set true only after user confirms interrupting what is currently on the TV."},
                "force": {"type": "boolean", "description": "Set true only after user confirms exceeding provider connection limits."},
            },
            "required": ["tv", "kind", "id"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "handler": tool_play_on_tv,
    },
    {
        "name": "tv_control",
        "description": "Control playback on a TV (play, pause, seek, stop, next, volume, mute).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tv": {"type": "string", "description": "Device ID from `tvs`."},
                "op": {"type": "string", "enum": ["play", "pause", "seek", "stop", "next", "volume", "mute"]},
                "value": {"description": "Seconds for seek, 0..1 for volume, true/false or 1/0 for mute."},
            },
            "required": ["tv", "op"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "handler": tool_tv_control,
    },
    {
        "name": "share_link",
        "description": "Create a no-login `/tv/player/` share URL carrying a play pass for a friend to watch in their browser.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["live", "movie", "series", "episode", "catchup"]},
                "id": {"type": "string", "description": "Channel, movie, series, or episode ID."},
                "series_id": {"type": "string", "description": "Optional series row ID when passing kind='episode'."},
                "season": {"type": "integer", "description": "Season number (with kind='series')."},
                "episode": {"type": "integer", "description": "Episode number (with kind='series')."},
                "start_epoch": {"type": "integer", "description": "Unix timestamp in seconds when kind='catchup'."},
                "title": {"type": "string", "description": "Optional display title override."},
                "for": {"type": "string", "description": "Optional expiry duration such as '3h', '1d', or '1w'."},
            },
            "required": ["kind", "id"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": tool_share_link,
    },
    {
        "name": "watchlist",
        "description": "View or manage the caller's watch list (list, add, mark done, remove).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["list", "add", "done", "remove"], "description": "Watch list action (default 'list')."},
                "text": {"type": "string", "description": "Title, note, or URL to add when op='add'."},
                "item_id": {"type": "string", "description": "Item ID when op='done' or op='remove'."},
                "done": {"type": "boolean", "description": "Whether the item is watched (default true for op='done')."},
            },
            "required": ["op"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "handler": tool_watchlist,
    },
]
_BY_NAME = {t["name"]: t for t in TOOLS}
_TV_TOOLS = {"tvs", "play_on_tv", "tv_control"}


def tools_for(ctx):
    """Tool definitions visible to this caller (timed guests never see TV controls)."""
    out = []
    for t in TOOLS:
        if ctx.get("is_guest") and t["name"] in _TV_TOOLS:
            continue
        if t["name"] == "watchlist" and not ctx["access"].on("list"):
            continue
        out.append({k: t[k] for k in ("name", "description", "inputSchema", "annotations")})
    return out


def _err(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(msg, ctx):
    """Process one parsed JSON-RPC 2.0 request -> (http_status, response_dict_or_None, headers)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        req_id = msg.get("id") if isinstance(msg, dict) else None
        return 400, _err(req_id, -32600, "Invalid Request"), {}

    method = msg["method"]
    req_id = msg.get("id")
    params = msg.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        return 400, _err(req_id, -32602, "params must be an object"), {}

    if method == "notifications/initialized" or (method.startswith("notifications/") and "id" not in msg):
        return 202, None, {}

    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in VERSIONS else DEFAULT_VERSION
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "slayarr", "version": "1.0.0"},
                "instructions": INSTRUCTIONS,
            },
        }, {}

    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}, {}

    if method == "tools/list":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools_for(ctx)}}, {}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(name, str) or not isinstance(args, dict):
            return 400, _err(req_id, -32602, "name must be a string and arguments an object"), {}
        spec = _BY_NAME.get(name)
        if not spec:
            return 400, _err(req_id, -32602, f"Unknown tool: {name}"), {}

        try:
            if ctx.get("is_guest") and name in _TV_TOOLS:
                raise ToolError("Timed guest keys cannot view or control TVs in the house.")
            if name == "watchlist" and not ctx["access"].on("list"):
                raise ToolError("Watch lists are switched off on this server.")
            data = spec["handler"](args, ctx)
            is_err = False
        except ToolError as e:
            data = {"error": str(e)}
            is_err = True

        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                **({"isError": True} if is_err else {}),
            },
        }, {}

    return 400, _err(req_id, -32601, f"Method not found: {method}"), {}
