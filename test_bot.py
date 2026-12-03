"""Automatic tests: python test_bot.py  (WhatsApp ya Groq ki zaroorat nahi)"""
import hashlib
import hmac
import json
import os
import sys
import tempfile

tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(tmp, "t.db")
os.environ["SHOP_LAT"] = "30.0"
os.environ["SHOP_LNG"] = "70.0"
os.environ["OWNER_PHONE"] = "0300 1111111"
os.environ["DELIVERY_PHONE"] = "0300 2222222"
for k in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_ID", "GROQ_API_KEY", "META_APP_SECRET"):
    os.environ.pop(k, None)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import whatsapp_bot as bot  # noqa: E402

OWNER, DELIV = "923001111111", "923002222222"
passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print(f"FAIL: {name} {extra}")


def texts(to=None):
    out = []
    for p in bot.OUTBOX:
        if to and p["to"] != to:
            continue
        if p["type"] == "text":
            out.append(p["text"]["body"])
        elif p["type"] == "interactive":
            out.append(p["interactive"]["body"]["text"])
        else:
            out.append(f"[{p['type']}]")
    return "\n".join(out)


_n = [0]


def msg(frm, **kw):
    _n[0] += 1
    kw.setdefault("id", f"m{_n[0]}")
    kw["from"] = frm
    bot.OUTBOX.clear()
    bot.process_message(kw, "Ali")


def say(frm, text):
    msg(frm, type="text", text={"body": text})


def loc(frm, lat, lng=70.0):
    msg(frm, type="location", location={"latitude": lat, "longitude": lng})


def btn(frm, bid):
    msg(frm, type="interactive", interactive={"button_reply": {"id": bid}})


# ---------------------------------------------------------------- pricing rules
check("free at 5km", bot.delivery_charge(5.0) == 0)
check("5.1km -> 50", bot.delivery_charge(5.1) == 50)
check("7.2km -> 150", bot.delivery_charge(7.2) == 150)
check("8km -> 150", bot.delivery_charge(8.0) == 150)
check("12km -> 350", bot.delivery_charge(12.0) == 350)
bot.cfg.CHARGE_MODE = "total"
check("total mode 8km -> 400", bot.delivery_charge(8.0) == 400)
bot.cfg.CHARGE_MODE = "excess"
check("near road km", bot.road_km(30.018, 70.0) == 2.6, bot.road_km(30.018, 70.0))
check("far road km", bot.road_km(30.05, 70.0) == 7.2, bot.road_km(30.05, 70.0))

# ---------------------------------------------------------------- rule parser
def items(t):
    r = bot.rule_parse(t)
    return {p: q for p, q in r["items"]}


cases = {
    "2 kilo doodh aur 1 kilo dahi": {"milk": 2, "yogurt": 1},
    "doodh 2 kg dahi 1 kg": {"milk": 2, "yogurt": 1},
    "aadha kilo makhan": {"makhan": 0.5},
    "500 gram makhan chahiye": {"makhan": 0.5},
    "dhai kilo lassi": {"buttermilk": 2.5},
    "3 kilo pehlwani lassi aur 2 kilo special pehlwani": {"pehlwani_lassi": 3, "special_pehlwani": 2},
    "1 kilo buff ghee aur 1 kilo cow ghee": {"buff_ghee": 1, "cow_ghee": 1},
    "pehwani milk 2 kilo": {"pehlwani_milk": 2},
    "butter milk 2 kilo": {"buttermilk": 2},
    "do kilo doodh": {"milk": 2},
    "doodh": {"milk": 1},
    "۲ کلو دودھ اور ۱ کلو دہی": {"milk": 2, "yogurt": 1},
    "5 liter doodh, 1 kg makhan": {"milk": 5, "makhan": 1},
}
for t, exp in cases.items():
    got = items(t)
    check(f"parse '{t}'", got == exp, f"got {got}")
check("ambiguous ghee", bot.rule_parse("1 kilo ghee chahiye")["ambiguous"] == [["buff_ghee", "cow_ghee"]])
check("ambiguous pehlwani", len(bot.rule_parse("pehlwani 2 kilo")["ambiguous"]) == 1)
check("remove", bot.rule_parse("dahi nikal do")["remove"] == ["yogurt"])
check("remove + add", (bot.rule_parse("doodh 2 kilo aur dahi nikal do")["items"] == [("milk", 2.0)]
                       and bot.rule_parse("doodh 2 kilo aur dahi nikal do")["remove"] == ["yogurt"]))
check("too big", bot.rule_parse("500 kilo doodh")["too_big"] == ["milk"])
check("intent cancel", bot.rule_parse("order cancel kar do")["intent"] == "cancel")
check("intent rates", bot.rule_parse("rate kya hai")["intent"] == "rates")
check("intent greet", bot.rule_parse("Assalam o alaikum")["intent"] == "greeting")
check("intent other", bot.rule_parse("kal barish hogi?")["intent"] == "other")
check("question is not an order", bot.rule_parse("doodh fresh hai?")["items"] == []
      and bot.rule_parse("doodh fresh hai?")["intent"] == "other")
