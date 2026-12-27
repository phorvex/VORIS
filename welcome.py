import json, os, sys, time
B = os.path.dirname(os.path.abspath(__file__))
CAN = {
    "friend": "ask me questions, get first aid and safety answers, and say tell Phillippi followed by a message and I will pass it on",
    "family": "ask me questions, get first aid and safety answers, tune and check the radio, ask whether anything is wrong with the server, and say tell Phillippi followed by a message and I will pass it on. Smart home control is coming soon",
}
if len(sys.argv) < 2:
    sys.exit("usage: welcome.py Name")
p = next((x for x in json.load(open(os.path.join(B, "people.json")))["people"] if x["name"].lower() == sys.argv[1].lower()), None)
if not p or not p.get("numbers") or p.get("role") not in CAN:
    sys.exit("no friend or family entry with a number for %s" % sys.argv[1])
n, r, num = p["name"], CAN[p["role"]], p["numbers"][0]
g = "Hello %s, this is VORIS, the assistant Phillippi built. Welcome. With me you can %s. I am texting you this list right now. What can I do for you?" % (n, r)
open(os.path.join(B, "call_now.txt"), "w").write("%s|%s|%s" % (num, n, g))
time.sleep(25)
from phone_comm import send_sms
print(send_sms("Hi %s, this is VORIS, Phillippi's assistant. Call this number any time. You can %s." % (n, r), to=num))
