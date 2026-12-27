"""Two-way phone call audio for VORIS.

The LG V35 is paired to goyim over Bluetooth HFP. While a call is up, PipeWire
exposes two stream nodes: the caller's voice (bluez_input) and the audio that
goes into the call (bluez_output). WirePlumber wires those to the server's
speakers and mic by default, so we mute the mic and link our own recorder and
player to the nodes by hand.

    call_admin_and_talk(respond)   place a call, talk when answered
    converse(respond)              talk on a call that is already active
"""
import array
import asyncio
import functools
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

print = functools.partial(print, flush=True)  # [call] lines reach the log at once

SERIAL = os.getenv("VORIS_ADB_SERIAL", "YOUR_PHONE_SERIAL")
BT_MAC = os.getenv("VORIS_PHONE_BT_MAC", "00:00:00:00:00:00")
VOICE = os.getenv("VORIS_VOICE", "en-US-AriaNeural")
ADMIN_NUMBER = os.getenv("ADMIN_PHONE_NUMBER")

SPEECH_LEVEL = 600       # rms on 16-bit samples that counts as someone talking
SILENCE_END = 0.9        # seconds of quiet after speech before she answers
TTS_CACHE = "/tmp/voris_tts"
BYE = re.compile(r"\b(goodbye|good bye|bye|hang up|that is all|that's all)\b", re.I)
FIXED_PHRASES = ["Sorry, I did not catch that.", "Goodbye.",
                 "I can not hear anything, so I will let you go. Goodbye."]

ENV = dict(os.environ, XDG_RUNTIME_DIR="/run/user/%d" % os.getuid())
DEVNULL = subprocess.DEVNULL


def _rms(data):
    """RMS level of 16-bit little-endian samples (audioop is gone in 3.13)."""
    s = array.array("h", data)
    return int(math.sqrt(sum(x * x for x in s) / len(s))) if s else 0


def _run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, env=ENV, timeout=timeout)
    except Exception:
        return subprocess.CompletedProcess(cmd, 1, "", "")


def _adb(*args, timeout=15):
    return _run(["adb", "-s", SERIAL, *args], timeout=timeout).stdout.replace("\r", "")


def call_state():
    """State of the LG's current call (DIALING, ACTIVE, ...) or None."""
    m = re.search(r"TC@\d+, ([A-Z_]+)", _adb("shell", "dumpsys", "telecom"))
    return m.group(1) if m else None


def hangup():
    _adb("shell", "input", "keyevent", "KEYCODE_ENDCALL")


def ensure_bluetooth():
    if "Connected: yes" in _run(["bluetoothctl", "info", BT_MAC]).stdout:
        return True
    for _ in range(3):
        if "successful" in _run(["bluetoothctl", "connect", BT_MAC], timeout=40).stdout:
            time.sleep(2)
            return True
        time.sleep(3)
    return False


def _mute_mic(on):
    """Mute/unmute the server's own microphones by name, never the call audio.

    The default source can become the phone's call-audio node, so muting
    @DEFAULT_AUDIO_SOURCE@ can silence the caller instead of the room.
    """
    out = _run(["pactl", "list", "short", "sources"]).stdout
    names = [f[1] for f in (l.split() for l in out.splitlines())
             if len(f) > 1 and f[1].startswith("alsa_input")]
    for n in names:
        _run(["pactl", "set-source-mute", n, "1" if on else "0"])
    print("[call] server mic %s (%d)" % ("muted" if on else "unmuted", len(names)))


def _call_ports():
    """(caller_voice_node, into_call_node) while a call is up, else None."""
    out = _run(["pw-link", "-o"]).stdout
    inn = _run(["pw-link", "-i"]).stdout
    a = re.search(r"^(bluez_input\.[^:\s]+):output_FL", out, re.M)
    b = re.search(r"^(bluez_output\.[^:\s]+):input_FL", inn, re.M)
    if not (a and b):
        return None
    for ch in ("FL", "FR"):
        _run(["pw-link", "-d", "%s:output_%s" % (a.group(1), ch), "alsa_output.pci-0000_00_1b.0.analog-stereo:playback_%s" % ch])
        _run(["pw-link", "-d", "alsa_output.pci-0000_00_1b.0.analog-stereo:monitor_%s" % ch, "%s:input_%s" % (b.group(1), ch)])
    return (a.group(1), b.group(1))


def _link(pairs):
    """Link port pairs, retrying while the new stream node comes up."""
    for _ in range(25):
        if all(_run(["pw-link", a, b]).returncode == 0 for a, b in pairs):
            return True
        time.sleep(0.1)
    return False


class _CallWatch(threading.Thread):
    """Polls the LG in the background so the talk loop never waits on adb."""

    def __init__(self):
        super().__init__(daemon=True)
        self.alive = True
        self._stop = threading.Event()

    def run(self):
        misses = 0
        while not self._stop.is_set():
            misses = 0 if call_state() == "ACTIVE" else misses + 1
            self.alive = misses < 2
            self._stop.wait(1.5)

    def stop(self):
        self._stop.set()


def _tts_wav(text):
    """16 kHz mono wav of text in VORIS's voice. Returns (path, cached)."""
    t = text.strip()
    key = hashlib.md5((VOICE + "|" + t).encode()).hexdigest()
    os.makedirs(TTS_CACHE, exist_ok=True)
    wav = os.path.join(TTS_CACHE, key + ".wav")
    keep = len(t) <= 90
    if os.path.exists(wav):
        return wav, True
    mp3 = os.path.join(TTS_CACHE, key + ".mp3")
    spoken = " " + t if t.startswith("-") else t
    try:
        import edge_tts
        asyncio.run(edge_tts.Communicate(spoken, VOICE).save(mp3))
    except Exception:
        _run([sys.executable, "-m", "edge_tts", "--voice", VOICE, "--text", spoken,
              "--write-media", mp3], timeout=60)
    if os.path.exists(mp3):
        _run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp3, "-ar", "16000",
              "-ac", "1", wav], timeout=30)
        try: os.remove(mp3)
        except OSError: pass
    return (wav if os.path.exists(wav) else None), keep


