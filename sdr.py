import asyncio, concurrent.futures, json, re
import aiohttp

URL = "http://100.x.y.z:8073/ws/"
ALIAS = {"weather": "noaa weather", "planes": "adsb", "aircraft": "adsb", "airplanes": "adsb", "airband": "airband tower",
         "tower": "airband tower", "gmrs": "gmrs 462", "family radio": "gmrs 462", "frs": "frs 467", "trains": "railroad",
         "cb": "cb 27", "aprs": "aprs 144", "ham": "2m", "two meter": "2m"}
TUNE = re.compile(r"^\W*(?:tune(?: the (?:radio|sdr|scanner|receiver))?(?: in)?(?: to)?|(?:switch|change|set) the (?:radio|sdr|scanner|receiver)(?: over)?(?: to| on)) +(.+?)\W*$", re.I)
STAT = re.compile(r"what(?:'s| is)(?: the)? (?:radio|sdr|scanner|receiver)(?: set)? (?:on|tuned to)|what are you (?:listening|tuned) to|who(?: is|'s) on the (?:radio|sdr)|is anyone (?:on|using|listening)", re.I)


async def _go(pick=None):
    o = {"n": 0, "pf": [], "cur": None, "new": None}
    async with aiohttp.ClientSession() as s, s.ws_connect(URL) as w:
        await w.send_str("SERVER DE CLIENT client=voris.py type=receiver")
        await w.send_str(json.dumps({"type": "connectionproperties", "params": {"output_rate": 12000, "hd_output_rate": 44100}}))
        loop = asyncio.get_event_loop()
        end = loop.time() + 6
        sent = False
        while loop.time() < end:
            try:
                x = await w.receive(timeout=1)
            except asyncio.TimeoutError:
                x = None
            if x is not None and x.type == aiohttp.WSMsgType.TEXT and x.data.startswith("{"):
                j = json.loads(x.data)
                t, v = j.get("type"), j.get("value")
                if t == "clients":
                    o["n"] = v
                elif t == "profiles":
                    o["pf"] = v
                elif t == "config" and isinstance(v, dict) and "profile_id" in v:
                    if sent and v["profile_id"] != o["cur"]:
                        o["new"] = v["profile_id"]
                        break
                    o["cur"] = v["profile_id"]
            if not sent and o["pf"] and o["cur"] and o["n"]:
                pid = pick(o["pf"]) if (pick and o["n"] <= 1) else None
                if not pid:
                    break
                if pid.endswith("|" + o["cur"]):
                    o["new"] = o["cur"]
                    break
                await w.send_str(json.dumps({"type": "selectprofile", "params": {"profile": pid}}))
                sent = True
                end = loop.time() + 6
    return o


def _run(pick=None):
    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        return ex.submit(asyncio.run, _go(pick)).result(timeout=30)


def _nm(o, u):
    for p in o["pf"]:
        if p["id"].endswith("|" + str(u)):
            return re.sub(r"^RTL-SDR ", "", p["name"])
    return "an unknown profile"


def _find(q, pf):
    for k, v in ALIAS.items():
        if k in q:
            q = v
            break
    ws = set(re.findall(r"[a-z0-9]+", q))
    best, bs = None, 0
    for p in pf:
        n = re.sub(r"^rtl-sdr ", "", p["name"].lower())
        sc = (10 if q in n else 0) + len(ws & set(re.findall(r"[a-z0-9]+", n)))
        if sc > bs:
            best, bs = p["id"], sc
    return best


def handle(text):
    t = text.strip()
    m = TUNE.match(t)
    if m:
        q, h = m.group(1).lower(), {}
        o = _run(lambda pf: h.setdefault("id", _find(q, pf)))
        if o["n"] > 1:
            return "Someone else is on the radio right now, so I will leave it alone."
        if not h.get("id"):
            return "I do not have a radio profile called %s." % q
        return "Tuned to %s." % _nm(o, o["new"]) if o["new"] else "I could not confirm the change."
    if STAT.search(t):
        o = _run()
        k = max(o["n"] - 1, 0)
        return "The radio is on %s. %s." % (_nm(o, o["cur"]), "Nobody else is listening" if not k else "%d other %s listening" % (k, "person is" if k == 1 else "people are"))
    return None
