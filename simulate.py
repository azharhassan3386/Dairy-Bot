"""
Bina WhatsApp ke bot ko apne computer par test karein.

    python simulate.py

Aap customer ban kar type karte hain, bot ke jawab screen par aate hain.
Commands:
    /loc near | /loc far | /loc LAT LNG   location pin bhejein (near = 2 km, far = 7 km ke qareeb)
    /voice <jumla>                        voice note ki tarah (transcript ke taur par)
    /img                                  payment screenshot bhejein
    /btn <id>                             button dabayein (confirm_yes, pay_cod, pay_online ...)
    /as customer | owner | delivery       kis ki taraf se likhna hai
    /quit
"""
import os
import sys
import uuid

os.environ.setdefault("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "sim_orders.db"))

import whatsapp_bot as bot  # noqa: E402

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

bot.DRY_RUN = True  # simulation kabhi asli WhatsApp ko message nahi bhejta
problems = bot.config_problems()
if any("SHOP_LAT" in p for p in problems):
    print("Pehle .env mein SHOP_LAT aur SHOP_LNG likhein (dukan ki location).")
    sys.exit(1)
if not bot.DELIVERY:
    bot.DELIVERY = "923009999999"  # sirf demo ke liye

CUSTOMER = "923001234567"
LABELS = {CUSTOMER: "CUSTOMER", bot.OWNER: "OWNER", bot.DELIVERY: "DELIVERY WALA"}
role_phone = {"customer": CUSTOMER, "owner": bot.OWNER, "delivery": bot.DELIVERY}
role = "customer"


def show():
    for p in bot.OUTBOX:
        who = LABELS.get(p["to"], p["to"])
        t = p["type"]
        if t == "text":
            body = p["text"]["body"]
        elif t == "interactive":
            btns = " | ".join(f"{b['reply']['title']} (/btn {b['reply']['id']})"
                              for b in p["interactive"]["action"]["buttons"])
            body = p["interactive"]["body"]["text"] + f"\n[{btns}]"
        elif t == "image":
            body = f"[image] {p['image'].get('caption', '')}"
        else:
            body = f"[{t}]"
        print(f"\n  >> {who}:")
        print("     " + body.replace("\n", "\n     "))
    bot.OUTBOX.clear()


def send(msg: dict):
    msg.setdefault("id", "sim." + uuid.uuid4().hex)
    msg["from"] = role_phone[role]
    bot.process_message(msg, "Test Customer" if role == "customer" else "")
    show()


print(__doc__)
print(f"Aap ab: {role}. Likhna shuru karein.\n")
shop = (bot.cfg.SHOP_LAT, bot.cfg.SHOP_LNG)
while True:
    try:
        line = input(f"[{role}] > ").strip()
    except (EOFError, KeyboardInterrupt):
        break
    if not line:
        continue
    if line == "/quit":
        break
    if line.startswith("/as "):
        r = line.split(maxsplit=1)[1].strip()
        if r in role_phone:
            role = r
            print(f"Ab aap {role} hain.")
        continue
    if line.startswith("/loc"):
        arg = line.split()[1:]
        if arg and arg[0] == "near":
            lat, lng = shop[0] + 0.018, shop[1]
        elif arg and arg[0] == "far":
            lat, lng = shop[0] + 0.05, shop[1]
        else:
            try:
                lat, lng = float(arg[0]), float(arg[1])
            except Exception:
                print("Istemal: /loc near | /loc far | /loc LAT LNG")
                continue
        send({"type": "location", "location": {"latitude": lat, "longitude": lng}})
    elif line.startswith("/voice "):
        bot.handle_voice_transcript(role_phone[role], "Test Customer", line[7:])
        show()
    elif line == "/img":
        send({"type": "image", "image": {"id": "sim-media-1"}})
    elif line.startswith("/btn "):
        send({"type": "interactive", "interactive": {"button_reply": {"id": line[5:].strip()}}})
    else:
        send({"type": "text", "text": {"body": line}})