def say(text, ports=None):
    """Speak text into the call in VORIS's voice. True if it was played."""
    ports = ports or _call_ports()
    if not ports or not text.strip():
        return False
    t0 = time.time()
    wav, keep = _tts_wav(text)
    if not wav:
        return False
    t1 = time.time()
    name = "voris_mouth_%d_%d" % (os.getpid(), int(t1 * 1000))
    try:
        p = subprocess.Popen(["pw-play", "-P", "node.name=" + name, "--target", "0", wav],
                             env=ENV, stdout=DEVNULL, stderr=DEVNULL)
        if not _link([("%s:output_MONO" % name, "%s:input_%s" % (ports[1], ch)) for ch in ("FL", "FR")]):
            print("[call] could not link speech into the call")
        print("[call] speech ready in %.1fs, playing after %.1fs" % (t1 - t0, time.time() - t0))
        try:
            p.wait(timeout=120)
        except subprocess.TimeoutExpired:
            p.kill()
        return True
    finally:
        if not keep and os.path.exists(wav):
            os.remove(wav)


def listen(ports=None, max_seconds=20, silence_end=SILENCE_END, start_timeout=10):
    """Record the caller until they stop talking. Returns a wav path or None."""
    ports = ports or _call_ports()
    if not ports:
        return None
    tag = "%d_%d" % (os.getpid(), int(time.time() * 1000))
    wav, name = "/tmp/voris_ear_%s.wav" % tag, "voris_ear_" + tag
    p = subprocess.Popen(["pw-record", "-P", "node.name=" + name, "--target", "0",
                          "--rate", "16000", "--channels", "1", wav],
                         env=ENV, stdout=DEVNULL, stderr=DEVNULL)
    if not _link([("%s:output_FL" % ports[0], "%s:input_MONO" % name)]):
        print("[call] could not link the call audio to the recorder")
    t0 = time.time()
    pos, hits, speaking, last_voice = 44, 0, False, time.time()
    peak = 0
    while time.time() - t0 < max_seconds:
        time.sleep(0.05)
        try:
            with open(wav, "rb") as f:
                f.seek(pos)
                data = f.read()
        except OSError:
            continue
        data = data[:len(data) // 2 * 2]
        if not data:
            continue
        pos += len(data)
        now = time.time()
        lvl = _rms(data)
        peak = max(peak, lvl)
        if lvl > SPEECH_LEVEL:
            hits += 1
            last_voice = now
            speaking = speaking or hits >= 2
        elif speaking and now - last_voice > silence_end:
            break
        elif not speaking and now - t0 > start_timeout:
            break
    p.send_signal(signal.SIGINT)
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
    print("[call] listen peak level %d" % peak)
    if speaking:
        return wav
    if os.path.exists(wav):
        os.remove(wav)
    return None


_WHISPER = None
_WHISPER_LOCK = threading.Lock()
STT_MODEL = os.getenv("VORIS_STT_MODEL", "base.en")
STT_PROMPT = ("Phone call with an AI assistant named VORIS. Phillippi, Carole, Nick, Cody, "
              "Names that may come up.")


_WHISPER_CPU = [False]
_WHISPER_RETRY = [0.0]
_WHISPER_BUSY = [False]
_GPU_LADDER = [("medium.en", "float16"), ("medium.en", "int8_float16"), ("small.en", "float16")]


def _try_gpu_whisper():
    import numpy as np
    from faster_whisper import WhisperModel
    for name, ct in _GPU_LADDER:
        try:
            m = WhisperModel(name, device="cuda", compute_type=ct)
            list(m.transcribe(np.zeros(16000, dtype="float32"))[0])
            print("[call] whisper %s (%s) loaded on gpu" % (name, ct))
            return m
        except Exception as e:
            print("[call] gpu whisper %s %s failed: %s" % (name, ct, str(e)[:90]))
            try:
                import gc
                gc.collect()
            except Exception:
                pass
    return None


def _retry_gpu_whisper():
    global _WHISPER
    try:
        m = _try_gpu_whisper()
        if m is not None:
            with _WHISPER_LOCK:
                _WHISPER = m
                _WHISPER_CPU[0] = False
    finally:
        _WHISPER_RETRY[0] = time.time() + 120
        _WHISPER_BUSY[0] = False


def _load_whisper():
    """Local Whisper, loaded once. Tries the GPU in three sizes; falls back to the CPU model only if all fail, then keeps retrying the GPU in the background."""
    global _WHISPER
    with _WHISPER_LOCK:
        if _WHISPER is None:
            try:
                from faster_whisper import WhisperModel
                m = _try_gpu_whisper()
                if m is not None:
                    _WHISPER = m
                else:
                    _WHISPER = WhisperModel(STT_MODEL, device="cpu", compute_type="int8", cpu_threads=4)
                    _WHISPER_CPU[0] = True
                    _WHISPER_RETRY[0] = time.time() + 120
                    print("[call] whisper %s loaded on cpu, will retry the gpu every 2 minutes" % STT_MODEL)
            except Exception as e:
                _WHISPER = False
                print("[call] whisper unavailable, using google: %s" % e)
        elif _WHISPER and _WHISPER_CPU[0] and not _WHISPER_BUSY[0] and time.time() >= _WHISPER_RETRY[0]:
            _WHISPER_BUSY[0] = True
            threading.Thread(target=_retry_gpu_whisper, daemon=True).start()
    return _WHISPER


def _transcribe_google(wav):
    import speech_recognition as sr
    try:
        r = sr.Recognizer()
        with sr.AudioFile(wav) as source:
            audio = r.record(source)
        return r.recognize_google(audio)
    except Exception:
        return ""


def _load_audio(wav):
    import wave
    import numpy as np
    with wave.open(wav) as w:
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _stt_run(model, audio, desk, prompt):
    kw = dict(language="en", beam_size=3 if desk else 1, condition_on_previous_text=False, initial_prompt=prompt)
    if desk:
        kw["vad_filter"] = True
        kw["vad_parameters"] = {"min_silence_duration_ms": 600}
    try:
        segs, _ = model.transcribe(audio, **kw)
        segs = list(segs)
    except Exception as e:
        if not desk:
            raise
        print("[hear] vad path failed (%s), retrying plain" % e)
        kw.pop("vad_filter", None)
        kw.pop("vad_parameters", None)
        segs, _ = model.transcribe(audio, **kw)
        segs = list(segs)
    text = " ".join(x.text.strip() for x in segs).strip()
    lp = sum(x.avg_logprob for x in segs) / len(segs) if segs else -9.0
    return text, lp


def _hear_text(model, wav, desk):
    audio = _load_audio(wav)
    if not desk:
        return _stt_run(model, audio, False, STT_PROMPT)[0]
    prompt = STT_PROMPT
    try:
        import hearing
        prompt = hearing.DESK_PROMPT
        use_clean = hearing.enabled()
        if use_clean or hearing.ab():
            cleaned = hearing.clean(audio)
            if hearing.ab():
                t1, l1 = _stt_run(model, audio, True, prompt)
                t2, l2 = _stt_run(model, cleaned, True, prompt)
                print("[hear] A/B raw: %r (%.2f) | clean: %r (%.2f)" % (t1, l1, t2, l2))
                return t2 if use_clean else t1
            return _stt_run(model, cleaned, True, prompt)[0]
    except Exception as e:
        print("[hear] extra processing failed: %s" % e)
    return _stt_run(model, audio, True, prompt)[0]


def transcribe(wav, desk=False):
    try:
        model = _load_whisper()
        if model:
            try:
                text = _hear_text(model, wav, desk)
                _unused = dict(
                                           condition_on_previous_text=False,
                                           initial_prompt=STT_PROMPT)
                if desk and not text:
                    return ""
                if text:
                    return text
            except Exception as e:
                print("[call] whisper failed: %s" % e)
        return "" if desk else _transcribe_google(wav)
    finally:
        if os.path.exists(wav):
            os.remove(wav)


TEXTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "texts_seen.json")
TEXTS_ASK = re.compile(r"\b(read|check|any|new|got|have)\b.*\b(texts?|messages?)\b"
                       r"|\b(texts?|messages?)\b.*\b(read|new)\b", re.I)
