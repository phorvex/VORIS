"""house.py - what VORIS knows about her home (goyim, habibi and everything running there), read from the goyim server manual.
Read only. It answers from the manual; the local model is never asked to make anything up. Repair rules live in POLICY."""
import glob
import json
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
KB = os.path.join(HERE, "knowledge", "house.json")
PDF_GLOBS = ["/mnt/network-share/*manual*.pdf", os.path.join(HERE, "knowledge", "*.pdf"), os.path.expanduser("~/*manual*.pdf")]
# Part K of the manual: what she may do. Level 1 look, 2 restart one program when a playbook matches, 3 ask first, 4 never.
POLICY = {
    "never_touch": {"voris", "voris-cam", "phone-cam-recorder", "habibi-player", "code-server"},
    "restart_alone": True,
    "gluetun_first": ["gluetun", "qbittorrent", "flaresolverr"],
    "ask_first": ["reboot", "rebuild", "edit config", "apt upgrade", "mount", "format", "delete", "router", "tailscale change"],
    "never": ["cut power with the smart plug unless Phillippi asks", "print a password, key or token", "run the SMS script as a test", "edit her own files from the manual"],
}
ALIASES = {"torrent": "qbittorrent", "torrents": "qbittorrent", "downloader": "qbittorrent", "vpn": "gluetun", "photos": "immich-server",
           "immich": "immich-server", "radio": "sdr-listen", "sdr": "sdr-listen", "wikipedia": "kiwix-wiki", "wiki": "kiwix-wiki",
           "minecraft": "crafty-container", "crafty": "crafty-container", "homebridge": "big-bear-homebridge", "apple home": "big-bear-homebridge",
           "home assistant": "homeassistant", "pihole": "pihole", "pi-hole": "pihole", "gotify": "big-bear-gotify-app-1", "alerts": "big-bear-gotify-app-1",
           "netalertx": "big-bear-netalertx-v26", "netpulse": "big-bear-netpulse", "dockge": "big-bear-dockge", "glances": "big-bear-glances",
           "it tools": "big-bear-it-tools", "convertx": "big-bear-convertx", "gitea": "big-bear-gitea", "playit": "big-bear-playit-docker-web",
           "nginx proxy manager": "npm", "request page": "big-bear-seerr", "seerr": "big-bear-seerr", "ripper": "arm-rippers", "disc ripper": "arm-rippers",
           "texts": "sms-gateway", "sms": "sms-gateway", "cable site": "cable-web", "cable": "cable-web", "channels": "ersatztv", "tv channels": "ersatztv",
           "maps": "maps", "podcasts": "podfetch", "music": "lidarr"}
HOUSE_WORDS = ("server", "goyim", "habibi", "docker", "container", "drive", "backup", "tunnel", "cloudflare", "tailscale", "my home", "the house",
               "everything running", "what do you run", "what's running", "whats running", "port ")
FIXWORDS = ("fix", "down", "broken", "not working", "isn't working", "isnt working", "won't", "wont", "stuck", "restart", "crashed", "fail", "problem",
            "wrong", "no signal", "stalled", "frozen", "freezing", "not loading", "wont load")


def _pdf():
    for g in PDF_GLOBS:
        f = sorted(glob.glob(g))
        if f:
            return f[-1]
    return None


def _text(pdf):
    out = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True, timeout=120).stdout
    if not out.strip():
        raise RuntimeError("pdftotext gave nothing; install poppler-utils")
    return out


