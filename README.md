# WhatsApp Dairy Order Bot

Customer text ya voice note bhejta hai → bot rates batata hai, order samajhta hai, location se delivery
charge lagata hai, confirm karwata hai, payment (COD / online) leta hai, aur delivery wale ko
customer ka naam, number, order, address aur map link bhej deta hai.

## Files
| File | Kaam |
|---|---|
| `business_config.py` | **Rates, minimum order, delivery rules, payment number** — yahan badlein |
| `whatsapp_bot.py` | Bot ka asli code (isko chherne ki zaroorat nahi) |
| `simulate.py` | Bina WhatsApp ke computer par test |
| `test_bot.py` | Automatic tests (`python test_bot.py`) |
| `.env.example` | Keys/numbers ka namoona — copy karke `.env` banayein |

## 1. Computer par test (WhatsApp ke bina)
```
pip install -r requirements.txt
copy .env.example .env        (Windows)   # phir .env kholkar values likhein
python simulate.py
```
`.env` mein kam az kam `SHOP_LAT` aur `SHOP_LNG` (dukan ki location) likhein. Simulator mein customer ban
kar order likhein, `/loc far` se location bhejein, `/as owner` / `/as delivery` se baqi logon ki taraf se
likhein. `GROQ_API_KEY` ho to AI bhi use hoga, warna bot rules se text samjhta hai.

## 2. Asli WhatsApp se jorna (Meta WhatsApp Cloud API)
1. developers.facebook.com par app banayein → *WhatsApp* product add karein.
2. Wahan se **Phone number ID**, **Access token** aur (App settings → Basic) **App secret** lein → `.env` mein.
3. `WEBHOOK_VERIFY_TOKEN` mein koi bhi lamba lafz likhein.
4. Bot chalayein: `python whatsapp_bot.py`
5. Bot ko internet par public HTTPS address chahiye. Test ke liye `cloudflared tunnel --url http://localhost:8000`
   ya ngrok; hamesha chalane ke liye VPS / Render / Railway.
6. Meta ke Webhook form mein `https://<aap-ka-address>/webhook` aur wahi verify token likhein, aur
   *messages* subscribe karein.

**Zaroori:** Cloud API wala number us number se alag hona chahiye jo aap normal WhatsApp/WhatsApp Business app
mein chala rahe hain (ya wo number app se hata dena parta hai). Test ke liye Meta ka free test number milta hai.

## 3. Roz ka istemal
Owner (aap) ko WhatsApp par ye commands:
- `approve 12` — online payment theek hai, delivery ko bhej do
- `reject 12` — payment nahi aayi, customer se dobara screenshot maango
- `delivered 12` — deliver ho gaya (delivery wala bhi likh sakta hai)
- `cancel 12`, `orders` (active orders), `help`

**24 ghante wali pabandi:** WhatsApp business ko sirf us bande ko free message bhejne deta hai jis ne pichle
24 ghante mein bot ko message kiya ho. Is liye aap aur delivery wala subah bot ke number par ek baar "hi"
bhej dein. Warna Meta se ek approved template banwa kar `STAFF_TEMPLATE_NAME` mein likh dein.

## Rules jo set hain
- Minimum order Rs 1,000 (items ka total)
- Delivery 5 km tak free; uske baad Rs 50 per km — **sirf 5 km ke baad wale hisse par** (8 km = 3 km × 50 = Rs 150).
  Poori distance par lagwana ho to `business_config.py` mein `CHARGE_MODE = "total"`.
- Distance = dukan se customer ki location pin tak seedhi doori × 1.3 (sadak ke andaze ke liye).
  `ROAD_FACTOR` badal sakte hain.
- Adhoora km poora km ginta hai.

## Payment ka tareeqa
Bot khud paise receive nahi karta. Online ka matlab: customer aap ke JazzCash/Easypaisa number par bhejta hai,
screenshot bot ko deta hai, bot aap ko alert karta hai, aap apni app mein check karke `approve <no>` likhte hain,
tab delivery wale ko order jata hai. COD par order foran delivery wale ko chala jata hai.