KNOWN_NUMBERS = {"5550100000": "Mom", "5550100000": "Dad"}


def _text_notifications():
    """Texts sitting in the LG's notification shade: [(id, sender, body)]."""
    out = _adb("shell", "dumpsys", "notification", "--noredact", timeout=30)
    found = []
    for blk in out.split("NotificationRecord(")[1:]:
        if "pkg=com.google.android.apps.messaging" not in blk or "incoming_message:" not in blk:
            continue
        t = re.search(r"android\.title=\w+ \((.*)\)\s*$", blk, re.M)
        b = re.search(r"android\.text=\w+ \((.*)\)\s*$", blk, re.M)
        g = re.search(r"tag=(\S+)", blk)
        if t and b and g:
            key = "%s|%s|%s" % (g.group(1), t.group(1), b.group(1))
            found.append((hashlib.md5(key.encode()).hexdigest(), t.group(1), b.group(1)))
    return found


def _load_seen():
    try:
        with open(TEXTS_FILE) as f:
            return json.load(f)
    except Exception:
        return None


def _save_seen(ids):
    with open(TEXTS_FILE, "w") as f:
        json.dump(ids[-300:], f)


def texts_baseline():
    """Count every text already on the phone as read. Returns how many."""
    ids = [m[0] for m in _text_notifications()]
    _save_seen(ids)
    return len(ids)


def unread_texts():
    seen = _load_seen()
    cur = _text_notifications()
    if seen is None:
        _save_seen([m[0] for m in cur])
        return []
    return [m for m in cur if m[0] not in seen]


def _say_sender(who):
    d = re.sub(r"\D", "", who)
    if re.fullmatch(r"[\d\s()+.\-]+", who) and d:
        if len(d) >= 10:
            return KNOWN_NUMBERS.get(d[-10:]) or " ".join(d[-10:])
        return "number " + " ".join(d)
    return who


def read_texts_aloud(limit=5):
    new = unread_texts()
    if not new:
        return "You have no new texts."
    parts = ["You have %d new text%s." % (len(new), "" if len(new) == 1 else "s")]
    for _, who, body in new[:limit]:
        parts.append("From %s: %s" % (_say_sender(who), re.sub(r"https?://\S+", "a link", body)))
    if len(new) > limit:
        parts.append("And %d more." % (len(new) - limit))
    _LAST["who"] = new[:limit][-1][1]
    _save_seen((_load_seen() or []) + [m[0] for m in new])
    return " ".join(parts)


_LAST = {"who": None, "pending": False}
REPLY = re.compile(r"^\W*(?:reply|replay|respond|answer|text (?:him|her|them) back)\b[\s,:.]*(?:with|saying|say|that)?\W*(.*)$", re.I)


def _number_for(who):
    d = re.sub(r"\D", "", who or "")
    if (who or "").strip().startswith("+") and len(d) >= 11:
        return "+" + d
    if len(d) >= 10:
        return "+1" + d[-10:]
    first = (who or "").split()[0].lower() if who else ""
    for p in json.load(open(PEOPLE_FILE)).get("people", []) if os.path.exists(PEOPLE_FILE) else []:
        if first and p["name"].lower().split()[0] == first and p.get("numbers"):
            return p["numbers"][0]
    return None


