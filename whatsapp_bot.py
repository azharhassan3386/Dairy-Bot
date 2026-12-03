"""
WhatsApp Dairy Order Bot
========================
Customer WhatsApp par text ya voice note bhejta hai -> bot order samajhta hai,
rates batata hai, location se delivery charge lagata hai, order confirm karta hai,
payment (COD / online) leta hai aur delivery wale ko poori detail bhejta hai.

Rates aur rules: business_config.py
Settings / keys:  .env
Test bina WhatsApp ke: python simulate.py
Chalane ke liye:  python whatsapp_bot.py
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request

load_dotenv()
import business_config as cfg  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dairybot")

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DB_PATH") or (BASE_DIR / "dairy_orders.db"))

# ------------------------------------------------------------------ settings
WA_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WA_PHONE_ID = os.getenv("WHATSAPP_PHONE_ID", "")
VERIFY_TOKEN = os.getenv("WEBHOOK_VERIFY_TOKEN", "")
APP_SECRET = os.getenv("META_APP_SECRET", "")
GRAPH = f"https://graph.facebook.com/{os.getenv('GRAPH_VERSION', 'v21.0')}"

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_BASE = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
WHISPER_MODEL = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3")
DISABLE_LLM = os.getenv("DISABLE_LLM", "") == "1"

STAFF_TEMPLATE = os.getenv("STAFF_TEMPLATE_NAME", "")  # optional, 24-ghante wali pabandi ke liye
STAFF_TEMPLATE_LANG = os.getenv("STAFF_TEMPLATE_LANG", "en")

SESSION_TTL_HOURS = 6
MAX_VOICE_BYTES = 5_000_000

# Agar WhatsApp keys nahi hain to bot "dry run" mein chalta hai: messages sirf screen par
# dikhte hain, kahin bheje nahi jate.
DRY_RUN = not (WA_TOKEN and WA_PHONE_ID)
OUTBOX: list[dict] = []

PKT = timezone(timedelta(hours=5))


def now_iso() -> str:
    return datetime.now(PKT).strftime("%Y-%m-%d %H:%M:%S")


def norm_phone(p: str) -> str:
    d = re.sub(r"\D", "", p or "")
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("0"):
        d = "92" + d[1:]
    return d


OWNER = norm_phone(os.getenv("OWNER_PHONE", "") or cfg.SHOP_PHONE)
DELIVERY = norm_phone(os.getenv("DELIVERY_PHONE", ""))


def rs(n) -> str:
    return f"Rs {int(round(n)):,}"


def fmt_qty(q: float) -> str:
    return f"{q:g}"


# ------------------------------------------------------------------ database
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  phone TEXT PRIMARY KEY, name TEXT, state TEXT NOT NULL DEFAULT 'idle',
  cart TEXT NOT NULL DEFAULT '{}', lat REAL, lng REAL, address TEXT,
  order_id INTEGER, updated TEXT
);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT NOT NULL, name TEXT,
  items TEXT NOT NULL, subtotal INTEGER NOT NULL, delivery_charge INTEGER NOT NULL,
  total INTEGER NOT NULL, distance_km REAL, lat REAL, lng REAL, address TEXT,
  payment_method TEXT, status TEXT NOT NULL, created TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS seen (msg_id TEXT PRIMARY KEY, ts TEXT);
"""


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    con = db()
    con.executescript(SCHEMA)
    con.commit()
    con.close()


def already_seen(msg_id: str) -> bool:
    con = db()
    cur = con.execute("INSERT OR IGNORE INTO seen(msg_id, ts) VALUES(?,?)", (msg_id, now_iso()))
    con.commit()
    con.close()
    return cur.rowcount == 0


_EXPIRING = ("collecting", "awaiting_confirm", "awaiting_address", "awaiting_payment_method")


