"""look.py - 'what is this?' at the desk. One camera frame (a crop around your hand, or the whole view) goes to a local vision model
through Ollama and is thrown away. Nothing is stored. Only used for requests that come from the desk, never from calls or texts."""
import base64
import json
import re
import threading
import urllib.request

CAM = "http://100.x.y.z:8190"
OLLAMA = "http://localhost:11434/api/generate"
MODEL = "moondream"
HELD = re.compile(r"\bwhat\s*(is|'s|are)\s+(this|that|these|those)\b|\bwhat\s+am\s+i\s+(holding|showing)\b|\bwhat('s|\s+is)\s+in\s+my\s+hand\b|\b(identify|recognize|recognise)\s+(this|that)\b|\bwhat\s+(object|thing)\s+is\s+(this|that)\b", re.I)
SEE = re.compile(r"\bwhat\s+(do|can)\s+you\s+see\b|\bdescribe\s+(the\s+)?(room|scene|picture|view|what\s+you\s+see)\b|\bwhat('s|\s+is)\s+in\s+(front\s+of\s+you|the\s+room|view)\b|\blook\s+around\b", re.I)


def _get(path):
    try:
        with urllib.request.urlopen(CAM + path, timeout=6) as r:
            return r.read()
    except Exception:
        return None


def _ask(img, prompt, keep="60m"):
    body = json.dumps({"model": MODEL, "prompt": prompt, "images": [base64.b64encode(img).decode()], "stream": False, "keep_alive": keep, "options": {"temperature": 0.1, "num_predict": 60}}).encode()
    req = urllib.request.Request(OLLAMA, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return (json.loads(r.read()).get("response") or "").strip()


def _clean(a):
    a = re.sub(r"\s+", " ", a or "").strip().strip('."\'')
    return a


def handle(text):
    t = (text or "").strip()
    held, see = HELD.search(t), SEE.search(t)
    if not (held or see):
        return None
    try:
        if held:
            img = _get("/hand.jpg")
            if img:
                a = _clean(_ask(img, "What object is this hand holding? Answer with just the name of the object in a few words. If the hand is empty, answer: nothing."))
            else:
                img = _get("/raw.jpg")
                if not img:
                    return "I can't see through the camera right now."
                a = _clean(_ask(img, "What object is the person holding up to the camera? Answer with just the name of the object in a few words. If nothing is held up, answer: nothing."))
            low = a.lower()
            if not a or low.startswith(("nothing", "no ", "none", "empty", "there is no", "there's no")):
                return "I don't see anything in your hand. Hold it up near the camera, with your hand open underneath it, and ask again."
            return "I think that is %s. I'm only guessing with a small vision model, so double check me." % (a[0].lower() + a[1:])
        img = _get("/raw.jpg")
        if not img:
            return "I can't see through the camera right now."
        a = _clean(_ask(img, "Describe this image in one sentence."))
        return ("I can see: " + a + ". That is a small vision model, so some details may be wrong.") if a else "I could not make anything out."
    except Exception:
        return "I could not look just now. The vision model did not answer."


def point():
    try:
        img = _get("/point.jpg")
        if not img:
            return "I lost where you were pointing. Hold your finger steady at the thing and try again."
        a = _clean(_ask(img, "What is the main object in this picture? Answer with just the name of the object in a few words. If there is no clear object, answer: nothing."))
        low = a.lower()
        if not a or low.startswith(("nothing", "no ", "none", "empty", "there is no", "there's no")):
            return "I don't see anything where you're pointing. Point closer and hold still."
        return "You're pointing at %s, I think. Small vision model, so double check me." % (a[0].lower() + a[1:])
    except Exception:
        return "I could not look just now. The vision model did not answer."


def warm():
    try:
        urllib.request.urlopen(urllib.request.Request(OLLAMA, data=json.dumps({"model": MODEL, "keep_alive": "60m"}).encode(), headers={"Content-Type": "application/json"}), timeout=120).read()
    except Exception:
        pass


def start():
    threading.Thread(target=warm, daemon=True).start()
