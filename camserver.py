import json, math, os, threading, time

import cv2
import numpy as np
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cam

HOST = os.getenv("VORIS_CAM_HOST", "100.x.y.z")
PORT = int(os.getenv("VORIS_CAM_PORT", "8190"))
LATEST = {"jpg": None, "t": 0.0, "raw": None, "ann": None, "at": 0.0}
STATUS = {"text": "starting...", "faces": {}, "motion": [], "errors": {}, "t": 0, "objects": [], "objerr": ""}
LOCK = threading.Lock()
COL = {"mediapipe": (0, 255, 0), "opencv": (255, 160, 0), "dlib": (255, 255, 0), "obj": (255, 0, 255), "maybe": (170, 150, 255)}
YUNET_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "face_detection_yunet_2023mar.onnx")
OBJ_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "efficientdet_lite2.tflite")
PAGE = b'''<!doctype html><title>VORIS camera</title><body style="margin:0;background:#111;color:#ddd;font-family:sans-serif"><div style="max-width:960px;margin:auto"><img id="v" src="/snap.jpg" style="width:100%;display:block"><div style="padding:8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap"><button id="tb" style="font-size:1.1rem;padding:.6em 1.1em;border-radius:.7em;border:0;background:#2b7cff;color:#fff">Talk to Voris</button><button id="sb" style="font-size:1.1rem;padding:.6em 1.1em;border-radius:.7em;border:0;background:#c0392b;color:#fff">Stop listening</button><span id="ts" style="opacity:.85"></span></div><div style="padding:8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap"><button id="lb" style="font-size:1.1rem;padding:.6em 1.1em;border-radius:.7em;border:0;background:#27ae60;color:#fff">Listen in</button><span id="ls" style="opacity:.85"></span></div><div style="padding:0 8px 8px"><div id="cl" style="height:160px;overflow:auto;background:#1a1f26;border-radius:.5em;padding:8px;font-size:15px"></div><div style="display:flex;gap:8px;margin-top:6px"><input id="ci" placeholder="Type to Voris" style="flex:1;font-size:1rem;padding:.5em;border-radius:.5em;border:0"><button id="cb" style="font-size:1rem;padding:.5em 1em;border-radius:.5em;border:0;background:#2b7cff;color:#fff">Send</button></div></div><label style="display:block;padding:8px"><input type="checkbox" id="o" checked> show what VORIS detects</label><pre id="s" style="padding:8px;font-size:15px;white-space:pre-wrap">loading...</pre></div><script>var o=document.getElementById("o"),v=document.getElementById("v");function tick(){var im=new Image();im.onload=function(){v.src=im.src;setTimeout(tick,100)};im.onerror=function(){setTimeout(tick,1000)};im.src=(o.checked?"/snap.jpg":"/raw.jpg")+"?"+Date.now()}tick();function u(){fetch("/status").then(function(r){return r.json()}).then(function(d){document.getElementById("s").textContent=d.text}).catch(function(){})}setInterval(u,1000);u();var D="http://"+location.hostname+":8192",T={idle:'Her mic is off until you press Talk.',starting:'Waking her up...',speaking:'She is talking.',listening:'Listening - speak now.',thinking:'Working on it...'},tb=document.getElementById('tb'),sb=document.getElementById('sb'),ts=document.getElementById('ts');function vt(){fetch(D+'/state').then(function(r){return r.text()}).then(function(t){t=t.trim();tb.disabled=(t!='idle');sb.disabled=(t=='idle');tb.style.opacity=tb.disabled?0.45:1;sb.style.opacity=sb.disabled?0.45:1;ts.textContent=T[t]||t}).catch(function(){tb.disabled=true;sb.disabled=true;ts.textContent='Cannot reach her'})}tb.onclick=function(){tb.disabled=true;ts.textContent='Waking her up...';fetch(D+'/talk',{method:'POST'}).then(vt).catch(vt)};sb.onclick=function(){sb.disabled=true;fetch(D+'/stop',{method:'POST'}).then(vt).catch(vt)};setInterval(vt,800);vt();var au=new Audio(),lb=document.getElementById('lb'),ls=document.getElementById('ls'),on=false;lb.onclick=function(){if(on){on=false;au.pause();au.removeAttribute('src');lb.textContent='Listen in';ls.textContent=''}else{on=true;au.src=D+'/listen.mp3?'+Date.now();au.play().catch(function(){});lb.textContent='Stop listening in';ls.textContent='Live.'}};setInterval(function(){if(!on)return;fetch(D+'/listen.json').then(function(r){return r.json()}).then(function(j){ls.textContent='Live. Hearing: '+j.hear+'. Her voice: '+j.say+'.'}).catch(function(){})},1000);au.onerror=function(){if(on){on=false;lb.textContent='Listen in';ls.textContent='Not available right now (quiet mode, or someone else is listening).'}};var ci=document.getElementById('ci'),cl=document.getElementById('cl');function ad(w,t){var e=document.createElement('div');e.textContent=w+': '+t;e.style.padding='2px 0';cl.appendChild(e);cl.scrollTop=cl.scrollHeight}function cs(){var t=ci.value.trim();if(!t)return;ci.value='';ad('You',t);fetch(D+'/chat',{method:'POST',body:t}).then(function(r){return r.text().then(function(x){ad('Voris',r.ok?x:'Busy right now, try again in a moment.')})}).catch(function(){ad('Voris','Cannot reach her.')})}document.getElementById('cb').onclick=cs;ci.onkeydown=function(e){if(e.key=='Enter')cs()};</script></body>'''


