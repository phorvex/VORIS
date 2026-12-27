import json, os, sys, time

import cv2
import face_recognition as fr

B = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(B, "faces.json")
if len(sys.argv) < 2:
    sys.exit("usage: enrollface.py Name [samples]")
name = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 12
add = len(sys.argv) > 3 and sys.argv[3] == "add"
print("Enrolling %s. This keeps a numeric face fingerprint only - no pictures. Look at the camera and turn your head a little between samples." % name, flush=True)
samples = []
tries = 0
while len(samples) < n and tries < 80:
    tries += 1
    time.sleep(1.0)
    im = cv2.imread("/tmp/cam_latest.jpg")
    if im is None:
        print("  no camera picture yet", flush=True)
        continue
    rgb = cv2.cvtColor(im, cv2.COLOR_BGR2RGB)
    locs = fr.face_locations(rgb)
    if len(locs) != 1:
        print("  waiting: %d faces in view" % len(locs), flush=True)
        continue
    samples.append([round(float(v), 5) for v in fr.face_encodings(rgb, locs)[0]])
    print("  sample %d/%d" % (len(samples), n), flush=True)
if len(samples) < n:
    sys.exit("Not enough clear samples. Nothing saved. Try again.")
try:
    db = json.load(open(DB))
except Exception:
    db = {"people": {}}
db.setdefault("people", {})[name] = (db["people"].get(name, []) + samples) if add else samples
json.dump(db, open(DB, "w"))
os.chmod(DB, 0o600)
print("Saved %d samples for %s. People enrolled: %s" % (len(samples), name, ", ".join(sorted(db["people"]))))
