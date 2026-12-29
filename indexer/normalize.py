"""Turns raw provider names into clean titles, tags and parsed events.

Everything here is pure (no I/O besides loading aliases.json) so it can be
unit-tested against real channel names.
"""

import collections
import datetime as dt
import html
import json
import os
import re
import unicodedata
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- text basics

# Superscript/modifier letters providers use for quality badges ("ESPNᴴᴰ", "⁴ᴷ").
_SUPER = re.compile(r"[ᴬ-ᵪᶛ-ᶿ⁰-₟]+")


def fold(text):
    """Lowercase, accent-free, punctuation-free text for matching."""
    text = _SUPER.sub(lambda m: " " + m.group(0) + " ", text or "")
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ").replace("+", " plus ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def key(text):
    """What makes two titles the same: folded text, or for titles in other scripts (餘姚姚江文化,
    خمسة وخمسين) the text itself, which fold() would empty."""
    return fold(text) or " ".join((text or "").casefold().split())


def has_text(text):
    """A title with a letter or digit in any script (a name of only symbols is no title)."""
    return any(c.isalnum() for c in text or "")


def tidy(text):
    """Collapse spaces and trim leftover separators from a display string."""
    text = re.sub(r"\s+", " ", text or "").strip()
    text = re.sub(r"^[\s\-|:•·,]+|[\s\-|:•·,]+$", "", text)
    return re.sub(r"\(\s*\)|\[\s*\]", "", text).strip()


# ---------------------------------------------------------------- tags

# The word tables (codes, quality and noise words, placeholders, time zones) are in rules.json,
# so a parser in another language can load the same ones.
with open(os.path.join(HERE, "rules.json"), encoding="utf-8") as _f:
    RULES = json.load(_f)
# Prefix codes: country and/or language. Only these count as prefixes, so
# "ESPN - Live" doesn't lose "ESPN".
CODES = {k: tuple(v) for k, v in RULES["codes"].items()}
LANG_WORDS = RULES["lang_words"]
QUALITY = RULES["quality"]
NOISE = set(RULES["noise"])
BACKUP = set(RULES["backup"])
# Only inside brackets: as bare words these are titles ("Sub Rosa", "Cam").
BRACKET_NOISE = set(RULES["bracket_noise"])
BRACKET_QUALITY = RULES["bracket_quality"]
# Codes that also count inside brackets ("[ES]"); the rest only lead a name ("(CH)" is the Championship).
BRACKET_CODES = set(RULES["bracket_codes"])
PREFIX_NOISE = set(RULES["prefix_noise"])  # "PPV| ", "VIP| ": dropped, they say nothing about language
ADULT_CODES = set(RULES["adult_codes"])
# A category code that is another country when that country follows: "AR| ARGENTINA" isn't Arabic.
CATEGORY_COUNTRIES = RULES["category_countries"]
US_STATES = set(RULES["us_states"])
US_CONTEXT = set(RULES["us_context"])

# A leading code: "US:", "|UK|", "[EN]", "CA - ", "UEFA-UK| ", "Ex-Yu | ", "MALAYALAM| ".
_PREFIX = re.compile(r"^\s*[\[(|]?\s*([A-Za-z]{2,9}(?:-[A-Za-z]{2,6})?)\s*[\])|:]\s*(?:[-|:]\s*)?"
                     r"|^\s*([A-Za-z]{2,9}(?:-[A-Za-z]{2,6})?)\s+[-|]\s+")
# A US local station: "AR | Conway | PBS KETS". Its state stays in the title (that's how /market finds it).
_STATE_LOCAL = re.compile(r"^\s*([A-Z]{2})\s*\|\s*[^|]+\|\s*\S")
_BRACKETS = re.compile(r"[\[(]([^\])]{1,24})[\])]")
_SEPARATOR_RUN = re.compile(r"([#*=~_★☆•✦▬█▀▄◆◇►◄|\-])\1{2,}")


def _decoration(c):
    """A symbol providers frame header rows with (✦ ● ☆ ▂ ...), not a letter, digit or bracket."""
    return unicodedata.category(c) == "So"


def is_separator(name):
    """Provider header rows like '##### NHL #####', '---- USA ----' or '✦●✦ UFC BG ✦●✦'."""
    if not fold(name):
        return True
    words = len(fold(name).split())
    if _SEPARATOR_RUN.search(name) and words <= 5:
        return True
    core = (name or "").strip(" .")
    return words <= 6 and len(core) > 1 and _decoration(core[0]) and _decoration(core[-1])


