"""Current weather for the scoreboard, cached locally.

Keyed by the market string: SPORTS_MARKET or a TV rule's city ("Des Moines, IA",
"IA, Des Moines" or "Des Moines"). A 2-letter state hint picks the right place when the
geocoder has several with that name. The place is looked up once per market with
Open-Meteo's free geocoder, then the current weather comes from NOAA (api.weather.gov, US)
with MET Norway (api.met.no, global) as the fallback. Both are asked with a User-Agent
saying who we are, as they require. The geocode and the last result are kept in
DATA_DIR/weather.json; a result is reused for 30 minutes, and a cached place is only used
for the same lookup it was found with. Nothing here raises: no market, no place found, or
a failed lookup all give None.

get(market, data_dir) returns {"temp", "unit", "condition", "icon", "city"} or None:
  temp: whole degrees, unit "F" (NOAA) or "C" (MET Norway)
  condition: a short label ("Clear", "Partly cloudy", "Rain", ...)
  icon: one of "sun", "partly", "cloud", "rain", "snow", "storm", "fog"
  city: the place the geocoder matched for the market

Stdlib only.
"""

import json
import os
import threading
import time
import urllib.parse
import urllib.request

CACHE_SECONDS = 30 * 60
UA = "slayarr (scoreboard weather; https://slayarr.com)"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOAA_POINTS = "https://api.weather.gov/points"
MET_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
TIMEOUT = 10

_LOCK = threading.Lock()

# Open-Meteo says the state by name in admin1; a 2-letter hint is matched against it.
_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
    "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "DC": "District of Columbia",
}


def _get_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def _load(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _place(market):
    """Return (city to geocode, 2-letter state hint or "") for "City, ST", "ST, City" or "City"."""
    parts = [p.strip() for p in market.split(",") if p.strip()]
    if not parts:
        return market.strip(), ""
    if len(parts) == 1:
        return parts[0], ""
    first, last = parts[0], parts[-1]
    if len(last) == 2 and last.upper() in _STATES:
        return first, last.upper()
    if len(first) == 2 and first.upper() in _STATES:
        return last, first.upper()
    return first, ""


def _geocode(market):
    """(lat, lon, city, is_us) for a market, or None."""
    city, state = _place(market)
    params = {"name": city, "count": 10 if state else 1, "language": "en", "format": "json"}
    if state:
        # Ask for the US places with that name, then keep the one in the state we were given.
        params["countryCode"] = "US"
    q = urllib.parse.urlencode(params)
    try:
        found = (_get_json(f"{GEO_URL}?{q}") or {}).get("results") or []
        if not found:
            return None
        if state:
            want = _STATES[state].lower()
            found = [p for p in found if str(p.get("admin1") or "").strip().lower() == want]
            if not found:
                return None
        p = found[0]
        if not (p.get("latitude") is not None and p.get("longitude") is not None and p.get("name")):
            return None
        return float(p["latitude"]), float(p["longitude"]), p["name"], p.get("country_code") == "US"
    except Exception:
        return None


def _icon(text):
    t = (text or "").lower()
    if "thunder" in t or "storm" in t:
        return "storm"
    if "snow" in t or "sleet" in t or "flurr" in t or "blizzard" in t:
        return "snow"
    if "rain" in t or "shower" in t or "drizzle" in t:
        return "rain"
    if "fog" in t or "mist" in t or "haze" in t:
        return "fog"
    if "partly" in t or "scattered" in t:
        return "partly"
    if "cloud" in t or "overcast" in t:
        return "cloud"
    if "clear" in t or "sun" in t or "fair" in t:
        return "sun"
    return "cloud"


def _noaa(lat, lon, city):
    pts = _get_json(f"{NOAA_POINTS}/{lat:.4f},{lon:.4f}", {"Accept": "application/geo+json"})
    hourly = pts["properties"]["forecastHourly"]
    now = _get_json(hourly, {"Accept": "application/geo+json"})
    p = now["properties"]["periods"][0]
    cond = p.get("shortForecast") or "Clear"
    return {"temp": int(round(float(p["temperature"]))), "unit": p.get("temperatureUnit") or "F",
            "condition": cond, "icon": _icon(cond), "city": city}


MET_TEXT = (("thunder", "Thunderstorm"), ("sleet", "Sleet"), ("snow", "Snow"), ("heavyrain", "Heavy rain"),
            ("lightrain", "Light rain"), ("rain", "Rain"), ("drizzle", "Drizzle"), ("fog", "Fog"),
            ("partlycloudy", "Partly cloudy"), ("cloudy", "Cloudy"), ("clearsky", "Clear"))


def _met(lat, lon, city):
    q = urllib.parse.urlencode({"lat": f"{lat:.4f}", "lon": f"{lon:.4f}"})
    body = _get_json(f"{MET_URL}?{q}")
    point = body["properties"]["timeseries"][0]
    temp = float(point["data"]["instant"]["details"]["air_temperature"])
    nxt = point["data"].get("next_1_hours") or point["data"].get("next_6_hours") or {}
    code = ((nxt.get("summary") or {}).get("symbol_code") or "cloudy").split("_")[0]
    cond = next((text for key, text in MET_TEXT if code.startswith(key)), "Cloudy")
    return {"temp": int(round(temp)), "unit": "C", "condition": cond, "icon": _icon(code), "city": city}


def get(market, data_dir, now=None):
    """Current weather for a market (SPORTS_MARKET or a rule's city) in DATA_DIR/weather.json's cache, or None."""
    market = (market or "").strip()
    if not market or not data_dir:
        return None
    path = os.path.join(data_dir, "weather.json")
    now = time.time() if now is None else now
    city, state = _place(market)
    lookup = f"{city}|{state}"
    with _LOCK:
        saved = _load(path)
        entry = saved.get(market) if isinstance(saved.get(market), dict) else {}
        if entry.get("place") != lookup:
            # A new format or a fix to the lookup: don't keep a place found the old way.
            entry = {}
        if entry.get("weather") and now - (entry.get("at") or 0) < CACHE_SECONDS:
            return dict(entry["weather"])
        geo = None
        if entry.get("lat") is not None and entry.get("lon") is not None and entry.get("city"):
            geo = (entry["lat"], entry["lon"], entry["city"], entry.get("us", False))
        else:
            found = _geocode(market)
            if not found:
                return None
            geo = found
            entry = {**entry, "place": lookup, "lat": found[0], "lon": found[1], "city": found[2], "us": found[3]}
            saved[market] = entry
            try:
                _save(path, saved)
            except OSError:
                pass
        lat, lon, city, is_us = geo
        out = None
        if is_us:
            try:
                out = _noaa(lat, lon, city)
            except Exception:
                out = None
        if out is None:
            try:
                out = _met(lat, lon, city)
            except Exception:
                out = None
        if out is None:
            return None
        entry["at"], entry["weather"] = now, out
        saved[market] = entry
        try:
            _save(path, saved)
        except OSError:
            pass
        return dict(out)