def get_session(phone: str, name: str = "") -> dict:
    con = db()
    row = con.execute("SELECT * FROM sessions WHERE phone=?", (phone,)).fetchone()
    if row is None:
        con.execute(
            "INSERT INTO sessions(phone,name,state,cart,updated) VALUES(?,?,?,?,?)",
            (phone, name, "idle", "{}", now_iso()),
        )
        con.commit()
        row = con.execute("SELECT * FROM sessions WHERE phone=?", (phone,)).fetchone()
    con.close()
    s = dict(row)
    s["cart"] = json.loads(s["cart"] or "{}")
    if name:
        s["name"] = name
    try:
        updated = datetime.strptime(s["updated"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=PKT)
        hrs = (datetime.now(PKT) - updated).total_seconds() / 3600
        if s["state"] in _EXPIRING and hrs > SESSION_TTL_HOURS:
            s["state"], s["cart"] = "idle", {}
        elif s["state"] == "awaiting_proof" and hrs > 24:
            s["state"] = "idle"
    except Exception:
        pass
    return s


def save_session(s: dict) -> None:
    con = db()
    con.execute(
        "UPDATE sessions SET name=?, state=?, cart=?, lat=?, lng=?, address=?, order_id=?, updated=? "
        "WHERE phone=?",
        (s.get("name"), s["state"], json.dumps(s["cart"]), s.get("lat"), s.get("lng"),
         s.get("address"), s.get("order_id"), now_iso(), s["phone"]),
    )
    con.commit()
    con.close()


def get_order(order_id: int) -> dict | None:
    con = db()
    row = con.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    con.close()
    return dict(row) if row else None


def set_order(order_id: int, **fields) -> None:
    fields["updated"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    con = db()
    con.execute(f"UPDATE orders SET {cols} WHERE id=?", (*fields.values(), order_id))
    con.commit()
    con.close()


# ------------------------------------------------------------------ pricing
def price_cart(cart: dict) -> tuple[list[dict], int]:
    lines, subtotal = [], 0
    for pid, qty in cart.items():
        p = cfg.PRODUCTS[pid]
        amount = int(math.floor(p["price"] * qty + 0.5))
        lines.append({"id": pid, "name": p["name"], "qty": qty, "price": p["price"], "amount": amount})
        subtotal += amount
    return lines, subtotal


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def road_km(lat: float, lng: float) -> float:
    return round(haversine_km(cfg.SHOP_LAT, cfg.SHOP_LNG, lat, lng) * cfg.ROAD_FACTOR, 1)


def delivery_charge(km: float) -> int:
    if km <= cfg.FREE_DELIVERY_KM:
        return 0
    billable = km - cfg.FREE_DELIVERY_KM if cfg.CHARGE_MODE == "excess" else km
    return int(math.ceil(billable)) * cfg.PER_KM_CHARGE  # adhoora km bhi poora km


def delivery_rule_text() -> str:
    if cfg.CHARGE_MODE == "excess":
        return (f"Delivery {cfg.FREE_DELIVERY_KM} km tak free, uske baad har km par "
                f"{rs(cfg.PER_KM_CHARGE)}.")
    return (f"Delivery {cfg.FREE_DELIVERY_KM} km tak free, us se zyada ho to poori distance par "
            f"{rs(cfg.PER_KM_CHARGE)} per km.")


def rates_text() -> str:
    lines = [f"🥛 *{cfg.SHOP_NAME}* — rates (per kg)"]
    for p in cfg.PRODUCTS.values():
        lines.append(f"• {p['name']}: {rs(p['price'])}")
    lines.append("")
    lines.append(f"Minimum order {rs(cfg.MIN_ORDER)}. {delivery_rule_text()}")
    return "\n".join(lines)


def menu_text() -> str:
    return (rates_text() + "\n\nOrder ke liye likhein, jaise: *2 kilo doodh aur 1 kilo dahi* "
            "— ya voice note 🎤 bhej dein.")


# ------------------------------------------------------------------ WhatsApp sending
class WAError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"{status}: {body[:300]}")
        self.status = status
        try:
            self.code = json.loads(body).get("error", {}).get("code")
        except Exception:
            self.code = None


def _wa_post(payload: dict) -> None:
    if DRY_RUN:
        OUTBOX.append(payload)
        log.info("[DRY-RUN] %s", json.dumps(payload)[:300])
        return
    r = requests.post(f"{GRAPH}/{WA_PHONE_ID}/messages",
                      headers={"Authorization": f"Bearer {WA_TOKEN}"}, json=payload, timeout=20)
    if r.status_code >= 400:
        raise WAError(r.status_code, r.text)


def send_template(to: str, text: str) -> bool:
    flat = re.sub(r"\s*\n\s*", " | ", text)
    flat = re.sub(r" {4,}", "   ", flat)[:900]
    try:
        _wa_post({
            "messaging_product": "whatsapp", "to": to, "type": "template",
            "template": {"name": STAFF_TEMPLATE, "language": {"code": STAFF_TEMPLATE_LANG},
                         "components": [{"type": "body",
                                         "parameters": [{"type": "text", "text": flat}]}]},
        })
        return True
    except (WAError, requests.RequestException) as e:
        log.error("template send failed to %s: %s", to, e)
        return False


def send_text(to: str, body: str) -> bool:
    if not to:
        return False
    try:
        _wa_post({"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
                  "type": "text", "text": {"preview_url": False, "body": body[:3900]}})
        return True
    except WAError as e:
        log.error("send_text to %s failed: %s", to, e)
        # 131047 = 24 ghante guzar gaye; staff ko template se bhej sakte hain
        if e.code == 131047 and STAFF_TEMPLATE and to in (OWNER, DELIVERY):
            return send_template(to, body)
        return False
    except requests.RequestException as e:
        log.error("send_text to %s failed: %s", to, e)
        return False


def send_buttons(to: str, body: str, buttons: list[tuple[str, str]]) -> bool:
    if len(body) > 1000:  # WhatsApp button message body ki hadd 1024
        send_text(to, body)
        body = "Neeche se chunein 👇"
    try:
        _wa_post({"messaging_product": "whatsapp", "to": to, "type": "interactive",
                  "interactive": {"type": "button", "body": {"text": body},
                                  "action": {"buttons": [
                                      {"type": "reply", "reply": {"id": i, "title": t[:20]}}
                                      for i, t in buttons]}}})
        return True
    except (WAError, requests.RequestException) as e:
        log.error("send_buttons to %s failed: %s", to, e)
        return send_text(to, body + "\n\n" + "  /  ".join(t for _, t in buttons) + " — likh kar jawab dein.")


def send_image_by_id(to: str, media_id: str, caption: str) -> bool:
    try:
        _wa_post({"messaging_product": "whatsapp", "to": to, "type": "image",
                  "image": {"id": media_id, "caption": caption[:900]}})
        return True
    except (WAError, requests.RequestException) as e:
        log.warning("image forward failed: %s", e)
        return False


# ------------------------------------------------------------------ voice (Groq Whisper)
def download_media(media_id: str) -> tuple[bytes, str]:
    h = {"Authorization": f"Bearer {WA_TOKEN}"}
    meta = requests.get(f"{GRAPH}/{media_id}", headers=h, timeout=20)
    meta.raise_for_status()
    info = meta.json()
    if int(info.get("file_size") or 0) > MAX_VOICE_BYTES:
        raise ValueError("media too large")
    r = requests.get(info["url"], headers=h, timeout=60)
    r.raise_for_status()
    if len(r.content) > MAX_VOICE_BYTES:
        raise ValueError("media too large")
    return r.content, info.get("mime_type", "audio/ogg")


def transcribe(audio: bytes, mime: str) -> str:
    ext = "ogg"
    for key, e in (("mpeg", "mp3"), ("mp4", "m4a"), ("aac", "m4a"), ("amr", "amr"), ("wav", "wav")):
        if key in mime:
            ext = e
    hint = ", ".join(a for p in cfg.PRODUCTS.values() for a in p["aliases"][:2] if a.isascii())
    r = requests.post(
        f"{GROQ_BASE}/audio/transcriptions",
        headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
        files={"file": (f"voice.{ext}", audio, mime)},
        data={"model": WHISPER_MODEL, "temperature": "0", "response_format": "json",
              "prompt": f"Dairy order in Urdu/Punjabi/English. Words: {hint}, kilo, kg"},
        timeout=60,
    )
    r.raise_for_status()
    return (r.json().get("text") or "").strip()


# ------------------------------------------------------------------ understanding messages
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def norm_text(t: str) -> str:
    t = (t or "").lower().translate(_DIGITS).replace("،", ",").replace("۔", ".")
    return re.sub(r"\s+", " ", t).strip()


def _alias_pattern(alias: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(p) for p in alias.split()) + r"(?!\w)")