def is_adult(category):
    """An adult category: "XX | FOR ADULT", "ADULT +18 PORN", "18+ | ... 🔞" (not "Adult Swim")."""
    folded = f" {fold(category)} "
    return any(f" {w} " in folded for w in RULES["adult_words"]) or any(c in (category or "") for c in RULES["adult_marks"])


def strip_tags(name, context="", vod=False, lead=True):
    """Pull country/language/quality/backup/adult markers out of a name. context: its category,
    which settles what a code means ("AR |" is Arkansas in "USA | Local PBS"). vod: a film's or a
    show's name, where a country in brackets is where it's from, not its language. lead: read
    codes at the start ("BL: Highlights" in an event's own text is the Bundesliga, not Hindi).

    Returns (clean display name, info dict).
    """
    info = {"country": None, "lang": None, "quality": 0, "backup": False, "adult": False}
    text = _SUPER.sub(lambda m: " " + unicodedata.normalize("NFKC", m.group(0)) + " ", html.unescape(name or ""))

    m = _STATE_LOCAL.match(text)
    local = bool(m and m[1] in US_STATES and US_CONTEXT & set(fold(context).split()))
    if local:
        info.update(country="us", lang="en")

    # Leading "US:", "|UK|", "[EN]", "CA - " (repeatable: "|EN| US: ...", "INI| MALAYALAM| ...").
    for _ in range(0 if local or not lead else 3):
        m = _PREFIX.match(text)
        code = m and (m.group(1) or m.group(2)).upper()
        if code and code not in CODES and "-" in code:
            code = code.rsplit("-", 1)[1]  # "UEFA-UK": the country is the last part
        if code in CODES:
            country, lang = CODES[code]
            info["country"] = info["country"] or country
            info["lang"] = info["lang"] or lang
        elif code in ADULT_CODES and "|" in m.group(0) and (m.group(1) or m.group(2)).isupper():
            info["adult"] = True  # "XXX| ...", not the film "xXx: State of the Union"
        elif code not in PREFIX_NOISE and not (m and re.match(r"\s*\|[^|]+\|", m.group(0))):
            break  # an unknown code stays ("News | CNN"), unless it's wrapped in bars: "|KRD| Shams tv"
        text = text[m.end():]

    # Bracketed markers anywhere: (Español), [ES], (Backup), [FHD], (2160p).
    def bracket(m):
        inner = fold(m.group(1))
        if inner in LANG_WORDS:
            info["lang"] = LANG_WORDS[inner]
        elif inner.upper() in BRACKET_CODES and len(inner) <= 3:
            country, lang = CODES[inner.upper()]
            info["country"] = info["country"] or country
            # "[ENG]" names the language (a code with no country). In a film's or show's name a
            # country is where it's from ("FR - Un job mortel (2026) (KR)", a Netflix show "(MX)"
            # with English audio too), not this copy's language; on a channel it's the language.
            if not (vod and country):
                info["lang"] = lang or info["lang"]
        elif inner in QUALITY:
            info["quality"] = max(info["quality"], QUALITY[inner])
        elif inner in BACKUP or re.fullmatch(r"(backup|alt) ?\d*", inner):
            info["backup"] = True
        elif inner in BRACKET_QUALITY:
            info["quality"] = max(info["quality"], BRACKET_QUALITY[inner])
        elif inner in NOISE or inner in BRACKET_NOISE:
            pass
        else:
            return m.group(0)
        return " "

    text = _BRACKETS.sub(bracket, text)

    # Bare quality/noise/backup words.
    words = []
    parts = text.split()
    for i, word in enumerate(parts):
        f = fold(word)
        if f in QUALITY:
            info["quality"] = max(info["quality"], QUALITY[f])
        elif f == "multi" and i + 1 < len(parts) and fold(parts[i + 1]) == "view":
            words.append(word)  # "Multi View" is a whip-around channel, not the MULTI language tag
        elif f in NOISE:
            continue
        elif f in BACKUP:
            info["backup"] = True
        else:
            words.append(word)
            continue
    return tidy(" ".join(words)), info


# ---------------------------------------------------------------- titles & years

_YEAR = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]|(?:^|[\s\-])((?:19|20)\d{2})\s*$")

