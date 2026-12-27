"""remind_slot.py: reminders that survive how she hears you.
- After "How many minutes should I remind you in?" the next thing you say within 25 seconds that holds a duration completes the reminder.
- Whisper sometimes writes "reminded me" for "remind me" ("What in one minute reminded me to get a drink?"); that is caught here too."""
import re
import time

import numwords

_PEND = {"text": "", "t": 0.0}
PHRASES = ["reminded me to", "reminded me in", "reminded me", "remind me to", "remind me in", "remind me", "set a reminder to", "set a reminder for", "set a reminder", "set reminder"]


def ask(text):
    _PEND["text"], _PEND["t"] = (text or ""), time.time()


def _what(text):
    t = numwords.convert(text).lower()
    for p in PHRASES:
        if p in t:
            t = t.split(p, 1)[1].strip()
            break
    t = re.sub(r"\b(in |for )?\d+\s*(minute|min|hour|hr)s?\b", "", t).strip()
    return re.sub(r"^(to|that)\s+", "", t).strip(" .,!?")


def handle(text):
    import notes
    t = (text or "").lower()
    if re.search(r"\breminded me\b", t) and len(t.split()) <= 25:
        mins = numwords.minutes(t)
        if mins and mins > 0:
            what = _what(t) or "your reminder"
            _PEND["text"] = ""
            return notes.add_reminder(what, mins)
    if not _PEND["text"]:
        return None
    if time.time() - _PEND["t"] > 25:
        _PEND["text"] = ""
        return None
    mins = numwords.minutes(t)
    if mins is None or mins <= 0:
        return None
    what = _what(_PEND["text"]) or "your reminder"
    _PEND["text"] = ""
    return notes.add_reminder(what, mins)