_ALIASES: list[tuple[str, object]] = []
for _pid, _p in cfg.PRODUCTS.items():
    for _a in _p["aliases"]:
        _ALIASES.append((_a.lower(), _pid))
for _a, _opts in cfg.AMBIGUOUS.items():
    _ALIASES.append((_a.lower(), ("?", tuple(_opts))))
_ALIASES.sort(key=lambda x: -len(x[0]))  # lamba naam pehle ("pehlwani lassi" > "lassi")
_ALIAS_RE = {a: _alias_pattern(a) for a, _ in _ALIASES}


def find_products(t: str) -> list[tuple[int, int, object]]:
    taken = [False] * len(t)
    found = []
    for alias, pid in _ALIASES:
        for m in _ALIAS_RE[alias].finditer(t):
            if any(taken[m.start():m.end()]):
                continue
            for i in range(m.start(), m.end()):
                taken[i] = True
            found.append((m.start(), m.end(), pid))
    found.sort(key=lambda x: x[0])
    return found


_WORDNUM = {
    "aadha": .5, "adha": .5, "aadhe": .5, "half": .5, "paun": .75, "pao": .25, "pav": .25,
    "quarter": .25, "sawa": 1.25, "dedh": 1.5, "derh": 1.5, "dhai": 2.5, "dhaai": 2.5,
    "adhai": 2.5, "aik": 1, "ek": 1, "one": 1, "do": 2, "two": 2, "teen": 3, "three": 3,
    "char": 4, "chaar": 4, "four": 4, "paanch": 5, "panch": 5, "five": 5, "chhe": 6,
    "six": 6, "saat": 7, "seven": 7, "aath": 8, "eight": 8, "nau": 9, "nine": 9, "das": 10,
    "ten": 10,
}
_GRAM_UNITS = {"g", "gm", "gms", "gram", "grams", "گرام"}
_UNIT = (r"(?:kilograms|kilogram|kilos|kilo|kgs|kg|k\.g|litres|litre|liters|liter|ltrs|ltr|"
         r"grams|gram|gms|gm|g|کلوگرام|کلو|لیٹر|گرام)(?!\w)")
_NUM = r"\d+(?:\.\d+)?"
_WORDALT = "|".join(sorted(map(re.escape, _WORDNUM), key=len, reverse=True))
_BEFORE = re.compile(
    rf"(?:(?<![\d.])(?P<n>{_NUM})\s*(?P<u>{_UNIT})?|(?<!\w)(?P<w>{_WORDALT})\s*(?P<u2>{_UNIT}))"
    rf"\s*(?:ka|ki|ke|of|x)?\s*$")
_AFTER = re.compile(
    rf"^\s*(?:ka|ki|ke|x|-|:|=)?\s*(?:(?P<n>{_NUM})\s*(?P<u>{_UNIT})?|(?P<w>{_WORDALT})\s*(?P<u2>{_UNIT}))")
_REMOVE = re.compile(r"(nikal|nikaal|hata|remove|delete|cancel|nahi\s*chahiye|nahin\s*chahiye|"
                     r"mat\s*bhejo|نکال|ہٹا)")
_CANCEL = re.compile(r"(order\s*cancel|cancel\s*(kar|kr|order)|sab\s*cancel|sara\s*cancel|rehne\s*do|"
                     r"rehny\s*do|nahi\s*chahiye|nahin\s*chahiye|mat\s*bhejo|^\s*cancel\s*$|منسوخ)")
_RATES = re.compile(r"(rate|rates|price|prices|qeemat|qimat|kimat|kitne|kitna|kitni|ریٹ|قیمت|"
                    r"menu|list|bhao|bhaw|bhav)")
_QUESTION = re.compile(r"(\?|؟|(?<!\w)(kya|kia|kaisa|kaisi|kaise|kab|kahan|kyun|kiun|kyon)(?!\w))")
_GREET = re.compile(r"^\W*(assalam|salam|salaam|aoa|hello|hi|hey|hy|hlo|hye|اسلام|سلام)")


def _qty_from(mo: re.Match) -> float:
    if mo.group("n"):
        q, u = float(mo.group("n")), mo.group("u")
    else:
        q, u = _WORDNUM[mo.group("w")], mo.group("u2")
    return q / 1000 if u in _GRAM_UNITS else q


def _empty_parse() -> dict:
    return {"intent": "other", "items": [], "remove": [], "ambiguous": [], "too_big": [], "reply": ""}


