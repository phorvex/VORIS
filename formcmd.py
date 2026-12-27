"""formcmd.py: ask her to change shape by voice. Her code decides, no language model involved.
"human form" = her bust (shoulders up) from ui/her.png. "full body" = her full figure from ui/her_full.png.
If a picture file is missing she says so. She returns to her nano orb on request, or by herself after two minutes."""
import os
import re
import threading
import time

HOLD = 120
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
_TOKEN = [0]
SHAPES = {"house": "house", "home": "house", "sun": "sun", "cloud": "cloud", "lightning": "bolt", "bolt": "bolt", "server": "server",
          "phone": "phone", "light bulb": "bulb", "bulb": "bulb", "check mark": "check", "checkmark": "check"}
NAMES = {"house": "house", "sun": "sun", "cloud": "cloud", "bolt": "lightning bolt", "server": "server", "phone": "phone", "bulb": "light bulb", "check": "check mark"}
BACK = re.compile(r"\b(back to normal|go back to normal|return to (normal|your orb|the orb|orb)|turn back|stop being (a )?(human|person)|back to (your )?(orb|nano|nanos|ball|normal)|disperse|dissolve|drop the (human )?form)\b")
FULL = re.compile(r"\b(full body|whole body|full figure|stand up)\b")
HUMAN = re.compile(r"\b(turn|become|change|transform|form|show|go|be)\b.*\b(human|humanoid)\b|\byour (human|humanoid) form\b|\b(human|humanoid) form\b")
MORPH = re.compile(r"\b(?:turn|change|transform|become|morph|form)\b.*?\b(house|home|sun|cloud|lightning|bolt|server|phone|light bulb|bulb|check mark|checkmark)\b")


def _desk():
    return __import__("desk")


def _has(name):
    return os.path.exists(os.path.join(UI, name))


def _later(tok):
    time.sleep(HOLD)
    if _TOKEN[0] == tok:
        try:
            _desk().ui("unform")
        except Exception:
            pass


def _set(shape, say):
    _desk().ui("form", value=shape)
    _TOKEN[0] += 1
    threading.Thread(target=_later, args=(_TOKEN[0],), daemon=True).start()
    return say


def handle(text):
    t = " ".join(re.sub(r"[^a-z0-9' ]", " ", (text or "").lower()).split())
    if not t or len(t.split()) > 12:
        return None
    try:
        if BACK.search(t):
            _TOKEN[0] += 1
            _desk().ui("unform")
            return "Back to my nano form."
        if FULL.search(t) and re.search(r"\b(human|humanoid|form|show|turn|become|stand|body|figure)\b", t):
            if _has("her_full.png"):
                return _set("figure", "Here is my full form.")
            if _has("her.png"):
                return _set("bust", "I only have my upper form so far. Here I am.")
            return "I don't have my picture yet."
        if HUMAN.search(t):
            if _has("her.png"):
                return _set("bust", "Here I am.")
            return "I don't have my picture yet."
        m = MORPH.search(t)
        if m:
            shape = SHAPES[m.group(1)]
            return _set(shape, "Here is a %s." % NAMES[shape])
    except Exception as ex:
        print("[formcmd] failed:", type(ex).__name__)
    return None
