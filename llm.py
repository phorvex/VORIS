import json, sys, urllib.request


def say(q, ctx):
    p = "Answer the question using ONLY the facts below, in two short spoken sentences with no lists. If the facts do not answer it, say: I don't know that yet.\n\nFacts:\n" + ctx + "\n\nQuestion: " + q
    d = {"model": "qwen2.5:3b", "prompt": p, "stream": False, "keep_alive": "24h", "options": {"temperature": 0.2, "num_predict": 120}}
    r = urllib.request.Request("http://localhost:11434/api/generate", json.dumps(d).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=60).read())["response"].strip()


if __name__ == "__main__":
    from study import ask
    q = " ".join(sys.argv[1:])
    r = ask(q)
    print(say(q, r[1]) if r else None)
