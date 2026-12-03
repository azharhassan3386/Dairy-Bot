"""
BUSINESS SETTINGS
-----------------
Rates, minimum order aur delivery ke rules sirf yahan badlein.
Baqi bot ka code (whatsapp_bot.py) ko chherne ki zaroorat nahi.
"""
import os

from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------- dukan
SHOP_NAME = os.getenv("SHOP_NAME", "Meri Dairy")  # <-- apni dairy ka naam likhein
SHOP_PHONE = os.getenv("SHOP_PHONE", "0302 6981839")  # customers ko dikhaya jata hai

# Online payment par customer ko ye account dikhaya jata hai.
# "title" mein account ka naam likh dein (jaise "Muhammad Azhar"), ya khali chhor dein.
PAYMENT_ACCOUNTS = [
    {"label": "JazzCash / Easypaisa", "number": "0302 6981839", "title": ""},
]

# Dukan ki location (Google Maps par dukan par long-press karke coordinates copy karein).
# .env file mein SHOP_LAT aur SHOP_LNG likhein.
SHOP_LAT = float(os.getenv("SHOP_LAT", "0") or 0)
SHOP_LNG = float(os.getenv("SHOP_LNG", "0") or 0)

# ---------------------------------------------------------------- rules
MIN_ORDER = 1000  # items ka total is se kam ho to order nahi liya jayega (Rs)

FREE_DELIVERY_KM = 5  # itne km tak delivery free
PER_KM_CHARGE = 50  # uske baad per km charge (Rs)

# "excess": sirf free limit ke baad ke km par charge (8 km -> 3 km ka = Rs 150)
# "total" : poori distance par charge (8 km -> 8 km ka = Rs 400)
CHARGE_MODE = "excess"

# Seedhi (hawai) distance ko sadak ki distance banane ke liye. 1.3 = 30% zyada.
ROAD_FACTOR = 1.3

MAX_DELIVERY_KM = None  # kuch bhi (jaise 25) likhein to us se door delivery nahi hogi
MAX_QTY_PER_ITEM = 100  # ek item ki is se zyada quantity par seedha call karne ko kaha jayega

# ---------------------------------------------------------------- products
# price = Rs per kg.  aliases = customer jo naam likh/bol sakta hai.
PRODUCTS = {
    "milk": {
        "name": "Doodh",
        "price": 250,
        "aliases": ["doodh", "dudh", "dood", "milk", "دودھ"],
    },
    "makhan": {
        "name": "Makhan",
        "price": 3000,
        "aliases": ["makhan", "makkhan", "makhn", "butter", "مکھن"],
    },
    "buff_ghee": {
        "name": "Buff Desi Ghee",
        "price": 6000,
        "aliases": [
            "buff desi ghee", "buff ghee", "buffalo desi ghee", "buffalo ghee",
            "bhains desi ghee", "bhains ghee", "bhens ghee", "bhains ka ghee",
            "buff ghi", "بھینس کا گھی", "بھینس گھی",
        ],
    },
    "cow_ghee": {
        "name": "Cow Desi Ghee",
        "price": 5500,
        "aliases": [
            "cow desi ghee", "cow ghee", "gaye ghee", "gai ghee", "gay ghee",
            "gaye ka ghee", "gai ka ghee", "cow ghi", "گائے کا گھی", "گائے گھی",
        ],
    },
    "yogurt": {
        "name": "Dahi (Yogurt)",
        "price": 300,
        "aliases": ["yogurt", "yoghurt", "dahi", "dehi", "curd", "دہی"],
    },
    "buttermilk": {
        "name": "Butter Milk (Lassi)",
        "price": 350,
        "aliases": [
            "butter milk", "buttermilk", "lassi", "lasi", "chaach", "chhaach",
            "chach", "لسی", "چھاچھ",
        ],
    },
    "pehlwani_milk": {
        "name": "Pehlwani Milk",
        "price": 400,
        "aliases": [
            "pehlwani milk", "pehwani milk", "pahalwani milk", "pehalwani milk",
            "pehlwani doodh", "pehwani doodh", "pahalwani doodh", "پہلوانی دودھ",
        ],
    },
    "pehlwani_lassi": {
        "name": "Pehlwani Lassi",
        "price": 450,
        "aliases": [
            "pehlwani lassi", "pehwani lassi", "pahalwani lassi", "pehalwani lassi",
            "پہلوانی لسی",
        ],
    },
    "special_pehlwani": {
        "name": "Special Pehlwani (Doodh + Lassi)",
        "price": 500,
        "aliases": [
            "special pehlwani", "special pehwani", "special pahalwani",
            "special pehalwani", "pehlwani special", "pehwani special", "سپیشل پہلوانی",
        ],
    },
}

# Aise lafz jin se pata nahi chalta kaun sa product hai -> bot customer se poochega.
AMBIGUOUS = {
    "ghee": ["buff_ghee", "cow_ghee"],
    "ghi": ["buff_ghee", "cow_ghee"],
    "desi ghee": ["buff_ghee", "cow_ghee"],
    "desi ghi": ["buff_ghee", "cow_ghee"],
    "گھی": ["buff_ghee", "cow_ghee"],
    "pehlwani": ["pehlwani_milk", "pehlwani_lassi", "special_pehlwani"],
    "pehwani": ["pehlwani_milk", "pehlwani_lassi", "special_pehlwani"],
    "pahalwani": ["pehlwani_milk", "pehlwani_lassi", "special_pehlwani"],
    "pehalwani": ["pehlwani_milk", "pehlwani_lassi", "special_pehlwani"],
    "پہلوانی": ["pehlwani_milk", "pehlwani_lassi", "special_pehlwani"],
}
