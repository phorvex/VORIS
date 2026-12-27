# phone_comm.py
# SMS and calls through the LG V35 on goyim over adb (same method and lock as host-notify-sms.sh).
import fcntl
import os
import subprocess
import threading
import time

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

SERIAL = os.getenv("VORIS_ADB_SERIAL", "YOUR_PHONE_SERIAL")
ADMIN_NUMBER = os.getenv("ADMIN_PHONE_NUMBER")
LOCKFILE = "/tmp/sms-send.lock"
SEND_TAP = ("1314", "2586")
RING_SECONDS = 30
Q = chr(39)


def _adb(*args):
    cmd = ["adb", "-s", SERIAL] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)


def _wake():
    out = _adb("shell", "dumpsys", "power").stdout
    if "mWakefulness=Awake" not in out:
        _adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        time.sleep(1)


def _with_lock(work):
    fd = os.open(LOCKFILE, os.O_RDONLY | os.O_CREAT, 0o666)
    try:
        deadline = time.time() + 60
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > deadline:
                    return False
                time.sleep(0.5)
        return work()
    finally:
        os.close(fd)


def send_sms(message, to=None):
    number = to or ADMIN_NUMBER
    if not number:
        return False
    body = Q + str(message).replace(Q, "") + Q

    def work():
        _wake()
        r = _adb("shell", "am", "start", "-a", "android.intent.action.SENDTO", "-d", "sms:" + number, "--es", "sms_body", body, "--ez", "exit_on_sent", "true")
        if r.returncode != 0 or "Error" in r.stdout:
            return False
        time.sleep(2)
        _adb("shell", "input", "tap", SEND_TAP[0], SEND_TAP[1])
        time.sleep(3)
        _adb("shell", "input", "keyevent", "KEYCODE_SLEEP")
        return True

    try:
        return _with_lock(work)
    except Exception as e:
        print("SMS error: " + str(e))
        return False


def alert(message):
    return send_sms("VORIS ALERT: " + message)


def critical_alert(message):
    return send_sms("VORIS CRITICAL: " + message)


def call_admin(message=None):
    # A call cannot carry a spoken message: this rings the admin number, then hangs up.
    if not ADMIN_NUMBER:
        return False

    def work():
        _wake()
        r = _adb("shell", "am", "start", "-a", "android.intent.action.CALL", "-d", "tel:" + ADMIN_NUMBER)
        return r.returncode == 0 and "Error" not in r.stdout

    try:
        ok = _with_lock(work)
    except Exception as e:
        print("Call error: " + str(e))
        return False
    if ok:
        hangup = lambda: _adb("shell", "input", "keyevent", "KEYCODE_ENDCALL")
        threading.Timer(RING_SECONDS, hangup).start()
    return ok


def read_unread(limit=5):
    """Unread texts = the Google Messages notifications still showing on the phone. Read-only; nothing is changed or stored."""
    import re
    try:
        out = _adb("shell", "dumpsys", "notification", "--noredact").stdout
    except Exception as e:
        return "I could not reach the phone to check your texts."
    if isinstance(out, bytes):
        out = out.decode("utf-8", "ignore")
    blocks = re.split(r"\n(?=    (?:NotificationRecord|StatusBarNotification|post_frequency)\b)", out or "")
    seen, msgs = set(), []
    for b in blocks:
        if not b.lstrip().startswith("NotificationRecord(") or "pkg=com.google.android.apps.messaging" not in b.split("\n", 1)[0] or "incoming_message:" not in b.split("\n", 1)[0]:
            continue
        def field(name):
            m = re.search(r"android\." + name + r"=\w+ \((.*?)\)\s*\n\s+[A-Za-z.]+=", b, re.S)
            return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        who, body = field("title"), field("text")
        if not body or (who, body) in seen:
            continue
        seen.add((who, body))
        body = re.sub(r"https?://\S+", "a link", body)
        msgs.append((who or "someone", body[:220]))
    if not msgs:
        return "You have no unread texts."
    n = len(msgs)
    parts = ["You have %d unread text%s." % (n, "" if n == 1 else "s")]
    for who, body in msgs[:limit]:
        parts.append("From %s: %s." % (who, body.rstrip(".!? ")))
    if n > limit:
        parts.append("And %d more." % (n - limit))
    return " ".join(parts)