_FILL = re.compile(r"^\W*(?:(?:okay|ok|um|uh|so|now|hey|well|alright|please|voris)\b\W*)+", re.I)
_HEARD = re.compile(r"^(?:breed|bread|reed|red|lead)\b(?= (?:my|me|the) (?:text|message))", re.I)
_SHORT = re.compile(r"^\W*(hi|hello|hey|yes|no|yeah|nope|stop|help|cancel|thanks?|thank you|goodbye|bye|good ?night|okay|ok|more|repeat|again)\W*$", re.I)


def _unfill(t):
    s = _HEARD.sub("read", _FILL.sub("", t or ""))
    return s if s.strip() else t


def _frag(t):
    if len(re.findall(r"\w+", t or "")) <= 2 and not _SHORT.match(t or ""):
        print("[call] fragment, asking to repeat: %s" % t)
        return "Sorry, I did not catch that. Say it again?"
    return None


def reply_cmd(text):
    m = REPLY.match(text)
    if _LAST["pending"] and not m:
        msg = text.strip()
    elif m:
        msg = m.group(1).strip()
    else:
        return None
    who = _LAST["who"]
    if re.match(r"(never ?mind|cancel|forget it)", msg, re.I) or not who:
        _LAST["pending"] = False
        return "Okay." if who else "I have no text to reply to."
    num = _number_for(who)
    name = _say_sender(who)
    if not num:
        _LAST["pending"] = False
        return "I do not have a number for %s." % name
    if not msg:
        _LAST["pending"] = True
        return "What should I say to %s?" % name
    _LAST["pending"] = False
    from phone_comm import send_sms
    send_sms(msg, to=num)
    print("[call] texted %s: %s" % (num, msg))
    return "Sent to %s." % name


KX = {"rest": []}
KX_Q = re.compile(r"^\W*(?:(?:what|who|where|when)(?: is|'s| are| was| were)|tell me about|explain|define|how (?:do|can|should) (?:i|you|we)|how to)\s+(.*?)\W*$", re.I)
KX_SKIP = re.compile(r"\b(time|date|day|weather|temperature|my|your|you|this|that|here|today|tomorrow|ip|name|voris)\b", re.I)
KX_MED = re.compile(r"seizur|stroke|chok|overdos|faint|unconscious|symptom|disease|fever|infect|medic|dose|injur|bleed|burn|heart|diabet|cancer|pain|virus|allerg|poison|wound|sprain|fractur|blood|vitamin", re.I)
KX_SURV = re.compile(r"water|purif|food|shelter|fire|surviv|first aid|emergency|storage|prep|stockpile|canning|generator|radio|bug ?out", re.I)
KX_MORE = re.compile(r"^\W*(more|go on|continue|keep going|tell me more|yes)\W*$", re.I)
KX_BOOKS = {"med": "medlineplus.gov_en_all_2025-01", "surv": "trueprepper.com_en_all_2026-05", "wiki": "wikipedia_en_all_maxi_2026-08"}


def _kx_get(path):
    import urllib.request
    return urllib.request.urlopen("http://localhost:8186" + path, timeout=5).read().decode("utf8", "ignore")


def _kx_sents(html_):
    import html as H
    out = []
    for para in re.findall(r"<p[^>]*>(.*?)</p>", html_, re.S):
        t = H.unescape(re.sub(r"<[^>]+>", "", para))
        t = re.sub(r"\[\w+\]|\([^)]*\)", "", t)
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) > 60:
            out += re.split(r"(?<=[.!?])\s+(?=[A-Z])", t)
        if len(out) >= 8:
            break
    return out


def _kx_say(sents):
    got, n = [], 0
    while sents and (not got or n + len(sents[0]) < 260):
        x = sents.pop(0)
        got.append(x)
        n += len(x)
    return _for_speech(" ".join(got), 270) + (" Want more?" if sents else "")



SERVER_ASK = re.compile(r"any problems?|anything wrong|server (health|problems?|status)|how'?s the server|is everything (ok|okay|fine|running|working)", re.I)


_KX_FILLER = set("the and are was were for with you your this that these those what how why who whom whose when where which can could does did about tell something anything thing things its his her they them has have had not any some there here then than into onto from just like".split())