def _rot(f):
    if cam.ROT == 180:
        return cv2.rotate(f, cv2.ROTATE_180)
    if cam.ROT == 90:
        return cv2.rotate(f, cv2.ROTATE_90_CLOCKWISE)
    if cam.ROT == 270:
        return cv2.rotate(f, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return f


def _label(a, x, y, text, col):
    (tw, th), _b = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
    y0 = max(th + 6, y)
    cv2.rectangle(a, (x, y0 - th - 6), (x + tw + 6, y0 + 2), (0, 0, 0), -1)
    cv2.putText(a, text, (x + 3, y0 - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.6, col, 2)


def _draw(a, faces, motion, objs=()):
    shown = [list(b) for b in faces.get("dlib", [])]
    for name in ("opencv", "mediapipe"):
        for b in faces.get(name, []):
            x, y, bw, bh = b[:4]
            if any(abs((x + bw / 2) - (s[0] + s[2] / 2)) < max(bw, s[2]) * 0.5 and abs((y + bh / 2) - (s[1] + s[3] / 2)) < max(bh, s[3]) * 0.5 for s in shown):
                continue
            shown.append(list(b[:5]))
    for b in shown:
        x, y, bw, bh = b[:4]
        lab = b[5] if len(b) > 5 else None
        known = bool(lab) and not lab.startswith("unknown")
        col = (0, 255, 0) if known else (0, 215, 255)
        cv2.rectangle(a, (x, y), (x + bw, y + bh), col, 2)
        _label(a, x, y - 4, (lab.split(" ")[0] if known else "unknown face") if lab else "face", col)
    for (x, y, bw, bh, nm, sc) in objs:
        if sc < 0.5:
            continue
        col = COL["obj"]
        cv2.rectangle(a, (x, y), (x + bw, y + bh), col, 1)
        _label(a, x, y + bh - 2, "%s %.2f" % (nm, sc), col)
    for (x, y, bw, bh) in motion:
        cv2.rectangle(a, (x, y), (x + bw, y + bh), (0, 140, 255), 1)


_BONES = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17)]
_PALM = {(0, 5), (5, 9), (9, 13), (13, 17), (0, 17)}
_FCOL = [(0, 165, 255), (0, 255, 0), (255, 200, 0), (255, 0, 255), (0, 255, 255)]


