import edge_tts
import asyncio
import subprocess
import platform
import tempfile
import os
import http.client
from urllib.parse import urlparse

VOICE = "en-US-AriaNeural"
voice_enabled = False

HABIBI_URL = os.environ.get("HABIBI_URL", "http://10.0.0.x:5055/play")
HABIBI_TOKEN_FILE = os.path.expanduser("~/.habibi-token")

def fix_pronunciation(text):
    replacements = {
        "Phillippi": "Fee-LEE-pee",
        "phillippi": "Fee-LEE-pee",
        "PHILLIPPI": "Fee-LEE-pee",
    }
    for word, phonetic in replacements.items():
        text = text.replace(word, phonetic)
    return text

def _habibi_token():
    token = os.environ.get("HABIBI_TOKEN")
    if token:
        return token.strip()
    try:
        with open(HABIBI_TOKEN_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""

def play_on_habibi(path):
    for url in (HABIBI_URL, "http://192.168.0.x:5055/play", "http://100.x.y.z:5055/play"):
        r = _play_to(path, url)
        if r is not None:
            return r
    return False


def _play_to(path, url):
    token = _habibi_token()
    if not token:
        return False
    u = urlparse(url)
    try:
        with open(path, "rb") as f:
            data = f.read()
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=3)
        conn.connect()
        conn.sock.settimeout(130)
        conn.request("POST", u.path or "/play", body=data,
                     headers={"X-Token": token, "Content-Type": "audio/mpeg"})
        ok = conn.getresponse().status == 200
        conn.close()
        return ok
    except (OSError, http.client.HTTPException):
        return None

async def speak_async(text):
    text = fix_pronunciation(text)
    try:
        communicate = edge_tts.Communicate(text, VOICE)
        if platform.system() == "Windows":
            tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
            tmp.close()
            await communicate.save(tmp.name)
            subprocess.run(["mpg123", tmp.name])
            os.unlink(tmp.name)
        else:
            await communicate.save("/tmp/voris_speech.mp3")
            play_on_habibi("/tmp/voris_speech.mp3")
    except Exception as e:
        pass

def speak(text):
    if voice_enabled:
        asyncio.run(speak_async(text))

def enable_voice():
    global voice_enabled
    voice_enabled = True
    return "Voice enabled."

def disable_voice():
    global voice_enabled
    voice_enabled = False
    return "Voice disabled."

def toggle_voice():
    global voice_enabled
    voice_enabled = not voice_enabled
    return "Voice enabled." if voice_enabled else "Voice disabled."
