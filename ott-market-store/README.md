# 🛒 OTT MARKET Store

Premium OTT aur digital products bechne ke liye ready website.
Frontend + backend dono included hain, payment seedha Telegram se hota hai.

## Features

- **Store page** — product cards, search, category filter, cart
- **Offer banner** — homepage ke upar Flipkart-style auto-slide banner (4 offers, dots, swipe, click par category filter). Discount % aur price product data se bante hain, isliye admin price badle to banner apne aap sahi ho jata hai
- **Checkout contact** — customer Mobile Number (+91 prefix ke saath, sirf 10 digit) ya Telegram Username (@ prefix) chun sakta hai. Galat/fake number (1234567890, 9999999999 jaisa) frontend aur backend dono par reject hota hai; number hamesha +91XXXXXXXXXX format mein save hota hai, customer khud +91/0 lagaye to duplicate nahi hota
- **Checkout** — naam + Telegram/WhatsApp contact + **Telegram ID (required, @ ke saath ya bina, @username format mein save)** ke saath order, Order ID auto banti hai. Galat Telegram ID (letter se shuru na ho, 5-32 character na ho) par order nahi banta. Customer ki Telegram ID har bill (normal + UPI Approve/Reject), admin panel orders aur customer ke account order history mein dikhti hai, public page par nahi
- **Telegram payment** — order ke baad customer ko "Telegram Par Payment Karo" button milta hai, bot invoice bhejta hai, UPI/card se payment Telegram ke andar hi ho jata hai, order apne aap **PAID** mark ho jata hai
- **Backend API** — products aur orders server par save hote hain, total server khud calculate karta hai
- **Admin panel** (`/admin.html`) — secure login, product add/edit/delete, orders aur payment status
- **Promo codes** — checkout par promo code field, Apply karte hi discount aur naya total dikhta hai, galat code par saaf error. Sample code `WELCOME10` (10% off) ready hai. Admin panel ke **Promo Codes** hisse se naya code banao: naam, percent (%) ya flat ₹ discount, minimum order, max discount, expiry date aur use limit. Discount hamesha server par asli price se banta hai, bill/order notification mein promo aur discount dikhta hai
- **Notification** — naya order aur payment aane par admin ko Telegram par message
- Mobile friendly dark design

## Security (hard wali)

- Admin password production mein kam se kam 16 character ka hona chahiye, warna admin panel band rahega. Sabse safe: `npm run hash-password` se hash banao aur Render mein `ADMIN_PASSWORD_HASH` set karo — asli password kahin save hi nahi hota
- Login par rate limit: 5 galat try ke baad 15 minute lock, har galat try par delay
- **Admin login OTP (Telegram)** — password sahi hone ke baad 6-digit OTP Telegram par aata hai, bina OTP session nahi milta. Verification ke liye OTP server par sirf hash mein rehta hai, 5 minute mein expire, 5 galat try par band, ek OTP sirf ek baar chalta hai. Direct mode mein OTP bhejna fail ho to login hi band (fail-closed). Relay mode mein OTP plaintext sirf server memory mein rehta hai (disk/db/log mein kabhi nahi) aur poller ko sirf ek baar milta hai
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

- Direct mode mein OTP tabhi required hoga jab bot token (upar dono mein se koi ek) **aur** `ADMIN_TELEGRAM_CHAT_ID` dono set hon. Dono mein se ek missing ho aur relay secret bhi na ho (neeche dekho), to purana sirf-password login chalega (local preview ke liye theek hai, live par OTP ka ek mode zaroor on rakho).
- Agar payment bot ka token aur chat ID pehle se set hain, to OTP apne aap on ho jayega — alag se kuch karne ki zaroorat nahi.
- Bot tumhe tabhi message bhej sakta hai jab tumne us bot ko Telegram par pehle `/start` kiya ho. OTP on karne se pehle bot ko ek baar `/start` zaroor karo, warna OTP nahi aayega aur login band rahega (503 error).
- OTP message mein login ki IP aur time bhi aata hai — agar login tumne nahi kiya ho to password turant badlo.

### Relay mode (bot token server par na ho tab)