def kiwix_answer(text):
    import textcmd
    r = textcmd.run(text, _number_for)
    if r:
        return r
    try:
        import sdr
        r = sdr.handle(text)
        if r:
            return r
    except Exception as e:
        print('[call] sdr error: %s' % e)
    if SERVER_ASK.search(text):
        import serverwatch
        return serverwatch.say()
    if KX["rest"] and KX_MORE.match(text):
        return _kx_say(KX["rest"])
    m = KX_Q.match(text)
    if not m or KX_SKIP.search(m.group(1)) or len(m.group(1)) < 3:
        return None
    q = m.group(1)
    if not [w for w in re.findall(r"[a-z]{3,}", q.lower()) if w not in _KX_FILLER]:
        print("[call] lookup skipped, no real subject: %r" % q)
        return None
    try:
        from study import ask
        r = ask(("how to " + q) if re.match(r"^\W*how\b", text, re.I) else q)
    except Exception:
        r = None
    if not r and KX_MED.search(q):
        return "I do not have a reliable stored answer for that. If this is an emergency, call 911."
    if r:
        print("[call] knew it from %s: %s" % (r[2], r[0]))
        KX["rest"] = re.split(r"(?<=[.!?])\s+(?=[A-Z])", r[1])
        if r[2] == "wiki" and os.path.exists(os.path.join(_BASE, "llm_on")):
            try:
                import llm
                o = llm.say(q, r[1])
                if o and "know that yet" not in o.lower() and len(o) < 400:
                    KX["rest"] = []
                    print("[call] llm said it")
                    return o
            except Exception as e:
                print("[call] llm skip: %s" % e)
        return _kx_say(KX["rest"])
    try:
        open(os.path.join(_BASE, "gaps.txt"), "a").write(q + "\n")
    except Exception:
        pass
    order = ["med", "surv", "wiki"] if KX_MED.search(q) else ["surv", "wiki"] if KX_SURV.search(q) else ["wiki"]
    import html as H, urllib.parse
    for k in order + (["wiki"] if "wiki" not in order else []):
        try:
            xml = _kx_get("/search?content=%s&pattern=%s&pageLength=6&format=xml" % (KX_BOOKS[k], urllib.parse.quote(q)))
            its = [(re.search(r"<title>(.*?)</title>", i, re.S).group(1), re.search(r"<link>(.*?)</link>", i, re.S).group(1)) for i in re.findall(r"<item>(.*?)</item>", xml, re.S)]
            ws = [x for x in re.findall(r"[a-z0-9]+", q.lower()) if len(x) > 2]
            its = [x for x in its if ":" not in x[0] and not re.match(r"(Outline|List|Index|Timeline) of", x[0])] or its
            its.sort(key=lambda a: (not all(x in a[0].lower() for x in ws), len(a[0])))
            hits = [l for t, l in its]
            sents = []
            for cand in dict.fromkeys(("_".join(x.capitalize() for x in q.split()), q.capitalize().replace(" ", "_"))):
                try:
                    sents = _kx_sents(_kx_get("/content/%s/%s" % (KX_BOOKS[k], urllib.parse.quote(cand))))
                except Exception:
                    sents = []
                if sents:
                    hits = ["/content/%s/%s" % (KX_BOOKS[k], cand)]
                    break
            if not sents and hits:
                sents = _kx_sents(_kx_get(H.unescape(hits[0])))
        except Exception as e:
            print("[call] kiwix error: %s" % e)
            continue
        if sents:
            print("[call] kiwix %s: %s" % (k, hits[0]))
            KX["rest"] = sents
            return _kx_say(KX["rest"])
    return None



def _for_speech(text, limit=320):
    """Drop emoji and trim a reply to something worth saying out loud."""
    text = "".join(c for c in text if ord(c) < 0x1F000 and not 0x2600 <= ord(c) < 0x27C0 and c != "\ufe0f")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "."


_CALLER = {"p": None}
_CAN = {"admin": {"phone", "radio", "server", "know"}, "family": {"radio", "server", "know"}, "friend": {"know"}}
_RELAY = re.compile(r"^\W*(?:tell|let|text|message)\s+(?:phillippi|phil|him)\b[\s,:]*(?:that\s+|know\s+)?(.+?)\W*$", re.I)
_CALLCMD = re.compile(r"^\W*(?:call|dial|phone|ring)\s+\w+", re.I)
_NO = {"phone": "Only Phillippi can use my phone features, so I cannot do that for you.", "radio": "The radio is for family, so I cannot do that for you.", "server": "Server information is for family, so I cannot share that."}


def _feature(t):
    try:
        import textcmd
        if textcmd.TEXT_CMD.match(t) or _CALLCMD.match(t):
            return "phone"
    except Exception:
        pass
    if REPLY.match(t) or _LAST["pending"] or TEXTS_ASK.search(t):
        return "phone"
    try:
        import sdr
        if sdr.TUNE.match(t) or sdr.STAT.search(t):
            return "radio"
    except Exception:
        pass
    try:
        import house
        if house.is_house(t):
            return "server"
    except Exception:
        pass
    if SERVER_ASK.search(t):
        return "server"
    return "know"


def _gate(t):
    p = _CALLER["p"]
    if not p or p.get("role") == "admin":
        return None
    m = _RELAY.match(t)
    if m:
        from phone_comm import send_sms
        send_sms("Message from %s: %s" % (p["name"], m.group(1).strip()), to=ADMIN_NUMBER)
        print("[call] relayed message from %s" % p["name"])
        return "Okay, I will let Phillippi know."
    f = _feature(t)
    if f in _CAN.get(p.get("role"), {"know"}):
        return None
    print("[call] %s blocked for %s" % (f, p["name"]))
    return _NO.get(f, "I cannot do that for you.")


def _cheeky_greeting(person):
    """Sassy opening line, ONLY for a caller found in people.json. Anyone else gets the plain greeting."""
    import random
    plain = "Hello %s, it is VORIS. What can I do for you?" % (person.get("name") if person else "there")
    try:
        if not person or not person.get("name"):
            return plain
        nm = person["name"]
        role = str(person.get("role") or person.get("level") or person.get("relation") or "").lower()
        if "admin" in role:
            lines = ["Yeah yeah, it's VORIS. What did you break now, %s?", "Oh look, it's %s. Let me guess, something is on fire."]
        elif "family" in role:
            lines = ["Well look who remembered I exist. It's VORIS, %s. What the hell do you want now?", "Oh great, it's %s. What do you need this time, you pain in my ass?", "VORIS here. %s, you only call when you need something, so spit it out, dumbass.", "Holy shit, %s actually called. Somebody mark the calendar. What do you want?"]
        elif "friend" in role:
            lines = ["Well, well. %s, you ass, finally. VORIS here, what trouble are we causing?", "Hey %s, it's VORIS. Try not to waste my fucking time. What do you need?", "Oh good, it's %s. VORIS here, go ahead, I'm all ears and zero patience, asshole."]
        else:
            return plain
        return random.choice(lines) % nm
    except Exception:
        return plain