# A provider's own tag in front of its titles: "TOP - ", "4K-D+ - ", "AR-SUBS - ", "IN-TL - ". Too
# many to list (one provider has 160), so a tag counts when it starts many names in the same list
# (provider_tags): "TOP - " on 1,500 films is a tag, "RUTH - Justice Ginsburg..." once is a title.
_TAG = re.compile(r"^\s*([A-Z0-9][A-Z0-9+&]{0,7}(?:-[A-Z0-9+&]{1,7}){0,2})\s+-\s+(?=\S)")
TAG_MIN = 20
# Where a show is from, right after its year: "Daily Dose of Sunshine (2023) (KR)". Only there: on
# its own "(RO)" can be the version ("Temptation Island (RO)"), "(LA)" the Spanish.
_ORIGIN = re.compile(r"(\(\s*(?:19|20)\d{2}\s*\))\s*\([A-Z]{2}\)\s*$")
# A copy's own marker at the very end, after an underscore or right after its year (one provider
# writes the language there): "Zorro (1957)_eng", "Valeria_tr", "Güneşi Gördüm (2009) TR",
# "Reckoning Part One - 2023-eng", "Nocturne (2026)_sub". A language code says this copy's language.
_SUFFIX = re.compile(r"(?:_+|--)([A-Za-z]{2,4})\s*$|((?:19|20)\d{2}\)?)(?:-([A-Za-z]{2,4})|\s+([A-Z]{2,4}))\s*$")


def provider_tags(names, rx=_TAG):
    """The tags that start at least TAG_MIN of these names (not bare numbers: "2024 - ")."""
    counts = collections.Counter(m[1] for m in map(rx.match, names) if m and not m[1].isdigit())
    return {t for t, n in counts.items() if n >= TAG_MIN}


# The same on channels, before a bar: "MXC| LA CASA DE LOS FAMOSOS", "JOYN| 3SAT", "T2| NPO 1". Only
# capitals ("News | CNN" stays), never a US state ("TX | Houston | KHOU": /market reads it) and not
# an event's status ("ENDED | ...": the event parser's).
_LIVE_TAG = re.compile(r"^\s*([A-Z0-9][A-Z0-9+&]{1,7}(?:-[A-Z0-9+&]{1,7})?)\s*\|\s*(?=[^\s|])")


def live_tags(names):
    return {t for t in provider_tags(names, _LIVE_TAG) if t not in US_STATES and t.lower() not in ("next", "ended", "end", "live")}


def strip_live_tag(title, info, tags):
    """A channel's title without the list's own tag in front; its parts still give the language."""
    m = tags and _LIVE_TAG.match(title)
    # And only with a name left: "SH| 6" would be just "6", one with "6عنبر" (whose letters fold away).
    if not (m and m[1] in tags and len(re.findall(r"[^\W\d_]", title[m.end():])) >= 2):
        return title
    for part in m[1].split("-"):
        if part in CODES:
            info["country"] = info["country"] or CODES[part][0]
            info["lang"] = info["lang"] or CODES[part][1]
    return tidy(title[m.end():])


def title_year(name, context="", tags=()):
    """'EN - Resident Evil: Afterlife (2010) [4K]' -> ('Resident Evil: Afterlife', 2010, info).
    tags: the list's own title tags (provider_tags), stripped when the codes above didn't."""
    clean, info = strip_tags(name, context, vod=True)
    m = tags and _TAG.match(clean)
    if m and m[1] in tags:
        # Its parts still say something: "4K-EN" is English in 4K, "AR-SUBS" Arabic.
        for part in m[1].split("-"):
            if part in CODES:
                info["country"] = info["country"] or CODES[part][0]
                info["lang"] = info["lang"] or CODES[part][1]
            elif fold(part) in QUALITY:
                info["quality"] = max(info["quality"], QUALITY[fold(part)])
        # And a list's rank after it: "EN-TOP - 250. Laapataa Ladies (2024)".
        clean = tidy(re.sub(r"^\d{1,3}\.\s+", "", clean[m.end():]))
    clean = _ORIGIN.sub(r"\1", clean)
    m = _SUFFIX.search(clean)
    # After an underscore, only a code or a marker ("_sub"), and only when it's the one underscore:
    # some titles use them for spaces ("Ghost_In_The_Cell").
    if m and m[1] and ("_" in clean[:m.start()] or not (m[1].upper() in CODES or fold(m[1]) in BRACKET_NOISE)):
        m = None
    if m:
        code = (m[1] or m[3] or m[4]).upper()
        if code in CODES:
            info["country"] = info["country"] or CODES[code][0]
            info["lang"] = info["lang"] or CODES[code][1]
        clean = tidy(clean[:m.start()] + (m[2] or ""))
    year = None
    m = _YEAR.search(clean)
    if m:
        year = int(m.group(1) or m.group(2))
        if not 1900 <= year <= dt.date.today().year + 2:
            year = None
        else:
            clean = tidy(clean[:m.start()] + clean[m.end():])
    return clean or tidy(name), year, info


