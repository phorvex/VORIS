import os, re, sqlite3, html, sys, time, urllib.request, urllib.parse
B = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(B, "knowledge.db")
KX = os.getenv("KIWIX_URL", "http://localhost:8186")
BOOKS = {"wikipedia_en_all_maxi_2026-08": "wiki", "medlineplus.gov_en_all_2025-01": "med", "trueprepper.com_en_all_2026-05": "surv"}
STOP = set("what is the are how do you can should tell me about explain define who was were when where does and for with that this have has".split())


def get(p):
    return urllib.request.urlopen(KX + p, timeout=20).read().decode("utf8", "ignore")


def db():
    c = sqlite3.connect(DB)
    c.execute("create virtual table if not exists k using fts5(title, body, src unindexed, url unindexed, tokenize='porter')")
    c.execute("create table if not exists done(url text primary key)")
    return c


def chunks(h):
    out, cur, lc = [], "", False
    for tag, p in re.findall(r"<(p|li)(?:\s[^>]*)?>(.*?)</\1>", h, re.S):
        t = html.unescape(re.sub(r"<[^>]+>", "", p))
        t = re.sub(r"\s+", " ", re.sub(r"\[\w+\]|\([^)]*\)", "", t)).strip()
        bad = re.search(r"Official websites|\.gov website|sensitive information|\bet al\b", t)
        if tag == "p":
            lc = t.endswith(":")
            if bad or (len(t) < 80 and not (lc and len(t) > 11)):
                continue
        else:
            if bad or not lc or len(t) < 8:
                continue
            if t[-1] not in ".!?":
                t += "."
        if cur and len(cur) + len(t) > 700:
            out.append(cur)
            cur = ""
        cur = (cur + " " + t).strip()
    return (out + [cur] if cur else out)[:14]


def study(topic, c, n=3):
    got = 0
    for book, src in BOOKS.items():
        try:
            xml = get("/search?content=%s&pattern=%s&pageLength=%d&format=xml" % (book, urllib.parse.quote(topic), n))
            for it in re.findall(r"<item>(.*?)</item>", xml, re.S):
                t, l = re.search(r"<title>(.*?)</title>", it, re.S).group(1), re.search(r"<link>(.*?)</link>", it, re.S).group(1)
                l = html.unescape(l)
                if t.startswith("Search:") or re.search(r"/best-|review", l) or c.execute("select 1 from done where url=?", (l,)).fetchone():
                    continue
                for x in chunks(get(l)):
                    c.execute("insert into k(title, body, src, url) values(?,?,?,?)", (html.unescape(t), x, src, l))
                    got += 1
                c.execute("insert into done values(?)", (l,))
                c.commit()
        except Exception as e:
            print("skip %s/%s: %s" % (topic, src, e))
    return got


def ask(q):
    w = [x for x in re.findall(r"[a-z0-9]+", q.lower()) if x not in STOP and len(x) > 2]
    if not w or not os.path.exists(DB):
        return None
    core = [x for x in w if x not in ("treat", "treating", "treatment", "cure", "help", "helps", "symptom", "symptoms", "cause", "causes", "make", "does", "work", "works", "take", "taking", "use", "using", "get", "long", "much", "many", "know")]
    try:
        c = sqlite3.connect(DB)
        m = " OR ".join('"%s"*' % x[:5] for x in w)
        best = None
        for (t,) in c.execute("select distinct title from k where k match ?", ("title : (%s)" % m,)).fetchall():
            n = sum(1 for x in w if x[:5] in t.lower())
            key = (-n, len(t.split(":")[0]))
            if best is None or key < best[0]:
                best = (key, t)
        if best and -best[0][0] * 2 >= len(w) and (not core or any(x[:5] in best[1].lower() for x in core)):
            rows = c.execute("select body, src from k where title=? order by rowid", (best[1],)).fetchall()
            tl = best[1].lower()
            dw = [x[:5] for x in w if x[:5] not in tl]
            hw = ("first aid", "steps", "apply", "do not", "call 911", "remove", "cool ") if dw and q.lower().startswith("how") else ()
            sc = lambda j: (sum(rows[j][0].lower().count(x) + 2 * (x in rows[j][0].lower()[:60]) for x in dw) + min(3, sum(rows[j][0].lower().count(a) for a in hw)), sum(1 for x in w if x[:5] in rows[j][0].lower()), -j)
            i = max(range(len(rows)), key=sc)
            return best[1], " ".join(r[0] for r in rows[i:i + 3]), rows[0][1]
    except Exception:
        pass
    return ask_body(q)


def ask_body(q):
    w = [x for x in re.findall(r"[a-z0-9]+", q.lower()) if x not in STOP and len(x) > 2]
    if not w or not os.path.exists(DB):
        return None
    c = sqlite3.connect(DB)
    sql = "select rowid, title, body, src from k where k match ? order by bm25(k, 6.0, 1.0) + length(title) * 0.03 limit 1"
    try:
        r = c.execute(sql, (" ".join(w),)).fetchone() or c.execute(sql, (" OR ".join(w),)).fetchone()
        if not r:
            return None
        hit = sum(1 for x in w if x in (r[1] + " " + r[2]).lower())
        if hit < len(w):
            return None
        cw = [x for x in w if x not in ("treat", "treating", "treatment", "cure", "help", "helps", "symptom", "symptoms", "cause", "causes", "make", "does", "work", "works", "take", "taking", "use", "using", "get", "long", "much", "many", "know")]
        if cw and not any(x[:5] in r[1].lower() for x in cw):
            return None
        more = c.execute("select body from k where title=? and rowid>? order by rowid limit 2", (r[1], r[0])).fetchall()
        return r[1], " ".join([r[2]] + [m[0] for m in more]), r[3]
    except Exception:
        return None


if __name__ == "__main__":
    c = db()
    seeds = [s.strip() for s in open(os.path.join(B, "seeds.txt")) if s.strip() and not s.startswith("#")]
    g = os.path.join(B, "gaps.txt")
    if os.path.exists(g):
        seeds += sorted({" ".join(x for x in re.findall(r"[a-z0-9]+", l.lower()) if x not in STOP) for l in open(g)})
        open(g, "w").close()
    seeds = [x for x in seeds if x]
    for i, s in enumerate(seeds, 1):
        print("[%d/%d] %s: +%d chunks" % (i, len(seeds), s, study(s, c)), flush=True)
    for l in open(os.path.join(B, "facts.txt")) if os.path.exists(os.path.join(B, "facts.txt")) else []:
        a, _, b = l.partition("|")
        if b.strip():
            c.execute("insert into k(title, body, src, url) values(?,?,?,?)", (a.strip(), b.strip(), "family", "facts"))
    c.commit()
    print("done:", c.execute("select count(*) from k").fetchone()[0], "chunks", flush=True)
