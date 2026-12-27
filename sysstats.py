"""sysstats.py: read-only system check for VORIS. It looks, says and shows. It changes nothing on the machine."""
import json
import os
import re
import socket
import subprocess
import time
import urllib.request

CASAOS = os.environ.get("VORIS_CASAOS", "http://127.0.0.1/v1/sys/utilization")
ASK = re.compile(r"\b(system|server|computer)\s+(check|status|health|diagnostics?)\b|\b(run|do|give me)\s+(a\s+|the\s+)?(system\s+|server\s+)?(check|diagnostics?)\b|\bcheck\s+(the\s+|my\s+)?(system|server)\b|\bhow(?:'s| is)\s+(the\s+)?(server|system)\b")


def _run(cmd, t=6):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t).stdout
    except Exception:
        return ""


def _tcp(host, port, t=1.0):
    try:
        with socket.create_connection((host, port), timeout=t):
            return True
    except Exception:
        return False


def _gib(n):
    return "%d GB" % round(n / 1024 ** 3)


def _lvl(v, warn, bad):
    return "bad" if v >= bad else "warn" if v >= warn else "ok"


def collect():
    checks, gauges = [], []

    def add(st, name, detail, say=None):
        checks.append({"s": st, "n": name, "d": detail, "say": say or ("%s, %s" % (name, detail))})

    cas = {}
    try:
        cas = (json.load(urllib.request.urlopen(CASAOS, timeout=3)) or {}).get("data") or {}
    except Exception:
        pass
    try:
        import psutil
    except Exception:
        psutil = None

    cpu = cas.get("cpu") or {}
    pct = cpu.get("percent")
    if pct is None and psutil:
        pct = psutil.cpu_percent(0.3)
    if pct is not None:
        add(_lvl(pct, 85, 95), "CPU load", "%d%% of %s cores" % (round(pct), cpu.get("num") or (psutil.cpu_count() if psutil else "?")), "The processor is at %d percent" % round(pct))
        gauges.append({"n": "CPU", "v": round(pct), "t": "%d%%" % round(pct)})
    else:
        add("warn", "CPU load", "could not read it")
    tmp = cpu.get("temperature")
    if tmp is not None:
        add(_lvl(tmp, 75, 85), "CPU temperature", "%d\u00b0C" % round(tmp), "The processor is at %d degrees" % round(tmp))
    else:
        add("warn", "CPU temperature", "no reading available")

    mem = cas.get("mem") or {}
    mp = mem.get("usedPercent")
    mtot, mused = mem.get("total"), mem.get("used")
    if mp is None and psutil:
        vm = psutil.virtual_memory()
        mp, mtot, mused = vm.percent, vm.total, vm.total - vm.available
    if mp is not None:
        add(_lvl(mp, 85, 92), "Memory", "%d%% of %s" % (round(mp), _gib(mtot) if mtot else "?"), "Memory is %d percent used" % round(mp))
        gauges.append({"n": "RAM", "v": round(mp), "t": "%d%%" % round(mp)})
    else:
        add("warn", "Memory", "could not read it")

    gpu = _run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,fan.speed", "--format=csv,noheader,nounits"]).strip().splitlines()
    try:
        gu, gmu, gmt, gt, gf = [float(x) for x in gpu[0].split(",")]
        gauges.append({"n": "GPU", "v": round(gu), "t": "%d%%" % round(gu)})
        vp = gmu / gmt * 100
        gauges.append({"n": "VRAM", "v": round(vp), "t": "%d%%" % round(vp)})
        add(_lvl(vp, 92, 98), "GPU memory", "%d of %d MB" % (gmu, gmt), "Graphics memory is %d percent full" % round(vp))
        add(_lvl(gt, 78, 88), "GPU temperature", "%d\u00b0C, fan %d%%" % (round(gt), round(gf)), "The graphics card is at %d degrees" % round(gt))
    except Exception:
        add("warn", "GPU", "could not read the graphics card")

    seen = set()
    for mnt, label in (("/", "Main disk"), ("/DATA", "Data disk"), ("/mnt/media2", "Media disk")):
        try:
            if not os.path.exists(mnt) or (mnt != "/" and not os.path.ismount(mnt)):
                continue
            st = os.statvfs(mnt)
            key = (st.f_blocks, st.f_bfree)
            if key in seen:
                continue
            seen.add(key)
            tot, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
            used = 100.0 * (1 - free / tot) if tot else 0
            add(_lvl(used, 90, 97), label, "%d%% full, %s free" % (round(used), _gib(free)), "The %s is %d percent full with %s free" % (label.lower(), round(used), _gib(free)))
            if mnt == "/":
                gauges.append({"n": "DISK", "v": round(used), "t": "%d%%" % round(used)})
        except Exception:
            pass

    st = _run(["docker", "ps", "-a", "--format", "{{.Status}}"]).split("\n")
    st = [s for s in st if s.strip()]
    if st:
        up = sum(1 for s in st if s.startswith("Up"))
        stopped = len(st) - up
        bad = [n for n in _run(["docker", "ps", "--filter", "health=unhealthy", "--format", "{{.Names}}"]).split() if n]
        if bad:
            add("bad", "Containers", "unhealthy: " + ", ".join(bad[:3]), "Container %s is unhealthy" % bad[0])
        else:
            add("ok", "Containers", "%d up, %d stopped" % (up, stopped))
    else:
        add("warn", "Containers", "could not read docker")

    for unit, label in (("voris", "VORIS service"), ("voris-cam", "Camera service")):
        ok = _run(["systemctl", "is-active", unit]).strip() == "active"
        add("ok" if ok else "bad", label, "running" if ok else "not running", "%s is not running" % label)

    try:
        import home
        home._call("GET", "/api/", None, 3)
        add("ok", "Home Assistant", "answering")
    except Exception:
        add("bad", "Home Assistant", "not answering", "Home Assistant is not answering")

    try:
        import voice
        from urllib.parse import urlparse
        u = urlparse(voice.HABIBI_URL)
        host, port = u.hostname, u.port or 5055
    except Exception:
        host, port = "10.0.0.x", 5055
    for h, p, label in ((host, port, "Speaker player"), ("127.0.0.1", 11434, "Language model"), ("127.0.0.1", 8186, "Offline library")):
        ok = _tcp(h, p)
        add("ok" if ok else "bad", label, "answering" if ok else "not answering", "%s is not answering" % label)

    try:
        age = time.time() - json.load(open("/tmp/cam_presence.json"))["t"]
        add("ok" if age < 10 else "bad", "Camera feed", "live" if age < 10 else "stale for %d seconds" % age, "The camera feed has stopped")
    except Exception:
        add("bad", "Camera feed", "no data", "The camera feed has no data")

    ok_n = sum(1 for c in checks if c["s"] == "ok")
    return {"checks": checks, "gauges": gauges, "ok": ok_n, "total": len(checks)}


def speech(d):
    bad = [c for c in d["checks"] if c["s"] != "ok"]
    if not bad:
        return "All %d checks passed. Everything looks healthy." % d["total"]
    s = "%d of %d checks passed. " % (d["ok"], d["total"])
    s += " ".join(c["say"] + "." for c in bad[:3])
    if len(bad) > 3:
        s += " And %d more on the card." % (len(bad) - 3)
    return s


def handle(text):
    t = " ".join(re.sub(r"[^a-z0-9' ]", " ", (text or "").lower()).split())
    if not t or len(t.split()) > 12 or not ASK.search(t):
        return None
    try:
        d = collect()
        try:
            __import__("desk").ui("sys", title="SYSTEM CHECK", ok=d["ok"], total=d["total"], gauges=d["gauges"],
                                  alerts=[{"s": c["s"], "n": c["n"], "d": c["d"]} for c in d["checks"] if c["s"] != "ok"], auto=32000)
        except Exception as ex:
            print("[sysstats] card failed:", type(ex).__name__)
        return speech(d)
    except Exception as ex:
        print("[sysstats] failed:", type(ex).__name__, str(ex)[:80])
        return "I could not run the system check just now."