def rule_parse(text: str) -> dict:
    t = norm_text(text)
    res = _empty_parse()
    found = find_products(t)
    cursor = 0
    explicit = False
    for idx, (st, en, pid) in enumerate(found):
        nxt = found[idx + 1][0] if idx + 1 < len(found) else len(t)
        before, after = t[cursor:st], t[en:nxt]
        qty = None
        mb = _BEFORE.search(before)
        if mb:
            qty, cursor = _qty_from(mb), en
        else:
            ma = _AFTER.match(after)
            if ma:
                qty, cursor = _qty_from(ma), en + ma.end()
            else:
                cursor = en
        if isinstance(pid, tuple):
            res["ambiguous"].append(list(pid[1]))
            continue
        if _REMOVE.search(after[:35]) or _REMOVE.search(before[-14:]):
            res["remove"].append(pid)
            continue
        explicit = explicit or qty is not None
        qty = 1.0 if qty is None else qty
        if qty <= 0:
            continue
        if qty > cfg.MAX_QTY_PER_ITEM:
            res["too_big"].append(pid)
            continue
        res["items"].append((pid, round(qty, 3)))
    if res["items"] and not explicit and not res["remove"] and _QUESTION.search(t):
        # "doodh fresh hai?" / "doodh ka rate kya hai" sawal hai, order nahi
        res["items"] = []
        res["intent"] = "rates" if _RATES.search(t) else "other"
    elif res["items"] or res["remove"] or res["ambiguous"] or res["too_big"]:
        res["intent"] = "order"
    elif _CANCEL.search(t):
        res["intent"] = "cancel"
    elif _RATES.search(t):
        res["intent"] = "rates"
    elif _GREET.search(t):
        res["intent"] = "greeting"
    return res


def ambiguous_options(word: str) -> list[str]:
    w = norm_text(word)
    for alias, opts in cfg.AMBIGUOUS.items():
        if alias in w or w in alias:
            return list(opts)
    return list(cfg.PRODUCTS)[:3]


def llm_system_prompt(cart: dict) -> str:
    prods = "\n".join(
        f'- id="{pid}" | {p["name"]} | Rs {p["price"]}/kg | also called: '
        f'{", ".join([a for a in p["aliases"] if a.isascii()][:6])}'
        for pid, p in cfg.PRODUCTS.items())
    return f"""You are the order-reading assistant of "{cfg.SHOP_NAME}", a dairy shop in Pakistan, on WhatsApp.
Customers write Roman Urdu, Urdu script, Punjabi or English (often transcribed from voice notes, so spelling can be noisy).
Read the customer's latest message and return ONE JSON object.

Products (use these ids exactly):
{prods}

Rules:
- Quantities are in kg (litre = kg). 500 gram = 0.5, aadha kilo = 0.5, dhai kilo = 2.5, dedh kilo = 1.5, paun kilo = 0.75, pao = 0.25, sawa kilo = 1.25. If no quantity is given for a product, use 1.
- "lassi"/"chaach" = buttermilk. Plain "ghee" without buff/cow is ambiguous, and plain "pehlwani" without milk/lassi/special is ambiguous: put that word in "ambiguous" and do not guess.
- Never invent products, prices, discounts, delivery times or availability. Do not calculate prices.
- To remove an item put its id in "remove". If the customer asks for prices/menu use intent "rates". Cancel the whole order -> "cancel". Greeting only -> "greeting".
- Any other question or chat (freshness, timings, complaints...) -> intent "other" with a short polite "reply" in the customer's language style. If you are not sure, say you cannot confirm and they should call {cfg.SHOP_PHONE}. Never promise anything.

Current cart (id: kg): {json.dumps(cart)}

Return ONLY JSON:
{{"intent": "order|rates|cancel|greeting|other", "items": [{{"product": "<id>", "qty": <number>}}], "remove": ["<id>"], "ambiguous": ["<word>"], "reply": "<only for intent other>"}}"""


