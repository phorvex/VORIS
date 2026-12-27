import os, subprocess, sys, time

DEV = int(os.getenv("VORIS_CAM_DEV", "0"))
ROT = int(os.getenv("VORIS_CAM_ROTATE", "0"))
CTRLS = "power_line_frequency=2,backlight_compensation=1,brightness=30,gamma=130"


def _apply():
    try:
        subprocess.run(["v4l2-ctl", "-d", "/dev/video%d" % DEV, "--set-ctrl=" + CTRLS], capture_output=True, timeout=10)
    except Exception:
        pass


def grab(warm=40):
    import cv2
    _apply()
    c = cv2.VideoCapture(DEV)
    try:
        if not c.isOpened():
            return None
        f = None
        for _ in range(warm):
            ok, g = c.read()
            if ok:
                f = g
        if f is None:
            return None
    finally:
        c.release()
    if ROT == 180:
        f = cv2.rotate(f, cv2.ROTATE_180)
    elif ROT == 90:
        f = cv2.rotate(f, cv2.ROTATE_90_CLOCKWISE)
    elif ROT == 270:
        f = cv2.rotate(f, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return f


if __name__ == "__main__":
    import cv2
    f = grab()
    if f is None:
        sys.exit("camera not available")
    cv2.imwrite("/tmp/cam.jpg", f)
    print("brightness", int(f.mean()), "size", f.shape)
    import face_recognition as fr
    print("faces found:", len(fr.face_locations(cv2.cvtColor(f, cv2.COLOR_BGR2RGB))))