Jab OTP bot ka token Render/server par nahi rakhna hai (jaise token Muse ke Secure Vault mein hai), to server OTP khud nahi bhejta — ek bahari poller (Muse) pending OTP lekar bot se bhejta hai. Iske liye Render par sirf ye env var chahiye:

- `ADMIN_OTP_RELAY_SECRET` — khud se banaya lamba random secret (kam se kam 32 character). Yehi secret poller ke paas bhi hona chahiye. Code/chat/GitHub mein kabhi mat dalo.

Relay mode mein `ADMIN_TELEGRAM_CHAT_ID` ki zaroorat nahi hai. Kaam aise hota hai:

1. Password sahi hote hi OTP challenge banta hai aur OTP server ki memory mein pending queue mein chala jata hai (5 minute expiry, wahi purane niyam: 5 galat try par band, ek OTP ek hi baar).
2. Poller har ~15 second mein `GET /api/admin/otp/pending` par header `x-otp-relay-secret: <secret>` bhejta hai. Galat ya missing secret par `401` milta hai. Endpoint par rate limit 60 request/minute/IP hai, isliye 15-second wala poller block nahi hota.
3. Jawab: `{ "ok": true, "pending": [ { "challengeId": "...", "otp": "123456", "ip": "...", "createdAt": "<ISO time>", "expiresAt": "<ISO time>" } ] }` — pending khali ho to `pending: []`.
4. Ek OTP pending list mein **sirf ek baar** milta hai; milte hi server use sent mark karke plaintext memory se saaf kar deta hai. Isliye poller ko mila OTP turant Telegram par bhejna chahiye — dobara mangne par nahi milega, phir admin ko password dobara daal kar naya OTP banana padega.
5. Poller band ho ya OTP 5 minute mein na pahunche, to OTP expire ho jata hai aur login nahi hota — password dobara daal kar naya OTP banao.

Dhyaan do — **direct mode pehle chalta hai**: agar bot token (`ADMIN_OTP_BOT_TOKEN` ya `TELEGRAM_BOT_TOKEN`) aur `ADMIN_TELEGRAM_CHAT_ID` dono set hain, to server OTP khud bhejega aur relay pending list hamesha khali rahegi, chahe relay secret bhi set ho. Iska matlab: baad mein payment bot ka token + chat ID set karte hi mode apne aap direct ho jayega aur OTP payment bot se aane lagega, relay bot se nahi.

### Order notification (bill) bhi isi relay se

Har naya order, PAID order aur duplicate payment alert par bill jaisa message (Order ID, customer naam/contact, har item ka plan/qty/price/line total, kul total, payment method/status, IST time) admin ko jata hai:

- **Direct mode** (bot token + `ADMIN_TELEGRAM_CHAT_ID` set hai): server khud Telegram par bhejta hai.
- **Relay mode** (direct bot nahi, lekin `ADMIN_OTP_RELAY_SECRET` set hai): bill server ki memory queue (zyada se zyada 100, usse zyada par sabse purana girta hai) mein rehta hai. Poller `GET /api/admin/notify/pending` par wahi `x-otp-relay-secret` header bhejkar le jata hai — galat/missing secret par `401`, rate limit 60/minute/IP. Jawab: `{ "ok": true, "pending": [ { "id": "...", "text": "<bill>", "time": "<ISO time>" } ] }`. Har notification **sirf ek baar** milti hai (fetch ke baad queue se hat jati hai), isliye poller ko mila bill turant admin ke DM mein bhejna chahiye — channel par kabhi nahi.
- Server restart/redeploy par memory queue saaf ho jati hai, isliye poller ka chalte rehna zaroori hai; order khud admin panel mein hamesha dikhega.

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
- Orders/products `data/db.json` file mein save hote hain. Render free par redeploy ke baad ye file reset ho jati hai, lekin ab **encrypted backup + auto-restore** hai: har badlav ke kuch second baad poora data encrypted karke relay ke through Roy ke private storage channel mein pin ho jata hai (purana DM pin fallback hai), aur redeploy ke baad seed db milte hi pinned backup se data apne aap wapas aa jata hai (settings ki encrypted keys, orders, customers, products/stock, promo — sab). Pin mat hatana, channel private rakho.