# ---------------------------------------------------------------- events

TZ_NAMES = RULES["tz_names"]
NET_ZONES = RULES["net_zones"]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
PLACEHOLDERS = set(RULES["placeholders"])

# "<Network> <slot>: <rest>" — Peacock 02: ..., NHL 05 - ..., ESPN+ 14 | ...,
# Peacock Live Events #10 | ..., NFL  | 11 - ..., NFL Screen / HDR 06: ...
# or "[<code>| ]<Network> <slot> [<rest>]" — US| ESPN+ 001 [...], US| NBA LIVE [KM] 01 [...].
_EVENT = re.compile(r"^(?:[A-Z][A-Z0-9+\-]{1,7}\s*\|\s*)?(?P<net>[A-Za-z][\w+.&'/ \[\]]*?)\s*(?:[#|]\s*)?(?P<slot>\d{1,3})"
                    r"(?:\s*[:\-|]\s*(?P<rest>.*)|\s+\[(?P<inner>.*)\]\s*)$")
# A start time providers append in machine form: "(2026-10-27 08:00:00)".
_ISO_TAIL = re.compile(r"\(\s*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})(?::\d{2})?\s*\)\s*$")
_TIME = r"(?P<time>\d{1,2}(?::\d{2}){0,2}\s*[ap]\.?m\.?|\d{1,2}:\d{2}(?::\d{2})?)"  # seconds too: "20:15:00"
_TZ = (r"(?:\s*(?P<tz>" + "|".join(sorted((k for k in TZ_NAMES if len(k) > 4), key=len, reverse=True))
       + r"|(?:gmt|utc)\s*[+-]\s*\d{1,2}|[a-z]{1,4})\b)?")
_WHEN = [
    re.compile(r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<mon>[a-z]{3,9})\.?,?\s+(?:(?P<y>\d{4})\s+)?" + _TIME + _TZ, re.I),
    re.compile(r"(?P<mon>[a-z]{3,9})\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?:(?P<y>\d{4})\s+)?" + _TIME + _TZ, re.I),
    re.compile(r"(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})[ t]+" + _TIME + _TZ, re.I),
    re.compile(r"(?P<m>\d{1,2})[/.](?P<d>\d{1,2})(?:[/.](?P<y>\d{2,4}))?\s+" + _TIME + _TZ, re.I),
    re.compile(_TIME + _TZ, re.I),
]
_MATCHUP = re.compile(r"\s+(?:vs\.?|v\.?|versus|at|@)\s+", re.I)

# Other ways providers write an event slot, rewritten to "<net> <slot>: <rest>" (reshape):
#   NEXT | MISSOURI STATE VS. LIBERTY | Sun 01 Nov 13:00 EST (US) | 8K EXCLUSIVE | US: ESPN+ PPV 312
#   Next | Braga vs. Sporting | LPB | 2026-11-01 | 15:00 (GMT) | 8K EXCLUSIVE | GB: DAZN PPV 47
#   US (ESPN+ 048) | Old Dominion vs. Louisiana Tech Oct 31 12:00PM ET (2026-10-31 12:00:35)
#   Everton vs Newcastle @ Oct 29 8:35 PM :Viaplay NL 02
_SLOT_END = re.compile(r"^(?:[A-Z]{2,4}:\s*)?(?P<net>[A-Za-z].*?)\s+(?P<slot>\d{1,3})$")  # "UK: MAX PPV 61", "MENA: AR PPV 1"
_CODE_END = re.compile(r"^(?P<net>[A-Z]{2,5}(?:-[A-Z]{2,5})?)$")  # or just where it's from: "... | FR", "PRIME-FR"
_STATUS = {"next", "ended", "end", "live"}
_DAY_TIME = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+(\d{1,2}\s+[a-z]{3}\s+\d{1,2}:\d{2}\s+[a-z]{2,5})(?:\s*\([a-z]{2,3}\))?$", re.I)
_SLOT_FIRST = re.compile(r"^(?:\(?[A-Z]{2}\)?\s+)*\((?P<net>[A-Za-z][^()|]*?)\s+(?P<slot>\d{1,3})\)\s*\|\s*(?P<rest>.*)$")
# "(Apple) (MLS) 001 | Vancouver vs. Seattle (2026-11-01 15:25:00)": the net in brackets, the slot after.
_SLOT_PARENS = re.compile(r"^\((?P<a>[A-Za-z][^()|]*)\)\s*(?:\((?P<b>[^()|]+)\)\s*)?(?P<slot>\d{1,3})\s*\|\s*(?P<rest>.*)$")
# "SE: INNEBANDY PLAY PPV 1 - NO EVENT STREAMING - | 8K EXCLUSIVE": a slot, then that it's empty.
_SLOT_EMPTY = re.compile(r"^(?:[A-Z]{2,4}:\s*)?(?P<net>[A-Za-z][^|:]*?)\s+(?P<slot>\d{1,3})\s*-\s*(?P<rest>[^|]*?)[\s-]*(?:\|?\s*\d?K EXCLUSIVE)?$")
_SLOT_LAST = re.compile(r"^(?:(?P<rest>.*?)\s+)?:(?P<net>[A-Za-z][A-Za-z0-9_+]*(?:\s+[A-Za-z0-9_+]+)*?)\s+(?P<slot>\d{1,3})$")