def _draw_hands(a, hl):
    for h in hl:
        pts = h["pts"]
        if len(pts) < 21:
            continue
        for (i, j) in _BONES:
            col = (200, 200, 200) if (i, j) in _PALM else _FCOL[(j - 1) // 4]
            cv2.line(a, pts[i], pts[j], col, 2)
        for k, p in enumerate(pts):
            cv2.circle(a, p, 4 if k in (4, 8, 12, 16, 20) else 3, _FCOL[(k - 1) // 4] if k else (255, 255, 255), -1)
        top = min(pts, key=lambda p: p[1])
        txt = str(h.get("g") or "hand").replace("_", " ")
        (tw, th), _b = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        x0, y0 = max(0, top[0] - tw // 2), max(th + 8, top[1] - 10)
        cv2.rectangle(a, (x0, y0 - th - 6), (x0 + tw + 6, y0 + 2), (0, 0, 0), -1)
        cv2.putText(a, txt, (x0 + 3, y0 - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)


def capture():
    while True:
        cam._apply()
        c = cv2.VideoCapture(cam.DEV)
        try:
            c.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            c.set(cv2.CAP_PROP_FPS, 30)
            fc = int(c.get(cv2.CAP_PROP_FOURCC))
            print("[cam] camera opened: %dx%d %s %.0f fps asked" % (c.get(cv2.CAP_PROP_FRAME_WIDTH), c.get(cv2.CAP_PROP_FRAME_HEIGHT), "".join(chr((fc >> 8 * i) & 255) for i in range(4)), c.get(cv2.CAP_PROP_FPS)), flush=True)
        except Exception:
            pass
        try:
            c.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        fails = 0
        nxt = 0.0
        n = 0
        g = 0
        t0 = time.time()
        gt0 = t0
        while c.isOpened() and fails < 60:
            if not c.grab():
                fails += 1
                time.sleep(0.05)
                continue
            fails = 0
            now = time.time()
            g += 1
            if now - gt0 >= 2.0:
                LATEST["grab"] = g / (now - gt0)
                g = 0
                gt0 = now
            if now < nxt:
                continue
            nxt = now + 0.1
            ok, f = c.retrieve()
            if not ok:
                continue
            f = _rot(f)
            ok, j = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 70])
            if not ok:
                continue
            b = j.tobytes()
            with LOCK:
                faces, motion, objs = STATUS["faces"], STATUS["motion"], STATUS["objects"]
            a = f.copy()
            _draw(a, faces, motion, objs)
            with LOCK:
                hl = STATUS.get("handlm")
            if hl and now - hl["t"] <= 0.6:
                _draw_hands(a, hl["h"])
            ok2, j2 = cv2.imencode(".jpg", a, [cv2.IMWRITE_JPEG_QUALITY, 70])
            with LOCK:
                LATEST["jpg"] = b
                LATEST["raw"] = f
                LATEST["t"] = now
                if ok2:
                    LATEST["ann"] = j2.tobytes()
                    LATEST["at"] = now
            n += 1
            if now - t0 >= 2.0:
                LATEST["fps"] = n / (now - t0)
                n = 0
                t0 = now
            try:
                with open("/tmp/cam_latest.tmp", "wb") as fh:
                    fh.write(b)
                os.chmod("/tmp/cam_latest.tmp", 0o600)
                os.replace("/tmp/cam_latest.tmp", "/tmp/cam_latest.jpg")
            except Exception:
                pass
        c.release()
        print("[cam] camera lost, retrying in 5s", flush=True)
        time.sleep(5)


FACES_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "faces.json")
FACES_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "faces.log")
_KN = {"m": 0.0, "d": {}}


def _known():
    try:
        m = os.path.getmtime(FACES_DB)
    except OSError:
        _KN["d"] = {}
        return _KN["d"]
    if m != _KN["m"]:
        try:
            _KN["d"] = {k: np.array(v, dtype=np.float64) for k, v in json.load(open(FACES_DB)).get("people", {}).items() if v}
            _KN["m"] = m
        except Exception:
            _KN["d"] = {}
    return _KN["d"]


def _who(enc, known):
    best, bd = "unknown", 1e9
    for name, arr in known.items():
        d = float(np.linalg.norm(arr - enc, axis=1).min())
        if d < bd:
            best, bd = name, d
    return (best if bd < 0.5 else "unknown"), bd, best


def _log_seen(names):
    try:
        with open(FACES_LOG, "a") as fh:
            fh.write("%s seen: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), ", ".join(sorted(names)) or "nobody"))
        os.chmod(FACES_LOG, 0o600)
    except Exception:
        pass


PRES_FILE = "/tmp/cam_presence.json"
OWNER = os.environ.get("VORIS_OWNER", "Phillippi")
_PR = {"seen": 0.0, "since": 0.0, "hits": [], "me_since": 0.0, "n": 0, "w": 0.0}


def _presence(strong, anyone):
    now = time.time()
    p = _PR
    if anyone:
        if now - p["seen"] > 15:
            p["since"] = now
            p["hits"] = []
            p["me_since"] = 0.0
            p["n"] = 0
        p["seen"] = now
    if OWNER in strong and (not p["hits"] or now - p["hits"][-1] >= 1.0):
        p["hits"].append(now)
        if p["me_since"]:
            p["n"] += 1
    p["hits"] = [t for t in p["hits"] if now - t <= 30]
    here = now - p["seen"] <= 15
    me = here and len(p["hits"]) >= 6
    if me:
        if not p["me_since"]:
            p["me_since"] = now
            p["n"] = len(p["hits"])
    else:
        p["me_since"] = 0.0
        p["n"] = 0
    if now - p["w"] >= 1.0:
        p["w"] = now
        d = {"t": round(now, 1), "present": here, "present_secs": int(now - p["since"]) if here else 0, "me": me, "me_secs": int(now - p["me_since"]) if me else 0, "me_hits": p["n"] if me else 0, "known": sorted(strong)}
        try:
            tmp = PRES_FILE + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(d, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, PRES_FILE)
        except Exception:
            pass


def _vision():
    errs0 = {}
    mpd = fr = None
    try:
        import mediapipe as mp
        mpd = mp.solutions.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.4)
    except Exception as e:
        errs0["mediapipe"] = "unavailable: %s" % str(e)[:60]
    try:
        import face_recognition as fr
    except Exception as e:
        fr = None
        errs0["dlib"] = "unavailable: %s" % str(e)[:60]
    yn = None
    try:
        yn = cv2.FaceDetectorYN.create(YUNET_MODEL, "", (320, 320), 0.7, 0.3, 30)
    except Exception as e:
        errs0["opencv"] = "unavailable: %s" % str(e)[:60]
    prev = None
    last = 0.0
    last_id = 0.0
    ids = []
    seen = None
    while True:
        time.sleep(0.15)
        with LOCK:
            f, t = LATEST["raw"], LATEST["t"]
        if f is None or t == last:
            continue
        last = t
        h, w = f.shape[:2]
        errs = dict(errs0)
        faces = {}
        rgb = cv2.cvtColor(f, cv2.COLOR_BGR2RGB)
        gray = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
        _tm = {}
        _tp = _t = time.perf_counter()
        if mpd is not None:
            try:
                r = mpd.process(rgb)
                faces["mediapipe"] = [[int(d.location_data.relative_bounding_box.xmin * w), int(d.location_data.relative_bounding_box.ymin * h), int(d.location_data.relative_bounding_box.width * w), int(d.location_data.relative_bounding_box.height * h), round(d.score[0], 2)] for d in (r.detections or [])]
            except Exception as e:
                errs["mediapipe"] = str(e)[:70]
        _tm["mediapipe"] = round((time.perf_counter() - _t) * 1000)
        _t = time.perf_counter()
        if yn is not None:
            try:
                yn.setInputSize((w, h))
                _ok, yr = yn.detect(f)
                faces["opencv"] = []
                for r in (yr if yr is not None else []):
                    x0, y0 = max(0, int(r[0])), max(0, int(r[1]))
                    x1, y1 = min(w, int(r[0] + r[2])), min(h, int(r[1] + r[3]))
                    if x1 - x0 >= 12 and y1 - y0 >= 12:
                        faces["opencv"].append([x0, y0, x1 - x0, y1 - y0, round(float(r[14]), 2)])
            except Exception as e:
                errs["opencv"] = str(e)[:70]
        _tm["opencv"] = round((time.perf_counter() - _t) * 1000)
        _t = time.perf_counter()
        if fr is not None:
            try:
                faces["dlib"] = [[l * 2, tp * 2, (rt - l) * 2, (bt - tp) * 2, 1.0] for (tp, rt, bt, l) in fr.face_locations(cv2.resize(rgb, (w // 2, h // 2)))]
            except Exception as e:
                errs["dlib"] = str(e)[:70]
            try:
                known = _known()
                boxes = faces.setdefault("dlib", [])
                cands = [(rgb, (y, x + bw, y + bh, x)) for (x, y, bw, bh, _s) in boxes]
                with LOCK:
                    pl = [o for o in STATUS["objects"] if o[4] == "person" and o[5] >= 0.3]
                for (ox, oy, ow, oh, _n, _sc) in pl:
                    if any(ox <= bx + bw_ / 2 <= ox + ow and oy <= by + bh_ / 2 <= oy + oh for (bx, by, bw_, bh_) in [b[:4] for b in boxes]):
                        continue
                    cx0, cy0 = max(0, ox - ow // 10), max(0, oy)
                    cx1, cy1 = min(w, ox + ow + ow // 10), min(h, oy + min(oh, max(int(oh * 0.4), ow)))
                    if cx1 - cx0 < 30 or cy1 - cy0 < 30:
                        continue
                    k = min(4.0, max(1.0, 360.0 / (cx1 - cx0)))
                    cr = cv2.resize(rgb[cy0:cy1, cx0:cx1], None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
                    lab = cv2.cvtColor(cr, cv2.COLOR_RGB2LAB)
                    lab[:, :, 0] = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4)).apply(lab[:, :, 0])
                    cr = np.ascontiguousarray(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB))
                    for (tp, rt, bt, l) in fr.face_locations(cr):
                        boxes.append([int(cx0 + l / k), int(cy0 + tp / k), int((rt - l) / k), int((bt - tp) / k), 1.0])
                        cands.append((cr, (tp, rt, bt, l)))
                for (x, y, bw, bh, _s) in faces.get("opencv", []):
                    if any(bx <= x + bw / 2 <= bx + bw_ and by <= y + bh / 2 <= by + bh_ for (bx, by, bw_, bh_) in [b[:4] for b in boxes]):
                        continue
                    pad = int(max(bw, bh) * 0.35)
                    cx0, cy0, cx1, cy1 = max(0, x - pad), max(0, y - pad), min(w, x + bw + pad), min(h, y + bh + pad)
                    if cx1 - cx0 < 24 or cy1 - cy0 < 24:
                        continue
                    k = min(5.0, max(1.0, 200.0 / max(cx1 - cx0, cy1 - cy0)))
                    cr = cv2.resize(rgb[cy0:cy1, cx0:cx1], None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
                    lab = cv2.cvtColor(cr, cv2.COLOR_RGB2LAB)
                    lab[:, :, 0] = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4)).apply(lab[:, :, 0])
                    cr = np.ascontiguousarray(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB))
                    ch, cw = cr.shape[:2]
                    loc = (max(0, int((y - cy0) * k)), min(cw - 1, int((x + bw - cx0) * k)), min(ch - 1, int((y + bh - cy0) * k)), max(0, int((x - cx0) * k)))
                    boxes.append([x, y, bw, bh, 1.0])
                    cands.append((cr, loc))
                if cands and known:
                    if time.time() - last_id >= 0.6 or len(ids) != len(boxes):
                        last_id = time.time()
                        ids = [_who(fr.face_encodings(im, [lc])[0], known) for (im, lc) in cands]
                    if len(ids) == len(boxes):
                        for b, (nm, dd, nr) in zip(boxes, ids):
                            b.append("%s %.2f" % (nm, dd) if nm != "unknown" else "unknown ~%s %.2f" % (nr, dd))
                else:
                    ids = []
                names = {nm for nm, _d, _n in ids if nm != "unknown"}
                state = (frozenset(names), len(ids) - len(names))
                if state != seen:
                    if seen is not None:
                        _log_seen(names | ({"%d unknown" % (len(ids) - len(names))} if len(ids) > len(names) else set()))
                    seen = state
            except Exception as e:
                errs["identity"] = str(e)[:70]
        _tm["dlib+identify"] = round((time.perf_counter() - _t) * 1000)
        try:
            with LOCK:
                pp = any(o[4] == "person" and o[5] >= 0.3 for o in STATUS["objects"])
            _presence({nm for nm, dd, _n in ids if nm != "unknown" and dd < 0.45}, bool(faces.get("dlib") or faces.get("mediapipe") or faces.get("opencv") or pp))
        except Exception as e:
            errs["presence"] = str(e)[:70]
        motion = []
        lighting = False
        g = cv2.GaussianBlur(gray, (21, 21), 0)
        if prev is not None:
            th = cv2.dilate(cv2.threshold(cv2.absdiff(prev, g), 25, 255, cv2.THRESH_BINARY)[1], None, iterations=2)
            if th.mean() / 255.0 > 0.6:
                lighting = True
            else:
                for c in cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
                    if cv2.contourArea(c) > 1500:
                        x, y, bw, bh = cv2.boundingRect(c)
                        motion.append([x, y, bw, bh])
        prev = g
        counts = ", ".join("%s %d" % (k, len(v)) for k, v in faces.items()) or "no detectors running"
        anyface = any(len(v) for v in faces.values())
        with LOCK:
            ol, oe = list(STATUS["objects"]), STATUS["objerr"]
        kn = _known()
        whotxt = "nobody enrolled yet" if not kn else (", ".join("unknown face (closest %s %.2f)" % (r, d) if n == "unknown" else "%s (distance %.2f)" % (n, d) for n, d, r in ids) if ids else "nobody in view")
        sure = ["%s %.2f" % (o[4], o[5]) for o in ol if o[5] >= 0.35]
        maybe = ["%s %.2f" % (o[4], o[5]) for o in ol if o[5] < 0.35]
        otxt = (", ".join(sure) or "none recognised") + (("  |  maybe: " + ", ".join(maybe)) if maybe else "") if not oe else "detector problem: " + oe
        txt = "Faces found: %s\nPerson in view: %s\nMotion: %s\nObjects: %s\nWho: %s" % (counts, "yes" if anyface or len(motion) or any(o[4] == "person" and o[5] >= 0.35 for o in ol) else "no", "lighting change" if lighting else ("%d moving region(s)" % len(motion) if motion else "none"), otxt, whotxt)
        with LOCK:
            hs, he = STATUS.get("hands"), STATUS.get("handerr")
        txt += "\nHands: " + (("problem: " + he) if he else (", ".join("%s %.2f" % (h["g"], h["s"]) for h in hs) if hs else "none in view"))
        if errs:
            txt += "\nDetector problems: " + "; ".join("%s: %s" % kv for kv in errs.items())
        _tm["whole pass"] = round((time.perf_counter() - _tp) * 1000)
        txt += "\nPicture: about %d frames/second (camera delivers %d/s)" % (int(LATEST.get("fps", 0)), int(LATEST.get("grab", 0)))
        txt += "\nSpeed in ms: " + ", ".join("%s %d" % kv for kv in _tm.items())
        with LOCK:
            STATUS.update({"text": txt, "faces": faces, "motion": motion, "errors": errs, "t": int(time.time())})


def _objects():
    import mediapipe as mp
    from mediapipe.tasks import python as mpt
    from mediapipe.tasks.python import vision as mpv
    det = mpv.ObjectDetector.create_from_options(mpv.ObjectDetectorOptions(base_options=mpt.BaseOptions(model_asset_path=OBJ_MODEL), score_threshold=0.15, max_results=15))
    last = 0.0
    while True:
        time.sleep(0.3)
        with LOCK:
            f, t = LATEST["raw"], LATEST["t"]
        if f is None or t == last:
            continue
        last = t
        r = det.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB))))
        out = []
        for d in r.detections:
            bb = d.bounding_box
            out.append([int(bb.origin_x), int(bb.origin_y), int(bb.width), int(bb.height), d.categories[0].category_name, round(float(d.categories[0].score), 2)])
        with LOCK:
            STATUS["objects"] = out
            STATUS["objerr"] = ""


