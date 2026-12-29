"""Runs tests/cases.json: what the parser must make of real provider names."""

import datetime as dt
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import catalog  # noqa: E402
from normalize import is_adult, is_separator, live_tags, parse_event, provider_tags, strip_live_tag, strip_tags, title_year  # noqa: E402

with open(os.path.join(HERE, "cases.json"), encoding="utf-8") as f:
    CASES = json.load(f)["cases"]


def run(case):
    """The parser's answer for one case, in the same shape as its "out"."""
    fn, name, cat = case["fn"], case["in"], case.get("cat", "")
    if fn == "separator":
        return is_separator(name)
    if fn == "adult":
        return is_adult(name)
    if fn == "tags":
        title, info = strip_tags(name, cat)
        return {"title": title, **info}
    if fn == "title_year":
        title, year, info = title_year(name, cat, set(case.get("tags", ())))
        return {"title": title, "year": year, **info}
    if fn == "provider_tags":
        return sorted(provider_tags(name))
    if fn == "live_tags":
        return sorted(live_tags(name))
    if fn == "live_tag":
        title, info = strip_tags(name, cat)
        return strip_live_tag(title, info, set(case.get("tags", ())))
    if fn == "category_lang":
        return catalog._category_langs([{"category_id": 1, "category_name": name}])["1"]
    if fn == "event":
        now = dt.datetime.fromisoformat(case["now"]) if case.get("now") else None
        e = parse_event(name, now=now)
        if e and e["start"] is not None:
            tz = now.tzinfo if now else dt.timezone.utc
            e["start"] = dt.datetime.fromtimestamp(e["start"], tz).isoformat()
            # A case states its offset; compare in that one ("-05:00" after the clocks change).
            want = (case["out"] or {}).get("start")
            if want:
                e["start"] = dt.datetime.fromtimestamp(dt.datetime.fromisoformat(e["start"]).timestamp(),
                                                       dt.datetime.fromisoformat(want).tzinfo).isoformat()
        return e
    raise ValueError(f"unknown fn {fn}")


class Cases(unittest.TestCase):
    def test_cases(self):
        for case in CASES:
            with self.subTest(case=f"[{case['from']}] {case['fn']}: {str(case['in'])[:80]}"):
                got, want = run(case), case["out"]
                if isinstance(want, dict) and isinstance(got, dict):
                    got = {k: got.get(k) for k in want}
                self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main()