check("rate question about item", bot.rule_parse("doodh ka rate kya hai")["intent"] == "rates"
      and bot.rule_parse("doodh ka rate kya hai")["items"] == [])
check("question with qty stays order", bot.rule_parse("2 kilo doodh mil jayega?")["items"] == [("milk", 2.0)])
check("is_yes", bot.is_yes("haan ji") and bot.is_yes("Ok") and bot.is_yes("kar do"))
check("is_yes not for order", not bot.is_yes("3 kilo kar do") and not bot.is_yes("doodh ok"))
check("payment detect", bot.detect_payment("jazzcash") == "online" and bot.detect_payment("cash") == "cod"
      and bot.detect_payment("cod") == "cod" and bot.detect_payment("kuch") is None)

# ---------------------------------------------------------------- full COD flow
C = "923005550001"
say(C, "Assalam o alaikum")
check("greeting shows menu", "Doodh: Rs 250" in texts(C) and "Rs 6,000" in texts(C), texts(C))
say(C, "rate")
check("rates mention rules", "Minimum order Rs 1,000" in texts(C) and "Rs 50" in texts(C))
say(C, "2 kilo doodh aur 1 kilo dahi")
check("min order enforced", "Minimum order Rs 1,000" in texts(C) and "Rs 200 ka" in texts(C), texts(C))
say(C, "aadha kilo makhan")
check("asks location", "location" in texts(C).lower(), texts(C))
loc(C, 30.05)
check("asks address", "address" in texts(C).lower(), texts(C))
say(C, "Gali 3, Mohalla Test, ghar 12 (doodh wali dukan ke saath)")
t = texts(C)
check("summary items", "Rs 2,300" in t, t)
check("summary delivery 150", "Delivery (7.2 km): Rs 150" in t, t)
check("summary total 2450", "Total: Rs 2,450" in t, t)
check("address kept verbatim", "ghar 12" in t)
check("confirm buttons", bot.OUTBOX[-1]["type"] == "interactive")
say(C, "haan")
check("asks payment method", "Payment kaise" in texts(C) and "Rs 2,450" in texts(C), texts(C))
btn(C, "pay_cod")
check("customer COD confirmation", "Order #1 confirm" in texts(C), texts(C))
check("delivery wale ko bheja", "Naya order #1" in texts(DELIV) and "Cash lena hai: Rs 2,450" in texts(DELIV))
check("delivery has map + phone", "maps.google.com/?q=30.05,70.0" in texts(DELIV) and "+923005550001" in texts(DELIV))
check("delivery has address", "Mohalla Test" in texts(DELIV))
check("owner notified", "Naya order #1" in texts(OWNER))
say(DELIV, "delivered 1")
check("customer told delivered", "deliver ho gaya" in texts(C), texts(C))
check("owner told delivered", "deliver ho gaya" in texts(OWNER))

# ---------------------------------------------------------------- repeat customer (saved location) + near = free
loc(C, 30.018)
say(C, "3 kilo doodh aur 1 kilo dahi")  # 750+300 = 1050
check("repeat asks address (new pin)", "address" in texts(C).lower(), texts(C))
say(C, "Gali 9")
check("free delivery", "Delivery (2.6 km): FREE" in texts(C) and "Total: Rs 1,050" in texts(C), texts(C))
say(C, "doodh 4 kilo kar do")  # modifies cart, must NOT confirm
check("modify at confirm", "Doodh: 4 kg" in texts(C) and "Total: Rs 1,300" in texts(C), texts(C))
say(C, "cancel")
check("cancel draft", "cancel kar diya" in texts(C))

# ---------------------------------------------------------------- online payment flow
D = "923005550002"
say(D, "1 kilo buff ghee aur 2 kilo cow ghee")  # 6000+11000=17000
loc(D, 30.05)
say(D, "Lahore road")
check("big total", "Total: Rs 17,150" in texts(D), texts(D))
btn(D, "confirm_yes")
btn(D, "pay_online")
check("payment details", "0302 6981839" in texts(D) and "Rs 17,150" in texts(D) and "screenshot" in texts(D), texts(D))
check("not dispatched yet", texts(DELIV) == "")
say(D, "kuch bhi")
check("reminds screenshot", "screenshot" in texts(D))
msg(D, type="image", image={"id": "media123"})
check("owner gets proof + image", "approve 2" in texts(OWNER) and "[image]" in texts(OWNER), texts(OWNER))
check("customer ack", "Screenshot mil gaya" in texts(D))
say(OWNER, "approve 2")
check("dispatch after approve", "Naya order #2" in texts(DELIV) and "Online payment ho chuki" in texts(DELIV), texts(DELIV))
check("customer told payment ok", "Payment mil gayi" in texts(D))
say(OWNER, "orders")
check("orders list", "#2" in texts(OWNER))
say(OWNER, "approve 2")
check("double approve blocked", "dispatched" in texts(OWNER), texts(OWNER))
say(DELIV, "hello")
check("delivery help", "delivered" in texts(DELIV))
say(DELIV, "approve 2")
check("delivery cannot approve", "aap ke liye nahi" in texts(DELIV))