## Product aur price badalna

Website live hone ke baad `/admin.html` par login karke product ki price, naam, plan sab badal sakte ho.
Shuru mein diye gaye product aur price sirf **sample** hain — live karne se pehle apni asli price list dal lena.

## Customer account + UPI scanner payment

- **My Account** (`/account.html`) — **Connect with Google = direct login** (verified Gmail par seedha session, OTP nahi manga jata; purana customer mile to wahi account, naya ho to account banta hai, `googleLinked=true`). Email dal kar sign in kare to **Gmail par gaya 6-digit OTP verify karna padega**. OTP 5 minute mein expire, 5 galat try par band, hashed store, rate limit.
- **Fake/temp mail block** — sirf asli `@gmail.com` / `@googlemail.com` chalega, disposable/temp domains blocklist mein hain, Google login mein verified email hi accept hota hai, ek Gmail = ek account (dots/+tag wala roop bhi wahi account), honeypot + timing bot check. Blocked attempts admin panel ke **Blocked / Fake Login Attempts** hisse mein dikhte hain.
- **Account dashboard** — profile, mere orders, payment record/history, order status. Checkout account se juda rehta hai, admin panel mein **Customers** list mein har customer ke orders aur paid total dikhta hai.
- **Customer login required toggle** — admin panel settings mein hai, **default OFF** (guest checkout chalta rahega). Google + email OTP setup poora hone par hi ON karna, phir bina sign-in (Google ya Gmail OTP) ke checkout band ho jayega.
- **UPI scanner payment** — checkout par dynamic QR (amount pehle se bhara) + "Pay with UPI App" button. Website par naam/UPI ID plain text mein nahi dikhta, sirf QR + amount + "Scan with any UPI app". QR par right-click/drag-save roka gaya hai (basic protection; screenshot puri tarah roka nahi ja sakta, aur scan karne par customer ke UPI app mein payee naam dikhega hi — ye UPI ka rule hai).
- **UTR verification** — customer pay karke UTR/transaction ID submit karta hai, duplicate UTR block hai. Bill Approve/Reject button ke saath order bot se Roy ke DM mein jata hai; approve par order **PAID** aur customer account record update, double-approve block. Scanner payment auto-verify nahi hota, isliye manual approve hi sahi rasta hai.
- **Plug-in setup (admin panel)** — UPI ID/payee naam, Google Client ID/secret, email provider (Resend/Brevo/SendGrid API key ya SMTP) sab admin panel ke **Customer Login & UPI Payment Settings** se set hote hain. Keys server par encrypted save hoti hain, wapas sirf masked (••••1234) dikhti hain, chat/browser mein plain kabhi nahi aati.
- **Data safety (permanent)** — Render free par `data/db.json` redeploy par seed par reset hota hai, isliye har badlav (order/customer/settings/product/promo) ke ~10 second baad poora db AES-256-GCM encrypted backup bankar relay (`POST /store/backup`, relay secret) se Roy ke **private storage channel mein pin** hota hai (pinned index se auto-restore dhoondhta hai, purana order-bot DM pin fallback hai); boot par seed db mile to `GET /store/backup/latest` se auto-restore ho jata hai. Seed-only db ka backup kabhi nahi jata, taaki achha pin khali data se na dabe. Encryption key `SESSION_SECRET` se banti hai — use kabhi mat badlo, warna backup/settings keys decrypt nahi hongi. Backup haalat: relay-secret wale `GET /api/admin/relay/backup-status`, turant backup `POST /api/admin/relay/backup-now`. Settings ke env fallback bhi hain (`UPI_ID`, `UPI_PAYEE_NAME`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `EMAIL_PROVIDER`, `EMAIL_API_KEY`, `EMAIL_FROM`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`): Render env mein ye set kar do to redeploy ke baad bhi setup wapas aa jayega. Customer session server memory mein hai, restart par customer ko dobara sign in karna padega (Google ya Gmail OTP).
- Local test: `node test-account-payment.js` (mock email provider) aur `node test-backup-restore.js` (mock relay par backup → khali db → auto-restore). Asal email/Telegram call nahi hota.
