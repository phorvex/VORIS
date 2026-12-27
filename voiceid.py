import json, os
import numpy as np

_B = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(_B, "voices.json")
FLAG = os.path.join(_B, "enroll")
_enc = [None]
LAST = [("nobody", 0.0)]


def _embed(path):
    from resemblyzer import VoiceEncoder, preprocess_wav
    if _enc[0] is None:
        _enc[0] = VoiceEncoder("cpu")
    return _enc[0].embed_utterance(preprocess_wav(path))


def _load():
    try:
        return json.load(open(F))
    except Exception:
        return {}


def check(path):
    """Log who is speaking; while the enroll flag exists, learn that voice instead."""
    try:
        e = _embed(path)
        if os.path.exists(FLAG):
            name = open(FLAG).read().strip() or "Phillippi"
            d = _load()
            d.setdefault(name, []).append(e.tolist())
            json.dump(d, open(F, "w"))
            print("[call] voice enrolled for %s (%d samples)" % (name, len(d[name])))
            return name, 1.0
        best = ("nobody", 0.0)
        for n, v in _load().items():
            m = np.mean(v, axis=0)
            c = float(np.dot(m / np.linalg.norm(m), e))
            if c > best[1]:
                best = (n, c)
        print("[call] voice: %s %.2f" % best)
        LAST[0] = best
        return best
    except Exception as ex:
        print("[call] voice id skipped: %s" % ex)
        return "nobody", 0.0
