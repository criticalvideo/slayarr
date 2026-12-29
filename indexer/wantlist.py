"""Watch lists: one per key. Whatever you saved (a name, a link, a note) and, once it's known,
the movie or show in the catalog it points at.

File in DATA_DIR:
  lists.json  {"<key id>": [{"id", "text", "url", "note", "at", "done", "pick"}]}
              note: a shared link's title (YouTube's); pick: {"k": movie|series, "id", "t"},
              or {"k": "none"} when it isn't in the catalog (the app stops guessing)

Matching here is exact (folded, spaces ignored, with or without the year): enough to link
"Bloodsport" and to say so to Siri. The app suggests near misses.

Stdlib only.
"""

import re
import secrets
import threading
import time

from access import atomic_write, load
from normalize import fold

MAX_ITEMS = 500
MAX_TEXT = 300
KINDS = {"movie": "movies", "series": "shows"}

# Words around a title that aren't the title: "add bloodsport to slayarr", "the movie heat".
_LEAD = re.compile(r"^(?:please\s+)?(?:add|save|remember|want(?:\s+to\s+watch)?|watch)\s+", re.I)
_TAIL = re.compile(r"\s+(?:to|on|in)\s+(?:my\s+)?(?:slayarr|list|watch\s*list)\s*$", re.I)
_KIND = re.compile(r"^(?:the\s+)?(movie|film|show|tv\s+show|series)\s+|\s+(?:the\s+)?(movie|film|show|tv\s+show|series)$", re.I)
_SEASON = re.compile(r"\s+(?:season|series|s)\s*\d+\b.*$", re.I)
_YEAR = re.compile(r"\s*\(?((?:19|20)\d\d)\)?\s*$")
# A clip's title: "Bloodsport (1988) - Final Fight Scene | Movieclips" -> Bloodsport, 1988.
_CLIP = re.compile(r"^(.+?)\s*\(((?:19|20)\d\d)\)")
_URL = re.compile(r"https?://\S+")


def squash(text):
    return fold(text).replace(" ", "")


def guesses(text, note=None):
    """[(title, year or None, kind hint or None)] to look up, best first."""
    out = []
    for src in (text, note):
        s = _URL.sub(" ", src or "").strip()
        if not s:
            continue
        m = _CLIP.match(s)
        if m:
            out.append((m[1], int(m[2]), None))
        s = _TAIL.sub("", _LEAD.sub("", s)).strip()
        hint = None
        m = _KIND.search(s)
        if m:
            word = (m[1] or m[2]).lower()
            hint = "movie" if word in ("movie", "film") else "series"
            s = _KIND.sub("", s).strip()
        if _SEASON.search(s):
            hint, s = "series", _SEASON.sub("", s).strip()
        year = None
        m = _YEAR.search(s)
        if m and m.start() > 0:
            year, s = int(m[1]), s[:m.start()].strip()
        if src is note:
            s = re.split(r"\s+[-|–—]\s+", s)[0]  # a clip's "Title - scene" or "Title | channel"
        if s:
            out.append((s, year, hint))
    return out


def match(text, note, rows):
    """The one catalog row this names, ("ambiguous", [rows]) or None.
    rows: {"movie": [...], "series": [...]} as the indexer builds them."""
    for title, year, hint in guesses(text, note):
        want = squash(title)
        if not want:
            continue
        found = [(k, r) for k in KINDS if hint in (None, k) for r in rows.get(k) or ()
                 if squash(r.get("t")) == want and (not year or not r.get("y") or r["y"] == year)]
        if not found:
            continue
        # The same title from several sources (the provider and Plex) is one thing; the provider's first.
        same = {}
        for k, r in found:
            same.setdefault((k, r.get("y")), []).append(r)
        if len(same) == 1:
            (k, _), rs = next(iter(same.items()))
            r = sorted(rs, key=lambda r: str(r["id"]).startswith("px"))[0]
            return {"k": k, "id": r["id"], "t": f"{r['t']} ({r['y']})" if r.get("y") else r["t"]}
        return ("ambiguous", [r for rs in same.values() for r in rs])
    return None


def reply(item, found):
    """What Siri (or the share sheet) says back."""
    name = item["text"] if not item.get("url") else (item.get("note") or "that link")
    if item.get("dup"):
        return f"{found['t']} is already on your list."
    if isinstance(found, dict):
        return f"Added {found['t']}. It's in your {KINDS[found['k']]}."
    if found:
        return f"Added {name}. There's more than one; pick it in your slayarr list."
    return f"Added {name}. It isn't in the library yet; your list will show it when it is."


class Lists:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.lists = load(path, {})

    def get(self, uid):
        return list(self.lists.get(uid, []))

    def add(self, uid, text, url=None, note=None, pick=None):
        text = " ".join((text or "").split())[:MAX_TEXT]
        if not text and not url:
            raise ValueError("nothing to add")
        item = {"id": "w" + secrets.token_hex(4), "text": text or url, "at": int(time.time())}
        if url:
            item["url"] = url[:2000]
        if note:
            item["note"] = note[:MAX_TEXT]
        if pick:
            item["pick"] = pick
        with self.lock:
            items = self.lists.setdefault(uid, [])
            same = pick and next((i for i in items if not i.get("done") and i.get("pick") == pick), None)
            if same:
                return dict(same, dup=True)  # said twice (Siri, a second device): once on the list
            if len(items) >= MAX_ITEMS:
                raise ValueError(f"your list is full ({MAX_ITEMS}): remove some first")
            items.insert(0, item)
            self._save()
        return item

    def update(self, uid, item_id, **fields):
        """fields: done (True/False), pick (a dict, or None to guess again)."""
        with self.lock:
            item = next((i for i in self.lists.get(uid, []) if i["id"] == item_id), None)
            if not item:
                raise KeyError(item_id)
            if "done" in fields:
                if fields["done"]:
                    item["done"] = int(time.time())
                else:
                    item.pop("done", None)
            if "pick" in fields:
                if fields["pick"]:
                    item["pick"] = fields["pick"]
                else:
                    item.pop("pick", None)
            self._save()
        return item

    def remove(self, uid, item_id):
        with self.lock:
            items = self.lists.get(uid, [])
            if not any(i["id"] == item_id for i in items):
                raise KeyError(item_id)
            self.lists[uid] = [i for i in items if i["id"] != item_id]
            self._save()

    def _save(self):
        atomic_write(self.path, self.lists)
