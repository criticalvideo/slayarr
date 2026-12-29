"""Autocast sports scoreboard artwork (1920x1080 dark SVG) and on-demand live TS HLS.

Renders the scoreboard from the indexer's /ticker/data?rule=<id> payload as a crisp 1920x1080
SVG with embedded base64 team logos, team-color radial glows, hero next-game card, live and
upcoming two-column grid, corner clock + weather pill, and a +-8px minute-by-minute pixel shift
for OLED burn-in protection. Rasterizes via rsvg-convert (with an ffmpeg drawtext fallback) and
encodes one 60s minute batch (10 x 6s H.264 + silent AAC MPEG-TS segments) on demand with
monotonic PTS — no 24/7 ffmpeg process and zero MAX_SESSIONS slots.

Token rule (shared with indexer):
  Indexer signs each rule with its existing DATA_DIR/link_secret (ACCESS.secret):
    token = hmac.new(ACCESS.secret, f"ticker:{rule_id}".encode(), hashlib.sha256).hexdigest()[:24]
  and returns "token" in the local-only GET /ticker/data?rule=<id> response.
  Remux verifies the request's <token> against that value (fail-closed if missing/empty).

Stdlib only.
"""

import base64
import collections
import datetime as dt
import hashlib
import hmac
import http.client
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape as _xml_escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WIDTH = 1920
HEIGHT = 1080
TICKER_BAR_H = 56
TICKER_BAR_Y = HEIGHT - TICKER_BAR_H  # 1024
TICKER_FPS = 30
TICKER_TARGET_PX_PER_SEC = 110.0
MAX_RIBBON_TILE_W = 24000  # keep each rsvg-convert tile safely under Cairo's 32767px surface limit
LIVE_DOT_X = 100
LIVE_DOT_Y = 446
SEG_DUR = 6
SEGS_PER_MIN = 10  # 60 / SEG_DUR
WINDOW = 5         # 5 x 6s = 30s live sliding window
RULE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SEG_RE = re.compile(r"^seg(\d+)\.ts$")
HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
SAFE_DATA_URI_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp|svg\+xml);base64,[A-Za-z0-9+/=\s]+$")

NEUTRAL_A = "#3b4c6b"
NEUTRAL_H = "#475569"
FONT_STACK = "'Inter', 'DejaVu Sans', sans-serif"

_LOGO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.svg")
try:
    with open(_LOGO_PATH, "rb") as _f:
        _BRAND_LOGO_URI = "data:image/svg+xml;base64," + base64.b64encode(_f.read()).decode("ascii")
except OSError:
    _BRAND_LOGO_URI = ""

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
_FALLBACK_FONT_CANDIDATES = [
    os.environ.get("FILL_FONT", ""),
    "/usr/share/fonts/opentype/inter/Inter-Bold.otf",
    "/usr/share/fonts/truetype/inter/Inter-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Menlo.ttc",
]
FALLBACK_FONT = next((p for p in _FALLBACK_FONT_CANDIDATES if p and os.path.exists(p)), "")


class TickerError(Exception):
    """Base error for ticker operations."""


class TickerBadInput(TickerError):
    """Malformed rule id or parameters."""


class TickerNotFound(TickerError):
    """Rule not found on indexer or segment outside live window."""


class TickerCancelled(TickerError):
    """Caller cancelled before or during rendering."""


class TickerTimeout(TickerError):
    """Subprocess or upstream exceeded its time budget."""


class TickerForbidden(TickerError):
    """Missing, empty, or mismatched ticker token."""


class TickerUpstreamError(TickerError):
    """Failed to fetch scoreboard data from the local indexer."""


# ---------------------------------------------------------------- token