def objects():
    while True:
        try:
            _objects()
        except Exception as e:
            with LOCK:
                STATUS["objects"] = []
                STATUS["objerr"] = str(e)[:70]
            print("[cam] objects restarted: %s" % e, flush=True)
            time.sleep(10)


def vision():
    while True:
        try:
            _vision()
        except Exception as e:
            print("[cam] vision restarted: %s" % e, flush=True)
            time.sleep(5)


HAND_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "gesture_recognizer.task")
GEST_FILE = "/tmp/cam_gesture.json"
_HS = {"h": [], "palm": 0.0, "palm_last": 0.0, "palm_x": [], "fired_w": 0.0, "fired_s": 0.0, "id": 0}
_WAVE_OK = (None, "none", "None", "Open_Palm")


def _hand_event(now, name, x):
    """Feed one sample of the main hand (gesture name or None, wrist x 0..1). Returns "wave", "stop" or None."""
    s = _HS
    if name is None:
        if now - s["palm_last"] > 0.5:
            s["palm"] = 0.0
            s["palm_x"] = []
        s["h"] = [v for v in s["h"] if now - v[0] <= 2.0]
        return None
    s["h"].append((now, x, name))
    s["h"] = [v for v in s["h"] if now - v[0] <= 2.0]
    if name == "Open_Palm":
        if not s["palm"] or now - s["palm_last"] > 0.5:
            s["palm"], s["palm_x"] = now, []
        s["palm_last"] = now
        s["palm_x"].append(x)
        if max(s["palm_x"]) - min(s["palm_x"]) > 0.08:
            s["palm"], s["palm_x"] = now, [x]
        if now - s["palm"] >= 1.2 and now - s["fired_s"] > 3.0:
            s["fired_s"] = now
            return "stop"
    else:
        s["palm"] = 0.0
        s["palm_x"] = []
    hs = s["h"]
    if len(hs) >= 6 and now - s["fired_w"] > 4.0 and hs[-1][0] - hs[0][0] >= 1.0:
        if sum(1 for v in hs if v[2] in _WAVE_OK) >= 0.7 * len(hs):
            xs = [v[1] for v in hs]
            travel = sum(abs(b - a) for a, b in zip(xs, xs[1:]))
            if max(xs) - min(xs) >= 0.06 and travel >= 0.25:
                dirn, ext, rev = 0, xs[0], 0
                for v in xs[1:]:
                    if dirn == 0:
                        if abs(v - ext) > 0.03:
                            dirn, ext = (1 if v > ext else -1), v
                    elif dirn == 1:
                        if v > ext:
                            ext = v
                        elif ext - v > 0.03:
                            dirn, ext, rev = -1, v, rev + 1
                    else:
                        if v < ext:
                            ext = v
                        elif v - ext > 0.03:
                            dirn, ext, rev = 1, v, rev + 1
                if rev >= 3:
                    s["fired_w"] = now
                    s["h"] = []
                    return "wave"
    return None


