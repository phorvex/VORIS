"""home.py: smart-home commands for VORIS through Home Assistant. Her own code decides; no LLM in here.
Handles: weather, the TV, lights (and switches listed in home_allow.json), washer/fridge status (read only).
handle(text) returns a reply string, or None when the text is not a home command."""
import datetime
import difflib
import json
import os
import re
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
NEVER = ("goyim", "power_control", "washer", "refrigerator", "fridge", "freezer")
COND = {"clear-night": "clear", "cloudy": "cloudy", "exceptional": "unusual", "fog": "foggy", "hail": "hailing",
        "lightning": "stormy", "lightning-rainy": "stormy with rain", "partlycloudy": "partly cloudy",
        "pouring": "pouring rain", "rainy": "rainy", "snowy": "snowy", "snowy-rainy": "sleet", "sunny": "sunny",
        "windy": "windy", "windy-variant": "windy"}
FILLER = set("turn switch put flip on off out the a my please can you could lights light lamp lamps bulb bulbs in voris "
             "all of to up and shut kill set for me everything".split())


def _env(name, default=""):
    v = os.environ.get(name)
    if v:
        return v
    try:
        for line in open(os.path.join(BASE, ".env")):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return default


def _call(method, path, body=None, timeout=5):
    tok = _env("HASS_TOKEN")
    if not tok:
        raise RuntimeError("no token")
    url = _env("HASS_URL", "http://127.0.0.1:8123").rstrip("/") + path
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw else None


def _states():
    return _call("GET", "/api/states") or []


def _svc(domain, service, data):
    return _call("POST", "/api/services/%s/%s" % (domain, service), data)


def _fn(e):
    return str(e.get("attributes", {}).get("friendly_name") or e["entity_id"])


def _dom(e):
    return e["entity_id"].split(".")[0]


def _blocked(e):
    s = (e["entity_id"] + " " + _fn(e)).lower()
    return any(w in s for w in NEVER)


def _words(s):
    return re.findall(r"[a-z0-9]+", s.lower())