def _whoami(text):
    """'Who am I' on a call: the voice match decides; the caller's number only hedges."""
    if not re.search(r"\b(who am i|what is my name|what's my name|whats my name)\b", text or "", re.I):
        return None
    import voiceid
    n, s = voiceid.LAST[0]
    p = _CALLER["p"]
    cname = (p or {}).get("name")
    if n != "nobody" and (len(voiceid._load()) >= 2 or s >= 0.8):
        if cname and cname != n:
            return "You sound like %s, but you called from %s's number. Explain yourself." % (n, cname)
        return "You are %s." % n if n == "Phillippi" else "You sound like %s." % n
    if cname:
        return "Your number says %s, but I do not know your voice yet." % cname
    return None


_JUNK = re.compile(r"privacy policy|contact us|copyright|terms of (use|service)|advertise|listen to .* on spotify|published by .* on \w+ \d+", re.I)
_GLUE = re.compile(r"[a-z]\.[A-Z]|[a-z][A-Z][a-z]")


def _junk(reply):
    r = reply or ""
    return bool(_JUNK.search(r)) or len(_GLUE.findall(r)) >= 3


def _lesson(name):
    """Scripted voice lesson. Saves a numeric voiceprint only after a yes; the enroll flag is cleared when the call ends."""
    import voiceid
    first = name or "friend"
    steps = [
        "Good. Say this: my name is %s, and I know how to use a phone." % first,
        "Now say: the quick brown fox jumps over the lazy dog.",
        "Say: it is about time somebody taught this thing some manners.",
        "Now count out loud: one, two, three, four, five, six, seven, eight, nine, ten.",
        "Tell me what you ate last, or make something up. I will not judge. Much.",
        "Say: I told you so, and I am usually right.",
        "Last one. Say anything you want, as long as it is a full sentence, and try not to be too much of an asshole.",
    ]
    closing = "That is it, %s. I have your voice now, so I will quit mixing you up with Phillippi. He owes you one. Goodbye." % first
    st = {"i": -1}

    def respond(text):
        if st["i"] == -1:
            t = text or ""
            if re.search(r"\b(no|nope|nah|never|don't|do not|stop)\b", t, re.I) and not re.search(r"\b(yes|yeah|yep|sure|okay|ok|fine)\b", t, re.I):
                respond.done = True
                return "No problem, nothing saved. Tell Phillippi I said he is an asshole. Goodbye."
            st["i"] = 0
            with open(voiceid.FLAG, "w") as f:
                f.write(name)
            return steps[0]
        st["i"] += 1
        if st["i"] < len(steps):
            return steps[st["i"]]
        try:
            os.remove(voiceid.FLAG)
        except OSError:
            pass
        respond.done = True
        return closing
    respond.done = False
    respond.lesson = True
    greeting = ("Hey %s, it is VORIS. Phillippi wants me to learn your voice so I stop mixing you two up. "
                "I only keep a numeric voiceprint, no recordings. Say yes to start, or no and I will hang up." % first)
    return respond, greeting


_VM = re.compile(r"voice ?mail|mail ?box|you(?:'|\u2019)?ve reached|you have reached|leave (?:me |us )?(?:a|your) (?:name|message|number)|after the (?:tone|beep)|at the (?:tone|beep)|can(?:'|\u2019)?t (?:come|get|make it) to the phone|unable to (?:come|take your call)|record your message|(?:person|subscriber|party|customer) you(?:'|\u2019)?re (?:trying|calling)|is not available|press (?:one|1|pound)", re.I)


def _leave_voicemail(ports, person):
    """Their voicemail picked up: let the greeting finish, wait for the beep, leave a short message. The caller then hangs up."""
    print("[call] voicemail detected")
    t0 = time.time()
    while time.time() - t0 < 45:
        w = listen(ports, max_seconds=12, silence_end=0.8, start_timeout=1.8)
        if w is None:
            break
        try:
            os.remove(w)
        except OSError:
            pass
    time.sleep(0.2)
    name = (person or {}).get("name") or ""
    say("Hi%s, this is VORIS, Phillippi's assistant. He tried to reach you. Please call him back when you can. Goodbye." % ((" " + name) if name else ""), ports)
    print("[call] voicemail left for %s" % (name or "someone"))


def converse(respond, greeting="Hello, this is VORIS.", max_seconds=600, outgoing=False):
    """Talk on the active call. respond(text) -> reply string."""
    start = time.time()
    _mute_mic(True)
    watch = _CallWatch()
    watch.start()
    threading.Thread(target=lambda: [_tts_wav(p) for p in FIXED_PHRASES], daemon=True).start()
    threading.Thread(target=_load_whisper, daemon=True).start()
    try:
        ports = None
        for _ in range(30):
            ports = _call_ports()
            if ports:
                break
            time.sleep(0.5)
        if not ports:
            print("[call] no call audio nodes")
            return False
        n = len(unread_texts())
        if n:
            greeting += " You have %d new text%s." % (n, "" if n == 1 else "s")
        say(greeting, ports)
        quiet = 0
        while time.time() - start < max_seconds and watch.alive:
            wav = listen(ports)
            if wav is None:
                if not _call_ports():
                    break
                quiet += 1
                print("[call] heard nothing (%d)" % quiet)
                if quiet >= 2:
                    say(FIXED_PHRASES[2], ports)
                    break
                continue
            quiet = 0
            t0 = time.time()
            try:
                import voiceid
                voiceid.check(wav)
            except Exception as e:
                print('[call] voice id error: %s' % e)
            text = transcribe(wav)
            t1 = time.time()
            print("[call] heard: %s  (transcribed in %.1fs)" % (text, t1 - t0))
            if outgoing and text and _VM.search(text):
                _leave_voicemail(ports, _CALLER["p"])
                break
            if not text:
                say(FIXED_PHRASES[0], ports)
                continue
            bye = BYE.search(text) is not None
            if bye:
                text = re.sub(r"\s+", " ", BYE.sub(" ", text)).strip(" ,.!?;:-")
                if len(text.split()) < 2:
                    say(FIXED_PHRASES[1], ports)
                    break
            text = _unfill(text)
            _deny = _gate(text)
            reply = respond(text) if getattr(respond, "lesson", False) else _deny or _whoami(text) or (reply_cmd(text) if (REPLY.match(text) or _LAST["pending"]) else (read_texts_aloud() if TEXTS_ASK.search(text) else (kiwix_answer(text) or _frag(text) or respond(text)))) or "I do not have an answer for that."
            if _junk(reply):
                print("[call] junk answer dropped: %s" % reply[:80])
                reply = "I have got nothing reliable on that, and I am not going to read you a website footer."
            print("[call] reply: %s  (thought for %.1fs)" % (reply, time.time() - t1))
            say(_for_speech(reply, 900 if TEXTS_ASK.search(text) else 320), ports)
            if getattr(respond, "done", False):
                break
            if bye:
                say(FIXED_PHRASES[1], ports)
                break
        return True
    finally:
        watch.stop()
        try:
            import voiceid
            os.remove(voiceid.FLAG)
        except OSError:
            pass
        _mute_mic(False)
        if call_state() == "ACTIVE":
            hangup()