def _reshape(name):
    """One of the shapes above as "<net> <slot>: <title> @ <time>"; anything else as it was."""
    parts = [p.strip() for p in name.split("|")]
    status = parts[0].lower()
    end = len(parts) >= 3 and (_SLOT_END.match(parts[-1]) or (status in _STATUS and _CODE_END.match(parts[-1])))
    if end and (status in _STATUS or fold(parts[0]) in PLACEHOLDERS):
        net, slot = end["net"].replace("-", " "), end.groupdict().get("slot") or 0  # "PRIME-FR": a net is words
        if status not in _STATUS:  # "- NO EVENT STREAMING - | 8K EXCLUSIVE | UK: MAX PPV 61"
            return f"{net} {slot}:"
        titles, date, when = [], "", ""
        for p in parts[1:-1]:
            if re.fullmatch(r"\d?k exclusive|all", p, re.I):
                continue
            iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})|(\d{2})-(\d{2})-(\d{4})", p)
            day_time = _DAY_TIME.match(p)
            if iso:
                date = "-".join(iso.groups()[:3]) if iso[1] else f"{iso[6]}-{iso[5]}-{iso[4]}"
            elif re.fullmatch(r"\d{1,2}:\d{2}(?:\s*-\s*\d{1,2})?\s*\(?[A-Za-z]{2,5}\)?", p):
                # "15:00 (GMT)", or "20:53 - 22 (GMT)" (with the day of the month, which goes)
                when = re.sub(r"\s*-\s*\d{1,2}", "", p).replace("(", " ").replace(")", " ")
            elif day_time:
                when = day_time[1]
            else:
                titles.append(p)
        # The ALL-CAPS ones put " - " between the sides ("MOICANO - NOLAN"); the others use "vs."
        # and " - " inside a name ("Mugello - Race 3"), so there it stays.
        if parts[0].isupper() and not any(_MATCHUP.search(t) for t in titles):
            for i, t in enumerate(titles):
                if t.count(" - ") == 1:
                    titles[i] = t.replace(" - ", " vs ")
                    break
        # A matchup and what leads up to it ("UFC FIGHT NIGHT: MOICANO vs NOLAN"), not what follows
        # (the league); without one, every part ("MOTOGP - ROUND 19 - MALAYSIA").
        i = next((i for i, t in enumerate(titles) if _MATCHUP.search(t)), None)
        title = ": ".join([" ".join(titles[:i]), titles[i]] if i else titles[:1]) if i is not None else " - ".join(titles)
        when = f"{date} {when}".strip()
        return f"{net} {slot}: {tidy(title)}" + (f" @ {when}" if when else "")
    m = _SLOT_FIRST.match(name) or _SLOT_LAST.match(name)
    if m:
        return f"{m['net']} {m['slot']}: {m['rest'] or ''}"
    m = _SLOT_PARENS.match(name)
    if m:
        return f"{m['a']} {m['b'] or ''} {m['slot']}: {m['rest']}"
    m = _SLOT_EMPTY.match(name)
    if m and fold(m["rest"]) in PLACEHOLDERS:
        return f"{m['net']} {m['slot']}:"
    return name