def build(pdf=None):
    pdf = pdf or _pdf()
    if not pdf:
        raise RuntimeError("manual PDF not found")
    pages = _text(pdf).split("\f")
    progs, part, cur, order = {}, "", None, []
    for pg, page in enumerate(pages, 1):
        L = [l.rstrip() for l in page.splitlines()]
        L = [l for l in L if not l.startswith("PHORVEX goyim server manual") and not re.match(r"^Page \d+$", l.strip())]
        for i, l in enumerate(L):
            m = re.match(r"^Part ([A-M]): (.+)$", l.strip())
            if m and ". . ." not in l:
                part = "%s: %s" % (m.group(1), m.group(2))
                cur = None
            nxt = next((x.strip() for x in L[i + 1:i + 4] if x.strip()), "")
            if l.strip() and nxt.startswith("What it is.") and len(l.strip()) < 70 and not l.strip().startswith("Part "):
                title = l.strip()
                name = title.split(" (")[0].split(" and ")[0].strip().lower()
                name = {"seerr": "big-bear-seerr"}.get(name, name)
                cur = {"title": title, "name": name, "part": part, "page": pg, "lines": []}
                progs[name] = cur
                order.append(name)
                continue
            if cur is not None and not re.match(r"^(Part [A-M]:|Every port in one table|Other doors|Drives and folders|Problem guide)", l.strip()):
                cur["lines"].append(l)
            elif cur is not None:
                cur = None
    for p in progs.values():
        txt = "\n".join(p.pop("lines"))
        def field(label):
            m = re.search(r"%s\.? (.*?)(?=\n(?:What it is\.|Open it\.|How it works\.|Looks normal when\.|Important|If something is wrong)|\Z)" % re.escape(label), txt, re.S)
            return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        p["what"], p["open"], p["how"], p["normal"] = field("What it is"), field("Open it"), field("How it works"), field("Looks normal when")
        m = re.search(r"If something is wrong\n(.*)", txt, re.S)
        steps = []
        for s in re.split(r"\n(?=\d+\. )", m.group(1)) if m else []:
            s = s.strip()
            if re.match(r"\d+\. ", s):
                lines = [x.strip() for x in s.splitlines() if x.strip()]
                isc = lambda x: bool(re.match(r"^(docker|sudo|systemctl|df|du|ls|nvidia-smi|curl|ping|timeout|ss|adb|journalctl|bash|openssl|python3)\b", x))
                words = [re.sub(r"^\d+\. ", "", lines[0])] + [x for x in lines[1:] if not isc(x)]
                steps.append({"say": re.sub(r"\s+", " ", " ".join(words)).strip(), "cmds": [x for x in lines[1:] if isc(x)]})
        p["fix"] = steps
    os.makedirs(os.path.dirname(KB), exist_ok=True)
    json.dump({"pages": [re.sub(r"[ \t]+", " ", x) for x in pages], "programs": progs, "order": order, "source": os.path.basename(pdf)}, open(KB, "w"))
    os.chmod(KB, 0o600)
    return len(pages), len(progs)


_C = {}


def _kb():
    if "d" not in _C:
        try:
            _C["d"] = json.load(open(KB))
        except Exception:
            _C["d"] = None
    return _C["d"]


def _find(q):
    d = _kb()
    if not d:
        return None
    q = " " + re.sub(r"[^a-z0-9\- ]", " ", q.lower()) + " "
    best, blen = None, 0
    cands = {}
    for k, p in d["programs"].items():
        cands[k.lower()] = k
        cands[re.sub(r"^big-bear-", "", k.lower())] = k
        m = re.search(r"\((.+)\)", p["title"])
        if m and not m.group(1).lower().startswith("the "):
            cands[m.group(1).lower()] = k
    for a, k in ALIASES.items():
        if k in d["programs"]:
            cands[a] = k
    for a, k in cands.items():
        if " %s " % a in q and len(a) > blen:
            best, blen = k, len(a)
    return d["programs"].get(best) if best else None


def _speak(s):
    s = re.sub(r"^In a browser go to ", "", s)
    s = re.sub(r"https?://([\d.]+):(\d+)\S*", r"\1 port \2", s)
    s = re.sub(r"https?://", "", s)
    return re.sub(r"\s+", " ", s).strip()

STATUS_Q = re.compile(r"(how('s| is| are) (the |my )?(house|home|server|containers|programs)|house status|home status|check the (house|server|home)|any problems|anything wrong (with|at|in) (the |my )?(house|home|server)|is everything (ok|okay|fine|running|up|working))", re.I)
NOTES_Q = re.compile(r"(did you fix anything|what did you fix|what (happened|did you do) while i was (away|gone|out))", re.I)