def groq_chat_json(system: str, user: str) -> dict:
    r = requests.post(
        f"{GROQ_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
        json={"model": GROQ_MODEL, "temperature": 0.1, "max_tokens": 500,
              "response_format": {"type": "json_object"},
              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        timeout=30)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def llm_parse(text: str, cart: dict) -> dict:
    data = groq_chat_json(llm_system_prompt(cart), text)
    res = _empty_parse()
    intent = str(data.get("intent", "other")).lower()
    res["intent"] = intent if intent in ("order", "rates", "cancel", "greeting", "other") else "other"
    for it in data.get("items") or []:
        pid = str(it.get("product", ""))
        if pid not in cfg.PRODUCTS:
            continue
        try:
            q = float(it.get("qty", 1))
        except (TypeError, ValueError):
            q = 1.0
        if q <= 0:
            continue
        if q > cfg.MAX_QTY_PER_ITEM:
            res["too_big"].append(pid)
            continue
        res["items"].append((pid, round(q, 3)))
    res["remove"] = [str(p) for p in (data.get("remove") or []) if str(p) in cfg.PRODUCTS]
    res["ambiguous"] = [ambiguous_options(str(w)) for w in (data.get("ambiguous") or [])]
    res["reply"] = str(data.get("reply") or "")[:600]
    if res["items"] or res["remove"] or res["ambiguous"] or res["too_big"]:
        res["intent"] = "order"
    return res


def llm_available() -> bool:
    return bool(GROQ_API_KEY) and not DISABLE_LLM


def parse_message(text: str, cart: dict, source: str = "text") -> dict:
    """Typed text: pehle rules (tez, pakka). Voice: pehle LLM (noisy transcript behtar samajhta hai)."""
    if source == "text":
        res = rule_parse(text)
        if res["intent"] != "other" or not llm_available():
            return res
    if llm_available():
        try:
            return llm_parse(text, cart)
        except Exception as e:  # network, rate limit, bad JSON...
            log.warning("LLM parse failed (%s) - rules use kar raha hun", e)
    return rule_parse(text)


# ------------------------------------------------------------------ small intent helpers
_YES = {"haan", "han", "haa", "ha", "ji", "jee", "yes", "y", "ok", "okay", "theek", "thik",
        "confirm", "bilkul", "done", "hanji", "haanji", "kardo", "karo", "ہاں", "جی", "ٹھیک", "کنفرم"}
_NO = {"nahi", "nahin", "nhi", "no", "na", "نہیں", "نہ"}
_ONLINE = re.compile(r"(online|easy\s*paisa|easypaisa|jazz\s*cash|jazzcash|bank|transfer|account|ایزی|جاز)")
_COD = re.compile(r"((?<!\w)(cod|cash)(?!\w)|cash on delivery|delivery\s*(par|pe|per|py)|کیش)")


def is_yes(text: str) -> bool:
    t = norm_text(text)
    toks = re.findall(r"\w+", t)
    if not toks or len(toks) > 4 or find_products(t) or re.search(r"\d", t):
        return False
    if any(x in _NO for x in toks):
        return False
    return any(x in _YES for x in toks) or bool(re.search(r"(?<!\w)kar\s*do(?!\w)", t))


def is_no(text: str) -> bool:
    toks = re.findall(r"\w+", norm_text(text))
    return bool(toks) and len(toks) <= 3 and any(x in _NO for x in toks)


def detect_payment(text: str) -> str | None:
    t = norm_text(text)
    if _ONLINE.search(t):
        return "online"
    if _COD.search(t):
        return "cod"
    return None


def is_cancel_all(text: str) -> bool:
    t = norm_text(text)
    return bool(_CANCEL.search(t)) and not find_products(t)


# ------------------------------------------------------------------ order flow
def cancel_draft(s: dict) -> None:
    s["cart"], s["state"] = {}, "idle"
    save_session(s)
    send_text(s["phone"], "Theek hai, order cancel kar diya. Dobara order ke liye bas likh dein 🙏")


def advance(s: dict) -> None:
    """Cart ki halat dekh kar customer se agla qadam poochta hai."""
    phone = s["phone"]
    if not s["cart"]:
        s["state"] = "idle"
        save_session(s)
        send_text(phone, "Aap ka order abhi khali hai. Kya mangwana hai? 🙂\n\n" + rates_text())
        return
    lines, subtotal = price_cart(s["cart"])
    if subtotal < cfg.MIN_ORDER:
        s["state"] = "collecting"
        save_session(s)
        rows = "\n".join(f"• {l['name']}: {fmt_qty(l['qty'])} kg = {rs(l['amount'])}" for l in lines)
        send_text(phone, f"Aap ka ab tak ka order:\n{rows}\n\nItems total: {rs(subtotal)}\n\n"
                         f"Minimum order {rs(cfg.MIN_ORDER)} hai — {rs(cfg.MIN_ORDER - subtotal)} ka "
                         f"aur add kar dein.")
        return
    if s.get("lat") is None:
        s["state"] = "collecting"
        save_session(s)
        send_text(phone, "📍 Delivery ke liye apni *location* bhejein:\n"
                         "WhatsApp mein 📎 (attach) → Location → *Send your current location*.\n"
                         "(Kisi aur jagah delivery chahiye to wahan ki location pin bhej dein.)")
        return
    km = road_km(s["lat"], s["lng"])
    if cfg.MAX_DELIVERY_KM and km > cfg.MAX_DELIVERY_KM:
        s["state"] = "collecting"
        save_session(s)
        send_text(phone, f"Maazrat, aap ki location ({km:g} km) hamari delivery range se bahar hai. "
                         f"Madad ke liye call karein: {cfg.SHOP_PHONE}")
        return
    if not s.get("address"):
        s["state"] = "awaiting_address"
        save_session(s)
        send_text(phone, "Shukriya! Ab apna *address* likh dein (ghar/dukan number, gali, mohalla, "
                         "koi nishani) taake delivery wala asaani se pahunch sake.")
        return
    charge = delivery_charge(km)
    total = subtotal + charge
    out = ["📋 *Aap ka order*"]
    out += [f"• {l['name']}: {fmt_qty(l['qty'])} kg × {rs(l['price'])} = {rs(l['amount'])}" for l in lines]
    out += ["", f"Items: {rs(subtotal)}",
            f"Delivery ({km:g} km): " + ("FREE ✅" if charge == 0 else rs(charge)),
            f"*Total: {rs(total)}*", "", f"📍 {s['address']}",
            "(Address galat ho to nayi location pin bhej dein. Items badalne hon to naya likh dein.)",
            "", "Kya order confirm karein?"]
    s["state"] = "awaiting_confirm"
    save_session(s)
    send_buttons(phone, "\n".join(out), [("confirm_yes", "Haan, confirm"), ("confirm_no", "Change karna hai")])


def ask_payment_method(s: dict) -> None:
    lines, subtotal = price_cart(s["cart"])
    if not s["cart"] or s.get("lat") is None or not s.get("address"):
        advance(s)
        return
    total = subtotal + delivery_charge(road_km(s["lat"], s["lng"]))
    s["state"] = "awaiting_payment_method"
    save_session(s)
    send_buttons(s["phone"], f"Total: *{rs(total)}*\nPayment kaise karein ge?",
                 [("pay_cod", "Cash on Delivery"), ("pay_online", "Online Payment")])


def create_order(s: dict, method: str) -> int:
    lines, subtotal = price_cart(s["cart"])
    km = road_km(s["lat"], s["lng"])
    charge = delivery_charge(km)
    status = "awaiting_proof" if method == "online" else "new"
    con = db()
    cur = con.execute(
        "INSERT INTO orders(phone,name,items,subtotal,delivery_charge,total,distance_km,lat,lng,address,"
        "payment_method,status,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (s["phone"], s.get("name"), json.dumps(lines, ensure_ascii=False), subtotal, charge,
         subtotal + charge, km, s["lat"], s["lng"], s["address"], method, status, now_iso(), now_iso()))
    con.commit()
    oid = cur.lastrowid
    con.close()
    return oid