# reject flow + switch to COD
E = "923005550003"
say(E, "2 kilo special pehlwani")  # 1000
loc(E, 30.018)
say(E, "Street 5")
btn(E, "confirm_yes")
btn(E, "pay_online")
say(OWNER, "reject 3")
check("reject tells customer", "payment abhi tak nazar nahi" in texts(E), texts(E))
say(E, "cod")
check("switch to cod dispatches", "cash on delivery" in texts(E) and "Naya order #3" in texts(DELIV))

# ---------------------------------------------------------------- ambiguity, voice, odd inputs
F = "923005550004"
say(F, "2 kilo ghee")
check("asks which ghee", "Buff Desi Ghee" in texts(F) and "Cow Desi Ghee" in texts(F), texts(F))
bot.handle_voice_transcript(F, "Ali", "teen kilo doodh aur ek kilo dahi")
t = texts(F)
check("voice echo + order understood", "Maine suna" in t and "location" in t.lower(), t)
say(F, "kya doodh fresh hai?")
check("unknown text gets menu fallback (no LLM)", "samajh nahi" in texts(F))
msg(F, type="sticker", sticker={})
check("unsupported type", "sirf text" in texts(F))
say(F, "500 kilo doodh")
check("too big -> call", "call karein" in texts(F), texts(F))

# duplicate delivery from Meta is ignored
bot.OUTBOX.clear()
bot.process_message({"id": "dup1", "from": F, "type": "text", "text": {"body": "rate"}})
n1 = len(bot.OUTBOX)
bot.process_message({"id": "dup1", "from": F, "type": "text", "text": {"body": "rate"}})
check("duplicate ignored", n1 > 0 and len(bot.OUTBOX) == n1)

# ---------------------------------------------------------------- LLM path (stubbed network)
bot.GROQ_API_KEY = "test"
calls = []


def fake_chat(system, user):
    calls.append(user)
    assert '"milk"' in system or 'id="milk"' in system
    if "kal" in user:
        return {"intent": "other", "reply": "Ji, delivery subah hoti hai. Pakka waqt ke liye call karein."}
    return {"intent": "order", "items": [{"product": "milk", "qty": 2}, {"product": "bogus", "qty": 5},
                                         {"product": "yogurt", "qty": "1.5"}],
            "remove": [], "ambiguous": ["ghee"]}


bot.groq_chat_json = fake_chat
r = bot.parse_message("do kilo dudh aur dahi dedh kilo", {}, source="voice")
check("llm parse validates ids", r["items"] == [("milk", 2.0), ("yogurt", 1.5)] and r["ambiguous"] == [["buff_ghee", "cow_ghee"]], r)
calls.clear()
r = bot.parse_message("2 kilo doodh", {}, source="text")
check("typed text skips LLM when rules suffice", calls == [] and r["items"] == [("milk", 2.0)])
G = "923005550005"
say(G, "kal subah delivery hogi?")
check("LLM reply used for small talk", "subah hoti hai" in texts(G), texts(G))


def boom(system, user):
    raise RuntimeError("429 rate limit")


bot.groq_chat_json = boom
r = bot.parse_message("1 kilo makhan", {}, source="voice")
check("LLM failure falls back to rules", r["items"] == [("makhan", 1.0)])
bot.GROQ_API_KEY = ""

# ---------------------------------------------------------------- webhook security
c = bot.app.test_client()
bot.VERIFY_TOKEN = "vt"
check("verify ok", c.get("/webhook?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=42").data == b"42")
check("verify bad token", c.get("/webhook?hub.mode=subscribe&hub.verify_token=no&hub.challenge=42").status_code == 403)
bot.APP_SECRET = "s3cret"
bot.DRY_RUN = False  # live-mode check logic only; nothing is sent below
body = json.dumps({"entry": []}).encode()
sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
check("signature required", c.post("/webhook", data=body).status_code == 403)
check("bad signature rejected", c.post("/webhook", data=body, headers={"X-Hub-Signature-256": "sha256=00"}).status_code == 403)
check("good signature accepted", c.post("/webhook", data=body, headers={"X-Hub-Signature-256": sig}).status_code == 200)
bot.APP_SECRET = ""
check("live mode without secret rejects", c.post("/webhook", data=body).status_code == 403)
bot.DRY_RUN = True

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