_HOLD = {"Victory": 1.2, "Thumb_Up": 1.2, "Thumb_Down": 1.2, "ILoveYou": 1.2, "Closed_Fist": 2.0, "Middle_Finger": 1.0, "Shaka": 1.0, "Temple": 1.0, "Chin": 1.2, "Point": 1.5}


def _d(lm, i, j, fw, fh):
    return math.hypot((lm[i].x - lm[j].x) * fw, (lm[i].y - lm[j].y) * fh)


def _pose(lm, fw, fh):
    """Which fingers are out. Returns Middle_Finger, Shaka, Point, Gun or None. Rotation does not matter."""
    ex = [_d(lm, t, 0, fw, fh) > _d(lm, p, 0, fw, fh) * 1.15 for t, p in ((8, 6), (12, 10), (16, 14), (20, 18))]
    ix, md, rg, pk = ex
    th = _d(lm, 4, 17, fw, fh) > _d(lm, 5, 17, fw, fh) * 1.35
    if md and not ix and not rg and not pk:
        return "Middle_Finger"
    if th and pk and not ix and not md and not rg:
        return "Shaka"
    if ix and not md and not rg and not pk:
        return "Gun" if th else "Point"
    return None


def _region(lm, fw, fh, boxes):
    """Where the fingertip is relative to a face: Temple (side of the head) or Chin (lower face, beard)."""
    tx, ty = lm[8].x * fw, lm[8].y * fh
    for b in boxes:
        x, y, bw, bh = b[:4]
        if y - 0.1 * bh <= ty <= y + 0.6 * bh and (abs(tx - x) <= 0.3 * bw or abs(tx - (x + bw)) <= 0.3 * bw):
            return "Temple"
        if y + 0.62 * bh <= ty <= y + 1.5 * bh and x + 0.05 * bw <= tx <= x + 0.95 * bw:
            return "Chin"
    return None
