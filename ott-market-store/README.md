# 🛒 OTT MARKET Store

Premium OTT aur digital products bechne ke liye ready website.
Frontend + backend dono included hain, payment seedha Telegram se hota hai.

## Features

- **Store page** — product cards, search, category filter, cart
- **Checkout** — naam + Telegram/WhatsApp contact ke saath order, Order ID auto banti hai
- **Telegram payment** — order ke baad customer ko "Telegram Par Payment Karo" button milta hai, bot invoice bhejta hai, UPI/card se payment Telegram ke andar hi ho jata hai, order apne aap **PAID** mark ho jata hai
- **Backend API** — products aur orders server par save hote hain, total server khud calculate karta hai
- **Admin panel** (`/admin.html`) — secure login, product add/edit/delete, orders aur payment status
- **Notification** — naya order aur payment aane par admin ko Telegram par message
- Mobile friendly dark design

## Security (hard wali)

- Admin password production mein kam se kam 16 character ka hona chahiye, warna admin panel band rahega. Sabse safe: `npm run hash-password` se hash banao aur Render mein `ADMIN_PASSWORD_HASH` set karo — asli password kahin save hi nahi hota
- Login par rate limit: 5 galat try ke baad 15 minute lock, har galat try par delay
- **Admin login OTP (Telegram)** — password sahi hone ke baad 6-digit OTP Telegram par aata hai, bina OTP session nahi milta. OTP server par sirf hash mein rehta hai, 5 minute mein expire, 5 galat try par band, ek OTP sirf ek baar chalta hai. OTP bhejna fail ho to login hi band (fail-closed)
- Session cookie HttpOnly + SameSite=Strict + Secure, server par sirf token ka hash, 8 ghante mein expire
- Har admin badlav par CSRF token check
- XSS protection: saara user data escape hota hai, CSP header inline script band karta hai
- Security headers: CSP, HSTS, frame band (clickjacking), MIME sniff band
- Order spam protection: rate limit + honeypot field
- Price/total hamesha server calculate karta hai, customer browser se price badal nahi sakta
- Telegram webhook secret token se verify hota hai, payment payload HMAC signature ke saath, amount dobara check karke hi order PAID hota hai, duplicate webhook se double entry nahi hoti
- Koi bahari library nahi, isliye supply-chain attack ka raasta hi nahi
- Data file atomic write hoti hai, sirf `public/` folder hi bahar dikhta hai, path traversal band

Phir bhi yaad rakho: koi bhi system 100% uncrackable nahi hota. Sabse bada risk password leak hona hai. Isliye:
- Admin password lamba aur alag rakho, kisi ko mat bhejo
- GitHub aur Render account par **2FA (two-step verification)** on karo
- Bot token aur provider token sirf Render ke environment variables mein rakho, code/chat mein kabhi nahi

## Telegram payment setup (ek baar)

1. Telegram par **@BotFather** se ek **naya bot** banao (purana bot mat use karo, uska kaam alag hai). Bot ka token aur username note karo.
2. BotFather mein `/mybots` → apna bot → **Payments** → ek payment provider choose karo (India ke liye Razorpay aam hai) aur wahan apna provider account connect karo. Wahan se **provider token** milega.
   - Provider account ke liye KYC/bank details lag sakti hain, ye provider ki shart hai.
   - Pehle provider ka **test token** use karke test payment karke dekho, phir live token lagao.
3. Render ke environment variables mein ye set karo:
   - `TELEGRAM_BOT_TOKEN` — naye bot ka token
   - `TELEGRAM_BOT_USERNAME` — bot ka username, bina @ ke
   - `TELEGRAM_PAYMENT_PROVIDER_TOKEN` — BotFather se mila provider token
   - `TELEGRAM_WEBHOOK_SECRET` — khud se banaya lamba random text (32+ character)
   - `ADMIN_TELEGRAM_CHAT_ID` — tumhari Telegram chat ID, notification ke liye (optional)
4. Deploy karo. Server startup par webhook khud set kar dega.
5. Website se ek chhota test order karke payment karke dekho. Order admin panel mein PAID dikhna chahiye.

Jab tak ye env vars set nahi hain, website normal chalegi aur customer ko order copy karke Telegram par bhejne ka button dikhega. Payment button apne aap tabhi aayega jab setup poora hoga.

## Admin login OTP setup (Telegram)

Password ke baad OTP mangne ke liye Render ke environment variables mein ye set karo:

- `ADMIN_TELEGRAM_CHAT_ID` — tumhari apni Telegram chat ID (OTP yahin aayega)
- `ADMIN_OTP_BOT_TOKEN` — OTP bhejne wale bot ka token (optional: ye na do to `TELEGRAM_BOT_TOKEN` wala bot hi OTP bhejega)

Dhyaan do:

- OTP tabhi required hoga jab bot token (upar dono mein se koi ek) **aur** `ADMIN_TELEGRAM_CHAT_ID` dono set hon. Ek bhi missing ho to purana sirf-password login chalega (local preview ke liye theek hai, live par dono set rakho).
- Agar payment bot ka token aur chat ID pehle se set hain, to OTP apne aap on ho jayega — alag se kuch karne ki zaroorat nahi.
- Bot tumhe tabhi message bhej sakta hai jab tumne us bot ko Telegram par pehle `/start` kiya ho. OTP on karne se pehle bot ko ek baar `/start` zaroor karo, warna OTP nahi aayega aur login band rahega (503 error).
- OTP message mein login ki IP aur time bhi aata hai — agar login tumne nahi kiya ho to password turant badlo.

## Apne computer par chalao

```bash
npm start
```

Phir browser mein kholo: http://localhost:3000
Admin panel: http://localhost:3000/admin.html (local default password: `admin123`, live par ye kaam nahi karega)

## Free hosting (Render)

1. Is folder ko GitHub par ek nayi repository mein push karo.
2. [render.com](https://render.com) par jao → **New +** → **Web Service** → apni GitHub repo choose karo.
3. Render `render.yaml` khud padh lega. Plan **Free** rakho.
4. Environment variables set karo (admin password hash + Telegram wale, upar dekho).
5. **Deploy** dabao. Kuch minute mein website live ho jayegi, jaise `https://ott-market-store.onrender.com`

### Free plan ki do baatein

- 15 minute koi visit na kare to site so jati hai, pehla visitor aane par khulne mein ~1 minute lag sakta hai. Telegram webhook aane par bhi site jag jati hai, payment ka message khoyega nahi.
- Orders/products `data/db.json` file mein save hote hain. Render free par redeploy ke baad ye file reset ho sakti hai. Jab orders badhne lagein, tab free Supabase database jodna best rahega — tab tak paid order ki khabar Telegram notification se milti rahegi.

## Product aur price badalna

Website live hone ke baad `/admin.html` par login karke product ki price, naam, plan sab badal sakte ho.
Shuru mein diye gaye product aur price sirf **sample** hain — live karne se pehle apni asli price list dal lena.