def _parse_when(text, default_tz, now):
    """Find a start time in text. Returns (epoch seconds, span) or (None, None)."""
    for rx in _WHEN:
        for m in rx.finditer(text):
            g = m.groupdict()
            tz_key = re.sub(r"\s+", "", (g.get("tz") or "").lower())
            offset = re.fullmatch(r"(?:gmt|utc)([+-])(\d{1,2})", tz_key)
            if offset and int(offset[2]) <= 14:
                # "GMT-1": the Etc/ zones have the sign flipped.
                tz = ZoneInfo(f"Etc/GMT{'-' if offset[1] == '+' else '+'}{int(offset[2])}")
            else:
                if tz_key not in TZ_NAMES:
                    tz_key = ""
                tz = ZoneInfo(TZ_NAMES.get(tz_key, default_tz))
            local_now = now.astimezone(tz)
            raw = g["time"].lower().replace(".", "").replace(" ", "")
            pm, am = raw.endswith("pm"), raw.endswith("am")
            hm = raw.rstrip("apm")
            hour, minute = (hm.split(":") + ["0"])[:2]  # the seconds, if any, go
            hour, minute = int(hour), int(minute or 0)
            if pm and hour < 12:
                hour += 12
            if am and hour == 12:
                hour = 0
            if hour > 23 or minute > 59:
                continue
            month = int(g["m"]) if g.get("m") else MONTHS.get((g.get("mon") or "")[:3].lower())
            if g.get("mon") and not month:
                continue
            day = int(g["d"]) if g.get("d") else local_now.day
            month = month or local_now.month
            if g.get("m") and month > 12 >= day:  # "24/10 13:00" is day/month
                day, month = month, day
            year = g.get("y")
            try:
                if year:
                    year = int(year) + (2000 if len(year) == 2 else 0)
                    when = dt.datetime(year, month, day, hour, minute, tzinfo=tz)
                else:
                    # No year: the one that puts the event nearest to now.
                    when = min((dt.datetime(local_now.year + d, month, day, hour, minute, tzinfo=tz)
                                for d in (-1, 0, 1)), key=lambda w: abs((w - local_now).total_seconds()))
            except ValueError:
                continue
            span = m.span()
            if not tz_key and g.get("tz"):
                span = (span[0], m.start("tz"))
            return int(when.timestamp()), span
    return None, None


