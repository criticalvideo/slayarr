#!/usr/bin/env python3
"""Parser report from the indexer's cached provider lists (no provider calls).

    python3 report.py /path/to/indexer-data [search words...]

Shows how live names were understood: events found, names that look like events
but didn't parse, separators dropped, merges, and tagging. With search words,
lists the rows whose title or keywords contain them.
"""

import gzip
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalog  # noqa: E402
from normalize import Tagger, fold, is_separator, parse_event  # noqa: E402


def load(data_dir, name):
    with gzip.open(os.path.join(data_dir, "raw", name + ".json.gz"), "rt", encoding="utf-8") as f:
        return json.load(f)


def main():
    data_dir, words = sys.argv[1], [fold(w) for w in sys.argv[2:]]
    cats, streams = load(data_dir, "live_categories"), load(data_dir, "live_streams")
    tagger = Tagger()
    rows, _ = catalog.build_live(cats, streams, tagger, {"en"})

    names = [s.get("name") or "" for s in streams]
    seps = [n for n in names if is_separator(n)]
    events = [(n, parse_event(n)) for n in names]
    parsed = [(n, e) for n, e in events if e and not e["placeholder"]]
    empty = [n for n, e in events if e and e["placeholder"]]
    # Looks like an event slot ("Name 12: ...") but wasn't recognised.
    suspicious = [n for n, e in events if not e and re.match(r"^[A-Za-z][\w+ .]*?\s\d{1,3}\s*[:|-]", n)]
    untimed = [n for n, e in parsed if not e["start"]]

    print(f"{len(streams)} live entries -> {len(rows)} rows "
          f"({sum(1 for r in rows if r['ev'])} events, {sum(1 for r in rows if r['x'])} other-language)")
    print(f"separators dropped: {len(seps)}   empty event slots dropped: {len(empty)}")
    print(f"events parsed: {len(parsed)}   without a start time: {len(untimed)}")
    print("\nevent networks:", ", ".join(f"{k} ({v})" for k, v in Counter(e["net"] for _, e in parsed).most_common(25)))
    for title, items in (("looks like an event, not parsed", suspicious), ("event without a time", untimed)):
        if items:
            print(f"\n{title} (first 25 of {len(items)}):")
            for n in items[:25]:
                print("   ", n)
    print("\nsample events:")
    for n, e in parsed[:15]:
        print(f"    {n!r}\n      -> {e['title']!r} start={e['start']} lang={e['lang']}")
    tagged = Counter(t for r in rows for t in tagger.tag(r["t"], r["c"])[0] if not t.startswith("team"))
    print("\ntags:", ", ".join(f"{k} ({v})" for k, v in tagged.most_common(30)))
    if words:
        print(f"\nrows matching {' '.join(words)}:")
        for r in rows:
            hay = fold(r["t"]) + " " + r["k"]
            if all(w in hay for w in words):
                print(f"    [{'EV' if r['ev'] else 'CH'}] {r['t']}  ·  {r['c']}  ·  x{r['n']}")


if __name__ == "__main__":
    main()