_HD = {}


def _hold_event(now, name, x):
    for k in list(_HD):
        if k != name and now - _HD[k]["last"] > 0.5:
            del _HD[k]
    if name not in _HOLD:
        return None
    s = _HD.setdefault(name, {"since": now, "last": now, "xs": [], "fired": 0.0})
    if now - s["last"] > 0.5:
        s["since"], s["xs"] = now, []
    s["last"] = now
    s["xs"].append(x)
    if max(s["xs"]) - min(s["xs"]) > 0.12:
        s["since"], s["xs"] = now, [x]
    if now - s["since"] >= _HOLD[name] and now - s["fired"] > 4.0 and s.get("done") != s["since"]:
        s["fired"] = now
        s["done"] = s["since"]
        return "hold:" + name
    return None


def _hands():
    from mediapipe.tasks import python as mpt
    from mediapipe.tasks.python import vision as mpv
    import mediapipe as mp
    try:
        rec = mpv.GestureRecognizer.create_from_options(mpv.GestureRecognizerOptions(base_options=mpt.BaseOptions(model_asset_path=HAND_MODEL), num_hands=2, min_hand_detection_confidence=0.5, min_tracking_confidence=0.5))
    except Exception as e:
        with LOCK:
            STATUS["handerr"] = "unavailable: %s" % str(e)[:70]
        return
    with LOCK:
        STATUS["handerr"] = ""
    last = 0.0
    while True:
        time.sleep(0.08)
        with LOCK:
            f, t = LATEST["raw"], LATEST["t"]
        if f is None or t == last:
            continue
        last = t
        r = rec.recognize(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB))))
        hands = []
        fh, fw = f.shape[:2]
        with LOCK:
            fl = [b for k in ("dlib", "opencv", "mediapipe") for b in STATUS["faces"].get(k, [])]
        for i, lm in enumerate(r.hand_landmarks or []):
            g = r.gestures[i][0] if r.gestures and len(r.gestures) > i and r.gestures[i] else None
            nm = g.category_name if (g is not None and g.score >= 0.5) else None
            xs = [p.x for p in lm]
            ys = [p.y for p in lm]
            sc = round(float(g.score), 2) if g is not None else 0.0
            nm2 = nm or "none"
            pose = _pose(lm, fw, fh)
            if pose in ("Middle_Finger", "Shaka"):
                nm2, sc = pose, 1.0
            elif pose in ("Point", "Gun"):
                nm2, sc = (_region(lm, fw, fh, fl) or "Point"), 1.0
            hands.append({"g": nm2, "s": sc, "x": round(float(lm[0].x), 3), "area": (max(xs) - min(xs)) * (max(ys) - min(ys)), "box": [min(xs), min(ys), max(xs), max(ys)], "pts": [(int(p.x * fw), int(p.y * fh)) for p in lm], "pose": pose})
        hands.sort(key=lambda h: -h["area"])
        with LOCK:
            STATUS["handlm"] = {"t": time.time(), "h": [{"pts": h["pts"], "g": h["g"]} for h in hands]}
            if hands:
                STATUS["handbox"] = hands[0]["box"] + [time.time()]
                p0 = hands[0]["pts"]
                STATUS["point"] = ({"tip": p0[8], "base": p0[5], "t": time.time()} if hands[0]["pose"] in ("Point", "Gun") else None)
            else:
                STATUS["point"] = None
        with LOCK:
            STATUS["hands"] = [{"g": h["g"], "s": h["s"]} for h in hands]
        main = hands[0] if hands else None
        ev = _hand_event(time.time(), (main["g"] if main["g"] != "none" else "none") if main else None, main["x"] if main else 0.0)
        if not ev:
            ev = _hold_event(time.time(), main["g"] if (main and main["s"] >= 0.7) else None, main["x"] if main else 0.0)
        if ev:
            _HS["id"] += 1
            try:
                tmp = GEST_FILE + ".tmp"
                with open(tmp, "w") as fh:
                    json.dump({"id": _HS["id"] * 1000 + int(time.time()) % 1000, "t": round(time.time(), 2), "event": ev}, fh)
                os.chmod(tmp, 0o600)
                os.replace(tmp, GEST_FILE)
            except Exception:
                pass
            print("[cam] hand event: %s" % ev, flush=True)


