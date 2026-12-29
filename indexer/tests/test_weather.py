import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import weather  # noqa: E402

GEO_US = {"results": [{"name": "Des Moines", "latitude": 41.5869, "longitude": -93.625, "country_code": "US",
                        "admin1": "Iowa"}]}
GEO_NO = {"results": [{"name": "Oslo", "latitude": 59.9127, "longitude": 10.7461, "country_code": "NO"}]}
NOAA_PTS = {"properties": {"forecastHourly": "https://api.weather.gov/gridpoints/DMX/1,1/forecast/hourly"}}
NOAA_NOW = {"properties": {"periods": [{"temperature": 72, "temperatureUnit": "F", "shortForecast": "Mostly Clear"}]}}
MET_NOW = {"properties": {"timeseries": [{"data": {
    "instant": {"details": {"air_temperature": 12.6}},
    "next_1_hours": {"summary": {"symbol_code": "partlycloudy_day"}}}}]}}


class Weather(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def fake(self, routes):
        calls = []

        def get_json(url, headers=None):
            calls.append((url, headers or {}))
            for prefix, answer in routes.items():
                if url.startswith(prefix):
                    if isinstance(answer, Exception):
                        raise answer
                    return answer
            raise AssertionError(f"unexpected URL {url}")
        return get_json, calls

    def test_noaa(self):
        get_json, calls = self.fake({
            weather.GEO_URL: GEO_US, weather.NOAA_POINTS: NOAA_PTS, "https://api.weather.gov/gridpoints/": NOAA_NOW})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            out = weather.get("IA, Des Moines", self.dir, now=1000)
        self.assertEqual(out, {"temp": 72, "unit": "F", "condition": "Mostly Clear", "icon": "sun", "city": "Des Moines"})
        self.assertEqual(len(calls), 3)
        with open(os.path.join(self.dir, "weather.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved["IA, Des Moines"]["lat"], 41.5869)
        self.assertEqual(saved["IA, Des Moines"]["city"], "Des Moines")

    def test_place_formats(self):
        self.assertEqual(weather._place("Des Moines, IA"), ("Des Moines", "IA"))
        self.assertEqual(weather._place("IA, Des Moines"), ("Des Moines", "IA"))
        self.assertEqual(weather._place("Des Moines"), ("Des Moines", ""))
        self.assertEqual(weather._place("  des moines , ia "), ("des moines", "IA"))

    def test_state_hint_picks_the_right_city(self):
        geo = {"results": [
            {"name": "Des Moines", "latitude": 36.76, "longitude": -103.83, "country_code": "US", "admin1": "New Mexico"},
            {"name": "Des Moines", "latitude": 41.5869, "longitude": -93.625, "country_code": "US", "admin1": "Iowa"},
        ]}
        for market in ("Des Moines, IA", "IA, Des Moines"):
            with self.subTest(market=market):
                d = tempfile.mkdtemp()
                get_json, calls = self.fake({
                    weather.GEO_URL: geo, weather.NOAA_POINTS: NOAA_PTS,
                    "https://api.weather.gov/gridpoints/": NOAA_NOW})
                with mock.patch.object(weather, "_get_json", side_effect=get_json):
                    out = weather.get(market, d, now=1000)
                self.assertEqual(out["city"], "Des Moines")
                self.assertEqual(out["temp"], 72)
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
                self.assertEqual((query["name"], query["countryCode"]), (["Des Moines"], ["US"]))
                with open(os.path.join(d, "weather.json")) as f:
                    saved = json.load(f)
                self.assertEqual(saved[market]["lat"], 41.5869)
                self.assertEqual(saved[market]["city"], "Des Moines")

    def test_changed_lookup_does_not_keep_a_wrong_cached_place(self):
        path = os.path.join(self.dir, "weather.json")
        wrong = {"temp": 1, "unit": "F", "condition": "Clear", "icon": "sun", "city": "Wrong"}
        for old_entry in (
            {"lat": 0.0, "lon": 0.0, "city": "Wrong", "us": True, "at": 1000, "weather": wrong},
            {"place": "IA|", "lat": 0.0, "lon": 0.0, "city": "Wrong", "us": True, "at": 1000, "weather": wrong},
        ):
            with self.subTest(old_entry=old_entry):
                with open(path, "w") as f:
                    json.dump({"Des Moines, IA": old_entry}, f)
                get_json, calls = self.fake({
                    weather.GEO_URL: GEO_US, weather.NOAA_POINTS: NOAA_PTS,
                    "https://api.weather.gov/gridpoints/": NOAA_NOW})
                with mock.patch.object(weather, "_get_json", side_effect=get_json):
                    out = weather.get("Des Moines, IA", self.dir, now=1060)
                self.assertEqual(out, {"temp": 72, "unit": "F", "condition": "Mostly Clear", "icon": "sun",
                                       "city": "Des Moines"})
                self.assertEqual(len(calls), 3)

    def test_met_fallback(self):
        get_json, _ = self.fake({
            weather.GEO_URL: GEO_US, weather.NOAA_POINTS: RuntimeError("NOAA down"), weather.MET_URL: MET_NOW})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            out = weather.get("IA, Des Moines", self.dir, now=1000)
        self.assertEqual(out, {"temp": 13, "unit": "C", "condition": "Partly cloudy", "icon": "partly", "city": "Des Moines"})

    def test_met_outside_us(self):
        get_json, _ = self.fake({weather.GEO_URL: GEO_NO, weather.MET_URL: MET_NOW})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            out = weather.get("Oslo", self.dir, now=1000)
        self.assertEqual(out, {"temp": 13, "unit": "C", "condition": "Partly cloudy", "icon": "partly", "city": "Oslo"})

    def test_cache_hit_geocodes_once(self):
        get_json, calls = self.fake({
            weather.GEO_URL: GEO_US, weather.NOAA_POINTS: NOAA_PTS, "https://api.weather.gov/gridpoints/": NOAA_NOW})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            first = weather.get("Des Moines", self.dir, now=1000)
            second = weather.get("Des Moines", self.dir, now=1000 + 60)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 3)
        # Asks again after the cache runs out, but doesn't geocode a second time.
        before = len(calls)
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            again = weather.get("Des Moines", self.dir, now=1000 + weather.CACHE_SECONDS + 1)
        self.assertEqual(again, first)
        self.assertEqual(len(calls), before + 2)
        self.assertEqual(sum(1 for url, _ in calls if url.startswith(weather.GEO_URL)), 1)

    def test_user_agent(self):
        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"ok": true}'

        with mock.patch("urllib.request.urlopen", return_value=Reply()) as open_:
            weather._get_json("https://example.invalid/x")
        req = open_.call_args[0][0]
        self.assertEqual(req.get_header("User-agent"), weather.UA)

    def test_blank_market(self):
        with mock.patch.object(weather, "_get_json", side_effect=AssertionError("no network")):
            self.assertIsNone(weather.get("", self.dir))
            self.assertIsNone(weather.get("   ", self.dir, now=1000))

    def test_errors_return_none(self):
        get_json, _ = self.fake({weather.GEO_URL: RuntimeError("offline"), weather.MET_URL: RuntimeError("offline")})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            self.assertIsNone(weather.get("Des Moines", self.dir, now=1000))

        get_json, _ = self.fake({weather.GEO_URL: GEO_US, weather.NOAA_POINTS: RuntimeError("x"), weather.MET_URL: RuntimeError("y")})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            self.assertIsNone(weather.get("Des Moines", self.dir, now=1000))

        get_json, _ = self.fake({weather.GEO_URL: {"results": []}})
        with mock.patch.object(weather, "_get_json", side_effect=get_json):
            self.assertIsNone(weather.get("Nowhere", self.dir, now=1000))


if __name__ == "__main__":
    unittest.main()
