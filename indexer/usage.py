"""Provider connection history: how many of the subscription's connections were in use, when.

The indexer asks the provider (player_api user_info: active_cons, max_connections) once a
minute and keeps each answer with how many of those were slayarr's own streams. One line per
sample in usage.log ("ts active limit ours"), the last KEEP_DAYS; in memory as small arrays.
A minute with no line is a gap (the indexer was down, or the provider didn't answer).

Stdlib only.
"""

import array
import bisect
import datetime as dt
import os
import threading

KEEP_DAYS = 180
EVERY = 60  # seconds between samples


class Usage:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.ts = array.array("l")
        self.active, self.limit, self.ours = array.array("h"), array.array("h"), array.array("h")
        self.pruned = 0.0
        self._load()

    def _load(self):
        torn = False
        try:
            with open(self.path) as f:
                for line in f:
                    torn = not line.endswith("\n")
                    try:
                        t, a, m, o = (int(x) for x in line.split())
                    except ValueError:
                        continue  # a line cut short by a crash
                    if not self.ts or t > self.ts[-1]:
                        self._add(t, a, m, o)
        except FileNotFoundError:
            pass
        if torn:  # so the next sample starts its own line
            with open(self.path, "a") as f:
                f.write("\n")

    def _add(self, t, a, m, o):
        self.ts.append(t)
        self.active.append(a)
        self.limit.append(m)
        self.ours.append(min(o, a))

    def record(self, t, active, limit, ours):
        t = int(t)
        with self.lock:
            if self.ts and t <= self.ts[-1]:
                return
            self._add(t, active, limit, ours)
            with open(self.path, "a") as f:
                f.write(f"{t} {active} {limit} {min(ours, active)}\n")
            if t - self.pruned > 86400:
                self._prune(t)

    def _prune(self, now):
        """Forget samples older than KEEP_DAYS (once a day), and rewrite the file without them."""
        self.pruned = now
        cut = now - KEEP_DAYS * 86400
        i = bisect.bisect_left(self.ts, cut)
        if not i:
            return
        for a in (self.ts, self.active, self.limit, self.ours):
            del a[:i]
        with open(self.path + ".tmp", "w") as f:
            f.writelines(f"{t} {a} {m} {o}\n" for t, a, m, o in zip(self.ts, self.active, self.limit, self.ours))
        os.replace(self.path + ".tmp", self.path)

    def _rows(self, start, end):
        with self.lock:
            i, j = bisect.bisect_left(self.ts, start), bisect.bisect_left(self.ts, end)
            return list(zip(self.ts[i:j], self.active[i:j], self.limit[i:j], self.ours[i:j]))

    def series(self, start, end, step, tz):
        """Buckets of step seconds from start to end (lined up with tz's clock): each is
        [t, peak, ours at the peak, limit, minutes at the limit], or [t] with no samples."""
        off = int(dt.datetime.fromtimestamp(end, tz).utcoffset().total_seconds())
        first = (start + off) // step * step - off
        out = [[t] for t in range(first, end, step)]
        for t, a, m, o in self._rows(first, end):
            b = out[(t - first) // step]
            if len(b) == 1:
                b += [a, o, m, 0]
            elif a > b[1]:
                b[1:3] = [a, o]
            b[3] = max(b[3], m)
            b[4] += int(m > 0 and a >= m)
        return out

    def week(self, start, end, tz):
        """By weekday (0 Monday) and hour in tz: for each hour of each day seen, its peak; then
        per weekday-hour, [days seen, mean peak, highest peak, days it reached the limit]."""
        hours = {}
        for t, a, m, _ in self._rows(start, end):
            d = dt.datetime.fromtimestamp(t, tz)
            h = hours.setdefault((d.date(), d.hour), [0, 0])
            h[0] = max(h[0], a)
            h[1] = h[1] or int(m > 0 and a >= m)
        grid = [[[0, 0.0, 0, 0] for _ in range(24)] for _ in range(7)]
        for (day, hour), (peak, hit) in hours.items():
            c = grid[day.weekday()][hour]
            c[0] += 1
            c[1] += peak
            c[2] = max(c[2], peak)
            c[3] += hit
        for row in grid:
            for c in row:
                c[1] = round(c[1] / c[0], 2) if c[0] else 0
        return grid

    def first(self):
        with self.lock:
            return self.ts[0] if self.ts else None
