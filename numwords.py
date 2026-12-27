"""numwords.py: turns spoken durations ("one minute", "twenty five minutes", "half an hour") into digits.
Only durations are converted, so the rest of a sentence is left alone."""
import re

ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
        "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
        "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_ones = "|".join(sorted(ONES, key=len, reverse=True))
_tens = "|".join(TENS)
NUMPAT = r"(?:(?:%s)(?:[ -](?:%s))?|%s|a couple of|a couple|a few|an|a)" % (_tens, _ones, _ones)
RX = re.compile(r"\b(%s)\s+(minutes?|mins?|hours?|hrs?)\b" % NUMPAT)


def _val(w):
    w = w.strip()
    if w in ("a", "an"):
        return 1
    if w in ("a couple", "a couple of"):
        return 2
    if w == "a few":
        return 3
    return sum(TENS.get(p, ONES.get(p, 0)) for p in re.split(r"[ -]", w))


def convert(text):
    t = (text or "").lower()
    t = re.sub(r"\bhalf an hour\b|\bhalf hour\b", "30 minutes", t)
    t = re.sub(r"\ban hour and a half\b|\bone and a half hours?\b", "90 minutes", t)
    return RX.sub(lambda m: "%d %s" % (_val(m.group(1)), m.group(2)), t)


def minutes(text):
    """Returns the duration found in the text in minutes, or None."""
    m = re.search(r"(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", convert(text))
    if not m:
        return None
    n = int(m.group(1))
    return n * 60 if m.group(2).startswith(("h",)) else n