def delivery_text(o: dict) -> str:
    items = json.loads(o["items"])
    rows = "\n".join(f"• {i['name']} — {fmt_qty(i['qty'])} kg" for i in items)
    pay = (f"💵 Cash lena hai: {rs(o['total'])}" if o["payment_method"] == "cod"
           else "✅ Online payment ho chuki — cash nahi lena")
    return (f"🚚 *Naya order #{o['id']}*\n"
            f"👤 {o['name'] or 'Customer'} — +{o['phone']}\n\n{rows}\n\n"
            f"Total: {rs(o['total'])}\n{pay}\n\n"
            f"📍 {o['address']}\n🗺 https://maps.google.com/?q={o['lat']},{o['lng']}\n"
            f"Distance: {o['distance_km']:g} km\n\n"
            f"Deliver ho jaye to likhein: delivered {o['id']}")


def dispatch_order(order_id: int) -> None:
    o = get_order(order_id)
    if not o:
        return
    set_order(order_id, status="dispatched")
    text = delivery_text(o)
    if DELIVERY:
        if not send_text(DELIVERY, text):
            send_text(OWNER, f"⚠️ Delivery wale ko message nahi ja saka (order #{order_id}). "
                             f"Wo pehle is number par 'hi' bhej de, ya khud detail bhej dein:\n\n{text}")
    if OWNER and OWNER != DELIVERY:
        send_text(OWNER, ("✅ Order dispatch hua\n\n" if DELIVERY else "✅ Naya order (delivery number set nahi)\n\n") + text)


def choose_payment(s: dict, method: str) -> None:
    if not s["cart"] or s.get("lat") is None or not s.get("address"):
        advance(s)
        return
    oid = create_order(s, method)
    o = get_order(oid)
    phone = s["phone"]
    s["cart"], s["order_id"] = {}, oid
    if method == "cod":
        s["state"] = "done"
        save_session(s)
        send_text(phone, f"✅ *Order #{oid} confirm ho gaya!*\nPayment: delivery par cash — {rs(o['total'])}\n"
                         f"Delivery wala jald aap se rabta karega. Shukriya 🙏")
        dispatch_order(oid)
    else:
        s["state"] = "awaiting_proof"
        save_session(s)
        accts = "\n".join(
            f"• {a['label']}: *{a['number']}*" + (f" ({a['title']})" if a.get("title") else "")
            for a in cfg.PAYMENT_ACCOUNTS)
        send_text(phone, f"✅ *Order #{oid} note ho gaya.*\n\n💳 *{rs(o['total'])}* in mein se kisi account par bhejein:\n"
                         f"{accts}\n\nPayment karke uska *screenshot yahan bhej dein* 📸. "
                         f"Payment verify hote hi order dispatch ho jayega.\n"
                         f"(Cash on delivery chahiye to 'cod' likhein, cancel ke liye 'cancel'.)")


def handle_customer_text(phone: str, name: str, text: str, source: str = "text") -> None:
    text = (text or "").strip()[:1000]
    if not text:
        return
    s = get_session(phone, name)
    state = s["state"]

    if state == "awaiting_proof" and s.get("order_id"):
        oid = s["order_id"]
        if detect_payment(text) == "cod" and not _ONLINE.search(norm_text(text)):
            set_order(oid, payment_method="cod")
            s["state"] = "done"
            save_session(s)
            send_text(phone, f"Theek hai, order #{oid} ab cash on delivery hai ✅")
            dispatch_order(oid)
        elif is_cancel_all(text):
            set_order(oid, status="cancelled")
            s["state"] = "idle"
            save_session(s)
            send_text(phone, f"Order #{oid} cancel kar diya. Dobara order ke liye bas likh dein 🙏")
            send_text(OWNER, f"❌ Customer ne order #{oid} cancel kar diya (+{phone}).")
        else:
            send_text(phone, "Payment ka *screenshot* bhej dein 📸. Cash on delivery ke liye 'cod', "
                             "cancel ke liye 'cancel' likhein.")
        return

    if state == "awaiting_payment_method":
        pm = detect_payment(text)
        if pm:
            choose_payment(s, pm)
        elif is_cancel_all(text):
            cancel_draft(s)
        else:
            ask_payment_method(s)
        return

    if state == "awaiting_address":
        if is_cancel_all(text):
            cancel_draft(s)
            return
        s["address"] = text[:300]
        save_session(s)
        advance(s)
        return

    if state == "awaiting_confirm" and is_yes(text):
        ask_payment_method(s)
        return

    parsed = parse_message(text, s["cart"], source)
    apply_parsed(s, parsed, text)


def apply_parsed(s: dict, parsed: dict, text: str) -> None:
    phone = s["phone"]
    if parsed["intent"] == "cancel" and not parsed["items"]:
        cancel_draft(s)
        return
    if parsed["too_big"]:
        names = ", ".join(cfg.PRODUCTS[p]["name"] for p in parsed["too_big"])
        send_text(phone, f"{names} ki itni zyada quantity ke liye seedha call karein: {cfg.SHOP_PHONE} 🙏")
    changed = bool(parsed["items"] or parsed["remove"])
    if changed:
        if s["state"] in ("done", "idle"):
            s["cart"] = {}
        for pid, qty in parsed["items"]:
            s["cart"][pid] = qty
        for pid in parsed["remove"]:
            s["cart"].pop(pid, None)
    for opts in parsed["ambiguous"]:
        listing = "\n".join(f"• {cfg.PRODUCTS[p]['name']} ({rs(cfg.PRODUCTS[p]['price'])}/kg)" for p in opts)
        send_text(phone, f"Aap ko in mein se kaun sa chahiye?\n{listing}\n\nPoora naam likh dein, jaise: "
                         f"*1 kilo {cfg.PRODUCTS[opts[0]]['name']}*")
    if changed:
        s["state"] = "collecting"
        save_session(s)
        advance(s)
        return
    if parsed["ambiguous"] or parsed["too_big"]:
        save_session(s)
        return
    intent = parsed["intent"]
    if intent == "rates":
        send_text(phone, menu_text())
    elif intent == "greeting":
        send_text(phone, f"Assalam o Alaikum! 🙏 *{cfg.SHOP_NAME}* mein khush aamdeed.\n\n" + menu_text())
    elif s["state"] == "awaiting_confirm" and is_no(text):
        s["state"] = "collecting"
        save_session(s)
        send_text(phone, "Theek hai — kya change karna hai? Naya item/quantity likh dein "
                         "(jaise: *doodh 3 kilo*), ya order cancel karne ke liye 'cancel' likhein.")
    elif parsed["reply"]:
        send_text(phone, parsed["reply"])
    else:
        send_text(phone, "Maaf kijiye, main samajh nahi saka. 🙏\n\n" + menu_text())