def is_house(text):
    t = (text or "").lower()
    return bool(_find(t) or "goyim" in t or "habibi" in t or STATUS_Q.search(t) or NOTES_Q.search(t))


def overview():
    d = _kb()
    parts = {}
    for n in d["order"]:
        p = d["programs"][n]
        if p["part"][:1] in "ABCDEFGHIJ":
            parts.setdefault(p["part"].split(": ", 1)[1], []).append(p["name"])
    return "I run %d programs on goyim: " % sum(len(v) for v in parts.values()) + "; ".join("%s, %d" % (k.lower(), len(v)) for k, v in parts.items()) + ". Ask me about any of them, or a whole group."


def handle(text):
    try:
        return _handle(text)
    except Exception:
        return None


def _handle(text):
    """Return a spoken answer from the manual, or None when this is not about her home."""
    d = _kb()
    if not d or not text:
        return None
    t = text.lower()
    if STATUS_Q.search(t):
        return status_text()
    if NOTES_Q.search(t):
        return notes_text()
    p = _find(t)
    if not p and not any(w in t for w in HOUSE_WORDS):
        return None
    if not p:
        if re.search(r"(what|everything).*(run|running|in (my|the) (home|house))|what do you (run|know about)|what.s in (my|the) (home|house)", t):
            return overview()
        m = re.search(r"port (\d{2,5})", t)
        if m:
            for q in d["programs"].values():
                if (":" + m.group(1)) in q["open"] or ("port " + m.group(1)) in q["how"]:
                    return "Port %s is %s. %s" % (m.group(1), q["name"], _speak(q["what"]))
        if "habibi" in t:
            return "habibi is the second computer next to goyim. It holds the radio dongle, the watcher that restarts goyim if it dies, the speakers and the phone camera recorder. Its house address is 192.168.0.x and the cable to goyim is 10.0.0.x."
        return None
    nice = p["title"].split(" (")[0]
    if any(w in t for w in FIXWORDS):
        if p["name"] in POLICY["never_touch"]:
            return "%s is one of mine. I will not change it from the manual. Tell me what you see and I'll look." % nice
        steps = p["fix"]
        if not steps:
            return "The manual has no fix steps for %s. It says: %s" % (nice, _speak(p["what"]))
        down = any(w in t for w in ("down", "not loading", "wont load", "won't load", "not working", "isn't working", "isnt working", "crashed", "stopped"))
        def score(st):
            x = st["say"].lower()
            return (2 if down and re.search(r"will not load|not running|stopped|unhealthy|restart", x) else 0) + sum(1 for w in re.findall(r"[a-z]{4,}", t) if w in x)
        pick = sorted(sorted(range(len(steps)), key=lambda i: -score(steps[i]))[:3])
        return "For %s: " % nice + " ".join("%d, %s." % (n + 1, _speak(steps[i]["say"]).rstrip(":.")) for n, i in enumerate(pick))
    if re.search(r"\bport\b|\baddress\b|where is|how do i (open|get to)", t) and p["open"]:
        return "%s: %s" % (nice, _speak(p["open"]))
    w = _speak(p["what"])
    out = ""
    for sent in re.split(r"(?<=[.!?]) ", w):
        if out and len(out) + len(sent) > 260:
            break
        out += sent + " "
    return "%s. %s%s" % (nice, out, ("It is at " + _speak(p["open"])) if p["open"] else "")


# ---------------------------------------------------------------- watching and repairing the house (Part K of the manual)
import shutil
import threading
import time

STATE = "/tmp/voris_house_state.json"
LOG = "/tmp/voris_house.log"
SWEEP_EVERY = 120
COOLDOWN = 1800
DAILY_MAX = 3
ORDER = ["gluetun", "qbittorrent", "flaresolverr", "immich-postgres", "immich-redis", "immich-machine-learning", "immich-server",
         "sms-gateway-db", "sms-gateway", "ersatztv", "iptv-proxy", "cable-auth", "cable-web"]