def make_token(rule_id, secret):
    """Opaque 24-hex HMAC token tying a ticker URL to rule_id using a non-empty signing secret."""
    key = secret.encode("utf-8") if isinstance(secret, str) else (bytes(secret) if isinstance(secret, (bytes, bytearray)) else b"")
    if not key:
        raise ValueError("signing secret must be non-empty")
    return hmac.new(key, f"ticker:{rule_id}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def check_token(rule_id, token, secret):
    """Constant-time verification of <token> for <rule_id>; rejects empty signing secrets."""
    key = secret.encode("utf-8") if isinstance(secret, str) else (bytes(secret) if isinstance(secret, (bytes, bytearray)) else b"")
    if not key or not (isinstance(rule_id, str) and isinstance(token, str)):
        return False
    if not (RULE_RE.fullmatch(rule_id) and TOKEN_RE.fullmatch(token)):
        return False
    return hmac.compare_digest(token, hmac.new(key, f"ticker:{rule_id}".encode("utf-8"), hashlib.sha256).hexdigest()[:24])


# ---------------------------------------------------------------- helpers

def _esc(val):
    if val is None:
        return ""
    # Strip control chars that are invalid in XML 1.0
    s = "".join(ch for ch in str(val) if ch >= " " or ch in "\t\n\r")
    return _xml_escape(s, {'"': "&quot;", "'": "&apos;"})


def _trunc(val, n):
    s = " ".join(str(val or "").split())
    if len(s) <= n:
        return s
    return s[: max(1, n - 1)].rstrip() + "…"


def _text_w(text, font_size, bold=False):
    """Conservative pixel width estimate for Inter / DejaVu Sans."""
    w = 0.0
    for ch in str(text or ""):
        if ch in " Il1i!|.,:;'-":
            w += 0.34
        elif ch in "MWmw@#%&":
            w += 0.88
        elif ch.isupper() or ch.isdigit():
            w += 0.68
        else:
            w += 0.56
    return int(math.ceil(w * font_size * (1.06 if bold else 1.0)))


def _hex_color(val, fallback):
    if not isinstance(val, str):
        return fallback
    m = HEX_COLOR_RE.fullmatch(val.strip())
    return f"#{m[1].upper()}" if m else fallback


def _safe_logo(val):
    if isinstance(val, str) and len(val) < 512_000 and SAFE_DATA_URI_RE.fullmatch(val.strip()):
        return val.strip()
    return ""


def _tz(name):
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except ZoneInfoNotFoundError:
            pass
    return ZoneInfo("UTC")


def _fmt_time(ts, tz):
    try:
        t = dt.datetime.fromtimestamp(float(ts), tz=tz)
        h = t.hour % 12 or 12
        ampm = "AM" if t.hour < 12 else "PM"
        return f"{h}:{t.minute:02d} {ampm}"
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _fmt_date(now, tz):
    t = dt.datetime.fromtimestamp(float(now), tz=tz)
    return t.strftime("%a %b ") + str(t.day)


def _int_score(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _valid_rank(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        r = int(str(v).strip())
        return r if 1 <= r <= 99 else None
    except (TypeError, ValueError):
        return None


def pixel_shift(minute_idx):
    """Deterministic +-8px burn-in shift keyed by minute index."""
    # Lissajous walk over 36 minutes, strictly bounded to [-8, 8].
    angle = (int(minute_idx) % 36) * (2.0 * math.pi / 36.0)
    dx = max(-8, min(8, round(8.0 * math.sin(angle))))
    dy = max(-8, min(8, round(8.0 * math.cos(angle * 2.0))))
    return dx, dy


def _page_slice(games, minute_idx, per_page=3):
    """Return (page_games, page_num, total_pages) rotating by minute."""
    if not games:
        return [], 1, 1
    total_pages = (len(games) + per_page - 1) // per_page
    page_idx = int(minute_idx) % total_pages
    start = page_idx * per_page
    return games[start : start + per_page], page_idx + 1, total_pages


def _page_badge_svg(x, page_num, total_pages):
    """Subtle 1/N pill badge beside a column header when there is more than one page."""
    if total_pages <= 1:
        return ""
    label = f"{page_num}/{total_pages}"
    w = max(52, int(len(label) * 9.5 + 24))
    return (
        f'<rect x="{x}" y="433" width="{w}" height="26" rx="13" '
        f'fill="#131c2e" stroke="#243147" stroke-width="1"/>'
        f'<text x="{x + w / 2:.1f}" y="451" text-anchor="middle" font-family="{FONT_STACK}" '
        f'font-size="15" font-weight="600" fill="#94a3b8" letter-spacing="0.6">{_esc(label)}</text>'
    )


# ---------------------------------------------------------------- SVG artwork

def _weather_icon_svg(icon, x, y):
    """Minimalist 28x28 white/amber weather glyph matching indexer/weather.py icon names."""
    ic = str(icon or "").strip().lower()
    if ic == "sun":
        return (
            f'<g transform="translate({x},{y})">'
            f'<circle cx="14" cy="14" r="6" fill="#fbbf24"/>'
            f'<g stroke="#fbbf24" stroke-width="2" stroke-linecap="round">'
            f'<line x1="14" y1="2" x2="14" y2="5"/><line x1="14" y1="23" x2="14" y2="26"/>'
            f'<line x1="2" y1="14" x2="5" y2="14"/><line x1="23" y1="14" x2="26" y2="14"/>'
            f'<line x1="5.5" y1="5.5" x2="7.7" y2="7.7"/><line x1="20.3" y1="20.3" x2="22.5" y2="22.5"/>'
            f'<line x1="22.5" y1="5.5" x2="20.3" y2="7.7"/><line x1="7.7" y1="20.3" x2="5.5" y2="22.5"/>'
            f'</g></g>'
        )
    if ic == "partly":
        return (
            f'<g transform="translate({x},{y})">'
            f'<circle cx="18" cy="10" r="4.5" fill="#fbbf24"/>'
            f'<path d="M8 22h11a4.5 4.5 0 0 0 .5-8.97A6 6 0 0 0 7.8 11.5 4.5 4.5 0 0 0 8 22z" fill="#f8fafc"/>'
            f'</g>'
        )
    if ic == "rain":
        return (
            f'<g transform="translate({x},{y})">'
            f'<path d="M7 18h13a4 4 0 0 0 .4-7.98A5.5 5.5 0 0 0 9.6 8.8 4 4 0 0 0 7 18z" fill="#cbd5e1"/>'
            f'<g stroke="#60a5fa" stroke-width="2" stroke-linecap="round">'
            f'<line x1="9" y1="21" x2="7.5" y2="25"/><line x1="14" y1="21" x2="12.5" y2="25"/>'
            f'<line x1="19" y1="21" x2="17.5" y2="25"/>'
            f'</g></g>'
        )
    if ic == "snow":
        return (
            f'<g transform="translate({x},{y})">'
            f'<path d="M7 17h13a4 4 0 0 0 .4-7.98A5.5 5.5 0 0 0 9.6 7.8 4 4 0 0 0 7 17z" fill="#e2e8f0"/>'
            f'<circle cx="9" cy="22" r="1.6" fill="#93c5fd"/>'
            f'<circle cx="14" cy="24" r="1.6" fill="#93c5fd"/>'
            f'<circle cx="19" cy="22" r="1.6" fill="#93c5fd"/>'
            f'</g>'
        )
    if ic == "storm":
        return (
            f'<g transform="translate({x},{y})">'
            f'<path d="M7 17h13a4 4 0 0 0 .4-7.98A5.5 5.5 0 0 0 9.6 7.8 4 4 0 0 0 7 17z" fill="#94a3b8"/>'
            f'<polygon points="15,17 11,23 14.2,23 12.8,27 18,20.5 14.8,20.5" fill="#fbbf24"/>'
            f'</g>'
        )
    if ic == "fog":
        return (
            f'<g transform="translate({x},{y})" stroke="#94a3b8" stroke-width="2.2" stroke-linecap="round">'
            f'<line x1="4" y1="9" x2="24" y2="9"/>'
            f'<line x1="2" y1="15" x2="22" y2="15"/>'
            f'<line x1="6" y1="21" x2="24" y2="21"/>'
            f'</g>'
        )
    # Default: cloud
    return (
        f'<g transform="translate({x},{y})">'
        f'<path d="M7 21h13.5a4.5 4.5 0 0 0 .4-8.98A6 6 0 0 0 9.4 10.6 4.5 4.5 0 0 0 7 21z" fill="#e2e8f0"/>'
        f'</g>'
    )


def _logo_svg(team, x, y, size, fallback_color):
    """Embedded base64 logo image, or a crisp colored monogram badge when unavailable."""
    logo = _safe_logo(team.get("logo") if isinstance(team, dict) else "")
    if logo:
        return f'<image x="{x}" y="{y}" width="{size}" height="{size}" preserveAspectRatio="xMidYMid meet" href="{logo}"/>'
    col = _hex_color(team.get("color") if isinstance(team, dict) else "", fallback_color)
    raw_abbr = "".join(str((team.get("abbr") or team.get("name") or "?") if isinstance(team, dict) else "?").split())
    abbr = raw_abbr[:4].upper()
    cx = x + size / 2
    cy = y + size / 2
    r = size / 2
    fs = max(10, int(size * (0.34 if len(abbr) <= 3 else 0.27)))
    return (
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{col}" fill-opacity="0.88" '
        f'stroke="#ffffff" stroke-opacity="0.18" stroke-width="1.5"/>'
        f'<text x="{cx:.1f}" y="{cy + fs * 0.36:.1f}" text-anchor="middle" '
        f'font-family="{FONT_STACK}" font-size="{fs}" font-weight="800" fill="#f8fafc">{_esc(abbr)}</text>'
    )


def _hero_svg(game, now, tz, leagues):
    """Top hero card (x=90, y=152, w=1740, h=248)."""
    x, y, w, h = 90, 152, 1740, 248
    if not isinstance(game, dict):
        lg_text = " · ".join(str(x).upper() for x in (leagues or [])[:8]) if isinstance(leagues, list) else ""
        return "", (
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22" fill="#101726" stroke="#243147" stroke-width="1.5"/>'
            f'<text x="960" y="{y + 114}" text-anchor="middle" font-family="{FONT_STACK}" font-size="38" '
            f'font-weight="700" fill="#cbd5e1">No games scheduled right now</text>'
            + (f'<text x="960" y="{y + 160}" text-anchor="middle" font-family="{FONT_STACK}" font-size="22" '
               f'font-weight="500" fill="#64748b">{_esc(lg_text)}</text>' if lg_text else "")
        )

    a = game.get("a") if isinstance(game.get("a"), dict) else {}
    home = game.get("h") if isinstance(game.get("h"), dict) else {}
    r = game.get("r") if isinstance(game.get("r"), dict) else None
    col_a = _hex_color(a.get("color"), NEUTRAL_A)
    col_h = _hex_color(home.get("color"), NEUTRAL_H)
    st = str(game.get("st") or "pre").lower()
    tv = _trunc(game.get("tv") or "", 18)
    odds = _trunc(game.get("o") or "", 36)
    start_str = _fmt_time(game.get("t"), tz) or _trunc(game.get("d") or "", 20)

    defs = (
        f'<clipPath id="hero-clip"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22"/></clipPath>'
        f'<radialGradient id="hero-glow-a" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="{col_a}" stop-opacity="0.45"/>'
        f'<stop offset="55%" stop-color="{col_a}" stop-opacity="0.14"/>'
        f'<stop offset="100%" stop-color="{col_a}" stop-opacity="0"/>'
        f'</radialGradient>'
        f'<radialGradient id="hero-glow-h" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="{col_h}" stop-opacity="0.45"/>'
        f'<stop offset="55%" stop-color="{col_h}" stop-opacity="0.14"/>'
        f'<stop offset="100%" stop-color="{col_h}" stop-opacity="0"/>'
        f'</radialGradient>'
    )

    # Top-left badge text inside hero
    badge_accent = "#f59e0b"
    if st == "in":
        badge_accent = "#34d399"
        d_txt = _trunc(game.get("d") or "LIVE", 24).upper()
        badge_main = f"LIVE NOW · {d_txt}"
    elif st == "post":
        badge_accent = "#94a3b8"
        badge_main = "RECENT FINAL"
    else:
        mins = None
        try:
            mins = int(round((float(game.get("t")) - float(now)) / 60.0))
        except (TypeError, ValueError):
            pass
        if mins is not None and 1 <= mins <= 90:
            badge_main = f"NEXT UP ON THIS TV · STARTS IN {mins} MIN"
        elif mins is not None and mins <= 0:
            badge_main = "NEXT UP ON THIS TV · STARTING SOON"
        elif start_str:
            badge_main = f"NEXT UP ON THIS TV · {start_str.upper()}"
        else:
            badge_main = "NEXT UP ON THIS TV"

    badge_full = badge_main + (f" · {tv.upper()}" if tv else "")
    badge_w = min(w - 72, max(200, int(len(badge_full) * 10.1 + 42)))
    badge_svg = (
        f'<rect x="{x + 36}" y="{y + 26}" width="{badge_w}" height="38" rx="19" '
        f'fill="#161f33" fill-opacity="0.88" stroke="#2a3954" stroke-width="1"/>'
        f'<text x="{x + 56}" y="{y + 51}" font-family="{FONT_STACK}" font-size="17" font-weight="700" letter-spacing="0.8">'
        f'<tspan fill="{badge_accent}">{_esc(badge_main)}</tspan>'
        + (f'<tspan fill="#64748b" dx="7">·</tspan><tspan fill="#60a5fa" dx="7">{_esc(tv.upper())}</tspan>' if tv else "")
        + '</text>'
    )

    if r and not (a or home):
        ev = _trunc(r.get("ev") or "Upcoming Event", 42)
        sub = " · ".join(p for p in (_trunc(r.get("ses") or "", 24), _trunc(r.get("at") or "", 28), start_str) if p)
        body = (
            f'<text x="960" y="{y + 150}" text-anchor="middle" font-family="{FONT_STACK}" '
            f'font-size="48" font-weight="800" fill="#ffffff">{_esc(ev)}</text>'
            f'<text x="960" y="{y + 198}" text-anchor="middle" font-family="{FONT_STACK}" '
            f'font-size="24" font-weight="500" fill="#94a3b8">{_esc(sub)}</text>'
        )
    else:
        name_a = _trunc(a.get("name") or a.get("abbr") or "AWAY", 18).upper()
        name_h = _trunc(home.get("name") or home.get("abbr") or "HOME", 18).upper()
        fs_a = 56 if len(name_a) <= 11 else (46 if len(name_a) <= 15 else 38)
        fs_h = 56 if len(name_h) <= 11 else (46 if len(name_h) <= 15 else 38)
        ra, rh = _valid_rank(a.get("rank")), _valid_rank(home.get("rank"))
        rec_a = ((f"#{ra}  " if ra else "") + _trunc(a.get("rec") or "", 14)).strip()
        rec_h = ((f"#{rh}  " if rh else "") + _trunc(home.get("rec") or "", 14)).strip()

        sa, sh = _int_score(a.get("score")), _int_score(home.get("score"))
        if st in ("in", "post") and sa is not None and sh is not None:
            center_top = (
                f'<text x="960" y="{y + 148}" text-anchor="middle" font-family="{FONT_STACK}" '
                f'font-size="54" font-weight="800" fill="#ffffff">{sa}  –  {sh}</text>'
            )
            meta_txt = _trunc(game.get("d") or ("FINAL" if st == "post" else "LIVE"), 34)
        else:
            center_top = (
                f'<text x="960" y="{y + 144}" text-anchor="middle" font-family="{FONT_STACK}" '
                f'font-size="36" font-weight="700" fill="#94a3b8" letter-spacing="2">VS</text>'
            )
            meta_parts = [p for p in (start_str, odds) if p]
            meta_txt = " · ".join(meta_parts)

        meta_svg = ""
        if meta_txt:
            mw = min(520, max(160, int(len(meta_txt) * 11.4 + 44)))
            meta_svg = (
                f'<rect x="{960 - mw / 2:.1f}" y="{y + 168}" width="{mw}" height="40" rx="20" '
                f'fill="#141c2d" fill-opacity="0.9" stroke="#26334a" stroke-width="1"/>'
                f'<text x="960" y="{y + 195}" text-anchor="middle" font-family="{FONT_STACK}" '
                f'font-size="20" font-weight="500" fill="#94a3b8">{_esc(meta_txt)}</text>'
            )

        body = (
            _logo_svg(a, x + 36, y + 96, 98, col_a)
            + f'<text x="{x + 164}" y="{y + 144}" font-family="{FONT_STACK}" font-size="{fs_a}" '
              f'font-weight="800" fill="#ffffff" letter-spacing="-0.5">{_esc(name_a)}</text>'
            + (f'<text x="{x + 166}" y="{y + 186}" font-family="{FONT_STACK}" font-size="24" '
               f'font-weight="500" fill="#94a3b8">{_esc(rec_a)}</text>' if rec_a else "")
            + center_top + meta_svg
            + _logo_svg(home, x + w - 134, y + 96, 98, col_h)
            + f'<text x="{x + w - 164}" y="{y + 144}" text-anchor="end" font-family="{FONT_STACK}" '
              f'font-size="{fs_h}" font-weight="800" fill="#ffffff" letter-spacing="-0.5">{_esc(name_h)}</text>'
            + (f'<text x="{x + w - 166}" y="{y + 186}" text-anchor="end" font-family="{FONT_STACK}" '
               f'font-size="24" font-weight="500" fill="#94a3b8">{_esc(rec_h)}</text>' if rec_h else "")
        )

    svg = (
        f'<g clip-path="url(#hero-clip)">'
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#101726"/>'
        f'<ellipse cx="{x + 340}" cy="{y + 148}" rx="460" ry="200" fill="url(#hero-glow-a)"/>'
        f'<ellipse cx="{x + w - 340}" cy="{y + 148}" rx="460" ry="200" fill="url(#hero-glow-h)"/>'
        f'</g>'
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22" fill="none" stroke="#243147" stroke-width="1.5"/>'
        f'{badge_svg}{body}'
    )
    return defs, svg


def _game_card_svg(game, x, y, w, h, tz, card_id, is_live=False, is_final=False):
    """Single compact game card in the two-column grid (850x156)."""
    if not isinstance(game, dict):
        return "", ""
    lg = _trunc(game.get("lg") or "", 10).upper()
    a = game.get("a") if isinstance(game.get("a"), dict) else {}
    home = game.get("h") if isinstance(game.get("h"), dict) else {}
    r = game.get("r") if isinstance(game.get("r"), dict) else None
    col_a = _hex_color(a.get("color"), NEUTRAL_A)
    col_h = _hex_color(home.get("color"), NEUTRAL_H)
    tv = _trunc(game.get("tv") or "", 14)

    clip_id = f"card-clip-{card_id}"
    sa, sh = _int_score(a.get("score")), _int_score(home.get("score"))
    show_scores = (is_live or is_final) and sa is not None and sh is not None
    nm_clip_w = 278 if show_scores else 368
    defs = (
        f'<clipPath id="{clip_id}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/></clipPath>'
        f'<clipPath id="{clip_id}-nm"><rect x="{x + 74}" y="{y + 44}" width="{nm_clip_w}" height="{h - 48}"/></clipPath>'
    )

    # Card base + subtle 4px team-color left accent bar
    parts = [
        f'<g clip-path="url(#{clip_id})">',
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#101726"/>',
        f'<rect x="{x}" y="{y}" width="5" height="{h / 2:.1f}" fill="{col_a}" fill-opacity="0.85"/>',
        f'<rect x="{x}" y="{y + h / 2:.1f}" width="5" height="{h / 2:.1f}" fill="{col_h}" fill-opacity="0.85"/>',
        '</g>',
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="none" stroke="#202c40" stroke-width="1.2"/>',
    ]

    # League pill
    if lg:
        lw = max(56, int(len(lg) * 11 + 26))
        parts.append(
            f'<rect x="{x + 24}" y="{y + 16}" width="{lw}" height="28" rx="14" '
            f'fill="#182235" stroke="#26334a" stroke-width="1"/>'
            f'<text x="{x + 24 + lw / 2:.1f}" y="{y + 35}" text-anchor="middle" '
            f'font-family="{FONT_STACK}" font-size="14" font-weight="700" fill="#94a3b8" letter-spacing="0.6">'
            f'{_esc(lg)}</text>'
        )

    if r and not (a or home):
        ev = _trunc(r.get("ev") or "Event", 32)
        sub = " · ".join(p for p in (_trunc(r.get("ses") or "", 20), _trunc(r.get("at") or "", 20)) if p)
        parts.append(
            f'<text x="{x + 26}" y="{y + 84}" font-family="{FONT_STACK}" font-size="25" '
            f'font-weight="600" fill="#f8fafc">{_esc(ev)}</text>'
            f'<text x="{x + 26}" y="{y + 122}" font-family="{FONT_STACK}" font-size="20" '
            f'font-weight="500" fill="#94a3b8">{_esc(sub)}</text>'
        )
    else:
        a_lead = show_scores and sa >= sh
        h_lead = show_scores and sh >= sa

        for idx, (tm, sc, lead, col) in enumerate(((a, sa, a_lead, col_a), (home, sh, h_lead, col_h))):
            ry = y + (56 if idx == 0 else 102)
            parts.append(_logo_svg(tm, x + 26, ry, 34, col))
            rk = _valid_rank(tm.get("rank"))
            raw_rec = tm.get("rec")
            rec = _trunc(raw_rec, 10) if isinstance(raw_rec, str) and raw_rec.strip() else ""
            # Budget team name width so name + muted record never collide with the score column
            avail_w = (nm_clip_w - 6)
            if rk:
                avail_w -= _text_w(f"#{rk}", 24, bold=True) + 8
            if rec:
                avail_w -= _text_w(rec, 17, bold=False) + 10
            raw_nm = " ".join(str(tm.get("name") or tm.get("abbr") or "TBD").split())
            nm = _trunc(raw_nm, max(6, int(avail_w / 14.0)))
            while len(nm) > 6 and _text_w(nm, 24, bold=True) > avail_w:
                nm = _trunc(raw_nm, len(nm) - 1)
            name_fill = "#f8fafc" if (not show_scores or lead) else "#94a3b8"
            name_wt = "600" if (not show_scores or lead) else "500"
            spans = []
            if rk:
                spans.append(f'<tspan fill="#64748b" font-weight="600">#{rk}</tspan><tspan dx="8">{_esc(nm)}</tspan>')
            else:
                spans.append(_esc(nm))
            if rec:
                spans.append(f'<tspan dx="10" font-size="17" font-weight="500" fill="#64748b">{_esc(rec)}</tspan>')
            parts.append(
                f'<text x="{x + 74}" y="{ry + 25}" clip-path="url(#{clip_id}-nm)" font-family="{FONT_STACK}" '
                f'font-size="24" font-weight="{name_wt}" fill="{name_fill}">{"".join(spans)}</text>'
            )
            if show_scores:
                sc_fill = "#ffffff" if lead else "#94a3b8"
                parts.append(
                    f'<text x="{x + 412}" y="{ry + 27}" text-anchor="end" font-family="{FONT_STACK}" '
                    f'font-size="29" font-weight="700" fill="{sc_fill}">{sc}</text>'
                )

    # Right-side status / start time
    rx = x + w - 28
    ry_mid = y + 96
    if is_live:
        d_txt = _trunc(game.get("d") or "LIVE", 18)
        parts.append(
            f'<text x="{rx}" y="{ry_mid}" text-anchor="end" font-family="{FONT_STACK}" font-size="22">'
            f'<tspan fill="#34d399" font-weight="600">{_esc(d_txt)}</tspan>'
            + (f'<tspan fill="#475569" dx="8">·</tspan><tspan fill="#94a3b8" font-weight="500" dx="8">{_esc(tv)}</tspan>' if tv else "")
            + '</text>'
        )
    elif is_final:
        d_txt = _trunc(game.get("d") or "Final", 16)
        parts.append(
            f'<text x="{rx}" y="{ry_mid}" text-anchor="end" font-family="{FONT_STACK}" font-size="22">'
            f'<tspan fill="#cbd5e1" font-weight="600">{_esc(d_txt)}</tspan>'
            + (f'<tspan fill="#475569" dx="8">·</tspan><tspan fill="#94a3b8" font-weight="500" dx="8">{_esc(tv)}</tspan>' if tv else "")
            + '</text>'
        )
    else:
        st_str = _fmt_time(game.get("t"), tz) or _trunc(game.get("d") or "", 14)
        odds = _trunc((game.get("o") or "").split("·")[0].strip(), 18)
        meta = " · ".join(p for p in (st_str, tv, odds) if p)
        parts.append(
            f'<text x="{rx}" y="{ry_mid}" text-anchor="end" font-family="{FONT_STACK}" font-size="21" '
            f'font-weight="500" fill="#94a3b8">{_esc(meta)}</text>'
        )

    return defs, "".join(parts)


def _ribbon_games(data):
    """Deduplicated list of all games across live, upcoming, recent, and next_game for the bottom ribbon."""
    if not isinstance(data, dict):
        return []
    out = []
    seen = set()
    for key in ("live", "upcoming", "recent"):
        for g in (data.get(key) or []):
            if not isinstance(g, dict):
                continue
            gid = g.get("id")
            if gid and gid in seen:
                continue
            if gid:
                seen.add(gid)
            out.append(g)
    ng = data.get("next_game")
    if isinstance(ng, dict):
        gid = ng.get("id")
        if not gid or gid not in seen:
            out.append(ng)
    return out


def _ribbon_item_svg(game, x, tz):
    """Render one Glance-style game item in the 56px bottom ribbon; returns (svg_fragment, width_px)."""
    cx = x + 16
    parts = []
    lg = _trunc(game.get("lg") or "", 8).upper()
    if lg:
        pw = max(40, _text_w(lg, 12, bold=True) + 16)
        parts.append(
            f'<rect x="{cx}" y="16" width="{pw}" height="24" rx="12" '
            f'fill="#182235" stroke="#26334a" stroke-width="1"/>'
            f'<text x="{cx + pw / 2:.1f}" y="32" text-anchor="middle" '
            f'font-family="{FONT_STACK}" font-size="12" font-weight="700" fill="#94a3b8" letter-spacing="0.5">'
            f'{_esc(lg)}</text>'
        )
        cx += pw + 10

    a = game.get("a") if isinstance(game.get("a"), dict) else {}
    home = game.get("h") if isinstance(game.get("h"), dict) else {}
    r = game.get("r") if isinstance(game.get("r"), dict) else None
    st = str(game.get("st") or "pre").lower()

    if r and not (a or home):
        ev = _trunc(r.get("ev") or "Event", 22)
        parts.append(
            f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="18" '
            f'font-weight="700" fill="#f8fafc">{_esc(ev)}</text>'
        )
        cx += _text_w(ev, 18, bold=True) + 10
    else:
        col_a = _hex_color(a.get("color"), NEUTRAL_A)
        col_h = _hex_color(home.get("color"), NEUTRAL_H)
        abbr_a = _trunc(a.get("abbr") or a.get("name") or "TBD", 6).upper()
        abbr_h = _trunc(home.get("abbr") or home.get("name") or "TBD", 6).upper()
        sa, sh = _int_score(a.get("score")), _int_score(home.get("score"))
        show_sc = st in ("in", "post") and sa is not None and sh is not None
        a_lead = show_sc and sa >= sh
        h_lead = show_sc and sh >= sa

        # Away team dot + abbr (+ score)
        parts.append(f'<circle cx="{cx + 4.5:.1f}" cy="28" r="4.5" fill="{col_a}"/>')
        cx += 13
        a_fill = "#f8fafc" if (not show_sc or a_lead) else "#94a3b8"
        parts.append(
            f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="18" '
            f'font-weight="700" fill="{a_fill}">{_esc(abbr_a)}</text>'
        )
        cx += _text_w(abbr_a, 18, bold=True)
        if show_sc:
            cx += 6
            sc_a = str(sa)
            parts.append(
                f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="19" '
                f'font-weight="800" fill="{"#ffffff" if a_lead else "#94a3b8"}">{sc_a}</text>'
            )
            cx += _text_w(sc_a, 19, bold=True)

        # Separator
        sep = "–" if show_sc else "@"
        cx += 7
        parts.append(
            f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="16" '
            f'font-weight="600" fill="#475569">{sep}</text>'
        )
        cx += _text_w(sep, 16, bold=True) + 7

        # Home team dot + abbr (+ score)
        parts.append(f'<circle cx="{cx + 4.5:.1f}" cy="28" r="4.5" fill="{col_h}"/>')
        cx += 13
        h_fill = "#f8fafc" if (not show_sc or h_lead) else "#94a3b8"
        parts.append(
            f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="18" '
            f'font-weight="700" fill="{h_fill}">{_esc(abbr_h)}</text>'
        )
        cx += _text_w(abbr_h, 18, bold=True)
        if show_sc:
            cx += 6
            sc_h = str(sh)
            parts.append(
                f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="19" '
                f'font-weight="800" fill="{"#ffffff" if h_lead else "#94a3b8"}">{sc_h}</text>'
            )
            cx += _text_w(sc_h, 19, bold=True)
        cx += 10

    # Status / start time + optional TV channel
    tv = _trunc(game.get("tv") or "", 10)
    if st == "in":
        st_txt = _trunc(game.get("d") or "LIVE", 14)
        st_col = "#34d399"
        st_wt = "600"
    elif st == "post":
        st_txt = _trunc(game.get("d") or "Final", 12)
        st_col = "#94a3b8"
        st_wt = "500"
    else:
        st_txt = _fmt_time(game.get("t"), tz) or _trunc(game.get("d") or "", 12)
        st_col = "#94a3b8"
        st_wt = "500"

    if st_txt:
        parts.append(
            f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="16" '
            f'font-weight="{st_wt}" fill="{st_col}">{_esc(st_txt)}</text>'
        )
        cx += _text_w(st_txt, 16, bold=(st_wt == "600"))
    if tv and st != "post":
        if st_txt:
            cx += 8
        parts.append(
            f'<text x="{cx}" y="34" font-family="{FONT_STACK}" font-size="15" '
            f'font-weight="600" fill="#60a5fa">{_esc(tv)}</text>'
        )
        cx += _text_w(tv, 15, bold=True)

    cx += 16
    parts.append(f'<line x1="{cx}" y1="15" x2="{cx}" y2="41" stroke="#1e293b" stroke-width="1.5"/>')
    cx += 2
    return "".join(parts), cx - x


def _ribbon_page(widths, minute):
    """(first item, how many) of a long line for this minute. A line much longer than a minute's reading
    is shown a part a minute, each cut between two games, so it moves at the same easy pace however
    many games there are. The parts take turns by the clock."""
    total, full = sum(widths), TICKER_TARGET_PX_PER_SEC * SEG_DUR * SEGS_PER_MIN
    n = max(1, round(total / full))
    starts, x = [0], 0
    for i, w in enumerate(widths):
        if len(starts) < n and x >= total * len(starts) / n:
            starts.append(i)
        x += w
    k = minute % len(starts)
    end = starts[k + 1] if k + 1 < len(starts) else len(widths)
    return starts[k], end - starts[k]


def _ribbon_cycle_svg(data, now=None):
    """Build one cycle of the 56px bottom ribbon: every game, or this minute's part of a long line
    (_ribbon_page). Returns (inner_svg, cycle_w, after_svg): after_svg is what comes after the cycle,
    WIDTH of it, drawn from 0. For a part that's the next part's start, so the minute change doesn't show."""
    games = _ribbon_games(data)
    if not games:
        return "", 0, ""
    tz = _tz(data.get("tz") if isinstance(data, dict) else None)
    widths = [_ribbon_item_svg(g, 0, tz)[1] for g in games]
    first, count = _ribbon_page(widths, int((time.time() if now is None else now) // 60))

    def line(i, enough):
        """Items from i on, round and round, until enough(how many, how wide)."""
        out, n, x = [], 0, 0
        while not enough(n, x):
            out.append(_ribbon_item_svg(games[(i + n) % len(games)], x, tz)[0])
            x += widths[(i + n) % len(games)]
            n += 1
        return "".join(out), x
    if count < len(games):
        part, w = line(first, lambda n, x: n >= count)
        return part, w + w % 2, line((first + count) % len(games), lambda n, x: x >= WIDTH)[0]
    pass_svg, cx = line(0, lambda n, x: n >= count)
    if cx <= 0:
        return "", 0, ""
    # Repeat short lists so one cycle is at least WIDTH (1920px) wide
    reps = max(1, (WIDTH + cx - 1) // cx)
    cycle_parts = []
    for i in range(reps):
        if i == 0:
            cycle_parts.append(pass_svg)
        else:
            cycle_parts.append(f'<g transform="translate({i * cx},0)">{pass_svg}</g>')
    cycle_w = cx * reps
    if cycle_w % 2:
        cycle_w += 1
    cycle = "".join(cycle_parts)
    return cycle, cycle_w, cycle


def render_ribbon_svg(data, now=None):
    """Build a wide tiled ribbon SVG (strip_w x 56) for seamless horizontal scrolling.

    Returns (svg_text, cycle_w, strip_w) or (None, 0, 0) when there are no games.
    Pixels [0, WIDTH) match [cycle_w, cycle_w + WIDTH) so cropping at x in [0, cycle_w)
    wraps seamlessly across loops and across the 60s minute boundary. A long line's part goes by once
    a minute, and [cycle_w, cycle_w + WIDTH) is how the next minute's part starts.
    """
    cycle_svg, cycle_w, after_svg = _ribbon_cycle_svg(data, now=now)
    if cycle_w <= 0:
        return None, 0, 0
    strip_w = cycle_w + WIDTH
    if strip_w % 2:
        strip_w += 1
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{strip_w}" height="{TICKER_BAR_H}" '
        f'viewBox="0 0 {strip_w} {TICKER_BAR_H}">'
        f'<rect x="0" y="0" width="{strip_w}" height="{TICKER_BAR_H}" fill="#0a101d"/>'
        f'<line x1="0" y1="0.5" x2="{strip_w}" y2="0.5" stroke="#1e293b" stroke-width="1"/>'
        f'<g id="ribbon-cycle">{cycle_svg}</g>'
        f'<g transform="translate({cycle_w},0)">{after_svg}</g>'
        f'</svg>'
    )
    return svg, cycle_w, strip_w


def ribbon_scroll_params(cycle_w, total_dur=SEG_DUR * SEGS_PER_MIN, fps=TICKER_FPS):
    """Return (loops, px_per_sec, px_per_frame) for an exact integer number of loops in total_dur."""
    if cycle_w <= 0 or total_dur <= 0 or fps <= 0:
        return 0, 0.0, 0.0
    loops = max(1, round((TICKER_TARGET_PX_PER_SEC * total_dur) / float(cycle_w)))
    total_px = loops * cycle_w
    px_per_sec = total_px / float(total_dur)
    px_per_frame = total_px / float(total_dur * fps)
    return int(loops), px_per_sec, px_per_frame


def render_svg(data, now=None, include_ribbon=True):
    """Build the 1920x1080 dark scoreboard SVG string from a /ticker/data payload."""
    if not isinstance(data, dict):
        data = {}
    now = time.time() if now is None else float(now)
    tz = _tz(data.get("tz"))
    minute_idx = int(now // 60)
    dx, dy = pixel_shift(minute_idx)

    # Top bar: left wordmark + badge
    tv_name = _trunc(data.get("tv_name") or "", 20).upper()
    badge_label = f"{tv_name} · SCOREBOARD" if tv_name else "AUTO-CAST SCOREBOARD"
    badge_w = max(230, int(len(badge_label) * 11.4 + 42))

    # Top bar: right clock + optional weather pill
    clock_str = _fmt_time(now, tz)
    date_str = _fmt_date(now, tz).upper()
    weather = data.get("weather") if isinstance(data.get("weather"), dict) else None
    temp_val = None
    if weather is not None:
        try:
            if not isinstance(weather.get("temp"), bool) and weather.get("temp") is not None:
                temp_val = int(round(float(weather["temp"])))
        except (TypeError, ValueError):
            temp_val = None
    has_weather = temp_val is not None
    unit = "C" if (has_weather and str(weather.get("unit") or "F").upper() == "C") else "F"
    temp_str = f"{temp_val}°{unit}" if has_weather else ""
    city_str = _trunc(weather.get("city") or "", 16).upper() if has_weather else ""

    # Lay out right pill items right-to-left or measured left-to-right
    pill_items = []
    pill_w = 28  # left padding
    clock_w = int(len(clock_str) * 14.2)
    pill_items.append(("clock", pill_w, clock_str))
    pill_w += clock_w + 22
    pill_items.append(("div", pill_w, ""))
    pill_w += 22
    date_w = int(len(date_str) * 13.0)
    pill_items.append(("date", pill_w, date_str))
    pill_w += date_w
    if has_weather:
        pill_w += 22
        pill_items.append(("div", pill_w, ""))
        pill_w += 18
        pill_items.append(("icon", pill_w, weather.get("icon")))
        pill_w += 38
        temp_w = int(len(temp_str) * 14.5)
        pill_items.append(("temp", pill_w, temp_str))
        pill_w += temp_w
        if city_str:
            pill_w += 22
            pill_items.append(("div", pill_w, ""))
            pill_w += 22
            city_w = int(len(city_str) * 13.0)
            pill_items.append(("city", pill_w, city_str))
            pill_w += city_w
    pill_w += 28  # right padding
    pill_x = 1830 - pill_w
    pill_y = 51

    pill_svg = [
        f'<rect x="{pill_x}" y="{pill_y}" width="{pill_w}" height="62" rx="31" '
        f'fill="#101726" stroke="#243147" stroke-width="1.3"/>'
    ]
    for kind, ox, val in pill_items:
        ix = pill_x + ox
        if kind == "clock":
            pill_svg.append(
                f'<text x="{ix}" y="{pill_y + 39}" font-family="{FONT_STACK}" font-size="24" '
                f'font-weight="700" fill="#f8fafc">{_esc(val)}</text>'
            )
        elif kind == "date":
            pill_svg.append(
                f'<text x="{ix}" y="{pill_y + 39}" font-family="{FONT_STACK}" font-size="22" '
                f'font-weight="500" fill="#94a3b8">{_esc(val)}</text>'
            )
        elif kind == "div":
            pill_svg.append(
                f'<line x1="{ix}" y1="{pill_y + 18}" x2="{ix}" y2="{pill_y + 44}" '
                f'stroke="#2a3952" stroke-width="1.4"/>'
            )
        elif kind == "icon":
            pill_svg.append(_weather_icon_svg(val, ix, pill_y + 17))
        elif kind == "temp":
            pill_svg.append(
                f'<text x="{ix}" y="{pill_y + 39}" font-family="{FONT_STACK}" font-size="24" '
                f'font-weight="700" fill="#f8fafc">{_esc(val)}</text>'
            )
        elif kind == "city":
            pill_svg.append(
                f'<text x="{ix}" y="{pill_y + 39}" font-family="{FONT_STACK}" font-size="22" '
                f'font-weight="500" fill="#94a3b8">{_esc(val)}</text>'
            )

    # Lists
    live = [g for g in (data.get("live") or []) if isinstance(g, dict)]
    upcoming = [g for g in (data.get("upcoming") or []) if isinstance(g, dict)]
    recent = [g for g in (data.get("recent") or []) if isinstance(g, dict)]
    next_game = data.get("next_game") if isinstance(data.get("next_game"), dict) else None
    hero_game = next_game or (live[0] if live else (upcoming[0] if upcoming else (recent[0] if recent else None)))

    defs_parts = [
        '<radialGradient id="bg-grad" cx="50%" cy="15%" r="85%">'
        '<stop offset="0%" stop-color="#11192b"/>'
        '<stop offset="60%" stop-color="#0a0f1a"/>'
        '<stop offset="100%" stop-color="#070a12"/>'
        '</radialGradient>',
        f'<clipPath id="ticker-bar-clip"><rect x="0" y="0" width="{WIDTH}" height="{TICKER_BAR_H}"/></clipPath>',
    ]
    h_defs, hero_svg = _hero_svg(hero_game, now, tz, data.get("leagues"))
    if h_defs:
        defs_parts.append(h_defs)

    # Two columns: Left = LIVE NOW (or RECENT FINALS if no live), Right = UP NEXT TODAY (or RECENT FINALS)
    if live:
        left_title, left_dot, left_all, left_live, left_final = "LIVE NOW", True, live, True, False
        if upcoming:
            right_title, right_all, right_final = "UP NEXT TODAY", upcoming, False
        elif recent:
            right_title, right_all, right_final = "RECENT FINALS", recent, True
        else:
            right_title, right_all, right_final = "UP NEXT TODAY", [], False
    elif recent:
        left_title, left_dot, left_all, left_live, left_final = "RECENT FINALS", False, recent, False, True
        right_title, right_all, right_final = "UP NEXT TODAY", upcoming, False
    else:
        left_title, left_dot, left_all, left_live, left_final = "LIVE NOW", False, [], False, False
        right_title, right_all, right_final = "UP NEXT TODAY", upcoming, False

    left_games, left_page, left_pages = _page_slice(left_all, minute_idx)
    right_games, right_page, right_pages = _page_slice(right_all, minute_idx)

    grid_svg = []
    # Left column header
    if left_dot:
        left_text_x = 122
        halo_svg = (
            f'<circle cx="{LIVE_DOT_X}" cy="{LIVE_DOT_Y}" r="12" fill="#ef4444" fill-opacity="0.22"/>'
            if include_ribbon else ""
        )
        grid_svg.append(
            f'{halo_svg}'
            f'<circle cx="{LIVE_DOT_X}" cy="{LIVE_DOT_Y}" r="6" fill="#ef4444"/>'
            f'<text x="{left_text_x}" y="453" font-family="{FONT_STACK}" font-size="21" font-weight="700" '
            f'fill="#94a3b8" letter-spacing="1.4">{_esc(left_title)}</text>'
        )
    else:
        left_text_x = 92
        grid_svg.append(
            f'<text x="{left_text_x}" y="453" font-family="{FONT_STACK}" font-size="21" font-weight="700" '
            f'fill="#94a3b8" letter-spacing="1.4">{_esc(left_title)}</text>'
        )
    grid_svg.append(_page_badge_svg(left_text_x + int(len(left_title) * 15.8) + 16, left_page, left_pages))

    # Right column header
    right_text_x = 982
    grid_svg.append(
        f'<text x="{right_text_x}" y="453" font-family="{FONT_STACK}" font-size="21" font-weight="700" '
        f'fill="#94a3b8" letter-spacing="1.4">{_esc(right_title)}</text>'
    )
    grid_svg.append(_page_badge_svg(right_text_x + int(len(right_title) * 15.8) + 16, right_page, right_pages))

    if left_games:
        for i, g in enumerate(left_games):
            cd, cs = _game_card_svg(g, 90, 478 + i * 174, 850, 156, tz, f"L{i}",
                                    is_live=left_live, is_final=left_final)
            defs_parts.append(cd)
            grid_svg.append(cs)
    else:
        grid_svg.append(
            '<rect x="90" y="478" width="850" height="156" rx="16" fill="#0d1321" stroke="#1b2538" stroke-width="1.2"/>'
            f'<text x="515" y="564" text-anchor="middle" font-family="{FONT_STACK}" font-size="22" '
            f'font-weight="500" fill="#64748b">No live games right now</text>'
        )

    if right_games:
        for i, g in enumerate(right_games):
            cd, cs = _game_card_svg(g, 980, 478 + i * 174, 850, 156, tz, f"R{i}",
                                    is_live=False, is_final=right_final)
            defs_parts.append(cd)
            grid_svg.append(cs)
    else:
        grid_svg.append(
            '<rect x="980" y="478" width="850" height="156" rx="16" fill="#0d1321" stroke="#1b2538" stroke-width="1.2"/>'
            f'<text x="1405" y="564" text-anchor="middle" font-family="{FONT_STACK}" font-size="22" '
            f'font-weight="500" fill="#64748b">No more games scheduled today</text>'
        )

    if _BRAND_LOGO_URI:
        brand_svg = (
            f'<image x="90" y="44" width="156" height="76" preserveAspectRatio="xMidYMid meet" '
            f'href="{_BRAND_LOGO_URI}"/>'
        )
        badge_x = 270
    else:
        brand_svg = (
            f'<text x="90" y="97" font-family="{FONT_STACK}" font-size="42" font-weight="800" '
            f'fill="#f8fafc" letter-spacing="-0.5">SLAYARR</text>'
        )
        badge_x = 306

    # Clean 56px bottom bar (fixed at y=1024; preview embeds a snapshot of the ribbon)
    bar_svg = [
        f'<rect x="0" y="{TICKER_BAR_Y}" width="{WIDTH}" height="{TICKER_BAR_H}" fill="#0a101d"/>',
        f'<line x1="0" y1="{TICKER_BAR_Y + 0.5}" x2="{WIDTH}" y2="{TICKER_BAR_Y + 0.5}" stroke="#1e293b" stroke-width="1"/>',
    ]
    if include_ribbon:
        cycle_svg, cycle_w, _ = _ribbon_cycle_svg(data, now=now)
        if cycle_w > 0:
            bar_svg.append(
                f'<g transform="translate(0,{TICKER_BAR_Y})" clip-path="url(#ticker-bar-clip)">'
                f'<g id="ribbon-cycle">{cycle_svg}</g></g>'
            )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">'
        f'<defs>{"".join(defs_parts)}</defs>'
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="url(#bg-grad)"/>'
        f'<g transform="translate({dx},{dy})">'
        f'{brand_svg}'
        f'<rect x="{badge_x}" y="60" width="{badge_w}" height="44" rx="22" fill="#101726" stroke="#243147" stroke-width="1.2"/>'
        f'<text x="{badge_x + badge_w / 2:.1f}" y="88" text-anchor="middle" font-family="{FONT_STACK}" '
        f'font-size="16" font-weight="600" fill="#94a3b8" letter-spacing="1.4">{_esc(badge_label)}</text>'
        f'{"".join(pill_svg)}'
        f'{hero_svg}'
        f'{"".join(grid_svg)}'
        f'</g>'
        f'{"".join(bar_svg)}'
        f'</svg>'
    )


# ---------------------------------------------------------------- subprocess / raster / HLS

def _run_cmd(cmd, stdin_bytes=None, timeout=15.0, cancel=None):
    """Run a subprocess with timeout and cooperative cancel; always reaps on abort."""
    if cancel is not None and cancel.is_set():
        raise TickerCancelled("cancelled before start")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_chunks = []
    err_chunks = []

    def _communicate():
        try:
            o, e = proc.communicate(input=stdin_bytes)
            out_chunks.append(o)
            err_chunks.append(e)
        except Exception:
            pass

    t = threading.Thread(target=_communicate, daemon=True)
    t.start()
    deadline = time.monotonic() + timeout
    try:
        while t.is_alive():
            if cancel is not None and cancel.is_set():
                proc.kill()
                t.join(timeout=2.0)
                raise TickerCancelled("cancelled during command")
            rem = deadline - time.monotonic()
            if rem <= 0:
                proc.kill()
                t.join(timeout=2.0)
                raise TickerTimeout(f"command timed out after {timeout:.1f}s")
            t.join(timeout=min(0.05, rem))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    stdout = out_chunks[0] if out_chunks else b""
    stderr = err_chunks[0] if err_chunks else b""
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exited {proc.returncode}: {stderr.decode('utf-8', 'replace')[-300:]}")
    return stdout


def _drawtext_escape(text):
    return (str(text or "")
            .replace("\\", "\\\\")
            .replace(":", "\\:")
            .replace("'", "\\'")
            .replace("%", "\\%"))


_HAS_DRAWTEXT = None


def _has_drawtext():
    global _HAS_DRAWTEXT
    if _HAS_DRAWTEXT is None:
        try:
            out = subprocess.check_output([FFMPEG, "-hide_banner", "-filters"], stderr=subprocess.DEVNULL, timeout=5)
            _HAS_DRAWTEXT = b" drawtext " in out
        except Exception:
            _HAS_DRAWTEXT = False
    return _HAS_DRAWTEXT


def _drawtext_fallback_png(data, now, timeout=15.0, cancel=None):
    """Fallback 1920x1080 dark scoreboard PNG via ffmpeg drawtext when rsvg-convert is unavailable."""
    tz = _tz(data.get("tz") if isinstance(data, dict) else None)
    clock_str = _fmt_time(now, tz)
    date_str = _fmt_date(now, tz).upper()
    weather = data.get("weather") if isinstance(data, dict) and isinstance(data.get("weather"), dict) else None
    w_str = ""
    if weather and weather.get("temp") is not None:
        w_str = f"  |  {weather['temp']}°{weather.get('unit', 'F')} {weather.get('city', '')}".strip()

    lines = [f"SLAYARR SCOREBOARD   {clock_str}  {date_str}  {w_str}".strip(), ""]
    ng = data.get("next_game") if isinstance(data, dict) and isinstance(data.get("next_game"), dict) else None
    if ng:
        a = (ng.get("a") or {}).get("name") or (ng.get("a") or {}).get("abbr") or ""
        h = (ng.get("h") or {}).get("name") or (ng.get("h") or {}).get("abbr") or ""
        lines.append(f"NEXT UP: {a} vs {h}  ({_fmt_time(ng.get('t'), tz)} {ng.get('tv', '')})".strip())
        lines.append("")
    for g in (data.get("live") or [])[:4] if isinstance(data, dict) else []:
        if isinstance(g, dict) and isinstance(g.get("a"), dict) and isinstance(g.get("h"), dict):
            lines.append(f"LIVE  {g['a'].get('abbr', '')} {g['a'].get('score', '')} - "
                         f"{g['h'].get('abbr', '')} {g['h'].get('score', '')}  {g.get('d', '')}")
    for g in (data.get("upcoming") or [])[:4] if isinstance(data, dict) else []:
        if isinstance(g, dict) and isinstance(g.get("a"), dict) and isinstance(g.get("h"), dict):
            lines.append(f"NEXT  {g['a'].get('name', '')} @ {g['h'].get('name', '')}  {_fmt_time(g.get('t'), tz)}")

    vf = f"color=c=0x0b0f1a:s={WIDTH}x{HEIGHT}:d=1"
    if FALLBACK_FONT and _has_drawtext():
        filters = [vf]
        for idx, ln in enumerate(lines[:12]):
            if not ln:
                continue
            fs = 44 if idx == 0 else 32
            col = "0xf8fafc" if idx <= 2 else "0x94a3b8"
            filters.append(
                f"drawtext=fontfile='{_drawtext_escape(FALLBACK_FONT)}':text='{_drawtext_escape(ln)}':"
                f"fontcolor={col}:fontsize={fs}:x=100:y={110 + idx * 64}"
            )
        vf = ",".join(filters)

    return _run_cmd(
        [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", vf, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
        timeout=timeout, cancel=cancel,
    )


def rasterize_svg(svg_text, data, now=None, timeout=10.0, cancel=None):
    """Rasterize 1920x1080 scoreboard SVG to PNG via rsvg-convert, falling back to ffmpeg drawtext."""
    if cancel is not None and cancel.is_set():
        raise TickerCancelled("cancelled before rasterize")
    now = time.time() if now is None else float(now)
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        try:
            png = _run_cmd(
                [rsvg, "-w", str(WIDTH), "-h", str(HEIGHT), "-f", "png"],
                stdin_bytes=svg_text.encode("utf-8"),
                timeout=timeout,
                cancel=cancel,
            )
            if png.startswith(b"\x89PNG\r\n\x1a\n"):
                return png
        except (TickerCancelled, TickerTimeout):
            raise
        except Exception:
            pass
    return _drawtext_fallback_png(data, now, timeout=timeout, cancel=cancel)


def rasterize_ribbon(svg_text, strip_w, timeout=10.0, cancel=None):
    """Rasterize the wide ribbon SVG (strip_w x TICKER_BAR_H) to PNG via rsvg-convert (with ffmpeg fallback).

    Strips wider than MAX_RIBBON_TILE_W are rasterized in viewBox-sliced tiles so each rsvg-convert
    surface stays safely under Cairo's 32767px limit, then stitched horizontally via ffmpeg hstack.
    """
    if cancel is not None and cancel.is_set():
        raise TickerCancelled("cancelled before rasterize ribbon")
    strip_w = int(strip_w)
    if not svg_text or strip_w <= 0:
        return None
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        try:
            if strip_w <= MAX_RIBBON_TILE_W:
                png = _run_cmd(
                    [rsvg, "-w", str(strip_w), "-h", str(TICKER_BAR_H), "-f", "png"],
                    stdin_bytes=svg_text.encode("utf-8"),
                    timeout=timeout,
                    cancel=cancel,
                )
                if png.startswith(b"\x89PNG\r\n\x1a\n"):
                    return png
            else:
                orig_hdr = f'width="{strip_w}" height="{TICKER_BAR_H}" viewBox="0 0 {strip_w} {TICKER_BAR_H}"'
                with tempfile.TemporaryDirectory(prefix="slayarr-ribbon-") as td:
                    tile_paths = []
                    x0 = 0
                    idx = 0
                    while x0 < strip_w:
                        tw = min(MAX_RIBBON_TILE_W, strip_w - x0)
                        tile_svg = svg_text.replace(
                            orig_hdr,
                            f'width="{tw}" height="{TICKER_BAR_H}" viewBox="{x0} 0 {tw} {TICKER_BAR_H}"',
                            1,
                        )
                        tile_png = _run_cmd(
                            [rsvg, "-w", str(tw), "-h", str(TICKER_BAR_H), "-f", "png"],
                            stdin_bytes=tile_svg.encode("utf-8"),
                            timeout=timeout,
                            cancel=cancel,
                        )
                        if not tile_png.startswith(b"\x89PNG\r\n\x1a\n"):
                            raise RuntimeError("bad tile png")
                        tp = os.path.join(td, f"t{idx}.png")
                        with open(tp, "wb") as f:
                            f.write(tile_png)
                        tile_paths.append(tp)
                        x0 += tw
                        idx += 1
                    inputs = []
                    for tp in tile_paths:
                        inputs.extend(["-i", tp])
                    png = _run_cmd(
                        [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                         *inputs, "-filter_complex", f"hstack=inputs={len(tile_paths)}",
                         "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
                        timeout=timeout,
                        cancel=cancel,
                    )
                    if png.startswith(b"\x89PNG\r\n\x1a\n"):
                        return png
        except (TickerCancelled, TickerTimeout):
            raise
        except Exception:
            pass
    # Fallback when rsvg-convert is unavailable: solid dark bar PNG of the same strip dimensions
    return _run_cmd(
        [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c=0x0a101d:s={strip_w}x{TICKER_BAR_H}:d=1",
         "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
        timeout=timeout, cancel=cancel,
    )


def encode_minute_ts(png_bytes, pts_offset, seg_dur=SEG_DUR, seg_count=SEGS_PER_MIN,
                     timeout=30.0, cancel=None, ribbon=None, live_dot=None):
    """Encode a 1920x1080 PNG (plus optional scrolling ribbon & pulsing LIVE dot) into MPEG-TS segments."""
    if cancel is not None and cancel.is_set():
        raise TickerCancelled("cancelled before encode")
    fps = TICKER_FPS
    gop = fps * 2  # 2s GOP -> 3 GOPs per 6s segment, IDR on every segment boundary
    total_dur = seg_dur * seg_count
    total_frames = total_dur * fps
    has_ribbon = (
        isinstance(ribbon, (tuple, list)) and len(ribbon) == 2
        and isinstance(ribbon[0], (bytes, bytearray)) and len(ribbon[0]) > 0
        and int(ribbon[1]) > 0
    )
    has_dot = (
        isinstance(live_dot, (tuple, list)) and len(live_dot) == 2
        and live_dot[0] is not None and live_dot[1] is not None
    )

    with tempfile.TemporaryDirectory(prefix="slayarr-ticker-") as td:
        png_path = os.path.join(td, "frame.png")
        with open(png_path, "wb") as f:
            f.write(png_bytes)
        out_pat = os.path.join(td, "seg%d.ts")

        inputs = ["-framerate", str(fps), "-i", png_path]
        # Decode the static background PNG once, convert to yuv420p once, then loop in memory.
        fc = [f"[0:v]format=yuv420p,loop=loop=-1:size=1:start=0,setpts=N/({fps}*TB)[bg]"]
        cur = "bg"
        audio_idx = 1

        if has_ribbon:
            rib_bytes, cycle_w = ribbon[0], int(ribbon[1])
            rib_path = os.path.join(td, "ribbon.png")
            with open(rib_path, "wb") as f:
                f.write(rib_bytes)
            inputs.extend(["-framerate", str(fps), "-i", rib_path])
            audio_idx = 2
            loops, _, _ = ribbon_scroll_params(cycle_w, total_dur, fps)
            total_px = loops * cycle_w
            # Crop in yuv444p for 1px precision (no 2px chroma rounding), then overlay onto yuv420p bg.
            fc.append(
                f"[1:v]format=yuv444p,loop=loop=-1:size=1:start=0,setpts=N/({fps}*TB),"
                f"crop=w={WIDTH}:h={TICKER_BAR_H}:x='mod(n*{total_px}/{total_frames},{cycle_w})':y=0,"
                f"format=yuv420p[rib]"
            )
            fc.append(f"[{cur}][rib]overlay=x=0:y={TICKER_BAR_Y}:shortest=1[v_rib]")
            cur = "v_rib"

        if has_dot:
            dx_pos = max(0, min(WIDTH - 28, int(round(live_dot[0])) - 14))
            dy_pos = max(0, min(HEIGHT - 28, int(round(live_dot[1])) - 14))
            # 2.0s sine pulse (30 exact cycles in 60s) so the halo loops seamlessly across minutes.
            fc.append(
                f"color=c=0xef4444:s=28x28:r={fps}:d={total_dur},format=rgba,"
                f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
                f"a='if(lte(hypot(X-14,Y-14),13),"
                f"255*(0.12+0.48*(0.5+0.5*sin(2*PI*T/2)))*clip((13-hypot(X-14,Y-14))/7,0,1),0)'[dot]"
            )
            fc.append(f"[{cur}][dot]overlay=x={dx_pos}:y={dy_pos}:shortest=1[v_dot]")
            cur = "v_dot"

        inputs.extend(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
        cmd = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(fc),
            "-map", f"[{cur}]", "-map", f"{audio_idx}:a",
            "-t", str(total_dur),
            "-c:v", "libx264", "-preset", "ultrafast",
            *([] if (has_ribbon or has_dot) else ["-tune", "stillimage"]),
            "-crf", "23",
            "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "64k", "-ar", "48000", "-ac", "2",
            "-f", "segment", "-segment_time", str(seg_dur),
            "-segment_format", "mpegts",
            "-segment_format_options", "mpegts_copyts=1",
            "-output_ts_offset", f"{pts_offset:.6f}",
            out_pat,
        ]
        _run_cmd(cmd, timeout=timeout, cancel=cancel)
        segs = []
        for i in range(seg_count):
            p = os.path.join(td, f"seg{i}.ts")
            with open(p, "rb") as f:
                segs.append(f.read())
        return segs


# ---------------------------------------------------------------- manager

class _InFlight:
    def __init__(self):
        self.done = threading.Event()
        self.segs = None
        self.err = None


class TickerManager:
    """On-demand scoreboard HLS generator with single-flight per (rule_id, minute_idx)."""

    def __init__(self, indexer_base=None, fetch_data=None, rasterize=None, encode_minute=None, clock=time.time):
        self._indexer_base = indexer_base
        self._fetch_data = fetch_data or self._default_fetch
        self._rasterize = rasterize or rasterize_svg
        self._encode_minute = encode_minute or encode_minute_ts
        self._clock = clock
        self._lock = threading.Lock()
        # rule_id -> its minutes of video and "data", the indexer's last answer, token included
        # (only _fetch_rule writes that)
        self._rules = collections.defaultdict(lambda: {
            "minutes": {}, "last_access": float(self._clock()), "data": None})
        self._inflight = {}  # (rule_id, min_idx) -> _InFlight

    def _fetch_rule(self, rule_id):
        """Ask the indexer for a rule and keep the answer. A 404 forgets the rule, so a deleted one
        can't come back from its last answer when the indexer is down later."""
        try:
            data = self._fetch_data(rule_id, timeout=5.0)
        except TickerNotFound:
            with self._lock:
                self._rules.pop(rule_id, None)
            raise
        except Exception as e:
            raise TickerUpstreamError(str(e)) from e
        with self._lock:
            self._rules[rule_id]["data"] = data
        return data

    def _last_data(self, rule_id):
        with self._lock:
            return self._rules[rule_id]["data"] if rule_id in self._rules else None

    def _verify_token(self, rule_id, token):
        """Verify <token> against the one in the indexer's last answer, failing closed.

        A token never changes for a rule, so there's no expiry: a TV that's playing carries on while
        the indexer restarts. Each new minute asks the indexer anyway, which is what stops a deleted
        rule. A mismatch always asks, in case the secret changed."""
        if not (isinstance(token, str) and TOKEN_RE.fullmatch(token)):
            raise TickerForbidden("invalid ticker link")

        def matches(data):
            expected = data.get("token") if isinstance(data, dict) else None
            return hmac.compare_digest(token.encode(), str(expected or "").encode())

        if not matches(self._last_data(rule_id)) and not matches(self._fetch_rule(rule_id)):
            raise TickerForbidden("invalid ticker link")

    def _default_fetch(self, rule_id, timeout=5.0):
        base = self._indexer_base() if callable(self._indexer_base) else (self._indexer_base or "")
        if not base:
            raise TickerUpstreamError("indexer URL not configured")
        url = f"{base.rstrip('/')}/ticker/data?rule={urllib.parse.quote(rule_id, safe='')}"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 404:
                raise TickerNotFound("no such rule") from e
            raise TickerUpstreamError(f"indexer returned HTTP {e.code}") from e
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise TickerUpstreamError(f"indexer request failed: {e}") from e

    def _validate_rule(self, rule_id):
        if not isinstance(rule_id, str) or not RULE_RE.fullmatch(rule_id):
            raise TickerBadInput("bad rule id")

    def _prune_locked(self, now):
        # Evict idle rules (>10 min) and cap in-memory rule count to 32.
        stale = [k for k, v in self._rules.items() if now - v["last_access"] > 600.0]
        for k in stale:
            del self._rules[k]
        while len(self._rules) > 32:
            oldest = min(self._rules, key=lambda k: self._rules[k]["last_access"])
            del self._rules[oldest]

    def _ensure_minute(self, rule_id, min_idx, cancel=None):
        self._validate_rule(rule_id)
        if cancel is not None and cancel.is_set():
            raise TickerCancelled("cancelled")
        now = float(self._clock())
        key = (rule_id, min_idx)

        with self._lock:
            self._prune_locked(now)
            st = self._rules[rule_id]
            st["last_access"] = now
            cached = st["minutes"].get(min_idx)
            if cached is not None:
                return cached
            flight = self._inflight.get(key)
            if flight is None:
                flight = _InFlight()
                self._inflight[key] = flight
                owner = True
                # Derive PTS directly from the clock modulo MPEG-TS's native 33-bit 90 kHz wrap
                # (~95443.7 s), so restarts and cold starts stay continuous with no in-memory origin.
                pts_offset = ((min_idx * 60 * 90000) % (1 << 33)) / 90000.0
            else:
                owner = False

        if not owner:
            while not flight.done.wait(timeout=0.05):
                if cancel is not None and cancel.is_set():
                    raise TickerCancelled("cancelled while waiting")
            if flight.err is not None:
                raise flight.err
            return flight.segs

        try:
            try:
                data = self._fetch_rule(rule_id)
            except TickerUpstreamError:
                data = self._last_data(rule_id)
                if data is None:
                    raise
            min_ts = float(min_idx * 60)
            svg = render_svg(data, now=min_ts, include_ribbon=False)
            png = self._rasterize(svg, data, min_ts, cancel=cancel)
            rib_svg, cycle_w, strip_w = render_ribbon_svg(data, now=min_ts)
            ribbon = None
            if rib_svg and cycle_w > 0:
                rib_png = rasterize_ribbon(rib_svg, strip_w, cancel=cancel)
                if rib_png:
                    ribbon = (rib_png, cycle_w)
            has_live = any(isinstance(g, dict) for g in (data.get("live") or []))
            dx, dy = pixel_shift(min_idx)
            live_dot = (LIVE_DOT_X + dx, LIVE_DOT_Y + dy) if has_live else None
            segs = self._encode_minute(
                png, pts_offset, seg_dur=SEG_DUR, seg_count=SEGS_PER_MIN,
                cancel=cancel, ribbon=ribbon, live_dot=live_dot,
            )
            with self._lock:
                st = self._rules.get(rule_id)
                if st is not None:
                    st["minutes"][min_idx] = segs
                    # Keep only the 2 most recent minutes in memory per rule
                    for old_m in sorted(st["minutes"])[:-2]:
                        del st["minutes"][old_m]
            flight.segs = segs
            return segs
        except Exception as e:
            flight.err = e
            raise
        finally:
            flight.done.set()
            with self._lock:
                if self._inflight.get(key) is flight:
                    del self._inflight[key]

    def playlist(self, rule_id, token=None, cancel=None):
        """Return live HLSv3 playlist for rule_id, warming the current minute on demand."""
        self._validate_rule(rule_id)
        now = float(self._clock())
        if token is not None:
            self._verify_token(rule_id, token)
        cur_seq = int(now // SEG_DUR)
        first_seq = max(0, cur_seq - WINDOW + 1)
        cur_min = cur_seq // SEGS_PER_MIN
        self._ensure_minute(rule_id, cur_min, cancel=cancel)
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{SEG_DUR}",
            f"#EXT-X-MEDIA-SEQUENCE:{first_seq}",
        ]
        for s in range(first_seq, cur_seq + 1):
            lines.append(f"#EXTINF:{SEG_DUR}.000,")
            lines.append(f"seg{s}.ts")
        return "\n".join(lines) + "\n"

    def segment(self, rule_id, seq, token=None, cancel=None):
        """Return raw MPEG-TS bytes for segment seq (must be near the live window)."""
        self._validate_rule(rule_id)
        now = float(self._clock())
        if token is not None:
            self._verify_token(rule_id, token)
        cur_seq = int(now // SEG_DUR)
        if seq < 0 or abs(seq - cur_seq) > 20:
            raise TickerNotFound("segment outside live window")
        min_idx = seq // SEGS_PER_MIN
        slot = seq % SEGS_PER_MIN
        segs = self._ensure_minute(rule_id, min_idx, cancel=cancel)
        return segs[slot]

    def preview_png(self, rule_id, cancel=None):
        """Render a fresh 1920x1080 PNG snapshot for rule_id."""
        self._validate_rule(rule_id)
        if cancel is not None and cancel.is_set():
            raise TickerCancelled("cancelled")
        now = float(self._clock())
        try:
            data = self._fetch_data(rule_id, timeout=5.0)
        except TickerNotFound:
            raise
        except Exception as e:
            raise TickerUpstreamError(str(e)) from e
        svg = render_svg(data, now=now)
        return self._rasterize(svg, data, now, cancel=cancel)