def _near(a, b):
    return a == b or (len(a) > 3 and len(b) > 3 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def _action(t):
    if re.search(r"\b(off|out|kill|shut)\b", t):
        return "off"
    if re.search(r"\bon\b|\bbright", t):
        return "on"
    return None


def _allow():
    try:
        return json.load(open(os.path.join(BASE, "home_allow.json"))).get("switches", {})
    except Exception:
        return {}


def _appliance(t):
    if not re.search(r"\b(washer|washing machine|laundry|fridge|refrigerator|freezer)\b", t):
        return None
    if re.search(r"\b(turn|switch|shut|start|stop|flip)\b", t):
        return "I won't switch the washer or the fridge. I can only tell you how they're doing."
    want = "washer" if re.search(r"washer|washing|laundry", t) else "refrigerator"
    out = []
    for e in _states():
        s = (e["entity_id"] + " " + _fn(e)).lower()
        if _dom(e) in ("sensor", "binary_sensor", "switch") and (want in s or (want == "refrigerator" and "fridge" in s)):
            if e["state"] not in ("unavailable", "unknown", ""):
                out.append("%s is %s" % (_fn(e), str(e["state"]).replace("_", " ")))
    if not out:
        return "I can't see the %s right now." % ("washer" if want == "washer" else "fridge")
    return ". ".join(out[:4]) + "."


def _tv(t):
    if not re.search(r"\b(tv|television|roku)\b", t):
        return None
    mp = [e for e in _states() if _dom(e) == "media_player"]
    if not mp:
        return "I don't see a TV connected."
    e = mp[0]
    ent = e["entity_id"]
    m = re.search(r"\b(open|launch|start|put on|switch to|go to|watch|play)\s+(.*)", t)
    if m:
        target = " ".join(w for w in _words(m.group(2)) if w not in ("on", "the", "tv", "television", "roku", "to", "up", "my"))
        if target:
            names = e.get("attributes", {}).get("source_list") or []
            if target in ("home", "home screen", "homescreen"):
                pick = "Home" if "Home" in names else None
            else:
                low = {n.lower(): n for n in names}
                pick = low.get(target)
                if not pick:
                    subs = [n for n in names if target in n.lower() or n.lower() in target]
                    if subs:
                        pick = min(subs, key=len)
                if not pick:
                    close = difflib.get_close_matches(target, list(low), n=1, cutoff=0.6)
                    pick = low[close[0]] if close else None
            if not pick:
                return "I couldn't find that app on the TV."
            _svc("media_player", "select_source", {"entity_id": ent, "source": pick})
            return "Opening %s." % pick
    if re.search(r"\b(pause|hold)\b", t):
        _svc("media_player", "media_pause", {"entity_id": ent})
        return "Paused."
    if re.search(r"\b(play|resume|unpause|continue)\b", t):
        _svc("media_player", "media_play", {"entity_id": ent})
        return "Playing."
    if re.search(r"\bvolume up\b|\blouder\b|\bturn it up\b|\bturn (the )?(tv|volume) up\b", t):
        _svc("media_player", "volume_up", {"entity_id": ent})
        return "Louder."
    if re.search(r"\bvolume down\b|\bquieter\b|\bturn it down\b|\bturn (the )?(tv|volume) down\b", t):
        _svc("media_player", "volume_down", {"entity_id": ent})
        return "Quieter."
    if re.search(r"\b(turn|switch|put|flip|power)\s+on\s+(the\s+)?(tv|television|roku)\b", t):
        a = "on"
    else:
        a = _action(re.sub(r"\bon (the )?(tv|television|roku)\b", "", t))
    if a == "off":
        _svc("media_player", "turn_off", {"entity_id": ent})
        return "TV off."
    if a == "on":
        _svc("media_player", "turn_on", {"entity_id": ent})
        return "TV on."
    return None


def _lights(t):
    allow = _allow()
    spoken = [k for k in allow if k and k.lower() in t]
    has_light = re.search(r"\b(lights?|lamps?|bulbs?)\b", t)
    a = _action(t)
    if spoken and a and re.search(r"\b(turn|switch|put|flip|shut)\b", t):
        done = []
        for k in spoken:
            ent = allow[k]
            if any(w in ent.lower() for w in NEVER):
                continue
            _svc("switch", "turn_" + a, {"entity_id": ent})
            done.append(k)
        if done:
            return "%s %s." % (", ".join(done).capitalize(), a)
    if not has_light:
        return None
    if not a:
        return None
    lights = [e for e in _states() if _dom(e) == "light" and not _blocked(e)]
    if not lights:
        return "I don't have any lights connected yet."
    rest = [w for w in _words(t) if w not in FILLER]
    pick = lights
    if rest and not re.search(r"\b(all|every|everything|whole)\b", t):
        scored = []
        for e in lights:
            nw = _words(_fn(e))
            s = sum(1 for w in rest if any(_near(w, x) for x in nw))
            if s:
                scored.append((s, e))
        if not scored:
            return "Which light? I have %s." % ", ".join(_fn(e) for e in lights[:6])
        best = max(s for s, _ in scored)
        pick = [e for s, e in scored if s == best]
    _svc("light", "turn_" + a, {"entity_id": [e["entity_id"] for e in pick]})
    if len(pick) == len(lights) and len(lights) > 1:
        return "Lights %s." % a
    return "%s %s." % (", ".join(_fn(e) for e in pick[:3]), a)


WEATHER_RE = re.compile(r"\b(weather|forecast)\b|\bis it (going to )?(rain|raining|snow|snowing|hot|cold)\b|\bwill it (rain|snow)\b|\bgoing to (rain|snow)\b|\bhow (hot|cold|warm) is it\b|\btemperature (outside|out)\b")


def _wx_card(at, cond, temp, fc, title="WEATHER"):
    """Pop-up weather card on her page (text and numbers only)."""
    try:
        days = []
        for d in (fc or [])[:5]:
            try:
                nm = datetime.date.fromisoformat(str(d.get("datetime", ""))[:10]).strftime("%a")
            except Exception:
                nm = "?"
            hi, lo = d.get("temperature"), d.get("templow")
            days.append({"d": nm, "hi": None if hi is None else round(hi), "lo": None if lo is None else round(lo), "c": COND.get(d.get("condition"), d.get("condition") or "")})
        hum, wind = at.get("humidity"), at.get("wind_speed")
        __import__("desk").ui("wx", title=title, temp=None if temp is None else round(temp), cond=str(cond), hum=None if hum is None else round(hum), wind=None if wind is None else round(wind), days=days, auto=26000)
    except Exception as ex:
        print("[home] weather card failed:", type(ex).__name__)


_PLACE_RE = re.compile(r"\b(?:in|for|at|near|around)\s+([a-z][a-z' ]*)")
_NOT_PLACE = set("the a an my our your this that these those here there home town area house outside inside today tomorrow tonight now next right general case it order about like terms me us weekend week morning afternoon evening night hour hours minute minutes day days monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september october november december".split())
_STOP = set("today tomorrow tonight now next right please this and on for tonight later".split())
_WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "foggy", 48: "foggy", 51: "drizzling", 53: "drizzling", 55: "drizzling", 56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "raining", 65: "raining hard", 66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snowing", 75: "snowing hard", 77: "snow grains", 80: "rain showers", 81: "rain showers", 82: "heavy rain showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail"}


def _place(t):
    m = _PLACE_RE.search(t)
    if not m:
        return None
    words = m.group(1).split()
    if not words or words[0] in _NOT_PLACE:
        return None
    out = []
    for w in words:
        if w in _STOP:
            break
        out.append(w)
    return " ".join(out[:5]) or None


def _jget(url):
    import json
    import urllib.request
    with urllib.request.urlopen(url, timeout=7) as r:
        return json.loads(r.read().decode())


def _geocode(place):
    import urllib.parse
    parts = place.split()
    for k in range(len(parts), 0, -1):
        name, rest = " ".join(parts[:k]), parts[k:]
        res = (_jget("https://geocoding-api.open-meteo.com/v1/search?count=10&language=en&format=json&name=" + urllib.parse.quote(name)) or {}).get("results") or []
        if not rest and len(parts) > 1:
            res = [x for x in res if str(x.get("name", "")).lower() == name]
        if rest:
            res = [x for x in res if all(w in (str(x.get("admin1", "")) + " " + str(x.get("country", "")) + " " + str(x.get("country_code", ""))).lower() for w in rest)]
        if res:
            return res[0]
    return None


_PRECIP_RE = re.compile(r"\b(rain|raining|rainy|snow|snowing|storm|storms|stormy|thunderstorm|thunderstorms|hurricane|tornado|blizzard|sleet|showers|shower|precipitation|flood|flooding|hail)\b")


def _radar_emit(lat, lon, name):
    """Open the animated radar card (RainViewer frames, last ~100 minutes plus any forecast frames)."""
    j = _jget("https://api.rainviewer.com/public/weather-maps.json")
    rd = j.get("radar") or {}
    frames = [{"t": f["time"], "p": f["path"], "f": 0} for f in (rd.get("past") or [])[-10:]]
    frames += [{"t": f["time"], "p": f["path"], "f": 1} for f in (rd.get("nowcast") or [])[:3]]
    if not frames:
        raise ValueError("no radar frames")
    __import__("desk").ui("radar", title=str(name), lat=float(lat), lon=float(lon), host=j["host"], frames=frames, z=7, auto=60000)


def _home_latlon():
    for e in _states():
        if e.get("entity_id") == "zone.home":
            at = e.get("attributes", {})
            if at.get("latitude") is not None and at.get("longitude") is not None:
                return at["latitude"], at["longitude"]
    return None


def _home_radar(speak=True):
    ll = _home_latlon()
    if not ll:
        return "I don't know where home is, so I can't center the radar." if speak else None
    try:
        _radar_emit(ll[0], ll[1], "Home")
    except Exception as ex:
        print("[home] radar failed:", type(ex).__name__)
        return "I can't reach the radar service right now." if speak else None
    return "Here is the radar for home." if speak else None


def _remote_weather(place, t, want_radar=False, radar_only=False):
    try:
        g = _geocode(place)
        if not g:
            return "I couldn't find a place called %s." % place
        where = g.get("name", place) + (", " + g["admin1"] if g.get("admin1") else "")
        if radar_only:
            try:
                _radar_emit(g["latitude"], g["longitude"], where)
            except Exception as ex:
                print("[home] radar failed:", type(ex).__name__)
                return "I can't reach the radar service right now."
            return "Here is the radar for %s." % where
        f = _jget("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&daily=temperature_2m_max,temperature_2m_min,weather_code&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=auto&forecast_days=5" % (g["latitude"], g["longitude"]))
        cur, day = f["current"], f["daily"]
        cond = _WMO.get(int(cur.get("weather_code", -1)), "unsettled")
        line = "In %s it's %d degrees and %s. Humidity %d percent, wind %d miles an hour." % (where, round(cur["temperature_2m"]), cond, round(cur["relative_humidity_2m"]), round(cur["wind_speed_10m"]))
        i = 1 if "tomorrow" in t else 0
        hi, lo = day["temperature_2m_max"][i], day["temperature_2m_min"][i]
        dc = _WMO.get(int(day["weather_code"][i]), "unsettled")
        try:
            fc = [{"datetime": day["time"][k], "temperature": day["temperature_2m_max"][k], "templow": day["temperature_2m_min"][k], "condition": _WMO.get(int(day["weather_code"][k]), "unsettled")} for k in range(len(day["time"]))]
            _wx_card({"humidity": cur["relative_humidity_2m"], "wind_speed": cur["wind_speed_10m"]}, cond, cur["temperature_2m"], fc, title=where.upper())
        except Exception as ex:
            print("[home] remote weather card failed:", type(ex).__name__)
        if want_radar:
            try:
                _radar_emit(g["latitude"], g["longitude"], where)
            except Exception as ex:
                print("[home] radar failed:", type(ex).__name__)
        return ("Tomorrow in %s: %s, high %d, low %d." % (where, dc, round(hi), round(lo)) if i else line + " Today: high %d, low %d." % (round(hi), round(lo)))
    except Exception as ex:
        print("[home] remote weather failed:", type(ex).__name__)
        return "I can't reach the internet to check the weather in %s. I only have the weather at home." % place


def _weather_core(t):
    if not WEATHER_RE.search(t):
        return None
    ws = [e for e in _states() if _dom(e) == "weather"]
    if not ws:
        return "I don't have a weather source connected."
    e = ws[0]
    at = e.get("attributes", {})
    cond = COND.get(e["state"], e["state"].replace("-", " "))
    temp = at.get("temperature")
    line = "It's %d degrees and %s." % (round(temp), cond) if temp is not None else "It's %s." % cond
    extra = []
    if at.get("humidity") is not None:
        extra.append("humidity %d percent" % round(at["humidity"]))
    if at.get("wind_speed") is not None:
        extra.append("wind %d miles an hour" % round(at["wind_speed"]))
    ask_fc = re.search(r"\b(tomorrow|today|tonight|rain|snow|forecast|week)\b", t)
    fc = None
    if True:
        try:
            r = _call("POST", "/api/services/weather/get_forecasts?return_response", {"entity_id": e["entity_id"], "type": "daily"}, timeout=8)
            fc = (((r or {}).get("service_response") or {}).get(e["entity_id"]) or {}).get("forecast")
        except Exception as ex:
            print("[home] forecast failed:", type(ex).__name__)
    _wx_card(at, cond, temp, fc)
    if fc and ask_fc:
        want = datetime.date.today() + datetime.timedelta(days=1 if "tomorrow" in t else 0)
        day = next((d for d in fc if str(d.get("datetime", ""))[:10] == want.isoformat()), None)
        if day is None:
            day = fc[1] if "tomorrow" in t and len(fc) > 1 else fc[0]
        bits = []
        if day.get("temperature") is not None:
            bits.append("high %d" % round(day["temperature"]))
        if day.get("templow") is not None:
            bits.append("low %d" % round(day["templow"]))
        if day.get("condition"):
            bits.append(COND.get(day["condition"], day["condition"]))
        if day.get("precipitation_probability") is not None:
            bits.append("%d percent chance of rain" % round(day["precipitation_probability"]))
        if bits:
            return ("Tomorrow: " if "tomorrow" in t else "Today: ") + ", ".join(bits) + ". Right now " + line[5:]
    return line + (" " + ", ".join(extra).capitalize() + "." if extra else "")


def _weather(t):
    rad = bool(re.search(r"\bradar\b", t))
    wx = bool(WEATHER_RE.search(t))
    if not (wx or rad):
        return None
    want = rad or bool(_PRECIP_RE.search(t))
    pl = _place(t)
    if pl:
        return _remote_weather(pl, t, want_radar=want, radar_only=(rad and not wx))
    if rad and not wx:
        return _home_radar()
    r = _weather_core(t)
    if r and want:
        _home_radar(speak=False)
    return r


def handle(text):
    t = " ".join(re.sub(r"[^a-z0-9' ]", " ", (text or "").lower()).split())
    if not t or len(t.split()) > 16:
        return None
    try:
        for fn in (_appliance, _tv, _lights, _weather):
            r = fn(t)
            if r:
                return r
    except Exception as e:
        print("[home] error:", type(e).__name__)
        return "Home Assistant isn't answering right now."
    return None