EXTRA = ["sms-gateway-db"]
NO_AUTO = {"sdr-listen"}
WATCH_SERVICES = ["cloudflared", "tailscaled", "docker", "gotify-sms-relay"]
TEXT_SERVICES = {"cloudflared", "tailscaled", "docker", "gotify-sms-relay"}
MOUNTS_TEXT = ["/mnt/media", "/mnt/media2", "/mnt/photos", "/mnt/backups"]
MOUNTS_LOG = ["/mnt/arm-raw", "/mnt/maps", "/mnt/network-share"]
_S = {"seen": {}, "last": {}, "daily": {}, "escalated": {}, "notes": [], "texts": []}
_sweep_lock = threading.Lock()


def _say_log(m):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), m)
    print("[house] " + m, flush=True)
    try:
        open(LOG, "a").write(line + "\n")
    except OSError:
        pass


def _sh(cmd, t=25):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t)
    except Exception as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def _uptime():
    try:
        return float(open("/proc/uptime").read().split()[0])
    except Exception:
        return 9999.0


def _expected():
    d = _kb()
    names = [n for n in (d["programs"] if d else {}) if n not in NO_AUTO] + EXTRA
    return sorted(set(names))


def _containers():
    r = _sh(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"])
    if r.returncode != 0:
        return None
    return dict(l.partition("|")[::2] for l in r.stdout.splitlines() if "|" in l)


def _problem(st):
    if st is None:
        return "missing"
    if st.startswith("Up"):
        return "unhealthy" if "(unhealthy)" in st else None
    return "stopped"


def sweep(repair=False, notify=None):
    """Level 1: look. Level 2 (only when repair=True): restart a program that has been down for two sweeps."""
    with _sweep_lock:
        return _sweep(repair, notify)


def _sweep(repair, notify):
    now = time.time()
    cs = _containers()
    out = {"containers": None, "bad": {}, "services": [], "mounts": [], "disks": [], "fixed": [], "escalated": []}
    if cs is None:
        out["docker"] = "cannot read docker"
        return out
    exp = _expected()
    out["containers"] = (len(exp), len(exp))
    bad = {n: _problem(cs.get(n)) for n in exp if _problem(cs.get(n))}
    out["bad"] = bad
    out["containers"] = (len(exp) - len(bad), len(exp))
    seen = {n: _S["seen"].get(n, 0) + 1 for n in bad}
    _S["seen"] = seen
    for sv in WATCH_SERVICES:
        if _sh(["systemctl", "is-active", sv]).stdout.strip() != "active":
            out["services"].append(sv)
    for m in MOUNTS_TEXT + MOUNTS_LOG:
        if not os.path.ismount(m):
            out["mounts"].append(m)
    for m in ["/"] + MOUNTS_TEXT:
        try:
            u = shutil.disk_usage(m)
            if u.used / u.total > 0.9:
                out["disks"].append("%s %d%%" % (m, 100 * u.used / u.total))
        except OSError:
            pass
    if not repair:
        return out
    if _uptime() < 300:
        _say_log("server just started, waiting before any repair")
        return out
    ready = [n for n in bad if seen.get(n, 0) >= 2 and n not in POLICY["never_touch"]]
    # restart order: the first problem in ORDER decides the group
    ready.sort(key=lambda n: ORDER.index(n) if n in ORDER else 99)
    done = set()
    for n in ready:
        if n in done:
            continue
        if now - _S["last"].get(n, 0) < COOLDOWN:
            continue
        day = time.strftime("%Y-%m-%d")
        cnt = _S["daily"].get("%s|%s" % (day, n), 0)
        if cnt >= DAILY_MAX:
            _escalate(n, "keeps going down (restarted %d times today)" % cnt, notify, out)
            continue
        group = [n]
        if n == "gluetun":
            group += ["qbittorrent", "flaresolverr"]
        elif n in ("immich-postgres", "immich-redis"):
            group += ["immich-machine-learning", "immich-server"]
        elif n == "sms-gateway-db":
            group += ["sms-gateway"]
        elif n == "cable-auth":
            group += ["cable-web"]
        _say_log("%s is %s, restarting %s" % (n, bad[n], " then ".join(group)))
        for g in group:
            r = _sh(["docker", "restart", g], 120)
            _S["last"][g] = now
            _S["daily"]["%s|%s" % (day, g)] = _S["daily"].get("%s|%s" % (day, g), 0) + 1
            done.add(g)
            if g == "gluetun":
                for _ in range(18):
                    time.sleep(5)
                    st = (_containers() or {}).get("gluetun", "")
                    if st.startswith("Up") and "(unhealthy)" not in st and "starting" not in st:
                        break
            else:
                time.sleep(4)
        time.sleep(20)
        cs2 = _containers() or {}
        still = [g for g in group if _problem(cs2.get(g))]
        if still:
            _escalate(n, "is still %s after one restart" % _problem(cs2.get(n)), notify, out)
        else:
            msg = "%s was %s, I restarted it and it is back" % (n, bad[n])
            out["fixed"].append(msg)
            _note(msg)
            _say_log(msg)
    # things only a person should decide (Level 3): texted once per incident, never repeated
    for sv in out["services"]:
        if sv in TEXT_SERVICES:
            _escalate("service " + sv, "is not running", notify, out)
    for m in out["mounts"]:
        if m in MOUNTS_TEXT:
            _escalate("drive " + m, "is not mounted. I will not touch drives", notify, out)
    _save()
    return out


def _note(msg):
    _S["notes"] = (_S["notes"] + [(time.strftime("%b %d %I:%M %p"), msg)])[-20:]
    _save()


def _escalate(what, why, notify, out):
    now = time.time()
    if now - _S["escalated"].get(what, 0) < 6 * 3600:
        return
    _S["escalated"][what] = now
    msg = "%s %s. I need your call." % (what, why)
    out["escalated"].append(msg)
    _note("Asked you about: " + msg)
    _say_log("level 3: " + msg)
    _S["texts"] = [t for t in _S["texts"] if now - t < 3600]
    if notify and len(_S["texts"]) < 3:
        _S["texts"].append(now)
        try:
            notify(msg)
        except Exception as e:
            _say_log("could not text: %s" % e)


def _save():
    try:
        json.dump({k: _S[k] for k in ("last", "daily", "escalated", "notes")}, open(STATE, "w"))
        os.chmod(STATE, 0o600)
    except OSError:
        pass


def _load():
    try:
        d = json.load(open(STATE))
        for k in d:
            _S[k] = d[k]
    except Exception:
        pass


def status_text():
    o = sweep(repair=False)
    if o["containers"] is None:
        return "I could not read Docker just now."
    up, total = o["containers"]
    bits = ["%d of %d programs are running." % (up, total)]
    if o["bad"]:
        bits.append("Not right: " + ", ".join("%s is %s" % (n, p) for n, p in sorted(o["bad"].items())[:6]) + ".")
    if o["services"]:
        bits.append("Services down: " + ", ".join(o["services"]) + ".")
    if o["mounts"]:
        bits.append("Not mounted: " + ", ".join(o["mounts"]) + ".")
    if o["disks"]:
        bits.append("Getting full: " + ", ".join(o["disks"]) + ".")
    if not (o["bad"] or o["services"] or o["mounts"] or o["disks"]):
        bits.append("Services, drives and space look fine.")
    return " ".join(bits)


def notes_text():
    n = _S["notes"][-5:]
    if not n:
        return "I have not had to fix or ask you about anything since I last started."
    return "Lately: " + " ".join("%s, %s." % (t, m.rstrip(".")) for t, m in n)


def _loop(notify):
    _load()
    time.sleep(150)
    _say_log("watching the house every %d seconds" % SWEEP_EVERY)
    while True:
        try:
            sweep(repair=True, notify=notify)
        except Exception as e:
            _say_log("sweep error: %s" % e)
        time.sleep(SWEEP_EVERY)


def start(notify=None):
    threading.Thread(target=_loop, args=(notify,), daemon=True).start()


if __name__ == "__main__":
    print(build())