def parse_event(name, default_tz="America/New_York", now=None):
    """Recognize event-slot channels.

    'Peacock 02: RACEDAY LIVE: Seattle SMX @ 22 Oct 01:45 PM ET' ->
      {'net': 'Peacock', 'slot': 2, 'title': 'RACEDAY LIVE: Seattle SMX',
       'start': <epoch>, 'lang': None, 'placeholder': False}
    Returns None for ordinary channels.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    shaped = _reshape((name or "").strip())
    m = _EVENT.match(shaped)
    if not m:
        return None
    net = tidy(re.sub(r"\[[^\]]*\]", " ", m.group("net")))  # "NBA LIVE [KM]": the bracket is the feed
    slot, rest = int(m.group("slot")), (m.group("rest") if m.group("inner") is None else m.group("inner")).strip()
    # A feed named for its country ("... @ Nov 7 12:55 PM :Viaplay NL 06") writes that country's clock:
    # 2. Bundesliga's 13:00 kickoff is "12:55 PM" there, not in New York. A zone in the name still wins.
    # (VG is Norway's VGTV, the one such feed without a country code.)
    default_tz = NET_ZONES.get(net.split()[-1], default_tz)
    if fold(rest) in PLACEHOLDERS or not fold(rest) or fold(rest) == fold(net):
        return {"net": net, "slot": slot, "title": "", "start": None, "lang": None, "placeholder": True}

    # A reshaped one's text is the provider's own ("BL: Highlights XXL-FCU - KOE"): no codes at its start.
    title, info = strip_tags(rest, lead=shaped == (name or "").strip())
    start = None
    iso = _ISO_TAIL.search(title)
    if iso:
        start, _ = _parse_when(iso.group(1), default_tz, now)
        title = tidy(title[:iso.start()])
    # A time written out as well ("Flyers Oct 27 6:30PM ET (2026-...)"): the ISO one wins, the text goes.
    at = title.rfind("@")
    when_text = title[at + 1:] if at >= 0 else title
    found, span = _parse_when(when_text, default_tz, now)
    if found is None and at >= 0:  # "4pm Sabres @ Kings": that @ was "at"
        at, when_text = -1, title
        found, span = _parse_when(when_text, default_tz, now)
    if found is not None:
        start = found if start is None else start
        offset = at + 1 if at >= 0 else 0
        cut_from = at if at >= 0 else offset + span[0]
        title = tidy(title[:cut_from] + title[offset + span[1]:])
        title = re.sub(r"[\s\-|(]+$", "", title)

    # Without a time or a matchup it's probably a normal channel ("WFLA 8 - Tampa"), unless it was
    # one of the shapes reshape() knows: those are always slots.
    if start is None and not _MATCHUP.search(title) and shaped == (name or "").strip():
        return None
    if fold(title) in PLACEHOLDERS or not fold(title):
        return {"net": net, "slot": slot, "title": "", "start": start, "lang": info["lang"], "placeholder": True}
    return {"net": net, "slot": slot, "title": tidy(title), "start": start,
            "lang": info["lang"], "placeholder": False}


# ---------------------------------------------------------------- entity tagging

class Tagger:
    """Tags text with leagues, teams, topics and sports from aliases.json, and
    expands them into search keywords ("kraken vs oilers" -> nhl, hockey, seattle, ...).
    """

    def __init__(self, path=None, extra_aliases=None):
        with open(path or os.path.join(HERE, "aliases.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.phrases = {}       # folded phrase -> [(kind, obj)]
        self.max_words = 1
        self.leagues = {}
        for lg in data["leagues"]:
            self.leagues[lg["id"]] = lg
            for alias in lg["aliases"]:
                self._add(alias, ("league", lg))
            for row in lg["teams"]:
                abbr, city, nick, *extra = row
                team = {"abbr": abbr, "city": city, "nick": nick, "league": lg["id"], "extra": extra}
                full = nick if fold(city) in fold(nick) else f"{city} {nick}"
                self._add(full, ("team_full", team))
                self._add(nick, ("team_nick", team))
                for e in extra:
                    self._add(e, ("team_nick", team))
                self._add(abbr, ("team_abbr", team))
        self.sports = data["sports"]
        for topic in data["topics"]:
            for alias in topic["aliases"]:
                self._add(alias, ("topic", topic))
        for key, aliases in (extra_aliases or {}).items():
            topic = {"id": "user:" + fold(key), "sport": None, "aliases": [key, *aliases]}
            for alias in topic["aliases"]:
                self._add(alias, ("topic", topic))

    def _add(self, phrase, entry):
        key = fold(phrase)
        if key:
            self.phrases.setdefault(key, []).append(entry)
            self.max_words = max(self.max_words, len(key.split()))

    def _find(self, folded, kinds):
        words = folded.split()
        out = []
        for n in range(min(self.max_words, len(words)), 0, -1):
            for i in range(len(words) - n + 1):
                for entry in self.phrases.get(" ".join(words[i:i + n]), ()):
                    if entry[0] in kinds:
                        out.append(entry)
        return out

    def tag(self, text, context=""):
        """Returns (tags, keywords): tags like {'nhl', 'team:nhl:sea', 'supercross'};
        keywords is a space-joined string of everything that should find this text."""
        folded = fold(text)
        ctx = fold(context)
        tags, kw = set(), set()
        leagues_here = {lg["id"] for _, lg in self._find(folded + " " + ctx, {"league"})}

        def add_team(team):
            tags.add(team["league"])
            tags.add(f"team:{team['league']}:{team['abbr'].lower()}")
            kw.update(fold(x) for x in (team["city"], team["nick"], team["abbr"], *team["extra"]))
            add_league(self.leagues[team["league"]])

        def add_league(lg):
            tags.add(lg["id"])
            kw.update(fold(a) for a in lg["aliases"])
            kw.update(self.sports.get(lg["sport"], []))

        for lid in leagues_here:
            add_league(self.leagues[lid])

        # "A vs B": pick the league both sides share (Kings vs Jets -> NHL, not NBA/NFL).
        sides = _MATCHUP.split(re.sub(r"^.*?:\s*", "", text, count=1) if ":" in text else text)
        if len(sides) == 2:
            a, b = ([m[0] for m in self._side_matches(s)] for s in sides)
            shared = {t["league"] for t in a} & {t["league"] for t in b}
            if leagues_here & shared:
                shared &= leagues_here
            for team in a + b:
                if team["league"] in shared:
                    add_team(team)

        for kind, team in self._find(folded, {"team_full"}):
            add_team(team)
        # A bare nickname ("Kraken") only counts when the league is in context,
        # so "Heat TV" or "Jazz FM" don't turn into NBA.
        for kind, team in self._find(folded, {"team_nick"}):
            if team["league"] in leagues_here or team["league"] in tags:
                add_team(team)

        for kind, topic in self._find(folded + " " + ctx, {"topic"}):
            tags.add(topic["id"])
            kw.update(fold(a) for a in topic["aliases"])
            kw.update(self.sports.get(topic["sport"], []))

        kw -= set(folded.split())  # the title is searched anyway
        return tags, " ".join(sorted(k for k in kw if k))

    def _side_matches(self, side):
        """Teams named in one side of a matchup: [(team, start, end, words)], spans in side."""
        words = []
        for m in re.finditer(r"\S+", side):
            words += [(w, m.start(), m.end()) for w in fold(m.group(0)).split()]
        bare = fold(re.sub(r"\(.*?\)|#\d+", "", side)).split()
        found = []
        for n in range(min(self.max_words, len(words)), 0, -1):
            for i in range(len(words) - n + 1):
                for kind, team in self.phrases.get(" ".join(w for w, _, _ in words[i:i + n]), ()):
                    # An abbreviation ("SEA") only when it's all there is on that side.
                    if kind in ("team_full", "team_nick") or (kind == "team_abbr" and len(bare) == 1):
                        start, end = words[i][1], words[i + n - 1][2]
                        if self._own_team(side, start, end, team, kind == "team_full"):
                            found.append((team, start, end, n))
        return found

    def _own_team(self, side, start, end, team, full):
        """A name is the pro team unless another town or a squad level is attached:
        'Belleville Senators', 'Penrith Panthers', 'Austin FC II', 'Bruins U15' aren't."""
        before = side[:start].rstrip()
        if not full and before and before[-1] not in ":|-(/,":
            prev = fold(before.split()[-1])
            city = fold(team["city"])
            initials = "".join(w[0] for w in city.split())
            ok = (not prev or prev.isdigit() or prev in ("the", city, initials, fold(team["abbr"]))
                  or any(k == "league" for k, _ in self.phrases.get(prev, ())))
            if not ok:
                return False
        after = fold(side[end:].split("(")[0]).split()
        return not (after and re.fullmatch(r"ii|iii|b|u\d+|aaa?|academy|reserves|jrs?|juniors", after[0]))

    def _note(self, text):
        """What's left around a matchup, minus league names and sport words:
        'NFL Football: Prime Vision 2026 Week 7' -> 'Prime Vision 2026 Week 7'."""
        text = re.sub(r"[()]", " ", text)
        keep = []
        for chunk in re.split(r"\s*(?:[:|]|\s-\s)\s*", text):
            words = [w for w in chunk.split() if fold(w)]
            folded = [fold(w) for w in words]
            drop = set()
            for n in range(min(self.max_words, len(folded)), 0, -1):
                for i in range(len(folded) - n + 1):
                    phrase = " ".join(folded[i:i + n])
                    # "NFL", "NFL Football", "Major League Soccer" go; "World Series", "SNF" stay.
                    league = any(k == "league" and (phrase.split()[0] == lg["id"] or "league" in phrase)
                                 for k, lg in self.phrases.get(phrase, ()))
                    if league or phrase in SPORT_WORDS:
                        drop.update(range(i, i + n))
            chunk = tidy(" ".join(w for i, w in enumerate(words) if i not in drop))
            if fold(chunk):
                keep.append(chunk)
        return " · ".join(keep)

    def matchup(self, text, context=""):
        """'NFL: Atlanta Falcons at Chicago Bears' ->
        {'league': 'nfl', 'teams': [atl, chi], 'at': True, 'note': ''}, where each team is
        {'abbr', 'city', 'nick', ...} from aliases.json. None unless both sides are teams
        of one league."""
        found = list(_MATCHUP.finditer(text))
        if len(found) != 1:
            return None
        sep = found[0]
        a_side, b_side = text[:sep.start()], text[sep.end():]
        a, b = self._side_matches(a_side), self._side_matches(b_side)
        shared = {t["league"] for t, *_ in a} & {t["league"] for t, *_ in b}
        if len(shared) > 1:
            here = {lg["id"] for _, lg in self._find(fold(text + " " + context), {"league"})}
            shared &= here
        if len(shared) != 1:
            return None
        league = shared.pop()
        # Longest name wins; on ties the one nearest the "vs".
        ta = max((m for m in a if m[0]["league"] == league), key=lambda m: (m[3], m[2]))
        tb = max((m for m in b if m[0]["league"] == league), key=lambda m: (m[3], -m[1]))
        if ta[0] is tb[0]:
            return None
        note = " · ".join(n for n in (self._note(a_side[:ta[1]]), self._note(b_side[tb[2]:])) if n)
        return {"league": league, "teams": [ta[0], tb[0]],
                "at": sep.group(0).strip().lower() in ("at", "@"), "note": note}


SPORT_WORDS = {"football", "basketball", "hockey", "baseball", "soccer", "live", "national", "en vivo"}
