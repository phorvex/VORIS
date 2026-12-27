import json, os, re, subprocess, time

B = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(B, "fixer.json")
SERIAL = os.getenv("VORIS_ADB_SERIAL", "YOUR_PHONE_SERIAL")
BT_MAC = os.getenv("VORIS_BT_MAC", "00:00:00:00:00:00")


def _sh(cmd, t=20):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t).stdout
    except Exception:
        return ""


def _load():
    try:
        return json.load(open(DB))
    except Exception:
        return {"stats": {}, "log": []}


def _save(s):
    s["log"] = s["log"][-200:]
    json.dump(s, open(DB, "w"), indent=1)


def adb_ok():
    return re.search(re.escape(SERIAL) + r"\s+device\b", _sh(["adb", "devices"], 10)) is not None


def bt_ok():
    return "Connected: yes" in _sh(["bluetoothctl", "info", BT_MAC], 10)


def _adb_restart():
    _sh(["adb", "kill-server"])
    _sh(["adb", "start-server"], 15)


def _usb_reset():
    _sh(["sudo", "-n", "/usr/local/sbin/voris-usb-reset"], 30)


def _bt_connect():
    _sh(["bluetoothctl", "connect", BT_MAC], 40)


def _bt_phone():
    _sh(["adb", "-s", SERIAL, "shell", "svc", "bluetooth", "disable"], 15)
    time.sleep(3)
    _sh(["adb", "-s", SERIAL, "shell", "svc", "bluetooth", "enable"], 15)
    time.sleep(5)
    _bt_connect()


def _bt_adapter():
    _sh(["rfkill", "unblock", "bluetooth"])
    _sh(["bluetoothctl", "power", "off"])
    time.sleep(2)
    _sh(["bluetoothctl", "power", "on"])
    time.sleep(2)
    _bt_connect()


def _bt_audio():
    _sh(["systemctl", "--user", "restart", "wireplumber"], 30)
    time.sleep(4)
    _bt_connect()


ADB_STEPS = [("restart adb", _adb_restart), ("reset usb port", _usb_reset)]
BT_STEPS = [("phone bluetooth toggle", _bt_phone), ("adapter power cycle", _bt_adapter), ("restart audio session", _bt_audio)]


def attempt(s, kind, steps, check):
    st = s["stats"].setdefault(kind, {})
    for name, fn in sorted(steps, key=lambda x: -(st.get(x[0], [0, 0])[0] + 1) / (st.get(x[0], [0, 0])[1] + 2)):
        fn()
        time.sleep(6)
        ok = check()
        r = st.setdefault(name, [0, 0])
        r[1] += 1
        if ok:
            r[0] += 1
            return name
    return None


def _camera_mic():
    try:
        if time.time() - __import__("os").path.getmtime("/tmp/voris_cam_mic_ok") < 120:
            return
    except OSError:
        pass
    if re.search(r"camera", _sh(["pactl", "list", "short", "sources"]), re.I):
        for l in _sh(["pactl", "list", "short", "cards"]).splitlines():
            p = l.split()
            if len(p) > 1 and re.search(r"camera", p[1], re.I):
                _sh(["pactl", "set-card-profile", p[1], "off"])
                print("[fix] switched off camera microphone %s" % p[1])


def _track(down, s, kind, ok, steps, check, notify, label, wait):
    now = time.time()
    if ok:
        d = down.pop(kind, None)
        if d and now - d["t"] > 60:
            s["log"].append({"t": int(now), "kind": kind, "secs": int(now - d["t"]), "fixed_by": d["how"]})
            _save(s)
            notify("VORIS: %s was down for %d min. %s" % (label, max(1, int((now - d["t"]) // 60)), ("Fixed by: %s." % d["how"]) if d["how"] else "It came back on its own."))
        return
    d = down.setdefault(kind, {"t": now, "last": 0, "how": None, "n": 0})
    d["n"] += 1
    if d["n"] >= wait and now - d["last"] > 300:
        d["last"] = now
        print("[fix] %s down, trying repairs" % label)
        how = attempt(s, kind, steps, check)
        d["how"] = how or d["how"]
        print("[fix] %s: %s" % (kind, how or "no repair worked"))
        _save(s)


def loop(notify, every=30):
    down = {}
    while True:
        try:
            s = _load()
            _camera_mic()
            a = adb_ok()
            _track(down, s, "adb", a, ADB_STEPS, adb_ok, notify, "the phone link", 1)
            if a:
                _track(down, s, "bt", bt_ok(), BT_STEPS, bt_ok, notify, "phone bluetooth", 4)
        except Exception as e:
            print("[fix] error: %s" % e)
        time.sleep(every)
