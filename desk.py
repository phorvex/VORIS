"""desk.py - greets Phillippi once he has been at the desk a while, then listens for him through the camera mic.
The camera mic is switched on only for a listening window, never during a phone call, and no audio is kept."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import threading
import time
import wave

import numpy as np

PRES = "/tmp/cam_presence.json"
FLAG = "/tmp/voris_cam_mic_ok"
NOW = "/tmp/voris_desk_now"
SIT_SECS = int(os.getenv("VORIS_DESK_SECS", "60"))
MIN_HITS = int(os.getenv("VORIS_DESK_HITS", "15"))
AWAY_RESET = 600
CALL_STATES = {"DIALING", "ACTIVE", "RINGING", "CONNECTING", "PULLING", "HOLDING"}
JUNK = {"you", "thank you", "thanks for watching", "bye", "the", "uh", "um", "hmm", "okay"}


def log(m):
    print("[desk] %s" % m, flush=True)


def _ca():
    import call_audio
    return call_audio


def _pa(*a):
    return _ca()._run(["pactl", *a], timeout=10).stdout


def _in_call():
    try:
        return _ca().call_state() in CALL_STATES
    except Exception:
        return True


def _pres():
    try:
        d = json.load(open(PRES))
        return d if time.time() - d.get("t", 0) < 10 else None
    except Exception:
        return None


def _cam_card():
    for l in _pa("list", "short", "cards").splitlines():
        p = l.split()
        if len(p) > 1 and re.search("camera", p[1], re.I):
            return p[1]
    return None


def _cam_source():
    for l in _pa("list", "short", "sources").splitlines():
        p = l.split()
        if len(p) > 1 and re.search("camera", p[1], re.I) and not p[1].endswith(".monitor"):
            return p[1]
    return None


def mic_on():
    card = _cam_card()
    if not card:
        return None, ""
    prev = _pa("get-default-source").strip()
    open(FLAG, "w").close()
    _pa("set-card-profile", card, "input:mono-fallback")
    for _ in range(20):
        src = _cam_source()
        if src:
            time.sleep(0.25)
            return src, prev
        time.sleep(0.25)
    return None, prev


def mic_off(prev=""):
    card = _cam_card()
    if card:
        _pa("set-card-profile", card, "off")
    if prev and prev in _pa("list", "short", "sources"):
        _pa("set-default-source", prev)
    try:
        os.remove(FLAG)
    except OSError:
        pass


def _level(data):
    a = np.frombuffer(data[:len(data) // 2 * 2], dtype=np.int16).astype(np.float32)
    if not a.size:
        return 0.0
    a = a - float(np.mean(a))
    return float(np.sqrt(np.mean(a * a)))


class _Gate:
    """Decides, chunk by chunk, whether the room mic is hearing a voice. It looks only at the speech range (above 300 Hz, where fan hum and rumble are weak) and compares it with that range's own running noise floor, so steady fans do not hide a quiet voice. Falls back to the old loudness rule if scipy is missing or a file named vad_off exists in the VORIS folder."""

    def __init__(self):
        self.floor, self.b, self.n, self.cal, self.sos, self.zi = None, 0.0, 0, [], None, None
        try:
            if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vad_off")):
                return
            from scipy import signal
            self.signal = signal
            self.sos = signal.butter(4, 300, "highpass", fs=16000, output="sos")
            self.zi = signal.sosfilt_zi(self.sos) * 0.0
        except Exception:
            self.sos = None

    def feed(self, data):
        if self.sos is None:
            return
        try:
            a = np.frombuffer(data[:len(data) // 2 * 2], dtype=np.int16).astype(np.float32)
            if not a.size:
                self.b = 0.0
                return
            y, self.zi = self.signal.sosfilt(self.sos, a, zi=self.zi)
            self.b = float(np.sqrt(np.mean(y * y)))
        except Exception:
            self.sos = None
            return
        self.n += 1
        if self.floor is None:
            self.cal.append(self.b)
            if self.n >= 6:
                self.floor = max(20.0, float(min(self.cal)))
        elif not self.talking:
            self.floor = 0.92 * self.floor + 0.08 * min(self.b, self.floor * 1.6)

    talking = False

    def voice(self, lvl, thr, speaking):
        self.talking = speaking
        if self.sos is None or self.floor is None:
            return lvl > thr
        return self.b > max(120.0, self.floor * (1.3 if speaking else 1.6))


def _record(src, max_seconds=15, start_timeout=20, silence_end=1.0):
    """Record from the camera mic (raw pipe, no file buffering) until the speaker stops. Returns (wav path or None, room level)."""
    import select
    cmd = ["parec", "--device=" + src, "--rate=16000", "--channels=1", "--format=s16le"]
    p = subprocess.Popen(cmd, env=_ca().ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    fd = p.stdout.fileno()
    t0 = time.time()
    noise, thr, ambient, peak, total, t_cal, quiet = [], None, 0.0, 0.0, 0, 0.0, 250.0
    speaking, hits, t_speech, last_voice = False, 0, 0.0, 0.0
    pre, chunks = [], []
    gate = _Gate()
    try:
        while True:
            now = time.time()
            if STOP.is_set():
                break
            if now - t0 > start_timeout + max_seconds + 5:
                break
            r, _, _ = select.select([fd], [], [], 0.25)
            if not r:
                if p.poll() is not None:
                    break
                continue
            data = os.read(fd, 3200)
            if not data:
                break
            total += len(data)
            lvl = _level(data)
            peak = max(peak, lvl)
            gate.feed(data)
            if thr is None:
                noise.append(lvl)
                pre.append(data)
                if now - t0 >= 0.6:
                    ambient = float(min(noise))
                    thr = max(250.0, min(ambient * 2.5, 6000.0))
                    quiet = min(max(250.0, ambient * 1.5), thr * 0.7)
                    t_cal = now
                continue
            if speaking:
                chunks.append(data)
            else:
                pre.append(data)
                pre = pre[-14:]
            if gate.voice(lvl, quiet if speaking else thr, speaking):
                hits += 1
                last_voice = now
                if not speaking and hits >= 3:
                    speaking, t_speech = True, now
                    chunks = list(pre)
            elif not speaking and now - last_voice > 0.4:
                hits = 0
            if speaking and (now - last_voice > silence_end or now - t_speech > max_seconds):
                break
            if not speaking and now - t0 > start_timeout:
                break
            if int(now) % 5 == 0:
                try:
                    os.utime(FLAG, None)
                except OSError:
                    pass
    finally:
        p.terminate()
        try:
            err = p.stderr.read(300).decode("utf-8", "ignore").strip()
        except Exception:
            err = ""
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
    log("mic: room level %d, start %d, loudest %d, waited %.1fs for speech, spoke %.1fs%s" % (ambient, thr or 0, peak, (t_speech - t0) if speaking else time.time() - t0, (last_voice - t_speech) if speaking else 0, (", parec said: " + err) if err else ""))
    wav = None
    if speaking:
        try:
            body = b"".join(chunks)
            wav = "/tmp/voris_desk_%d.wav" % int(time.time() * 1000)
            with wave.open(wav, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(body[:len(body) // 2 * 2])
        except OSError:
            wav = None
    return wav, ambient


_WANT_LISTEN = [False]
_WARM = {"th": None, "res": None, "t": 0.0}
_WARMLOCK = threading.Lock()


def _prewarm_mic():
    """While she says the last sentence before listening, bring the camera mic up so there is no wait afterwards. Nothing is recorded; never during a call."""
    if _in_call() or STOP.is_set():
        return
    with _WARMLOCK:
        if _WARM["th"] is not None:
            return

        def work():
            try:
                res = mic_on()
            except Exception as e:
                log("mic warm-up failed: %s" % e)
                res = None
            _WARM["res"], _WARM["t"] = res, time.time()
        th = threading.Thread(target=work, daemon=True)
        _WARM["th"] = th
        th.start()


def _take_warm_mic():
    th = _WARM["th"]
    if th is None:
        return None
    th.join(4)
    res = _WARM["res"]
    _WARM["th"], _WARM["res"] = None, None
    if res and res[0] and time.time() - _WARM["t"] < 20 and not _in_call():
        return res
    if res:
        try:
            mic_off(res[1])
        except Exception:
            pass
    return None


def _cool_mic():
    """Session over: if the mic was warmed up and never used, switch it off again."""
    res = _take_warm_mic()
    if res:
        try:
            mic_off(res[1])
        except Exception:
            pass


def _hear(window=20):
    """Switch the camera mic on, wait for one utterance, switch it off. Returns text or None."""
    if _in_call():
        return None
    _set('listening')
    t_h = time.time()
    src, prev = _take_warm_mic() or mic_on()
    log("mic up %.1fs after she stopped talking" % (time.time() - t_h))
    wav = None
    try:
        if not src:
            log("camera mic did not come up")
            return None
        time.sleep(0.1)
        wav, amb = _record(src, start_timeout=window)
    finally:
        mic_off(prev)
    if not wav:
        return None
    t_t = time.time()
    text = (_ca().transcribe(wav, desk=True) or "").strip()
    log("transcribed in %.1fs" % (time.time() - t_t))
    clean = re.sub(r"[^a-z ]", "", text.lower()).strip()
    if len(clean) < 2 or clean in JUNK:
        return None
    log("heard: %s" % text)
    tx("heard", text)
    return text


STATE = ['idle']
STOP = threading.Event()


def _set(st):
    STATE[0] = st


STOPWORDS = {"stop", "stop it", "stop that", "stop talking", "shut up", "be quiet", "quiet", "cancel", "enough", "that is enough", "thats enough", "never mind", "nevermind", "wait", "hold on"}


def _is_stop(text):
    t = re.sub(r"[^a-z' ]", "", str(text or "").lower()).strip()
    t = re.sub(r"^(hey |ok |okay )?(voris|doris|boris)\s+", "", t)
    t = re.sub(r"\s+(please|voris)$", "", t).replace("'", "")
    return t in STOPWORDS


def _sentences(text):
    t = " ".join(str(text or "").split())
    out, cur = [], ""
    for p in re.split(r"(?<=[.!?])\s+", t):
        cur = (cur + " " + p).strip()
        if len(cur) >= 40:
            out.append(cur)
            cur = ""
    if cur:
        if out and len(cur) < 20:
            out[-1] += " " + cur
        else:
            out.append(cur)
    return out or [t]


def _halt_player(voice):
    """Ask the speaker player to stop at once. A player that does not know /stop is left alone; she then stops at the end of the sentence being played."""
    try:
        import http.client
        from urllib.parse import urlparse
        tok = voice._habibi_token()
        if not tok:
            return False
        for url in (voice.HABIBI_URL, "http://192.168.0.x:5055/play", "http://100.x.y.z:5055/play"):
            u = urlparse(url)
            try:
                c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=2)
                c.request("POST", "/stop", headers={"X-Token": tok})
                st = c.getresponse().status
                c.close()
                if st == 200:
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


async def _speak_chunks(voice, text):
    """Speak a sentence or two at a time (all made up front, played in order) so a stop can cut her off. Returns how many pieces were played."""
    import edge_tts
    parts = _sentences(voice.fix_pronunciation(text))
    paths = ["/tmp/voris_say_%d.mp3" % i for i in range(len(parts))]
    tasks = [asyncio.ensure_future(edge_tts.Communicate(s, voice.VOICE).save(p)) for s, p in zip(parts, paths)]
    played = 0
    try:
        for tk, p in zip(tasks, paths):
            if STOP.is_set():
                break
            try:
                await tk
            except Exception as e:
                log("speech piece failed: %s" % e)
                break
            if STOP.is_set():
                break
            th = threading.Thread(target=voice.play_on_habibi, args=(p,), daemon=True)
            th.start()
            played += 1
            if tk is tasks[-1] and _WANT_LISTEN[0]:
                _prewarm_mic()
            while th.is_alive():
                await asyncio.sleep(0.08)
                if STOP.is_set():
                    ok = await asyncio.get_running_loop().run_in_executor(None, _halt_player, voice)
                    log("speech cut off (%s)" % ("player stopped at once" if ok else "at the end of this sentence"))
                    while not ok and th.is_alive():
                        await asyncio.sleep(0.1)
                    break
    finally:
        for tk in tasks:
            if not tk.done():
                tk.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for p in paths:
            try:
                os.remove(p)
            except OSError:
                pass
    return played


def _say(text):
    import voice
    _set('speaking')
    tx("said", text)
    try:
        n = 0
        try:
            n = asyncio.run(_speak_chunks(voice, text))
        except Exception as e:
            log("chunked speech failed (%s), speaking it whole" % e)
        if not n and not STOP.is_set():
            asyncio.run(voice.speak_async(text))
    except Exception as e:
        log("could not speak: %s" % e)


def _say_typed(text):
    """Speak a typed-chat reply, then free her up again."""
    try:
        _say(text)
    finally:
        _set("idle")


_ANN = __import__("threading").Lock()


def announce(text):
    """Speak something she was not asked (a reminder) in her own voice. Waits for her to be free; False if it cannot be done now."""
    with _ANN:
        end = time.time() + 180
        while STATE[0] != 'idle' and time.time() < end:
            time.sleep(1)
        if STATE[0] != 'idle' or _in_call():
            return False
        STOP.clear()
        try:
            _say(_short(text))
        finally:
            _set('idle')
        return True


def _short(t):
    try:
        return _ca()._for_speech(t)
    except Exception:
        return (t or "")[:320]


def _greeting():
    h = time.localtime().tm_hour
    part = "morning" if h < 12 else ("afternoon" if h < 18 else "evening")
    return "Good %s, Phillippi. I'm here if you need anything." % part


def _named(t):
    return bool(re.search(r"\b(voris|vorus|doris|boris|morris|vauris)\b", t.lower()))


def _session(respond, force=False, quick=False):
    STOP.clear()
    try:
        if os.path.exists(NOW):
            os.remove(NOW)
    except OSError:
        pass
    try:
        _session_run(respond, force, quick)
    finally:
        _WANT_LISTEN[0] = False
        _cool_mic()
        _set('idle')


_DANGLE = set("is are was were the a an to of and or but for with in at my your about from by than because which whose what how why who when where".split())


def _is_fragment(text):
    """A half-heard sentence ("What is...", "Voice, lesson with.") must never be answered; she listens for the rest."""
    raw = (text or "").strip()
    if raw.endswith("...") or raw.endswith("\u2026"):
        return True
    words = re.findall(r"[a-z']+", raw.lower())
    return len(words) >= 2 and words[-1] in _DANGLE


def _session_run(respond, force, quick):
    _WANT_LISTEN[0] = True
    log("yes?" if quick else "greeting")
    _say("Yes?" if quick else _greeting())
    time.sleep(0.15)
    n = 0
    while n < 6:
        if STOP.is_set():
            log("stopped from the button")
            break
        d = _pres()
        if _in_call() or not (force or (d and d.get("present"))):
            break
        text = _hear(20 if n == 0 else 10)
        if STOP.is_set():
            log("stopped from the button")
            break
        if not text:
            log("no one spoke, ending the listening window")
            break
        n += 1
        if len(text.split()) > 30:
            log("ignored: too long, probably background audio")
            break
        if n > 1 and not _named(text) and not (quick and len(text.split()) <= 12):
            log("ignored: not addressed to her: %s" % text[:60])
            continue
        d = _pres()
        if not (force or (d and d.get("me"))):
            log("ignored speech: the camera does not recognise Phillippi right now")
            continue
        if _is_fragment(text):
            log("fragment, listening for the rest: %s" % text[:60])
            more = _hear(7)
            if STOP.is_set():
                log("stopped from the button")
                break
            if more:
                text = (text.rstrip(" .!?\u2026") + " " + more).strip()
                log("joined: %s" % text[:80])
            if not more or _is_fragment(text):
                _say("Sorry, I only caught part of that. Say it again?")
                continue
        t_a = time.time()
        _set('thinking')
        try:
            reply = ui_handle(text) or respond(text)
        except Exception as e:
            log("respond failed: %s" % e)
            reply = "Sorry, something went wrong on my end."
        t_b = time.time()
        if STOP.is_set():
            log("stopped from the button")
            break
        route_log(text, reply, t_b - t_a)
        _say(_short(reply or "Sorry, I did not catch that."))
        log("worked out the answer in %.1fs, spoke it in %.1fs" % (t_b - t_a, time.time() - t_b))
        force = False


def _loop(respond):
    greeted, away = False, None
    log("watching for Phillippi at the desk")
    while True:
        time.sleep(2)
        try:
            if os.path.exists(NOW):
                os.remove(NOW)
                PRIVACY[0] = 0.0
                if _in_call():
                    log("ignored a talk request: a call is active")
                    _set("idle")
                    continue
                _session(respond, force=True, quick=True)
                continue
            d = _pres()
            if not d:
                continue
            now = time.time()
            if not d.get("present"):
                away = away or now
                if now - away > AWAY_RESET:
                    greeted = False
                continue
            away = None
            if greeted or not d.get("me") or time.time() < PRIVACY[0] or STATE[0] != "idle":
                continue
            if d.get("me_secs", 0) >= SIT_SECS and d.get("me_hits", 0) >= MIN_HITS and not _in_call():
                greeted = True
                _session(respond)
        except Exception as e:
            log("error: %s" % e)


TALK_PORT = 8192
RESPOND = [None]
CHAT_LOCK = threading.Lock()
LISTEN_LOCK = threading.Lock()
TX = []
TXN = [0]
TXL = threading.Lock()


def tx(who, text):
    """Last lines of what she heard and said, kept in memory only (never written to disk), for the page."""
    try:
        t = " ".join(str(text or "").split())[:400]
        key = re.sub(r"[^a-z0-9]", "", t.lower())[:40]
        if not key:
            return
        now = time.time()
        with TXL:
            if who == "said":
                for it in TX[-6:]:
                    if it["who"] == "said" and now - it["t"] < 20 and (it["k"][:20] == key[:20] or it["k"].startswith(key) or key.startswith(it["k"])):
                        return
            TXN[0] += 1
            TX.append({"n": TXN[0], "who": who, "text": t, "t": now, "k": key})
            del TX[:-40]
    except Exception:
        pass


def _tx_json(path):
    try:
        since = int(path.split("since=")[1].split("&")[0])
    except Exception:
        since = -1
    with TXL:
        items = [x for x in TX if x["n"] > since] if since >= 0 else TX[-12:]
        out = [{"n": x["n"], "who": x["who"], "text": x["text"], "at": time.strftime("%H:%M:%S", time.localtime(x["t"]))} for x in items[-30:]]
        return {"n": TXN[0], "items": out}


LISTEN_INFO = {"hear": "nothing", "say": "quiet"}
TALK_PAGE = b"""<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>Voris</title>
<body style='margin:0;background:#0b0f14;color:#dfe8f0;font-family:sans-serif;display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh;gap:14px'>
<div style='display:flex;gap:10px;align-items:center;flex-wrap:wrap;justify-content:center'><button id="tb" style="font-size:1.1rem;padding:.6em 1.1em;border-radius:.7em;border:0;background:#2b7cff;color:#fff">Talk to Voris</button><button id="sb" style="font-size:1.1rem;padding:.6em 1.1em;border-radius:.7em;border:0;background:#c0392b;color:#fff">Stop listening</button><span id="ts" style="opacity:.85"></span></div>
<script>var D="",T={idle:'Her mic is off until you press Talk.',starting:'Waking her up...',speaking:'She is talking.',listening:'Listening - speak now.',thinking:'Working on it...'},tb=document.getElementById('tb'),sb=document.getElementById('sb'),ts=document.getElementById('ts');function vt(){fetch(D+'/state').then(function(r){return r.text()}).then(function(t){t=t.trim();tb.disabled=(t!='idle');sb.disabled=(t=='idle');tb.style.opacity=tb.disabled?0.45:1;sb.style.opacity=sb.disabled?0.45:1;ts.textContent=T[t]||t}).catch(function(){tb.disabled=true;sb.disabled=true;ts.textContent='Cannot reach her'})}tb.onclick=function(){tb.disabled=true;ts.textContent='Waking her up...';fetch(D+'/talk',{method:'POST'}).then(vt).catch(vt)};sb.onclick=function(){sb.disabled=true;fetch(D+'/stop',{method:'POST'}).then(vt).catch(vt)};setInterval(vt,800);vt();</script>"""


_EV = []
_EVN = [0]
_EVL = threading.Lock()
_COLORS = "cyan|blue|red|orange|gold|green|purple|pink|white"
_SHAPES = "house|bulb|sun|cloud|bolt|server|phone"


def ui(kind, **kw):
    with _EVL:
        _EVN[0] += 1
        e = {"n": _EVN[0], "kind": kind}
        e.update(kw)
        _EV.append(e)
        del _EV[:-60]


def _events(path):
    import urllib.parse as _up
    try:
        since = int((_up.parse_qs(_up.urlparse(path).query).get("since") or ["-1"])[0])
    except Exception:
        since = -1
    with _EVL:
        last = _EVN[0]
        evs = [] if since < 0 else [e for e in _EV if e["n"] > since]
    return {"last": last, "events": evs}


def _log_on():
    return os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "route_log_on"))


def route_log(heard, reply, secs):
    """Tuning log: TEXT ONLY, never audio. Off unless the file route_log_on exists. Keeps the last 500 lines."""
    if not _log_on():
        return
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "route_log.txt")
        one = lambda s, n: " ".join(str(s or "").split())[:n]
        line = "%s | %.1fs | heard: %s | answered: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), secs, one(heard, 200), one(reply, 200))
        with open(p, "a") as fh:
            fh.write(line)
        if os.path.getsize(p) > 90000:
            keep = open(p).read().splitlines()[-500:]
            open(p, "w").write("\n".join(keep) + "\n")
        os.chmod(p, 0o600)
    except Exception:
        pass


def _page():
    import os as _os
    try:
        with open(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "ui", "index.html"), "rb") as f:
            data = f.read()
        if _log_on():
            data = data.replace(b"Nothing is saved.", b"Routing log is ON: text only, never audio.")
        return data
    except Exception:
        return TALK_PAGE


def ui_handle(text):
    import re as _re
    t = (text or "").lower().strip().rstrip(".!?")
    m = _re.search(r"\b(show|open|pull up|bring up|hide|close|put away|get rid of)\b.*\b(camera|listen in|listening in|listen)\b", t)
    if m:
        want = m.group(1) in ("show", "open", "pull up", "bring up")
        which = "camera" if m.group(2) == "camera" else "listen"
        ui("show" if want else "hide", id=which)
        if which == "camera":
            return "Camera is up." if want else "Camera is away."
        return "Listening in." if want else "Listen-in is off."
    m = _re.search(r"\b(%s)\b" % _COLORS, t)
    if m and _re.search(r"\b(turn|go|change|switch|make)\b", t) and _re.search(r"\b(yourself|your|nanos?)\b", t):
        ui("color", value=m.group(1))
        return "Fine, %s it is." % m.group(1)
    m = _re.search(r"\b(?:form|become|turn into|make yourself)\b.*\b(%s)\b" % _SHAPES, t)
    if m:
        ui("form", value=m.group(1))
        return "Watch this."
    if _re.search(r"\b(back to normal|stop forming|go back to the orb|normal again)\b", t):
        ui("unform")
        return "Back to normal."
    return None


_PINFAIL = {}


def _pin_token(pin):
    import hashlib
    return hashlib.sha256(("voris-talk:" + pin).encode()).hexdigest()[:40]


def _lan_ip():
    import socket as _s
    try:
        s = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
        s.connect(("192.168.0.x", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def _ts_ip():
    r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=10)
    return r.stdout.split()[0] if r.returncode == 0 and r.stdout.split() else None


def _web():
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="text/html"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _trusted(self):
            import ipaddress as _ip
            try:
                a = _ip.ip_address(self.client_address[0])
                return a.is_loopback or a in _ip.ip_network("100.x.y.z/10")
            except Exception:
                return False

        def _authed(self):
            if self._trusted():
                return True
            pin = os.getenv("VORIS_PIN") or ""
            if not pin:
                return False
            have = [c.strip() for c in (self.headers.get("Cookie") or "").split(";")]
            return ("vpin=" + _pin_token(pin)) in have

        def _pin(self):
            import hmac
            a = self.client_address[0]
            now = time.time()
            fails = [t for t in _PINFAIL.get(a, []) if now - t < 600]
            if len(fails) >= 5:
                self._send(429, b"locked", "text/plain")
                return
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 64)
                got = self.rfile.read(n).decode("utf-8", "ignore").strip()
            except Exception:
                got = ""
            pin = os.getenv("VORIS_PIN") or ""
            if pin and hmac.compare_digest(got.encode(), pin.encode()):
                _PINFAIL.pop(a, None)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Set-Cookie", "vpin=%s; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict" % _pin_token(pin))
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
                log("pin accepted from %s" % a)
            else:
                fails.append(now)
                _PINFAIL[a] = fails
                log("pin refused from %s" % a)
                self._send(401, b"no", "text/plain")

        def _cam(self):
            import urllib.request as _ur
            p = self.path.split("?")[0][4:]
            if p not in ("/snap.jpg", "/status"):
                self._send(404, b"no", "text/plain")
                return
            try:
                host = os.getenv("VORIS_CAM_HOST", "100.x.y.z")
                port = os.getenv("VORIS_CAM_PORT", "8190")
                with _ur.urlopen("http://%s:%s%s" % (host, port, p), timeout=3) as r:
                    data = r.read()
                    ct = r.headers.get("Content-Type", "application/octet-stream")
                self._send(200, data, ct)
            except Exception:
                self._send(503, b"no picture", "text/plain")

        def do_GET(self):
            if not (self.path in ("/", "/index.html") or self._authed()):
                self._send(401, b"pin", "text/plain")
                return
            if self.path in ("/", "/index.html"):
                self._send(200, _page())
            elif self.path.split("?")[0] in ("/her.png", "/her_full.png"):
                try:
                    with open(__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "ui", self.path.split("?")[0][1:]), "rb") as f_:
                        self._send(200, f_.read(), "image/png")
                except OSError:
                    self._send(404, b"no picture", "text/plain")
            elif self.path == "/state":
                self._send(200, STATE[0].encode(), "text/plain")
            elif self.path.startswith("/cam/"):
                self._cam()
            elif self.path.startswith("/events"):
                self._send(200, json.dumps(_events(self.path)).encode(), "application/json")
            elif self.path.startswith("/transcript"):
                self._send(200, json.dumps(_tx_json(self.path)).encode(), "application/json")
            elif self.path == "/listen.json":
                self._send(200, json.dumps(LISTEN_INFO).encode(), "application/json")
            elif self.path.startswith("/listen.mp3"):
                self._listen()
            else:
                self._send(404, b"no")

        def do_POST(self):
            if self.path == "/pin":
                self._pin()
                return
            if not self._authed():
                self._send(401, b"pin", "text/plain")
                return
            if self.path == "/talk":
                if STATE[0] != "idle":
                    self._send(409, b"busy", "text/plain")
                    return
                _set("starting")
                open(NOW, "w").close()
                log("talk button pressed")
                self._send(200, b"ok", "text/plain")
            elif self.path == "/chat":
                self._chat()
            elif self.path == "/stop":
                if STATE[0] != "idle":
                    STOP.set()
                    log("stop button pressed")
                self._send(200, b"ok", "text/plain")
            else:
                self._send(404, b"no")

        def _chat(self):
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 600)
                text = self.rfile.read(n).decode("utf-8", "ignore").strip()
            except Exception:
                text = ""
            if not text:
                self._send(400, b"empty", "text/plain")
                return
            if _is_stop(text) and STATE[0] != "idle":
                STOP.set()
                log("stop typed")
                tx("typed", text)
                self._send(200, b"Okay, stopping.", "text/plain; charset=utf-8")
                return
            if STATE[0] != "idle" or _in_call() or not CHAT_LOCK.acquire(False):
                self._send(409, b"busy", "text/plain")
                return
            try:
                log("chat: %s" % text[:80])
                tx("typed", text)
                reply = ui_handle(text) or (RESPOND[0](text) if RESPOND[0] else None) or "Sorry, I did not catch that."
                _quiet = PRIVACY[0] > time.time()
                if _quiet:
                    tx("said", reply)
                self._send(200, str(reply)[:1500].encode("utf-8", "ignore"), "text/plain; charset=utf-8")
                if not _quiet:
                    STOP.clear()
                    _set("speaking")
                    __import__("threading").Thread(target=_say_typed, args=(_short(str(reply)),), daemon=True).start()
            except Exception as e:
                log("chat failed: %s" % e)
                self._send(500, b"error", "text/plain")
            finally:
                CHAT_LOCK.release()

        def _listen(self):
            """Live audio of the conversation: what she hears (the caller during a call, the camera mic during a listening window) mixed with her own voice. Read-only taps, nothing saved, never opens a mic."""
            import select

            def find(rx):
                for ln in _pa("list", "short", "sources").splitlines():
                    p = ln.split()
                    if len(p) > 1 and re.search(rx, p[1]):
                        return p[1]
                return None

            if time.time() < PRIVACY[0]:
                self._send(403, b"quiet mode", "text/plain")
                return
            if not LISTEN_LOCK.acquire(timeout=3):
                self._send(409, b"someone is already listening", "text/plain")
                return
            if time.time() < PRIVACY[0]:
                LISTEN_LOCK.release()
                self._send(403, b"quiet mode", "text/plain")
                return
            ff = None
            tap = {"ear": [None, None], "mouth": [None, None]}
            try:
                self.send_response(200)
                for k, v in (("Content-Type", "audio/mpeg"), ("Cache-Control", "no-store"), ("Access-Control-Allow-Origin", "*")):
                    self.send_header(k, v)
                self.end_headers()
                ff = subprocess.Popen(["nice", "-n", "10", "ffmpeg", "-loglevel", "error", "-fflags", "nobuffer", "-probesize", "32", "-analyzeduration", "0",
                                       "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", "-", "-b:a", "48k", "-f", "mp3", "-flush_packets", "1", "-"],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                dead = threading.Event()

                def pump():
                    try:
                        while not dead.is_set():
                            b = os.read(ff.stdout.fileno(), 4096)
                            if not b:
                                break
                            self.wfile.write(b)
                            self.wfile.flush()
                    except Exception:
                        pass
                    dead.set()

                threading.Thread(target=pump, daemon=True).start()
                log("listen-in started")
                BLK = 3200
                bufs = {"ear": bytearray(), "mouth": bytearray()}
                retry = {"ear": 0.0, "mouth": 0.0}
                nxt_pick, nxt_out = 0.0, time.time()
                while not dead.is_set() and time.time() >= PRIVACY[0]:
                    now = time.time()
                    if now >= nxt_pick:
                        nxt_pick = now + 1.0
                        want = {"ear": None, "mouth": None}
                        try:
                            if _in_call():
                                pp = _ca()._call_ports()
                                if pp:
                                    want["ear"] = find(r"^bluez_input\.") or pp[0]
                                    want["mouth"] = find(r"^bluez_output\..*\.monitor$")
                            else:
                                if STATE[0] == "listening":
                                    want["ear"] = _cam_source()
                                if STATE[0] == "speaking":
                                    want["mouth"] = find(r"^alsa_output\..*\.monitor$")
                        except Exception:
                            want = {"ear": None, "mouth": None}
                        for k in ("ear", "mouth"):
                            pr, src = tap[k]
                            if pr is not None and pr.poll() is not None:
                                pr = None
                                tap[k][0] = None
                            if want[k] != src or (want[k] and pr is None and now >= retry[k]):
                                if pr is not None:
                                    pr.kill()
                                    pr.wait(timeout=2)
                                tap[k] = [None, want[k]]
                                retry[k] = now + 3
                                bufs[k].clear()
                                if want[k]:
                                    tap[k][0] = subprocess.Popen(["parec", "--device=" + want[k], "--rate=16000", "--channels=1", "--format=s16le"],
                                                                 env=_ca().ENV, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                                if want[k] != src:
                                    log("listen-in %s source: %s" % (k, want[k] or "none"))
                        es, ms = tap["ear"][1] or "", tap["mouth"][1] or ""
                        LISTEN_INFO["hear"] = "the caller" if es.startswith("bluez_input") else ("the camera mic" if es else "nothing")
                        LISTEN_INFO["say"] = "her voice on" if ms else "quiet"
                    live = {k: tap[k][0] for k in ("ear", "mouth") if tap[k][0] is not None}
                    if live:
                        r, _, _ = select.select([p.stdout for p in live.values()], [], [], 0.03)
                        for k, p in live.items():
                            if p.stdout in r:
                                data = os.read(p.stdout.fileno(), 4096)
                                if data:
                                    bufs[k] += data
                                    if len(bufs[k]) > BLK * 6:
                                        del bufs[k][:len(bufs[k]) - BLK * 3]
                                else:
                                    tap[k][0] = None
                    else:
                        time.sleep(0.03)
                    if now >= nxt_out:
                        mix = np.zeros(BLK // 2, dtype=np.int32)
                        for k in ("ear", "mouth"):
                            chunk = bytes(bufs[k][:BLK])
                            del bufs[k][:len(chunk)]
                            if chunk:
                                chunk = chunk[:len(chunk) // 2 * 2]
                                mix[:len(chunk) // 2] += np.frombuffer(chunk, dtype=np.int16)
                        out = np.clip(mix, -32768, 32767).astype(np.int16).tobytes()
                        nxt_out += 0.1
                        if nxt_out < now - 0.5:
                            nxt_out = now
                        try:
                            ff.stdin.write(out)
                            ff.stdin.flush()
                        except Exception:
                            break
            finally:
                for k in tap:
                    try:
                        if tap[k][0] is not None:
                            tap[k][0].kill()
                    except Exception:
                        pass
                try:
                    if ff is not None:
                        ff.kill()
                except Exception:
                    pass
                LISTEN_INFO["hear"], LISTEN_INFO["say"] = "nothing", "quiet"
                LISTEN_LOCK.release()
                log("listen-in stopped")

        def log_message(self, *a):
            pass

    def _serve(ip):
        try:
            srv = http.server.ThreadingHTTPServer((ip, TALK_PORT), H)
        except OSError as e:
            log("talk page could not bind %s: %s" % (ip, e))
            return False
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        log("talk page on http://%s:%d" % (ip, TALK_PORT))
        return True

    bound = set()
    while True:
        want = []
        try:
            lan = os.getenv("VORIS_LAN_IP") or _lan_ip()
        except Exception:
            lan = None
        try:
            ts = os.getenv("VORIS_TALK_IP") or _ts_ip()
        except Exception:
            ts = None
        for ip in (lan, ts):
            if ip and ip not in want:
                want.append(ip)
        for ip in want:
            if ip not in bound and _serve(ip):
                bound.add(ip)
        time.sleep(30 if bound else 5)


GESTURES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gestures.json")
GESTURE_DEFAULT = {"Victory": "how is the house", "Thumb_Up": "what is the weather", "Thumb_Down": "what time is it", "ILoveYou": "what do you see",
                   "Middle_Finger": "@quiet", "Closed_Fist": "@quiet", "Shaka": "@texts", "Temple": "@stats", "Chin": ["what is the weather", "@news"], "Point": "@point"}
PRE = {
    "Middle_Finger": ["Right back at you, asshole. Fine, I'll shut up for an hour. Wave if you miss me.", "Real classy. Muting myself for an hour. Wave at me when you need something, dumbass.", "Oh, you're such a charmer. Quiet for an hour. Wave when you want me back."],
    "Closed_Fist": ["Okay, okay, I'll shut up for an hour. Wave at me to wake me sooner."],
    "Shaka": ["Fine, let me see who is blowing up your phone.", "Hang loose, my ass. Reading your texts."],
    "Temple": ["Big brain move. Here is how your server is doing.", "Checking the machine, nerd."],
    "Chin": ["Deep thinker, huh. Fine, here is the outside world.", "Stroking the beard again. Okay, weather and local news."],
    "Point": [""],
    "Victory": ["Peace, whatever. Checking the house."],
    "Thumb_Up": ["Thumbs up, how fancy. Weather."],
    "Thumb_Down": ["Thumbs down, ouch. Time check."],
    "ILoveYou": ["Rock on. Let me look around."],
}
PRIVACY = [0.0]


def _gesture_phrase(name):
    m = dict(GESTURE_DEFAULT)
    try:
        m.update(json.load(open(GESTURES_FILE)))
    except Exception:
        pass
    return m.get(name)


def _stats_text():
    import shutil, subprocess
    out = []
    try:
        l1 = open("/proc/loadavg").read().split()[0]
        out.append("CPU load is %s on %d cores" % (l1, os.cpu_count() or 1))
    except Exception:
        pass
    try:
        mi = {}
        for ln in open("/proc/meminfo"):
            k, v = ln.split(":")[0], int(ln.split(":")[1].split()[0])
            mi[k] = v
        out.append("memory is %d percent used" % round(100 * (1 - mi["MemAvailable"] / mi["MemTotal"])))
    except Exception:
        pass
    for pth, nm in (("/", "the system drive"), ("/DATA", "the data drive")):
        try:
            u = shutil.disk_usage(pth)
            out.append("%s is %d percent full" % (nm, round(100 * u.used / u.total)))
        except Exception:
            pass
    try:
        g = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4).stdout.strip().split("\n")[0].split(",")
        out.append("the graphics card is at %s degrees, %s percent busy, using %s of %s megabytes" % (g[0].strip(), g[3].strip(), g[1].strip(), g[2].strip()))
    except Exception:
        pass
    return (", ".join(out) + ".") if out else "I could not read the system stats."


LOCAL_NEWS_QUERY = "Lakeland Florida"
_NEWS = {"t": 0.0, "text": ""}


def _local_news(n=3):
    """Top local headlines from a Google News feed for LOCAL_NEWS_QUERY. Cached for 10 minutes."""
    import re, urllib.parse, urllib.request
    import xml.etree.ElementTree as ET
    if _NEWS["text"] and time.time() - _NEWS["t"] < 600:
        return _NEWS["text"]
    try:
        url = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q=" + urllib.parse.quote(LOCAL_NEWS_QUERY + " (site:lakelandledger.com OR site:wfla.com OR site:fox13news.com OR site:baynews9.com OR site:wtsp.com OR site:10tv.com OR site:wesh.com OR site:polkcountyfl.net) when:3d")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        root = ET.fromstring(urllib.request.urlopen(req, timeout=8).read())
        out, seen = [], set()
        for it in root.iter("item"):
            t = re.sub(r"\s+", " ", (it.findtext("title") or "")).strip()
            src = ""
            if " - " in t:
                t, src = t.rsplit(" - ", 1)
            k = t.lower()[:40]
            if not t or k in seen or re.search(r"\b(schedule|videos?|roster|scores?|tickets?|standings|photos?|live stream|how to watch|odds)\b", t, re.I):
                continue
            seen.add(k)
            out.append(t.rstrip(".") + (", from " + src if src else ""))
            if len(out) >= n:
                break
        if not out:
            return "I found no local news right now."
        _NEWS["t"], _NEWS["text"] = time.time(), "Local news for %s: %s." % (LOCAL_NEWS_QUERY.replace(" Florida", ""), ". Next, ".join(out))
        return _NEWS["text"]
    except Exception as e:
        log("local news failed: %s" % e)
        return "I couldn't pull local news just now."


def _hold_action(respond, name):
    import random
    act = _gesture_phrase(name)
    if not act:
        return
    pre = random.choice(PRE.get(name) or [""])
    _set("thinking")
    log("gesture %s: %s" % (name, act))

    def run():
        try:
            STOP.clear()
            if act == "@quiet":
                PRIVACY[0] = time.time() + 3600
                log("%s held: quiet for an hour" % name)
                _say(pre or "Okay, I'll stay quiet for an hour. Wave at me to wake me sooner.")
                return
            if act == "@stats":
                body = _stats_text()
            elif act == "@point":
                body = __import__("look").point()
            elif act == "@texts":
                try:
                    body = __import__("phone_comm").read_unread()
                except AttributeError:
                    body = "I can't read your texts yet. That part isn't built."
            else:
                body = " ".join((_local_news() if p == "@news" else _short(respond(p) or "Sorry, I did not catch that.")) for p in (act if isinstance(act, list) else [act]))
            _say((pre + " " + body).strip())
        except Exception as e:
            log("gesture action failed: %s" % e)
        finally:
            _set("idle")
    threading.Thread(target=run, daemon=True).start()


GEST = "/tmp/cam_gesture.json"


def _gesture_watch(respond):
    last = None
    while True:
        time.sleep(0.25)
        try:
            g = json.load(open(GEST))
        except Exception:
            continue
        if last is None:
            last = g.get("id")
            continue
        if g.get("id") == last:
            continue
        last = g.get("id")
        if time.time() - g.get("t", 0) > 3:
            continue
        ev = g.get("event")
        p = _pres() or {}
        if not p.get("me"):
            log("hand gesture %s ignored: the camera does not recognise Phillippi right now" % ev)
            continue
        if _in_call():
            log("hand gesture %s ignored: a call is active" % ev)
            continue
        if time.time() < PRIVACY[0]:
            if ev != "wave":
                continue
            PRIVACY[0] = 0.0
            log("privacy mode ended by a wave")
        if ev == "wave" and STATE[0] == "idle":
            _set("starting")
            open(NOW, "w").close()
            log("wave seen: opening the mic for one request")
        elif ev == "stop" and STATE[0] in ("speaking", "thinking"):
            STOP.set()
            log("open palm held: stopping")
        elif ev == "stop" and STATE[0] != "idle":
            log("open palm ignored while she is listening")
        elif ev and ev.startswith("hold:") and STATE[0] == "idle":
            _hold_action(respond, ev[5:])


def start(respond):
    RESPOND[0] = respond

    def _preload():
        try:
            _ca()._load_whisper()
        except Exception as e:
            log("whisper preload failed: %s" % e)
    threading.Thread(target=_preload, daemon=True).start()
    try:
        __import__("look").start()
    except Exception:
        pass
    threading.Thread(target=_gesture_watch, args=(respond,), daemon=True).start()
    threading.Thread(target=_web, daemon=True).start()
    threading.Thread(target=_loop, args=(respond,), daemon=True).start()