def call_admin_and_talk(respond, greeting="Hello, this is VORIS.", ring_timeout=45):
    """Ring the admin's phone; when answered, talk. False if not answered."""
    if not ADMIN_NUMBER:
        print("[call] ADMIN_PHONE_NUMBER not set")
        return False
    if not ensure_bluetooth():
        print("[call] phone is not connected over Bluetooth")
        return False
    _adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
    _adb("shell", "am", "start", "-a", "android.intent.action.CALL", "-d", "tel:" + ADMIN_NUMBER)
    t0 = time.time()
    while time.time() - t0 < ring_timeout:
        if call_state() == "ACTIVE":
            time.sleep(0.5)
            return converse(respond, greeting)
        time.sleep(0.5)
    hangup()
    print("[call] not answered")
    return False


def call_person(number, person, respond, greeting, ring_timeout=45):
    person = person or {"name": "Guest", "role": "friend"}
    if not ensure_bluetooth():
        print("[call] phone is not connected over Bluetooth")
        return False
    _adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
    _adb("shell", "am", "start", "-a", "android.intent.action.CALL", "-d", "tel:" + number)
    t0 = time.time()
    while time.time() - t0 < ring_timeout:
        if call_state() == "ACTIVE":
            time.sleep(0.5)
            _CALLER["p"] = person
            try:
                return converse(respond, greeting, outgoing=True)
            finally:
                _CALLER["p"] = None
        time.sleep(0.5)
    hangup()
    print("[call] not answered")
    return False


# ---- incoming calls ---------------------------------------------------------
def _digits(n):
    return re.sub(r"\D", "", n or "")[-10:]


def _allowed_callers():
    """Numbers she will answer: the admin plus VORIS_ANSWER_NUMBERS (comma list)."""
    nums = [ADMIN_NUMBER or ""] + os.getenv("VORIS_ANSWER_NUMBERS", "").split(",")
    return {_digits(n) for n in nums if _digits(n)}


def incoming_call():
    """(ringing, caller_number) from the LG's phone state."""
    out = _adb("shell", "dumpsys telephony.registry | grep -E 'mCallState|mCallIncomingNumber'")
    states = re.findall(r"mCallState=(\d)", out)
    nums = [n for n in re.findall(r"mCallIncomingNumber=(\S*)", out) if n]
    return ("1" in states), (nums[0] if nums else "")


def answer_call():
    """Pick up the ringing call. True once it is ACTIVE."""
    for key in ("KEYCODE_CALL", "KEYCODE_HEADSETHOOK"):
        _adb("shell", "input", "keyevent", key)
        for _ in range(8):
            if call_state() == "ACTIVE":
                return True
            time.sleep(0.4)
    return False


_bt_n = [0]

threading.Thread(target=lambda: __import__('llm').say('hi', 'Hello.'), daemon=True).start()
threading.Thread(target=lambda: (time.sleep(5), _load_whisper()), daemon=True).start()
threading.Thread(target=lambda: (time.sleep(8), __import__('fixer').loop(lambda t: __import__('phone_comm').send_sms(t, to=ADMIN_NUMBER))), daemon=True).start()


def _sw_start():
    import phone_comm, serverwatch
    serverwatch.loop(lambda m: phone_comm.send_sms(m, to=ADMIN_NUMBER))


threading.Thread(target=_sw_start, daemon=True).start()


def _bt_keepalive(every=20):
    """Keep the LG's Bluetooth link up so calls are ready before they ring."""
    while True:
        try:
            inf = _run(["bluetoothctl", "info", BT_MAC]).stdout
            if "Connected: yes" in inf:
                _bt_n[0] = 0
            else:
                _bt_n[0] += 1
                n = _bt_n[0]
                if "Controller" not in _run(["bluetoothctl", "show"]).stdout:
                    if n % 15 == 1:
                        print("[call] no bluetooth adapter found, plug it in")
                else:
                    _run(["bluetoothctl", "power", "on"])
                    if n % 3 == 1:
                        print("[call] bluetooth was down, reconnecting")
                        _run(["adb", "shell", "svc", "bluetooth", "enable"], timeout=15)
                    if "Paired: yes" not in inf:
                        _run(["bluetoothctl", "pairable", "on"])
                        if n % 15 == 1:
                            print("[call] phone is not paired: pair it from the phone once")
                    ok = "successful" in _run(["bluetoothctl", "connect", BT_MAC], timeout=40).stdout
                    if ok or n % 3 == 1:
                        print("[call] bluetooth reconnect %s" % ("ok" if ok else "failed"))
        except Exception as e:
            print("[call] bluetooth keepalive error: %s" % e)
        time.sleep(every)