def handle_location(phone: str, name: str, lat: float, lng: float) -> None:
    s = get_session(phone, name)
    if s["state"] == "awaiting_proof":
        send_text(phone, f"Aap ka order #{s.get('order_id')} pehle hi confirm ho chuka hai. "
                         f"Location badalni ho to call karein: {cfg.SHOP_PHONE}")
        return
    s["lat"], s["lng"], s["address"] = lat, lng, None  # nayi pin = nayi address
    if not s["cart"]:
        s["state"] = "idle"
        save_session(s)
        send_text(phone, "📍 Location mil gayi. Ab order bata dein — likh kar ya voice note 🎤 mein.")
        return
    s["state"] = "collecting"
    save_session(s)
    advance(s)


def handle_button(phone: str, name: str, bid: str) -> None:
    s = get_session(phone, name)
    if bid == "confirm_yes" and s["state"] == "awaiting_confirm":
        ask_payment_method(s)
    elif bid == "confirm_no" and s["state"] == "awaiting_confirm":
        s["state"] = "collecting"
        save_session(s)
        send_text(phone, "Theek hai — kya change karna hai? Naya item/quantity likh dein "
                         "(jaise: *doodh 3 kilo*), ya 'cancel' likhein.")
    elif bid in ("pay_cod", "pay_online") and s["state"] == "awaiting_payment_method":
        choose_payment(s, "cod" if bid == "pay_cod" else "online")
    else:
        send_text(phone, "Ye option ab active nahi hai. Naya order likh dein 🙂")


def handle_image(phone: str, name: str, image: dict) -> None:
    s = get_session(phone, name)
    oid = s.get("order_id")
    if s["state"] == "awaiting_proof" and oid:
        o = get_order(oid)
        set_order(oid, status="proof_received")
        send_text(phone, "Screenshot mil gaya 🙏 Payment verify hote hi order dispatch ho jayega.")
        note = (f"💰 *Payment screenshot — Order #{oid}*\nCustomer: {o['name'] or '-'} (+{phone})\n"
                f"Amount: {rs(o['total'])}\n\nApni app mein payment check karke likhein:\n"
                f"approve {oid}   ya   reject {oid}")
        send_text(OWNER, note)
        if image.get("id"):
            send_image_by_id(OWNER, image["id"], f"Order #{oid} — {rs(o['total'])}")
    else:
        send_text(phone, "Tasveer mil gayi. Order dene ke liye likh dein ya voice note 🎤 bhej dein.")


def handle_audio(phone: str, name: str, audio: dict) -> None:
    if not llm_available():
        send_text(phone, "Abhi voice note samajhne ki sahulat band hai. Meharbani karke likh kar bata dein 🙏")
        return
    try:
        data, mime = download_media(audio["id"])
        text = transcribe(data, mime)
    except Exception as e:
        log.warning("voice failed: %s", e)
        send_text(phone, "Voice note samajh nahi aaya 🙏 Dobara bhej dein, ya likh kar bata dein.")
        return
    handle_voice_transcript(phone, name, text)


def handle_voice_transcript(phone: str, name: str, text: str) -> None:
    if not text:
        send_text(phone, "Voice note saaf sunayi nahi diya 🙏 Dobara bhej dein, ya likh kar bata dein.")
        return
    send_text(phone, f"🎤 Maine suna: «{text[:300]}»")
    handle_customer_text(phone, name, text, source="voice")


# ------------------------------------------------------------------ staff (owner / delivery)
_STAFF_CMD = re.compile(r"^(approve|reject|delivered|cancel)\s*#?\s*(\d+)\s*$")