def hands():
    while True:
        try:
            _hands()
            time.sleep(60)
        except Exception as e:
            print("[cam] hands restarted: %s" % e, flush=True)
            time.sleep(10)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, ct, body):
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, key, tkey):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=f")
        self.end_headers()
        last = 0.0
        try:
            while True:
                with LOCK:
                    b, t = (LATEST[key] or LATEST["jpg"]), LATEST[tkey]
                if b and t != last:
                    last = t
                    self.wfile.write(b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(b) + b + b"\r\n")
                time.sleep(0.05)
        except Exception:
            pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/":
            self._send("text/html", PAGE)
        elif p == "/status":
            with LOCK:
                s = json.dumps(STATUS).encode()
            self._send("application/json", s)
        elif p in ("/snap.jpg", "/raw.jpg"):
            with LOCK:
                b = LATEST["jpg"] if p == "/raw.jpg" else (LATEST["ann"] or LATEST["jpg"])
            if b:
                self._send("image/jpeg", b)
            else:
                self.send_error(503, "no frame yet")
        elif p == "/hand.jpg":
            with LOCK:
                hb, fr = STATUS.get("handbox"), LATEST["raw"]
            crop = None
            if hb and fr is not None and time.time() - hb[4] <= 2.0:
                fh, fw = fr.shape[:2]
                cx, cy = (hb[0] + hb[2]) / 2 * fw, (hb[1] + hb[3]) / 2 * fh
                half = max(max((hb[2] - hb[0]) * fw, (hb[3] - hb[1]) * fh) * 1.1, 60.0)
                crop = fr[int(max(0, cy - half)):int(min(fh, cy + half)), int(max(0, cx - half)):int(min(fw, cx + half))]
            if crop is None or crop.size == 0:
                self.send_error(404, "no hand in view")
            else:
                k = 400.0 / max(crop.shape[:2])
                if k > 1:
                    crop = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
                ok, jj = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
                self._send("image/jpeg", jj.tobytes())
        elif p == "/point.jpg":
            with LOCK:
                pt, fr = STATUS.get("point"), LATEST["raw"]
            crop = None
            if pt and fr is not None and time.time() - pt["t"] <= 2.0:
                fh, fw = fr.shape[:2]
                (tx, ty), (bx, by) = pt["tip"], pt["base"]
                ln = math.hypot(tx - bx, ty - by)
                if ln >= 8:
                    ux, uy = (tx - bx) / ln, (ty - by) / ln
                    half = max(ln * 3.0, 100.0)
                    cx, cy = tx + ux * half * 0.9, ty + uy * half * 0.9
                    crop = fr[int(max(0, cy - half)):int(min(fh, cy + half)), int(max(0, cx - half)):int(min(fw, cx + half))]
            if crop is None or crop.size == 0:
                self.send_error(404, "nothing pointed at")
            else:
                k = 400.0 / max(crop.shape[:2])
                if k > 1:
                    crop = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
                ok, jj = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
                self._send("image/jpeg", jj.tobytes())
        elif p == "/stream":
            self._stream("ann", "at")
        elif p == "/raw":
            self._stream("jpg", "t")
        else:
            self.send_error(404)


if __name__ == "__main__":
    cv2.setNumThreads(2)
    threading.Thread(target=capture, daemon=True).start()
    threading.Thread(target=vision, daemon=True).start()
    threading.Thread(target=objects, daemon=True).start()
    threading.Thread(target=hands, daemon=True).start()
    print("[cam] live view on http://%s:%d" % (HOST, PORT), flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