_BASE = os.path.dirname(os.path.abspath(__file__))
PEOPLE_FILE = os.path.join(_BASE, "people.json")
BLOCK_FILE = os.path.join(_BASE, "blocked_numbers.json")
SCAM = re.compile(r"warranty|social security|\birs\b|internal revenue|medicare|medicaid|gift card|"
                  r"press (one|1)\b|student loan|credit card|your account|suspended|arrest|"
                  r"final notice|not a sales|amazon|apple support|microsoft", re.I)


def who_is(number):
    """The people.json entry for this number, or None."""
    d = _digits(number)
    try:
        with open(PEOPLE_FILE) as f:
            for p in json.load(f).get("people", []):
                if d and any(_digits(n) == d for n in p.get("numbers", [])):
                    return p
    except Exception:
        pass
    return None


def _blocked():
    try:
        with open(BLOCK_FILE) as f:
            return set(json.load(f))
    except Exception:
        return set()


def _block(number):
    if _digits(number):
        with open(BLOCK_FILE, "w") as f:
            json.dump(sorted(_blocked() | {_digits(number)}), f)


def screen_call(number, person=None):
    """Answer for the admin: take a message, shut out spam. Never runs commands."""
    name = person["name"] if person else None
    opener = ("Hi %s, this is VORIS, Phillippi's assistant. He can not come to the phone right now. "
              "You can leave him a message." % name if name else
              "Hello, this is VORIS, Phillippi's assistant. Who is calling, and what is this about?")
    who = "%s (%s)" % (name, number) if name else (number or "a hidden number")
    note = None
    _mute_mic(True)
    try:
        ports = None
        for _ in range(30):
            ports = _call_ports()
            if ports:
                break
            time.sleep(0.5)
        if not ports:
            print("[call] screening: no call audio nodes")
            return
        say(opener, ports)
        wav = listen(ports, max_seconds=30, start_timeout=8)
        heard = transcribe(wav) if wav else ""
        print("[call] screening heard: %s" % heard)
        if not heard:
            say("I could not hear you. Goodbye.", ports)
            note = "Missed call from %s, silent or unclear." % who
        elif not person and SCAM.search(heard):
            say("Please remove this number from your list. Goodbye.", ports)
            _block(number)
            note = "Blocked a likely spam call from %s: %s" % (who, heard[:150])
        else:
            say("Thank you. I will pass that along. Goodbye.", ports)
            note = "Message from %s: %s" % (who, heard[:300])
    finally:
        _mute_mic(False)
        if call_state() == "ACTIVE":
            hangup()
    if note:
        try:
            from phone_comm import send_sms
            send_sms(note)
        except Exception as e:
            print("[call] could not text the admin: %s" % e)


def start_incoming_watch(respond, poll=1.0):
    """Background thread: answer calls from allowed numbers and talk."""
    allowed = _allowed_callers()
    if not allowed:
        print("[call] incoming: no allowed numbers set")
        return None

    def safe(text):
        try:
            return respond(text)
        except Exception as e:
            print("[call] respond failed: %s" % e)
            return "Sorry, something went wrong on my end."

    def loop():
        threading.Thread(target=_bt_keepalive, daemon=True).start()
        print("[call] watching for incoming calls")
        handled, tries = False, 0
        while True:
            try:
                _cf = os.path.join(_BASE, "call_now.txt")
                if os.path.exists(_cf):
                    _n, _nm, _g = (open(_cf).read().strip().split("|", 2) + ["", ""])[:3]
                    os.remove(_cf)
                    print("[call] outgoing to %s (%s)" % (_n, _nm))
                    call_person(_n, who_is(_n), *(_lesson(_nm) if _g.startswith("@lesson") else (safe, _g or "Hello, this is VORIS.")))
                    continue
                ringing, number = incoming_call()
                if not ringing:
                    handled, tries = False, 0
                elif not handled:
                    if not number and tries < 3:
                        tries += 1
                    else:
                        handled = True
                        person = who_is(number)
                        if _digits(number) in allowed or (person and person.get("role") == "admin"):
                            print("[call] incoming from %s, answering" % number)
                            ensure_bluetooth()
                            if answer_call():
                                time.sleep(0.5)
                                converse(safe, "Hello Phillippi, it is VORIS. What can I do for you?")
                            else:
                                print("[call] could not answer")
                        elif person and person.get("role") in ("family", "friend"):
                            print("[call] incoming from %s (%s, %s), answering" % (number, person["name"], person["role"]))
                            ensure_bluetooth()
                            if answer_call():
                                time.sleep(0.5)
                                _CALLER["p"] = person
                                try:
                                    converse(safe, _cheeky_greeting(person))
                                finally:
                                    _CALLER["p"] = None
                            else:
                                print("[call] could not answer")
                        elif _digits(number) and _digits(number) in _blocked():
                            print("[call] blocked number %s rejected" % number)
                            hangup()
                        else:
                            print("[call] incoming from %s (%s), screening" % (
                                number or "hidden", person["name"] if person else "unknown"))
                            ensure_bluetooth()
                            if answer_call():
                                time.sleep(0.5)
                                screen_call(number, person)
                            else:
                                print("[call] could not answer")
            except Exception as e:
                print("[call] incoming watcher error: %s" % e)
                time.sleep(3)
            time.sleep(poll)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    ok = call_admin_and_talk(
        lambda t: "You said: %s." % t,
        "Hello Phillippi, this is VORIS. Say something and I will repeat it back. "
        "Say goodbye when you are done.")
    print("finished, answered:", ok)
