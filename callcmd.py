"""callcmd.py - 'call Cody' / 'call my mom and tell her dinner is ready'. Only names that are in people.json, never raw numbers.
It drops a call_now.txt (number|name|greeting) that the call loop in call_audio.py picks up, exactly like welcome.py does."""
import os, re

CALL = re.compile(r"^\W*(?:call|dial|phone|ring)\s+(?:my\s+)?([A-Za-z]+)\b\W*(?:(?:and\s+)?(?:say|tell(?:\s+(?:him|her|them))?)\b[\s,:]*(.+?))?\W*$", re.I)


LESSON = re.compile(r"(?:voice\s+lesson\s+(?:with|for)\s+(?:my\s+)?([A-Za-z]+)|(?:learn|teach\s+yourself)\s+(?:my\s+)?([A-Za-z]+?)(?:'s|s)?\s+voice)", re.I)


def run(text, number_for):
    lm = LESSON.search(text or "")
    if lm:
        import textcmd
        import call_audio
        who, num = textcmd._resolve(lm.group(1) or lm.group(2), number_for)
        person = call_audio.who_is(num) if num else None
        if not person or str(person.get("role")) == "admin":
            return None
        with open(os.path.join(call_audio._BASE, "call_now.txt"), "w") as f:
            f.write("%s|%s|@lesson" % (num, person["name"]))
        print("[call] queued a voice lesson for %s" % person["name"])
        return "Calling %s for a voice lesson." % person["name"]
    m = CALL.match(text or "")
    if not m:
        return None
    import textcmd
    import call_audio
    who, num = textcmd._resolve(m.group(1), number_for)
    if not num:
        return None
    person = call_audio.who_is(num)
    if not person:
        return None
    name = person.get("name") or who.capitalize()
    msg = (m.group(2) or "").strip()
    role = str(person.get("role") or "")
    if role == "admin":
        return "I am not going to call you, you are already here."
    if msg:
        greeting = "Hello %s, it is VORIS. Phillippi asked me to tell you: %s. Anything you want me to pass back?" % (name, msg.rstrip(".!? "))
    elif role in ("family", "friend"):
        greeting = "Hey %s, it's VORIS. Phillippi had me call you, so quit stalling. What's up?" % name
    else:
        greeting = "Hello %s, it is VORIS. Phillippi asked me to call you. What can I do for you?" % name
    path = os.path.join(call_audio._BASE, "call_now.txt")
    with open(path, "w") as f:
        f.write("%s|%s|%s" % (num, name, greeting.replace("|", " ")))
    print("[call] queued a call to %s" % name)
    return "Calling %s." % name
