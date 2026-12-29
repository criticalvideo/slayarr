"""Player recordings: what a device's players logged while recording was on (the admin switches
it on in the player's debug panel), kept on the server so a problem overnight can be read in
the morning, after the episode, the page or the tab is long gone.

One file per device (<dev>.jsonl, a line per log entry: {t (the device's clock, ms), p (which
player on that device), s (source), m (message)}) and its name (<dev>.label). Pass and key
values are blanked before anything is written. Files not written to for KEEP_DAYS go.

Stdlib only.
"""

import json
import os
import re
import threading
import time

KEEP_DAYS = 7
MAX_FILE = 20 << 20   # a longer recording starts over (the older half kept as .old)
MAX_LINES = 2000      # per request
DEV_RE = re.compile(r"^[a-z0-9]{6,16}$")
SECRET_RE = re.compile(r"((?:[?&]|\b)(?:p|key|token|X-Plex-Token|password|username)=)[^&\s\"']+", re.I)


def clean(s, n=2000):
    return SECRET_RE.sub(r"\1…", re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(s)))[:n]


class DevLogs:
    def __init__(self, path):
        self.dir = path
        self.lock = threading.Lock()
        os.makedirs(path, exist_ok=True)
        self.prune()

    def _file(self, dev, ext="jsonl"):
        return os.path.join(self.dir, f"{dev}.{ext}")

    def add(self, dev, label, player, lines):
        """False for a bad device id; lines: [{t, s, m}]."""
        if not DEV_RE.match(dev or ""):
            return False
        player = re.sub(r"[^a-z0-9]", "", str(player or ""))[:8]
        out = []
        for x in lines[:MAX_LINES]:
            try:
                out.append(json.dumps({"t": int(x["t"]), "p": player, "s": clean(x.get("s", ""), 20), "m": clean(x.get("m", ""))},
                                      ensure_ascii=False) + "\n")
            except (KeyError, TypeError, ValueError):
                continue
        with self.lock:
            f = self._file(dev)
            if os.path.exists(f) and os.path.getsize(f) > MAX_FILE:
                os.replace(f, self._file(dev, "old"))
            with open(f, "a", encoding="utf-8") as fh:
                fh.writelines(out)
            if label:
                with open(self._file(dev, "label"), "w", encoding="utf-8") as fh:
                    fh.write(clean(label, 80))
        return True

    def devices(self):
        out = []
        for name in os.listdir(self.dir):
            dev, ext = os.path.splitext(name)
            if ext != ".jsonl":
                continue
            f = self._file(dev)
            out.append({"dev": dev, "label": self._label(dev), "size": os.path.getsize(f), "last": int(os.path.getmtime(f))})
        return sorted(out, key=lambda d: -d["last"])

    def _label(self, dev):
        try:
            with open(self._file(dev, "label"), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def read(self, dev, since=0, limit=5000):
        """The last `limit` lines after `since` (ms), oldest first."""
        if not DEV_RE.match(dev or ""):
            return None
        lines = []
        for ext in ("old", "jsonl"):
            try:
                with open(self._file(dev, ext), encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            x = json.loads(line)
                        except ValueError:
                            continue
                        if x.get("t", 0) > since:
                            lines.append(x)
            except OSError:
                pass
        lines.sort(key=lambda x: x["t"])  # players on one device send out of step
        return {"dev": dev, "label": self._label(dev), "lines": lines[-limit:], "more": max(0, len(lines) - limit)}

    def clear(self, dev):
        if not DEV_RE.match(dev or ""):
            return False
        for ext in ("jsonl", "old", "label"):
            try:
                os.remove(self._file(dev, ext))
            except OSError:
                pass
        return True

    def prune(self, now=None):
        cut = (now or time.time()) - KEEP_DAYS * 86400
        for name in os.listdir(self.dir):
            f = os.path.join(self.dir, name)
            try:
                if os.path.getmtime(f) < cut:
                    os.remove(f)
            except OSError:
                pass
