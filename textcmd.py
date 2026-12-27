import difflib, json, os, re

TEXT_CMD = re.compile(r"^\W*(?:send (?:a )?(?:text|message|sms)? ?to|text|message)[\s,]+(\w+)\b[\s,:]*(?:(?:saying|say|that says|and says?|that)\b[\s,:]*)?(.+?)\W*$", re.I)
ALIAS = {"mom": "carole", "mother": "carole", "mum": "carole", "dad": "nick", "father": "nick", "tommy": "thomas", "tom": "thomas", "jared": "jerret", "jarrett": "jerret", "jerrett": "jerret", "jerrit": "jerret", "jeret": "jerret", "garrett": "jerret", "jerry": "jerret", "isaiah": "isaac", "nella": "nela", "nayla": "nela", "kodi": "cody", "codey": "cody"}


def _resolve(who, number_for):
    num = number_for(who)
    if num:
        return who, num
    w = ALIAS.get(who.lower(), who).lower()
    if w != who.lower():
        num = number_for(w)
        if num:
            return w, num
    try:
        names = [p["name"].lower() for p in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "people.json")))["people"]]
    except Exception:
        names = []
    c = difflib.get_close_matches(w, names, n=1, cutoff=0.75)
    if c:
        num = number_for(c[0])
        if num:
            return c[0], num
    return who, None


def run(text, number_for):
    m = TEXT_CMD.match(text)
    if not m:
        return None
    who, num = _resolve(m.group(1), number_for)
    msg = m.group(2).strip()
    if not num:
        return "I do not have a number for %s." % who
    from phone_comm import send_sms
    ok = send_sms(msg[0].upper() + msg[1:], to=num)
    print("[call] texted %s: %s" % (who, msg))
    return "Texted %s." % who.capitalize() if ok else "That text did not go through."