def staff_command(sender: str, text: str) -> bool:
    is_owner = bool(OWNER) and sender == OWNER
    is_delivery = bool(DELIVERY) and sender == DELIVERY
    if not (is_owner or is_delivery):
        return False
    t = norm_text(text)
    m = _STAFF_CMD.match(t)
    if m:
        cmd, oid = m.group(1), int(m.group(2))
        o = get_order(oid)
        if not o:
            send_text(sender, f"Order #{oid} nahi mila.")
            return True
        if cmd == "delivered":
            if o["status"] != "dispatched":
                send_text(sender, f"Order #{oid} ki status '{o['status']}' hai — delivered nahi ho sakta.")
                return True
            set_order(oid, status="delivered")
            send_text(o["phone"], f"✅ Order #{oid} deliver ho gaya. Shukriya, dobara order zaroor dein 🙏")
            send_text(sender, f"Order #{oid} delivered mark ho gaya ✅")
            if OWNER and sender != OWNER:
                send_text(OWNER, f"✅ Order #{oid} deliver ho gaya ({o['name'] or o['phone']}).")
            return True
        if not is_owner:
            send_text(sender, "Ye command aap ke liye nahi hai. Order complete karne ke liye: delivered <number>")
            return True
        if cmd == "approve":
            if o["status"] not in ("awaiting_proof", "proof_received"):
                send_text(sender, f"Order #{oid} ki status '{o['status']}' hai.")
                return True
            ok = send_text(o["phone"], f"✅ Payment mil gayi, shukriya! Order #{oid} dispatch ho raha hai 🚚")
            dispatch_order(oid)
            send_text(sender, f"Order #{oid} approve ho gaya, delivery ko bhej diya ✅" +
                      ("" if ok else "\n⚠️ Customer ko message nahi ja saka (24 ghante guzar gaye?)"))
        elif cmd == "reject":
            if o["status"] not in ("awaiting_proof", "proof_received"):
                send_text(sender, f"Order #{oid} ki status '{o['status']}' hai.")
                return True
            set_order(oid, status="awaiting_proof")
            send_text(o["phone"], f"Order #{oid}: payment abhi tak nazar nahi aayi. Dobara screenshot bhej dein, "
                                  f"ya cash on delivery ke liye 'cod' likhein.")
            send_text(sender, f"Order #{oid} reject — customer ko bata diya.")
        elif cmd == "cancel":
            set_order(oid, status="cancelled")
            send_text(o["phone"], f"Order #{oid} cancel kar diya gaya hai. Madad ke liye call karein: {cfg.SHOP_PHONE}")
            send_text(sender, f"Order #{oid} cancel ho gaya.")
        return True
    if is_owner and t in ("orders", "order", "pending"):
        con = db()
        rows = con.execute("SELECT id,name,phone,total,status,payment_method FROM orders "
                           "WHERE status NOT IN ('delivered','cancelled') ORDER BY id DESC LIMIT 15").fetchall()
        con.close()
        msg = "📦 *Active orders*\n" + "\n".join(
            f"#{r['id']} {r['name'] or r['phone']} — {rs(r['total'])} — {r['status']} ({r['payment_method']})"
            for r in rows) if rows else "Koi active order nahi."
        send_text(sender, msg)
        return True
    if is_owner and t in ("help", "commands"):
        send_text(sender, "Owner commands:\napprove <no> — payment theek, dispatch karo\nreject <no> — payment nahi aayi\n"
                          "delivered <no> — deliver ho gaya\ncancel <no> — order cancel\norders — active orders")
        return True
    if is_delivery and not is_owner:
        send_text(sender, "Order complete karne ke liye likhein: delivered <order number> (jaise: delivered 12)")
        return True
    return False


# ------------------------------------------------------------------ webhook plumbing
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def phone_lock(phone: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(phone, threading.Lock())


def process_message(m: dict, name: str = "") -> None:
    mid = m.get("id", "")
    if mid and already_seen(mid):
        return
    sender = norm_phone(m.get("from", ""))
    typ = m.get("type")
    with phone_lock(sender):
        try:
            if typ == "text":
                body = m["text"]["body"]
                if not staff_command(sender, body):
                    handle_customer_text(sender, name, body)
            elif typ == "audio":
                handle_audio(sender, name, m["audio"])
            elif typ == "location":
                loc = m["location"]
                handle_location(sender, name, float(loc["latitude"]), float(loc["longitude"]))
            elif typ == "image":
                handle_image(sender, name, m["image"])
            elif typ == "interactive":
                inter = m["interactive"]
                bid = (inter.get("button_reply") or inter.get("list_reply") or {}).get("id", "")
                handle_button(sender, name, bid)
            else:
                send_text(sender, "Maazrat, main sirf text, voice note ya location samajh sakta hun 🙏")
        except Exception:
            log.exception("message handling failed")
            send_text(sender, f"Maazrat, kuch masla aa gaya. Thori der baad dobara try karein ya call karein: "
                              f"{cfg.SHOP_PHONE}")


def verify_signature(raw: bytes, header: str) -> bool:
    if not APP_SECRET:
        return DRY_RUN  # live mode mein secret ke bina kuch qabool nahi
    expected = "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")


app = Flask(__name__)


@app.get("/")
def health():
    return jsonify({"ok": True, "shop": cfg.SHOP_NAME, "dry_run": DRY_RUN, "llm": llm_available()})


@app.get("/webhook")
def webhook_verify():
    token = request.args.get("hub.verify_token", "")
    if (request.args.get("hub.mode") == "subscribe" and VERIFY_TOKEN
            and hmac.compare_digest(token, VERIFY_TOKEN)):
        return request.args.get("hub.challenge", ""), 200
    return "forbidden", 403


@app.post("/webhook")
def webhook_receive():
    raw = request.get_data()
    if not verify_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
        return "bad signature", 403
    data = request.get_json(silent=True) or {}
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "") for c in v.get("contacts", [])}
            for m in v.get("messages", []):
                threading.Thread(target=process_message, args=(m, names.get(m.get("from"), "")),
                                 daemon=True).start()
    return "ok", 200  # Meta ko foran 200 chahiye, kaam background mein hota hai


def config_problems() -> list[str]:
    p = []
    if not (cfg.SHOP_LAT and cfg.SHOP_LNG):
        p.append("SHOP_LAT / SHOP_LNG .env mein likhein (dukan ki location) — delivery charge ke liye zaroori")
    if not OWNER:
        p.append("OWNER_PHONE .env mein likhein")
    if not DRY_RUN:
        if not VERIFY_TOKEN:
            p.append("WEBHOOK_VERIFY_TOKEN set karein")
        if not APP_SECRET:
            p.append("META_APP_SECRET set karein (bina is ke webhook sab reject karega)")
    return p


init_db()

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    problems = config_problems()
    for line in problems:
        log.error("CONFIG: %s", line)
    if any("SHOP_LAT" in x for x in problems):
        sys.exit(1)
    if DRY_RUN:
        log.warning("WhatsApp keys nahi mile — DRY-RUN mode: messages sirf screen par dikhenge.")
    if not llm_available():
        log.warning("GROQ_API_KEY nahi hai — voice note band, text rule-based samjha jayega.")
    port = int(os.getenv("PORT", "8000"))
    try:
        from waitress import serve
        log.info("Bot chal raha hai: http://0.0.0.0:%s  (webhook: /webhook)", port)
        serve(app, host="0.0.0.0", port=port, threads=8)
    except ImportError:
        app.run(host="0.0.0.0", port=port)
