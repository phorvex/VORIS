import os, re, subprocess, time, urllib.request


def _sh(c):
    try:
        return subprocess.run(c, shell=True, capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""


def _up(url):
    try:
        urllib.request.urlopen(url, timeout=5)
        return True
    except Exception:
        return False


def problems():
    p = {}
    for ln in _sh("docker ps -a --format '{{.Names}}|{{.Status}}'").splitlines():
        n, _, s = ln.partition("|")
        if "unhealthy" in s or "Restarting" in s or re.search(r"Exited \((?!0\))", s):
            p["c:" + n] = "container %s %s" % (n, "stopped with an error" if "Exited" in s else "is " + s)
    for ln in _sh("df --output=target,pcent | tail -n +2").splitlines():
        t, _, u = ln.rpartition(" ")
        if u.endswith("%") and int(u[:-1]) >= 90 and not t.startswith(("/run", "/sys", "/dev")):
            p["d:" + t.strip()] = "disk %s is %s full" % (t.strip(), u)
    for ln in open("/etc/fstab"):
        f = ln.split()
        if len(f) > 3 and not ln.startswith("#") and f[1].startswith("/mnt") and "noauto" not in f[3] and not os.path.ismount(f[1]):
            p["m:" + f[1]] = "drive %s is not mounted" % f[1]
    if "Controller" not in _sh("bluetoothctl show"):
        p["bt"] = "the Bluetooth adapter is missing"
    t = _sh("nvidia-smi --query-gpu=temperature.gpu --format=csv,noheader").strip()
    if t.isdigit() and int(t) >= 85:
        p["gpu"] = "the GPU is at %s degrees" % t
    if not _up("http://localhost:8186/"):
        p["kiwix"] = "the offline library is not answering"
    try:
        ig = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'watch_ignore.txt')).read().split()
    except Exception:
        ig = []
    return {k: v for k, v in p.items() if k not in ig}


def say():
    p = problems()
    return "Everything looks fine." if not p else "I see %d problem%s. %s." % (len(p), "" if len(p) == 1 else "s", ". ".join(p.values()))


def loop(notify, every=300):
    seen = {}
    time.sleep(60)
    while True:
        try:
            now = problems()
            for k, v in now.items():
                if k not in seen:
                    notify("VORIS: " + v)
            for k, v in seen.items():
                if k not in now:
                    notify("VORIS: fixed, " + v)
            seen = now
        except Exception as e:
            print("[watch] error: %s" % e)
        time.sleep(every)
